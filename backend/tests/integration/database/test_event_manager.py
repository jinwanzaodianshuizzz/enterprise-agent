"""Event Manager 的集成测试（Phase 2.0c · 切片 C · EA-2C0-T02）。

**真 PostgreSQL** —— 事件落库、``seq`` 分配的唯一约束、事务边界
都要真的过一遍数据库（替身证明不了「撞唯一约束」这类事）。

覆盖四件事：

1. **落库且 ``seq`` 严格递增**（验收 A1）；
2. **非法 ``event_type`` 挡在写库之前** —— 表里**无新行**（验收 A2）；
3. **通知失败不影响落库** —— Redis 是加速器不是事实来源（验收 A21）；
4. **未装配通知器时同样落库**（验收 A21）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 导入即把业务表登记进共享 MetaData。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.application.config.models import (
    AgentConfig,
    ConfigRevision,
    ConfigScope,
    ConfigSnapshot,
    ConfigStatus,
    ConfigType,
)
from enterprise_agent.application.iam.models import UserStatus
from enterprise_agent.application.iam.repository import TenantRepository, UserRepository
from enterprise_agent.runtime.errors import EventTypeError
from enterprise_agent.runtime.event.manager import EventManager
from enterprise_agent.runtime.event.models import AgentEvent
from enterprise_agent.runtime.session.models import AgentSession
from enterprise_agent.runtime.task.models import AgentTask

pytestmark = [pytest.mark.integration, pytest.mark.database]


async def _建配置链(session: AsyncSession, *, 租户id: uuid.UUID) -> ConfigSnapshot:
    """造出**已发布**的配置三级链（Task 的 ``config_snapshot_id`` 是必填外键）。"""
    配置 = AgentConfig(
        tenant_id=None,
        scope=ConfigScope.GLOBAL.value,
        config_type=ConfigType.AGENT_RUNTIME.value,
        name=f"事件测试配置-{uuid.uuid4().hex[:8]}",
        status=ConfigStatus.PUBLISHED.value,
    )
    session.add(配置)
    await session.flush()

    修订 = ConfigRevision(
        config_id=配置.id,
        revision_no=1,
        config_content={"model_name": "fake-model"},
        status=ConfigStatus.PUBLISHED.value,
        published_at=datetime.now(UTC),
    )
    session.add(修订)
    await session.flush()

    快照 = ConfigSnapshot(
        tenant_id=租户id,
        config_id=配置.id,
        revision_id=修订.id,
        config_version=1,
        config_content={"model_name": "fake-model"},
        content_hash="hash-" + uuid.uuid4().hex[:16],
        published_at=datetime.now(UTC),
    )
    session.add(快照)
    await session.flush()
    return 快照


@pytest_asyncio.fixture
async def 事件环境(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """造出租户 / 用户 / 会话 / Task（事件的归属行）。"""
    租户仓储 = TenantRepository()
    用户仓储 = UserRepository()

    async with standalone_session_factory() as 会话:
        租户 = await 租户仓储.create(会话, code="acme", name="Acme 公司")
        用户 = await 用户仓储.create(
            会话,
            tenant_id=租户.id,
            username="alice",
            display_name="爱丽丝",
            password_hash="x",
            status=UserStatus.ACTIVE.value,
        )
        会话行 = AgentSession(
            tenant_id=租户.id,
            thread_id=uuid.uuid4(),
            title="事件测试会话",
            created_by=用户.id,
        )
        会话.add(会话行)
        await 会话.flush()
        快照 = await _建配置链(会话, 租户id=租户.id)

        任务 = AgentTask(
            tenant_id=租户.id,
            session_id=会话行.id,
            user_id=用户.id,
            status="QUEUED",
            input_payload={"query": "查记录"},
            config_snapshot_id=快照.id,
        )
        会话.add(任务)
        await 会话.commit()

    return {
        "factory": standalone_session_factory,
        "tenant_id": 租户.id,
        "session_id": 会话行.id,
        "task_id": 任务.id,
    }


class _会炸的通知器:
    """一个**总是失败**的通知器 —— 模拟 Redis 不可用。"""

    async def publish(self, channel: str, message: str) -> None:
        """永远抛错。"""
        raise RuntimeError("Redis 挂了")


async def _事件行数(环境: dict[str, Any]) -> int:
    """统计该 Task 的事件行数。"""
    async with 环境["factory"]() as 会话:
        结果 = await 会话.execute(
            select(func.count())
            .select_from(AgentEvent)
            .where(AgentEvent.task_id == 环境["task_id"])
        )
        return int(结果.scalar_one())


@pytest.mark.asyncio
async def test_事件落库且序号严格递增(事件环境: dict[str, Any]) -> None:
    """连发三条 → ``seq`` 严格递增、无重复（验收 A1）。"""
    管理器 = EventManager(session_factory=事件环境["factory"])
    任务id = str(事件环境["task_id"])

    结果 = [await 管理器.publish(任务id, "TASK_STARTED", {}) for _ in range(3)]

    assert [项.seq for 项 in 结果] == [1, 2, 3]
    assert await _事件行数(事件环境) == 3


@pytest.mark.asyncio
async def test_非法事件类型被挡在写库之前(事件环境: dict[str, Any]) -> None:
    """非法 ``event_type`` → 抛错，且**表里无新行**（验收 A2）。"""
    管理器 = EventManager(session_factory=事件环境["factory"])

    with pytest.raises(EventTypeError):
        await 管理器.publish(str(事件环境["task_id"]), "NOT_A_REAL_TYPE", {})

    assert await _事件行数(事件环境) == 0


@pytest.mark.asyncio
async def test_通知失败不影响落库(事件环境: dict[str, Any]) -> None:
    """Redis 通知失败 → 事件**照落 PG**（验收 A21 / 规格 D4）。"""
    管理器 = EventManager(
        session_factory=事件环境["factory"], notifier=_会炸的通知器()
    )

    结果 = await 管理器.publish(str(事件环境["task_id"]), "TASK_STARTED", {})

    assert 结果.seq == 1
    assert await _事件行数(事件环境) == 1


@pytest.mark.asyncio
async def test_未装配通知器时同样落库(事件环境: dict[str, Any]) -> None:
    """**Redis 未装配** → 通知逻辑整体跳过，事件仍落 PG（验收 A21）。"""
    管理器 = EventManager(session_factory=事件环境["factory"])

    结果 = await 管理器.publish(str(事件环境["task_id"]), "TASK_STARTED", {})

    assert 结果.seq == 1
    assert await _事件行数(事件环境) == 1


@pytest.mark.asyncio
async def test_事件归属由任务行反查(事件环境: dict[str, Any]) -> None:
    """``tenant_id`` / ``session_id`` **由 Task 行反查** —— 调用方无从干预。"""
    管理器 = EventManager(session_factory=事件环境["factory"])

    await 管理器.publish(str(事件环境["task_id"]), "TASK_STARTED", {})

    async with 事件环境["factory"]() as 会话:
        结果 = await 会话.execute(
            select(AgentEvent).where(AgentEvent.task_id == 事件环境["task_id"])
        )
        行 = 结果.scalars().all()

    assert len(行) == 1
    assert 行[0].tenant_id == 事件环境["tenant_id"]
    assert 行[0].session_id == 事件环境["session_id"]


# --------------------------------------------------------------------------------------
# 事件仓储的补发查询（票面 T02 4.6 / 规格 §8.4）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_补发查询只返回游标之后的事件(事件环境: dict[str, Any]) -> None:
    """``list_by_task_after`` —— **只**返回 ``seq > after_seq`` 的事件，按 ``seq`` 升序。"""
    from enterprise_agent.runtime.event.repository import EventRepository

    管理器 = EventManager(session_factory=事件环境["factory"])
    任务id = str(事件环境["task_id"])
    for _ in range(3):
        await 管理器.publish(任务id, "TASK_STARTED", {})

    async with 事件环境["factory"]() as 会话:
        全部 = await EventRepository().list_by_task_after(
            会话, task_id=事件环境["task_id"], after_seq=0
        )
        后两条 = await EventRepository().list_by_task_after(
            会话, task_id=事件环境["task_id"], after_seq=1
        )
        没有 = await EventRepository().list_by_task_after(
            会话, task_id=事件环境["task_id"], after_seq=99
        )

    assert [记录.seq for 记录 in 全部] == [1, 2, 3]
    assert [记录.seq for 记录 in 后两条] == [2, 3]
    assert 没有 == []


@pytest.mark.asyncio
async def test_补发查询受limit截断(事件环境: dict[str, Any]) -> None:
    """``limit`` 是**单次拉取上限** —— 超出部分留给下一次拉。"""
    from enterprise_agent.runtime.event.repository import EventRepository

    管理器 = EventManager(session_factory=事件环境["factory"])
    任务id = str(事件环境["task_id"])
    for _ in range(3):
        await 管理器.publish(任务id, "TASK_STARTED", {})

    async with 事件环境["factory"]() as 会话:
        截断 = await EventRepository().list_by_task_after(
            会话, task_id=事件环境["task_id"], after_seq=0, limit=2
        )

    assert [记录.seq for 记录 in 截断] == [1, 2]
