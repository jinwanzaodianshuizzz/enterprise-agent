"""``runtime.execution_checkpoint_ref`` 的 Repository
（Phase 0.5C-01 · EA-05C01-T06 · Issue #22）。

本表**只存 Run 与 Checkpoint 的关联信息及执行元数据** —— **不存 Graph State**
（CLAUDE.md §5.3）。因此本仓储的记录对象里**没有任何承载 Graph State 的字段**，
``checkpoint_metadata`` 只是**执行元数据**（不是状态快照）。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository
from enterprise_agent.runtime.checkpoint.models import ExecutionCheckpointRef

__all__ = ["CheckpointRefRecord", "CheckpointRefRepository"]


@dataclass(frozen=True)
class CheckpointRefRecord:
    """Checkpoint 引用的领域值对象。

    **刻意不含任何 Graph State 字段** —— 本表只记录引用与元数据。
    """

    id: uuid.UUID
    tenant_id: uuid.UUID
    task_id: uuid.UUID
    run_id: uuid.UUID
    thread_id: uuid.UUID
    checkpoint_id: str
    checkpoint_ns: str | None
    checkpoint_metadata: dict[str, Any] | None
    created_at: datetime


def _to_record(obj: ExecutionCheckpointRef) -> CheckpointRefRecord:
    """ORM 对象 → 领域值对象。"""
    return CheckpointRefRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        task_id=obj.task_id,
        run_id=obj.run_id,
        thread_id=obj.thread_id,
        checkpoint_id=obj.checkpoint_id,
        checkpoint_ns=obj.checkpoint_ns,
        checkpoint_metadata=obj.checkpoint_metadata,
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
        run_id: uuid.UUID,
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
            run_id=run_id,
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            checkpoint_ns=checkpoint_ns,
            checkpoint_metadata=checkpoint_metadata,
        )
        session.add(obj)
        await session.flush()
        return _to_record(obj)

    async def list_by_run(
        self, session: AsyncSession, run_id: uuid.UUID
    ) -> list[CheckpointRefRecord]:
        """列出某个 Run 的全部引用记录（按创建时间排序）。

        恢复流程据此找到 Run 对应的 Checkpoint 引用；
        **实际可用的状态以 Checkpointer 为准**（CLAUDE.md §5.3）。
        """
        result = await session.execute(
            select(ExecutionCheckpointRef)
            .where(ExecutionCheckpointRef.run_id == run_id)
            .order_by(ExecutionCheckpointRef.created_at)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def find_by_checkpoint(
        self, session: AsyncSession, thread_id: uuid.UUID, checkpoint_id: str
    ) -> CheckpointRefRecord | None:
        """按 ``(thread_id, checkpoint_id)`` 查找引用记录。"""
        result = await session.execute(
            select(ExecutionCheckpointRef).where(
                ExecutionCheckpointRef.thread_id == thread_id,
                ExecutionCheckpointRef.checkpoint_id == checkpoint_id,
            )
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_record(obj)
