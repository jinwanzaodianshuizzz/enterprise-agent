"""``runtime.agent_run`` 表的 ORM 映射。

一个 Run 是 Task 的**一次执行尝试**（CLAUDE.md §5.2）：
Task 重试时 Task ID 不变，创建新的 Run、``attempt`` 递增。

``(task_id, attempt)`` 唯一 —— 保证同一 Task 的同一次尝试只有一条 Run。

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
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from enterprise_agent.infrastructure.database.orm import (
    Base,
    CommonColumnsMixin,
    TimestampedMixin,
    check_constraint_name,
    enum_check_sqltext,
    enum_default_sqltext,
    foreign_key_name,
    primary_key_name,
    unique_constraint_name,
)
from enterprise_agent.shared.enums import ErrorCategory

__all__ = ["AgentRun", "RunStatus"]


class RunStatus(StrEnum):
    """执行状态（DDL：``agent_run_status_check``）。"""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    LOST = "LOST"


class AgentRun(Base, CommonColumnsMixin, TimestampedMixin):
    """执行尝试 —— Task 的一次执行。"""

    __tablename__ = "agent_run"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("agent_run")),
        UniqueConstraint(
            "task_id",
            "attempt",
            name=unique_constraint_name("agent_run", "task_id", "attempt"),
        ),
        CheckConstraint(
            enum_check_sqltext("status", RunStatus),
            name=check_constraint_name("agent_run", "status"),
        ),
        CheckConstraint(
            enum_check_sqltext("error_code", ErrorCategory),
            name=check_constraint_name("agent_run", "error_code"),
        ),
        {"schema": "runtime"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("agent_run", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_task.id",
            name=foreign_key_name("agent_run", "task_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    attempt: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text(enum_default_sqltext(RunStatus.PENDING))
    )
    worker_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.worker.id",
            name=foreign_key_name("agent_run", "worker_id"),
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    config_revision_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "app.config_revision.id",
            name=foreign_key_name("agent_run", "config_revision_id"),
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
