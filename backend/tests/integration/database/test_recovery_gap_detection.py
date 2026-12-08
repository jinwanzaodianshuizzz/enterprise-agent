"""缺口检测的集成测试（Phase 2.0d · 切片 D · EA-2D0-T06）。

覆盖 ADR-0044 D11 的行为（**真实 PostgreSQL**）：

1. ``SUCCEEDED`` 且**无** assistant 消息 ⇒ 检出 + **有** ``ERROR`` 事件；
2. ``SUCCEEDED`` 且**有** assistant 消息 ⇒ **不告警**；
3. 非 ``SUCCEEDED`` 终态 ⇒ **不告警**；
4. **不补消息** —— 告警后**没有**多出 assistant 消息；
5. **不重复刷屏** —— 连续两轮检测 ⇒ **只发一条**事件。

真实 PostgreSQL，**不 mock** 数据语义。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import enterprise_agent.application.orm_registry  # noqa: F401 —— 登记全部业务表
from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.runtime.event.types import AgentEventType
from enterprise_agent.runtime.message.models import AgentMessage, MessageRole
from enterprise_agent.runtime.message.repository import MessageRepository
from enterprise_agent.runtime.recovery.gap_detection import GapDetector
from enterprise_agent.runtime.task.models import AgentTask, TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository

from .repo_helpers import (
    seed_config_snapshot,
    seed_session,
    seed_task,
    seed_tenant,
    seed_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 判定基准时刻 —— 固定值。
判定时刻 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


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


async def _造任务(
    工厂: async_sessionmaker[AsyncSession],
    *,
    状态: str = TaskStatus.SUCCEEDED.value,
    停滞秒数: float = 3600.0,
) -> tuple[uuid.UUID, uuid.UUID]:
    """造一个 Task（状态与停滞时长可控），返回 ``(task_id, tenant_id)``。"""
    async with transaction(工厂) as 会话:
        租户 = await seed_tenant(会话)
        用户 = await seed_user(会话, 租户)
        快照 = await seed_config_snapshot(会话, 租户)
        会话记录 = await seed_session(会话, 租户, user=用户)
        任务 = await seed_task(
            会话, 租户, user=用户, agent_session=会话记录, snapshot=快照
        )
        task_id = 任务.id
        tenant_id = 租户.id

    async with transaction(工厂) as 会话:
        await 会话.execute(
            update(AgentTask).where(AgentTask.id == task_id).values(status=状态)
        )
        await 会话.execute(
            update(AgentTask)
            .where(AgentTask.id == task_id)
            .values(updated_at=判定时刻 - timedelta(seconds=停滞秒数))
        )
    return task_id, tenant_id


async def _加助手消息(
    工厂: async_sessionmaker[AsyncSession], *, task_id: uuid.UUID
) -> None:
    """给 Task 补一条 assistant 消息。"""
    from .repo_helpers import seed_session as _seed_session  # noqa: F401 —— 占位

    async with transaction(工厂) as 会话:
        from sqlalchemy import select as _select

        结果 = await 会话.execute(
            _select(AgentTask).where(AgentTask.id == task_id)
        )
        任务 = 结果.scalar_one()
        消息 = AgentMessage(
            tenant_id=任务.tenant_id,
            session_id=任务.session_id,
            role=MessageRole.ASSISTANT.value,
            content="答案",
            seq=1,
            task_id=task_id,
        )
        会话.add(消息)


def _检测器(事件: _假事件出口 | None = None) -> GapDetector:
    return GapDetector(
        tasks=TaskRepository(),
        messages=MessageRepository(),
        events=事件,  # type: ignore[arg-type]
        min_stalled_seconds=60.0,
    )


# --------------------------------------------------------------------------------------
# 检出与告警
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_成功但无助手消息则告警(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``SUCCEEDED`` 且无 assistant 消息 ⇒ 检出 + 发 ``ERROR`` 事件。"""
    task_id, _ = await _造任务(standalone_session_factory)
    事件出口 = _假事件出口()
    检测器 = _检测器(事件出口)

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 检测器.detect(会话, now=判定时刻)

    assert 结果.gaps == (task_id,)
    assert 结果.alerted == 1
    assert len(事件出口.已发布) == 1
    _, 事件类型, 载荷 = 事件出口.已发布[0]
    assert 事件类型 == AgentEventType.ERROR.value
    assert 载荷["task_id"] == str(task_id)


@pytest.mark.asyncio
async def test_有助手消息则不告警(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``SUCCEEDED`` 且**有** assistant 消息 ⇒ **不告警**。"""
    task_id, _ = await _造任务(standalone_session_factory)
    await _加助手消息(standalone_session_factory, task_id=task_id)
    事件出口 = _假事件出口()
    检测器 = _检测器(事件出口)

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 检测器.detect(会话, now=判定时刻)

    assert 结果.gaps == ()
    assert 事件出口.已发布 == []


@pytest.mark.asyncio
async def test_非成功终态不告警(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``FAILED`` 的 Task ⇒ **不告警**（缺口只针对「成功却没答案」）。"""
    await _造任务(standalone_session_factory, 状态=TaskStatus.FAILED.value)
    事件出口 = _假事件出口()
    检测器 = _检测器(事件出口)

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 检测器.detect(会话, now=判定时刻)

    assert 结果.gaps == ()
    assert 事件出口.已发布 == []


@pytest.mark.asyncio
async def test_不补消息(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """告警**不补** assistant 消息 —— 原答案不可恢复，补一条假的会污染历史。"""
    task_id, _ = await _造任务(standalone_session_factory)
    检测器 = _检测器(_假事件出口())

    async with transaction(standalone_session_factory) as 会话:
        await 检测器.detect(会话, now=判定时刻)

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 会话.execute(
            select(AgentMessage).where(AgentMessage.task_id == task_id)
        )
        assert list(结果.scalars().all()) == []


@pytest.mark.asyncio
async def test_同一任务不重复告警(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """连续两轮检测 ⇒ **只发一条**事件（不刷屏）。"""
    await _造任务(standalone_session_factory)
    事件出口 = _假事件出口()
    检测器 = _检测器(事件出口)

    async with transaction(standalone_session_factory) as 会话:
        第一轮 = await 检测器.detect(会话, now=判定时刻)
    async with transaction(standalone_session_factory) as 会话:
        第二轮 = await 检测器.detect(会话, now=判定时刻)

    assert 第一轮.alerted == 1
    # 第二轮仍**检出**（缺口还在），但**不再发事件**。
    assert 第二轮.gaps != ()
    assert 第二轮.alerted == 0
    assert len(事件出口.已发布) == 1


@pytest.mark.asyncio
async def test_刚成功的任务不告警(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """停滞**未超**门槛 ⇒ 不告警。

    Task 刚成功时 assistant 消息可能**还在途**（先推进状态、后落消息）；
    不设门槛会把正常形态误报成缺口。
    """
    await _造任务(standalone_session_factory, 停滞秒数=1.0)
    事件出口 = _假事件出口()
    检测器 = _检测器(事件出口)

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 检测器.detect(会话, now=判定时刻)

    assert 结果.gaps == ()
    assert 事件出口.已发布 == []
