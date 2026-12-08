"""Outbox 投递退避重试的集成测试（Phase 2.0d · 切片 D · EA-2D0-T02）。

覆盖 ADR-0045 的行为（**真实 PostgreSQL**）：

1. **投递失败落 ``RETRYING``** + 写入「下次可领取时刻」；
2. **未到期的 ``RETRYING`` 不被领取** —— 退避真的挡住了重投；
3. **到期后被重新领取** —— 退避到期即恢复投递能力；
4. **重投成功落 ``PUBLISHED``** —— 退避不是终态；
5. **达上限落 ``FAILED`` 终态** + 保留 ``last_error`` + **不再被领取**；
6. **两个投递器实例并发领取** ⇒ 互斥（``SKIP LOCKED``），不重复投递同一条。

真实 PostgreSQL，**不 mock** 约束与并发行为。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import enterprise_agent.application.orm_registry  # noqa: F401 —— 登记全部业务表
from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.runtime.messaging.outbox_publisher import (
    OutboxPublisher,
    OutboxRetryPolicy,
)
from enterprise_agent.runtime.outbox.models import OutboxEvent, OutboxStatus
from enterprise_agent.runtime.outbox.repository import OutboxRepository
from enterprise_agent.runtime.ports.messaging_port import MessagePort

from ..._support.messaging_fakes import FakeMessagePort
from .repo_helpers import seed_tenant

pytestmark = [pytest.mark.integration, pytest.mark.database]


def _作用域(工厂: async_sessionmaker[AsyncSession]) -> Any:
    """造一个**真实事务**的会话作用域 —— 事务边界由基础设施层划定。"""
    return lambda: transaction(工厂)


async def _种事件(
    工厂: async_sessionmaker[AsyncSession], *, 条数: int = 1
) -> uuid.UUID:
    """种下 ``条数`` 条待投递事件，返回租户标识。"""
    仓储 = OutboxRepository()
    async with transaction(工厂) as 会话:
        租户 = await seed_tenant(会话)
        for 序号 in range(条数):
            await 仓储.append(
                会话,
                tenant_id=租户.id,
                aggregate_type="task",
                aggregate_id=uuid.uuid4(),
                event_type="TASK_CREATED",
                routing_key=f"task.created.{序号}",
                payload={"序号": 序号},
            )
        return 租户.id


async def _查事件(
    工厂: async_sessionmaker[AsyncSession], *, 租户id: uuid.UUID
) -> list[OutboxEvent]:
    """读回该租户的全部事件（按创建顺序）。"""
    async with transaction(工厂) as 会话:
        结果 = await 会话.execute(
            select(OutboxEvent)
            .where(OutboxEvent.tenant_id == 租户id)
            .order_by(OutboxEvent.created_at)
        )
        return list(结果.scalars().all())


def _投递器(
    工厂: async_sessionmaker[AsyncSession],
    端口: FakeMessagePort,
    *,
    策略: OutboxRetryPolicy | None = None,
) -> OutboxPublisher:
    """造一个投递器（真实仓储 + 真实事务 + 假端口）。"""
    return OutboxPublisher(
        port=cast(MessagePort, 端口),
        write_scope=_作用域(工厂),
        retry_policy=策略
        or OutboxRetryPolicy(base_seconds=2.0, max_seconds=300.0, max_attempts=10),
    )


# --------------------------------------------------------------------------------------
# 1 · 失败落 RETRYING
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_投递失败落重试态并写入下次可领取时刻(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """失败且未达上限 ⇒ ``RETRYING`` + ``next_attempt_at`` **非空**。"""
    租户id = await _种事件(standalone_session_factory)
    端口 = FakeMessagePort(fail_key="task.created.0")
    投递器 = _投递器(standalone_session_factory, 端口)

    结果 = await 投递器.publish_batch()

    assert 结果.failed == 1
    assert 结果.retrying == 1
    assert 结果.exhausted == 0

    事件们 = await _查事件(standalone_session_factory, 租户id=租户id)
    assert len(事件们) == 1
    事件 = 事件们[0]
    assert 事件.status == OutboxStatus.RETRYING.value
    assert 事件.next_attempt_at is not None
    assert 事件.last_error is not None
    assert 事件.publish_attempt == 1


# --------------------------------------------------------------------------------------
# 2 · 未到期不被领取
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_未到期的重试不被领取(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """退避未到期 ⇒ **不被领取**（不重复投递）。"""
    租户id = await _种事件(standalone_session_factory)
    失败端口 = FakeMessagePort(fail_key="task.created.0")
    await _投递器(standalone_session_factory, 失败端口).publish_batch()

    # 退避 base = 2 秒 ⇒ 现在还没到期
    成功端口 = FakeMessagePort()
    结果 = await _投递器(standalone_session_factory, 成功端口).publish_batch()

    assert 结果.claimed == 0, "未到期的退避被领取了"
    assert 成功端口.published == []

    事件们 = await _查事件(standalone_session_factory, 租户id=租户id)
    assert 事件们[0].status == OutboxStatus.RETRYING.value


@pytest.mark.asyncio
async def test_到期后被重新领取并可重投成功(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """退避到期 ⇒ 重新被领取 ⇒ 重投成功落 ``PUBLISHED``。

    **退避不是终态** —— 这正是「投递失败不再永久丢失」的落点。
    """
    租户id = await _种事件(standalone_session_factory)
    失败端口 = FakeMessagePort(fail_key="task.created.0")
    await _投递器(standalone_session_factory, 失败端口).publish_batch()

    # 把退避时刻**拨到过去** —— 等真��� 2 秒不是测试该做的事
    async with transaction(standalone_session_factory) as 会话:
        await 会话.execute(
            select(OutboxEvent).where(OutboxEvent.tenant_id == 租户id)
        )
        from sqlalchemy import update

        await 会话.execute(
            update(OutboxEvent)
            .where(OutboxEvent.tenant_id == 租户id)
            .values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
        )

    成功端口 = FakeMessagePort()
    结果 = await _投递器(standalone_session_factory, 成功端口).publish_batch()

    assert 结果.claimed == 1
    assert 结果.published == 1
    assert len(成功端口.published) == 1

    事件们 = await _查事件(standalone_session_factory, 租户id=租户id)
    assert 事件们[0].status == OutboxStatus.PUBLISHED.value
    assert 事件们[0].published_at is not None
    assert 事件们[0].publish_attempt == 2


# --------------------------------------------------------------------------------------
# 3 · 达上限落终态
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_达上限落失败终态且不再被领取(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """达上限 ⇒ ``FAILED`` + ``last_error`` 保留 + **不再被领取**。"""
    租户id = await _种事件(standalone_session_factory)
    端口 = FakeMessagePort(fail_key="task.created.0")
    # 上限设为 1 ⇒ 本次失败即达上限
    投递器 = _投递器(
        standalone_session_factory,
        端口,
        策略=OutboxRetryPolicy(base_seconds=2.0, max_seconds=300.0, max_attempts=1),
    )

    结果 = await 投递器.publish_batch()

    assert 结果.failed == 1
    assert 结果.retrying == 0
    assert 结果.exhausted == 1

    事件们 = await _查事件(standalone_session_factory, 租户id=租户id)
    事件 = 事件们[0]
    assert 事件.status == OutboxStatus.FAILED.value
    assert 事件.last_error is not None
    assert 事件.next_attempt_at is None

    # **不再被领取** —— 终态
    再次 = await _投递器(standalone_session_factory, FakeMessagePort()).publish_batch()
    assert 再次.claimed == 0


# --------------------------------------------------------------------------------------
# 4 · 多投递器实例互斥
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_两个投递器实例并发领取互斥(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """两个实例并发领取 ⇒ **各取各的**，同一条不被投递两次。

    ``FOR UPDATE SKIP LOCKED`` 的既有互斥在**加入退避重试之后依然成立**
    —— 退避只是扩大了「可领取」的集合，没有削弱锁的语义。
    """
    import asyncio

    await _种事件(standalone_session_factory, 条数=10)

    端口甲 = FakeMessagePort()
    端口乙 = FakeMessagePort()
    投递器甲 = _投递器(standalone_session_factory, 端口甲)
    投递器乙 = _投递器(standalone_session_factory, 端口乙)

    await asyncio.gather(
        投递器甲.publish_batch(), 投递器乙.publish_batch()
    )

    已投递 = len(端口甲.published) + len(端口乙.published)
    assert 已投递 == 10, "同一条事件被投递了两次"
