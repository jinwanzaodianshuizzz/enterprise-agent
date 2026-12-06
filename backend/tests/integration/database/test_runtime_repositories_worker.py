"""Worker / 投递侧 Repository 的集成测试
（Phase 0.5C-01 · EA-05C01-T06 · Issue #22）。

覆盖工单要求的四组要点：

1. **Outbox 同事务（核心）**：写 Task 状态 + 写 Outbox 事件落在**同一个**
   ``transaction()`` 内；**Outbox 写失败 → Task 状态一并回滚**
   （用**真实外键约束**制造失败，不 mock）。
2. **``fencing_token``**：模型**无** ``server_default``；序列取值由调用方
   显式取得后写入成功。
3. **``execution_checkpoint_ref``**：字段集合**不含 Graph State 承载列**
   （结构断言）。
4. 其余同 T05：读写正确、找不到行为、事务边界协作、条件更新按受影响行数。

真实 PostgreSQL，**不 mock** 约束行为。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 导入即把 13 张业务表登记进共享 MetaData —— 跨 Schema 外键的目标表
# 必须已登记，否则 flush 时抛 NoReferencedTableError。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.runtime.checkpoint.repository import (
    CheckpointRefRecord,
    CheckpointRefRepository,
    CheckpointRunRefRepository,
)
from enterprise_agent.runtime.messaging.contracts import OutboxEventType
from enterprise_agent.runtime.outbox.models import OutboxStatus
from enterprise_agent.runtime.outbox.repository import OutboxRepository
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository
from enterprise_agent.runtime.worker.models import WorkerLease, WorkerStatus
from enterprise_agent.runtime.worker.repository import (
    WorkerLeaseRepository,
    WorkerRepository,
    next_fencing_token,
)

from .repo_helpers import (
    seed_config_snapshot,
    seed_run,
    seed_session,
    seed_task,
    seed_tenant,
    seed_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.database]


# --------------------------------------------------------------------------------------
# Worker Repository
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_Worker仓储读写与按实例号查找(db_session: AsyncSession) -> None:
    """登记 Worker 后可按 ``instance_id`` 找回，初始状态为 ``IDLE``。"""
    repo = WorkerRepository()

    created = await repo.create(
        db_session,
        pool_type="agent",
        instance_id="worker-1",
        hostname="host-1",
        max_concurrency=4,
        capabilities={"tags": ["python"]},
    )
    await db_session.commit()

    assert created.status == WorkerStatus.IDLE.value

    found = await repo.find_by_instance_id(db_session, "worker-1")
    assert found is not None
    assert found.id == created.id
    assert found.pool_type == "agent"
    assert found.max_concurrency == 4

    assert await repo.find_by_instance_id(db_session, "不存在") is None


@pytest.mark.asyncio
async def test_Worker心跳与状态更新按受影响行数判定(db_session: AsyncSession) -> None:
    """心跳与状态更新都是**条件更新** —— 受影响行数为 ``1`` 才算成功。

    .. note::
       **本用例是顺序调用**，断言的是**条件更新的幂等语义** ——
       **不能证伪并发竞态**。Worker 心跳 / Lease 续租释放 / Outbox 投递的真并发
       断言属 **Phase 2 切片 B**（消息与执行）—— 本切片（编排内核）不涉及。
    """
    repo = WorkerRepository()
    worker = await repo.create(db_session, pool_type="agent", instance_id="worker-1")
    await db_session.commit()

    at = datetime.now(UTC)
    assert await repo.heartbeat(db_session, worker.id, at=at) is True
    assert await repo.update_status(db_session, worker.id, to_status="BUSY") is True

    # 行不存在 → 受影响行数为 0
    assert await repo.heartbeat(db_session, uuid.uuid4(), at=at) is False
    assert await repo.update_status(db_session, uuid.uuid4(), to_status="BUSY") is False

    found = await repo.find_by_instance_id(db_session, "worker-1")
    assert found is not None
    assert found.status == WorkerStatus.BUSY.value
    assert found.last_heartbeat_at == at


# --------------------------------------------------------------------------------------
# Worker Lease Repository 与 fencing_token
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fencing_token模型无服务端默认值() -> None:
    """``fencing_token`` **不得**由数据库兜底 —— 模型上无 ``server_default``。

    取号由**写入方**显式从序列 ``runtime.fencing_token_seq`` 取得
    （CLAUDE.md §5.9）—— 数据库兜底会掩盖「谁取的号」这一事实。
    """
    column = WorkerLease.__table__.c.fencing_token
    assert column.server_default is None


@pytest.mark.asyncio
async def test_fencing_token由序列显式取值且单调递增(db_session: AsyncSession) -> None:
    """序列取值单调递增；显式取号后写入租约成功。"""
    first = await next_fencing_token(db_session)
    second = await next_fencing_token(db_session)
    assert second > first


@pytest.mark.asyncio
async def test_租约读写与续租释放按受影响行数判定(db_session: AsyncSession) -> None:
    """租约续租 / 释放都**带 fencing_token 校验** —— 过期 Worker 不得续租。

    .. note::
       **本用例是顺序调用**，断言的是**条件更新的幂等语义** ——
       **不能证伪并发竞态**。Worker 心跳 / Lease 续租释放 / Outbox 投递的真并发
       断言属 **Phase 2 切片 B**（消息与执行）—— 本切片（编排内核）不涉及。
    """
    worker_repo = WorkerRepository()
    lease_repo = WorkerLeaseRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    worker = await worker_repo.create(db_session, pool_type="agent", instance_id="w-1")
    await db_session.commit()

    token = await next_fencing_token(db_session)
    lease = await lease_repo.create(
        db_session,
        tenant_id=tenant.id,
        worker_id=worker.id,
        task_id=task.id,
        fencing_token=token,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    await db_session.commit()

    assert lease.fencing_token == token

    expires_at = datetime.now(UTC) + timedelta(minutes=10)
    # 错误的 fencing_token → 条件更新不命中
    assert (
        await lease_repo.renew(
            db_session,
            lease.id,
            fencing_token=token + 1,
            expires_at=expires_at,
            heartbeat_at=datetime.now(UTC),
        )
        is False
    )
    assert (
        await lease_repo.renew(
            db_session,
            lease.id,
            fencing_token=token,
            expires_at=expires_at,
            heartbeat_at=datetime.now(UTC),
        )
        is True
    )

    assert await lease_repo.release(db_session, lease.id, fencing_token=token + 1) is False
    assert await lease_repo.release(db_session, lease.id, fencing_token=token) is True

    # 已释放的租约不再出现在「活动租约」列表里
    assert await lease_repo.list_active_by_worker(db_session, worker.id) == []


# --------------------------------------------------------------------------------------
# Outbox Repository —— 同事务（工单核心要求）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_写任务状态与写Outbox事件同事务成立(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Task 状态更新与 Outbox 事件登记落在**同一事务** —— 一起提交、一起可见。"""
    task_repo = TaskRepository()
    outbox_repo = OutboxRepository()

    async with transaction(standalone_session_factory) as session:
        tenant = await seed_tenant(session)
        user = await seed_user(session, tenant)
        snapshot = await seed_config_snapshot(session, tenant)
        agent_session = await seed_session(session, tenant, user=user)
        task = await seed_task(
            session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
        )

        assert (
            await task_repo.update_status(
                session,
                tenant.id,
                task.id,
                from_status=TaskStatus.QUEUED.value,
                to_status=TaskStatus.RUNNING.value,
            )
            is True
        )
        await outbox_repo.append(
            session,
            tenant_id=tenant.id,
            aggregate_type="agent_task",
            aggregate_id=task.id,
            event_type=OutboxEventType.TASK_CREATED.value,
            routing_key="task.created",
            payload={"task_id": str(task.id)},
        )

    async with read_session(standalone_session_factory) as session:
        found = await task_repo.find_by_id(session, task.id)
        assert found is not None
        assert found.status == TaskStatus.RUNNING.value

        pending = await outbox_repo.list_pending(session)
        assert [e.event_type for e in pending] == [OutboxEventType.TASK_CREATED.value]
        assert pending[0].status == OutboxStatus.PENDING.value


