"""Outbox 消息契约（Phase 2.0b · 切片 B · EA-2B0-T01）。

**这个模块回答一个问题**：「一条『该执行这个 Task 了』的消息，
**长什么样**？」—— 它是投递器与消费端共用的**唯一形状来源**。

**为什么消息必须有契约**（ADR-0029 D2）：此前 ``outbox_event.event_type``
是**自由 Text**、``payload`` 收**裸 dict** ——「有存储没契约」。
后果有三个：拼错的字段名要到运行期才炸；消费端与投递端各写一份解析逻辑，
迟早漂移；契约演进没有抓手（改一个字段就是改协议，无处记录版本）。

**契约的三个要素**：

* **事件类型枚举** —— 取值域收敛，且**声明顺序即 DDL 书写顺序**
  （一致性守卫逐字比对，见
  :func:`enterprise_agent.infrastructure.database.orm.enum_check_sqltext`）；
* **版本字段**（``message_version``）—— 契约演进留抓手：
  消费端可据此区分「不认识的新版本」并选择拒绝，而不是按老字段硬解；
* **pydantic 模型** —— 字段类型、必填性、是否允许多余字段**一次说清**。

**``extra="forbid"``** —— 契约外的字段**直接拒绝**，不静默吞掉。
静默吞字段是消息系统里最难查的一类故障：生产者多带了一个字段，
消费者以为拿到了，其实那个值被丢在了地上。

**``frozen=True``** —— 契约对象一旦构造就是**不可变**的。
消息在队列里可能被投递器、消费端、日志与审计各读一遍；
可变对象意味着「谁改的」无从追溯。

**本模块不做的事**（规格 §16.2）：

* **不做消息注册表** —— 本切片**只有一种消息**。为「将来可能有多���」
  造一张注册表，等于提前为假想的场景付出维护成本（而且那张表永远只有一行）；
* **不关心怎么送** —— RabbitMQ 的连接、Channel、发布确认都在
  ``infrastructure/rabbitmq/``；Runtime 与组合层只经
  ``runtime/ports/messaging_port.py`` 拿能力。
"""

from __future__ import annotations

import json
import uuid
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic_core import PydanticCustomError

__all__ = [
    "OutboxEventType",
    "TaskDispatchMessage",
    "TaskRecoveryRequestedMessage",
    "parse_task_dispatch",
    "parse_task_recovery_request",
]


class OutboxEventType(StrEnum):
    """Outbox 事件类型 —— ``outbox_event.event_type`` 的取值域。

    **两种消息**（Phase 2.0d 切片 D 起）：

    * ``TASK_CREATED`` —— 「Task 被创建了，该执行了」；
    * ``TASK_RECOVERY_REQUESTED`` —— 「请来恢复这个 Task」
      （**恢复请求**，由 Scheduler 判定后登记；消费端行为与前者**完全不同**）。

    **为什么恢复请求要单列一个取值** —— 它的消费端不是「执行这个 Task」，
    而是「把这个失联 Task 重新推回队列」。两者的处理分支、幂等锚点、
    失败语义都不同；混用一个取值会让消费端「按事件内容猜意图」。

    **成员顺序即契约** —— DDL 的 ``CHECK (event_type IN (...))`` 取值清单
    由本枚举生成（:func:`enum_check_sqltext`），而一致性守卫**逐字、含顺序**
    比对 DDL 与枚举。新增成员时**追加到末尾**：插在中间会让既有库的
    CHECK 取值清单顺序与枚举漂移，守卫立刻变红。

    **与 ``runtime.agent_event.event_type`` 是两套不同的概念** ——
    那一套是**流式事件**（``MESSAGE_DELTA`` / ``TOOL_STARTED`` 等，
    属切片 C 的 Event Manager），本套是**队列消息**。两者不合并、不互相引用。
    """

    #: Task 创建 —— 触发 Agent Worker 执行。
    TASK_CREATED = "TASK_CREATED"

    #: 恢复请求 —— 「请来恢复这个 Task」（Phase 2.0d 切片 D 新增，
    #: **追加到末尾**）。
    TASK_RECOVERY_REQUESTED = "TASK_RECOVERY_REQUESTED"


