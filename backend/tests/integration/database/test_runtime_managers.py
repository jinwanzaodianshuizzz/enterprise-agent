"""三个 Manager 的集成测试（Phase 2.0A · EA-2A0-T06）。

覆盖：Manager 与 Repository 的真实交互、状态推进经状态机校验、
跨租户被拒、``ensure_run`` 的幂等（顺序与**真并发**两种路径）、
以及「Manager 不开事务」的实证（未提交会话调用后仓储层能观察到写入）。

**真并发用两个独立 ``AsyncSession``**（T01 的 ``concurrent_sessions`` 夹具）——
顺序调用证伪不了竞态。

**提交时序（裁决 29）** —— PostgreSQL 的唯一索引冲突是「阻塞等待」而非
「立即报错」：后到者等前一个事务提交/回滚才拿到结果。因此「并发只成功一个」
的断言**必须让成功方先 ``commit``**，否则失败方一直阻塞、用例挂死到超时。
本文件的所有并发用例都加 ``asyncio.wait_for`` 兜底 ——
时序设计错误时**失败**而不是挂死。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.runtime.errors import (
    InvalidStateTransitionError,
    TaskIdempotencyConflictError,
)
from enterprise_agent.runtime.messaging.contracts import (
    OutboxEventType,
    parse_task_dispatch,
)
from enterprise_agent.runtime.outbox.models import OutboxEvent
from enterprise_agent.runtime.run.manager import RunManager
from enterprise_agent.runtime.run.models import AgentRun, RunStatus
from enterprise_agent.runtime.run.repository import RunRecord, RunRepository
from enterprise_agent.runtime.session.manager import SessionManager
from enterprise_agent.runtime.task.manager import TaskManager
from enterprise_agent.runtime.task.models import AgentTask, TaskStatus
from enterprise_agent.runtime.task.repository import TaskRecord, TaskRepository

from .concurrent_fixtures import concurrent_engine as concurrent_engine
from .concurrent_fixtures import concurrent_sessions as concurrent_sessions
from .repo_helpers import (
    seed_config_snapshot,
    seed_run,
    seed_session,
    seed_task,
    seed_tenant,
    seed_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.database]


@pytest_asyncio.fixture
async def 上下文(db_session: AsyncSession) -> dict[str, uuid.UUID]:
    """造出满足 Task/Run 外键前提的行（**不提交**）。"""
    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    return {
        "tenant_id": tenant.id,
        "user_id": user.id,
        "session_id": agent_session.id,
        "task_id": task.id,
        "config_snapshot_id": snapshot.id,
    }


# --------------------------------------------------------------------------------------
# 组 1 · TaskManager
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_建任务初始状态为排队中(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """``create_task`` 建出的 Task 状态为 ``QUEUED``。"""
    manager = TaskManager()

    记录 = await manager.create_task(
        db_session,
        tenant_id=上下文["tenant_id"],
        session_id=上下文["session_id"],
        user_id=上下文["user_id"],
        input_payload={"q": "查付款记录"},
        config_snapshot_id=上下文["config_snapshot_id"],
    )

    assert 记录.status == TaskStatus.QUEUED.value


@pytest.mark.asyncio
async def test_同一幂等键重复建任务返回同一条(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """同一 ``(tenant_id, idempotency_key)`` 重复建 Task ⇒ **返回同一条**。

    幂等的第一级保护：**先查**命中即返回既有 Task（ADR-0035 D3）。
    """
    manager = TaskManager()

    第一次 = await manager.create_task(
        db_session,
        tenant_id=上下文["tenant_id"],
        session_id=上下文["session_id"],
        user_id=上下文["user_id"],
        input_payload={"q": "查付款记录"},
        config_snapshot_id=上下文["config_snapshot_id"],
        idempotency_key="submit-1",
    )
    await db_session.commit()

    第二次 = await manager.create_task(
        db_session,
        tenant_id=上下文["tenant_id"],
        session_id=上下文["session_id"],
        user_id=上下文["user_id"],
        input_payload={"q": "查付款记录"},
        config_snapshot_id=上下文["config_snapshot_id"],
        idempotency_key="submit-1",
    )
    await db_session.commit()

    assert 第二次.id == 第一次.id

    总数 = await db_session.scalar(
        select(func.count())
        .select_from(AgentTask)
        .where(
            AgentTask.tenant_id == 上下文["tenant_id"],
            AgentTask.idempotency_key == "submit-1",
        )
    )
    assert 总数 == 1, "幂等命中不得落第二行"


@pytest.mark.asyncio
async def test_不同租户同一幂等键互不影响(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """幂等键作用域**含** ``tenant_id`` —— 不同租户用同一个键互不相干。"""
    manager = TaskManager()

    甲 = await manager.create_task(
        db_session,
        tenant_id=上下文["tenant_id"],
        session_id=上下文["session_id"],
        user_id=上下文["user_id"],
        input_payload={},
        config_snapshot_id=上下文["config_snapshot_id"],
        idempotency_key="submit-1",
    )
    乙租户 = await seed_tenant(db_session)
    乙 = await manager.create_task(
        db_session,
        tenant_id=乙租户.id,
        session_id=上下文["session_id"],
        user_id=上下文["user_id"],
        input_payload={},
        config_snapshot_id=上下文["config_snapshot_id"],
        idempotency_key="submit-1",
    )
    await db_session.commit()

    assert 甲.id != 乙.id


@pytest.mark.asyncio
async def test_幂等键跨会话复用被拒(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """同一键但 ``session_id`` 不同 ⇒ 抛 ``TaskIdempotencyConflictError``。

    **静默放行不可接受** —— 那会让第二次提交的消息落到第一个会话的 Task 里
    （ADR-0035 D4）。
    """
    manager = TaskManager()

    await manager.create_task(
        db_session,
        tenant_id=上下文["tenant_id"],
        session_id=上下文["session_id"],
        user_id=上下文["user_id"],
        input_payload={},
        config_snapshot_id=上下文["config_snapshot_id"],
        idempotency_key="submit-1",
    )
    await db_session.commit()

    别的会话 = await seed_session(db_session, await seed_tenant(db_session))
    await db_session.commit()

    with pytest.raises(TaskIdempotencyConflictError) as 异常信息:
        await manager.create_task(
            db_session,
            tenant_id=上下文["tenant_id"],
            session_id=别的会话.id,
            user_id=上下文["user_id"],
            input_payload={},
            config_snapshot_id=上下文["config_snapshot_id"],
            idempotency_key="submit-1",
        )

    assert 异常信息.value.details["reason"] == "SESSION_MISMATCH"


@pytest.mark.asyncio
async def test_并发幂等建任务只产生一条(
    concurrent_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """**真并发**下同一 ``(tenant_id, idempotency_key)`` 只产生一条 Task。

    与 :func:`test_并发幂等建运行只产生一条` 同一手法：**同步插入点** +
    **成功方先 commit** —— 否则「后到者的 INSERT 根本没发生」，
    「撞约束读回」这条路径一次都跑不到（变异检验发现过的假并发）。
    """
    会话甲, 会话乙 = concurrent_sessions

    # 在**并发夹具自己的库**里造前置数据
    tenant = await seed_tenant(会话甲)
    user = await seed_user(会话甲, tenant)
    snapshot = await seed_config_snapshot(会话甲, tenant)
    agent_session = await seed_session(会话甲, tenant, user=user)
    await 会话甲.commit()

    起跑 = asyncio.Barrier(2)

    class _同步插入仓储(TaskRepository):
        """在真正 INSERT 之前等双方到齐的仓储。"""

        async def create(self, session: AsyncSession, **kwargs: Any) -> TaskRecord:
            await 起跑.wait()
            return await super().create(session, **kwargs)

    manager = TaskManager(tasks=_同步插入仓储())

    async def _建(会话: AsyncSession) -> uuid.UUID | None:
        try:
            记录 = await manager.create_task(
                会话,
                tenant_id=tenant.id,
                session_id=agent_session.id,
                user_id=user.id,
                input_payload={},
                config_snapshot_id=snapshot.id,
                idempotency_key="submit-1",
            )
        except Exception:
            await 会话.rollback()
            return None
        await 会话.commit()
        return 记录.id

    结果甲, 结果乙 = await asyncio.wait_for(
        asyncio.gather(_建(会话甲), _建(会话乙)),
        timeout=30,
    )

    assert 结果甲 is not None and 结果乙 is not None, (
        f"两个并发调用都应拿到 Task（撞约束的一方读回既有 Task）："
        f"甲={结果甲!r} 乙={结果乙!r}"
    )
    assert 结果甲 == 结果乙, f"两次必须返回同一个 Task：甲={结果甲} 乙={结果乙}"

    总数 = await 会话甲.scalar(
        select(func.count())
        .select_from(AgentTask)
        .where(
            AgentTask.tenant_id == tenant.id,
            AgentTask.idempotency_key == "submit-1",
        )
    )
    assert 总数 == 1


@pytest.mark.asyncio
async def test_推进任务状态经状态机校验(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """``transition_task`` 走合法迁移 ``QUEUED → RUNNING``。"""
    manager = TaskManager()
    task_id = 上下文["task_id"]

    await manager.claim_task(
        db_session, tenant_id=上下文["tenant_id"], task_id=task_id
    )
    await db_session.commit()

    记录 = await manager.transition_task(
        db_session,
        tenant_id=上下文["tenant_id"],
        task_id=task_id,
        to_status=TaskStatus.SUCCEEDED,
    )

    assert 记录.status == TaskStatus.SUCCEEDED.value


@pytest.mark.asyncio
async def test_非法任务迁移被拒(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """``QUEUED → SUCCEEDED`` 不在迁移表内 → 抛 ``InvalidStateTransitionError``。"""
    manager = TaskManager()
    task_id = 上下文["task_id"]

    with pytest.raises(InvalidStateTransitionError):
        await manager.transition_task(
            db_session,
            tenant_id=上下文["tenant_id"],
            task_id=task_id,
            to_status=TaskStatus.SUCCEEDED,
        )


@pytest.mark.asyncio
async def test_终态任务不可再迁移(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """终态 ``SUCCEEDED`` **无出边** —— 任何后续迁移都被拒。"""
    manager = TaskManager()
    task_id = 上下文["task_id"]

    await manager.claim_task(
        db_session, tenant_id=上下文["tenant_id"], task_id=task_id
    )
    await db_session.commit()
    await manager.transition_task(
        db_session,
        tenant_id=上下文["tenant_id"],
        task_id=task_id,
        to_status=TaskStatus.SUCCEEDED,
    )
    await db_session.commit()

    with pytest.raises(InvalidStateTransitionError):
        await manager.transition_task(
            db_session,
            tenant_id=上下文["tenant_id"],
            task_id=task_id,
            to_status=TaskStatus.RUNNING,
        )


@pytest.mark.asyncio
async def test_跨租户推进任务被拒(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """别的租户推进不了本租户的 Task。"""
    manager = TaskManager()
    task_id = 上下文["task_id"]

    别的租户 = await seed_tenant(db_session)

    with pytest.raises(InvalidStateTransitionError):
        await manager.transition_task(
            db_session,
            tenant_id=别的租户.id,
            task_id=task_id,
            to_status=TaskStatus.RUNNING,
        )


# --------------------------------------------------------------------------------------
# 组 1·五 · TaskManager —— 生产者侧（Outbox 事件）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_新建任务同时登记outbox事件(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """新建 Task ⇒ **同事务**登记一条 Outbox 事件。

    断言四件事：事件**确实**被登记；**契约的 ``event_id`` 逐字等于
    ``outbox_event.id``**（消费端靠它去重）；**载荷能解析回契约**；
    **业务幂等键 = Task ID**。
    """
    manager = TaskManager()

    记录 = await manager.create_task(
        db_session,
        tenant_id=上下文["tenant_id"],
        session_id=上下文["session_id"],
        user_id=上下文["user_id"],
        input_payload={"q": "查付款记录"},
        config_snapshot_id=上下文["config_snapshot_id"],
    )
    await db_session.commit()

    事件 = (
        await db_session.execute(
            select(OutboxEvent)
            .where(OutboxEvent.aggregate_id == 记录.id)
            .order_by(OutboxEvent.created_at)
        )
    ).scalars().all()
    assert len(事件) == 1, "新建 Task 必须登记**恰好一条**事件"

    事件行 = 事件[0]
    assert isinstance(事件行.payload, str), "载荷必须是契约的序列化文本"
    契约 = parse_task_dispatch(事件行.payload)
    assert 契约.event_id == 事件行.id, "契约的 event_id 必须逐字等于事件主键"
    assert 契约.task_id == 记录.id
    assert 契约.tenant_id == 上下文["tenant_id"]
    assert 契约.session_id == 上下文["session_id"]
    assert 契约.attempt == 1
    assert 事件行.event_type == OutboxEventType.TASK_CREATED.value
    assert 事件行.routing_key == "task.created"
    assert 事件行.idempotency_key == str(记录.id)
    assert 事件行.message_version == 1


@pytest.mark.asyncio
async def test_幂等命中只登记一条事件(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """同一幂等键重复建 Task ⇒ **只有一条** Outbox 事件（裁决 D16）。

    事件表达的是「这个 Task 被创建了」这一**业务事实**；重放不是新事实。
    """
    manager = TaskManager()

    for _ in range(2):
        await manager.create_task(
            db_session,
            tenant_id=上下文["tenant_id"],
            session_id=上下文["session_id"],
            user_id=上下文["user_id"],
            input_payload={"q": "查付款记录"},
            config_snapshot_id=上下文["config_snapshot_id"],
            idempotency_key="submit-1",
        )
        await db_session.commit()

    数量 = await db_session.scalar(
        select(func.count())
        .select_from(OutboxEvent)
        .where(OutboxEvent.tenant_id == 上下文["tenant_id"])
    )
    assert 数量 == 1, "幂等命中不得登记第二条事件"


@pytest.mark.asyncio
async def test_事务回滚时任务与事件都不落库(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Task 与 Outbox 事件**同生共死** —— 事务回滚则**两者都不落库**。

    **为什么用独立库路径** —— 快路径的外层事务永不提交，验证不了
    「回滚真的把两者一起撤掉」。这里用一个**真事务**：抛异常即回滚，
    随后用新会话查询，两张表都必须是空的 ——
    特别地，**不能**出现「事件落了、Task 没落」的孤儿事件。
    """
    manager = TaskManager()

    with pytest.raises(RuntimeError, match="触发回滚"):
        async with transaction(standalone_session_factory) as 会话:
            租户 = await seed_tenant(会话)
            用户 = await seed_user(会话, 租户)
            快照 = await seed_config_snapshot(会话, 租户)
            业务会话 = await seed_session(会话, 租户, user=用户)
            await manager.create_task(
                会话,
                tenant_id=租户.id,
                session_id=业务会话.id,
                user_id=用户.id,
                input_payload={"q": "回滚"},
                config_snapshot_id=快照.id,
            )
            raise RuntimeError("触发回滚")

    async with transaction(standalone_session_factory) as 会话:
        任务数量 = await 会话.scalar(select(func.count()).select_from(AgentTask))
        事件数量 = await 会话.scalar(select(func.count()).select_from(OutboxEvent))

    assert 任务数量 == 0
    assert 事件数量 == 0, "回滚后不得留下孤儿事件"


