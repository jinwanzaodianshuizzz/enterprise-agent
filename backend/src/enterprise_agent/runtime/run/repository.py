"""``runtime.agent_run`` 的 Repository（Phase 0.5C-01 · EA-05C01-T05 · Issue #21）。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**（返回 :class:`RunRecord` 值对象）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository, affected_rows
from enterprise_agent.runtime.run.models import AgentRun, RunStatus

__all__ = ["RunRecord", "RunRepository"]


@dataclass(frozen=True)
class RunRecord:
    """执行尝试的领域值对象。"""

    id: uuid.UUID
    tenant_id: uuid.UUID
    task_id: uuid.UUID
    attempt: int
    status: str
    worker_id: uuid.UUID | None
    config_revision_id: uuid.UUID | None
    error_code: str | None
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


def _to_record(obj: AgentRun) -> RunRecord:
    """ORM 对象 → 领域值对象。"""
    return RunRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        task_id=obj.task_id,
        attempt=obj.attempt,
        status=obj.status,
        worker_id=obj.worker_id,
        config_revision_id=obj.config_revision_id,
        error_code=obj.error_code,
        error_message=obj.error_message,
        started_at=obj.started_at,
        finished_at=obj.finished_at,
        created_at=obj.created_at,
        updated_at=obj.updated_at,
    )


class RunRepository(Repository[AgentRun, RunRecord]):
    """Run 仓储。

    **并发写场景走条件更新**（Spec D6）：状态迁移由
    :meth:`update_status` 的**受影响行数**判定成败。
    """

    model = AgentRun
    entity_name = "执行尝试"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_record``）。"""
        super().__init__(_to_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        attempt: int,
        worker_id: uuid.UUID | None = None,
        config_revision_id: uuid.UUID | None = None,
    ) -> RunRecord:
        """新建 Run（**不提交**）。

        ``(task_id, attempt)`` 唯一由**数据库**保证 —— 不做预检。
        """
        obj = AgentRun(
            tenant_id=tenant_id,
            task_id=task_id,
            attempt=attempt,
            worker_id=worker_id,
            config_revision_id=config_revision_id,
            status=RunStatus.PENDING.value,
        )
        session.add(obj)
        await session.flush()
        return _to_record(obj)

    async def list_by_task(
        self, session: AsyncSession, task_id: uuid.UUID
    ) -> list[RunRecord]:
        """列出 Task 的全部 Run（按 attempt 排序）。"""
        result = await session.execute(
            select(AgentRun).where(AgentRun.task_id == task_id).order_by(AgentRun.attempt)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def max_attempt(
        self, session: AsyncSession, task_id: uuid.UUID
    ) -> int:
        """取该 Task 的**最大 attempt** —— 恢复链路的两个用途共用它。

        * **新 attempt** = 本值 + 1（Task ID 不变，ADR-0032 D2）；
        * **恢复上限** = 本值（达上限即不再恢复，ADR-0044 D7）。

        **为什么以 ``agent_run.attempt`` 为事实来源** —— 它**已经是**事实
        来源（既有列、既有唯一约束 ``(task_id, attempt)``）；
        Task 表再加一列「恢复次数」会让「次数」有**两个来源**。

        **无 Run 时返回 0** —— 该 Task 还没被任何 attempt 执行过。
        """
        result = await session.execute(
            select(func.max(AgentRun.attempt)).where(AgentRun.task_id == task_id)
        )
        return result.scalar_one() or 0

    async def update_status(
        self,
        session: AsyncSession,
        run_id: uuid.UUID,
        *,
        from_status: str,
        to_status: str,
        worker_id: uuid.UUID | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
    ) -> bool:
        """条件更新 Run 状态 —— 由**受影响行数**判定成败。

        :param session: 外部传入的会话。
        :param run_id: 目标 Run。
        :param from_status: 期望的当前状态。
        :param to_status: 目标状态。
        :param worker_id: 认领该 Run 的 Worker。
        :param error_code: 失败时的错误分类。
        :param error_message: 失败时的错误描述。
        :param started_at: 开始时间。
        :param finished_at: 结束时间。
        :return: 状态确实发生转移返回 ``True``。
        """
        values: dict[str, Any] = {"status": to_status}
        if worker_id is not None:
            values["worker_id"] = worker_id
        if error_code is not None:
            values["error_code"] = error_code
        if error_message is not None:
            values["error_message"] = error_message
        if started_at is not None:
            values["started_at"] = started_at
        if finished_at is not None:
            values["finished_at"] = finished_at

        result = await session.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id, AgentRun.status == from_status)
            .values(**values)
        )
        return affected_rows(result) == 1