class TaskDispatchMessage(BaseModel):
    """「该执行这个 Task 了」的消息体。

    字段语义：

    * ``message_version`` —— **契约版本**。当前恒为 ``1``。
      消费端遇到不认识的版本应**拒绝**而不是尽力解析。
    * ``event_id`` —— 对应 ``outbox_event.id``，即**事件的唯一标识**；
      消费端用它做**投递去重**（同一条消息被投递两次时靠它收敛）。
    * ``tenant_id`` —— **消费端不信任**这个值，只作日志与交叉校验；
      真正的租户归属以**数据库里的行为准**（CLAUDE.md §4 红线 6 的同构纪律：
      可信身份一律由服务端注入）。
    * ``task_id`` / ``session_id`` —— 指向 Runtime 里的 Task 与 Session。
    * ``attempt`` —— 第几次尝试（重试时递增；同一 Session 同一时刻
      只有一个活动 Run，见 CLAUDE.md §5.2）。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: 契约版本 —— 当前只有 ``1``。
    message_version: int = 1
    #: 事件唯一标识 —— 消费端的去重键。
    event_id: uuid.UUID
    #: 租户标识 —— **不可信**，只作日志与交叉校验。
    tenant_id: uuid.UUID
    #: 目标 Task。
    task_id: uuid.UUID
    #: 目标 Session。
    session_id: uuid.UUID
    #: 第几次尝试（重试递增）。
    attempt: int = 1


def parse_task_dispatch(payload: str) -> TaskDispatchMessage:
    """从 ``outbox_event.payload`` 的文本反序列化出消息对象。

    **不合契约即抛** —— 序列化文本缺字段、多字段、类型不对、
    版本不认识，一律抛 :class:`pydantic.ValidationError`，
    **不静默吞**。消息契约是跨进程边界的事实，
    「宽容地解析一半」等于把错误推到更远、更难定位的地方。

    **版本字段必须显式存在**（比模型本身更严）—— 模型给
    ``message_version`` 定了默认值 ``1``，那是给**Python 侧构造**用的
    便利；**跨进程**的载荷必须自带版本号，否则消费端无从判断
    「这是不是我要处理的那一版」。缺失时按 ``missing`` 报错，
    与其它字段缺失**同一种异常形态**。

    :param payload: ``model_dump_json()`` 的结果（``outbox_event.payload`` 列内容）。
    :return: 反序列化出的消息对象。
    :raises pydantic.ValidationError: 载荷不符合契约（含版本字段缺失）。
    """
    raw = _parse_payload_object(payload)

    if "message_version" not in raw:
        raise ValidationError.from_exception_data(
            TaskDispatchMessage.__name__,
            [
                {
                    "type": "missing",
                    "loc": ("message_version",),
                    "input": raw,
                }
            ],
        )

    return TaskDispatchMessage.model_validate_json(payload)


class TaskRecoveryRequestedMessage(BaseModel):
    """「请来恢复这个 Task」的消息体（Phase 2.0d 切片 D · ADR-0044 D9）。

    **与 :class:`TaskDispatchMessage` 同构** —— 字段集合完全相同，
    语义不同：

    * ``attempt`` —— **被恢复的那个 Run 的 attempt**（**不是**新 attempt）。
      消费端据此知道「要恢复的是哪一次尝试」；新 attempt 由消费端在
      执行恢复时算出（规格 §8.3）。
    * 其余字段语义与派发消息相同（``event_id`` 是去重键、
      ``tenant_id`` **不可信**、``task_id`` / ``session_id`` 指向业务对象）。

    **为什么与派发消息分开建模而不复用** —— 两者消费端行为**完全不同**：
    派发消息的消费者「执行这个 Task」，恢复请求的消费者「把这个失联 Task
    重新推回队列」。共用一个模型会让消费端「按内容猜意图」。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: 契约版本 —— 当前只有 ``1``。
    message_version: int = 1
    #: 事件唯一标识 —— 消费端的去重键。
    event_id: uuid.UUID
    #: 租户标识 —— **不可信**，只作日志与交叉校验。
    tenant_id: uuid.UUID
    #: 待恢复的 Task。
    task_id: uuid.UUID
    #: 待恢复 Task 所属的 Session。
    session_id: uuid.UUID
    #: **被恢复的那个** Run 的 attempt（不是新 attempt）。
    attempt: int = 1


def parse_task_recovery_request(payload: str) -> TaskRecoveryRequestedMessage:
    """从 ``outbox_event.payload`` 的文本反序列化出恢复请求消息对象。

    **纪律与 :func:`parse_task_dispatch` 完全同构** —— 不合契约即抛
    :class:`pydantic.ValidationError`；**版本字段必须显式存在**
    （跨进程载荷必须自带版本号）。

    :param payload: ``model_dump_json()`` 的结果。
    :return: 反序列化出的消息对象。
    :raises pydantic.ValidationError: 载荷不符合契约（含版本字段缺失）。
    """
    raw = _parse_payload_object(payload)

    if "message_version" not in raw:
        raise ValidationError.from_exception_data(
            TaskRecoveryRequestedMessage.__name__,
            [
                {
                    "type": "missing",
                    "loc": ("message_version",),
                    "input": raw,
                }
            ],
        )

    return TaskRecoveryRequestedMessage.model_validate_json(payload)


def _parse_payload_object(payload: str) -> dict[str, Any]:
    """把载荷文本解析成 JSON 对象。

    :param payload: 载荷文本。
    :return: 解析出的 JSON 对象。
    :raises pydantic.ValidationError: 载荷不是合法的 JSON 对象。
    """
    try:
        raw = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ValidationError.from_exception_data(
            TaskDispatchMessage.__name__,
            [
                {
                    "type": PydanticCustomError(
                        "json_invalid", "载荷不是合法的 JSON"
                    ),
                    "loc": (),
                    "input": payload,
                }
            ],
        ) from exc

    if not isinstance(raw, dict):
        raise ValidationError.from_exception_data(
            TaskDispatchMessage.__name__,
            [
                {
                    "type": PydanticCustomError(
                        "model_type", "载荷必须是 JSON 对象"
                    ),
                    "loc": (),
                    "input": raw,
                }
            ],
        )

    return raw
