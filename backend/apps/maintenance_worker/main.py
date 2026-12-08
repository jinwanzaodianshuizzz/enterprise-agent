"""Maintenance Worker **进程入口**（组合层）。

（Phase 2.0d · 切片 D · EA-2D0-T09 · ADR-0044 D18 / D19）

启动方式：

.. code-block:: bash

    cd backend && uv run python -m apps.maintenance_worker.main

**进程里同时跑四件事**（ADR-0044 D18 / D19）：

1. **消费循环** —— 消费「请来恢复这个 Task」的请求并执行恢复动作；
2. **Outbox 投递器** —— **内嵌**一个投递器 ⇒ 恢复请求事件能被投出去，
   即使 Agent Worker **全挂**（恢复能力不能只活在 Agent Worker 里 ——
   那正是「恢复能力在它最需要的场景里自己停摆」的自指问题）；
3. **失联 Worker 标记** —— 周期把心跳超期的 Worker 行标 ``LOST``；
4. **缺口检测** —— 周期检出「任务成功但无助手消息」并告警。

**它不做** —— 不判定（Scheduler 的事）、不执行 Agent 图（Agent Worker 的事）、
不实现 DLQ 消费者（运维范畴）。

**优雅停机** —— 收到 SIGTERM / SIGINT 后：停止取新消息 → 跑完在途 →
关连接（资源由 ``ResourceManager`` 逆序释放）。

**配置只构造一次** —— 与 API / Agent Worker 进程同一纪律。
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.checkpointer import (
    CheckpointerHandle,
    CheckpointPointer,
    create_checkpointer,
    read_latest_checkpoint,
)
from enterprise_agent.infrastructure.database.engine import psycopg_dsn
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.infrastructure.lifecycle import ResourceManager
from enterprise_agent.infrastructure.logging.setup import configure_logging
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_database_resource,
    find_rabbitmq_resource,
)
from enterprise_agent.runtime.checkpoint.coordinator import CheckpointCoordinator
from enterprise_agent.runtime.event.manager import EventManager
from enterprise_agent.runtime.messaging.outbox_publisher import (
    OutboxPublisher,
    OutboxRetryPolicy,
)
from enterprise_agent.runtime.recovery.gap_detection import GapDetector
from enterprise_agent.runtime.recovery.orchestration import RecoveryOrchestrator
from enterprise_agent.runtime.run.repository import RunRepository
from enterprise_agent.runtime.session.repository import SessionRepository
from enterprise_agent.runtime.task.repository import TaskRepository
from enterprise_agent.runtime.worker.repository import WorkerRepository

from ..agent_worker.messaging import RabbitMQMessagePort
from ..assembly import ensure_rabbitmq_configured
from .consumer import RecoveryConsumer, RecoveryRequestHandler
from .topology import declare_maintenance_topology

logger = logging.getLogger(__name__)

__all__ = ["main", "run_maintenance_worker"]

#: **失联 Worker 标记**的周期（秒）。
LOST_MARKER_INTERVAL_SECONDS = 30.0

#: **缺口检测**的周期（秒）。
GAP_DETECTION_INTERVAL_SECONDS = 60.0


async def run_maintenance_worker(settings: Settings) -> None:
    """运行 Maintenance Worker 进程（**直到收到停机信号**）。

    :param settings: 进程配置。
    """
    # **启动期护栏先于任何连接** —— 配置错了就不该先建连接池。
    ensure_rabbitmq_configured(settings)

    resources = build_resources(ProcessRole.MAINTENANCE, settings)
    manager = ResourceManager()
    for resource in resources:
        manager.add(resource)

    #: Checkpointer 句柄 —— 装配失败时为 ``None``（释放路径要判空）。
    checkpointer: CheckpointerHandle | None = None

    await manager.start_all()
    try:
        database = find_database_resource(resources)
        rabbitmq = find_rabbitmq_resource(resources)

        # —— **两个 Channel，两个端口实例** —— 通道不共享。
        #
        # **端口实现复用 Agent Worker 的那一份**（组合层内同一实现，
        # 不是两个副本）—— 消息端口的确认 / 拒绝语义只有一处。
        consume_channel = await rabbitmq.open_channel()
        publish_channel = await rabbitmq.open_channel()

        await consume_channel.set_prefetch(settings.rabbitmq_prefetch)
        consume_port = RabbitMQMessagePort(
            channel=consume_channel,
            exchange=settings.rabbitmq_exchange,
            max_concurrency=settings.worker_max_concurrency,
        )
        publish_port = RabbitMQMessagePort(
            channel=publish_channel,
            exchange=settings.rabbitmq_exchange,
        )

        def write_scope() -> AbstractAsyncContextManager[AsyncSession]:
            """写会话作用域 —— 事务边界由基础设施层划定。"""
            return transaction(database.session_factory)

        # —— **Checkpointer**（读它才能补登记引用）——
        # 数据库未配置时**不装配**（没有连接串就无从建池）。
        if settings.database_url is not None:
            checkpointer = await create_checkpointer(
                psycopg_dsn(settings.database_url.get_secret_value()),
                min_size=settings.checkpointer_pool_min_size,
                max_size=settings.checkpointer_pool_max_size,
            )

        # —— **事件出口**（恢复动作发事件使其可观测，ADR-0044 D16）——
        # **Redis 未启用时通知整体跳过** —— 事件**照落 PG**（事实来源不受影响）。
        event_port = EventManager(session_factory=database.session_factory)

        # —— **恢复编排器** ——
        orchestrator = RecoveryOrchestrator(
            task_repo=TaskRepository(),
            run_repo=RunRepository(),
            events=event_port,
            max_attempts=settings.recovery_max_attempts,
        )

        # —— **Checkpoint 引用协调器**（补登记用）——
        # 读路径用**只读**作用域（ADR-0022 D4：读路径结构上没有提交能力）。
        def read_scope() -> AbstractAsyncContextManager[AsyncSession]:
            """只读会话作用域 —— 事务边界由基础设施层划定。"""
            return read_session(database.session_factory)

        handler = RecoveryRequestHandler(
            tasks=TaskRepository(),
            orchestrator=orchestrator,
            write_scope=write_scope,
            checkpoint_reader=(
                _SaverReader(checkpointer) if checkpointer is not None else None
            ),
            checkpoint_coordinator=CheckpointCoordinator(
                write_scope=write_scope,
                read_scope=read_scope,
            ),
            sessions=SessionRepository(),
        )
        consumer = RecoveryConsumer(
            port=consume_port,
            queue=settings.maintenance_queue,
            handler=handler,
        )

        # —— **内嵌 Outbox 投递器**（ADR-0044 D18）——
        # Agent Worker 全挂时，恢复请求事件**仍能投出去**。
        publisher = OutboxPublisher(
            port=publish_port,
            write_scope=write_scope,
            retry_policy=OutboxRetryPolicy(
                base_seconds=settings.outbox_retry_base_seconds,
                max_seconds=settings.outbox_retry_max_seconds,
                max_attempts=settings.outbox_max_publish_attempts,
            ),
        )

        await declare_maintenance_topology(consume_channel, settings)

        stop = asyncio.Event()
        _install_signal_handlers(stop)

        consumer_task = asyncio.create_task(
            consumer.run(stop=stop), name="maintenance-consumer"
        )
        publisher_task = asyncio.create_task(
            publisher.run(stop=stop), name="maintenance-publisher"
        )
        lost_task = asyncio.create_task(
            _mark_lost_workers_loop(
                stop,
                session_factory=database.session_factory,
                workers=WorkerRepository(),
                lost_after=settings.worker_lease_ttl_seconds,
            ),
            name="maintenance-lost-marker",
        )
        gap_task = asyncio.create_task(
            _gap_detection_loop(
                stop,
                session_factory=database.session_factory,
                detector=GapDetector(events=event_port),
            ),
            name="maintenance-gap-detector",
        )
        try:
            await stop.wait()
            await asyncio.gather(consumer_task, publisher_task)
        finally:
            for task in (consumer_task, publisher_task, lost_task, gap_task):
                task.cancel()
            await asyncio.gather(
                consumer_task,
                publisher_task,
                lost_task,
                gap_task,
                return_exceptions=True,
            )
    finally:
        # **释放 Checkpointer 的连接池** —— 它是**独立**的池
        # （不归数据库资源管），不关就会泄漏连接。
        if checkpointer is not None:
            await checkpointer.close()
        await manager.stop_all()


class _SaverReader:
    """把 ``CheckpointerHandle`` 适配成消费端的**读取口**。

    **为什么需要这一层薄适配** —— ``CheckpointerHandle`` 持有 saver 与
    连接池，而消费端要的是「按 thread 读回最新 checkpoint 的标识」这一个动作。
    真正的读法在**基础设施层**（``read_latest_checkpoint``）——
    组合层只做**形状适配**，不重复实现读逻辑。

    :param handle: Checkpointer 句柄。
    """

    def __init__(self, handle: CheckpointerHandle) -> None:
        self._handle = handle

    async def read_latest(self, thread_id: str) -> CheckpointPointer | None:
        """读回某个线程的最新 checkpoint（``None`` = 该线程没有）。"""
        return await read_latest_checkpoint(self._handle, thread_id=thread_id)


async def _mark_lost_workers_loop(
    stop: asyncio.Event,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    workers: WorkerRepository,
    lost_after: float,
) -> None:
    """周期把**失联**的 Worker 行标 ``LOST``（ADR-0044 D16）。

    **阈值取租约时长** —— 与失联判定**同一口径**（不另立第二个标准）。

    **不删任何行** —— Worker 行与租约行都是审计链。

    **失败只记日志** —— 一轮失败不影响下一轮。
    """
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=LOST_MARKER_INTERVAL_SECONDS)
            return
        except TimeoutError:
            pass
        try:
            threshold = datetime.now(UTC) - timedelta(seconds=lost_after)
            async with transaction(session_factory) as session:
                workers_list = await workers.list_by_heartbeat_before(
                    session, heartbeat_before=threshold
                )
                for worker in workers_list:
                    await workers.mark_lost(session, worker.id)
            if workers_list:
                logger.info("已标记 %d 个失联 Worker", len(workers_list))
        except Exception:
            logger.exception("标记失联 Worker 失败（已忽略，下一轮继续）")


async def _gap_detection_loop(
    stop: asyncio.Event,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    detector: GapDetector,
) -> None:
    """周期检出「任务成功但无助手消息」的缺口并告警（ADR-0044 D11）。

    **只检测 + 告警** —— 不补消息、不重跑。

    **失败只记日志** —— 观测数据的失败不该让循环停摆。
    """
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=GAP_DETECTION_INTERVAL_SECONDS)
            return
        except TimeoutError:
            pass
        try:
            async with transaction(session_factory) as session:
                result = await detector.detect(session)
            if result.alerted:
                logger.warning("检出 %d 个消息缺口（已发 ERROR 事件）", result.alerted)
        except Exception:
            logger.exception("缺口检测失败（已忽略，下一轮继续）")


def _install_signal_handlers(stop: asyncio.Event) -> None:
    """把 SIGTERM / SIGINT 接到停机信号上。

    **只在 Unix 上装** —— Windows 没有 ``add_signal_handler``。

    :param stop: 停机信号。
    """
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # pragma: no cover —— 非 Unix
            logger.warning("无法注册信号处理：%s", sig)


def main() -> None:
    """启动 Maintenance Worker 进程。

    配置与日志在**启动前**完成初始化。

    **配置错误以「非零退出 + 一行原因」结束** —— 启动期护栏
    先于任何连接（与 Agent Worker 同一纪律）。
    """
    try:
        settings = Settings()
    except ValidationError as exc:
        print(f"配置无效：{exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    configure_logging(settings)
    try:
        asyncio.run(run_maintenance_worker(settings))
    except KeyboardInterrupt:  # pragma: no cover —— 交互式中断
        logger.info("Maintenance Worker 已停止")
