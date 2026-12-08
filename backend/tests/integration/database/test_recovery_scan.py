"""恢复扫描与判定的集成测试（Phase 2.0d · 切片 D · EA-2D0-T04）。

覆盖 ADR-0044 D6 / D8 的判定行为（**真实 PostgreSQL**）：

1. **条件 A** —— ``RUNNING`` / ``RETRYING`` 且**无有效租约**且停滞超期 ⇒ 命中；
2. **有效租约的定义** —— ``released_at IS NULL AND expires_at > now()``；
   **已 release 但未到期**的租约**不算数**（优雅停机形态，D6 的核心）；
3. **条件 B** —— ``QUEUED`` 且派发事件**不在** ``PENDING`` / ``RETRYING``
   且停滞超期 ⇒ 命中；
4. **条件 B 的排除** —— 派发事件仍在 ``PENDING`` / ``RETRYING`` ⇒ **不命中**；
5. **停滞未超期** ⇒ **不命中**；
6. **终态 Task** ⇒ **不命中**；
7. **登记** ⇒ 产生一条 ``TASK_RECOVERY_REQUESTED`` 事件，幂等键为
   ``recovery:{task_id}:{attempt}``；
8. **幂等** —— 再次扫描**不重复登记**。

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
from enterprise_agent.runtime.messaging.contracts import OutboxEventType
from enterprise_agent.runtime.outbox.models import OutboxEvent, OutboxStatus
from enterprise_agent.runtime.outbox.repository import OutboxRepository
from enterprise_agent.runtime.recovery.scan import RecoveryReason, RecoveryScanner
from enterprise_agent.runtime.run.repository import RunRepository
from enterprise_agent.runtime.task.models import AgentTask, TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository
from enterprise_agent.runtime.worker.lease_manager import LeaseManager, WorkerIdentity
from enterprise_agent.runtime.worker.models import WorkerLease
from enterprise_agent.runtime.worker.repository import WorkerLeaseRepository

from .repo_helpers import seed_config_snapshot, seed_session, seed_task, seed_tenant, seed_user

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 宽限期（秒）—— 测试里取小值，避免真的等。
宽限期 = 60.0

#: 判定基准时刻 —— 固定值，让「停滞超期」可复现。
判定时刻 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


async def _造任务(
    工厂: async_sessionmaker[AsyncSession],
    *,
    状态: str,
    停滞秒数: float = 3600.0,
) -> tuple[uuid.UUID, uuid.UUID]:
    """造一个 Task（**状态 + 停滞时长**可控），返回 ``(task_id, tenant_id)``。"""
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

    # **状态与 updated_at** —— `updated_at` 由 ORM 的 onupdate 维护，
    # 这里用 Core 层 update 直接改（状态推进会刷新它）。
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


async def _造租约(
    工厂: async_sessionmaker[AsyncSession],
    *,
    task_id: uuid.UUID,
    tenant_id: uuid.UUID,
    已释放: bool,
    剩余秒数: float,
    到期时刻: datetime | None = None,
) -> None:
    """给 Task 造一条租约（**已释放与否**、**剩余时长**可控）。

    **走真实的 ``LeaseManager.acquire``** —— 租约的 ``worker_id`` 有指向
    ``runtime.worker`` 的外键，手工塞一个随机 UUID 会被拒；
    由 LeaseManager 申请可顺带建好 Worker 行。

    :param 到期时刻: 显式的 ``expires_at``；``None`` 时用
        ``LeaseManager`` 按真实时钟算出的值。
    """
    管理器 = LeaseManager(
        WorkerIdentity(
            pool_type="agent",
            instance_id=f"恢复扫描-{uuid.uuid4()}",
            hostname="test",
            max_concurrency=1,
        )
    )
    async with transaction(工厂) as 会话:
        凭证 = await 管理器.acquire(
            会话, tenant_id=tenant_id, task_id=task_id, ttl_seconds=剩余秒数
        )

    if 已释放 or 到期时刻 is not None:
        async with transaction(工厂) as 会话:
            赋值: dict[str, Any] = {}
            if 已释放:
                赋值["released_at"] = datetime.now(UTC)
            if 到期时刻 is not None:
                赋值["expires_at"] = 到期时刻
            await 会话.execute(
                update(WorkerLease)
                .where(WorkerLease.id == 凭证.lease_id)
                .values(**赋值)
            )


async def _登记派发事件(
    工厂: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    状态: str,
) -> None:
    """给 Task 登记一条派发事件（``TASK_CREATED``），状态可控。"""
    仓储 = OutboxRepository()
    async with transaction(工厂) as 会话:
        记录 = await 仓储.append(
            会话,
            tenant_id=tenant_id,
            aggregate_type="task",
            aggregate_id=task_id,
            event_type=OutboxEventType.TASK_CREATED.value,
            routing_key="task.created",
            payload={"占位": True},
            idempotency_key=f"dispatch:{task_id}",
        )
        if 状态 != OutboxStatus.PENDING.value:
            await 会话.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id == 记录.id)
                .values(status=状态)
            )


def _扫描器(宽限期秒数: float = 宽限期) -> RecoveryScanner:
    return RecoveryScanner(
        tasks=TaskRepository(),
        runs=RunRepository(),
        leases=WorkerLeaseRepository(),
        outbox=OutboxRepository(),
        grace_period_seconds=宽限期秒数,
    )


# --------------------------------------------------------------------------------------
# 条件 A —— 执行权失效型
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_无有效租约且停滞超期则命中(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``RUNNING`` + 无有效租约 + 停滞超期 ⇒ 命中条件 A。"""
    task_id, _tenant_id = await _造任务(
        standalone_session_factory, 状态=TaskStatus.RUNNING.value
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert [c.task.id for c in candidates] == [task_id]
    assert candidates[0].reason == RecoveryReason.NO_VALID_LEASE


@pytest.mark.asyncio
async def test_有有效租约则不命中(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """**还有人在持有执行权** ⇒ 不判定（验收 A3）。"""
    task_id, tenant_id = await _造任务(
        standalone_session_factory, 状态=TaskStatus.RUNNING.value
    )
    await _造有效租约(standalone_session_factory, task_id=task_id, tenant_id=tenant_id)
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert candidates == []


@pytest.mark.asyncio
async def test_已释放但未到期的租约不算有效(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """**优雅停机形态** —— 租约已正常释放但 ``expires_at`` 仍在未来。

    按「租约未过期」判会**漏掉整整一类**（ADR-0044 D6 的核心）。
    """
    task_id, tenant_id = await _造任务(
        standalone_session_factory, 状态=TaskStatus.RUNNING.value
    )
    await _造租约(
        standalone_session_factory,
        task_id=task_id,
        tenant_id=tenant_id,
        已释放=True,
        剩余秒数=3600.0,
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert [c.task.id for c in candidates] == [task_id]


@pytest.mark.asyncio
async def test_租约判定与停滞判定用同一个时刻(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """租约有效性按**注入的参考时刻**判，不是按真实时钟。

    **为什么这条能分辨两个时钟** —— 租约的 ``expires_at`` 被放在
    「判定时刻」与「真实当前时刻」**之间**：

    * 按**判定时刻**看 ⇒ 租约**还有效** ⇒ Task **不该**被判定；
    * 按**真实时钟**看 ⇒ 租约**已过期** ⇒ Task **该**被判定。

    **一次判定里的两个判据必须用同一个时刻** —— 否则边界上的 Task
    会得到**自相矛盾**的结论（按时刻 A 算它停滞超期，按时刻 B 算它
    还有有效租约），且结论取决于实现细节而非业务事实。
    """
    task_id, tenant_id = await _造任务(
        standalone_session_factory, 状态=TaskStatus.RUNNING.value
    )
    # **到期时刻落在判定时刻与真实时钟之间** ——
    await _造租约(
        standalone_session_factory,
        task_id=task_id,
        tenant_id=tenant_id,
        已释放=False,
        剩余秒数=3600.0,
        到期时刻=判定时刻 + timedelta(days=180),
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert candidates == [], "租约判定没用注入的参考时刻"


@pytest.mark.asyncio
async def test_停滞未超期则不命中(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """停滞**未超**宽限期 ⇒ 不判定。"""
    await _造任务(
        standalone_session_factory, 状态=TaskStatus.RUNNING.value, 停滞秒数=10.0
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert candidates == []


@pytest.mark.asyncio
async def test_终态任务不命中(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """终态 Task（``SUCCEEDED``）⇒ **不判定**。"""
    await _造任务(standalone_session_factory, 状态=TaskStatus.SUCCEEDED.value)
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert candidates == []


# --------------------------------------------------------------------------------------
# 条件 B —— 派发丢失型
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_派发事件终态失败则命中(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``QUEUED`` + 派发事件已终态失败 + 停滞超期 ⇒ 命中条件 B。"""
    task_id, tenant_id = await _造任务(
        standalone_session_factory, 状态=TaskStatus.QUEUED.value
    )
    await _登记派发事件(
        standalone_session_factory,
        tenant_id=tenant_id,
        task_id=task_id,
        状态=OutboxStatus.FAILED.value,
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert [c.task.id for c in candidates] == [task_id]
    assert candidates[0].reason == RecoveryReason.DISPATCH_MISSING


@pytest.mark.asyncio
async def test_派发事件仍在途则不命中(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """派发事件仍在 ``PENDING`` ⇒ **不判定**（验收 A4 —— 排除逻辑）。"""
    task_id, tenant_id = await _造任务(
        standalone_session_factory, 状态=TaskStatus.QUEUED.value
    )
    await _登记派发事件(
        standalone_session_factory,
        tenant_id=tenant_id,
        task_id=task_id,
        状态=OutboxStatus.PENDING.value,
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert candidates == []


@pytest.mark.asyncio
async def test_派发事件在退避重试中则不命中(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """派发事件处于 ``RETRYING``（退避重投）⇒ **不判定**。

    它**还在路上**，不是「派发丢失」。
    """
    task_id, tenant_id = await _造任务(
        standalone_session_factory, 状态=TaskStatus.QUEUED.value
    )
    await _登记派发事件(
        standalone_session_factory,
        tenant_id=tenant_id,
        task_id=task_id,
        状态=OutboxStatus.RETRYING.value,
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert candidates == []


@pytest.mark.asyncio
async def test_完全没有派发事件则命中(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """**没有派发事件** ⇒ 派发丢了 ⇒ 命中条件 B。"""
    task_id, _ = await _造任务(
        standalone_session_factory, 状态=TaskStatus.QUEUED.value
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)

    assert [c.task.id for c in candidates] == [task_id]


# --------------------------------------------------------------------------------------
# 登记恢复请求
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_登记恢复请求事件(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """命中 ⇒ 登记一条 ``TASK_RECOVERY_REQUESTED`` 事件，幂等键形状正确。"""
    task_id, tenant_id = await _造任务(
        standalone_session_factory, 状态=TaskStatus.RUNNING.value
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)
        assert len(candidates) == 1
        新登记 = await 扫描器.request_recovery(会话, candidate=candidates[0])

    assert 新登记 is True

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 会话.execute(
            select(OutboxEvent).where(
                OutboxEvent.tenant_id == tenant_id,
                OutboxEvent.event_type
                == OutboxEventType.TASK_RECOVERY_REQUESTED.value,
            )
        )
        事件们 = list(结果.scalars().all())

    assert len(事件们) == 1
    事件 = 事件们[0]
    assert 事件.routing_key == "task.recovery"
    assert 事件.aggregate_id == task_id
    assert 事件.idempotency_key == f"recovery:{task_id}:0"


@pytest.mark.asyncio
async def test_幂等命中不重复登记(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """再次登记 ⇒ **不产生第二条**（幂等键命中返回既有事件）。"""
    await _造任务(standalone_session_factory, 状态=TaskStatus.RUNNING.value)
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        candidates = await 扫描器.scan(会话, now=判定时刻)
        第一次 = await 扫描器.request_recovery(会话, candidate=candidates[0])
        第二次 = await 扫描器.request_recovery(会话, candidate=candidates[0])

    assert 第一次 is True
    assert 第二次 is False


@pytest.mark.asyncio
async def test_扫描不改变任何状态(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """**判定是只读的** —— 扫描前后 Task 状态不变（规格 §11.2）。"""
    task_id, _ = await _造任务(
        standalone_session_factory, 状态=TaskStatus.RUNNING.value
    )
    扫描器 = _扫描器()

    async with transaction(standalone_session_factory) as 会话:
        await 扫描器.scan(会话, now=判定时刻)

    async with transaction(standalone_session_factory) as 会话:
        from enterprise_agent.runtime.task.models import AgentTask

        结果 = await 会话.execute(
            select(AgentTask.status).where(AgentTask.id == task_id)
        )
        assert 结果.scalar_one() == TaskStatus.RUNNING.value


async def _造有效租约(
    工厂: async_sessionmaker[AsyncSession],
    *,
    task_id: uuid.UUID,
    tenant_id: uuid.UUID,
) -> None:
    """造一条**有效**租约（未释放、未过期）。"""
    await _造租约(
        工厂, task_id=task_id, tenant_id=tenant_id, 已释放=False, 剩余秒数=3600.0
    )
