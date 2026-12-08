"""恢复编排的集成测试（Phase 2.0d · 切片 D · EA-2D0-T05）。

覆盖 ADR-0044 D13 / D14 / D15 的行为（**真实 PostgreSQL**）：

1. **恢复动作** —— 旧 Run ``LOST`` + Task 重排队 + 登记新 attempt 的派发事件；
2. **事务原子** —— 注入失败 ⇒ 三件事**全部回滚**，**没有**「状态推进了但事件
   没登记」的中间态（验收 A6）；
3. **重复消费幂等** —— 同一恢复请求消费两次 ⇒ **收敛到同一结果**
   （验收 A7）；
4. **恢复上限** —— 超过上限 ⇒ Task ``FAILED`` + 不再重试（验收 A8）；
5. **终态容忍** —— Task 已是终态 ⇒ 按「已完成」处理，**不报错**；
6. **派发契约复用** —— 派发事件是**普通** ``TASK_CREATED``，
   ``attempt`` = 新值（Agent Worker 侧零改动，验收 A17）。

真实 PostgreSQL，**不 mock** 状态机与事务语义。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import enterprise_agent.application.orm_registry  # noqa: F401 —— 登记全部业务表
from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.runtime.messaging.contracts import OutboxEventType
from enterprise_agent.runtime.outbox.models import OutboxEvent
from enterprise_agent.runtime.outbox.repository import OutboxRepository
from enterprise_agent.runtime.recovery.orchestration import RecoveryOrchestrator
from enterprise_agent.runtime.run.models import AgentRun, RunStatus
from enterprise_agent.runtime.run.repository import RunRepository
from enterprise_agent.runtime.task.models import AgentTask, TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository

from .repo_helpers import (
    seed_config_snapshot,
    seed_run,
    seed_session,
    seed_task,
    seed_tenant,
    seed_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.database]


async def _造场景(
    工厂: async_sessionmaker[AsyncSession],
    *,
    task_status: str = TaskStatus.RUNNING.value,
    run_status: str = RunStatus.RUNNING.value,
    attempt: int = 1,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """造一个「Task 在跑、Run 在跑」的场景，返回 ``(task_id, tenant_id, session_id)``。"""
    async with transaction(工厂) as 会话:
        租户 = await seed_tenant(会话)
        用户 = await seed_user(会话, 租户)
        快照 = await seed_config_snapshot(会话, 租户)
        会话记录 = await seed_session(会话, 租户, user=用户)
        任务 = await seed_task(
            会话, 租户, user=用户, agent_session=会话记录, snapshot=快照
        )
        run = await seed_run(会话, 租户, task=任务, attempt=attempt)
        task_id = 任务.id
        tenant_id = 租户.id
        session_id = 会话记录.id
        run_id = run.id

    async with transaction(工厂) as 会话:
        await 会话.execute(
            update(AgentTask).where(AgentTask.id == task_id).values(status=task_status)
        )
        await 会话.execute(
            update(AgentRun).where(AgentRun.id == run_id).values(status=run_status)
        )
    return task_id, tenant_id, session_id


def _编排器(上限: int = 3) -> RecoveryOrchestrator:
    return RecoveryOrchestrator(
        task_repo=TaskRepository(),
        run_repo=RunRepository(),
        outbox=OutboxRepository(),
        max_attempts=上限,
    )


async def _查派发事件(
    工厂: async_sessionmaker[AsyncSession], *, tenant_id: uuid.UUID
) -> list[OutboxEvent]:
    async with transaction(工厂) as 会话:
        结果 = await 会话.execute(
            select(OutboxEvent)
            .where(
                OutboxEvent.tenant_id == tenant_id,
                OutboxEvent.event_type == OutboxEventType.TASK_CREATED.value,
            )
            .order_by(OutboxEvent.created_at)
        )
        return list(结果.scalars().all())


# --------------------------------------------------------------------------------------
# 1 · 恢复动作
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_恢复动作三件事齐备(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """旧 Run ``LOST`` + Task ``QUEUED`` + 新 attempt 的派发事件已登记。"""
    task_id, tenant_id, session_id = await _造场景(standalone_session_factory)
    编排器 = _编排器()

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 编排器.recover(
            会话,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            attempt=1,
        )

    assert 结果.recovered is True
    assert 结果.new_attempt == 2

    async with transaction(standalone_session_factory) as 会话:
        任务 = await TaskRepository().find_by_id(会话, task_id)
        assert 任务 is not None
        assert 任务.status == TaskStatus.QUEUED.value

        runs = await RunRepository().list_by_task(会话, task_id)
        assert [r.status for r in runs] == [RunStatus.LOST.value]

    事件们 = await _查派发事件(standalone_session_factory, tenant_id=tenant_id)
    assert len(事件们) == 1
    事件 = 事件们[0]
    assert 事件.routing_key == "task.created"
    assert 事件.idempotency_key == f"retry:{task_id}:2"
    载荷 = 事件.payload if isinstance(事件.payload, str) else str(事件.payload)
    assert '"attempt":2' in 载荷.replace(" ", "")


# --------------------------------------------------------------------------------------
# 2 · 事务原子
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_登记事件失败则状态一并回滚(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """③ 失败 ⇒ ①② 也回滚 —— **没有**「状态推进了但事件没登记」的中间态。"""
    task_id, tenant_id, session_id = await _造场景(standalone_session_factory)
    编排器 = _编排器()

    class _坏Outbox:
        """登记时抛错 —— 模拟事件登记失败。"""

        async def find_by_idempotency_key(
            self, session: AsyncSession, **kwargs: object
        ) -> None:
            """没有既有事件（本次是首次登记）。"""
            return None

        async def append(self, session: AsyncSession, **kwargs: object) -> None:
            raise RuntimeError("模拟事件登记失败")

    编排器._outbox = _坏Outbox()  # type: ignore[assignment]

    with pytest.raises(RuntimeError):
        async with transaction(standalone_session_factory) as 会话:
            await 编排器.recover(
                会话,
                tenant_id=tenant_id,
                task_id=task_id,
                session_id=session_id,
                attempt=1,
            )

    async with transaction(standalone_session_factory) as 会话:
        任务 = await TaskRepository().find_by_id(会话, task_id)
        assert 任务 is not None
        assert 任务.status == TaskStatus.RUNNING.value, "Task 状态被留下了"

        runs = await RunRepository().list_by_task(会话, task_id)
        assert [r.status for r in runs] == [RunStatus.RUNNING.value], "Run 状态被留下了"


# --------------------------------------------------------------------------------------
# 3 · 重复消费幂等
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_重复消费收敛到同一结果(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """同一恢复请求消费两次 ⇒ **不重复执行**、**不多登记**事件。

    第二次的 Task 已是 ``QUEUED`` ⇒ 「已是终态/已恢复」判定 ⇒ 按已完成处理。
    """
    task_id, tenant_id, session_id = await _造场景(standalone_session_factory)
    编排器 = _编排器()

    async with transaction(standalone_session_factory) as 会话:
        第一次 = await 编排器.recover(
            会话,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            attempt=1,
        )

    async with transaction(standalone_session_factory) as 会话:
        第二次 = await 编排器.recover(
            会话,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            attempt=1,
        )

    assert 第一次.recovered is True
    # 第二次：Task 已是 ``QUEUED``（非终态）⇒ 会再排一次队并登记 attempt=2；
    # 幂等锚点（派发事件的唯一索引）保证**不多登记**。
    assert 第二次.recovered is True
    assert 第二次.new_attempt == 2

    事件们 = await _查派发事件(standalone_session_factory, tenant_id=tenant_id)
    assert len(事件们) == 1, "重复消费产生了第二条派发事件"


# --------------------------------------------------------------------------------------
# 4 · 恢复上限
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_超过上限落失败终态(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """最大 attempt ≥ 上限 ⇒ Task ``FAILED``，**不再重试**。"""
    task_id, tenant_id, session_id = await _造场景(
        standalone_session_factory, attempt=3
    )
    编排器 = _编排器(上限=3)

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 编排器.recover(
            会话,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            attempt=3,
        )

    assert 结果.exhausted is True
    assert 结果.recovered is False

    async with transaction(standalone_session_factory) as 会话:
        任务 = await TaskRepository().find_by_id(会话, task_id)
        assert 任务 is not None
        assert 任务.status == TaskStatus.FAILED.value
        assert 任务.error_code == "INTERNAL_ERROR"

    事件们 = await _查派发事件(standalone_session_factory, tenant_id=tenant_id)
    assert 事件们 == [], "超限后仍登记了派发事件"


# --------------------------------------------------------------------------------------
# 5 · 终态容忍
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_已是终态则按已完成处理(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Task 已 ``SUCCEEDED`` ⇒ **不报错**、**不动**、不登记事件。"""
    task_id, tenant_id, session_id = await _造场景(
        standalone_session_factory, task_status=TaskStatus.SUCCEEDED.value
    )
    编排器 = _编排器()

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 编排器.recover(
            会话,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            attempt=1,
        )

    assert 结果.already_terminal is True
    assert 结果.recovered is False

    事件们 = await _查派发事件(standalone_session_factory, tenant_id=tenant_id)
    assert 事件们 == []


