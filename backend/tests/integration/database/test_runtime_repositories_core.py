"""Runtime 核心 Repository 的集成测试
（Phase 0.5C-01 · EA-05C01-T05 · Issue #21）。

覆盖 Spec D6 的四条硬约定与两种方法形态：

1. 方法接收外部传入的 ``AsyncSession``（由调用方划定事务边界）；
2. **不调用** ``commit()`` / ``rollback()`` —— 在 ``read_session()`` 中的写入
   退出后**不可见**；
3. **不吞异常** —— 「找不到」抛业务异常，数据库故障原样上抛；
4. **不返回裸 ORM 对象** —— 返回领域值对象。

**并发写场景走条件更新**：受影响行数为 ``1``（抢到）/ ``0``（已被抢），
由**行数**判定，不靠「先查后写」。

真实 PostgreSQL，**不 mock** 约束行为。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 导入即把 13 张业务表登记进共享 MetaData —— 跨 Schema 外键的目标表
# 必须已登记，否则 flush 时抛 NoReferencedTableError。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.runtime.event.repository import EventRepository
from enterprise_agent.runtime.run.models import RunStatus
from enterprise_agent.runtime.run.repository import RunRepository
from enterprise_agent.runtime.session.repository import SessionRepository
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository
from enterprise_agent.shared.exceptions import ResourceNotFoundError

from .repo_helpers import seed_config_snapshot, seed_session, seed_task, seed_tenant, seed_user

pytestmark = [pytest.mark.integration, pytest.mark.database]


# --------------------------------------------------------------------------------------
# Session Repository
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_会话仓储读写正确(db_session: AsyncSession) -> None:
    """新建会话后可按 ``thread_id`` 找回，字段一致。"""
    repo = SessionRepository()
    tenant = await seed_tenant(db_session)

    created = await repo.create(
        db_session, tenant_id=tenant.id, thread_id=uuid.uuid4(), title="标题"
    )
    await db_session.commit()

    found = await repo.find_by_thread_id(db_session, created.thread_id)
    assert found is not None
    assert found.id == created.id
    assert found.title == "标题"


@pytest.mark.asyncio
async def test_会话仓储返回的不是ORM对象(db_session: AsyncSession) -> None:
    """返回值是领域值对象，**不是**裸 ORM 对象（Spec D6 第 3 条）。"""
    from enterprise_agent.runtime.session.models import AgentSession

    repo = SessionRepository()
    tenant = await seed_tenant(db_session)
    created = await repo.create(db_session, tenant_id=tenant.id, thread_id=uuid.uuid4())

    assert not isinstance(created, AgentSession)
    assert type(created).__name__ == "SessionRecord"


@pytest.mark.asyncio
async def test_找不到时find返回None_get抛业务异常(db_session: AsyncSession) -> None:
    """两种方法形态：``find_by_id`` → ``None``；``get_by_id`` → 业务异常。"""
    repo = SessionRepository()
    missing = uuid.uuid4()

    assert await repo.find_by_id(db_session, missing) is None

    with pytest.raises(ResourceNotFoundError) as excinfo:
        await repo.get_by_id(db_session, missing)
    assert excinfo.value.category.value == "RESOURCE_NOT_FOUND"


# --------------------------------------------------------------------------------------
# Task Repository
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_任务仓储读写正确(db_session: AsyncSession) -> None:
    """新建 Task 后可按会话列出，初始状态为 ``QUEUED``。"""
    repo = TaskRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)

    created = await repo.create(
        db_session,
        tenant_id=tenant.id,
        session_id=agent_session.id,
        user_id=user.id,
        input_payload={"q": "你好"},
        config_snapshot_id=snapshot.id,
    )
    await db_session.commit()

    assert created.status == TaskStatus.QUEUED.value

    tasks = await repo.list_by_session(db_session, agent_session.id)
    assert [t.id for t in tasks] == [created.id]
    assert tasks[0].input_payload == {"q": "你好"}


@pytest.mark.asyncio
async def test_任务抢占按受影响行数判定(db_session: AsyncSession) -> None:
    """**同一个 Task 只能被抢到一次** —— 判定依据是受影响行数。

    第二次抢占时状态已不是 ``QUEUED``，受影响行数为 ``0`` → 返回 ``False``。

    .. note::
       **本用例是顺序调用**（同一个 session 连调两次），断言的是**条件更新的幂等语义** ——
       它**不能证伪并发竞态**。真并发断言（两个独立 ``AsyncSession`` 各持独立连接）
       见 Phase 2.0a 票据 ``EA-2A0-T01``（并发夹具）/ ``EA-2A0-T06``
       （``TaskManager.claim_task`` 的真并发用例）。
    """
    repo = TaskRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)

    task = await repo.create(
        db_session,
        tenant_id=tenant.id,
        session_id=agent_session.id,
        user_id=user.id,
        input_payload={"q": "你好"},
        config_snapshot_id=snapshot.id,
    )
    await db_session.commit()

    assert await repo.claim_queued(db_session, tenant.id, task.id) is True
    assert await repo.claim_queued(db_session, tenant.id, task.id) is False

    found = await repo.find_by_id(db_session, task.id)
    assert found is not None
    assert found.status == TaskStatus.RUNNING.value


@pytest.mark.asyncio
async def test_任务状态更新按受影响行数判定(db_session: AsyncSession) -> None:
    """源状态不匹配时条件更新不生效，返回 ``False``。

    .. note::
       **本用例是顺序调用**，断言的是**条件更新的幂等语义** ——
       **不能证伪并发竞态**。真并发断言见 Phase 2.0a 票据 ``EA-2A0-T01``（并发夹具）
       / ``EA-2A0-T06``（``TaskManager.transition_task`` 的真并发用例）；
       迁移合法性由 ``EA-2A0-T03`` 的穷举单测覆盖。
    """
    repo = TaskRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)

    task = await repo.create(
        db_session,
        tenant_id=tenant.id,
        session_id=agent_session.id,
        user_id=user.id,
        input_payload={"q": "你好"},
        config_snapshot_id=snapshot.id,
    )
    await db_session.commit()

    # 源状态是 QUEUED，用 SUCCEEDED 作为源状态 → 条件不命中
    assert (
        await repo.update_status(
            db_session,
            tenant.id,
            task.id,
            from_status=TaskStatus.SUCCEEDED.value,
            to_status="FAILED",
        )
        is False
    )
    assert (
        await repo.update_status(
            db_session,
            tenant.id,
            task.id,
            from_status=TaskStatus.QUEUED.value,
            to_status=TaskStatus.SUCCEEDED.value,
        )
        is True
    )


# --------------------------------------------------------------------------------------
# Run Repository
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_运行仓储按attempt列出且重试递增(db_session: AsyncSession) -> None:
    """一个 Task 可以有多个 Run，``attempt`` 递增（CLAUDE.md §5.2）。"""
    repo = RunRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    await db_session.commit()

    await repo.create(db_session, tenant_id=tenant.id, task_id=task.id, attempt=1)
    await repo.create(db_session, tenant_id=tenant.id, task_id=task.id, attempt=2)
    await db_session.commit()

    runs = await repo.list_by_task(db_session, task.id)
    assert [r.attempt for r in runs] == [1, 2]
    assert all(r.status == RunStatus.PENDING.value for r in runs)


@pytest.mark.asyncio
async def test_运行状态更新按受影响行数判定(db_session: AsyncSession) -> None:
    """Run 的状态迁移同样由受影响行数判定。

    .. note::
       **本用例是顺序调用**，断言的是**条件更新的幂等语义** ——
       **不能证伪并发竞态**。真并发断言见 Phase 2.0a 票据 ``EA-2A0-T01``（并发夹具）
       / ``EA-2A0-T06``（``RunManager.transition_run`` 的真并发用例）；
       迁移合法性由 ``EA-2A0-T03`` 的穷举单测覆盖。
    """
    repo = RunRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    await db_session.commit()

    run = await repo.create(db_session, tenant_id=tenant.id, task_id=task.id, attempt=1)
    await db_session.commit()

    assert (
        await repo.update_status(
            db_session,
            run.id,
            from_status=RunStatus.RUNNING.value,
            to_status=RunStatus.SUCCEEDED.value,
        )
        is False
    )
    assert (
        await repo.update_status(
            db_session,
            run.id,
            from_status=RunStatus.PENDING.value,
            to_status=RunStatus.RUNNING.value,
        )
        is True
    )


# --------------------------------------------------------------------------------------
# Event Repository
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_事件仓储按seq追加并排序(db_session: AsyncSession) -> None:
    """事件只追加，按 ``seq`` 排序返回。"""
    repo = EventRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    await db_session.commit()

    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=agent_session.id,
        task_id=task.id,
        seq=2,
        event_type="TASK_STARTED",
    )
    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=agent_session.id,
        task_id=task.id,
        seq=1,
        event_type="TASK_CREATED",
    )
    await db_session.commit()

    events = await repo.list_by_task(db_session, task.id)
    assert [e.seq for e in events] == [1, 2]
    assert [e.event_type for e in events] == ["TASK_CREATED", "TASK_STARTED"]


@pytest.mark.asyncio
async def test_事件next_seq取当前最大值加一(db_session: AsyncSession) -> None:
    """``next_seq`` 返回当前最大 ``seq`` + 1（无事件时为 1）。"""
    repo = EventRepository()
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    await db_session.commit()

    assert await repo.next_seq(db_session, task.id) == 1

    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=agent_session.id,
        task_id=task.id,
        seq=1,
        event_type="TASK_CREATED",
    )
    await db_session.commit()

    assert await repo.next_seq(db_session, task.id) == 2


# --------------------------------------------------------------------------------------
# 事务边界协作（Spec D6 第 1 / 2 条）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_仓储不自行提交_读会话中的写入退出后不可见(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Repository **不开事务、不提交** —— ``read_session()`` 中的写入退出后不可见。

    验证方式：用**另一个连接**查同一行 —— 查不到即证明写入没有被提交。
    """
    repo = SessionRepository()

    async with read_session(standalone_session_factory) as session:
        tenant = await seed_tenant(session)
        created = await repo.create(
            session, tenant_id=tenant.id, thread_id=uuid.uuid4(), title="不该可见"
        )

    async with standalone_session_factory() as session:
        found = await repo.find_by_thread_id(session, created.thread_id)
        assert found is None, "read_session 中的写入被提交了 —— Repository 越权提交"


@pytest.mark.asyncio
async def test_仓储写入在事务正常退出后可见(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """在 ``transaction()`` 中正常退出后，写入**可见**（事务边界由调用方划定）。"""
    repo = SessionRepository()

    async with transaction(standalone_session_factory) as session:
        tenant = await seed_tenant(session)
        created = await repo.create(
            session, tenant_id=tenant.id, thread_id=uuid.uuid4(), title="应当可见"
        )

    async with read_session(standalone_session_factory) as session:
        found = await repo.find_by_thread_id(session, created.thread_id)
        assert found is not None, "transaction 正常退出后写入不可见"
        assert found.title == "应当可见"
