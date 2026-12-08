"""``runtime.agent_run`` 的 Manager（Phase 2.0A · EA-2A0-T06 · 规格 §9.1 / §10）。

**Manager 是什么** —— 把数据层原子原语（Repository 方法）编排成
**有语义的领域操作**：调用方说的是「幂等建 Run」「推进 Run 状态」
「标记 Run 失联」，而不是「往 agent_run 表插一行」「UPDATE status」。

**状态变更的唯一收口点** —— 既有 ``RunRepository.update_status`` 是
**行级条件更新**（``WHERE status = from_status`` + 受影响行数判定），
它防的是**并发覆盖**，**不防非法迁移**。本 Manager 的 ``transition_run``
**必须**先经
:func:`enterprise_agent.runtime.run.status_machine.assert_run_transition`
校验合法前驱。

**⚠ 租户校验必须由本层做** —— 既有 ``RunRepository.update_status``
**不带** ``tenant_id`` 条件（与 ``TaskRepository`` 的口径不一致）。
因此本 Manager 在调用仓储**之前**校验实体的 ``tenant_id`` 与调用方一致，
否则跨租户越权（规格 §9.3 / 裁决 F4）。

**幂等建 Run**（规格 §10.2）—— 对同一 ``(task_id, attempt)`` 的重复创建请求，
**只产生一个 Run，且第二次调用返回既有 Run 而不是报错**：

* 先查 → 命中直接返回既有 Run（覆盖绝大多数情况，无异常开销）；
* 未命中 → 插入；**撞唯一约束** → 再查一次并返回既有 Run
  （覆盖**真并发**窗口 —— 这是「只查不写」和「只写不查」都做不到的）。

**⚠ SAVEPOINT 是必需的** —— PostgreSQL 里唯一索引冲突会让**整个事务**
进入 failed 状态：后续语句一律报 ``current transaction is aborted``，
除非回滚到某个 SAVEPOINT。因此「插入 → 撞约束 → 再查一次」这条路径**必须**
把 INSERT 放在 ``session.begin_nested()``（SAVEPOINT）里，撞约束后 SAVEPOINT
自动回滚，**同一次调用**才能继续执行「再查一次」。

SAVEPOINT **不改变事务边界** —— 提交 / 回滚仍由调用方决定
（规格 §9.3 / ADR-0023 D3：Repository 接收外部传入的会话、自身不开事务、
不提交）。

**不开事务** —— 接收**外部传入**的 ``AsyncSession``。本模块源码中**不出现**
``begin()`` / ``commit()`` / ``rollback()``（``begin_nested()`` 是**嵌套**
SAVEPOINT，不改变事务边界）。

**不写 Outbox** —— 消息契约属切片 B（ADR-0029 §D4）。
**这一条仍然成立** —— 切片 B 第 3 轮（`EA-2B0-T11`）把**生产者侧**
落到 ``TaskManager``，``RunManager`` 与 ``SessionManager`` **仍不写** Outbox
（Run 是执行实例，不是「业务事实已发生」的产生点）。
"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.errors import InvalidStateTransitionError
from enterprise_agent.runtime.run.models import RunStatus
from enterprise_agent.runtime.run.repository import RunRecord, RunRepository
from enterprise_agent.runtime.run.status_machine import assert_run_transition

__all__ = ["RunManager"]


class RunManager:
    """执行尝试编排器 —— **幂等**建 Run、列 Run、按状态机推进 Run 状态。

    **依赖注入**：仓储可外部注入（默认自建）——
    组合层负责装配，生产代码不感知「仓储从哪来」。

    :param runs: Run 仓储；``None`` 时自建一个。
    """

    def __init__(self, runs: RunRepository | None = None) -> None:
        """构造管理器（**不建立连接** —— 仓储本身无状态）。"""
        self._runs = runs if runs is not None else RunRepository()

    async def ensure_run(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        attempt: int,
        worker_id: uuid.UUID | None = None,
        config_revision_id: uuid.UUID | None = None,
    ) -> RunRecord:
        """**幂等**建 Run（规格 §10.2）。

        对同一 ``(task_id, attempt)`` 的重复创建请求，**只产生一个 Run**，
        且**第二次调用返回既有 Run 而不是报错**。这是基线 Phase 2 验收
        「重复消息不会重复创建 Run」在切片 A 的下沉落点 ——
        切片 B 的 MQ 消费端**复用同一个接口**。

        流程：

        1. 先查 ``(task_id, attempt)`` → 命中直接返回既有 Run；
        2. 未命中 → 插入（SAVEPOINT 内）；撞唯一约束 → **再查一次**并返回既有 Run。

        **撞约束不是错误** —— 是「已经有人建过了」的正常结果。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :param task_id: 所属 Task 标识。
        :param attempt: 第几次尝试（从 1 起）。
        :param worker_id: 认领该 Run 的 Worker —— 可空。
        :param config_revision_id: 本次执行使用的配置修订 —— 可空。
        :return: Run 的领域值对象 —— 既有或新建。
        """
        existing = await self._find_by_task_attempt(session, task_id, attempt)
        if existing is not None:
            return existing

        try:
            # SAVEPOINT：撞唯一索引后 PostgreSQL 会把整个事务置为 failed，
            # 回滚到 SAVEPOINT 才能在同一事务里继续执行「再查一次」。
            async with session.begin_nested():
                return await self._runs.create(
                    session,
                    tenant_id=tenant_id,
                    task_id=task_id,
                    attempt=attempt,
                    worker_id=worker_id,
                    config_revision_id=config_revision_id,
                )
        except IntegrityError:
            # 撞 (task_id, attempt) 唯一约束 —— 另一个请求刚建过。
            # SAVEPOINT 已随 begin_nested 退出自动回滚，事务恢复可用。
            # **原始异常在 except 块结束时被 Python 删除** —— 需要留到块外
            # 抛出，故先存进变量。
            conflict = sys.exc_info()[1]

        # 撞约束读回：唯一约束保证读到的就是**同一条** Run。
        existing = await self._find_by_task_attempt(session, task_id, attempt)
        if existing is None:
            # 读不回来 —— 说明撞的**不是** ``(task_id, attempt)`` 唯一约束
            # （例如外键约束失败：Task 不存在）。**重新抛出原始异常** ——
            # 把它伪装成「冲突但未找到」会掩盖真实故障类型
            # （Repository 约定二：不捕获并吞掉异常，异常向上传播）。
            assert conflict is not None
            raise conflict
        return existing

    async def _find_by_task_attempt(
        self, session: AsyncSession, task_id: uuid.UUID, attempt: int
    ) -> RunRecord | None:
        """按 ``(task_id, attempt)`` 查 Run —— 不存在返回 ``None``。

        **为什么不用仓储的现成方法** —— ``list_by_task`` 列出该 Task 的
        **全部** Run 再筛 ``attempt``，在 Run 数量多时是 O(n) 扫描；
        幂等创建是**热路径**，按 ``(task_id, attempt)`` 直接查更合适。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param task_id: 所属 Task 标识。
        :param attempt: 第几次尝试（从 1 起）。
        :return: Run 的领域值对象；不存在时返回 ``None``。
        """
        records = await self._runs.list_by_task(session, task_id)
        for record in records:
            if record.attempt == attempt:
                return record
        return None

    async def list_by_task(
        self, session: AsyncSession, task_id: uuid.UUID
    ) -> list[RunRecord]:
        """列出 Task 下的全部 Run（按 ``attempt`` 排序）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param task_id: 所属 Task 标识。
        :return: Run 的领域值对象列表。
        """
        return await self._runs.list_by_task(session, task_id)

    async def max_attempt(self, session: AsyncSession, task_id: uuid.UUID) -> int:
        """取该 Task 的**最大 attempt** —— 恢复链路的两个用途共用它。

        * **新 attempt** = 本值 + 1（Task ID 不变，ADR-0032 D2）；
        * **恢复上限** = 本值（达上限即不再恢复，ADR-0044 D7）。

        **以 ``agent_run.attempt`` 为事实来源** —— 不另加计数列，
        否则「次数」会有两个来源。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param task_id: 所属 Task 标识。
        :return: 最大 attempt；无 Run 时为 ``0``。
        """
        return await self._runs.max_attempt(session, task_id)

    async def transition_run(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        run_id: uuid.UUID,
        to_status: RunStatus,
        worker_id: uuid.UUID | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
    ) -> RunRecord:
        """按状态机推进 Run 状态（**唯一收口点**）。

        流程（规格 §7.5）：

        1. 读当前 Run；
        2. **租户校验** —— 仓储的 ``update_status`` 不带 ``tenant_id`` 条件，
           这一层必须自己挡（否则跨租户越权）；
        3. 经状态机校验合法前驱 —— 非法则抛
           :class:`InvalidStateTransitionError`；
        4. 条件更新 —— 受影响行数为 0 说明**并发**导致状态已被他人改变，
           同样抛 :class:`InvalidStateTransitionError`。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 调用方所属租户 —— 与 Run 的租户必须一致。
        :param run_id: 目标 Run。
        :param to_status: 目标状态。
        :param worker_id: 认领该 Run 的 Worker —— 可空。
        :param error_code: 失败时的错误分类 —— 可空。
        :param error_message: 失败时的错误描述 —— 可空。
        :param started_at: 开始时间 —— 可空。
        :param finished_at: 结束时间 —— 可空。
        :return: 推进后的 Run 领域值对象。
        :raises InvalidStateTransitionError: 迁移非法；租户不匹配；条件更新
            受影响行数为 0（并发导致状态已变）；或 Run 不存在。
        """
        current = await self._runs.find_by_id(session, run_id)
        if current is None:
            raise InvalidStateTransitionError(
                from_status="UNKNOWN",
                to_status=to_status.value,
                entity_type="run",
                details={"run_id": str(run_id), "reason": "RUN_NOT_FOUND"},
            )

        # 租户校验 —— RunRepository.update_status 不带 tenant_id 条件，
        # 必须由本层挡住跨租户越权（规格 §9.3）。
        if current.tenant_id != tenant_id:
            raise InvalidStateTransitionError(
                from_status=current.status,
                to_status=to_status.value,
                entity_type="run",
                details={
                    "run_id": str(run_id),
                    "reason": "TENANT_MISMATCH",
                    "actual_tenant_id": str(current.tenant_id),
                },
            )

        assert_run_transition(RunStatus(current.status), to_status)

        updated = await self._runs.update_status(
            session,
            run_id,
            from_status=current.status,
            to_status=to_status.value,
            worker_id=worker_id,
            error_code=error_code,
            error_message=error_message,
            started_at=started_at,
            finished_at=finished_at,
        )
        if not updated:
            raise InvalidStateTransitionError(
                from_status=current.status,
                to_status=to_status.value,
                entity_type="run",
                details={"run_id": str(run_id), "reason": "CONCURRENT_UPDATE"},
            )

        result = await self._runs.find_by_id(session, run_id)
        if result is None:  # pragma: no cover —— 条件更新命中即必然存在
            raise InvalidStateTransitionError(
                from_status=current.status,
                to_status=to_status.value,
                entity_type="run",
                details={"run_id": str(run_id), "reason": "RUN_NOT_FOUND"},
            )
        return result

    async def mark_lost(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        run_id: uuid.UUID,
        error_message: str | None = None,
    ) -> RunRecord:
        """标记 Run 失联（``→ LOST``）。

        ``LOST`` 是**终态** —— 恢复走「Task ID 不变、attempt 递增、另建新 Run」
        （基线 §9.1 / §9.6），**不回退**旧 Run 的状态。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 调用方所属租户 —— 与 Run 的租户必须一致。
        :param run_id: 目标 Run。
        :param error_message: 失联原因的描述 —— 可空。
        :return: 推进后的 Run 领域值对象。
        :raises InvalidStateTransitionError: 迁移非法（含 Run 已是终态）；
            租户不匹配；条件更新受影响行数为 0；或 Run 不存在。
        """
        return await self.transition_run(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            to_status=RunStatus.LOST,
            error_message=error_message,
        )
