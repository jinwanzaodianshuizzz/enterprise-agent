"""``runtime.agent_task`` 的 Repository（Phase 0.5C-01 · EA-05C01-T05 · Issue #21）。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**（返回 :class:`TaskRecord` 值对象）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository, affected_rows
from enterprise_agent.runtime.task.models import AgentTask, TaskStatus

__all__ = ["TaskRecord", "TaskRepository", "task_belongs_to"]


@dataclass(frozen=True)
class TaskRecord:
    """Task 的领域值对象 —— 与 ORM 对象**解耦**。

    冻结 dataclass：值语义，不随会话状态变化；上层拿到的对象
    不会被后续的 ORM 刷新意外改写。
    """

    id: uuid.UUID
    tenant_id: uuid.UUID
    session_id: uuid.UUID
    user_id: uuid.UUID
    status: str
    input_payload: dict[str, Any]
    config_snapshot_id: uuid.UUID
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None
    #: **Task 业务幂等键**（ADR-0035 D1）—— 可空；``None`` 表示该 Task
    #: 不参与幂等去重。
    idempotency_key: str | None


def _to_record(obj: AgentTask) -> TaskRecord:
    """ORM 对象 → 领域值对象。"""
    return TaskRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        session_id=obj.session_id,
        user_id=obj.user_id,
        status=obj.status,
        input_payload=obj.input_payload,
        config_snapshot_id=obj.config_snapshot_id,
        error_code=obj.error_code,
        error_message=obj.error_message,
        created_at=obj.created_at,
        updated_at=obj.updated_at,
        completed_at=obj.completed_at,
        idempotency_key=obj.idempotency_key,
    )


class TaskRepository(Repository[AgentTask, TaskRecord]):
    """Task 仓储。

    **并发写场景走条件更新**（Spec D6）：抢占 Task 用
    :meth:`claim_queued` —— 单条 ``UPDATE ... WHERE status = 'QUEUED'``，
    由**受影响行数**判定成败，绝不「先查后写再判断」。
    """

    model = AgentTask
    entity_name = "任务"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_record``）。"""
        super().__init__(_to_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        user_id: uuid.UUID,
        input_payload: dict[str, Any],
        config_snapshot_id: uuid.UUID,
        idempotency_key: str | None = None,
    ) -> TaskRecord:
        """新建 Task。

        **不提交** —— 调用方用 ``transaction()`` 划定事务边界。
        内部 ``flush()`` 只是把 INSERT 送到数据库并回填服务端生成的列，
        **不等于提交**。

        **幂等键的唯一性由数据库保证** —— ``(tenant_id, idempotency_key)``
        上的唯一约束（ADR-0035 D5）。本方法**不做「先查后插」的预检**
        （那是读-改-写，并发下必然漏判）；幂等逻辑在 Manager 层
        （先查 → 撞约束 → SAVEPOINT → 再查）。

        :param session: 外部传入的会话。
        :param idempotency_key: Task 业务幂等键；``None`` 表示不参与去重。
        """
        obj = AgentTask(
            tenant_id=tenant_id,
            session_id=session_id,
            user_id=user_id,
            input_payload=input_payload,
            config_snapshot_id=config_snapshot_id,
            status=TaskStatus.QUEUED.value,
            idempotency_key=idempotency_key,
        )
        session.add(obj)
        await session.flush()
        return _to_record(obj)

    async def find_by_idempotency_key(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        idempotency_key: str,
    ) -> TaskRecord | None:
        """按 ``(tenant_id, idempotency_key)`` 查找 Task。

        **幂等键作用域含 ``tenant_id``**（ADR-0035 D1）—— 不同租户用同一个
        键互不相干。``tenant_id`` 是**查询条件**而非可选参数：
        跨租户读写在数据层就被挡住。
        """
        result = await session.execute(
            select(AgentTask).where(
                AgentTask.tenant_id == tenant_id,
                AgentTask.idempotency_key == idempotency_key,
            )
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_record(obj)

    async def list_by_session(
        self, session: AsyncSession, session_id: uuid.UUID
    ) -> list[TaskRecord]:
        """列出会话下的全部 Task（按创建时间排序）。"""
        result = await session.execute(
            select(AgentTask)
            .where(AgentTask.session_id == session_id)
            .order_by(AgentTask.created_at, AgentTask.id)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def has_active_in_session(
        self,
        session: AsyncSession,
        *,
        session_id: uuid.UUID,
        exclude_task_id: uuid.UUID | None = None,
    ) -> bool:
        """该会话下是否存在**另一个**非终态 Task（恢复前的互斥检查）。

        **「非终态」= 还有可能产出结果的 Task** —— ``QUEUED`` /
        ``RUNNING`` / ``RETRYING`` / ``WAITING_APPROVAL`` /
        ``CANCEL_REQUESTED``；终态（``SUCCEEDED`` / ``FAILED`` /
        ``CANCELLED``）不算。

        **为什么排除自己** —— 恢复的目标 Task **自己**就是非终态的；
        不排除它，检查会**永远命中** ⇒ 恢复永远跳过。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 目标会话。
        :param exclude_task_id: 要排除的 Task（通常是待恢复的那个）。
        :return: 有别的非终态 Task 返回 ``True``。
        """
        active_statuses = (
            TaskStatus.QUEUED.value,
            TaskStatus.RUNNING.value,
            TaskStatus.RETRYING.value,
            TaskStatus.WAITING_APPROVAL.value,
            TaskStatus.CANCEL_REQUESTED.value,
        )
        conditions = [
            AgentTask.session_id == session_id,
            AgentTask.status.in_(active_statuses),
        ]
        if exclude_task_id is not None:
            conditions.append(AgentTask.id != exclude_task_id)
        result = await session.execute(
            select(AgentTask.id).where(*conditions).limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def list_by_status(
        self,
        session: AsyncSession,
        *,
        statuses: Sequence[str],
        updated_before: datetime,
        limit: int = 100,
    ) -> list[TaskRecord]:
        """列出**处于给定状态且已停滞超期**的 Task（按更新时间排序）。

        **恢复扫描的入口查询**（Phase 2.0d · ADR-0044 D6）——
        判定只关心两件事：**状态**（还在跑 / 还在排队）与**停滞时长**
        （``updated_at` 距今超过宽限期）。

        **停滞从 ``updated_at`` 起算** —— 状态推进时该列被刷新
        （SQLAlchemy 的 ``onupdate`` 在 Core 层 ``update()`` 下同样生效），
        因此它就是「这个 Task 最近一次有动作的时刻」。

        **不按租户过滤** —— 扫描是**跨租户**的系统级动作（每个租户的
        Task 都要能被恢复）；租户归属随记录返回，由调用方在写事件时带上。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param statuses: 关心的状态集合（如 ``("RUNNING", "RETRYING")``）。
        :param updated_before: 停滞判据 —— ``updated_at`` 早于此刻即算停滞。
        :param limit: 本批最多取多少条。
        :return: 命中集合的 Task（按更新时间升序 —— 最停滞的在前）。
        """
        result = await session.execute(
            select(AgentTask)
            .where(
                AgentTask.status.in_(tuple(statuses)),
                AgentTask.updated_at < updated_before,
            )
            .order_by(AgentTask.updated_at, AgentTask.id)
            .limit(limit)
        )
        return [_to_record(row) for row in result.scalars().all()]

    async def claim_queued(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        *,
        target_status: str = TaskStatus.RUNNING.value,
    ) -> bool:
        """条件更新抢占一个 Task —— 由**受影响行数**判定成败。

        实现是**单条** ``UPDATE ... WHERE id = ? AND status = 'QUEUED'``：
        两个 Worker 同时抢占时，**只有一个**能让受影响行数为 ``1``，
        另一个必然为 ``0``。这是「先查后写再判断」做不到的 ——
        后者存在检查与写入之间的竞态窗口。

        ``tenant_id`` 是**查询条件**而非可选参数：跨租户抢任务
        在数据层就被挡住（CLAUDE.md §6.2「租户业务数据带 tenant_id」）。

        :param session: 外部传入的会话。
        :param tenant_id: 目标 Task 所属租户。
        :param task_id: 目标 Task。
        :param target_status: 抢占后的目标状态。
        :return: 抢占成功返回 ``True``；已被他人抢走返回 ``False``。
        """
        result = await session.execute(
            update(AgentTask)
            .where(
                AgentTask.id == task_id,
                AgentTask.tenant_id == tenant_id,
                AgentTask.status == TaskStatus.QUEUED.value,
            )
            .values(status=target_status)
        )
        return affected_rows(result) == 1

    async def update_status(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        *,
        from_status: str,
        to_status: str,
        error_code: str | None = None,
        error_message: str | None = None,
        completed_at: datetime | None = None,
    ) -> bool:
        """条件更新任务状态 —— 由**受影响行数**判定成败。

        ``tenant_id`` 同样是**查询条件**，与 :meth:`claim_queued` 口径一致。

        :param session: 外部传入的会话。
        :param tenant_id: 目标 Task 所属租户。
        :param task_id: 目标 Task。
        :param from_status: 期望的当前状态。
        :param to_status: 目标状态。
        :param error_code: 失败时的错误分类（DDL 的 ``error_code`` 取值域）。
        :param error_message: 失败时的错误描述。
        :param completed_at: 完成时间。
        :return: 状态确实发生转移返回 ``True``。
        """
        values: dict[str, Any] = {"status": to_status}
        if error_code is not None:
            values["error_code"] = error_code
        if error_message is not None:
            values["error_message"] = error_message
        if completed_at is not None:
            values["completed_at"] = completed_at

        result = await session.execute(
            update(AgentTask)
            .where(
                AgentTask.id == task_id,
                AgentTask.tenant_id == tenant_id,
                AgentTask.status == from_status,
            )
            .values(**values)
        )
        return affected_rows(result) == 1


def task_belongs_to(
    task: TaskRecord,
    *,
    session_id: uuid.UUID,
    tenant_id: uuid.UUID,
) -> bool:
    """Task 是否**属于**该会话且与其同租户。

    **为什么要有这个共用判定** —— 「Task 归属会话」的校验在**两个**接入层
    服务里各写了一份（SSE 订阅端点、任务取消端点）；两处一旦漂移，
    就会出现「一个端点认这个 Task、另一个端点不认」的怪异行为。

    **判定的是「归属」不是「可见性」** —— 可见性（会话对当前身份可见）
    由各服务**各自**校验（会话的归属规则比 Task 的更复杂：
    租户 + 创建者）。本函数只回答「这个 Task 是不是这个会话的」。

    :param task: Task 领域值对象。
    :param session_id: 会话标识。
    :param tenant_id: 租户标识。
    :return: 属于且同租户返回 ``True``。
    """
    return task.session_id == session_id and task.tenant_id == tenant_id
