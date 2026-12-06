"""``runtime.agent_task`` 表的 ORM 映射。

每次用户提交消息创建一个 Task（CLAUDE.md §5.2）——
Task 是**用户任务的持久化载体**，一个 Task 可以有多个 Run。

``config_snapshot_id`` 必填且不可变：Task 创建时确定本次执行使用的
配置快照，运行期间**不因后台配置修改而切换**（CLAUDE.md §5.4 / §6.3）。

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
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from enterprise_agent.infrastructure.database.orm import (
    JSONB,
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

__all__ = ["AgentTask", "TaskStatus"]


class TaskStatus(StrEnum):
    """任务状态（DDL：``agent_task_status_check``）。"""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    RETRYING = "RETRYING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"


class AgentTask(Base, CommonColumnsMixin, TimestampedMixin):
    """任务 —— 一次用户提交消息的执行单元。"""

    __tablename__ = "agent_task"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("agent_task")),
        CheckConstraint(
            enum_check_sqltext("status", TaskStatus),
            name=check_constraint_name("agent_task", "status"),
        ),
        CheckConstraint(
            enum_check_sqltext("error_code", ErrorCategory),
            name=check_constraint_name("agent_task", "error_code"),
        ),
        UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name=unique_constraint_name("agent_task", "tenant_id", "idempotency_key"),
        ),
        {"schema": "runtime"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("agent_task", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_session.id",
            name=foreign_key_name("agent_task", "session_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.user.id",
            name=foreign_key_name("agent_task", "user_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text(enum_default_sqltext(TaskStatus.QUEUED))
    )
    #: DDL 列名是 ``input`` —— Python 内置名，属性另取 ``input_payload``，
    #: **列名保持不变**。
    input_payload: Mapped[dict[str, Any]] = mapped_column("input", JSONB, nullable=False)
    config_snapshot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "app.config_snapshot.id",
            name=foreign_key_name("agent_task", "config_snapshot_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: **Task 业务幂等键**（ADR-0035 D1）—— 可空。
    #:
    #: 唯一约束 ``(tenant_id, idempotency_key)`` 由**数据库**保证；
    #: PostgreSQL 的唯一约束视多个 ``NULL`` 互不相同，
    #: 因此「没有幂等键的 Task」**不参与去重**。
    idempotency_key: Mapped[str | None] = mapped_column(Text, nullable=True)
