"""恢复扫描与调度的单元测试（Phase 2.0d · 切片 D · EA-2D0-T04）。

覆盖**不依赖数据库**的那部分纪律：

1. **构造期护栏** —— 宽限期 / 周期 / 批量大小非法 ⇒ **构造期**即拒绝；
2. **判定与执行分离** —— 扫描器**不 import** 事件仓储
   （守卫规则十一的镜像）；
3. **Scheduler 只编排** —— 它不持有判定逻辑，只调扫描器；
4. **周期循环的停止语义** —— ``stop`` 置位后循环退出；
5. **批次级异常不终止循环** —— 一轮失败不影响下一轮。

**判定逻辑本身**（条件 A / B、有效租约的定义）由
``tests/integration/database/test_recovery_scan.py`` 在**真实 PostgreSQL** 上
承担 —— 那些判据强依赖数据语义（``released_at`` / ``expires_at`` /
``updated_at``），假件测不出真东西。
"""

from __future__ import annotations

import ast
import asyncio
import uuid
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.recovery.scan import (
    RecoveryCandidate,
    RecoveryReason,
    RecoveryScanner,
)
from enterprise_agent.runtime.scheduler.scheduler import RecoveryScheduler

pytestmark = [pytest.mark.unit]


class _假事件出口:
    """假的事件出口 —— 记录发布过的事件。"""

    def __init__(self) -> None:
        self.已发布: list[tuple[str, str, dict[str, Any]]] = []

    async def publish(
        self,
        task_id: str,
        event_type: str,
        payload: dict[str, Any] | None,
        run_id: str | None = None,
    ) -> Any:
        self.已发布.append((task_id, event_type, payload or {}))
        return None


class _假扫描器:
    """假的扫描器 —— 只记录调用次数与返回值。"""

    def __init__(self, *, 命中数: int = 0, 登记数: int = 0, 抛错: bool = False) -> None:
        self.命中数 = 命中数
        self.登记数 = 登记数
        self.抛错 = 抛错
        self.轮次 = 0

    async def scan_and_request(
        self, session: AsyncSession, *, limit: int = 100, now: Any = None
    ) -> tuple[list[Any], int]:
        """返回本轮「命中对象」与「新登记数」。"""
        self.轮次 += 1
        if self.抛错:
            raise RuntimeError("模拟数据库故障")
        return [object()] * self.命中数, self.登记数


class _固定作用域(AbstractAsyncContextManager[AsyncSession]):
    """固定产出会话的异步上下文管理器。"""

    def __init__(self, 会话: AsyncSession) -> None:
        self._会话 = 会话

    async def __aenter__(self) -> AsyncSession:
        return self._会话

    async def __aexit__(self, *exc: object) -> None:
        return None


def _作用域(会话: AsyncSession) -> Any:
    def _取() -> AbstractAsyncContextManager[AsyncSession]:
        return _固定作用域(会话)

    return _取


_假会话 = cast(AsyncSession, object())


# --------------------------------------------------------------------------------------
# 构造期护栏
# --------------------------------------------------------------------------------------


def test_宽限期必须为正() -> None:
    """宽限期非法 ⇒ **构造期**即拒绝（不留到运行期）。"""
    with pytest.raises(ValueError):
        RecoveryScanner(grace_period_seconds=0.0)
    with pytest.raises(ValueError):
        RecoveryScanner(grace_period_seconds=-1.0)


def test_扫描周期必须为正() -> None:
    """扫描周期非法 ⇒ **构造期**即拒绝。"""
    with pytest.raises(ValueError):
        RecoveryScheduler(write_scope=_作用域(_假会话), interval_seconds=0.0)


def test_批量大小必须为正() -> None:
    """批量大小非法 ⇒ **构造期**即拒绝。"""
    with pytest.raises(ValueError):
        RecoveryScheduler(write_scope=_作用域(_假会话), batch_size=0)


# --------------------------------------------------------------------------------------
# 判定与执行分离
# --------------------------------------------------------------------------------------


def test_扫描器不import事件仓储() -> None:
    """``runtime/recovery/`` **不得** import 事件仓储（守卫规则十一的镜像）。

    恢复动作发事件**经** ``EventPort``，不直接写 ``runtime/event/repository.py``。
    """
    路径 = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "enterprise_agent"
        / "runtime"
        / "recovery"
        / "scan.py"
    )
    树 = ast.parse(路径.read_text(encoding="utf-8"))

    模块名: list[str] = []
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Import):
            模块名.extend(别名.name for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom):
            assert 节点.module is not None
            模块名.append(节点.module)

    assert not any("event.repository" in 名称 for 名称 in 模块名), 模块名


