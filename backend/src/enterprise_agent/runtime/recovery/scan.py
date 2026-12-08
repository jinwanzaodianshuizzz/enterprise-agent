"""恢复判定 —— 「谁现在没人管了」（Phase 2.0d · 切片 D · ADR-0044）。

**这个模块回答一个问题** —— 哪些 Task 当前**没有有效执行权**、且**已停滞超期**。

**判定与执行分离**（ADR-0044 D4）—— 本模块**只读**：
它不写 Task / Run 状态、不发消息、不碰 Checkpointer。
它唯一的写动作是**登记一条恢复请求事件**（Outbox），
状态推进只发生在执行侧（``runtime/recovery/orchestration.py``）。
只读 ⇒ 可以安全地多实例部署。

**权威判据是「当前没有有效执行权」**（ADR-0044 D6）——
不是「租约过期」：

* 「有效租约」= 存在 ``released_at IS NULL AND expires_at > now()`` 的租约行；
* **已 release 但未到期的租约同样无效** —— 优雅停机正是这一形态
  （Worker 在 ``finally`` 里正常释放了租约 ⇒ ``released_at`` 非空，
  但 ``expires_at`` 仍在未来）。按「租约过期」判 ⇒ **漏掉整整一类**。

**宽限期取租约时长**（``EA_WORKER_LEASE_TTL_SECONDS``）——
与切片 B 的失联判定**同一口径**。两个互相打架的「失联标准」正是要避免的。

**两条待恢复条件**（规格 §7.1）：

* **条件 A（执行权失效型）** —— Task 处于 ``RUNNING`` / ``RETRYING``，
  其**当前 Run**（该 Task 的最大 attempt）**不存在有效租约**，
  且停滞超宽限期；
* **条件 B（派发丢失型）** —— Task 处于 ``QUEUED``，
  且它的**派发事件不在** ``PENDING`` / ``RETRYING``（已发布却没被消费，
  或投递已终态失败），且停滞超宽限期。

**条件 B 的排除逻辑是必需的**（规格 §7.3）——
一个刚创建、正在排队等 Worker 的 Task，其派发事件**仍在** ``PENDING``
⇒ 条件 B **不命中**。没有这条排除，**每个排队超过一个宽限期的 Task**
都会被反复判为「派发丢失」并重新派发。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.event.types import AgentEventType
from enterprise_agent.runtime.messaging.contracts import (
    OutboxEventType,
    TaskRecoveryRequestedMessage,
)
from enterprise_agent.runtime.outbox.models import OutboxEvent, OutboxStatus
from enterprise_agent.runtime.outbox.repository import OutboxRepository
from enterprise_agent.runtime.ports.event_port import EventPort
from enterprise_agent.runtime.run.repository import RunRepository
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRecord, TaskRepository
from enterprise_agent.runtime.worker.repository import WorkerLeaseRepository
from enterprise_agent.shared.utils.ids import new_uuid7

logger = logging.getLogger(__name__)

__all__ = [
    "RECOVERY_ROUTING_KEY",
    "TASK_CREATED_ROUTING_KEY",
    "RecoveryCandidate",
    "RecoveryReason",
    "RecoveryScanner",
]

#: **派发事件**（``TASK_CREATED``）的路由键 —— 既有取值，不扩。
TASK_CREATED_ROUTING_KEY = "task.created"

#: **恢复请求**（``TASK_RECOVERY_REQUESTED``）的路由键。
#:
#: **与派发路由键不同** —— 两者落到**不同的队列**、**不同的消费者**：
#: 派发进 ``ea.agent.tasks``（Agent Worker 消费），
#: 恢复请求进 ``ea.maintenance.tasks``（Maintenance Worker 消费）。
RECOVERY_ROUTING_KEY = "task.recovery"

#: 恢复请求事件的**聚合类型** —— 与既有 ``TASK_CREATED`` 事件**同形**。
_AGGREGATE_TYPE = "task"


class RecoveryReason(StrEnum):
    """「为什么判定这个 Task 需要恢复」（判定命中的原因）。

    **为什么是枚举而不是裸字符串** —— 命中原因会**进事件载荷**
    （``trigger`` 字段）⇒ 它是**跨进程可观测的数据**，不是内部实现细节。
    裸字符串意味着「拼错一个字母」不会有任何报错，只会让下游**静默**
    收到一个陌生的取值；枚举让取值集合**自证**。

    **取值与条件一一对应** —— 条件 A ⇒ ``NO_VALID_LEASE``，
    条件 B ⇒ ``DISPATCH_MISSING``；新增判定条件时**必须**新增成员，
    不会悄悄复用旧取值。
    """

    #: 条件 A —— 执行权失效型（无有效租约且停滞超期）。
    NO_VALID_LEASE = "no_valid_lease"

    #: 条件 B —— 派发丢失型（``QUEUED`` 但派发事件不在途）。
    DISPATCH_MISSING = "dispatch_missing"


@dataclass(frozen=True)
class RecoveryCandidate:
    """一个「待恢复」的 Task。

    :param task: 命中的 Task。
    :param attempt: **被恢复的那个** Run 的 attempt（= 该 Task 的最大 attempt）。
        恢复请求事件的幂等键与消息契约都用它。
    :param reason: 命中原因 —— :class:`RecoveryReason` 的取值。
    """

    task: TaskRecord
    attempt: int
    reason: RecoveryReason


class RecoveryScanner:
    """恢复扫描器 —— 判定「谁需要恢复」并登记恢复请求事件。

    **依赖注入**：全部仓储可外部注入（默认自建）。
    生产代码不感知「仓储从哪来」。

    :param tasks: Task 仓储。
    :param runs: Run 仓储。
    :param leases: Worker 租约仓储。
    :param outbox: Outbox 仓储。
    :param grace_period_seconds: 宽限期（秒）—— 调用方传**租约时长**。
    :param events: 事件出口（``EventPort``）—— 判定出待恢复时发一条
        ``EXECUTION_PROGRESS``（规格 §6.4）；``None`` 时**不发任何事件**。
    """

    def __init__(
        self,
        *,
        tasks: TaskRepository | None = None,
        runs: RunRepository | None = None,
        leases: WorkerLeaseRepository | None = None,
        outbox: OutboxRepository | None = None,
        events: EventPort | None = None,
        grace_period_seconds: float = 60.0,
    ) -> None:
        """构造扫描器（**不建立连接** —— 仓储都由调用方持有）。"""
        if grace_period_seconds <= 0:
            raise ValueError("grace_period_seconds 必须 > 0")

        self._tasks = tasks if tasks is not None else TaskRepository()
        self._runs = runs if runs is not None else RunRepository()
        self._leases = leases if leases is not None else WorkerLeaseRepository()
        self._outbox = outbox if outbox is not None else OutboxRepository()
        self._events = events
        self._grace_period_seconds = grace_period_seconds

    # -- 判定 ------------------------------------------------------------------

    async def scan(
        self,
        session: AsyncSession,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> list[RecoveryCandidate]:
        """扫描待恢复的 Task 集合。

        **只读** —— 不写任何状态、不发消息。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param limit: 本批最多判定多少条 Task。
        :param now: 判定基准时刻；``None`` 时取当前时刻（测试可注入固定值）。
        :return: 命中的待恢复 Task 列表。
        """
        moment = now if now is not None else datetime.now(UTC)
        stalled_before = moment - timedelta(seconds=self._grace_period_seconds)

        candidates: list[RecoveryCandidate] = []

        # —— 条件 A：执行权失效型 ——
        active = await self._tasks.list_by_status(
            session,
            statuses=(TaskStatus.RUNNING.value, TaskStatus.RETRYING.value),
            updated_before=stalled_before,
            limit=limit,
        )
        for task in active:
            if await self._leases.has_valid_lease(
                session, task_id=task.id, now=moment
            ):
                # **还有人在持有执行权** —— 不动（规格 §7.5）。
                #
                # **用同一个参考时刻** —— 「停滞超期」与「租约仍有效」
                # 是**一次判定里的两个判据**；两个判据用两个时钟 ⇒
                # 边界上的 Task 会得到**自相矛盾**的结论。
                continue
            attempt = await self._runs.max_attempt(session, task.id)
            candidates.append(
                RecoveryCandidate(task=task, attempt=attempt, reason=RecoveryReason.NO_VALID_LEASE)
            )

        # —— 条件 B：派发丢失型 ——
        queued = await self._tasks.list_by_status(
            session,
            statuses=(TaskStatus.QUEUED.value,),
            updated_before=stalled_before,
            limit=limit,
        )
        for task in queued:
            if await self._has_live_dispatch(session, task=task):
                # **派发事件仍在途**（``PENDING`` / ``RETRYING``）—— 不动。
                continue
            attempt = await self._runs.max_attempt(session, task.id)
            candidates.append(
                RecoveryCandidate(
                    task=task,
                    attempt=attempt,
                    reason=RecoveryReason.DISPATCH_MISSING,
                )
            )

        return candidates

    async def _has_live_dispatch(self, session: AsyncSession, *, task: TaskRecord) -> bool:
        """该 Task 的派发事件是否**仍在途**。

        **取「最新一条 ``TASK_CREATED`` 事件」**（按 ``created_at`` 倒序）——
        **不按 ``idempotency_key`` 反查**：恢复链路自己会登记
        ``retry:{task_id}:{attempt}`` 的新派发事件，按键反查会命中**新**事件
        而漏判**旧**事件已终态的场景（裁决 J1）。

        **「在途」= 状态在** ``PENDING`` / ``RETRYING``。
        """
        result = await session.execute(
            select(OutboxEvent.status)
            .where(
                OutboxEvent.aggregate_id == task.id,
                OutboxEvent.event_type == OutboxEventType.TASK_CREATED.value,
            )
            .order_by(OutboxEvent.created_at.desc())
            .limit(1)
        )
        status = result.scalar_one_or_none()
        if status is None:
            # **没有派发事件** —— 派发丢了（条件 B 命中）。
            return False
        return status in (OutboxStatus.PENDING.value, OutboxStatus.RETRYING.value)

    # -- 登记恢复请求 ----------------------------------------------------------

    async def request_recovery(
        self, session: AsyncSession, *, candidate: RecoveryCandidate
    ) -> bool:
        """登记一条**恢复请求**事件（**不提交**）。

        **只登记事件、不改状态**（规格 §11.2）—— 状态推进只发生在执行侧。

        **幂等** —— 幂等键 ``recovery:{task_id}:{attempt}``；
        命中则**不重复登记**（返回 ``False``）。多个 Scheduler 实例并发判定
        同一 Task ⇒ 只有一条恢复请求（唯一索引兜底，验收 A12）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param candidate: 待恢复对象。
        :return: **新登记**返回 ``True``；幂等命中返回 ``False``。
        """
        task = candidate.task
        message = TaskRecoveryRequestedMessage(
            event_id=new_uuid7(),
            tenant_id=task.tenant_id,
            task_id=task.id,
            session_id=task.session_id,
            attempt=candidate.attempt,
        )
        idempotency_key = f"recovery:{task.id}:{candidate.attempt}"

        existing = await self._outbox.find_by_idempotency_key(
            session, tenant_id=task.tenant_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            # **幂等命中** —— 返回既有事件，不重复登记（规格 §9.5）。
            return False

        await self._outbox.append(
            session,
            event_id=message.event_id,
            tenant_id=task.tenant_id,
            aggregate_type=_AGGREGATE_TYPE,
            aggregate_id=task.id,
            event_type=OutboxEventType.TASK_RECOVERY_REQUESTED.value,
            routing_key=RECOVERY_ROUTING_KEY,
            payload=message.model_dump_json(),
            idempotency_key=idempotency_key,
            message_version=message.message_version,
        )
        return True

    async def scan_and_request(
        self,
        session: AsyncSession,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> tuple[list[RecoveryCandidate], int]:
        """扫描**并**为每个命中对象登记恢复请求。

        :return: ``(命中的待恢复对象, 新登记的恢复请求数)``。
        """
        candidates = await self.scan(session, limit=limit, now=now)
        requested = 0
        for candidate in candidates:
            await self._publish_detected(session, candidate=candidate)
            if await self.request_recovery(session, candidate=candidate):
                requested += 1
        return candidates, requested

    async def _publish_detected(
        self, session: AsyncSession, *, candidate: RecoveryCandidate
    ) -> None:
        """判定出待恢复时发一条 ``EXECUTION_PROGRESS``（规格 §6.4）。

        **为什么发** —— 恢复动作会改用户可见的 Task 状态；
        不发事件等于让用户对着一个「卡住的任务」干瞪眼
        （ADR-0044 D16「恢复动作发事件使其可观测」）。

        **失败不冒泡** —— 事件是**观测数据**，它的失败不该让扫描轮次停摆。
        """
        if self._events is None:
            return
        try:
            await self._events.publish(
                str(candidate.task.id),
                AgentEventType.EXECUTION_PROGRESS.value,
                {
                    "reason": "RECOVERY_DETECTED",
                    "message": "检测到失联任务，准备恢复",
                    "attempt": candidate.attempt,
                    "trigger": candidate.reason,
                },
            )
        except Exception:
            logger.exception(
                "恢复检测事件发布失败（已忽略）：task_id=%s", candidate.task.id
            )
