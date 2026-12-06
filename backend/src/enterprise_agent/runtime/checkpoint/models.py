"""``runtime.execution_checkpoint_ref`` 与
``runtime.execution_checkpoint_run_ref`` 两张表的 ORM 映射。

记录 Run 与 LangGraph Checkpoint 的**关联信息及执行元数据** ——
**不重复保存 Graph State**，也不修改 Checkpointer 内部表结构
（CLAUDE.md §5.3）。

**引用与 Run 已解耦**（ADR-0036 D1）—— 引用行只表达「某个 thread 上的某个
checkpoint 的一次登记」，**不含 ``run_id``**；「哪个 Run 用了哪个
checkpoint」由关联表 ``execution_checkpoint_run_ref`` 承担。
解耦的理由：恢复流程要为同一个 Task **新建 Run** 并接着旧 Run 的进度继续，
那不是「拿旧 Run 的 checkpoint id 去新 Run 登记」的调用方 bug，
而是恢复的**正常动作**。

恢复时以 Checkpointer 中**实际可用的状态**为准，本表只提供引用与元数据。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql`` 与
``scripts/sql/V0002__runtime_data_layer.sql``）**逐字一致**。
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

__all__ = ["ExecutionCheckpointRef", "ExecutionCheckpointRunRef"]


class ExecutionCheckpointRef(Base, CommonColumnsMixin, CreatedAtMixin):
    """Checkpoint 引用 —— 某个 thread 上的某个 checkpoint 的一次登记。

    **不含 ``run_id``**（ADR-0036 D1）—— Run 关系在
    :class:`ExecutionCheckpointRunRef`。
    """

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
    thread_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    checkpoint_id: Mapped[str] = mapped_column(Text, nullable=False)
    checkpoint_ns: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: DDL 列名是 ``metadata`` —— 与 declarative 的保留属性名冲突，
    #: 属性另取 ``checkpoint_metadata``，**列名保持不变**。
    checkpoint_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        "metadata", JSONB, nullable=True
    )


class ExecutionCheckpointRunRef(Base, CommonColumnsMixin, CreatedAtMixin):
    """Checkpoint 引用与 Run 的**关联行** —— 多对多的载体。

    **为什么需要独立表** —— 一个 checkpoint 可以被多个 Run 引用
    （重试、恢复），一个 Run 可以引用多个 checkpoint（一次执行的多个
    节点写入）。把 ``run_id`` 写死在引用行上**表达不了**这种关系
    （ADR-0036 D1）。

    **不冗余 ``tenant_id``** —— 租户归属经引用行可达；冗余一列只会带来
    「两份租户不一致」的新可能（ADR-0036 D3）。
    """

    __tablename__ = "execution_checkpoint_run_ref"
    __table_args__: Any = (
        PrimaryKeyConstraint(
            "id", name=primary_key_name("execution_checkpoint_run_ref")
        ),
        UniqueConstraint(
            "checkpoint_ref_id",
            "run_id",
            name=unique_constraint_name(
                "execution_checkpoint_run_ref", "checkpoint_ref_id", "run_id"
            ),
        ),
        {"schema": "runtime"},
    )

    checkpoint_ref_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.execution_checkpoint_ref.id",
            name=foreign_key_name(
                "execution_checkpoint_run_ref", "checkpoint_ref_id"
            ),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_run.id",
            name=foreign_key_name("execution_checkpoint_run_ref", "run_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
