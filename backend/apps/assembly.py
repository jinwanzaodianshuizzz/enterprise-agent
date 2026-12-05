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
``CheckpointCoordinator``）。**本票只装配前三个**（Coordinator 属 T08）。

**Manager 不持有会话** —— 三个 Manager 一律**接收外部传入**的
``AsyncSession``（不开事务，规格 §9.3）。因此本装配入口产出的是
**无状态**的 Manager 实例：会话由调用方在每次调用时传入，
装配层**不**替调用方决定事务边界。

**会话只作为方法参数在调用链上流动**：会话工厂经**构造注入**交给 Runtime 侧，
不进入 ``ExecutionContext`` / ``RuntimeExecutionContext`` 等跨层契约对象
（Spec D7 约束）。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.lifecycle import ManagedResource, ResourceManager
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_database_resource,
)
from enterprise_agent.runtime.run.manager import RunManager
from enterprise_agent.runtime.session.manager import SessionManager
from enterprise_agent.runtime.task.manager import TaskManager

__all__ = ["DatabaseSessionProvider", "RuntimeComponents", "assemble_runtime_components"]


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

    **为什么用 frozen dataclass 而不是三个独立的返回值** —— 四个组件
    （含切片 B 要加的 ``CheckpointCoordinator``）总是一起被 Worker 装配，
    捆成一个产物比让调用方记住四个装配函数更不易漏。

    :param session_manager: 会话编排器。
    :param task_manager: 任务编排器。
    :param run_manager: 执行尝试编排器。
    """

    session_manager: SessionManager
    task_manager: TaskManager
    run_manager: RunManager


def assemble_runtime_components() -> RuntimeComponents:
    """装配 Runtime 层的三个 Manager（组合层入口）。

    **不建立连接** —— Manager 及其仓储都是**无状态**的；
    仓储默认自建（见各 Manager 的构造签名），调用方也可注入自定义仓储
    以便替换实现。

    **本票只装配前三个**（规格 §9.4）—— ``CheckpointCoordinator`` 属
    T08，本阶段**不引入**。

    :return: Runtime 组件的装配产物。
    """
    return RuntimeComponents(
        session_manager=SessionManager(),
        task_manager=TaskManager(),
        run_manager=RunManager(),
    )
