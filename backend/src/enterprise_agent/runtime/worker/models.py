"""``runtime.worker`` / ``runtime.worker_lease`` 表的 ORM 映射。

Worker 是**跨层边界上的宿主进程**（CLAUDE.md §5.9）：
它承担 Runtime 职责（任务领取、Lease、Heartbeat、状态更新、ACK），
并在内部装配 Harness 的 Agent Engine。

``worker_lease.fencing_token`` **无服务端默认值** ——
由 Runtime 生成、续租与校验（CLAUDE.md §5.9），绝不能由数据库兜底。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql``）**逐字一致**。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from enterprise_agent.infrastructure.database.orm import (
    JSONB,
    Base,
    CommonColumnsMixin,
    CreatedAtMixin,
    TimestampedMixin,
    check_constraint_name,
    enum_check_sqltext,
    enum_default_sqltext,
    foreign_key_name,
    primary_key_name,
    unique_constraint_name,
)

__all__ = [
    "Worker",
    "WorkerLease",
    "WorkerPoolType",
    "WorkerStatus",
]


class WorkerPoolType(StrEnum):
    """Worker 池类型（DDL：``worker_pool_type_check``）。

    与基线的四类 Worker Pool 对应：Agent / Tool / RAG / Maintenance。
    """

    AGENT = "agent"
    TOOL = "tool"
    RAG = "rag"
    MAINTENANCE = "maintenance"


class WorkerStatus(StrEnum):
    """Worker 状态（DDL：``worker_status_check``）。

    ``LOST`` 表示心跳超时被判定失联 —— 失联 Worker 持有的租约随之失效。
    """

    IDLE = "IDLE"
    BUSY = "BUSY"
    DRAINING = "DRAINING"
    LOST = "LOST"


class Worker(Base, CommonColumnsMixin, TimestampedMixin):
    """Worker 实例 —— 一个进程池中的一台机器。"""

    __tablename__ = "worker"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("worker")),
        UniqueConstraint(
            "instance_id",
            name=unique_constraint_name("worker", "instance_id"),
        ),
        CheckConstraint(
            enum_check_sqltext("pool_type", WorkerPoolType),
            name=check_constraint_name("worker", "pool_type"),
        ),
        CheckConstraint(
            enum_check_sqltext("status", WorkerStatus),
            name=check_constraint_name("worker", "status"),
        ),
        {"schema": "runtime"},
    )

    pool_type: Mapped[str] = mapped_column(Text, nullable=False)
    instance_id: Mapped[str] = mapped_column(Text, nullable=False)
    hostname: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text(enum_default_sqltext(WorkerStatus.IDLE))
    )
    max_concurrency: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capabilities: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class WorkerLease(Base, CommonColumnsMixin, CreatedAtMixin):
    """任务租约 —— Worker 对某个 Task/Run 的占用凭证。

    ``(worker_id, fencing_token)`` 唯一：同一 Worker 的不同租约代次
    可区分，旧代次的写入会被 Runtime 拒绝。
    """

    __tablename__ = "worker_lease"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("worker_lease")),
        UniqueConstraint(
            "worker_id",
            "fencing_token",
            name=unique_constraint_name("worker_lease", "worker_id", "fencing_token"),
        ),
        {"schema": "runtime"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("worker_lease", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    worker_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.worker.id",
            name=foreign_key_name("worker_lease", "worker_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_task.id",
            name=foreign_key_name("worker_lease", "task_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_run.id",
            name=foreign_key_name("worker_lease", "run_id"),
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    fencing_token: Mapped[int] = mapped_column(BigInteger, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    released_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
