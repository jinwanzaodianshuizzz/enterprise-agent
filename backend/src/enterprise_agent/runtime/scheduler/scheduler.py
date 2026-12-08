"""恢复扫描的**周期编排**（Phase 2.0d · 切片 D · ADR-0044 D4）。

**这个模块解决什么** —— 「**何时**扫、扫多宽」。

**它不做判定本身** —— 判定在 ``runtime/recovery/scan.py``。
**它不改状态** —— 本模块唯一的写动作是**登记恢复请求事件**（由扫描器做）；
状态推进只发生在执行侧（``runtime/recovery/orchestration.py``）。

**为什么判定与编排要分开** —— 判定是**只读**的，因而可以安全地多实例部署；
而「何时扫」是**部署形态**（周期、批量大小），与判定逻辑正交。
把两者揉在一起 ⇒ 换周期要动判定代码，且判定逻辑无法独立测试。

**只依赖数据库** —— Scheduler **不直连 RabbitMQ** ⇒ MQ 抖动不停摆判定
（ADR-0044 D19）。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from enterprise_agent.runtime.recovery.scan import RecoveryScanner
from enterprise_agent.runtime.scopes import SessionScope

logger = logging.getLogger(__name__)

__all__ = ["RecoveryScheduler", "ScanRoundResult"]


@dataclass(frozen=True)
class ScanRoundResult:
    """一轮扫描的结果。

    :param candidates: 本轮命中的待恢复对象数。
    :param requested: 本轮**新登记**的恢复请求数（幂等命中的不计入）。
    """

    candidates: int
    requested: int


class RecoveryScheduler:
    """周期触发恢复判定。

    **依赖注入**：扫描器外部注入（默认自建）；会话作用域外部注入 ——
    事务边界由**组合层**（用基础设施层的 ``transaction()``）划定。

    :param scanner: 恢复扫描器。
    :param write_scope: **写会话作用域** —— 产出一个处于事务中的会话。
        本类**不调** ``begin`` / ``commit`` / ``rollback``。
    :param interval_seconds: 扫描周期（秒）。
    :param batch_size: 单轮最多判定多少条 Task。
    """

    def __init__(
        self,
        *,
        scanner: RecoveryScanner | None = None,
        write_scope: SessionScope,
        interval_seconds: float = 30.0,
        batch_size: int = 100,
    ) -> None:
        """构造调度器（**不建立连接**）。"""
        if interval_seconds <= 0:
            raise ValueError("interval_seconds 必须 > 0")
        if batch_size < 1:
            raise ValueError("batch_size 必须 ≥ 1")

        self._scanner = scanner if scanner is not None else RecoveryScanner()
        self._write_scope = write_scope
        self._interval_seconds = interval_seconds
        self._batch_size = batch_size

    async def run_once(self) -> ScanRoundResult:
        """跑一轮扫描并登记恢复请求。

        :return: 本轮结果。
        """
        async with self._write_scope() as session:
            candidates, requested = await self._scanner.scan_and_request(
                session, limit=self._batch_size
            )
            return ScanRoundResult(candidates=len(candidates), requested=requested)

    async def run(self, *, stop: asyncio.Event | None = None) -> None:
        """周期扫描 —— 直到 ``stop`` 被置位。

        **批次级异常不终止循环** —— 数据库瞬时故障不该让恢复能力永久停摆；
        异常被记进日志，下一轮继续（每轮都留下 ``logger.exception`` 的现场）。

        :param stop: 停止信号；``None`` 表示**永不主动停止**
            （由调用方取消本协程来终止）。
        """
        while stop is None or not stop.is_set():
            try:
                result = await self.run_once()
            except Exception:
                logger.exception("恢复扫描轮次失败（下一轮继续）")
            else:
                if result.candidates:
                    logger.info(
                        "恢复扫描：命中 %d 个待恢复 Task，登记 %d 条恢复请求",
                        result.candidates,
                        result.requested,
                    )
            if stop is None:
                await asyncio.sleep(self._interval_seconds)
                continue
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._interval_seconds)
                return
            except TimeoutError:
                pass
