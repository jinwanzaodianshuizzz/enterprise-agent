"""``TaskManager.create_task`` 的**业务幂等**单元测试
（Phase 2.0 前置 · ADR-0035 · 票据 EA-2P0-T04）。

覆盖 ADR-0035 D1 ~ D4 的全部语义：

1. **无幂等键** → 不启用去重，每次新建；
2. **命中既有 Task** → **返回既有 Task**，不新建、不报错；
3. **命中但属于另一个会话** → 抛 ``TaskIdempotencyConflictError``；
4. **并发窗口**（先查未命中 → 插入撞唯一约束 → 再查命中）→ 返回既有 Task，
   且 INSERT 发生在 **SAVEPOINT** 内；
5. **撞约束却读不回** → 领域异常（不是裸 ``IntegrityError``）；
6. **撞别的完整性故障** → 原样抛出（不掩盖真实故障）。

**为什么用假仓储而不是真数据库** —— 本文件测的是**协调逻辑**
（两级保护、会话校验、异常翻译）；数据层的唯一约束由集成测试覆盖。
"""

from __future__ import annotations

import uuid
from typing import cast

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.errors import TaskIdempotencyConflictError
from enterprise_agent.runtime.task.manager import TaskManager

from .._support.outbox_fakes import FakeOutboxRepository
from .._support.task_fakes import FakeTaskRepository, FakeWriteSession, make_task_record

pytestmark = pytest.mark.unit

#: ``(tenant_id, idempotency_key)`` 的唯一约束名 —— 与 ORM / DDL 逐字一致。
唯一约束名 = "agent_task_tenant_id_idempotency_key_key"

def _造管理器(仓储: FakeTaskRepository) -> TaskManager:
    """装配一个 TaskManager（注入替身仓储）。

    **Outbox 仓储也要注入** —— ``create_task`` 现在**同事务登记**事件
    （切片 B · EA-2B0-T11）；不注入就会走到真实仓储去碰数据库。
    """
    return TaskManager(tasks=仓储, outbox=FakeOutboxRepository())  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# 组 1 · 无幂等键
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_无幂等键时不去重() -> None:
    """``idempotency_key=None`` ⇒ **不启用**去重，每次都新建。"""
    仓储 = FakeTaskRepository()
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    第一次 = await 管理器.create_task(
        会话,
        tenant_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
    )
    第二次 = await 管理器.create_task(
        会话,
        tenant_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
    )

    assert 第一次.id != 第二次.id
    assert len(仓储.已建) == 2


# --------------------------------------------------------------------------------------
# 组 2 · 幂等命中
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_命中既有Task时返回既有行且不新建() -> None:
    """同一 ``(tenant_id, key)`` 再次登记 ⇒ **返回既有 Task**，不新建。"""
    仓储 = FakeTaskRepository()
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, FakeWriteSession())
    租户 = uuid.uuid4()
    业务会话 = uuid.uuid4()
    键 = "submit-1"

    第一次 = await 管理器.create_task(
        会话,
        tenant_id=租户,
        session_id=业务会话,
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )
    第二次 = await 管理器.create_task(
        会话,
        tenant_id=租户,
        session_id=业务会话,
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )

    assert 第二次.id == 第一次.id
    assert len(仓储.已建) == 1, "幂等命中不得新建 Task"


@pytest.mark.asyncio
async def test_不同租户同一键互不影响() -> None:
    """幂等键作用域**含** ``tenant_id`` —— 不同租户用同一个键互不相干。"""
    仓储 = FakeTaskRepository()
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, FakeWriteSession())
    键 = "submit-1"

    甲 = await 管理器.create_task(
        会话,
        tenant_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )
    乙 = await 管理器.create_task(
        会话,
        tenant_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )

    assert 甲.id != 乙.id
    assert len(仓储.已建) == 2


