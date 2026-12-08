"""Scheduler **进程入口**（组合层）。

（Phase 2.0d · 切片 D · EA-2D0-T08 · ADR-0044 D4 / D19）

启动方式：

.. code-block:: bash

    cd backend && uv run python -m apps.scheduler.main

**这个进程只做一件事** —— 周期触发**恢复判定**，并为命中的 Task
**登记一条恢复请求事件**。

**它不做**（ADR-0044 D4 / D11 / D14）：

* **不改 Task / Run 状态** —— 状态推进只发生在执行侧
  （``runtime/recovery/orchestration.py``）。判定与执行分离，
  状态写入**只收口到一处**；
* **不消费消息** —— 恢复请求由 Maintenance Worker 消费；
* **不执行 Agent 图** —— 那是 Agent Worker 的事。

**它只连数据库**（ADR-0044 D19）—— Scheduler **不直连 RabbitMQ** ⇒
MQ 抖动不停摆判定。恢复请求事件的**投递**由投递器负责，
而投递器**可多实例**（含 Maintenance Worker 内嵌的那个）——
这是「恢复能力在它最需要的场景里自己停摆」的解法（ADR-0044 D18）。

**判定是只读的 ⇒ 多实例部署安全** —— 多个 Scheduler 同时扫描时，
恢复请求的幂等键（``recovery:{task_id}:{attempt}``）保证
**只产生一条**（ADR-0044 D8 / 验收 A12）。
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from contextlib import AbstractAsyncContextManager

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.infrastructure.lifecycle import ResourceManager
from enterprise_agent.infrastructure.logging.setup import configure_logging
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_database_resource,
)
from enterprise_agent.runtime.event.manager import EventManager
from enterprise_agent.runtime.recovery.scan import RecoveryScanner
from enterprise_agent.runtime.scheduler.scheduler import RecoveryScheduler

logger = logging.getLogger(__name__)

__all__ = ["main", "run_scheduler"]


async def run_scheduler(settings: Settings) -> None:
    """运行 Scheduler 进程（**直到收到停机信号**）。

    :param settings: 进程配置。
    """
    resources = build_resources(ProcessRole.SCHEDULER, settings)
    manager = ResourceManager()
    for resource in resources:
        manager.add(resource)

    await manager.start_all()
    try:
        database = find_database_resource(resources)

        def write_scope() -> AbstractAsyncContextManager[AsyncSession]:
            """写会话作用域 —— 事务边界由基础设施层划定。"""
            return transaction(database.session_factory)

        # —— **判定器的宽限期取租约时长** ——
        # 与失联判定**同一口径**（不另立第二个时间标准）。
        scheduler = RecoveryScheduler(
            scanner=RecoveryScanner(
                grace_period_seconds=settings.worker_lease_ttl_seconds,
                # **判定出待恢复时发一条事件**（规格 §6.4）——
                # 恢复动作对用户可见，不发事件等于让用户对着「卡住的任务」干瞪眼。
                events=EventManager(session_factory=database.session_factory),
            ),
            write_scope=write_scope,
            interval_seconds=settings.maintenance_scan_interval_seconds,
        )

        stop = asyncio.Event()
        _install_signal_handlers(stop)

        task = asyncio.create_task(scheduler.run(stop=stop), name="scheduler-scan")
        try:
            await stop.wait()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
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
    """启动 Scheduler 进程。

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
        asyncio.run(run_scheduler(settings))
    except KeyboardInterrupt:  # pragma: no cover —— 交互式中断
        logger.info("Scheduler 已停止")