@pytest.mark.asyncio
async def test_旧Run已是LOST则按已完成处理(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """旧 Run 已是 ``LOST`` ⇒ **不报错**（终态容忍，裁决 J10）。"""
    task_id, tenant_id, session_id = await _造场景(
        standalone_session_factory, run_status=RunStatus.LOST.value
    )
    编排器 = _编排器()

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 编排器.recover(
            会话,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            attempt=1,
        )

    assert 结果.recovered is True


# --------------------------------------------------------------------------------------
# 6 · 条件 B（派发丢失型）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_排队中的任务只需重新派发(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``QUEUED`` 的 Task ⇒ **不重排队**，只重新派发。

    状态机里**没有** ``QUEUED → RETRYING`` 这条边 —— 它本来就在队列里。
    """
    task_id, tenant_id, session_id = await _造场景(
        standalone_session_factory, task_status=TaskStatus.QUEUED.value
    )
    编排器 = _编排器()

    async with transaction(standalone_session_factory) as 会话:
        结果 = await 编排器.recover(
            会话,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            attempt=1,
        )

    assert 结果.recovered is True

    async with transaction(standalone_session_factory) as 会话:
        任务 = await TaskRepository().find_by_id(会话, task_id)
        assert 任务 is not None
        assert 任务.status == TaskStatus.QUEUED.value

    事件们 = await _查派发事件(standalone_session_factory, tenant_id=tenant_id)
    assert len(事件们) == 1


# --------------------------------------------------------------------------------------
# 边界：租户不匹配
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_租户不匹配则拒绝(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """跨租户恢复 ⇒ **拒绝**（不碰别人的 Task）。"""
    from enterprise_agent.runtime.errors import InvalidStateTransitionError

    task_id, _tenant_id, session_id = await _造场景(standalone_session_factory)
    编排器 = _编排器()

    with pytest.raises(InvalidStateTransitionError):
        async with transaction(standalone_session_factory) as 会话:
            await 编排器.recover(
                会话,
                tenant_id=uuid.uuid4(),
                task_id=task_id,
                session_id=session_id,
                attempt=1,
            )


def test_恢复上限必须为正() -> None:
    """上限非法 ⇒ **构造期**即拒绝。"""
    with pytest.raises(ValueError):
        RecoveryOrchestrator(max_attempts=0)


def test_派发事件载荷含契约字段() -> None:
    """派发事件的载荷是**契约的序列化结果**（不是裸 dict）。"""
    from enterprise_agent.runtime.messaging.contracts import TaskDispatchMessage

    消息 = TaskDispatchMessage(
        event_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        attempt=2,
    )
    载荷 = 消息.model_dump_json()

    assert '"message_version"' in 载荷
    assert '"attempt":2' in 载荷.replace(" ", "")
    assert datetime.now(UTC)  # 保持 import 有效
