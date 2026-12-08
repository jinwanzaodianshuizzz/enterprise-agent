"""``runtime.agent_message`` 的 Repository（Phase 1.2 · EA-1120-T02）。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**（返回 :class:`MessageRecord` 值对象）。

**``seq`` 的分配** —— 会话内单调递增（ADR-0019 R2），唯一约束
``(session_id, seq)`` 在**数据库层**兜底：本方法只做「读 max + 1」，
不做「先查后写」的并发保护 —— 那属 Phase 2 的 Session 并发约束
（ADR-0027 D2 已把该语义划出本阶段）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository
from enterprise_agent.runtime.message.models import AgentMessage, MessageRole

__all__ = ["MessageRecord", "MessageRepository"]


@dataclass(frozen=True)
class MessageRecord:
    """消息的领域值对象。"""

    id: uuid.UUID
    tenant_id: uuid.UUID
    session_id: uuid.UUID
    task_id: uuid.UUID | None
    run_id: uuid.UUID | None
    seq: int
    role: str
    content: str
    message_metadata: dict[str, Any] | None
    created_at: datetime


def _to_record(obj: AgentMessage) -> MessageRecord:
    """ORM 对象 → 领域值对象。"""
    return MessageRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        session_id=obj.session_id,
        task_id=obj.task_id,
        run_id=obj.run_id,
        seq=obj.seq,
        role=obj.role,
        content=obj.content,
        message_metadata=obj.message_metadata,
        created_at=obj.created_at,
    )


class MessageRepository(Repository[AgentMessage, MessageRecord]):
    """消息仓储。"""

    model = AgentMessage
    entity_name = "消息"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_record``）。"""
        super().__init__(_to_record)

    async def append(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        role: str,
        content: str,
        seq: int,
        task_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
        message_metadata: dict[str, Any] | None = None,
    ) -> MessageRecord:
        """追加一条消息（**不提交**）。

        ``(session_id, seq)`` 唯一由**数据库**保证 —— 不做预检。
        """
        obj = AgentMessage(
            tenant_id=tenant_id,
            session_id=session_id,
            task_id=task_id,
            run_id=run_id,
            seq=seq,
            role=role,
            content=content,
            message_metadata=message_metadata,
        )
        session.add(obj)
        await session.flush()
        return _to_record(obj)

    async def list_by_session(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
    ) -> list[MessageRecord]:
        """列出会话的全部消息（按 ``seq`` 升序 —— 消费端据此保证顺序）。"""
        result = await session.execute(
            select(AgentMessage)
            .where(AgentMessage.session_id == session_id)
            .order_by(AgentMessage.seq)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def has_assistant_for_task(
        self,
        session: AsyncSession,
        *,
        task_id: uuid.UUID,
    ) -> bool:
        """该 Task 名下是否**已有** ``assistant`` 消息。

        **缺口检测的判据**（Phase 2.0d · ADR-0044 D11）——
        Task 终态 ``SUCCEEDED`` 却**没有** assistant 消息 ⇒
        用户拿不到答案。

        **只看 assistant** —— ``user`` 消息（用户提问）在 Task 创建时就落了，
        用它判会**永远命中**，缺口就永远看不见。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param task_id: 目标 Task。
        :return: 有 assistant 消息返回 ``True``。
        """
        result = await session.execute(
            select(AgentMessage.id)
            .where(
                AgentMessage.task_id == task_id,
                AgentMessage.role == MessageRole.ASSISTANT.value,
            )
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def count_by_session(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
    ) -> int:
        """统计会话的消息条数。"""
        result = await session.execute(
            select(func.count())
            .select_from(AgentMessage)
            .where(AgentMessage.session_id == session_id)
        )
        return int(result.scalar_one())

    async def next_seq(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
    ) -> int:
        """返回该会话的下一个消息序号（当前最大 ``seq`` + 1）。

        **注意**：这是**读-改-写**语义 —— 并发下的唯一性由
        ``(session_id, seq)`` 唯一约束兜底（撞约束即事务失败），
        本阶段不做重试（ADR-0039 D6）。
        """
        result = await session.execute(
            select(func.coalesce(func.max(AgentMessage.seq), 0)).where(
                AgentMessage.session_id == session_id
            )
        )
        return int(result.scalar_one()) + 1