@pytest.mark.asyncio
async def test_命中但属于另一个会话时抛冲突异常() -> None:
    """同一键但 ``session_id`` 不同 ⇒ 抛 ``TaskIdempotencyConflictError``。

    **静默放行不可接受** —— 那会让第二次提交的消息落到第一个会话的 Task 里，
    用户在自己的会话里看不到那条消息（ADR-0035 D4）。
    """
    仓储 = FakeTaskRepository()
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, FakeWriteSession())
    租户 = uuid.uuid4()
    键 = "submit-1"

    await 管理器.create_task(
        会话,
        tenant_id=租户,
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )

    with pytest.raises(TaskIdempotencyConflictError) as 异常信息:
        await 管理器.create_task(
            会话,
            tenant_id=租户,
            session_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            input_payload={},
            config_snapshot_id=uuid.uuid4(),
            idempotency_key=键,
        )

    assert 异常信息.value.code == "TASK_IDEMPOTENCY_CONFLICT"
    assert 异常信息.value.details["reason"] == "SESSION_MISMATCH"
    assert 异常信息.value.details["idempotency_key"] == 键


# --------------------------------------------------------------------------------------
# 组 3 · 并发窗口与异常翻译
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_撞唯一约束后读回既有Task() -> None:
    """并发窗口：插入撞唯一约束 → 回滚到 SAVEPOINT → 同事务内读回既有行。

    撞约束**不是错误**，是「已经有人建过了」的正常结果（ADR-0035 D3）。
    """
    仓储 = FakeTaskRepository()
    仓储.先查未命中 = True
    仓储.撞约束 = 唯一约束名
    既有 = make_task_record(租户标识=uuid.uuid4(), 幂等键="submit-1")
    # **预置**既有行 —— 模拟「并发窗口里另一个请求刚建过」。
    仓储.既有[(既有.tenant_id, "submit-1")] = 既有
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, FakeWriteSession())
    租户 = 既有.tenant_id

    视图 = await 管理器.create_task(
        会话,
        tenant_id=租户,
        session_id=既有.session_id,
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key="submit-1",
    )

    assert 视图.id == 既有.id, "撞约束后必须读回既有行，而不是报错"
    assert 仓储.保存点深度 == [1], (
        f"INSERT 必须发生在 SAVEPOINT 内（深度应为 1）：{仓储.保存点深度}"
    )


@pytest.mark.asyncio
async def test_撞约束却读不回时抛领域异常() -> None:
    """撞唯一约束却**读不回**既有行 ⇒ 领域异常（不是裸 ``IntegrityError``）。

    裸 ``IntegrityError`` 穿出 Runtime 层 = 上层拿到基础设施层的异常类型。
    """
    仓储 = FakeTaskRepository()
    仓储.撞约束 = 唯一约束名
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    with pytest.raises(TaskIdempotencyConflictError) as 异常信息:
        await 管理器.create_task(
            会话,
            tenant_id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            input_payload={},
            config_snapshot_id=uuid.uuid4(),
            idempotency_key="submit-1",
        )

    assert 异常信息.value.details["reason"] == "REFERENCE_UNREADABLE"
    assert isinstance(异常信息.value.__cause__, IntegrityError), (
        "原始 IntegrityError 必须以 __cause__ 保留（诊断链不得丢）"
    )


@pytest.mark.asyncio
async def test_撞其它完整性故障时原样抛出() -> None:
    """撞**别的**完整性故障（外键违规等）⇒ 原样抛 ``IntegrityError``。

    把所有完整性故障一律翻译成「重复登记」会**掩盖真实故障**（ADR-0035 D3）。
    """
    仓储 = FakeTaskRepository()
    仓储.撞约束 = "agent_task_session_id_fkey"
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, FakeWriteSession())

    with pytest.raises(IntegrityError):
        await 管理器.create_task(
            会话,
            tenant_id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            input_payload={},
            config_snapshot_id=uuid.uuid4(),
            idempotency_key="submit-1",
        )
