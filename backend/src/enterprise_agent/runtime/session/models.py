"""``runtime.agent_session`` / ``runtime.session_lock`` 表的 ORM 映射。

一段独立持续的对话对应一个 Session（CLAUDE.md §5.2）。
``thread_id`` 是 LangGraph Checkpointer 的会话标识（全局唯一），
与 Checkpoint 的 ``thread_id`` 对应。

``session_lock`` 是 **Session 互斥锁**：同一 Session 同一时刻至多一条
``released_at IS NULL`` 的活动锁 —— 由**部分唯一索引**在数据库层兜底
（CLAUDE.md §4 红线 4 / 规格 §8）。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql``）**逐字一致**。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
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

__all__ = ["AgentSession", "SessionLock"]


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


class SessionLock(Base, CommonColumnsMixin):
    """会话互斥锁 —— 同一 Session 同一时刻至多一条**活动锁**。

    **活动锁** = ``released_at IS NULL``。该语义由**部分唯一索引**
    ``uq_session_lock_session_id_where_released_is_null`` 在数据库层兜底
    （规格 §8.6「数据库层是最终防线」）—— 同一 Session 至多一条活动锁。

    **两个索引必须以 ``Index`` 声明**（不是 ``UniqueConstraint``）：
    部分唯一索引带 ``WHERE`` 谓词，用 ``UniqueConstraint`` 表达会丢失谓词，
    且被 ORM 一致性守护判为「多余唯一约束」（规格 §8.1）。

    ``fencing_token`` 在 DDL 里**可空**（首次获取可不分配），但本切片的
    实现口径是**获取与抢占时都分配**（规格 §8.4）—— 值由
    ``runtime.fencing_token_seq`` 序列分配，写入方显式取值。
    """

    __tablename__ = "session_lock"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("session_lock")),
        Index(
            "uq_session_lock_session_id_where_released_is_null",
            "session_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
        Index(
            "idx_session_lock_expires_at_where_released_is_null",
            "expires_at",
            postgresql_where=text("released_at IS NULL"),
        ),
        {"schema": "runtime"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("session_lock", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_session.id",
            name=foreign_key_name("session_lock", "session_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_task.id",
            name=foreign_key_name("session_lock", "task_id"),
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_run.id",
            name=foreign_key_name("session_lock", "run_id"),
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    fencing_token: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    acquired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
