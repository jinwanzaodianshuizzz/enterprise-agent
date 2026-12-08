"""Agent Worker **进程入口**（组合层）。

（Phase 2.0b · 切片 B · EA-2B0-T07 · 规格 §9.1 / §13）

启动方式：

.. code-block:: bash

    cd backend && uv run python -m apps.agent_worker.main

**进程里同时跑三件事**（规格 §13 · 裁决 D15）：

1. **消费循环** —— 从队列取「Task 被创建了」的消息并执行；
2. **Outbox 投递器** —— 把 ``PENDING`` 事件投进 RabbitMQ
   （**内嵌**在 Worker 进程：Worker 必须有 MQ，因此「Worker 起来了就在投递」
   是结构性保证）；
3. **心跳** —— 周期更新 ``runtime.worker.last_heartbeat_at``（规格 §10.4）。

**优雅停机**（规格 §9.1）—— 收到 SIGTERM / SIGINT 后：
停止取新消息 → 跑完在途 → 释放租约 → 关连接（资源由
``ResourceManager`` 逆序释放：先 MQ 后数据库）。

**配置只构造一次** —— 与 API 进程同一纪律（Phase 0.5F-01）：
组合层构造配置 → 用**这一份**配置装配全部组件。
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import uuid
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.agent_runtime import AgentRuntime, assemble_agent_runtime
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.checkpointer import (
    CheckpointerHandle,
    create_checkpointer,
)
from enterprise_agent.infrastructure.database.engine import psycopg_dsn
from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.infrastructure.lifecycle import ResourceManager
from enterprise_agent.infrastructure.logging.setup import configure_logging
from enterprise_agent.infrastructure.redis.pubsub import RedisEventBus
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_database_resource,
    find_rabbitmq_resource,
    find_redis_resource,
)
from enterprise_agent.runtime.event.manager import EventManager
from enterprise_agent.runtime.worker.models import WorkerStatus
from enterprise_agent.runtime.worker.repository import WorkerRepository

from ..assembly import assemble_worker_components, ensure_rabbitmq_configured
from ..maintenance_worker.topology import declare_maintenance_topology
from .errors import WorkerConfigurationError
from .executor import AgentEngineExecutor
from .options import build_worker_options
from .topology import declare_topology

logger = logging.getLogger(__name__)

__all__ = ["main", "run_worker"]


async def _heartbeat_loop(
    stop: asyncio.Event,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    workers: WorkerRepository,
    worker_id: uuid.UUID,
    interval: float,
    lost_after: float,
) -> None:
    """周期更新 Worker 的心跳时间，并做**进程内**的失联判定（规格 §10.4）。

    **失联判定（本进程内）** —— 心跳**停滞**超过 ``lost_after`` 秒
    （取值为**租约时长**：租约多久不过期，就多久算活着）时，本进程
    判定**自己已经失联**，把 Worker 行标成 ``LOST``。

    **为什么由本进程判自己** —— 「批量回收**别人**的失联 Worker」需要
    扫描全部 Worker 行，属**切片 D**（Scheduler + Maintenance Worker）；
    本切片只做**自己这一份**的判定（规格 §10.4 的明确限定）。

    **阈值取租约时长** —— 租约是「多久不动就失效」的既有事实；
    另立一个阈值就会出现**两个口径**（租约 60 秒、判定 30 秒之类），
    谁先到谁说了算 —— 那正是要避免的。

    :param stop: 停机信号。
    :param workers: Worker 仓储。
    :param worker_id: Worker 行标识。
    :param interval: 心跳间隔（秒）。
    :param lost_after: 失联判定阈值（秒）。
    """
    last_success = datetime.now(UTC)
    judged_lost = False
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            return
        except TimeoutError:
            pass
        now = datetime.now(UTC)
        try:
            async with transaction(session_factory) as session:
                await workers.heartbeat(session, worker_id, at=now)
            last_success = now
            if judged_lost:
                # **恢复了** —— 心跳重新写得进去，就把「失联」的判定撤掉
                # （Worker 回到可用状态，而不是永远挂着 LOST）。
                async with transaction(session_factory) as session:
                    await workers.update_status(
                        session, worker_id, to_status=WorkerStatus.IDLE.value
                    )
                judged_lost = False
        except Exception:
            logger.exception("心跳更新失败（已忽略，下一轮继续）")

        if judged_lost:
            continue
        if (now - last_success).total_seconds() < lost_after:
            continue

        # **判定失联** —— 心跳停滞太久。
        logger.warning(
            "心跳停滞超过 %.0f 秒，判定本 Worker 失联（worker_id=%s）",
            lost_after,
            worker_id,
        )
        try:
            async with transaction(session_factory) as session:
                await workers.update_status(
                    session, worker_id, to_status=WorkerStatus.LOST.value
                )
            judged_lost = True
        except Exception:
            logger.exception("标记 Worker 失联失败（已忽略，下一轮继续）")


async def run_worker(settings: Settings) -> None:
    """运行 Agent Worker 进程（**直到收到停机信号**）。

    :param settings: 进程配置。
    :raises WorkerConfigurationError: 未配置 ``EA_RABBITMQ_URL``；
        或 Worker 运行参数越界（如心跳间隔 ≥ 租约时长 / 2）。
    """
    # **两条启动期护栏先于任何连接** —— 配置错了就不该先建连接池、
    # 再在装配阶段报错：那时进程已经占住了外部资源。
    ensure_rabbitmq_configured(settings)
    options = build_worker_options(settings)

    resources = build_resources(ProcessRole.WORKER, settings)
    manager = ResourceManager()
    for resource in resources:
        manager.add(resource)

    #: Agent 运行时 —— 装配失败时为 ``None``（释放路径要判空）。
    agent_runtime: AgentRuntime | None = None
    #: Checkpointer 句柄 —— 装配失败时为 ``None``（释放路径要判空）。
    checkpointer: CheckpointerHandle | None = None

    await manager.start_all()
    try:
        database = find_database_resource(resources)
        rabbitmq = find_rabbitmq_resource(resources)
        redis = find_redis_resource(resources)

        # —— **事件总线与事件出口**（Phase 2.0c · 切片 C · ADR-0042 D4/D7）——
        #
        # **Redis 未启用时总线不存在** —— 事件**照落 PG**（事实来源不受影响），
        # 只是失去实时性；取消感知退化为「只靠周期性查 PG 兜底」。
        event_bus = (
            RedisEventBus(redis.client) if redis.configured else None
        )
        # **同一个 EventManager 实例**供引擎与 Worker 共用 ——
        # 图节点的 ``LLM_*`` 与 Worker 的生命周期事件进的是**同一条
        # 事件流水**（同一个 Task 内的同一个 ``seq`` 序列）。
        event_port = EventManager(
            session_factory=database.session_factory,
            notifier=event_bus,
        )

        # —— **Checkpointer**（Phase 2.0c · 切片 C · ADR-0042 D11）——
        #
        # **只在 Worker 进程装配** —— API 进程不跑图，装了只是白占连接。
        # 数据库未配置时**不装配**（没有连接串就无从建池）。
        if settings.database_url is not None:
            checkpointer = await create_checkpointer(
                psycopg_dsn(settings.database_url.get_secret_value()),
                min_size=settings.checkpointer_pool_min_size,
                max_size=settings.checkpointer_pool_max_size,
            )

        # **复用 API 侧的 Agent 运行时装配** —— 构图与编译只有**一份**实现
        # （两处各写一份 = 两处会漂移的副本）。
        agent_runtime = await assemble_agent_runtime(
            settings,
            session_factory=database.session_factory,
            checkpointer=checkpointer,
            # **图节点的事件出口** —— 不传则生产链路上**永远不会**
            # 产生模型调用事件（ADR-0042 D4）。
            event_port=event_port,
        )

        components = await assemble_worker_components(
            settings=settings,
            session_factory=database.session_factory,
            rabbitmq=rabbitmq,
            executor=AgentEngineExecutor(agent_runtime.engine),
            options=options,
            redis=redis,
            checkpointer=checkpointer,
            events=event_port,
        )

        await declare_topology(components.consume_channel, settings)

        # —— **也声明维护拓扑**（Phase 2.0d · ADR-0044 D18）——
        #
        # **为什么 Agent Worker 也要声明** —— 维护队列若**无人绑定**，
        # 恢复请求事件就是**不可路由** ⇒ 投递器把它标成 ``PUBLISHED``
        # ⇒ 请求**永久丢失**。而「Maintenance Worker 全挂」恰恰是
        # 最需要恢复请求被投出去的时刻 —— 它不能是「唯一的声明者」。
        #
        # **声明是幂等的** —— 多个进程声明同一套拓扑不报错。
        await declare_maintenance_topology(components.consume_channel, settings)

        # **登记 Worker 自身** —— 心跳要有地方可写（规格 §10.4）。
        async with transaction(database.session_factory) as session:
            worker_id = await components.lease_manager.ensure_worker(session)

        # **两个停机信号** —— 消费侧与心跳**分开**：
        # 心跳必须**最后**停 —— 在途任务还在跑时，心跳一停，租约就会
        # 过期，正在执行的 Worker 会被判成「失联」（技能 §4 的关闭顺序：
        # 停止接新消息 → 等在途收尾 → 释放租约 → 取消订阅 → 心跳停止）。
        stop = asyncio.Event()
        heartbeat_stop = asyncio.Event()
        _install_signal_handlers(stop)

        consumer_task = asyncio.create_task(
            components.consumer.run(stop=stop), name="agent-worker-consumer"
        )
        publisher_task = asyncio.create_task(
            components.publisher.run(stop=stop), name="agent-worker-publisher"
        )
        heartbeat_task = asyncio.create_task(
            _heartbeat_loop(
                heartbeat_stop,
                session_factory=database.session_factory,
                workers=WorkerRepository(),
                worker_id=worker_id,
                interval=options.heartbeat_interval_seconds,
                lost_after=options.lease_ttl_seconds,
            ),
            name="agent-worker-heartbeat",
        )
        try:
            await stop.wait()
            # **等消费侧收尾** —— 端口在迭代结束时完成「停收新消息 →
            # 跑完在途 → 释放租约」。
            await asyncio.gather(consumer_task, publisher_task)
        finally:
            # **确定的收尾顺序** —— 先让三个协程**彻底结束**，再关资源：
            # 顺序反了会出现「连接已关、消费者还在取消订阅」的噪音
            # （取消订阅失败已被端口捕获并记日志，但那是症状不是原因）。
            heartbeat_stop.set()
            for task in (consumer_task, publisher_task, heartbeat_task):
                task.cancel()
            await asyncio.gather(
                consumer_task, publisher_task, heartbeat_task, return_exceptions=True
            )
    finally:
        # **释放模型客户端** —— 它的 HTTP 连接池挂在进程上。
        if agent_runtime is not None:
            await agent_runtime.chat_model.aclose()
        # **释放 Checkpointer 的连接池** —— 它是**独立**的池
        # （不归数据库资源管），不关就会泄漏连接。
        if checkpointer is not None:
            await checkpointer.close()
        await manager.stop_all()


def _install_signal_handlers(stop: asyncio.Event) -> None:
    """把 SIGTERM / SIGINT 接到停机信号上。

    **只在 Unix 上装** —— Windows 没有 ``add_signal_handler``；
    那里退回到默认的键盘中断行为。

    :param stop: 停机信号。
    """
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # pragma: no cover —— 非 Unix
            logger.warning("无法注册信号处理：%s", sig)


def main() -> None:
    """启动 Agent Worker 进程。

    配置与日志在**启动前**完成初始化。

    **配置错误以「非零退出 + 一行原因」结束** —— 启动期护栏
    （缺 ``EA_RABBITMQ_URL``、心跳间隔越界、配置项本身非法）属于
    **部署问题**：抛一整页堆栈只会让人在日志里翻找那一句真正的原因。

    **两类配置错误都要接住** —— ``Settings`` **构造期**的取值校验
    （如并发上限 < 1）与**装配期**的护栏（缺 MQ 地址、心跳越界）
    都是「配置错了」，处理方式必须一致。
    """
    try:
        settings = Settings()
    except ValidationError as exc:
        # **配置层还没配好日志** —— 直接把错误打到 stderr。
        print(f"Agent Worker 拒绝启动：配置非法 —— {exc}", file=sys.stderr)
        sys.exit(2)
    configure_logging(settings)
    try:
        asyncio.run(run_worker(settings))
    except WorkerConfigurationError as exc:
        logger.error("Agent Worker 拒绝启动：%s", exc)
        sys.exit(2)


if __name__ == "__main__":
    main()
