"""恢复编排 —— 把失联 Task **真的**推回可执行队列
（Phase 2.0d · 切片 D · ADR-0044 D13）。

**这个模块解决什么** —— 判定只回答「谁需要恢复」；
本模块回答「**怎么恢复**」。

**三件事同事务**（ADR-0044 D13）：

===  ==================================================  ==========================
#    动作                                                幂等锚点
===  ==================================================  ==========================
①    旧 Run → ``LOST``                                  条件 UPDATE（状态机仲裁）
②    Task ``RUNNING → RETRYING → QUEUED``（两跳）        条件 UPDATE（状态机仲裁）
③    登记新 attempt 的派发事件                           ``outbox_event`` 唯一索引
===  ==================================================  ==========================

**为什么必须同事务** —— 分开会造出一个**恰好落在恢复判据之外**的缺口：
「状态已推进成 ``QUEUED``，但派发事件没登记」⇒ 该 Task 的派发事件**不存在**
⇒ 条件 B 的排除逻辑（事件不在 ``PENDING`` / ``RETRYING``）在「无事件」时
**不成立** ⇒ **永久卡死**。

**新 attempt 复用 ``TASK_CREATED`` 契约**（ADR-0044 D14）——
消费端 `consumer.py` 已按 ``contract.attempt` 调 ``ensure_run``
⇒ **Agent Worker 主流程零改动**。

**不做 Resume**（ADR-0044 D2）—— 从 checkpoint 续跑归 Phase 3。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.errors import InvalidStateTransitionError
from enterprise_agent.runtime.messaging.contracts import (
    OutboxEventType,
    TaskDispatchMessage,
)
from enterprise_agent.runtime.outbox.repository import OutboxRepository
from enterprise_agent.runtime.run.manager import RunManager
from enterprise_agent.runtime.run.models import RunStatus
from enterprise_agent.runtime.run.repository import RunRepository
from enterprise_agent.runtime.task.manager import TaskManager
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository
from enterprise_agent.shared.utils.ids import new_uuid7

__all__ = ["RecoveryOrchestrator", "RecoveryOutcome"]


#: 派发事件的**路由键** —— 既有取值，不扩。
_DISPATCH_ROUTING_KEY = "task.created"

#: 派发事件的**聚合类型** —— 与既有 ``TASK_CREATED`` 事件同形。
_AGGREGATE_TYPE = "task"

#: 终态集合 —— 已是终态的 Task **按「已完成」处理**（ADR-0044 D15）。
_TERMINAL_TASK_STATUSES = frozenset(
    {
        TaskStatus.SUCCEEDED.value,
        TaskStatus.FAILED.value,
        TaskStatus.CANCELLED.value,
    }
)


@dataclass(frozen=True)
class RecoveryOutcome:
    """一次恢复动作的结果。

    :param recovered: 是否**真的**执行了恢复动作。
    :param already_terminal: 是否因「已是终态」而**按已完成处理**
        （幂等 —— 重复消费同一恢复请求时走这条路）。
    :param exhausted: 是否因**超过恢复上限**而把 Task 收敛到 ``FAILED``。
    :param new_attempt: 新 attempt 的编号；未恢复时为 ``None``。
    """

    recovered: bool
    already_terminal: bool
    exhausted: bool
    new_attempt: int | None


class RecoveryOrchestrator:
    """恢复编排器 —— 执行恢复动作。

    **依赖注入**：三个 Manager 与 Outbox 仓储可外部注入（默认自建）。
    生产代码不感知「它们从哪来」。

    :param tasks: Task Manager。
    :param runs: Run Manager。
    :param task_repo: Task 仓储 —— 编排器要**读**当前状态与**标旧 Run 失联**。
    :param run_repo: Run 仓储 —— 同上。
    :param outbox: Outbox 仓储。
    :param max_attempts: 恢复尝试上限 —— 计数口径是该 Task 的
        **最大 ``agent_run.attempt``**（ADR-0044 D7）。
    """

    def __init__(
        self,
        *,
        tasks: TaskManager | None = None,
        runs: RunManager | None = None,
        task_repo: TaskRepository | None = None,
        run_repo: RunRepository | None = None,
        outbox: OutboxRepository | None = None,
        max_attempts: int = 3,
    ) -> None:
        """构造编排器（**不建立连接**）。"""
        if max_attempts < 1:
            raise ValueError("max_attempts 必须 ≥ 1")

        self._tasks = tasks if tasks is not None else TaskManager()
        self._runs = runs if runs is not None else RunManager()
        self._task_repo = task_repo if task_repo is not None else TaskRepository()
        self._run_repo = run_repo if run_repo is not None else RunRepository()
        self._outbox = outbox if outbox is not None else OutboxRepository()
        self._max_attempts = max_attempts

    async def recover(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        session_id: uuid.UUID,
        attempt: int,
    ) -> RecoveryOutcome:
        """执行一次恢复动作（**三件事同事务** —— 调用方划定事务边界）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**；
            调用方必须在**同一个事务**里调用它。
        :param tenant_id: 目标 Task 所属租户。
        :param task_id: 目标 Task。
        :param session_id: 目标 Task 所属会话。
        :param attempt: **被恢复的那个** Run 的 attempt。
        :return: 本次恢复的结果。
        :raises InvalidStateTransitionError: 状态迁移非法且**不是**终态容忍情形。
        """
        current = await self._task_repo.find_by_id(session, task_id)
        if current is None:
            raise InvalidStateTransitionError(
                from_status="UNKNOWN",
                to_status=TaskStatus.RETRYING.value,
                entity_type="task",
                details={"task_id": str(task_id), "reason": "TASK_NOT_FOUND"},
            )
        if current.tenant_id != tenant_id:
            raise InvalidStateTransitionError(
                from_status=current.status,
                to_status=TaskStatus.RETRYING.value,
                entity_type="task",
                details={
                    "task_id": str(task_id),
                    "reason": "TENANT_MISMATCH",
                    "actual_tenant_id": str(current.tenant_id),
                },
            )
        if current.status in _TERMINAL_TASK_STATUSES:
            # **已是终态** → 按「已完成」处理（幂等；ADR-0044 D15）。
            return RecoveryOutcome(
                recovered=False, already_terminal=True, exhausted=False, new_attempt=None
            )

        max_attempt = await self._runs.max_attempt(session, task_id)
        if max_attempt >= self._max_attempts:
            # **超过恢复上限** → Task 收敛到 ``FAILED`` 终态。
            await self._tasks.transition_task(
                session,
                tenant_id=tenant_id,
                task_id=task_id,
                to_status=TaskStatus.FAILED,
                error_code="INTERNAL_ERROR",
                error_message="恢复尝试次数已达上限",
            )
            return RecoveryOutcome(
                recovered=False, already_terminal=False, exhausted=True, new_attempt=None
            )

        if current.status == TaskStatus.QUEUED.value:
            # —— **条件 B**（派发丢失型）—— Task 本来就排在队列里，
            # **不需要重排队**；状态机里也确实**没有** ``QUEUED → RETRYING``
            # 这条边。它要做的只是**重新派发**。
            pass
        else:
            # —— ① 旧 Run → ``LOST`` ——
            await self._mark_old_run_lost(
                session, tenant_id=tenant_id, task_id=task_id, attempt=attempt
            )

            # —— ② Task 两跳：``RUNNING → RETRYING → QUEUED``（同事务）——
            await self._tasks.mark_retrying(
                session, tenant_id=tenant_id, task_id=task_id
            )
            await self._tasks.requeue(session, tenant_id=tenant_id, task_id=task_id)

        # —— ③ 登记新 attempt 的派发事件 ——
        new_attempt = max_attempt + 1
        await self._register_dispatch(
            session,
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            attempt=new_attempt,
        )

        return RecoveryOutcome(
            recovered=True,
            already_terminal=False,
            exhausted=False,
            new_attempt=new_attempt,
        )

    # -- 内部动作 --------------------------------------------------------------

    async def _mark_old_run_lost(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        attempt: int,
    ) -> None:
        """把**被恢复的那次** Run 标 ``LOST``（**终态容忍**）。

        **按 attempt 定位** —— 恢复请求带的就是「被恢复的那个 Run 的 attempt」，
        标错的 Run 会把别的执行尝试打成终态。

        **已是终态的 Run** ⇒ 捕获 ``InvalidStateTransitionError`` → **重读**
        → 若已是 ``LOST`` 则按「已完成」处理；否则**原样抛出**
        （裁决 J10 —— 与 ``request_cancel`` 同模式，
        **不改** ``mark_lost`` 的严格语义）。
        """
        runs = await self._runs.list_by_task(session, task_id)
        for run in runs:
            if run.attempt != attempt:
                continue
            try:
                await self._runs.mark_lost(
                    session=session, tenant_id=tenant_id, run_id=run.id
                )
            except InvalidStateTransitionError:
                reread = await self._run_repo.find_by_id(session, run.id)
                if reread is not None and reread.status == RunStatus.LOST.value:
                    # **已是 ``LOST``** —— 按「已完成」处理。
                    return
                raise

    async def _register_dispatch(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        session_id: uuid.UUID,
        attempt: int,
    ) -> None:
        """登记新 attempt 的**派发事件**（``TASK_CREATED`` —— 既有取值）。

        **事件 ID 预分配** —— 契约里的 ``event_id`` 必须与
        ``outbox_event.id`` **逐字相等**（消费端拿它做投递去重）。

        **幂等键 = ``retry:{task_id}:{attempt}``** —— 与原始派发事件的
        ``str(task.id)`` **区分**（规格 §8.5）。
        """
        message = TaskDispatchMessage(
            event_id=new_uuid7(),
            tenant_id=tenant_id,
            task_id=task_id,
            session_id=session_id,
            attempt=attempt,
        )
        idempotency_key = f"retry:{task_id}:{attempt}"

        existing = await self._outbox.find_by_idempotency_key(
            session, tenant_id=tenant_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            # **幂等命中** —— 派发事件已登记（重复消费恢复请求）。
            return

        await self._outbox.append(
            session,
            event_id=message.event_id,
            tenant_id=tenant_id,
            aggregate_type=_AGGREGATE_TYPE,
            aggregate_id=task_id,
            event_type=OutboxEventType.TASK_CREATED.value,
            routing_key=_DISPATCH_ROUTING_KEY,
            payload=message.model_dump_json(),
            idempotency_key=idempotency_key,
            message_version=message.message_version,
        )
