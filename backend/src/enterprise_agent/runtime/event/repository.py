"""``runtime.agent_event`` 的 Repository（Phase 0.5C-01 · EA-05C01-T05 · Issue #21）。

事件是**只追加**的流水 —— 本仓储只提供追加与读取，**没有更新方法**
（事件的唯一变化是 ``seq`` 单调递增）。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**（返回 :class:`EventRecord` 值对象）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository
from enterprise_agent.runtime.event.models import AgentEvent

__all__ = ["EventRecord", "EventRepository"]


@dataclass(frozen=True)
class EventRecord:
    """事件的领域值对象。"""

    id: uuid.UUID
    tenant_id: uuid.UUID
    session_id: uuid.UUID
    task_id: uuid.UUID
    run_id: uuid.UUID | None
    seq: int
    event_type: str
    payload: dict[str, Any] | None
    created_at: datetime


def _to_record(obj: AgentEvent) -> EventRecord:
    """ORM 对象 → 领域值对象。"""
    return EventRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        session_id=obj.session_id,
        task_id=obj.task_id,
        run_id=obj.run_id,
        seq=obj.seq,
        event_type=obj.event_type,
        payload=obj.payload,
        created_at=obj.created_at,
    )


class EventRepository(Repository[AgentEvent, EventRecord]):
    """事件仓储。"""

    model = AgentEvent
    entity_name = "执行事件"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_record``）。"""
        super().__init__(_to_record)

    async def append(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        task_id: uuid.UUID,
        seq: int,
        event_type: str,
        payload: dict[str, Any] | None = None,
        run_id: uuid.UUID | None = None,
    ) -> EventRecord:
        """追加一条事件（**不提交**）。

        ``(task_id, seq)`` 唯一由**数据库**保证 —— 不做预检。
        """
        obj = AgentEvent(
            tenant_id=tenant_id,
            session_id=session_id,
            task_id=task_id,
            run_id=run_id,
            seq=seq,
            event_type=event_type,
            payload=payload,
        )
        session.add(obj)
        await session.flush()
        return _to_record(obj)

    async def list_by_task(
        self, session: AsyncSession, task_id: uuid.UUID
    ) -> list[EventRecord]:
        """列出 Task 的全部事件（按 seq 排序 —— 消费端据此保证顺序）。"""
        result = await session.execute(
            select(AgentEvent).where(AgentEvent.task_id == task_id).order_by(AgentEvent.seq)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def list_by_task_after(
        self,
        session: AsyncSession,
        *,
        task_id: uuid.UUID,
        after_seq: int,
        limit: int = 500,
    ) -> list[EventRecord]:
        """取该 Task 中 ``seq > after_seq`` 的事件（按 ``seq`` 升序）。

        **这是 SSE 补发用的查询**（Phase 2.0c · 切片 C · 规格 §8.4）——
        ``list_by_task`` 取的是**全部**事件，而 SSE 连接可能长时间挂着，
        每次都拉全量既费内存又费带宽。

        **``limit`` 是单次拉取上限** —— 防止一次性把全量事件灌进内存；
        SSE 侧**循环拉取**（拉满一批就接着拉下一批）。

        **走 ``UNIQUE(task_id, seq)`` 的索引** —— 条件 ``task_id = ? AND
        seq > ?`` 恰好命中该唯一约束的索引前缀。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param task_id: 目标 Task。
        :param after_seq: 游标 —— 只返回 ``seq`` **严格大于**它的事件。
        :param limit: 单次拉取上限。
        :return: 事件记录列表（按 ``seq`` 升序）。
        """
        result = await session.execute(
            select(AgentEvent)
            .where(AgentEvent.task_id == task_id, AgentEvent.seq > after_seq)
            .order_by(AgentEvent.seq)
            .limit(limit)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def list_by_session(
        self, session: AsyncSession, session_id: uuid.UUID
    ) -> list[EventRecord]:
        """列出会话的全部事件（按创建时间排序 —— SSE 回放用）。"""
        result = await session.execute(
            select(AgentEvent)
            .where(AgentEvent.session_id == session_id)
            .order_by(AgentEvent.created_at, AgentEvent.seq)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def next_seq(self, session: AsyncSession, task_id: uuid.UUID) -> int:
        """返回该 Task 的下一个事件序号（当前最大 ``seq`` + 1）。

        **注意**：这是**读-改-写**语义，仅用于「同一 Task 的事件由单一
        写入方顺序追加」的场景。需要严格并发安全时，应由调用方在
        事务内用唯一约束兜底（``(task_id, seq)`` 冲突即失败）。
        """
        result = await session.execute(
            select(AgentEvent.seq)
            .where(AgentEvent.task_id == task_id)
            .order_by(AgentEvent.seq.desc())
        )
        current = result.first()
        return 1 if current is None else current[0] + 1
