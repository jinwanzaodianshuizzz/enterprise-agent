"""``runtime.outbox_event`` 的 Repository
（Phase 0.5C-01 · EA-05C01-T06 · Issue #22）。

**核心用途**：让「写 Task 状态」与「写 Outbox 事件」落在**同一个事务**内
（CLAUDE.md §4.13 Outbox Pattern）。本仓储**不开事务** —— 事务边界由调用方
用 ``transaction()`` 划定，这正是同事务写入得以成立的前提。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository, affected_rows
from enterprise_agent.runtime.outbox.models import OutboxEvent, OutboxStatus

__all__ = ["OutboxEventRecord", "OutboxRepository"]


@dataclass(frozen=True)
class OutboxEventRecord:
    """Outbox 事件的领域值对象。"""

    id: uuid.UUID
    tenant_id: uuid.UUID
    aggregate_type: str
    aggregate_id: uuid.UUID
    event_type: str
    routing_key: str
    payload: dict[str, Any] | str
    idempotency_key: str | None
    message_version: int
    status: str
    publish_attempt: int
    last_error: str | None
    next_attempt_at: datetime | None
    published_at: datetime | None
    created_at: datetime


def _to_record(obj: OutboxEvent) -> OutboxEventRecord:
    """ORM 对象 → 领域值对象。"""
    return OutboxEventRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        aggregate_type=obj.aggregate_type,
        aggregate_id=obj.aggregate_id,
        event_type=obj.event_type,
        routing_key=obj.routing_key,
        payload=obj.payload,
        idempotency_key=obj.idempotency_key,
        message_version=obj.message_version,
        status=obj.status,
        publish_attempt=obj.publish_attempt,
        last_error=obj.last_error,
        next_attempt_at=obj.next_attempt_at,
        published_at=obj.published_at,
        created_at=obj.created_at,
    )


class OutboxRepository(Repository[OutboxEvent, OutboxEventRecord]):
    """Outbox 事件仓储。"""

    model = OutboxEvent
    entity_name = "Outbox 事件"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_record``）。"""
        super().__init__(_to_record)

    async def append(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        aggregate_type: str,
        aggregate_id: uuid.UUID,
        event_type: str,
        routing_key: str,
        payload: dict[str, Any] | str,
        idempotency_key: str | None = None,
        message_version: int = 1,
        event_id: uuid.UUID | None = None,
    ) -> OutboxEventRecord:
        """登记一条待投递事件（**不提交**）。

        调用方与「写 Task 状态」共用同一个 ``transaction()``，
        即得 Outbox 的原子性保证。

        :param payload: 消息载荷 —— **契约的序列化结果**
            （``TaskDispatchMessage.model_dump_json()``，即一段 JSON 文本），
            也接受裸 dict（历史调用方）。
        :param idempotency_key: 业务幂等键；``None`` 表示**不参与去重**
            （此时该行被部分唯一索引的谓词排除）。
        :param message_version: 消息契约版本；当前恒为 ``1``。
        :param event_id: **显式指定**事件主键；``None`` 时由 ORM 的
            ``default=new_uuid7`` 在 flush 时生成。

            **为什么需要显式指定** —— 消息契约里的 ``event_id`` 必须与
            ``outbox_event.id`` **逐字相等**（消费端拿它做投递去重），
            而契约是在**事件登记之前**就构造好的。生产者因此**预分配**
            一个 UUID：先把它放进契约，再把同一个 UUID 交给本方法
            （裁决 D16 / J3）。不显式指定时，契约里就放不进这个 ID。
        """
        obj = OutboxEvent(
            tenant_id=tenant_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            routing_key=routing_key,
            payload=payload,
            idempotency_key=idempotency_key,
            message_version=message_version,
            status=OutboxStatus.PENDING.value,
        )
        if event_id is not None:
            # **显式赋值**，而不是依赖 ORM 的 ``default=new_uuid7`` ——
            # 契约里已经带着这个 ID，两处必须是同一个。
            obj.id = event_id
        session.add(obj)
        await session.flush()
        return _to_record(obj)

    async def find_by_idempotency_key(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        idempotency_key: str,
    ) -> OutboxEventRecord | None:
        """按 ``(tenant_id, idempotency_key)`` 查找 Outbox 事件。

        **幂等键作用域含 ``tenant_id``**（ADR-0034 D5）—— 不同租户用同一个
        键互不相干。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :param idempotency_key: 业务幂等键。
        :return: 命中的事件；未命中返回 ``None``。
        """
        result = await session.execute(
            select(OutboxEvent).where(
                OutboxEvent.tenant_id == tenant_id,
                OutboxEvent.idempotency_key == idempotency_key,
            )
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_record(obj)

    async def list_pending(
        self, session: AsyncSession, *, limit: int = 100
    ) -> list[OutboxEventRecord]:
        """列出待投递事件（按创建时间排序）。

        **只列 ``PENDING``** —— 这是**纯读**的观察接口（不带锁），
        与 :meth:`claim_pending` 的「可领取」口径**不同**：
        ``RETRYING`` 的事件要等 ``next_attempt_at`` 到期才可领取，
        不属于「待投递」。

        **需要可领取口径**（含到期的 ``RETRYING``）时用 :meth:`claim_pending`。
        """
        result = await session.execute(
            select(OutboxEvent)
            .where(OutboxEvent.status == OutboxStatus.PENDING.value)
            .order_by(OutboxEvent.created_at)
            .limit(limit)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def claim_pending(
        self, session: AsyncSession, *, limit: int = 100
    ) -> list[OutboxEventRecord]:
        """**锁定**并取出一批**可投递**事件（``FOR UPDATE SKIP LOCKED``）。

        **可投递 = 待投递 或 已到期的退避重投**：

        * ``status = 'PENDING'`` —— 从未投递过；
        * ``status = 'RETRYING'`` **且** ``next_attempt_at <= now()`` ——
          上次投递失败、退避已到期。

        **与 :meth:`list_pending` 的区别有两个** —— 一是「锁」：
        ``list_pending`` 只是 ``SELECT``，多个投递器实例会捞到**同一批**事件，
        各投一遍（重复投递）；二是「口径」：``list_pending`` 只列 ``PENDING``。

        **与既有行为的差别**（Phase 2.0d · ADR-0045）—— 退避重试让
        **投递失败不再永久丢失**：失败的事件落 ``RETRYING`` 并带一个
        「下次可领取时刻」，到期后由本方法重新捞起。

        **为什么不加「认领列」**（``claimed_by`` / ``claimed_at``）——
        那要改表结构，而 ``SKIP LOCKED`` 已经能给出同样的互斥效果；
        本切片**不引入**认领列（规格 §16.2）。

        **锁的寿命由事务边界决定** —— 行锁在事务提交 / 回滚时释放。
        因此本方法**必须在事务内调用**：锁不住就等于没锁。
        投递器把「抢占 → 投递 → 标记」放在**同一个事务**里
        （规格 §8.2），正是这个道理。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**；
            调用方需保证处于事务中，否则行锁立即释放。
        :param limit: 本批最多取多少条。
        :return: 已锁定的可投递事件（按创建时间排序）。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            select(OutboxEvent)
            .where(
                or_(
                    OutboxEvent.status == OutboxStatus.PENDING.value,
                    and_(
                        OutboxEvent.status == OutboxStatus.RETRYING.value,
                        OutboxEvent.next_attempt_at.is_not(None),
                        OutboxEvent.next_attempt_at <= now,
                    ),
                )
            )
            .order_by(OutboxEvent.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def mark_published(
        self, session: AsyncSession, event_id: uuid.UUID, *, published_at: datetime
    ) -> bool:
        """标记为已投递 —— **条件更新**，由**受影响行数**判定成败。

        条件是「当前仍是 ``PENDING`` **或** ``RETRYING``」——
        多个投递器并发取同一事件时，只有一个能成功标记；
        而**退避重投**的那次（状态已是 ``RETRYING``）也必须能标成功，
        否则它永远停在 ``RETRYING`` 里。

        **顺带推进 ``publish_attempt``** —— 该列语义扩展为
        「**累计投递次数**」（含成功那次），规格 §9.3 / 裁决 J3。
        """
        result = await session.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.status.in_(
                    (OutboxStatus.PENDING.value, OutboxStatus.RETRYING.value)
                ),
            )
            .values(
                status=OutboxStatus.PUBLISHED.value,
                published_at=published_at,
                publish_attempt=OutboxEvent.publish_attempt + 1,
            )
        )
        return affected_rows(result) == 1

    async def mark_retry(
        self,
        session: AsyncSession,
        event_id: uuid.UUID,
        *,
        last_error: str,
        next_attempt_at: datetime,
    ) -> bool:
        """标记投递失败但**可重试** —— 落 ``RETRYING`` + 写入下次可领取时刻。

        **条件更新**（当前是 ``PENDING`` 或 ``RETRYING``）——
        已被别人标成终态（``PUBLISHED`` / ``FAILED``）的行**不再被改写**。

        :param next_attempt_at: 下次可领取时刻 —— 退避调度依据；
            **必填** —— 没有它，``RETRYING`` 的行永远捞不起来。
        """
        result = await session.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.status.in_(
                    (OutboxStatus.PENDING.value, OutboxStatus.RETRYING.value)
                ),
            )
            .values(
                status=OutboxStatus.RETRYING.value,
                last_error=last_error,
                next_attempt_at=next_attempt_at,
                publish_attempt=OutboxEvent.publish_attempt + 1,
            )
        )
        return affected_rows(result) == 1

    async def mark_failed(
        self, session: AsyncSession, event_id: uuid.UUID, *, last_error: str
    ) -> bool:
        """标记投递失败**且已达重试上限** —— 落 ``FAILED`` **终态**。

        **条件更新**（当前是 ``PENDING`` 或 ``RETRYING``）——
        已被别人标成 ``PUBLISHED`` 的行**不再被改写**。

        **终态** —— 不再自动重投；``last_error`` 保留供人工排查
        （规格 §9.3）。

        **为什么没有「无条件置 ``FAILED``」的路径**（裁决 J2）——
        可重试的失败一律走 :meth:`mark_retry`；本方法只承接
        「已达上限、放弃」这一种终局。
        """
        result = await session.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.status.in_(
                    (OutboxStatus.PENDING.value, OutboxStatus.RETRYING.value)
                ),
            )
            .values(
                status=OutboxStatus.FAILED.value,
                last_error=last_error,
                publish_attempt=OutboxEvent.publish_attempt + 1,
            )
        )
        return affected_rows(result) == 1
