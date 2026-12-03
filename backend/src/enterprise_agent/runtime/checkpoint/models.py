"""``runtime.execution_checkpoint_ref`` 表的 ORM 映射。

记录 Run 与 LangGraph Checkpoint 的**关联信息及执行元数据** ——
**不重复保存 Graph State**，也不修改 Checkpointer 内部表结构
（CLAUDE.md §5.3）。

恢复时以 Checkpointer 中**实际可用的状态**为准，本表只提供引用与元数据。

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
    JSONB,
    Base,
    CommonColumnsMixin,
    CreatedAtMixin,
    foreign_key_name,
    primary_key_name,
    unique_constraint_name,
)

__all__ = ["ExecutionCheckpointRef"]


class ExecutionCheckpointRef(Base, CommonColumnsMixin, CreatedAtMixin):
    """Checkpoint 引用 —— Run 与 Checkpoint 的关联记录。"""

    __tablename__ = "execution_checkpoint_ref"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("execution_checkpoint_ref")),
        UniqueConstraint(
            "thread_id",
            "checkpoint_id",
            name=unique_constraint_name(
                "execution_checkpoint_ref", "thread_id", "checkpoint_id"
            ),
        ),
        {"schema": "runtime"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("execution_checkpoint_ref", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_task.id",
            name=foreign_key_name("execution_checkpoint_ref", "task_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_run.id",
            name=foreign_key_name("execution_checkpoint_ref", "run_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    checkpoint_id: Mapped[str] = mapped_column(Text, nullable=False)
    checkpoint_ns: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: DDL 列名是 ``metadata`` —— 与 declarative 的保留属性名冲突，
    #: 属性另取 ``checkpoint_metadata``，**列名保持不变**。
    checkpoint_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        "metadata", JSONB, nullable=True
    )
