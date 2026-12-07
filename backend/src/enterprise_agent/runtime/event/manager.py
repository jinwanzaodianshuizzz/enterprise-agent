"""Event Manager —— ``EventPort`` 的**实现**（Runtime Layer）。

（Phase 2.0c · 切片 C · EA-2C0-T02 · 规格 §8 · ADR-0042 D5 / D6 / D7）

**这个组件是什么** —— 把「一次执行中发生了什么」变成**可订阅的事件流水**：

.. code-block:: text

    publish(task_id, event_type, payload, run_id)
      ├─ 校验 event_type ∈ AgentEventType      → 不合法 ⇒ 抛（挡在写库之前）
      ├─ 反查 Task 行 ⇒ 租户 / 会话归属        → 调用方不能指定
      ├─ 开**短事务**：分配 seq → 插入 → 提交
      ├─ **提交之后**发 Redis 通知              → 失败**静默吞掉**
      └─ 返回 EventInfo

**三条纪律**（规格 §5.1）：

1. **不依赖 LangGraph** —— 只认标准的 ``AgentEvent``，不解析图框架的
   内部事件结构；
2. **不写 ``runtime.agent_event`` 以外任何表** —— 事件是流水，不是业务；
3. **通知失败不影响落库结果** —— Redis 是**加速器**不是事实来源
   （ADR-0042 D8）。

**为什么 ``seq`` 的分配权收在实现方一处** —— ``EventPort`` 的协议签名
**不暴露** ``seq``（Ports 不因本切片扩宽，ADR-0033 D1）。若由调用方传入，
两个调用方各自算序号会直接撞唯一约束。

**``seq`` 怎么分配** —— 读-改-写（读 ``max(seq) + 1``）+ **唯一约束兜底**
（ADR-0042 D6）：撞 ``(task_id, seq)`` 唯一约束就**重试**，上限 5 次。
并发压力在「同一 Session 同一时刻只有一个活动 Run、一个 Run 只有一个
Worker 持有租约」的既有约束下**实际为零**；唯一约束本身就是幂等保证。

**每条事件独立事务** —— 事件是**观测流水**不是业务事实：落库失败不应
回滚执行，也不应拖慢执行（执行是分钟级的长耗时过程，物理上不可能与
终态同事务）。

**边界** —— 本模块**零** ``harness`` import、**零** ``langgraph`` import
（Runtime 不反向依赖 Harness，``CLAUDE.md`` §3 / §5.9）。
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.database.orm import unique_constraint_name
from enterprise_agent.infrastructure.database.repository import is_unique_violation
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.runtime.channels import (
    EVENT_CHANNEL_PREFIX,
    EventNotifier,
    event_channel,
)
from enterprise_agent.runtime.errors import EventIdentifierError, EventTypeError
from enterprise_agent.runtime.event.repository import EventRecord, EventRepository
from enterprise_agent.runtime.event.types import AgentEventType
from enterprise_agent.runtime.ports.event_port import EventInfo
from enterprise_agent.runtime.task.repository import TaskRepository
from enterprise_agent.shared.exceptions import ResourceNotFoundError

logger = logging.getLogger(__name__)

__all__ = [
    "EVENT_CHANNEL_PREFIX",
    "EventManager",
    "EventNotifier",
    "event_channel",
]

#: ``EventNotifier`` 从 :mod:`enterprise_agent.runtime.channels` 再导出 ——
#: 既有调用方（``from ...manager import EventNotifier``）零改动。

#: ``(task_id, seq)`` 的唯一约束名 —— 撞它才算「序号撞了」。
#:
#: **由 ORM 的命名函数拼出**，不写死字符串（与 TaskManager /
#: CheckpointCoordinator 同一手法）。
_UNIQUE_CONSTRAINT_NAME = unique_constraint_name("agent_event", "task_id", "seq")

#: ``seq`` 分配的重试上限（规格 D10）—— 超限抛内部错误，不无限循环。
SEQ_RETRY_LIMIT = 5

#: 单条事件 ``payload`` 的**字节上限**（规格 D8）—— 64 KB。
#:
#: **超限截断并记 warning，不抛错** —— 观测数据不该让业务失败。
#: ``MESSAGE_COMPLETED.content`` 是完整答案，通常远小于此。
PAYLOAD_MAX_BYTES = 64 * 1024

#: 截断时写进字符串末尾的标记。
_TRUNCATION_MARKER = "…（已截断）"


@dataclass(frozen=True)
class _Ownership:
    """事件归属信息（租户 / 会话）—— 两者都**由 Task 行反查**。"""

    tenant_id: uuid.UUID
    session_id: uuid.UUID


class EventManager:
    """``EventPort`` 的实现 —— 事件落库 + ``seq`` 分配 + Redis 通知。

    :param session_factory: 数据库会话工厂 —— ``publish`` 自开短事务。
    :param events: 事件仓储；``None`` 时自建。
    :param tasks: Task 仓储；``None`` 时自建。
    :param notifier: 通知出口；``None`` 时**整个通知逻辑跳过**
        （Redis 未装配时的降级形态 —— 事件仍落 PG）。
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        events: EventRepository | None = None,
        tasks: TaskRepository | None = None,
        notifier: EventNotifier | None = None,
    ) -> None:
        """构造管理器（**不建立连接** —— 仓储本身无状态）。"""
        self._session_factory = session_factory
        self._events = events if events is not None else EventRepository()
        self._tasks = tasks if tasks is not None else TaskRepository()
        self._notifier = notifier

    async def publish(
        self,
        task_id: str,
        event_type: str,
        payload: dict[str, Any] | None,
        run_id: str | None = None,
    ) -> EventInfo:
        """发布一条执行事件。

        **协议签名不变**（``EventPort``）—— ``seq`` **不由调用方传入**，
        序号分配权收在实现方一处（ADR-0033 D1）。

        :param task_id: 任务标识。
        :param event_type: 事件类型 —— 必须 ∈ ``AgentEventType``。
        :param payload: 事件载荷；可空。超限时**截断并记 warning**。
        :param run_id: 执行尝试标识；可空。
        :return: 发布后的事件视图。
        :raises EventTypeError: ``event_type`` 不在合法取值域内
            （**挡在写库之前** —— 表里不留痕）。
        :raises EventIdentifierError: ``task_id`` / ``run_id`` 不是合法标识符。
        :raises ResourceNotFoundError: ``task_id`` 对应的 Task 不存在。
        :raises RuntimeError: ``seq`` 分配连续撞唯一约束超过重试上限。
        """
        resolved_type = _validate_event_type(event_type)
        bounded_payload = _bound_payload_size(payload)

        task_uuid = _parse_identifier(task_id, "task_id")
        run_uuid = _parse_identifier(run_id, "run_id") if run_id is not None else None

        ownership = await self._resolve_ownership(task_uuid)

        record = await self._persist(
            task_uuid=task_uuid,
            run_uuid=run_uuid,
            event_type=resolved_type,
            payload=bounded_payload,
            tenant_id=ownership.tenant_id,
            session_id=ownership.session_id,
        )

        # —— **提交之后**才通知（ADR-0042 D6）——
        # 顺序不可颠倒：Gateway 收到通知去查 PG 时，事件必须已经可查。
        await self._notify(task_id=task_id, seq=record.seq)

        return EventInfo(
            id=str(record.id),
            task_id=task_id,
            run_id=run_id,
            seq=record.seq,
            event_type=resolved_type.value,
            created_at=record.created_at,
        )

    # -- 内部步骤 ----------------------------------------------------------------

    async def _resolve_ownership(self, task_uuid: uuid.UUID) -> _Ownership:
        """按 ``task_id`` 反查租户与会话 —— **调用方不能指定**。

        **为什么必须反查** —— ``runtime.agent_event`` 的 ``tenant_id`` 与
        ``session_id`` 都是 ``NOT NULL`` 的外键；若由调用方传入，
        填错即跨租户写入。租户归属被**钉死在数据本身**
        （与 ``CheckpointCoordinator`` 同一手法）。

        :param task_uuid: Task 标识。
        :return: 归属信息。
        :raises ResourceNotFoundError: Task 不存在。
        """
        async with read_session(self._session_factory) as session:
            task = await self._tasks.find_by_id(session, task_uuid)
        if task is None:
            raise ResourceNotFoundError(
                "任务不存在", details={"task_id": str(task_uuid)}
            )
        return _Ownership(tenant_id=task.tenant_id, session_id=task.session_id)

    async def _persist(
        self,
        *,
        task_uuid: uuid.UUID,
        run_uuid: uuid.UUID | None,
        event_type: AgentEventType,
        payload: dict[str, Any] | None,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
    ) -> EventRecord:
        """开短事务分配 ``seq`` 并插入事件（**撞唯一约束则重试**）。

        **每次尝试都是独立事务** —— 撞唯一约束后 PostgreSQL 会把整个
        事务置为 failed；与其在同一个事务里回滚到 SAVEPOINT 再重算，
        不如**换一个事务重来**（读-改-写的语义要求重新读 ``max(seq)``）。

        :param task_uuid: Task 标识。
        :param run_uuid: Run 标识；可空。
        :param event_type: 已校验的事件类型。
        :param payload: 已限长的载荷。
        :param tenant_id: 租户标识（由 Task 行反查）。
        :param session_id: 会话标识（由 Task 行反查）。
        :return: 落库后的事件记录。
        :raises RuntimeError: 连续撞唯一约束超过重试上限。
        """
        for _ in range(SEQ_RETRY_LIMIT):
            try:
                async with transaction(self._session_factory) as session:
                    seq = await self._events.next_seq(session, task_uuid)
                    return await self._events.append(
                        session,
                        tenant_id=tenant_id,
                        session_id=session_id,
                        task_id=task_uuid,
                        seq=seq,
                        event_type=event_type.value,
                        payload=payload,
                        run_id=run_uuid,
                    )
            except IntegrityError as exc:
                if not is_unique_violation(exc, _UNIQUE_CONSTRAINT_NAME):
                    # 撞的是**别的**完整性故障（外键违规等）—— 原样抛出，
                    # 翻译它会掩盖真实故障。
                    raise
                # 序号撞了 —— 重新读一次 ``max(seq)`` 再来。
                logger.info("事件序号撞唯一约束，重试分配：task_id=%s", task_uuid)

        raise RuntimeError(
            f"事件序号分配连续 {SEQ_RETRY_LIMIT} 次撞唯一约束 —— 放弃发布"
        )

    async def _notify(self, *, task_id: str, seq: int) -> None:
        """发 Redis 通知 —— **失败静默吞掉**（记 debug 日志）。

        **为什么不让通知失败冒泡** —— Redis 是**加速器**不是事实来源
        （基线 §13.4 / ADR-0042 D8）：事件已经落 PG，SSE 仍能经
        ``Last-Event-ID`` 补发。让通知失败把整个执行拖垮是本末倒置。

        :param task_id: 任务标识。
        :param seq: 本次事件的序号。
        """
        if self._notifier is None:
            # **Redis 未装配** —— 通知逻辑整体跳过，不报错。
            return
        body = json.dumps({"task_id": task_id, "seq": seq}, ensure_ascii=False)
        try:
            await self._notifier.publish(event_channel(task_id), body)
        except Exception:
            logger.debug(
                "事件通知失败（已忽略，事件已落库）：task_id=%s seq=%s",
                task_id,
                seq,
                exc_info=True,
            )


