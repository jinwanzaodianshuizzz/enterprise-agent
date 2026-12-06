"""``TaskManager.create_task`` 的**生产者侧**单元测试
（Phase 2.0b · 切片 B · EA-2B0-T11 · 裁决 D14 ~ D16）。

覆盖票面要求的行为：

1. **新建 Task ⇒ 同事务登记一条 Outbox 事件**；
2. **契约的 ``event_id`` 逐字等于 ``outbox_event.id``**（消费端靠它去重）；
3. **载荷可反序列化回同一个契约对象**（``parse_task_dispatch``）；
4. **事件类型 / 路由键**与规格 §11.1 的拓扑逐字一致；
5. **幂等命中不发第二条事件**（裁决 D16）；
6. **调用方显式传入契约时**，事件 ID 与尝试次数以调用方为准；
7. **契约作用域与本次调用不一致 ⇒ 报错，且不落任何东西**。

**为什么用假仓储而不是真数据库** —— 本文件测的是**编排**（登记了什么、
载荷长什么样、什么时候不登记）；事务原子性（回滚则两者都不落库）由
``tests/integration/database/test_runtime_managers.py`` 在**真实 PostgreSQL**
上承担。
"""

from __future__ import annotations

import uuid
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.errors import (
    TaskIdempotencyConflictError,
    TaskMessageContractMismatchError,
)
from enterprise_agent.runtime.messaging.contracts import (
    OutboxEventType,
    TaskDispatchMessage,
    parse_task_dispatch,
)
from enterprise_agent.runtime.task.manager import TaskManager
from enterprise_agent.runtime.task.repository import TaskRecord

from .._support.outbox_fakes import FakeOutboxRepository
from .._support.task_fakes import FakeTaskRepository, FakeWriteSession

pytestmark = pytest.mark.unit


def _造管理器(
    仓储: FakeTaskRepository, 事件仓储: FakeOutboxRepository
) -> TaskManager:
    """装配一个 TaskManager（注入替身仓储）。"""
    return TaskManager(tasks=仓储, outbox=事件仓储)  # type: ignore[arg-type]


async def _建任务(
    管理器: TaskManager,
    会话: AsyncSession,
    *,
    租户: uuid.UUID | None = None,
    业务会话: uuid.UUID | None = None,
    幂等键: str | None = None,
    契约: TaskDispatchMessage | None = None,
) -> tuple[TaskRecord, uuid.UUID, uuid.UUID]:
    """建一个任务，返回（记录，租户 ID，会话 ID）。"""
    租户id = 租户 or uuid.uuid4()
    会话id = 业务会话 or uuid.uuid4()
    记录 = await 管理器.create_task(
        会话,
        tenant_id=租户id,
        session_id=会话id,
        user_id=uuid.uuid4(),
        input_payload={"q": "查付款记录"},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=幂等键,
        message_contract=契约,
    )
    return 记录, 租户id, 会话id


# --------------------------------------------------------------------------------------
# 组 1 · 新建即登记
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_新建任务同事务登记一条事件() -> None:
    """新建 Task ⇒ **恰好一条** Outbox 事件被登记。"""
    仓储 = FakeTaskRepository()
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    记录, 租户id, _会话id = await _建任务(管理器, 会话)

    assert len(事件仓储.已登记) == 1, "新建 Task 必须登记一条事件"
    事件 = 事件仓储.已登记[0]
    assert 事件.tenant_id == 租户id
    assert 事件.aggregate_id == 记录.id
    assert 事件.aggregate_type == "task"


@pytest.mark.asyncio
async def test_契约的event_id逐字等于事件主键() -> None:
    """契约里的 ``event_id`` 与 ``outbox_event.id`` **必须是同一个**。

    消费端拿 ``event_id`` 做投递去重；两处不一致 ⇒ 去重失效，
    同一条消息会被执行两次。
    """
    仓储 = FakeTaskRepository()
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    await _建任务(管理器, 会话)

    事件 = 事件仓储.已登记[0]
    assert isinstance(事件.payload, str)
    契约 = parse_task_dispatch(事件.payload)
    assert 契约.event_id == 事件.id


@pytest.mark.asyncio
async def test_载荷可反序列化回同一个契约对象() -> None:
    """载荷是**契约的序列化文本**，能原样解析回契约对象。"""
    仓储 = FakeTaskRepository()
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    记录, 租户id, 会话id = await _建任务(管理器, 会话)

    事件 = 事件仓储.已登记[0]
    assert isinstance(事件.payload, str), "载荷必须是契约的序列化文本，不是裸 dict"
    契约 = parse_task_dispatch(事件.payload)
    assert 契约.task_id == 记录.id
    assert 契约.tenant_id == 租户id
    assert 契约.session_id == 会话id
    assert 契约.attempt == 1
    assert 契约.message_version == 1


@pytest.mark.asyncio
async def test_事件类型与路由键与规格拓扑一致() -> None:
    """事件类型与路由键必须与规格 §11.1 **逐字**一致。"""
    仓储 = FakeTaskRepository()
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    await _建任务(管理器, 会话)

    事件 = 事件仓储.已登记[0]
    assert 事件.event_type == OutboxEventType.TASK_CREATED.value
    assert 事件.routing_key == "task.created"
    assert 事件.message_version == 1


