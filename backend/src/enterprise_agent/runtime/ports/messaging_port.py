"""消息队列的跨层窄接口（``MessagePort``）。

（Phase 2.0b · 切片 B · EA-2B0-T03 · 规格 §11.2）

**定位** —— Runtime 与 RabbitMQ 之间的**唯一通道**。Runtime 内部模块
（投递器）与组合层（Agent Worker）都只经这里拿「发布 / 消费」的能力，
**不得**直接 import ``aio_pika``。

**为什么要有这条窄接口**（架构守卫规则五「SDK 归属唯一」）：
``aio_pika`` 的合法归属路径被钉死在 ``infrastructure/rabbitmq/``。
没有这条端口，Runtime 与 ``apps/`` 就得各自 import 那个 SDK ——
SDK 的类型（``IncomingMessage`` / ``AbstractChannel``）会顺着调用链
渗进 Runtime 的签名里，边界当场失效。

**能力集恰为两种**（规格 §11.2、票面 T03）—— 本切片只有一种消息，
不引入消息注册表、不引入路由抽象基类（规格 §16.2）。

**不传租户 / 身份** —— 端口的方法签名里**没有** ``tenant_id`` /
``user_id``。消息里的标识符**不可信**：RabbitMQ 只是投递通道，
不是权限来源（CLAUDE.md §4 红线 9 的同构纪律）。消费端一律
**从数据库反查**租户归属（切片 A §11.3.1 的同一纪律）。

**DTO 用本模块自己的** —— ``ReceivedMessage`` 不携带任何基础设施类型：
``aio_pika`` 的 ``IncomingMessage`` 不得出现在跨层契约里
（CLAUDE.md §3 跨层不泄漏实现细节）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

__all__ = ["MessageHandler", "MessagePort", "ReceivedMessage"]


@dataclass(frozen=True)
class ReceivedMessage:
    """一条**已收到**的队列消息的跨层视图（**不可变**）。

    **字段集恰为票面 T03 规定的四个** —— 多一个字段就多一份
    「将来也许用得上」的负担，少一个字段就与已确认的票面冲突。

    :param body: 消息体文本 —— 契约的序列化结果
        （``TaskDispatchMessage.model_dump_json()``）。
    :param routing_key: 路由键 —— 投递方写死的路由路径
        （如 ``task.created``）。
    :param delivery_tag: 投递标签 —— Broker 为**本次投递**分配的序号。
        **仅供日志与排障**：确认（ACK）与拒绝（NACK）由**适配器**持有，
        不经本 DTO 转交（见 :class:`MessagePort` 的 ``consume`` 语义）。
    :param redelivered: 该消息是否**被重新投递**（此前投递未确认）。
    """

    body: str
    routing_key: str
    delivery_tag: int
    redelivered: bool


#: 消息处理回调 —— 接收一条 :class:`ReceivedMessage`，返回后即完成处理。
#:
#: **必须是可等待对象** —— 处理逻辑包含数据库写入与 Agent 执行，
#: 都是异步的；同步回调会让适配器无法在处理完成前确认消息。
MessageHandler = Callable[[ReceivedMessage], Awaitable[None]]


class MessagePort(Protocol):
    """消息队列的窄接口 —— **发布**与**消费**两种能力。

    **方法集恰为两种**（票面 T03「不多不少」）：``publish`` 与 ``consume``。
    不加 ``declare_*``（拓扑由 Worker 声明，投递器只 publish，规格 §11.1），
    不加 ``ack`` / ``nack``（确认语义由适配器独占，见下）。
    """

    async def publish(
        self,
        routing_key: str,
        body: str,
        *,
        message_type: str,
    ) -> None:
        """发布一条消息。

        **不传交换机名** —— 交换机属于**拓扑**，由适配器从进程配置取。
        端口只表达「把这条消息按这个路由键发出去」的意图。

        :param routing_key: 路由键。
        :param body: 消息体文本。
        :param message_type: 消息类型标识 —— 契约的类型名
            （当前只有 ``TASK_CREATED``），供 Broker 侧按类型路由 / 排障。
        """
        ...

    def consume(
        self,
        queue: str,
        *,
        handler: MessageHandler,
    ) -> AsyncIterator[ReceivedMessage]:
        """消费一个队列 —— **回调处理 + 迭代器观察**。

        **语义（适配器实现必须遵守）**：

        1. 收到一条消息 → 构造 :class:`ReceivedMessage`；
        2. **``await handler(message)``** —— 处理入口在**回调**里；
        3. 处理正常返回 → **确认（ACK）**；处理抛异常 → **拒绝（NACK）**
           且**不重新入队**（消息进死信队列）；
        4. 处理结束后，该消息**从返回的迭代器里 yield 出去**。

        **为什么处理与观察分成两个出口** —— 处理逻辑（解析契约 → 执行 Agent
        → 回写状态）必须与「消息是否已被确认」**绑定在一起**：
        确认一旦早于处理完成，进程崩溃就会**丢消息**（消息已被 Broker
        视为消费完成，却没干完活）。而迭代器给出的是**同一条消息的观察视图**
        —— 调用方可以用它记指标 / 写日志，但**处理责任始终在 ``handler``**。

        **迭代器同时是消费的生命周期句柄** —— 调用方 ``async for`` 迭代即
        驱动消费；迭代被取消或提前结束 → 底层消费者被取消。

        **确认与拒绝由适配器独占** —— 端口**不暴露** ``ack`` / ``nack`` 方法：
        确认语义一旦交给调用方，「处理完了没有」就变成调用方的自觉，
        而那正是最容易出错的一环（处理中途崩溃 → 消息被确认 → 活没干完）。

        :param queue: 队列名。
        :param handler: 消息处理回调。
        :return: 已处理消息的异步迭代器。
        """
        ...
