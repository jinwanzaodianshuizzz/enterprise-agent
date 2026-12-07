"""``runtime.agent_message`` 的 Manager（Phase 1.2 · EA-1120-T03）。

**Manager 是什么** —— 把数据层原子原语（Repository 方法）编排成
**有语义的领域操作**：调用方说的是「往这个会话追加一条用户消息」，
而不是「往 agent_message 表插一行」。

**不开事务** —— Manager 一律接收**外部传入**的 ``AsyncSession``，
事务边界由调用方划定（规格 §九 / ADR-0023 D3）。理由同
:class:`~enterprise_agent.runtime.session.manager.SessionManager`：
若 Manager 自己 ``begin`` / ``commit``，调用方就无法把
「消息落库」与「会话 ``updated_at`` 刷新」纳入同一事务。

**规则只有一份** —— ``seq`` 的分配规则住在 Repository 的
:meth:`~enterprise_agent.runtime.message.repository.MessageRepository.next_seq`
里，本 Manager **不重复实现**它；规则一旦有两份实现，就会漂移。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.message.repository import (
    MessageRecord,
    MessageRepository,
)

__all__ = ["MessageManager"]


class MessageManager:
    """消息编排器 —— 追加消息、读消息历史。

    **依赖注入**：仓储可外部注入（默认自建）——
    组合层负责装配，生产代码不感知「仓储从哪来」。

    :param messages: 消息仓储；``None`` 时自建一个。
    """

    def __init__(self, messages: MessageRepository | None = None) -> None:
        """构造管理器（**不建立连接** —— 仓储本身无状态）。"""
        self._messages = messages if messages is not None else MessageRepository()

    async def append_message(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        role: str,
        content: str,
        task_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
        message_metadata: dict[str, Any] | None = None,
    ) -> MessageRecord:
        """追加一条消息（**不提交** —— 事务边界由调用方划定）。

        **编排两件事**：分配 ``seq``（会话内单调递增）+ 落库。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :param session_id: 所属会话标识。
        :param role: 消息角色（``user`` / ``assistant`` / ``system`` / ``tool``）。
        :param content: 消息正文。
        :param task_id: 归属的 Task —— **经 Task 执行的助手消息必填**
            （ADR-0041 D4 落地于 Phase 2.0e）；**同步路径**
            （``POST /sessions/{id}/messages``）的消息**继续为** ``None``。
        :param run_id: 归属的 Run —— 同 :attr:`task_id`：
            **经 Task 执行的助手消息必填**，同步路径**继续为** ``None``。
        :param message_metadata: 附加元数据 —— 可空。
        :return: 消息的领域值对象。
        """
        seq = await self._messages.next_seq(session, session_id)
        return await self._messages.append(
            session,
            tenant_id=tenant_id,
            session_id=session_id,
            role=role,
            content=content,
            seq=seq,
            task_id=task_id,
            run_id=run_id,
            message_metadata=message_metadata,
        )

    async def list_messages(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
    ) -> list[MessageRecord]:
        """列出会话的消息历史（按 ``seq`` 升序）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话标识。
        :return: 消息的领域值对象列表。
        """
        return await self._messages.list_by_session(session, session_id)

    async def count_messages(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
    ) -> int:
        """统计会话的消息条数。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话标识。
        :return: 消息条数。
        """
        return await self._messages.count_by_session(session, session_id)
