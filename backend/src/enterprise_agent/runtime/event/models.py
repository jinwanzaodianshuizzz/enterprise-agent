"""``runtime.agent_event`` 表的 ORM 映射。

执行事件流水 —— SSE 流式输出的数据来源。事件**只追加**，
因此该表没有 ``updated_at``（DDL 事实）。

``(task_id, seq)`` 唯一 —— 同一 Task 内的事件序号不重复，
消费端据此保证顺序与幂等。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql``）**逐字一致**。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from enterprise_agent.infrastructure.database.orm import (
    JSONB,
    Base,
    CommonColumnsMixin,
    CreatedAtMixin,
    check_constraint_name,
    enum_check_sqltext,
    foreign_key_name,
    primary_key_name,
    unique_constraint_name,
)
from enterprise_agent.runtime.event.types import AgentEventType

__all__ = ["AgentEvent", "AgentEventType"]


class AgentEvent(Base, CommonColumnsMixin, CreatedAtMixin):
    """执行事件 —— 只追加的事件流水。"""

    __tablename__ = "agent_event"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("agent_event")),
        UniqueConstraint(
            "task_id",
            "seq",
            name=unique_constraint_name("agent_event", "task_id", "seq"),
        ),
        CheckConstraint(
            enum_check_sqltext("event_type", AgentEventType),
            name=check_constraint_name("agent_event", "event_type"),
        ),
        {"schema": "runtime"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("agent_event", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_session.id",
            name=foreign_key_name("agent_event", "session_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_task.id",
            name=foreign_key_name("agent_event", "task_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_run.id",
            name=foreign_key_name("agent_event", "run_id"),
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
