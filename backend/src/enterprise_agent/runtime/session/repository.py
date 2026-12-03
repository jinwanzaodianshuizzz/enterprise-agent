"""``runtime.agent_session`` 的 Repository（Phase 0.5C-01 · EA-05C01-T05 · Issue #21）。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**（返回 :class:`SessionRecord` 值对象）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository
from enterprise_agent.runtime.session.models import AgentSession

__all__ = ["SessionRecord", "SessionRepository"]


@dataclass(frozen=True)
class SessionRecord:
    """会话的领域值对象。"""

    id: uuid.UUID
    tenant_id: uuid.UUID
    thread_id: uuid.UUID
    title: str | None
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


def _to_record(obj: AgentSession) -> SessionRecord:
    """ORM 对象 → 领域值对象。"""
    return SessionRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        thread_id=obj.thread_id,
        title=obj.title,
        created_by=obj.created_by,
        created_at=obj.created_at,
        updated_at=obj.updated_at,
    )


class SessionRepository(Repository[AgentSession, SessionRecord]):
    """会话仓储。"""

    model = AgentSession
    entity_name = "会话"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_record``）。"""
        super().__init__(_to_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        thread_id: uuid.UUID,
        title: str | None = None,
        created_by: uuid.UUID | None = None,
    ) -> SessionRecord:
        """新建会话（**不提交**）。"""
        obj = AgentSession(
            tenant_id=tenant_id,
            thread_id=thread_id,
            title=title,
            created_by=created_by,
        )
        session.add(obj)
        await session.flush()
        return _to_record(obj)

    async def find_by_thread_id(
        self, session: AsyncSession, thread_id: uuid.UUID
    ) -> SessionRecord | None:
        """按 ``thread_id`` 查找会话。

        ``thread_id`` 是 LangGraph Checkpointer 的会话标识，**全局唯一**。
        """
        result = await session.execute(
            select(AgentSession).where(AgentSession.thread_id == thread_id)
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_record(obj)