@pytest.mark.asyncio
async def test_事件幂等键为任务标识() -> None:
    """事件另设业务幂等键 = Task ID（租户内唯一）。"""
    仓储 = FakeTaskRepository()
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    记录, _, _ = await _建任务(管理器, 会话)

    assert 事件仓储.已登记[0].idempotency_key == str(记录.id)


# --------------------------------------------------------------------------------------
# 组 2 · 幂等命中不发第二条
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_幂等命中返回既有任务且不发第二条事件() -> None:
    """幂等重放 ⇒ **返回既有 Task**，且**不登记第二条事件**（裁决 D16）。

    事件表达的是「这个 Task 被创建了」这一**业务事实**；重放不是新事实。
    """
    仓储 = FakeTaskRepository()
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())
    租户 = uuid.uuid4()
    业务会话 = uuid.uuid4()
    键 = "submit-1"

    第一次, _, _ = await _建任务(
        管理器, 会话, 租户=租户, 业务会话=业务会话, 幂等键=键
    )
    第二次, _, _ = await _建任务(
        管理器, 会话, 租户=租户, 业务会话=业务会话, 幂等键=键
    )

    assert 第二次.id == 第一次.id
    assert len(仓储.已建) == 1, "幂等命中不得新建 Task"
    assert len(事件仓储.已登记) == 1, "幂等命中不得登记第二条事件"


@pytest.mark.asyncio
async def test_并发窗口撞约束时不登记事件() -> None:
    """并发窗口里插入撞唯一约束 ⇒ **不登记任何事件**。

    撞约束意味着「这个 Task 已经有人建过了」—— 事件由**那个**请求登记，
    本次再登记一条就是重复。
    """
    仓储 = FakeTaskRepository()
    仓储.撞约束 = "agent_task_tenant_id_idempotency_key_key"
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    with pytest.raises(TaskIdempotencyConflictError):
        await _建任务(管理器, 会话, 幂等键="submit-1")

    assert 事件仓储.已登记 == [], "插入失败时不得留下孤儿事件"


# --------------------------------------------------------------------------------------
# 组 3 · 调用方显式传入契约
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_显式契约的事件标识与尝试次数以调用方为准() -> None:
    """调用方显式传入契约 ⇒ **事件 ID 与 attempt** 以调用方为准。"""
    仓储 = FakeTaskRepository()
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())
    租户 = uuid.uuid4()
    业务会话 = uuid.uuid4()
    事件标识 = uuid.uuid4()

    记录, _, _ = await _建任务(
        管理器,
        会话,
        租户=租户,
        业务会话=业务会话,
        契约=TaskDispatchMessage(
            event_id=事件标识,
            tenant_id=租户,
            task_id=uuid.uuid4(),  # 调用方**不可能**知道真实 Task ID
            session_id=业务会话,
            attempt=2,
        ),
    )

    事件 = 事件仓储.已登记[0]
    assert isinstance(事件.payload, str)
    契约 = parse_task_dispatch(事件.payload)
    assert 事件.id == 事件标识, "事件主键必须用调用方给的事件标识"
    assert 契约.event_id == 事件标识
    assert 契约.attempt == 2, "重试场景的 attempt 必须由调用方给"
    assert 契约.task_id == 记录.id, "Task ID 一律以实际建出的 Task 为准"


@pytest.mark.asyncio
async def test_契约的租户与本次调用不一致时报错且不落库() -> None:
    """契约的租户与入参不一致 ⇒ **报错**，且**什么都没落**。

    静默覆盖会让调用方的错误无声消失 —— 事件指向的会话与调用方以为的
    不一致，要到 Worker 消费时才暴露。
    """
    仓储 = FakeTaskRepository()
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    with pytest.raises(TaskMessageContractMismatchError) as 异常信息:
        await _建任务(
            管理器,
            会话,
            租户=uuid.uuid4(),
            契约=TaskDispatchMessage(
                event_id=uuid.uuid4(),
                tenant_id=uuid.uuid4(),  # 与入参**不同**的租户
                task_id=uuid.uuid4(),
                session_id=uuid.uuid4(),
            ),
        )

    assert 异常信息.value.code == "TASK_MESSAGE_CONTRACT_MISMATCH"
    assert 异常信息.value.details["field"] == "tenant_id"
    assert 仓储.已建 == [], "校验失败不得建 Task"
    assert 事件仓储.已登记 == [], "校验失败不得登记事件"


@pytest.mark.asyncio
async def test_契约的会话与本次调用不一致时报错() -> None:
    """契约的会话与入参不一致 ⇒ 报错（``field`` 为 ``session_id``）。"""
    仓储 = FakeTaskRepository()
    事件仓储 = FakeOutboxRepository()
    管理器 = _造管理器(仓储, 事件仓储)
    会话 = cast(AsyncSession, FakeWriteSession())
    租户 = uuid.uuid4()

    with pytest.raises(TaskMessageContractMismatchError) as 异常信息:
        await _建任务(
            管理器,
            会话,
            租户=租户,
            业务会话=uuid.uuid4(),
            契约=TaskDispatchMessage(
                event_id=uuid.uuid4(),
                tenant_id=租户,
                task_id=uuid.uuid4(),
                session_id=uuid.uuid4(),  # 与入参**不同**的会话
            ),
        )

    assert 异常信息.value.details["field"] == "session_id"
    assert 事件仓储.已登记 == []
