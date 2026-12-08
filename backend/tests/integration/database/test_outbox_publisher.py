"""Outbox 投递器的集成测试（Phase 2.0b · 切片 B · EA-2B0-T05）。

覆盖票面要求的三组行为（**真实 PostgreSQL**）：

1. **投递成功** → 事件状态为 ``PUBLISHED`` 且 ``published_at`` **非空**；
2. **投递失败** → 事件状态为 ``FAILED`` 且 ``publish_attempt + 1``；
3. **真并发** —— 两个投递器实例抢同一批 → **各取各的、无重复投递**。

另加两条：

* **``FAILED`` 事件不再被抢占** —— 重投属切片 D（规格 §8.3）；
* **抢占用「跳锁」语义** —— 一个事务锁住的事件**不阻塞**另一个抢占者，
  且**取不到**（这正是 ``FOR UPDATE SKIP LOCKED`` 的行为）。

**用独立库（``standalone_session_factory``）而不是快路径会话** ——
快路径的外层事务永不提交，验证不了「投递与标记同事务」的真实语义。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, cast

import pytest
from sqlalchemy import func, select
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


# --------------------------------------------------------------------------------------
# 假件与辅助
# --------------------------------------------------------------------------------------


def _作用域(
    工厂: async_sessionmaker[AsyncSession],
) -> Any:
    """造一个**真实事务**的会话作用域 —— 事务边界由基础设施层划定。"""
    return lambda: transaction(工厂)


def _策略() -> OutboxRetryPolicy:
    """退避策略 —— base 2 秒 / 封顶 300 秒 / 最多投递 10 次。"""
    return OutboxRetryPolicy(base_seconds=2.0, max_seconds=300.0, max_attempts=10)


async def _种事件(
    工厂: async_sessionmaker[AsyncSession], *, 条数: int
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


async def _查状态(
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


# --------------------------------------------------------------------------------------
# 投递成功 / 失败
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_投递成功标记已发布且发布时间非空(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """投递成功 → ``PUBLISHED`` + ``published_at`` **非空**。"""
    租户id = await _种事件(standalone_session_factory, 条数=1)
    端口 = FakeMessagePort()
    投递器 = OutboxPublisher(
        port=cast(MessagePort, 端口),
        write_scope=_作用域(standalone_session_factory),
        retry_policy=_策略(),
    )

    结果 = await 投递器.publish_batch()

    assert 结果.published == 1
    assert 结果.failed == 0

    事件们 = await _查状态(standalone_session_factory, 租户id=租户id)
    assert len(事件们) == 1
    assert 事件们[0].status == OutboxStatus.PUBLISHED.value
    assert 事件们[0].published_at is not None
    assert 事件们[0].last_error is None


@pytest.mark.asyncio
async def test_投递失败标记可重试且发布次数加一(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """投递失败 → ``RETRYING`` + ``publish_attempt + 1``（Phase 2.0d 语义变更）。

    **原来失败即落 ``FAILED``（终态）** —— 一次 MQ 抖动就永久丢掉一个事件；
    现在未达上限的失败落 ``RETRYING`` + 写入下次可领取时刻。
    """
    租户id = await _种事件(standalone_session_factory, 条数=1)
    端口 = FakeMessagePort(fail_key="task.created")
    投递器 = OutboxPublisher(
        port=cast(MessagePort, 端口),
        write_scope=_作用域(standalone_session_factory),
        retry_policy=_策略(),
    )

    结果 = await 投递器.publish_batch()

    assert 结果.published == 0
    assert 结果.failed == 1
    assert 结果.retrying == 1

    事件们 = await _查状态(standalone_session_factory, 租户id=租户id)
    assert 事件们[0].status == OutboxStatus.RETRYING.value
    assert 事件们[0].publish_attempt == 1
    assert 事件们[0].published_at is None
    assert 事件们[0].next_attempt_at is not None
    assert 事件们[0].last_error is not None
    assert "模拟投递失败" in 事件们[0].last_error


@pytest.mark.asyncio
async def test_失败事件不再被抢占(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """失败的事件**当轮不再被抢占** —— 退避未到期（Phase 2.0d）。

    退避到期后会被重新捞起 —— 那一条由
    ``test_outbox_retry.py::test_到期后被重新领取并可重投成功`` 承担。
    """
    await _种事件(standalone_session_factory, 条数=1)
    端口 = FakeMessagePort(fail_key="task.created")
    投递器 = OutboxPublisher(
        port=cast(MessagePort, 端口),
        write_scope=_作用域(standalone_session_factory),
        retry_policy=_策略(),
    )

    await 投递器.publish_batch()
    第二轮 = await 投递器.publish_batch()

    assert 第二轮.claimed == 0
    assert 第二轮.published == 0
    assert len(端口.published) == 0


# --------------------------------------------------------------------------------------
# 抢占语义（跳锁）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_抢占跳过已被锁住的事件(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """一个事务锁住的事件 → 另一个抢占者**取不到它、也不被它阻塞**。

    这正是 ``FOR UPDATE SKIP LOCKED`` 的行为：
    **跳过**而不是**等待** —— 等待会让两个投递器**串行化**，
    投递吞吐直接减半。
    """
    租户id = await _种事件(standalone_session_factory, 条数=4)
    仓储 = OutboxRepository()

    async with transaction(standalone_session_factory) as 会话甲:
        甲批 = await 仓储.claim_pending(会话甲, limit=2)
        assert len(甲批) == 2

        # 会话甲**尚未提交** —— 锁还在。
        async with transaction(standalone_session_factory) as 会话乙:
            乙批 = await 仓储.claim_pending(会话乙, limit=2)

            assert len(乙批) == 2
            assert {事件.id for 事件 in 甲批}.isdisjoint({事件.id for 事件 in 乙批})

        await 会话甲.rollback()

    事件们 = await _查状态(standalone_session_factory, 租户id=租户id)
    assert len(事件们) == 4
    assert all(事件.status == OutboxStatus.PENDING.value for 事件 in 事件们)


# --------------------------------------------------------------------------------------
# 真并发：两个投递器各取各的
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_两个投递器并发抢占各取各的无重复投递(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """两个投递器实例**并发**抢同一批 → 各取各的，**每条事件只投递一次**。

    **为什么这不是「本来就该如此」** —— 若抢占不带行锁（退化成
    ``list_pending`` 的纯 ``SELECT``），两个实例会捞到**同一批**事件，
    每条被投递**两次**；若带锁但**不跳锁**，后到者会**阻塞**到前者提交 ——
    投递吞吐直接减半（用例会超时失败）。

    ``耗时`` 参数让第一个投递器**握着行锁**做网络 IO，
    第二个投递器因此必然撞上「已锁定的行」。
    """
    租户id = await _种事件(standalone_session_factory, 条数=4)
    端口甲 = FakeMessagePort(delay=0.2)
    端口乙 = FakeMessagePort(delay=0.2)

    投递器甲 = OutboxPublisher(
        port=cast(MessagePort, 端口甲),
        write_scope=_作用域(standalone_session_factory),
        batch_size=2,
        retry_policy=_策略(),
    )
    投递器乙 = OutboxPublisher(
        port=cast(MessagePort, 端口乙),
        write_scope=_作用域(standalone_session_factory),
        batch_size=2,
        retry_policy=_策略(),
    )

    结果甲, 结果乙 = await asyncio.wait_for(
        asyncio.gather(投递器甲.publish_batch(), 投递器乙.publish_batch()),
        timeout=30,
    )

    # **各取各的** —— 两个投递器都抢到了活，且**互不重复**。
    assert 结果甲.claimed + 结果乙.claimed == 4
    assert 结果甲.claimed >= 1
    assert 结果乙.claimed >= 1

    发布们 = 端口甲.published + 端口乙.published
    assert len(发布们) == 4
    assert len({发布.routing_key for 发布 in 发布们}) == 4, (
        "同一事件被投递了多次 —— 抢占没有生效"
    )

    # 全部事件都被标记为已发布，且**没有一条失败**。
    事件们 = await _查状态(standalone_session_factory, 租户id=租户id)
    assert len(事件们) == 4
    assert all(事件.status == OutboxStatus.PUBLISHED.value for 事件 in 事件们)
    assert all(事件.published_at is not None for 事件 in 事件们)


@pytest.mark.asyncio
async def test_并发抢占后没有遗留的待投递事件(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """抢占**不重不漏** —— 反复投递直到取空，事件**一条不剩**地变成已发布。"""
    租户id = await _种事件(standalone_session_factory, 条数=6)
    端口 = FakeMessagePort()

    投递器 = OutboxPublisher(
        port=cast(MessagePort, 端口),
        write_scope=_作用域(standalone_session_factory),
        batch_size=2,
        retry_policy=_策略(),
    )

    # 每批 2 条 —— 6 条事件要 **3 批**才取完。
    for _ in range(3):
        await asyncio.wait_for(投递器.publish_batch(), timeout=30)

    取空 = await 投递器.publish_batch()
    assert 取空.claimed == 0

    assert len(端口.published) == 6
    assert len({发布.routing_key for 发布 in 端口.published}) == 6, "同一事件被投递了多次"

    事件们 = await _查状态(standalone_session_factory, 租户id=租户id)
    assert all(事件.status == OutboxStatus.PUBLISHED.value for 事件 in 事件们)

    计数 = await _查计数(standalone_session_factory, 租户id=租户id)
    assert 计数 == 6


async def _查计数(
    工厂: async_sessionmaker[AsyncSession], *, 租户id: uuid.UUID
) -> int:
    """统计该租户的事件总数。"""
    async with transaction(工厂) as 会话:
        return (
            await 会话.scalar(
                select(func.count())
                .select_from(OutboxEvent)
                .where(OutboxEvent.tenant_id == 租户id)
            )
        ) or 0
