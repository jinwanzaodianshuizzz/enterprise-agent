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

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.errors import InvalidStateTransitionError
from enterprise_agent.runtime.event.types import AgentEventType
from enterprise_agent.runtime.messaging.contracts import (
    OutboxEventType,
    TaskDispatchMessage,
)
from enterprise_agent.runtime.outbox.repository import OutboxRepository
from enterprise_agent.runtime.ports.event_port import EventPort
from enterprise_agent.runtime.run.manager import RunManager
from enterprise_agent.runtime.run.models import RunStatus
from enterprise_agent.runtime.run.repository import RunRepository
from enterprise_agent.runtime.task.manager import TaskManager
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository
from enterprise_agent.shared.utils.ids import new_uuid7

logger = logging.getLogger(__name__)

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
    :param old_run_id: 被标 ``LOST`` 的那个 Run 的标识；未恢复时为 ``None``。

    **``old_run_id`` 的用途** —— Checkpoint 引用补登记要的是
    **产生那个 checkpoint 的 Run**（即旧 Run）；新 attempt 的 Run
    **此刻还不存在**（由 Agent Worker 消费派发事件时创建），
    而 ``register_reference`` 会校验 Run **存在且属于该 Task**。
    """

    recovered: bool
    already_terminal: bool
    exhausted: bool
    new_attempt: int | None
    old_run_id: uuid.UUID | None = None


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
    :param events: 事件出口（``EventPort``）—— 恢复动作**发事件使其可观测**
        （ADR-0044 D16）；``None`` 时**不发任何事件**（事件是观测数据，
        缺它不影响恢复本身）。
    """

    def __init__(
        self,
        *,
        tasks: TaskManager | None = None,
        runs: RunManager | None = None,
        task_repo: TaskRepository | None = None,
        run_repo: RunRepository | None = None,
        outbox: OutboxRepository | None = None,
        events: EventPort | None = None,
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
        self._events = events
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
                recovered=False,
                already_terminal=True,
                exhausted=False,
                new_attempt=None,
                old_run_id=None,
            )

        # —— **Session 互斥单点检查**（ADR-0044 D12）——
        # 同一 Session 已有**别的**非终态 Task ⇒ **本轮跳过**（等下一轮）。
        #
        # **这是「单点检查」** —— 只在恢复路径查一次；
        # **不**把 ``session_lock`` 接进 Worker 主流程（那会改切片 B / C
        # 已定的执行链路，另立缺口）。
        if await self._task_repo.has_active_in_session(
            session, session_id=current.session_id, exclude_task_id=task_id
        ):
            logger.info(
                "同会话另有活动任务，本轮跳过恢复：task_id=%s session_id=%s",
                task_id,
                current.session_id,
            )
            return RecoveryOutcome(
                recovered=False,
                already_terminal=False,
                exhausted=False,
                new_attempt=None,
                old_run_id=None,
            )

        max_attempt = await self._runs.max_attempt(session, task_id)

        if attempt < max_attempt:
            # **重复投递** —— 消息说的那次 attempt 已经不是当前那次了
            # （前一次恢复已经推进到更大的 attempt，且可能**正在跑**）。
            #
            # **不碰它** —— 把一个**健康的** attempt 标 ``LOST`` 并重新派发，
            # 等于「打断正在执行的任务」。收敛方式：**按「已完成」处理**。
            return RecoveryOutcome(
                recovered=False,
                already_terminal=True,
                exhausted=False,
                new_attempt=None,
                old_run_id=None,
            )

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
            await self._publish(
                session,
                task_id=task_id,
                event_type=AgentEventType.TASK_FAILED,
                payload={
                    "reason": "RECOVERY_ATTEMPTS_EXHAUSTED",
                    "message": "恢复尝试次数已达上限，任务转入失败终态",
                    "max_attempts": self._max_attempts,
                },
            )
            return RecoveryOutcome(
                recovered=False,
                already_terminal=False,
                exhausted=True,
                new_attempt=None,
                old_run_id=None,
            )

        new_attempt = max_attempt + 1

        # —— **按当前状态分流**（状态机只认合法的边）——
        #
        # ``RUNNING``  → 两跳（``RUNNING → RETRYING → QUEUED``）
        # ``RETRYING`` → 一跳（``RETRYING → QUEUED``）—— **没有**
        #                ``RETRYING → RETRYING`` 这条边，硬走两跳必抛
        #                ``InvalidStateTransitionError`` ⇒ 消息进死信、
        #                Task 永久卡在 ``RETRYING``（条件 A 明确含它）
        # ``QUEUED``   → 零跳（本来就在队列里；状态机里也**没有**
        #                ``QUEUED → RETRYING`` 这条边）—— 它要做的
        #                只是**重新派发**
        if current.status == TaskStatus.QUEUED.value:
            # —— **条件 B**（派发丢失型）——
            old_run_id = None
        elif current.status == TaskStatus.RETRYING.value:
            # —— 旧 Run 仍标 ``LOST``（它确实失联了）——
            old_run_id = await self._mark_old_run_lost(
                session, tenant_id=tenant_id, task_id=task_id, attempt=attempt
            )
            await self._publish_lost(session, task_id=task_id, attempt=attempt)
            await self._tasks.requeue(session, tenant_id=tenant_id, task_id=task_id)
            await self._publish(
                session,
                task_id=task_id,
                event_type=AgentEventType.EXECUTION_PROGRESS,
                payload={
                    "reason": "TASK_REQUEUED",
                    "message": "任务已重新排队，等待新的执行尝试",
                    "new_attempt": new_attempt,
                },
            )
        else:
            # —— ① 旧 Run → ``LOST`` ——
            old_run_id = await self._mark_old_run_lost(
                session, tenant_id=tenant_id, task_id=task_id, attempt=attempt
            )
            await self._publish_lost(session, task_id=task_id, attempt=attempt)

            # —— ② Task 两跳：``RUNNING → RETRYING → QUEUED``（同事务）——
            await self._tasks.mark_retrying(
                session, tenant_id=tenant_id, task_id=task_id
            )
            await self._tasks.requeue(session, tenant_id=tenant_id, task_id=task_id)
            await self._publish(
                session,
                task_id=task_id,
                event_type=AgentEventType.EXECUTION_PROGRESS,
                payload={
                    "reason": "TASK_REQUEUED",
                    "message": "任务已重新排队，等待新的执行尝试",
                    "new_attempt": new_attempt,
                },
            )

        # —— ③ 登记新 attempt 的派发事件 ——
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
            old_run_id=old_run_id,
        )

    # -- 内部动作 --------------------------------------------------------------

    async def _publish(
        self,
        session: AsyncSession,
        *,
        task_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        """发一条恢复动作的事件（**经** ``EventPort``）。

        **为什么经 ``EventPort``** —— 事件落库、``seq`` 分配与通知都是
        Runtime 侧 Event Manager 的职责（ADR-0042 D4）；
        直接写事件仓储会绕开 ``seq`` 的分配权。

        **失败不冒泡** —— 事件是**观测数据**，它的失败不该让整条恢复请求
        重投（重投会重复执行恢复动作）。

        :param session: 当前会话（事件发布自开短事务，不依赖它）。
        :param task_id: 目标 Task。
        :param event_type: 事件类型（**既有**枚举取值）。
        :param payload: 事件载荷。
        """
        if self._events is None:
            return
        try:
            await self._events.publish(str(task_id), event_type, payload)
        except Exception:
            logger.exception(
                "恢复事件发布失败（已忽略）：task_id=%s event_type=%s",
                task_id,
                event_type,
            )

    async def _publish_lost(
        self,
        session: AsyncSession,
        *,
        task_id: uuid.UUID,
        attempt: int,
    ) -> None:
        """旧 Run 标 ``LOST`` 后发一条 ``TASK_FAILED`` 事件。

        **为什么用 ``TASK_FAILED``** —— 恢复语义下的失败：那次执行确实
        **没能完成**（失联）。事件类型**复用既有枚举**（不新增取值、
        不改 DDL CHECK）—— 规格 §6.4 的四个时点都由既有取值表达得完。
        """
        await self._publish(
            session,
            task_id=task_id,
            event_type=AgentEventType.TASK_FAILED,
            payload={
                "reason": "RUN_LOST",
                "message": "执行尝试失联，已标记为 LOST 并重新排队",
                "attempt": attempt,
            },
        )

    async def _mark_old_run_lost(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        attempt: int,
    ) -> uuid.UUID | None:
        """把**被恢复的那次** Run 标 ``LOST``（**终态容忍**）。

        **按 attempt 定位** —— 恢复请求带的就是「被恢复的那个 Run 的 attempt」，
        标错的 Run 会把别的执行尝试打成终态。

        **已是终态的 Run** ⇒ 捕获 ``InvalidStateTransitionError`` → **重读**
        → 若已是 ``LOST`` 则按「已完成」处理；否则**原样抛出**
        （裁决 J10 —— 与 ``request_cancel`` 同模式，
        **不改** ``mark_lost`` 的严格语义）。

        :return: 被标 ``LOST`` 的 Run 的标识；**没有**对应 Run 时为 ``None``。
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
                    return run.id
                raise
            return run.id
        return None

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
