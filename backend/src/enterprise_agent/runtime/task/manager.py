"""``runtime.agent_task`` 的 Manager（Phase 2.0A · EA-2A0-T06 · 规格 §9.1）。

**Manager 是什么** —— 把数据层原子原语（Repository 方法）编排成
**有语义的领域操作**：调用方说的是「建任务」「抢任务」「推进任务状态」，
而不是「往 agent_task 表插一行」「UPDATE status」。

**状态变更的唯一收口点** —— 既有 ``TaskRepository.update_status`` 是
**行级条件更新**（``WHERE status = from_status`` + 受影响行数判定），
它防的是**并发覆盖**，**不防非法迁移**：调用方把 ``from_status`` 填成
``SUCCEEDED``、``to_status`` 填成 ``RUNNING``，SQL 照样执行成功。

本 Manager 的 ``transition_task`` **必须**先经
:func:`enterprise_agent.runtime.task.status_machine.assert_task_transition`
校验合法前驱，再调用仓储的条件更新；条件更新受影响行数为 0 →
抛 :class:`InvalidStateTransitionError`（并发导致状态已被他人改变）。

**「先读后写」在这里是安全的** —— 判定与写入之间即使发生并发，
最终的**条件更新**会因 ``from_status`` 不匹配而失败（受影响行数为 0），
不会写入非法状态。**真正保证正确性的是条件更新，不是先读**（规格 §7.5）。

**不开事务** —— 接收**外部传入**的 ``AsyncSession``，事务边界由调用方划定
（规格 §9.3 / 裁决 D6）。理由是基线 §14.1：**Outbox 写入与业务状态更新
必须在同一事务内** —— 若 Manager 自己 ``begin`` / ``commit``，调用方就无法
把 Outbox 写纳入同一事务，Outbox Pattern 的原子性直接失效。
本模块源码中**不出现**这三个调用。

**不写 Outbox** —— 消息契约属切片 B（ADR-0029 §D4）。本 Manager 只在
``create_task`` 的签名上**预留**消息契约参数位（默认 ``None``，
当前实现忽略并注明「切片 B 填充」）。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.errors import InvalidStateTransitionError
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRecord, TaskRepository
from enterprise_agent.runtime.task.status_machine import assert_task_transition

__all__ = ["TaskManager"]


class TaskManager:
    """任务编排器 —— 建任务、列任务、抢任务、按状态机推进任务状态。

    **依赖注入**：仓储可外部注入（默认自建）——
    组合层负责装配，生产代码不感知「仓储从哪来」。

    :param tasks: 任务仓储；``None`` 时自建一个。
    """

    def __init__(self, tasks: TaskRepository | None = None) -> None:
        """构造管理器（**不建立连接** —— 仓储本身无状态）。"""
        self._tasks = tasks if tasks is not None else TaskRepository()

    async def create_task(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        user_id: uuid.UUID,
        input_payload: dict[str, Any],
        config_snapshot_id: uuid.UUID,
        idempotency_key: str | None = None,
        message_contract: dict[str, Any] | None = None,
    ) -> TaskRecord:
        """新建任务（``status = QUEUED``，**不提交** —— 事务边界由调用方划定）。

        **两个预留位（当前实现忽略）**：

        * ``idempotency_key`` —— **Task 业务幂等键**。基线 §13.7 的正式约束
          清单里**没有**这一条，「用户重复提交」的幂等属**独立立项**
          （规格 §10.3）。本切片**不预留表列**、**不实现**幂等 ——
          参数位留着是为了将来不必改签名。
        * ``message_contract`` —— **Outbox 消息契约**参数位，属切片 B
          （ADR-0029 §D4）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :param session_id: 所属会话标识。
        :param user_id: 提交用户标识。
        :param input_payload: 用户提交的输入载荷。
        :param config_snapshot_id: 本次执行使用的配置快照标识。
        :param idempotency_key: **预留位** —— Task 业务幂等键（当前忽略）。
        :param message_contract: **预留位** —— Outbox 消息契约（当前忽略，切片 B 填充）。
        :return: 任务的领域值对象。
        """
        # 两个预留位当前被有意忽略 —— 显式读取它们，避免「参数存在但无人用」
        # 被误读成「忘了用」。实现落地时改这两行即可。
        del idempotency_key, message_contract
        return await self._tasks.create(
            session,
            tenant_id=tenant_id,
            session_id=session_id,
            user_id=user_id,
            input_payload=input_payload,
            config_snapshot_id=config_snapshot_id,
        )

    async def list_by_session(
        self, session: AsyncSession, session_id: uuid.UUID
    ) -> list[TaskRecord]:
        """列出会话下的任务。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话标识。
        :return: 任务的领域值对象列表。
        """
        return await self._tasks.list_by_session(session, session_id)

    async def claim_task(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> bool:
        """抢占排队中的任务（``QUEUED → RUNNING``）。

        实现是仓储的**单条条件 UPDATE**（``WHERE status = 'QUEUED'`` +
        受影响行数判定）—— 两个 Worker 同时抢占时**只有一个**能让受影响行数
        为 ``1``。这正是「先查后写再判断」做不到的（后者存在检查与写入之间的
        竞态窗口）。

        ``tenant_id`` 是**查询条件**而非可选参数：跨租户抢任务在数据层就被挡住。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 目标 Task 所属租户。
        :param task_id: 目标 Task。
        :return: 抢占成功返回 ``True``；已被他人抢走返回 ``False``。
        """
        return await self._tasks.claim_queued(
            session,
            tenant_id,
            task_id,
            target_status=TaskStatus.RUNNING.value,
        )

    async def transition_task(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        to_status: TaskStatus,
        error_code: str | None = None,
        error_message: str | None = None,
        completed_at: Any | None = None,
    ) -> TaskRecord:
        """按状态机推进 Task 状态（**唯一收口点**）。

        流程（规格 §7.5）：

        1. 读当前状态（``find_by_id``）；
        2. 经状态机校验合法前驱 —— 非法则抛
           :class:`InvalidStateTransitionError`；
        3. 条件更新（``WHERE status = 当前状态``）—— 受影响行数为 0 说明
           **并发**导致状态已被他人改变，同样抛
           :class:`InvalidStateTransitionError`。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 目标 Task 所属租户。
        :param task_id: 目标 Task。
        :param to_status: 目标状态。
        :param error_code: 失败时的错误分类（DDL 的 ``error_code`` 取值域）—— 可空。
        :param error_message: 失败时的错误描述 —— 可空。
        :param completed_at: 完成时间 —— 可空。
        :return: 推进后的任务领域值对象。
        :raises InvalidStateTransitionError: 迁移非法；或条件更新受影响行数为 0
            （并发导致状态已变）；或 Task 不存在。
        """
        current = await self._tasks.find_by_id(session, task_id)
        if current is None:
            raise InvalidStateTransitionError(
                from_status="UNKNOWN",
                to_status=to_status.value,
                entity_type="task",
                details={"task_id": str(task_id), "reason": "TASK_NOT_FOUND"},
            )

        # 租户校验 —— 仓储的 update_status 带 tenant_id 条件（跨租户写不进去），
        # 但**先校验**能让越权请求得到明确的领域错误，而不是静默的 False。
        if current.tenant_id != tenant_id:
            raise InvalidStateTransitionError(
                from_status=current.status,
                to_status=to_status.value,
                entity_type="task",
                details={
                    "task_id": str(task_id),
                    "reason": "TENANT_MISMATCH",
                    "actual_tenant_id": str(current.tenant_id),
                },
            )

        assert_task_transition(TaskStatus(current.status), to_status)

        updated = await self._tasks.update_status(
            session,
            tenant_id,
            task_id,
            from_status=current.status,
            to_status=to_status.value,
            error_code=error_code,
            error_message=error_message,
            completed_at=completed_at,
        )
        if not updated:
            # 条件更新受影响行数为 0 —— 判定与写入之间状态被他人改了。
            raise InvalidStateTransitionError(
                from_status=current.status,
                to_status=to_status.value,
                entity_type="task",
                details={"task_id": str(task_id), "reason": "CONCURRENT_UPDATE"},
            )

        result = await self._tasks.find_by_id(session, task_id)
        if result is None:  # pragma: no cover —— 条件更新命中即必然存在
            raise InvalidStateTransitionError(
                from_status=current.status,
                to_status=to_status.value,
                entity_type="task",
                details={"task_id": str(task_id), "reason": "TASK_NOT_FOUND"},
            )
        return result
