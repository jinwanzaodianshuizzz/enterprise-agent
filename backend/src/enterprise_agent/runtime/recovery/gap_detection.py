"""缺口检测 —— 「任务成功但用户拿不到答案」（Phase 2.0d · ADR-0044 D11）。

**这个模块解决什么** —— 检出「Task 终态 ``SUCCEEDED`` 但名下**没有**
``assistant`` 消息」这一情形，发一条 ``ERROR`` 事件 + 结构化日志，
**让缺口可见**。

**只检测 + 告警**，**不补消息**、**不重跑**（ADR-0044 D11）：

* **不补消息** —— 原答案**不在任何持久化位置**：落库失败时发出的
  ``ERROR`` 事件 payload 只有 ``{code, category, message}``，
  ``MESSAGE_COMPLETED`` 在落库失败时**不发** ⇒ 答案只存在于进程内存。
  造一条假的 assistant 消息只会**污染对话历史**。
* **不重跑** —— 重跑会**重放工具调用** ⇒ 外部业务副作用可能重复
  （违反「重试策略必须考虑工具幂等性」），且超出切片范围。

**这不是补偿，是可见性** —— 切片 E D20 写的是「缺口留给切片 D 的恢复扫描
**补齐**」；事实是**不可补齐**，只能**可见**。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.event.types import AgentEventType
from enterprise_agent.runtime.message.repository import MessageRepository
from enterprise_agent.runtime.ports.event_port import EventPort
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRecord, TaskRepository

logger = logging.getLogger(__name__)

__all__ = ["GapDetectionResult", "GapDetector"]

#: 缺口告警的**最小停滞时长**（秒）—— 只告警「已经定型」的缺口。
#:
#: **为什么要有这个门槛** —— Task 刚 ``SUCCEEDED`` 时，assistant 消息的
#: 落库可能**还在途**（Worker 回写与状态推进不是同一条 SQL）；
#: 不设门槛会把正常的「先推进状态、后落消息」误报成缺口。
#:
#: **取值取租约时长**（``EA_WORKER_LEASE_TTL_SECONDS``）——
#: 与失联判定**同一口径**（不另立第二个时间标准）。
DEFAULT_MIN_STALLED_SECONDS = 60.0


@dataclass(frozen=True)
class GapDetectionResult:
    """一轮缺口检测的结果。

    :param gaps: 检出的缺口（Task 标识集合）。
    :param alerted: 本轮**实际发出告警**的条数（已告警过的**不重复**）。
    """

    gaps: tuple[uuid.UUID, ...]
    alerted: int


class GapDetector:
    """缺口检测器。

    **依赖注入**：仓储与事件出口外部注入（默认自建仓储，
    事件出口可为空 —— 没有事件出口时只记日志）。

    :param tasks: Task 仓储。
    :param messages: 消息仓储。
    :param events: 事件出口（``EventPort``）—— 可为空。
    :param min_stalled_seconds: 告警的最小停滞时长（秒）。
    """

    def __init__(
        self,
        *,
        tasks: TaskRepository | None = None,
        messages: MessageRepository | None = None,
        events: EventPort | None = None,
        min_stalled_seconds: float = DEFAULT_MIN_STALLED_SECONDS,
    ) -> None:
        """构造检测器（**不建立连接**）。"""
        if min_stalled_seconds < 0:
            raise ValueError("min_stalled_seconds 不得为负")

        self._tasks = tasks if tasks is not None else TaskRepository()
        self._messages = messages if messages is not None else MessageRepository()
        self._events = events
        self._min_stalled_seconds = min_stalled_seconds
        #: 已告警过的 Task —— **不重复刷屏**。
        self._alerted: set[uuid.UUID] = set()

    async def detect(
        self,
        session: AsyncSession,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> GapDetectionResult:
        """检测「成功但无 assistant 消息」的 Task。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param limit: 本批最多检测多少条 Task。
        :param now: 检测基准时刻；``None`` 时取当前时刻。
        :return: 本轮结果。
        """
        moment = now if now is not None else datetime.now(UTC)
        stalled_before = moment - timedelta(seconds=self._min_stalled_seconds)

        candidates = await self._tasks.list_by_status(
            session,
            statuses=(TaskStatus.SUCCEEDED.value,),
            updated_before=stalled_before,
            limit=limit,
        )

        gaps: list[uuid.UUID] = []
        alerted = 0
        for task in candidates:
            if await self._messages.has_assistant_for_task(session, task_id=task.id):
                # **有 assistant 消息** —— 不是缺口。
                continue
            gaps.append(task.id)
            if task.id in self._alerted:
                # **已告警过** —— 不重复刷屏（同一 Task 不重复发事件）。
                continue
            self._alerted.add(task.id)
            alerted += 1
            await self._alert(session, task=task)

        return GapDetectionResult(gaps=tuple(gaps), alerted=alerted)

    async def _alert(self, session: AsyncSession, *, task: TaskRecord) -> None:
        """发一条 ``ERROR`` 事件 + 结构化日志。

        **事件类型复用既有 ``ERROR``** —— 不新增枚举成员、不改 DDL CHECK。
        """
        logger.error(
            "任务成功但无助手消息（缺口）：task_id=%s tenant_id=%s session_id=%s",
            task.id,
            task.tenant_id,
            task.session_id,
        )
        if self._events is None:
            return
        try:
            await self._events.publish(
                str(task.id),
                AgentEventType.ERROR.value,
                {
                    "code": "INTERNAL_ERROR",
                    "category": "MISSING_ASSISTANT_MESSAGE",
                    "message": "任务成功但没有助手消息 —— 用户拿不到答案",
                    "task_id": str(task.id),
                },
            )
        except Exception:
            # **告警失败不冒泡** —— 观测数据的失败不该让检测循环停摆。
            logger.exception("缺口告警事件发送失败（已忽略）：task_id=%s", task.id)
