"""``runtime.execution_checkpoint_ref`` 与
``runtime.execution_checkpoint_run_ref`` 的 Repository
（Phase 0.5C-01 · EA-05C01-T06 · Issue #22；Phase 2.0 前置 · ADR-0036 D8 增补）。

本表**只存引用与执行元数据** —— **不存 Graph State**
（CLAUDE.md §5.3）。因此本仓储的记录对象里**没有任何承载 Graph State 的字段**，
``checkpoint_metadata`` 只是**执行元数据**（不是状态快照）。

**引用与 Run 已解耦**（ADR-0036 D1）—— 引用行**不含** ``run_id``；
「哪个 Run 用了哪个 checkpoint」由 :class:`CheckpointRunRefRepository`
经关联表承担。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository
from enterprise_agent.runtime.checkpoint.models import (
    ExecutionCheckpointRef,
    ExecutionCheckpointRunRef,
)

__all__ = [
    "CheckpointRefRecord",
    "CheckpointRefRepository",
    "CheckpointRunRefRecord",
    "CheckpointRunRefRepository",
]


@dataclass(frozen=True)
class CheckpointRefRecord:
    """Checkpoint 引用的领域值对象。

    **刻意不含任何 Graph State 字段** —— 本表只记录引用与元数据。

    **不含 ``run_id``**（ADR-0036 D1）—— Run 关系在关联表。
    """

    id: uuid.UUID
    tenant_id: uuid.UUID
    task_id: uuid.UUID
    thread_id: uuid.UUID
    checkpoint_id: str
    checkpoint_ns: str | None
    checkpoint_metadata: dict[str, Any] | None
    created_at: datetime


@dataclass(frozen=True)
class CheckpointRunRefRecord:
    """Checkpoint 引用与 Run 的关联记录。"""

    id: uuid.UUID
    checkpoint_ref_id: uuid.UUID
    run_id: uuid.UUID
    created_at: datetime


def _to_record(obj: ExecutionCheckpointRef) -> CheckpointRefRecord:
    """ORM 对象 → 领域值对象。"""
    return CheckpointRefRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        task_id=obj.task_id,
        thread_id=obj.thread_id,
        checkpoint_id=obj.checkpoint_id,
        checkpoint_ns=obj.checkpoint_ns,
        checkpoint_metadata=obj.checkpoint_metadata,
        created_at=obj.created_at,
    )


def _to_run_ref_record(obj: ExecutionCheckpointRunRef) -> CheckpointRunRefRecord:
    """关联行 ORM 对象 → 领域值对象。"""
    return CheckpointRunRefRecord(
        id=obj.id,
        checkpoint_ref_id=obj.checkpoint_ref_id,
        run_id=obj.run_id,
        created_at=obj.created_at,
    )


class CheckpointRefRepository(Repository[ExecutionCheckpointRef, CheckpointRefRecord]):
    """Checkpoint 引用仓储。"""

    model = ExecutionCheckpointRef
    entity_name = "Checkpoint 引用"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_record``）。"""
        super().__init__(_to_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        thread_id: uuid.UUID,
        checkpoint_id: str,
        checkpoint_ns: str | None = None,
        checkpoint_metadata: dict[str, Any] | None = None,
    ) -> CheckpointRefRecord:
        """新建引用记录（**不提交**）。

        ``(thread_id, checkpoint_id)`` 唯一由**数据库**保证 —— 不做预检。
        """
        obj = ExecutionCheckpointRef(
            tenant_id=tenant_id,
            task_id=task_id,
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            checkpoint_ns=checkpoint_ns,
            checkpoint_metadata=checkpoint_metadata,
        )
        session.add(obj)
        await session.flush()
        return _to_record(obj)

    async def find_by_checkpoint(
        self, session: AsyncSession, thread_id: uuid.UUID, checkpoint_id: str
    ) -> CheckpointRefRecord | None:
        """按 ``(thread_id, checkpoint_id)`` 查找引用记录。

        **至多一条** —— 该组合上有唯一约束。
        """
        result = await session.execute(
            select(ExecutionCheckpointRef).where(
                ExecutionCheckpointRef.thread_id == thread_id,
                ExecutionCheckpointRef.checkpoint_id == checkpoint_id,
            )
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_record(obj)

    async def list_by_task(
        self, session: AsyncSession, task_id: uuid.UUID
    ) -> list[CheckpointRefRecord]:
        """列出某个 Task 的全部引用记录（按创建时间排序）。

        恢复协调据此按 **Task** 找最近 Checkpoint（ADR-0036 影响①）——
        解耦之后，checkpoint 归属的是**线程**，而恢复是**按 Task** 进行的。
        """
        result = await session.execute(
            select(ExecutionCheckpointRef)
            .where(ExecutionCheckpointRef.task_id == task_id)
            .order_by(ExecutionCheckpointRef.created_at, ExecutionCheckpointRef.id)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def list_by_ids(
        self, session: AsyncSession, ref_ids: Sequence[uuid.UUID]
    ) -> list[CheckpointRefRecord]:
        """按 id 批量取引用记录（**保持传入顺序**）。

        ``list_by_run`` 的后半段 —— 关联表只带 id，完整记录在引用表里。
        批量取（而不是逐条 ``find_by_id``）是为了避免 N+1 查询。
        """
        if not ref_ids:
            return []
        result = await session.execute(
            select(ExecutionCheckpointRef).where(ExecutionCheckpointRef.id.in_(ref_ids))
        )
        records_by_id = {row.id: _to_record(row) for row in result.scalars().all()}
        # 保持调用方给定的顺序（关联表按创建时间排序）——
        # 顺序即时间线，对恢复有意义。
        return [records_by_id[ref_id] for ref_id in ref_ids if ref_id in records_by_id]


class CheckpointRunRefRepository(
    Repository[ExecutionCheckpointRunRef, CheckpointRunRefRecord]
):
    """Checkpoint 引用与 Run 的**关联表**仓储。

    **这一层存在的理由** —— 解耦之后，「哪个 Run 用了哪个 checkpoint」
    是一条**多对多**关系，必须有独立的载体（ADR-0036 D1）。
    """

    model = ExecutionCheckpointRunRef
    entity_name = "Checkpoint 引用关联"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_run_ref_record``）。"""
        super().__init__(_to_run_ref_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        checkpoint_ref_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> CheckpointRunRefRecord:
        """新建关联行（**不提交**）。

        ``(checkpoint_ref_id, run_id)`` 唯一由**数据库**保证 —— 不做预检。
        """
        obj = ExecutionCheckpointRunRef(
            checkpoint_ref_id=checkpoint_ref_id,
            run_id=run_id,
        )
        session.add(obj)
        await session.flush()
        return _to_run_ref_record(obj)

    async def find_by_ref_and_run(
        self,
        session: AsyncSession,
        checkpoint_ref_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> CheckpointRunRefRecord | None:
        """按 ``(checkpoint_ref_id, run_id)`` 查找关联行。"""
        result = await session.execute(
            select(ExecutionCheckpointRunRef).where(
                ExecutionCheckpointRunRef.checkpoint_ref_id == checkpoint_ref_id,
                ExecutionCheckpointRunRef.run_id == run_id,
            )
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_run_ref_record(obj)

    async def list_by_ref(
        self, session: AsyncSession, checkpoint_ref_id: uuid.UUID
    ) -> list[CheckpointRunRefRecord]:
        """列出某个引用关联的全部 Run（按创建时间排序）。"""
        result = await session.execute(
            select(ExecutionCheckpointRunRef)
            .where(ExecutionCheckpointRunRef.checkpoint_ref_id == checkpoint_ref_id)
            .order_by(ExecutionCheckpointRunRef.created_at)
        )
        return [_to_run_ref_record(row) for row in result.scalars().all()]

    async def list_ref_ids_by_run(
        self, session: AsyncSession, run_id: uuid.UUID
    ) -> list[uuid.UUID]:
        """列出某个 Run 关联的**引用 id**（按创建时间排序）。

        ``list_by_run`` 的前半段 —— 拿到引用 id 后由引用仓储取完整记录。
        拆成两段是因为一张关联行只带 id，引用记录在另一张表。
        """
        result = await session.execute(
            select(ExecutionCheckpointRunRef.checkpoint_ref_id)
            .where(ExecutionCheckpointRunRef.run_id == run_id)
            .order_by(ExecutionCheckpointRunRef.created_at)
        )
        return list(result.scalars().all())
