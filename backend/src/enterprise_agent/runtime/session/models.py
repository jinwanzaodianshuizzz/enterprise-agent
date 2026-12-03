"""``runtime.agent_session`` 表的 ORM 映射。

一段独立持续的对话对应一个 Session（CLAUDE.md §5.2）。
``thread_id`` 是 LangGraph Checkpointer 的会话标识（全局唯一），
与 Checkpoint 的 ``thread_id`` 对应。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql``）**逐字一致**。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    ForeignKey,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from enterprise_agent.infrastructure.database.orm import (
    Base,
    CommonColumnsMixin,
    CreatedByMixin,
    TimestampedMixin,
    foreign_key_name,
    primary_key_name,
    unique_constraint_name,
)

__all__ = ["AgentSession"]


class AgentSession(Base, CommonColumnsMixin, TimestampedMixin, CreatedByMixin):
    """会话 —— 一段独立持续的对话。"""

    __tablename__ = "agent_session"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("agent_session")),
        UniqueConstraint(
            "thread_id",
            name=unique_constraint_name("agent_session", "thread_id"),
        ),
        {"schema": "runtime"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("agent_session", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