def test_扫描器不importLangGraph() -> None:
    """``runtime/`` 不得 import ``langgraph``（守卫规则十二）。

    读 Checkpointer 实际状态必须由**组合层**发起。
    """
    路径 = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "enterprise_agent"
        / "runtime"
        / "recovery"
        / "scan.py"
    )
    文本 = 路径.read_text(encoding="utf-8")

    assert "langgraph" not in 文本


# --------------------------------------------------------------------------------------
# Scheduler 编排
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_调度器跑一轮并返回结果() -> None:
    """跑一轮 ⇒ 返回「命中数」与「新登记数」。"""
    扫描器 = _假扫描器(命中数=2, 登记数=1)
    调度器 = RecoveryScheduler(
        scanner=cast(Any, 扫描器),
        write_scope=_作用域(_假会话),
        interval_seconds=0.01,
    )

    结果 = await 调度器.run_once()

    assert 结果.candidates == 2
    assert 结果.requested == 1
    assert 扫描器.轮次 == 1


@pytest.mark.asyncio
async def test_停止信号置位后循环退出() -> None:
    """``stop`` 置位 ⇒ 循环**退出**（不空转）。"""
    扫描器 = _假扫描器()
    调度器 = RecoveryScheduler(
        scanner=cast(Any, 扫描器),
        write_scope=_作用域(_假会话),
        interval_seconds=0.01,
    )
    停止 = asyncio.Event()
    停止.set()

    await asyncio.wait_for(调度器.run(stop=停止), timeout=2)

    assert 扫描器.轮次 <= 1


@pytest.mark.asyncio
async def test_批次级异常不终止循环() -> None:
    """一轮失败 ⇒ **下一轮继续**（恢复能力不因一次抖动永久停摆）。"""
    扫描器 = _假扫描器(抛错=True)
    调度器 = RecoveryScheduler(
        scanner=cast(Any, 扫描器),
        write_scope=_作用域(_假会话),
        interval_seconds=0.01,
    )
    停止 = asyncio.Event()

    async def _数到三轮() -> None:
        while 扫描器.轮次 < 3:
            await asyncio.sleep(0.01)
        停止.set()

    await asyncio.wait_for(
        asyncio.gather(调度器.run(stop=停止), _数到三轮()),
        timeout=5,
    )

    assert 扫描器.轮次 >= 3


# --------------------------------------------------------------------------------------
# 判定出待恢复时发事件（规格 §6.4 / ADR-0044 D16）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_判定出待恢复发事件() -> None:
    """判定命中 ⇒ 发一条 ``EXECUTION_PROGRESS``（恢复过程**可观察**）。"""
    from enterprise_agent.runtime.event.types import AgentEventType

    事件出口 = _假事件出口()
    扫描器 = RecoveryScanner(
        grace_period_seconds=60.0,
        events=cast(Any, 事件出口),
    )

    候选 = RecoveryCandidate(
        task=cast(Any, _假任务()), attempt=1, reason=RecoveryReason.NO_VALID_LEASE
    )
    await 扫描器._publish_detected(cast(AsyncSession, object()), candidate=候选)

    assert len(事件出口.已发布) == 1
    _, 事件类型, 载荷 = 事件出口.已发布[0]
    assert 事件类型 == AgentEventType.EXECUTION_PROGRESS.value
    assert 载荷["reason"] == "RECOVERY_DETECTED"


@pytest.mark.asyncio
async def test_无事件出口时不发事件() -> None:
    """**没有**事件出口 ⇒ 不发（事件是观测数据，缺它不影响判定）。"""
    扫描器 = RecoveryScanner(grace_period_seconds=60.0)

    候选 = RecoveryCandidate(
        task=cast(Any, _假任务()), attempt=1, reason=RecoveryReason.NO_VALID_LEASE
    )
    await 扫描器._publish_detected(cast(AsyncSession, object()), candidate=候选)


def _假任务() -> Any:
    """造一个最小 Task 值对象（判定只需要它的 ``id``）。"""

    class _任务:
        id = uuid.uuid4()

    return _任务()