@pytest.mark.asyncio
async def test_Outbox写失败时任务状态一并回滚(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """**Outbox 写失败 → Task 状态一并回滚**（Outbox Pattern 的原子性保证）。

    失败用**真实外键约束**制造：Outbox 事件的 ``tenant_id`` 指向一个
    **不存在**的租户 → ``outbox_event_tenant_id_fkey`` 违约 → 整个事务回滚。

    如果 Task 状态更新被独立提交了，这条用例就会失败 ——
    那正是「业务写入与事件登记没有原子性」的 bug。
    """
    task_repo = TaskRepository()
    outbox_repo = OutboxRepository()

    # 先把前置数据**独立提交** —— 后续事务只包含「状态更新 + Outbox 写入」，
    # 这样回滚断言针对的正是被观察的那一次状态更新。
    async with transaction(standalone_session_factory) as session:
        tenant = await seed_tenant(session)
        user = await seed_user(session, tenant)
        snapshot = await seed_config_snapshot(session, tenant)
        agent_session = await seed_session(session, tenant, user=user)
        task = await seed_task(
            session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
        )
        task_id = task.id
        tenant_id = tenant.id

    with pytest.raises(IntegrityError):
        async with transaction(standalone_session_factory) as session:
            assert (
                await task_repo.update_status(
                    session,
                    tenant_id,
                    task_id,
                    from_status=TaskStatus.QUEUED.value,
                    to_status=TaskStatus.RUNNING.value,
                )
                is True
            )
            # tenant_id 指向不存在的租户 → 外键违约
            await outbox_repo.append(
                session,
                tenant_id=uuid.uuid4(),
                aggregate_type="agent_task",
                aggregate_id=task_id,
                event_type=OutboxEventType.TASK_CREATED.value,
                routing_key="task.created",
                payload={"task_id": str(task_id)},
            )

    assert task_id is not None
    async with read_session(standalone_session_factory) as session:
        found = await task_repo.find_by_id(session, task_id)
        assert found is not None
        assert found.status == TaskStatus.QUEUED.value, "Task 状态没有被一起回滚"
        assert await outbox_repo.list_pending(session) == []


@pytest.mark.asyncio
async def test_Outbox投递状态推进按受影响行数判定(db_session: AsyncSession) -> None:
    """只有「当前仍是 ``PENDING``」才能被标记 —— 多个投递器并发取同一事件时只有一个成功。

    .. note::
       **本用例是顺序调用**，断言的是**条件更新的幂等语义** ——
       **不能证伪并发竞态**。Worker 心跳 / Lease 续租释放 / Outbox 投递的真并发
       断言属 **Phase 2 切片 B**（消息与执行）—— 本切片（编排内核）不涉及。
    """
    repo = OutboxRepository()
    tenant = await seed_tenant(db_session)

    event = await repo.append(
        db_session,
        tenant_id=tenant.id,
        aggregate_type="agent_task",
        aggregate_id=uuid.uuid4(),
        event_type="TASK_CREATED",
        routing_key="task.created",
        payload={"x": 1},
    )
    await db_session.commit()

    assert await repo.mark_failed(db_session, event.id, last_error="MQ 不可达") is True
    # 已经不是 PENDING → 再标记失败
    assert await repo.mark_failed(db_session, event.id, last_error="再来一次") is False
    assert await repo.mark_published(db_session, event.id, published_at=datetime.now(UTC)) is False

    assert await repo.list_pending(db_session) == []


# --------------------------------------------------------------------------------------
# Checkpoint Ref Repository
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_检查点引用字段不含Graph状态承载列() -> None:
    """``execution_checkpoint_ref`` **只存引用与执行元数据**（CLAUDE.md §5.3）。

    结构断言：模型列集合与记录字段集合都**不得**出现承载 Graph State 的列名。
    """
    forbidden = {"state", "graph_state", "state_snapshot", "checkpoint_state"}

    column_names = {column.name for column in WorkerLease.__table__.columns}
    assert column_names.isdisjoint(forbidden)

    checkpoint_columns = {
        column.name
        for column in CheckpointRefRepository.model.__table__.columns  # type: ignore[attr-defined]
    }
    assert checkpoint_columns.isdisjoint(forbidden)
    assert "checkpoint_metadata" not in checkpoint_columns, "DDL 列名是 metadata"

    record_fields = set(CheckpointRefRecord.__dataclass_fields__)
    assert record_fields.isdisjoint(forbidden)
    assert "checkpoint_metadata" in record_fields


@pytest.mark.asyncio
async def test_检查点引用读写与按检查点查找(db_session: AsyncSession) -> None:
    """引用记录可经关联表按 Run 列出，也可按 ``(thread_id, checkpoint_id)`` 找回。

    **引用与 Run 已解耦**（ADR-0036 D1）—— 引用行**不含** ``run_id``；
    「某个 Run 的引用」经关联表查出。
    """
    repo = CheckpointRefRepository()
    run_refs = CheckpointRunRefRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    run = await seed_run(db_session, tenant, task=task)
    await db_session.commit()

    thread_id = uuid.uuid4()
    created = await repo.create(
        db_session,
        tenant_id=tenant.id,
        task_id=task.id,
        thread_id=thread_id,
        checkpoint_id="cp-1",
        checkpoint_ns="default",
        checkpoint_metadata={"step": 3},
    )
    await run_refs.create(db_session, checkpoint_ref_id=created.id, run_id=run.id)
    await db_session.commit()

    assert created.checkpoint_id == "cp-1"
    assert created.checkpoint_metadata == {"step": 3}

    ref_ids = await run_refs.list_ref_ids_by_run(db_session, run.id)
    assert ref_ids == [created.id]
    listed = await repo.list_by_ids(db_session, ref_ids)
    assert [item.id for item in listed] == [created.id]

    found = await repo.find_by_checkpoint(db_session, thread_id, "cp-1")
    assert found is not None
    assert found.id == created.id

    assert await repo.find_by_checkpoint(db_session, thread_id, "不存在") is None


@pytest.mark.asyncio
async def test_检查点引用可按任务列出(db_session: AsyncSession) -> None:
    """按 Task 列出引用 —— 恢复协调的主查询路径（ADR-0036 影响①）。"""
    repo = CheckpointRefRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    await db_session.commit()

    thread_id = uuid.uuid4()
    created = await repo.create(
        db_session,
        tenant_id=tenant.id,
        task_id=task.id,
        thread_id=thread_id,
        checkpoint_id="cp-task-1",
    )
    await db_session.commit()

    listed = await repo.list_by_task(db_session, task.id)
    assert [item.id for item in listed] == [created.id]


@pytest.mark.asyncio
async def test_检查点引用不自行提交(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """引用记录同样**不自行提交** —— 事务边界由调用方划定。"""
    repo = CheckpointRefRepository()

    async with read_session(standalone_session_factory) as session:
        tenant = await seed_tenant(session)
        user = await seed_user(session, tenant)
        snapshot = await seed_config_snapshot(session, tenant)
        agent_session = await seed_session(session, tenant, user=user)
        task = await seed_task(
            session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
        )
        created = await repo.create(
            session,
            tenant_id=tenant.id,
            task_id=task.id,
            thread_id=uuid.uuid4(),
            checkpoint_id="cp-1",
        )

    async with read_session(standalone_session_factory) as session:
        assert await repo.list_by_task(session, created.task_id) == []
        found = await repo.find_by_checkpoint(session, created.thread_id, "cp-1")
        assert found is None
