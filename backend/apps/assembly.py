"""组合层的**装配辅助单元**（Phase 0.5C-01 · EA-05C01-T08 · Issue #24）。

**为什么在组合层**：Worker 是**跨层边界上的宿主进程**（CLAUDE.md §5.9）——
它承担 Runtime 职责，并在内部装配 Harness。装配**发生在组合层**，
Runtime 与 Harness 都不感知「连接池从哪来」。

**本单元解决什么**：把「装配 ``DatabaseResource`` → 取得会话工厂 →
进程退出时释放」抽成一个**可复用**的单元，供未来各 Worker 进程入口直接调用：

.. code-block:: python

    provider = DatabaseSessionProvider(settings)
    await provider.start()
    try:
        factory = provider.session_factory   # 构造注入给 Runtime 侧
        ...
    finally:
        await provider.stop()               # 幂等释放

**本阶段不提供调用它的进程入口** —— ``apps/agent_worker/`` 等入口属 Phase 1
「Agent Worker 是宿主进程」的落地范围，此处只提供可复用的装配能力。

**Phase 2.0A 增补 Runtime 组件装配** —— 规格 §9.4：组合层提供产出 Runtime
组件的入口（``SessionManager`` / ``TaskManager`` / ``RunManager`` /
``CheckpointCoordinator``）。**T06 只装配前三个**，``CheckpointCoordinator``
由 T08 补入。

**Manager 不持有会话** —— 三个 Manager 一律**接收外部传入**的
``AsyncSession``（不开事务，规格 §9.3）。因此本装配入口产出的是
**无状态**的 Manager 实例：会话由调用方在每次调用时传入，
装配层**不**替调用方决定事务边界。

**``CheckpointCoordinator`` 持有的是「会话作用域」而不是会话** ——
Ports 通道**不传数据库 Session**（边界文档 §5.1），Harness 手里也没有
会话，因此协调器自己取会话：组合层用基础设施层的 ``transaction()`` /
``read_session()`` 构造两个作用域注入进去，**事务边界由基础设施层决定**，
协调器自身不调 ``begin`` / ``commit``（规格 §13.3）。

**会话只作为方法参数在调用链上流动**：会话工厂经**构造注入**交给 Runtime 侧，
不进入 ``ExecutionContext`` / ``RuntimeExecutionContext`` 等跨层契约对象
（Spec D7 约束）。
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# **导入即登记** —— 全部 18 张业务表进共享 MetaData（详见
# ``enterprise_agent.application.orm_registry`` 的模块说明）。
# Worker 进程会写 Task / Run / Session 等表，**必须**先登记 ——
# 跨 Schema 外键的目标表不在元数据里时，flush 会抛
# ``NoReferencedTableError``。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.application.iam.repository import UserRoleRepository
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.infrastructure.lifecycle import ManagedResource, ResourceManager
from enterprise_agent.infrastructure.rabbitmq.resource import (
    RabbitMQChannel,
    RabbitMQResource,
)
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_database_resource,
)
from enterprise_agent.runtime.checkpoint.coordinator import CheckpointCoordinator
from enterprise_agent.runtime.messaging.outbox_publisher import OutboxPublisher
from enterprise_agent.runtime.ports.messaging_port import MessagePort
from enterprise_agent.runtime.run.manager import RunManager
from enterprise_agent.runtime.session.manager import SessionManager
from enterprise_agent.runtime.task.manager import TaskManager
from enterprise_agent.runtime.task.repository import TaskRepository
from enterprise_agent.runtime.worker.lease_manager import LeaseManager, WorkerIdentity

from .agent_worker.consumer import TaskDispatchHandler, WorkerConsumer
from .agent_worker.errors import WorkerConfigurationError
from .agent_worker.executor import TaskExecutor
from .agent_worker.messaging import RabbitMQMessagePort
from .agent_worker.options import WorkerOptions

__all__ = [
    "DatabaseSessionProvider",
    "RuntimeComponents",
    "WorkerComponents",
    "assemble_runtime_components",
    "assemble_worker_components",
    "ensure_rabbitmq_configured",
]


class DatabaseSessionProvider:
    """进程级数据库会话提供者（组合层装配辅助）。

    **与 API 路径语义一致**：两条路径最终交出的都是
    :class:`~sqlalchemy.ext.asyncio.async_sessionmaker`，
    事务边界都由调用方用 ``transaction()`` / ``read_session()`` 划定
    （Spec D7 / D8）。
    """

    def __init__(self, settings: Settings) -> None:
        """构造提供者（**不建立连接** —— 引擎是惰性的）。

        **只请求数据库一个资源**（Worker 类角色，规格 §5.2）——
        Worker 进程不顺带建立自己用不到的 Redis 客户端。

        :param settings: 进程配置。
        """
        self._manager = ResourceManager()
        self._resources: list[ManagedResource] = build_resources(ProcessRole.WORKER, settings)
        for resource in self._resources:
            self._manager.add(resource)
        self._database = find_database_resource(self._resources)

    @property
    def configured(self) -> bool:
        """数据库资源是否已启用（配置了连接串）。"""
        return self._database.configured

    async def start(self) -> None:
        """装配资源。

        **启动期不建立连接** —— 连接池惰性建连（ADR-0022 D3）。
        未配置 ``EA_DATABASE_URL`` 时数据库资源保持「未启用」，不报错。
        """
        await self._manager.start_all()

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """会话工厂 —— 供 Runtime 侧**构造注入**。

        未配置连接串时取不到工厂（抛 ``RuntimeError``）——
        **不静默伪造**一个不可用的工厂。
        """
        return self._database.session_factory

    async def stop(self) -> None:
        """释放资源。**幂等** —— 重复调用不抛异常。"""
        await self._manager.stop_all()


@dataclass(frozen=True)
class RuntimeComponents:
    """Runtime 层组件的**装配产物**（组合层）。

    **只有 Manager、没有会话** —— 三个 Manager 一律接收**外部传入**的
    ``AsyncSession``，自身不开事务（规格 §9.3 / ADR-0023 D3）。
    因此本产物是**无状态**的：会话由调用方在每次调用时传入，
    装配层不替调用方决定事务边界。

    **``CheckpointCoordinator`` 例外** —— 它经 Ports 通道被 Harness 调用，
    而 Harness 手里没有会话（边界文档 §5.1），因此它持有的是**会话作用域**
    （由组合层用基础设施层的 ``transaction()`` / ``read_session()`` 构造），
    不是会话本身。

    **为什么用 frozen dataclass 而不是四个独立的返回值** —— 四个组件
    总是一起被 Worker 装配，捆成一个产物比让调用方记住四个装配函数更不易漏。

    :param session_manager: 会话编排器。
    :param task_manager: 任务编排器。
    :param run_manager: 执行尝试编排器。
    :param checkpoint_coordinator: Checkpoint 引用协调器。
    """

    session_manager: SessionManager
    task_manager: TaskManager
    run_manager: RunManager
    checkpoint_coordinator: CheckpointCoordinator


def assemble_runtime_components(
    session_factory: async_sessionmaker[AsyncSession],
) -> RuntimeComponents:
    """装配 Runtime 层的四个组件（组合层入口）。

    **不建立连接** —— Manager 及其仓储都是**无状态**的；
    仓储默认自建（见各 Manager 的构造签名），调用方也可注入自定义仓储
    以便替换实现。``CheckpointCoordinator`` 注入的是**会话作用域**，
    作用域在**调用时**才产出会话 —— 装配本身不建连。

    :param session_factory: 会话工厂 —— 供 ``CheckpointCoordinator``
        构造读写两个会话作用域（规格 §9.4）。
    :return: Runtime 组件的装配产物。
    """
    return RuntimeComponents(
        session_manager=SessionManager(),
        task_manager=TaskManager(),
        run_manager=RunManager(),
        checkpoint_coordinator=CheckpointCoordinator(
            write_scope=lambda: transaction(session_factory),
            read_scope=lambda: read_session(session_factory),
        ),
    )


def ensure_rabbitmq_configured(settings: Settings) -> None:
    """校验「Worker 有 MQ」这条启动前提（组合层护栏）。

    **为什么是护栏而不是「降级」** —— Worker 没有 MQ 就既不能消费消息，
    也不能投递 Outbox 事件；「起来了也不干活」的进程比「起不来」更难排查
    （规格 §12 的配置约束）。

    **单独一个函数** —— 进程入口要在**建立任何连接之前**就失败，
    装配入口要在**组装组件之前**就失败；两处共用同一句原因，
    免得运维看到两个版本的报错文案。

    :param settings: 进程配置。
    :raises WorkerConfigurationError: 未配置 ``EA_RABBITMQ_URL``。
    """
    if settings.rabbitmq_url is None:
        raise WorkerConfigurationError(
            "未配置 EA_RABBITMQ_URL —— Agent Worker 拒绝启动"
            "（没有 MQ 就既不能消费消息，也不能投递 Outbox 事件）"
        )


@dataclass(frozen=True)
class WorkerComponents:
    """Agent Worker 的**装配产物**（组合层）。

    **两个端口实现、两个 Channel** —— 投递器与消费循环**各持各的通道**
    （契约 ``channel_scope="scope"``：Channel 不是并发安全的，跨协程
    共享是常见事故源）。两者共用同一个**协议**（``MessagePort``），
    但**不是同一个实例**。

    :param runtime: Runtime 层组件（三个 Manager + Checkpoint 协调器）。
    :param lease_manager: 租约编排器 —— 执行权的申请 / 续租 / 释放。
    :param consumer: 消费循环。
    :param publisher: Outbox 投递器（**内嵌在 Worker 进程**，裁决 D15）。
    :param consume_channel: 消费侧的 Channel 句柄（拓扑声明用）。
    :param publish_channel: 投递侧的 Channel 句柄。
    :param consume_port: 消费侧的消息端口实现。
    :param publish_port: 投递侧的消息端口实现。
    """

    runtime: RuntimeComponents
    lease_manager: LeaseManager
    consumer: WorkerConsumer
    publisher: OutboxPublisher
    consume_channel: RabbitMQChannel
    publish_channel: RabbitMQChannel
    consume_port: MessagePort
    publish_port: MessagePort


async def assemble_worker_components(
    *,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    rabbitmq: RabbitMQResource,
    executor: TaskExecutor,
    options: WorkerOptions,
) -> WorkerComponents:
    """装配 Agent Worker 的全部组件（组合层入口）。

    **不建立连接** —— 资源（数据库 / RabbitMQ）的启动由进程入口负责；
    本函数只把**已经就绪的能力**接在一起（依赖注入）。

    **启动期护栏** —— 未配置 ``EA_RABBITMQ_URL`` 时**直接抛错**：
    Worker 没有 MQ 就既不能消费也不能投递，「起来了也不干活」的进程
    比「起不来」更难排查（规格 §12 的配置约束）。

    :param settings: 进程配置。
    :param session_factory: 会话工厂。
    :param rabbitmq: RabbitMQ 资源（**必须已启动**）。
    :param executor: 执行入口（Harness 的 Agent Engine 或其替身）。
    :param options: Worker 运行参数。
    :return: Worker 组件的装配产物。
    :raises WorkerConfigurationError: 未配置 ``EA_RABBITMQ_URL``。
    """
    ensure_rabbitmq_configured(settings)

    runtime = assemble_runtime_components(session_factory)
    lease_manager = LeaseManager(
        WorkerIdentity(
            pool_type=options.pool_type,
            instance_id=options.instance_id,
            hostname=options.hostname,
            max_concurrency=options.max_concurrency,
        )
    )

    # **两个 Channel，两个端口实例** —— 通道不共享。
    consume_channel = await rabbitmq.open_channel()
    publish_channel = await rabbitmq.open_channel()

    # **预取数** —— Broker 默认**不限**未确认消息，会一口气把队列里的
    # 消息全推给消费者；那些消息在本地排队等闸门，既占内存又对其它
    # Worker 不公平。预取数与**并发上限**对齐（在途未确认 ≤ 并发上限）。
    await consume_channel.set_prefetch(
        max(settings.rabbitmq_prefetch, options.max_concurrency)
    )
    consume_port = RabbitMQMessagePort(
        channel=consume_channel,
        exchange=settings.rabbitmq_exchange,
        max_concurrency=options.max_concurrency,
    )
    publish_port = RabbitMQMessagePort(
        channel=publish_channel,
        exchange=settings.rabbitmq_exchange,
    )

    def write_scope() -> AbstractAsyncContextManager[AsyncSession]:
        """写会话作用域 —— 每次调用产出一个**处于事务中**的会话。"""
        return transaction(session_factory)

    def read_scope() -> AbstractAsyncContextManager[AsyncSession]:
        """读会话作用域 —— 每次调用产出一个**只读**会话。"""
        return read_session(session_factory)

    publisher = OutboxPublisher(port=publish_port, write_scope=write_scope)
    handler = TaskDispatchHandler(
        tasks=TaskRepository(),
        task_manager=runtime.task_manager,
        run_manager=runtime.run_manager,
        lease_manager=lease_manager,
        executor=executor,
        write_scope=write_scope,
        read_scope=read_scope,
        options=options,
        roles=UserRoleRepository(),
    )
    consumer = WorkerConsumer(
        port=consume_port,
        queue=settings.rabbitmq_queue,
        handler=handler,
    )

    return WorkerComponents(
        runtime=runtime,
        lease_manager=lease_manager,
        consumer=consumer,
        publisher=publisher,
        consume_channel=consume_channel,
        publish_channel=publish_channel,
        consume_port=consume_port,
        publish_port=publish_port,
    )
