"""``runtime.agent_session`` 的 Repository（Phase 0.5C-01 · EA-05C01-T05 · Issue #21）。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**（返回 :class:`SessionRecord` 值对象）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import (
    Repository,
    affected_rows,
)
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

    async def find_by_id_for_owner(
        self,
        session: AsyncSession,
        *,
        session_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
    ) -> SessionRecord | None:
        """按主键查找会话，并**校验归属**（Phase 1.2 · EA-1120-T04）。

        **归属口径**（规格 §4.3）：``tenant_id`` 匹配**且**
        （``created_by`` 为 NULL **或**等于 ``user_id``）。

        ``created_by`` 可空是 DDL 事实 —— NULL 行对同租户可见。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话主键。
        :param tenant_id: 当前身份的租户标识。
        :param user_id: 当前身份的用户标识 —— 可空（无身份时只按租户过滤）。
        :return: 会话的领域值对象；不存在或不属于当前身份时返回 ``None``。
        """
        filters = [
            AgentSession.id == session_id,
            AgentSession.tenant_id == tenant_id,
        ]
        if user_id is not None:
            filters.append(
                (AgentSession.created_by.is_(None)) | (AgentSession.created_by == user_id)
            )

        result = await session.execute(select(AgentSession).where(*filters))
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_record(obj)

    async def list_by_tenant(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> list[SessionRecord]:
        """列出当前身份可见的会话（按 ``updated_at`` **倒序**）。

        **可见性口径**与 :meth:`find_by_id_for_owner` 一致。

        **为什么按 ``updated_at`` 倒序** —— 最近说过话的会话排前面。
        ``updated_at`` 在**追加消息时刷新**（见
        :meth:`~enterprise_agent.runtime.session.repository.SessionRepository.touch`），
        否则排序反映的只是「创建顺序」。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 当前身份的租户标识。
        :param user_id: 当前身份的用户标识 —— 可空。
        :param limit: 返回条数上限。
        :param offset: 跳过条数。
        :return: 会话的领域值对象列表。
        """
        filters = [AgentSession.tenant_id == tenant_id]
        if user_id is not None:
            filters.append(
                (AgentSession.created_by.is_(None)) | (AgentSession.created_by == user_id)
            )

        result = await session.execute(
            select(AgentSession)
            .where(*filters)
            .order_by(AgentSession.updated_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def count_by_tenant(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
    ) -> int:
        """统计当前身份可见的会话总数（不受分页影响）。"""
        filters = [AgentSession.tenant_id == tenant_id]
        if user_id is not None:
            filters.append(
                (AgentSession.created_by.is_(None)) | (AgentSession.created_by == user_id)
            )

        result = await session.execute(
            select(func.count()).select_from(AgentSession).where(*filters)
        )
        return int(result.scalar_one())

    async def touch(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
    ) -> bool:
        """刷新会话的 ``updated_at``（**不提交**）。

        **为什么需要**：会话列表按 ``updated_at`` 倒序，
        而追加消息**不改** ``agent_session`` 的任何列 —— 不刷新的话，
        「最近说过话的会话」永远排不到前面。

        **用条件更新而非「先查后写」**：受影响行数为 ``1`` 才算刷新成功，
        行数为 ``0`` 说明会话已被删除。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话主键。
        :return: 确实刷新了（受影响行数为 1）时为 ``True``。
        """
        result = await session.execute(
            update(AgentSession)
            .where(AgentSession.id == session_id)
            .values(updated_at=func.now())
        )
        return affected_rows(result) == 1
