"""Outbox 业务幂等约束与消息契约的集成测试
（Phase 2.0b · 切片 B · EA-2B0-T04）。

覆盖 V0003 的三项结构变更在**真实 PostgreSQL** 上的行为：

1. **业务幂等键** —— 同一 ``(tenant_id, idempotency_key)`` 重复登记 →
   唯一索引拒绝，**不产生第二条**；
2. **可空语义** —— ``idempotency_key`` 为 ``None`` 时**可以重复登记**
   （部分索引的谓词把这类行排除在外）；
3. **作用域** —— 幂等键的��名空间是**租户**：不同租户用同一个键互不冲突；
4. **事件类型枚举** —— ``event_type`` 非法取值被 CHECK 拒绝；
5. **契约往返** —— ``payload`` 存契约的序列化文本，读回后能反序列化回
   同一个消息对象。

真实 PostgreSQL，**不 mock** 约束行为。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import enterprise_agent.application.orm_registry  # noqa: F401 —— 登记全部业务表
from enterprise_agent.runtime.messaging.contracts import (
    OutboxEventType,
    TaskDispatchMessage,
    parse_task_dispatch,
)
from enterprise_agent.runtime.outbox.repository import OutboxRepository

from .repo_helpers import seed_tenant

pytestmark = [pytest.mark.integration, pytest.mark.database]


async def _登记(
    会话: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    idempotency_key: str | None,
    event_type: str = OutboxEventType.TASK_CREATED.value,
    payload: dict[str, object] | str | None = None,
) -> None:
    """登记一条 Outbox 事件（**不提交**）。"""
    仓储 = OutboxRepository()
    await 仓储.append(
        会话,
        tenant_id=tenant_id,
        aggregate_type="task",
        aggregate_id=uuid.uuid4(),
        event_type=event_type,
        routing_key="task.created",
        payload=payload if payload is not None else {"占位": True},
        idempotency_key=idempotency_key,
    )


# --------------------------------------------------------------------------------------
# 业务幂等键
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_同一租户同一幂等键重复登记被拒绝(db_session: AsyncSession) -> None:
    """同一 ``(tenant_id, idempotency_key)`` 登记两次 → 第二次被唯一索引拒绝。"""
    租户 = await seed_tenant(db_session)
    租户id = 租户.id

    await _登记(db_session, tenant_id=租户id, idempotency_key="task-1")
    await db_session.commit()

    with pytest.raises(IntegrityError):
        await _登记(db_session, tenant_id=租户id, idempotency_key="task-1")


@pytest.mark.asyncio
async def test_重复登记不产生第二条(db_session: AsyncSession) -> None:
    """冲突之后表里**仍只有一条** —— 幂等靠约束保证，不靠调用方自觉。"""
    租户 = await seed_tenant(db_session)
    租户id = 租户.id

    await _登记(db_session, tenant_id=租户id, idempotency_key="task-1")
    await db_session.commit()

    with pytest.raises(IntegrityError):
        await _登记(db_session, tenant_id=租户id, idempotency_key="task-1")
    await db_session.rollback()

    from sqlalchemy import func, select

    from enterprise_agent.runtime.outbox.models import OutboxEvent

    计数 = await db_session.scalar(
        select(func.count())
        .select_from(OutboxEvent)
        .where(OutboxEvent.tenant_id == 租户id)
    )
    assert 计数 == 1


@pytest.mark.asyncio
async def test_幂等键为空时可以重复登记(db_session: AsyncSession) -> None:
    """``idempotency_key`` 为 ``None`` → **可以重复**（不参与去重）。"""
    租户 = await seed_tenant(db_session)
    租户id = 租户.id

    await _登记(db_session, tenant_id=租户id, idempotency_key=None)
    await _登记(db_session, tenant_id=租户id, idempotency_key=None)
    await db_session.commit()

    from sqlalchemy import func, select

    from enterprise_agent.runtime.outbox.models import OutboxEvent

    计数 = await db_session.scalar(
        select(func.count())
        .select_from(OutboxEvent)
        .where(OutboxEvent.tenant_id == 租户id)
    )
    assert 计数 == 2


@pytest.mark.asyncio
async def test_幂等键作用域是租户(db_session: AsyncSession) -> None:
    """不同租户用**同一个**幂等键 → 互不冲突（作用域含 tenant_id）。"""
    租户甲 = await seed_tenant(db_session)
    租户甲id = 租户甲.id
    租户乙 = await seed_tenant(db_session)
    租户乙id = 租户乙.id

    await _登记(db_session, tenant_id=租户甲id, idempotency_key="共享键")
    await _登记(db_session, tenant_id=租户乙id, idempotency_key="共享键")
    await db_session.commit()


# --------------------------------------------------------------------------------------
# 事件类型枚举
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_非法事件类型被拒绝(db_session: AsyncSession) -> None:
    """``event_type`` 不在枚举取值域内 → CHECK 约束拒绝。"""
    租户 = await seed_tenant(db_session)
    租户id = 租户.id

    with pytest.raises(IntegrityError):
        await _登记(
            db_session, tenant_id=租户id, idempotency_key=None, event_type="NOT_A_TYPE"
        )


@pytest.mark.asyncio
async def test_合法事件类型被接受(db_session: AsyncSession) -> None:
    """枚举取值域内的 ``event_type`` → 正常写入。"""
    租户 = await seed_tenant(db_session)
    租户id = 租户.id

    await _登记(db_session, tenant_id=租户id, idempotency_key=None)
    await db_session.commit()


# --------------------------------------------------------------------------------------
# 消息契约往返
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_契约序列化文本可往返(db_session: AsyncSession) -> None:
    """``payload`` 存契约的序列化文本 → 读回后能反序列化回同一个消息。"""
    租户 = await seed_tenant(db_session)
    租户id = 租户.id
    消息 = TaskDispatchMessage(
        event_id=uuid.uuid4(),
        tenant_id=租户id,
        task_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
    )

    仓储 = OutboxRepository()
    记录 = await 仓储.append(
        db_session,
        tenant_id=租户id,
        aggregate_type="task",
        aggregate_id=消息.task_id,
        event_type=OutboxEventType.TASK_CREATED.value,
        routing_key="task.created",
        payload=消息.model_dump_json(),
        idempotency_key=None,
    )
    await db_session.commit()

    assert 记录.message_version == 1
    assert isinstance(记录.payload, str)
    assert parse_task_dispatch(记录.payload) == 消息


@pytest.mark.asyncio
async def test_消息版本默认值为一(db_session: AsyncSession) -> None:
    """``message_version`` 的服务端默认值为 ``1``（当前契约版本）。"""
    租户 = await seed_tenant(db_session)
    租户id = 租户.id

    仓储 = OutboxRepository()
    记录 = await 仓储.append(
        db_session,
        tenant_id=租户id,
        aggregate_type="task",
        aggregate_id=uuid.uuid4(),
        event_type=OutboxEventType.TASK_CREATED.value,
        routing_key="task.created",
        payload={"占位": True},
        idempotency_key=None,
    )
    await db_session.commit()

    assert 记录.message_version == 1
