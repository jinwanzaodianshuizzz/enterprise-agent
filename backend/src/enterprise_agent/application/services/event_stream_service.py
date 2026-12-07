"""SSE 事件流的应用层编排（Phase 2.0c · 切片 C · EA-2C0-T05 · 规格 §11）。

**这个服务做什么** —— 把「某个 Task 的执行事件」以 ``text/event-stream``
推给浏览器，并做到**断线重连不丢不重**：

.. code-block:: text

    ① 鉴权 + 可见性校验   → 不通过：404（JSON 错误信封，**不是** SSE）
    ② 订阅 Redis 频道     → 「有新事件了」的**信号**
    ③ 按 seq > last_sent 从 PG 拉 → 逐条推 SSE 帧
    ④ 空闲超过保活间隔   → 发注释帧 :keepalive
    ⑤ Task 终态事件推完  → 关闭连接

**事实来源永远是 PostgreSQL**（CLAUDE.md §4 红线 5）——
Redis 只负责「通知有新事件了」，**事件内容一律从 PG 拉**：

* 通知可能与 PG 提交存在极短时序差 ⇒ 收到通知后按**自己已推送到的
  ``last_sent``** 去拉，而不是用通知里的 ``seq``（保证**不丢**）；
* 通知可能丢 ⇒ 拉取循环另有**兜底**：靠保活间隔周期性重拉。

**为什么没有 Redis 也能用**（ADR-0042 D8）——
Redis 缺失时通知通道不存在，流退化为「按保活间隔轮询 PG」：
**失去实时性，但不失正确性**。历史事件仍可经 ``Last-Event-ID`` 补发。

**边界** —— Application 层**不写 Agent 业务逻辑**：本服务只做
校验、鉴权、编排调用与响应转换；事件表由 Runtime 侧的 Event Manager 写，
本服务**只读**。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.api.exceptions import ResourceNotFoundError
from enterprise_agent.application.iam.identity import (
    IdentityProvider,
    parse_identity_uuid,
)
from enterprise_agent.infrastructure.database.session import read_session
from enterprise_agent.runtime.channels import EventSubscription, event_channel
from enterprise_agent.runtime.event.models import AgentEventType
from enterprise_agent.runtime.event.repository import EventRecord, EventRepository
from enterprise_agent.runtime.session.manager import SessionManager
from enterprise_agent.runtime.task.repository import (
    TaskRepository,
    task_belongs_to,
)

logger = logging.getLogger(__name__)

__all__ = ["TERMINAL_EVENT_TYPES", "EventStreamService"]

#: **终态事件** —— 推完即关闭连接（规格 D6 / 裁决 J5）。
#:
#: **为什么关** —— Task 已终结，不会再有事件；连接留着只是浪费一个
#: Redis 订阅。**但历史仍可回看**（重连时从 ``seq = 0`` 或
#: ``Last-Event-ID`` 续）。
TERMINAL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        AgentEventType.TASK_COMPLETED.value,
        AgentEventType.TASK_FAILED.value,
        AgentEventType.TASK_CANCELLED.value,
    }
)

#: 单次从 PG 拉取的事件条数上限 —— 防止一次性把全量事件灌进内存。
PULL_LIMIT = 500

#: **保活帧** —— SSE 的注释帧（规格 D3 / 裁决 J3）。
#:
#: **为什么是注释帧而不是业务事件** —— 业务事件要往 17 值枚举加第 18 个值、
#: **要改 DDL CHECK**；注释帧在 SSE 规范内、浏览器自动忽略、不触发事件。
KEEPALIVE_FRAME = ":keepalive\n\n"


class _NotificationWaiter:
    """等待「有新事件了」的信号 —— **超时不算失败**。

    **为什么要单独一个类** —— ``async for`` 拉不到「等一会儿」的语义；
    而 ``asyncio.wait_for(agen.__anext__(), timeout)`` 在超时时会**取消**
    那个 ``__anext__``，异步生成器随即进入不可用状态。

    本类**保留一个挂起的 ``__anext__`` 任务**，超时只是不再等它 ——
    下一次唤醒时它仍在跑，通知不会丢。
    """

    def __init__(self, bus: EventSubscription, channel: str) -> None:
        """构造等待器（**不订阅** —— 订阅在第一次等待时才发生）。"""
        self._bus = bus
        self._channel = channel
        self._iterator: AsyncIterator[str] | None = None
        self._pending: asyncio.Task[str] | None = None

    async def wait(self, timeout: float) -> bool:
        """等待一次通知 —— 收到返回 ``True``，超时返回 ``False``。

        :param timeout: 等待上限（秒）。
        """
        if self._iterator is None:
            self._iterator = self._bus.messages(self._channel)
        if self._pending is None:
            self._pending = asyncio.ensure_future(self._iterator.__anext__())

        done, _pending = await asyncio.wait({self._pending}, timeout=timeout)
        if not done:
            # **超时** —— 挂起的 ``__anext__`` **继续跑**，通知不丢。
            return False
        try:
            self._pending.result()
        except StopAsyncIteration:
            # **订阅流结束了** —— 之后不再等通知，退化为纯轮询。
            self._pending = None
            self._iterator = None
            return False
        except Exception:
            logger.debug("事件通知订阅异常（已忽略，退化为轮询）", exc_info=True)
            self._pending = None
            return False
        self._pending = None
        return True

    async def close(self) -> None:
        """关闭等待器 —— 取消挂起的 ``__anext__``。"""
        if self._pending is not None:
            self._pending.cancel()
            await asyncio.gather(self._pending, return_exceptions=True)
            self._pending = None
        if self._iterator is not None:
            close = getattr(self._iterator, "aclose", None)
            if close is not None:
                await close()
            self._iterator = None


class EventStreamService:
    """SSE 事件流的编排。

    :param session_factory: 数据库会话工厂 —— 读路径用 ``read_session``。
    :param identity_provider: 身份提供方 —— 服务端解析身份，不信前端自报。
    :param sessions: 会话编排器（可见性校验）。
    :param tasks: Task 仓储（归属校验）。
    :param events: 事件仓储（**只读**）。
    :param bus: 通知订阅口；``None`` 时退化为**纯轮询**。
    :param keepalive_seconds: 保活间隔（秒）。
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        identity_provider: IdentityProvider,
        sessions: SessionManager,
        tasks: TaskRepository,
        events: EventRepository,
        bus: EventSubscription | None = None,
        keepalive_seconds: float = 15.0,
    ) -> None:
        """构造服务（**不建立连接**）。"""
        self._session_factory = session_factory
        self._identity_provider = identity_provider
        self._sessions = sessions
        self._tasks = tasks
        self._events = events
        self._bus = bus
        self._keepalive_seconds = keepalive_seconds

    # -- 鉴权 ------------------------------------------------------------------

    async def authorize(
        self,
        *,
        bearer_token: str | None,
        session_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> None:
        """校验「当前身份**可见**这个 Task」—— 不可见则 **404**。

        **不可见 → 404 而不是 403** —— 403 等于确认了它存在
        （与既有端点同一纪律）。

        **两道校验都要做**：
        ① 会话对当前身份的租户可见；② Task **属于该会话**且同租户。

        :param bearer_token: 请求携带的 Bearer 令牌。
        :param session_id: 路径上的会话标识。
        :param task_id: 路径上的 Task 标识。
        :raises ResourceNotFoundError: 会话或 Task 不可见（**404**）。
        """
        identity = await self._identity_provider.current_identity(bearer_token)
        tenant_id = parse_identity_uuid(identity.tenant_id, field="tenant_id")
        user_id = parse_identity_uuid(identity.user_id, field="user_id")

        async with read_session(self._session_factory) as session:
            record = await self._sessions.find_visible(
                session,
                session_id=session_id,
                tenant_id=tenant_id,
                user_id=user_id,
            )
            if record is None:
                raise ResourceNotFoundError(
                    "会话不存在", details={"session_id": str(session_id)}
                )
            task = await self._tasks.find_by_id(session, task_id)
            if task is None or not task_belongs_to(
                task, session_id=session_id, tenant_id=tenant_id
            ):
                raise ResourceNotFoundError(
                    "任务不存在", details={"task_id": str(task_id)}
                )

    # -- 事件流 ----------------------------------------------------------------

    async def stream(
        self,
        *,
        task_id: uuid.UUID,
        after_seq: int,
    ) -> AsyncIterator[str]:
        """产出该 Task 的事件流（SSE 帧文本）。

        **补发在前、实时在后** —— 先把 ``seq > after_seq`` 的历史事件
        推完，再进入「等待新事件」的循环。这样重连的客户端**不丢不重**。

        :param task_id: 目标 Task。
        :param after_seq: 游标 —— 只推 ``seq`` **严格大于**它的事件。
        """
        last_sent = after_seq
        waiter: _NotificationWaiter | None = None
        if self._bus is not None:
            waiter = _NotificationWaiter(self._bus, event_channel(str(task_id)))
        try:
            while True:
                pulled, terminal = await self._pull(task_id, last_sent)
                for record in pulled:
                    yield _format_frame(record)
                    last_sent = record.seq
                if terminal:
                    # **终态事件推完即关闭连接**（规格 D6）。
                    return

                # —— 等待新事件 ——
                if waiter is not None:
                    notified = await waiter.wait(self._keepalive_seconds)
                else:
                    await asyncio.sleep(self._keepalive_seconds)
                    notified = False
                if not notified:
                    # **只在真的空闲时**才发保活帧 —— 收到通知说明马上要推
                    # 事件了，再补一帧注释只是噪音。
                    yield KEEPALIVE_FRAME
        finally:
            if waiter is not None:
                await waiter.close()

    async def _pull(
        self,
        task_id: uuid.UUID,
        last_sent: int,
    ) -> tuple[list[EventRecord], bool]:
        """从 PG 拉取 ``seq > last_sent`` 的事件（**拉满一批就接着拉**）。

        :param task_id: 目标 Task。
        :param last_sent: 游标。
        :return: ``(事件列表, 是否遇到终态事件)``。
        """
        collected: list[EventRecord] = []
        terminal = False
        while True:
            async with read_session(self._session_factory) as session:
                batch = await self._events.list_by_task_after(
                    session,
                    task_id=task_id,
                    after_seq=last_sent,
                    limit=PULL_LIMIT,
                )
            if not batch:
                break
            for record in batch:
                collected.append(record)
                last_sent = record.seq
                if record.event_type in TERMINAL_EVENT_TYPES:
                    terminal = True
            if terminal or len(batch) < PULL_LIMIT:
                break
        return collected, terminal




def _format_frame(record: EventRecord) -> str:
    """把一条事件渲染成 SSE 帧（规格 §7.3）。

    **帧格式**::

        id: 7
        event: MESSAGE_COMPLETED
        data: {"task_id":"...","seq":7,...}

    ``id:`` 是该事件的 ``seq`` —— 浏览器重连时作为 ``Last-Event-ID`` 回传，
    Gateway 据此按 ``seq > N`` 补发（**不丢不重**的锚点）。

    :param record: 事件记录。
    :return: 帧文本（以空行结尾）。
    """
    payload = {
        "task_id": str(record.task_id),
        "run_id": None if record.run_id is None else str(record.run_id),
        "seq": record.seq,
        "event_type": record.event_type,
        "payload": record.payload,
        "created_at": _isoformat(record.created_at),
    }
    data = json.dumps(payload, ensure_ascii=False)
    return f"id: {record.seq}\nevent: {record.event_type}\ndata: {data}\n\n"


def _isoformat(value: datetime) -> str:
    """把时间渲染成 ISO 8601 字符串。"""
    return value.isoformat()