def _validate_event_type(event_type: str) -> AgentEventType:
    """校验事件类型 —— **非法则抛**（挡在写库之前）。

    **为什么在实现方校验** —— ``EventPort`` 的 ``event_type`` 是 ``str``
    （取值域由别处保证，见 ports 层 docstring）；DDL 的 CHECK 约束会挡住
    非法值，但那是**写库时**才报 —— 会在事务里留下一个失败。
    **在写库之前挡住**是本切片的验收项（A2）。

    :param event_type: 事件类型。
    :return: 合法的事件类型枚举成员。
    :raises EventTypeError: 取值不在合法域内。
    """
    try:
        return AgentEventType(event_type)
    except ValueError as exc:
        raise EventTypeError(event_type=event_type) from exc


def _parse_identifier(value: str, field: str) -> uuid.UUID:
    """把字符串标识解析为 UUID。

    :param value: 标识字符串。
    :param field: 字段名 —— 出现在诊断信息里。
    :return: 解析出的 UUID.
    :raises EventIdentifierError: 标识不是合法 UUID。
    """
    try:
        return uuid.UUID(value)
    except (AttributeError, TypeError, ValueError) as exc:
        raise EventIdentifierError(field=field, value=value) from exc


def _bound_payload_size(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """限制 ``payload`` 的字节大小 —— 超限**截断并记 warning**。

    **截断策略** —— 优先砍**最长的字符串值**（逐轮砍半），
    保住 payload 的**结构**；实在砍不动（全是数值 / 空串）时，
    整体替换成一个「已截断」的标记载荷。

    **为什么不抛错** —— 事件是观测数据，payload 超长不该让业务失败
    （规格 D8）。

    :param payload: 原始载荷；可空。
    :return: 限长后的载荷。
    """
    if payload is None:
        return None
    original_size = _payload_bytes(payload)
    if original_size <= PAYLOAD_MAX_BYTES:
        return payload

    logger.warning(
        "事件载荷超过 %s 字节上限，截断后发布：原大小=%s",
        PAYLOAD_MAX_BYTES,
        original_size,
    )

    bounded = dict(payload)
    while _payload_bytes(bounded) > PAYLOAD_MAX_BYTES:
        longest = _longest_string_value(bounded)
        if longest is None:
            # **没有可砍的字符串** —— 整体替换为标记载荷。
            return {
                "truncated": True,
                "reason": "payload_too_large",
                "original_bytes": original_size,
            }
        key, text = longest
        bounded[key] = text[: len(text) // 2] + _TRUNCATION_MARKER
    return bounded


def _payload_bytes(payload: dict[str, Any]) -> int:
    """取载荷的 JSON 字节数。"""
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _longest_string_value(payload: dict[str, Any]) -> tuple[str, str] | None:
    """找出载荷里**最长的字符串值**（顶层）；没有则返回 ``None``。"""
    longest_key: str | None = None
    longest_text = ""
    for key, value in payload.items():
        if isinstance(value, str) and len(value) > len(longest_text):
            longest_key, longest_text = key, value
    if longest_key is None:
        return None
    return longest_key, longest_text
