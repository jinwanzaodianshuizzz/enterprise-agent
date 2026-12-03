"""``runtime.outbox_event`` 表的 ORM 映射。

Outbox 事件 —— PostgreSQL 与消息队列之间的可靠投递通道
（CLAUDE.md §4.13）：业务写入与事件登记**同事务**落库，
由独立投递器推送到 RabbitMQ。

事件是**只追加 + 状态推进**的，因此该表**没有** ``updated_at``（DDL 事实）。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql``）**逐字一致**。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    PrimaryKeyConstraint,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from enterprise_agent.infrastructure.database.orm import (
    JSONB,
    Base,
    CommonColumnsMixin,
    CreatedAtMixin,
    check_constraint_name,
    enum_check_sqltext,
    enum_default_sqltext,
    foreign_key_name,
    primary_key_name,
)

__all__ = ["OutboxEvent", "OutboxStatus"]


class OutboxStatus(StrEnum):
    """投递状态（DDL：``outbox_event_status_check``）。"""

    PENDING = "PENDING"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"


class OutboxEvent(Base, CommonColumnsMixin, CreatedAtMixin):
    """Outbox 事件 —— 待投递的业务事件。"""

    __tablename__ = "outbox_event"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("outbox_event")),
        CheckConstraint(
            enum_check_sqltext("status", OutboxStatus),
            name=check_constraint_name("outbox_event", "status"),
        ),
        {"schema": "runtime"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("outbox_event", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    aggregate_type: Mapped[str] = mapped_column(Text, nullable=False)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    routing_key: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text(enum_default_sqltext(OutboxStatus.PENDING))
    )
    publish_attempt: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
