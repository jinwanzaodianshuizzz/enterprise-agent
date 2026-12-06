"""``runtime.outbox_event`` 表的 ORM 映射。

Outbox 事件 —— PostgreSQL 与消息队列之间的可靠投递通道
（CLAUDE.md §4.13）：业务写入与事件登记**同事务**落库，
由独立投递器推送到 RabbitMQ。

事件是**只追加 + 状态推进**的，因此该表**没有** ``updated_at``（DDL 事实）。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql`` + ``V0003__*.sql``）
**逐字一致**。

**Phase 2.0b 切片 B 的三项结构变更**（ADR-0034 D5）：

* ``event_type`` 收敛为 **CHECK 枚举** —— 取值清单由
  :class:`enterprise_agent.runtime.messaging.contracts.OutboxEventType`
  生成（**枚举是唯一来源**，DDL 侧逐字对齐）；
* 新增 ``idempotency_key``（可空）+ **部分唯一索引**
  ``UNIQUE (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL``；
* 新增 ``message_version`` —— 契约版本号，随载荷走。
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
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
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
    unique_constraint_name,
)
from enterprise_agent.runtime.messaging.contracts import OutboxEventType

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
        CheckConstraint(
            enum_check_sqltext("event_type", OutboxEventType),
            name=check_constraint_name("outbox_event", "event_type"),
        ),
        # **部分唯一索引** —— 业务幂等键的唯一性由数据库兜底。
        #
        # 用**部分索引**而非普通唯一约束：谓词把「无幂等键」的行明确排除在
        # 索引之外，语义写在结构里，而不是依赖「PostgreSQL 视多个 NULL
        # 互不相同」这条隐含行为。
        #
        # 索引名与 DDL 侧**逐字一致**（ADR-0023 D6）—— 名字由
        # ``unique_constraint_name`` 生成，两边同一份事实。
        Index(
            unique_constraint_name("outbox_event", "tenant_id", "idempotency_key"),
            "tenant_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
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
    payload: Mapped[dict[str, Any] | str] = mapped_column(JSONB, nullable=False)
    #: 业务幂等键 —— 可空；**非空时**受部分唯一索引约束。
    idempotency_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: 消息契约版本 —— 随载荷走，消费端据此拒绝不认识的新版本。
    message_version: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )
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
