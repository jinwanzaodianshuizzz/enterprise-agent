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

**幂等** —— ``create_task`` 的 ``idempotency_key`` **已实现**
（ADR-0035）：作用域 ``(tenant_id, idempotency_key)``，命中返回既有 Task，
跨会话复用则报冲突。实现是「先查 → 撞唯一约束 → SAVEPOINT 回滚 → 再查」
两级保护，与 ``RunManager.ensure_run`` / ``CheckpointCoordinator``
**同一手法**。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.orm import unique_constraint_name
from enterprise_agent.infrastructure.database.repository import is_unique_violation
from enterprise_agent.runtime.errors import (
    InvalidStateTransitionError,
    TaskIdempotencyConflictError,
)
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRecord, TaskRepository
from enterprise_agent.runtime.task.status_machine import assert_task_transition

__all__ = ["TaskManager"]

#: ``(tenant_id, idempotency_key)`` 的唯一约束名 —— 撞它才算「重复登记」。
#:
#: **由 ORM 的命名函数拼出**，不写死字符串 —— 约束名是 DDL 与 ORM 的共同
#: 事实，改名要两边一起改（ADR-0023 D6 的「约束名逐字对齐」）。
_UNIQUE_CONSTRAINT_NAME = unique_constraint_name(
    "agent_task", "tenant_id", "idempotency_key"
)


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

        **幂等语义**（ADR-0035 D1 ~ D4）：

        * ``idempotency_key`` 为 ``None`` ⇒ **不启用**去重，直接新建；
        * 命中既有 Task（同一 ``(tenant_id, idempotency_key)``）⇒
          **返回既有 Task**（重放），不新建、不报错；
        * 命中但既有 Task 属于**另一个会话** ⇒ 抛
          :class:`TaskIdempotencyConflictError`（调用方 bug）。

        **实现是「先查 → 撞约束读回」两级保护**（ADR-0035 D3）：

        1. **先查** —— 命中即返回，覆盖绝大多数重试，无异常开销；
        2. **撞约束读回** —— 未命中则插入；撞唯一约束说明并发窗口里另一个
           请求刚建过 → **回滚到 SAVEPOINT** → 在同一事务里**再查一次**。

        **SAVEPOINT 是必需的** —— PostgreSQL 撞唯一约束会把整个事务置为
        failed，不回滚到保存点就无法在同一事务里读回。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :param session_id: 所属会话标识。
        :param user_id: 提交用户标识。
        :param input_payload: 用户提交的输入载荷。
        :param config_snapshot_id: 本次执行使用的配置快照标识。
        :param idempotency_key: Task 业务幂等键；``None`` 表示不参与去重。
        :param message_contract: **预留位** —— Outbox 消息契约（当前忽略，切片 B 填充）。
        :return: 任务的领域值对象。
        :raises TaskIdempotencyConflictError: 幂等键被复用到另一个会话；
            或撞了唯一约束却读不回既有行。
        """
        # ``message_contract`` 当前被有意忽略 —— 显式读取它，避免
        # 「参数存在但无人用」被误读成「忘了用」。切片 B 填充。
        del message_contract

        if idempotency_key is None:
            return await self._tasks.create(
                session,
                tenant_id=tenant_id,
                session_id=session_id,
                user_id=user_id,
                input_payload=input_payload,
                config_snapshot_id=config_snapshot_id,
            )

        existing = await self._tasks.find_by_idempotency_key(
            session, tenant_id, idempotency_key
        )
        if existing is not None:
            return self._assert_same_session(
                existing, session_id=session_id, idempotency_key=idempotency_key
            )

        conflict: IntegrityError | None = None
        try:
            # SAVEPOINT：撞唯一约束后 PostgreSQL 会把整个事务置为 failed，
            # 回滚到 SAVEPOINT 才能在同一事务里继续「再查一次」。
            async with session.begin_nested():
                return await self._tasks.create(
                    session,
                    tenant_id=tenant_id,
                    session_id=session_id,
                    user_id=user_id,
                    input_payload=input_payload,
                    config_snapshot_id=config_snapshot_id,
                    idempotency_key=idempotency_key,
                )
        except IntegrityError as exc:
            if not is_unique_violation(exc, _UNIQUE_CONSTRAINT_NAME):
                # 撞的是**别的**完整性故障（外键违规等）—— 原样抛出，
                # 翻译它们会掩盖真实故障（ADR-0035 D3）。
                raise
            # **原始异常在 except 块结束时被 Python 删除** —— 需要留到块外
            # 抛出，故先存进变量。
            conflict = exc

        # 撞约束读回：唯一约束保证读到的就是**同一条** Task。
        existing = await self._tasks.find_by_idempotency_key(
            session, tenant_id, idempotency_key
        )
        if existing is None:
            # 撞的**正是**那条唯一约束，却读不回既有行（并发方在冲突后回滚，
            # 或本会话的快照看不到那一条）。**仍翻译成领域异常** —— 裸
            # ``IntegrityError`` 不得穿出 Runtime 层；原始异常以 ``from``
            # 链保留，日志里仍能看到它。
            assert conflict is not None
            raise TaskIdempotencyConflictError(
                reason="REFERENCE_UNREADABLE",
                idempotency_key=idempotency_key,
                message="Task 业务幂等键已存在但无法读回既有任务",
            ) from conflict
        return self._assert_same_session(
            existing, session_id=session_id, idempotency_key=idempotency_key
        )

    @staticmethod
    def _assert_same_session(
        existing: TaskRecord,
        *,
        session_id: uuid.UUID,
        idempotency_key: str,
    ) -> TaskRecord:
        """幂等命中的既有 Task 必须**属于同一个会话**。

        **为什么校验** —— 同一个幂等键横跨两个会话，要么是键的生成策略
        有问题，要么是客户端状态串了。静默放行会让第二次提交的消息落到
        第一个会话的 Task 里（ADR-0035 D4）。

        :param existing: 读回的既有 Task 记录。
        :param session_id: 本次请求的会话标识。
        :param idempotency_key: 本次请求的业务幂等键。
        :return: 既有 Task 记录（幂等命中）。
        :raises TaskIdempotencyConflictError: 既有 Task 属于另一个会话。
        """
        if existing.session_id == session_id:
            return existing
        raise TaskIdempotencyConflictError(
            reason="SESSION_MISMATCH",
            idempotency_key=idempotency_key,
            details={
                "existing_task_id": str(existing.id),
                "existing_session_id": str(existing.session_id),
                "given_session_id": str(session_id),
            },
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