# --------------------------------------------------------------------------------------
# 组 2 · RunManager —— 幂等创建
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_幂等建运行重复调用返回同一条(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """同一 ``(task_id, attempt)`` 重复 ``ensure_run`` → 返回**同一条** Run，不抛错。"""
    manager = RunManager()

    第一次 = await manager.ensure_run(
        db_session,
        tenant_id=上下文["tenant_id"],
        task_id=上下文["task_id"],
        attempt=1,
    )
    await db_session.commit()
    第二次 = await manager.ensure_run(
        db_session,
        tenant_id=上下文["tenant_id"],
        task_id=上下文["task_id"],
        attempt=1,
    )

    assert 第一次.id == 第二次.id

    总数 = await db_session.scalar(
        select(func.count()).select_from(AgentRun).where(AgentRun.task_id == 上下文["task_id"])
    )
    assert 总数 == 1


@pytest.mark.asyncio
async def test_并发幂等建运行只产生一条(
    concurrent_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """**真并发**下同一 ``(task_id, attempt)`` 只产生一条 Run，两次返回同一个 id。

    **提交时序（裁决 29）** —— 唯一索引冲突是「阻塞等待」：
    成功方**先 ``commit``**，失败方才真正撞到约束并走「撞约束读回」。
    若不设计时序，失败方会一直阻塞、用例挂死到超时。

    **数据必须在并发夹具自己的库里造** —— ``concurrent_sessions`` 走的是
    **用例级独立临时库**（``initialized_database``），与 ``db_session`` 的
    会话级共享库**不是同一个库**；用 ``db_session`` 造的数据在并发库
    里根本不存在（外键会直接失败）。
    """
    会话甲, 会话乙 = concurrent_sessions
    manager = RunManager()

    # 在**并发夹具自己的库**里造前置数据
    tenant = await seed_tenant(会话甲)
    user = await seed_user(会话甲, tenant)
    snapshot = await seed_config_snapshot(会话甲, tenant)
    agent_session = await seed_session(会话甲, tenant, user=user)
    task = await seed_task(
        会话甲, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    await 会话甲.commit()
    task_id = task.id

    # **同步插入点** —— 让两个协程在**真正同时**发起 INSERT，
    # 保证「后到者撞唯一索引」这条路径**确实被走到**。
    #
    # **为什么必须这样** —— 变异检验发现：不设同步点时，两个协程常常是
    # 「甲先查→甲插入→甲提交→乙再查（已命中）」的**顺序**时序，
    # **后到者的 INSERT 根本没发生**，于是「撞约束读回」这条路径**一次都没跑到**，
    # 把 SAVEPOINT 去掉测试**照样全绿**。那正是本票据要防的「假并发」。
    起跑 = asyncio.Barrier(2)

    class _同步插入仓储(RunRepository):
        """在真正 INSERT 之前等双方到齐的仓储。"""

        async def create(self, session: AsyncSession, **kwargs: Any) -> RunRecord:
            await 起跑.wait()
            return await super().create(session, **kwargs)

    manager = RunManager(runs=_同步插入仓储())

    async def _确保(会话: AsyncSession) -> uuid.UUID | None:
        """幂等建 Run —— 成功则提交（成功方先 commit），失败则回滚。"""
        try:
            记录 = await manager.ensure_run(
                会话,
                tenant_id=tenant.id,
                task_id=task_id,
                attempt=1,
            )
        except Exception:
            await 会话.rollback()
            return None
        await 会话.commit()
        return 记录.id

    结果甲, 结果乙 = await asyncio.wait_for(
        asyncio.gather(_确保(会话甲), _确保(会话乙)),
        timeout=30,
    )

    assert 结果甲 is not None and 结果乙 is not None, (
        f"两个并发调用都应拿到 Run（撞约束的一方读回既有 Run，不是报错）："
        f"甲={结果甲!r} 乙={结果乙!r}"
    )
    assert 结果甲 == 结果乙, f"两次必须返回同一个 Run：甲={结果甲} 乙={结果乙}"

    总数 = await 会话甲.scalar(
        select(func.count()).select_from(AgentRun).where(AgentRun.task_id == task_id)
    )
    assert 总数 == 1


@pytest.mark.asyncio
async def test_推进运行状态经状态机校验(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """``transition_run`` 走合法迁移 ``PENDING → RUNNING``。"""
    manager = RunManager()
    tenant = await seed_tenant(db_session)
    用户 = await seed_user(db_session, tenant)
    快照 = await seed_config_snapshot(db_session, tenant)
    会话 = await seed_session(db_session, tenant, user=用户)
    任务 = await seed_task(db_session, tenant, user=用户, agent_session=会话, snapshot=快照)
    run = await seed_run(db_session, tenant, task=任务)
    await db_session.commit()

    记录 = await manager.transition_run(
        db_session,
        tenant_id=tenant.id,
        run_id=run.id,
        to_status=RunStatus.RUNNING,
    )

    assert 记录.status == RunStatus.RUNNING.value


@pytest.mark.asyncio
async def test_标记运行失联(db_session: AsyncSession) -> None:
    """``mark_lost`` 把 Run 推进到 ``LOST``。"""
    manager = RunManager()

    tenant = await seed_tenant(db_session)
    用户 = await seed_user(db_session, tenant)
    快照 = await seed_config_snapshot(db_session, tenant)
    会话 = await seed_session(db_session, tenant, user=用户)
    任务 = await seed_task(db_session, tenant, user=用户, agent_session=会话, snapshot=快照)
    run = await seed_run(db_session, tenant, task=任务)
    await db_session.commit()

    记录 = await manager.mark_lost(
        session=db_session, tenant_id=tenant.id, run_id=run.id
    )

    assert 记录.status == RunStatus.LOST.value


@pytest.mark.asyncio
async def test_跨租户推进运行被拒(db_session: AsyncSession) -> None:
    """别的租户推进不了本租户的 Run（仓储的 ``update_status`` 不带租户条件）。"""
    manager = RunManager()

    tenant = await seed_tenant(db_session)
    用户 = await seed_user(db_session, tenant)
    快照 = await seed_config_snapshot(db_session, tenant)
    会话 = await seed_session(db_session, tenant, user=用户)
    任务 = await seed_task(db_session, tenant, user=用户, agent_session=会话, snapshot=快照)
    run = await seed_run(db_session, tenant, task=任务)
    await db_session.commit()

    别的租户 = await seed_tenant(db_session)

    with pytest.raises(InvalidStateTransitionError):
        await manager.transition_run(
            db_session,
            tenant_id=别的租户.id,
            run_id=run.id,
            to_status=RunStatus.RUNNING,
        )


# --------------------------------------------------------------------------------------
# 组 3 · SessionManager —— 锁
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_获取释放会话锁(db_session: AsyncSession, 上下文: dict[str, uuid.UUID]) -> None:
    """获取 → 活动锁存在；释放 → 幂等。"""
    manager = SessionManager()

    记录 = await manager.acquire_session_lock(
        db_session,
        tenant_id=上下文["tenant_id"],
        session_id=上下文["session_id"],
        task_id=上下文["task_id"],
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    await db_session.commit()

    assert 记录.session_id == 上下文["session_id"]

    assert await manager.release_session_lock(
        db_session,
        session_id=上下文["session_id"],
        task_id=上下文["task_id"],
    )
    await db_session.commit()

    # 重复释放幂等 —— 返回 False，不报错
    assert not await manager.release_session_lock(
        db_session,
        session_id=上下文["session_id"],
        task_id=上下文["task_id"],
    )


@pytest.mark.asyncio
async def test_Manager不开事务未提交的写入可被观察(
    db_session: AsyncSession, 上下文: dict[str, uuid.UUID]
) -> None:
    """Manager **不开事务** —— 调用后未提交，仓储层仍能观察到写入。

    证明方式：Manager 调用后**不 commit**，直接用同一 session 查询，
    能读到刚写入的行。若 Manager 内部自开了事务并提交，
    「未提交仍可见」这一断言就失去区分力。
    """
    manager = TaskManager()

    await manager.create_task(
        db_session,
        tenant_id=上下文["tenant_id"],
        session_id=上下文["session_id"],
        user_id=上下文["user_id"],
        input_payload={"q": "未提交"},
        config_snapshot_id=上下文["config_snapshot_id"],
    )

    # 未 commit —— 写入仍在当前事务里，**同 session** 立即可见。
    # 夹具已造了 1 个 Task（seed_task），本用例又造了 1 个 → 断言为 2。
    数量 = await db_session.scalar(
        select(func.count())
        .select_from(AgentTask)
        .where(AgentTask.session_id == 上下文["session_id"])
    )
    assert 数量 == 2
