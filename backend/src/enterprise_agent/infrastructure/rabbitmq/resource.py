"""RabbitMQ 资源与 Channel 作用域（Infrastructure Layer）。

（Phase 2.0b · 切片 B · EA-2B0-T02）

**与 ``RedisResource`` 完全同构**：连接的生命周期挂在进程的 lifespan 上
—— 进程启动时建连接，进程退出时释放。放进业务模块里「谁用谁建」
会造成连接泄漏或重复建连。

**与 Redis 的三处有意的差别**（契约见
:mod:`enterprise_agent.infrastructure.future_contracts`）：

1. **不是惰性连接** —— RabbitMQ 契约登记 ``lazy_connect=False``：
   订阅型资源必须**先连通才能开始工作**；否则「连不上」会被推迟到
   第一条消息才暴露，而那正是最不该暴露的时刻；
2. **Channel 不进程级共享** —— Channel 不是并发安全的，跨协程共享是
   常见事故源。使用方在自己的作用域内开 Channel、退出即关；
3. **释放顺序：先 Channel 后连接** —— 顺序反了会丢消息
   （连接先断，Channel 上的未确认消息随之蒸发）。

**``aio_pika`` 的类型不外泄** —— 本包对外暴露的是
:class:`RabbitMQChannel` 这个**自有句柄**，它的方法签名里没有任何
``aio_pika`` 类型。规则五（SDK 归属唯一）把 ``aio_pika`` 的合法归属
钉死在 ``infrastructure/rabbitmq/``，本模块是那个边界的内侧实现。

**未启用时不产生任何 RabbitMQ 对象**：未配置 ``EA_RABBITMQ_URL`` 时
``start()`` 直接返回 —— 不建连接、不报错。API 进程因此不需要
RabbitMQ 即可启动（真正需要它的是 Worker 进程）。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aio_pika import DeliveryMode, ExchangeType, Message
from aio_pika.abc import (
    AbstractIncomingMessage,
    AbstractRobustChannel,
    AbstractRobustConnection,
)

from enterprise_agent.infrastructure.lifecycle import ManagedResource, ResourceState
from enterprise_agent.infrastructure.rabbitmq.client import (
    connect_rabbitmq,
    parse_rabbitmq_url,
)
from enterprise_agent.infrastructure.redaction import redact_connection_url

if TYPE_CHECKING:
    from enterprise_agent.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

__all__ = [
    "EnvelopeHandler",
    "IncomingEnvelope",
    "RabbitMQChannel",
    "RabbitMQResource",
]


@dataclass(frozen=True)
class IncomingEnvelope:
    """一条**已收到**的队列消息的**中立视图**（不含任何 ``aio_pika`` 类型）。

    **为什么要这一层** —— ``aio_pika`` 的 ``IncomingMessage`` 是个**绑定在
    通道上的活对象**：它携带确认状态、锁与通道引用。让它跨出
    ``infrastructure/rabbitmq/`` 就等于把 SDK 的生命周期语义一并带出去 ——
    规则五（SDK 归属唯一）当场失效。

    **确认与拒绝由持有者决定** —— ``acknowledge`` / ``reject`` 是**回调**，
    不是方法：谁拿到这条消息，谁就决定**什么时候**确认它。确认时机是
    **业务语义**（活干完了才确认），不是 SDK 的语义。

    **拒绝不重新入队**（``reject`` → NACK ``requeue=False``）—— 重新入队
    会让一条**毒消息**（契约不合、Task 不存在）无限循环占用消费者。
    去处是**死信队列**。

    :param body: 消息体文本。
    :param routing_key: 路由键。
    :param delivery_tag: 投递标签 —— Broker 为本次投递分配的序号。
    :param redelivered: 该消息是否**被重新投递**（此前投递未确认）。
    :param acknowledge: 确认（ACK）该消息的异步操作；**幂等** ——
        已确认过再调用是空操作。
    :param reject: 拒绝（NACK，**不重新入队**）该消息的异步操作；**幂等**。
    """

    body: str
    routing_key: str
    delivery_tag: int
    redelivered: bool
    acknowledge: Callable[[], Awaitable[None]]
    reject: Callable[[], Awaitable[None]]


#: 信封处理回调 —— 接收一条 :class:`IncomingEnvelope`。
#:
#: **必须是可等待对象** —— 处理逻辑包含数据库写入与 Agent 执行。
EnvelopeHandler = Callable[[IncomingEnvelope], Awaitable[None]]


class RabbitMQChannel:
    """作用域内的 Channel 句柄 —— **对外不含任何 ``aio_pika`` 类型**。

    **它不是 aio-pika 客户端的包装类**：它把「发布 / 声明 / 消费」
    这几件事收进自己的方法里，调用方拿到的是**意图**而不是
    ``aio_pika`` 的对象图。

    **发布必须开 publisher confirm**（契约硬要求）：没有确认，
    「已发布」这个标记就不可信 —— 消息可能根本没出去，
    而 Outbox 已经把它标成了 ``PUBLISHED``（丢消息且不可察觉）。

    **发布用 ``mandatory=True`` + ``on_return_raises=True``**：
    消息**无法路由**（交换机上没有匹配的绑定）时抛错，而不是静默丢弃。
    静默丢弃是最坏的一种失败 —— Outbox 会诚实地记下「已发布」，
    而消息根本不存在。

    :param channel: 底层通道（**只在本包内流转**）。
    :param publish_timeout: 单次发布的超时（秒）。
    """

    def __init__(self, channel: AbstractRobustChannel, *, publish_timeout: float) -> None:
        """构造句柄。

        :param channel: 底层通道。
        :param publish_timeout: 单次发布的超时（秒）。
        """
        self._channel = channel
        self._publish_timeout = publish_timeout

    @property
    def closed(self) -> bool:
        """通道是否已关闭 —— **内存态查询，不触发远端 IO**。"""
        return bool(self._channel.is_closed)

    async def declare_exchange(
        self,
        name: str,
        *,
        exchange_type: ExchangeType = ExchangeType.TOPIC,
        durable: bool = True,
    ) -> None:
        """声明交换机（**幂等** —— 重复声明不报错）。

        :param name: 交换机名。
        :param exchange_type: 交换机类型。
        :param durable: 是否持久化（Broker 重启后仍在）。
        """
        await self._channel.declare_exchange(
            name, type=exchange_type, durable=durable
        )

    async def declare_queue(
        self,
        name: str,
        *,
        durable: bool = True,
        dead_letter_exchange: str | None = None,
        dead_letter_routing_key: str | None = None,
    ) -> None:
        """声明队列（**幂等** —— 重复声明不报错）。

        :param name: 队列名。
        :param durable: 是否持久化。
        :param dead_letter_exchange: 死信交换机名；``None`` 表示不设死信。
        :param dead_letter_routing_key: 死信路由键。
        """
        args: dict[str, Any] | None = None
        if dead_letter_exchange is not None:
            args = {"x-dead-letter-exchange": dead_letter_exchange}
            if dead_letter_routing_key is not None:
                args["x-dead-letter-routing-key"] = dead_letter_routing_key
        await self._channel.declare_queue(name, durable=durable, arguments=args)

    async def bind(self, *, queue: str, exchange: str, routing_key: str) -> None:
        """把队列绑定到交换机。

        :param queue: 队列名。
        :param exchange: 交换机名。
        :param routing_key: 路由键。
        """
        queue_obj = await self._channel.get_queue(queue, ensure=True)
        await queue_obj.bind(exchange, routing_key=routing_key)

    async def set_prefetch(self, prefetch: int) -> None:
        """设置预取数 —— **公平分发**的关键。

        :param prefetch: 预取条数。
        """
        await self._channel.set_qos(prefetch_count=prefetch)

    async def publish(
        self,
        *,
        exchange: str,
        routing_key: str,
        body: str,
        message_type: str,
        headers: dict[str, Any] | None = None,
    ) -> None:
        """发布一条消息（**开确认** + **超时** + **必须可路由**）。

        :param exchange: 目标交换机名。
        :param routing_key: 路由键。
        :param body: 消息体（文本）。
        :param message_type: 消息类型（契约标识）。
        :param headers: 消息头。
        :raises aio_pika.exceptions.DeliveryError: Broker 拒绝或消息无法路由。
        """
        message = Message(
            body=body.encode("utf-8"),
            delivery_mode=DeliveryMode.PERSISTENT,
            content_type="application/json",
            type=message_type,
            headers=headers,
        )
        exchange_obj = await self._channel.get_exchange(exchange, ensure=False)
        await exchange_obj.publish(
            message,
            routing_key=routing_key,
            mandatory=True,
            timeout=self._publish_timeout,
        )

    async def consume(self, queue: str, *, handler: Any) -> str:
        """在队列上注册一个消费者（**后台运行**，直到连接中断或被取消）。

        **返回消费者标签** —— 取消消费要用它
        （:meth:`cancel_consumer`）。

        :param queue: 队列名。
        :param handler: 消息处理协程（接收一条 ``IncomingMessage``）。
        :return: 消费者标签。
        """
        queue_obj = await self._channel.get_queue(queue, ensure=True)
        return await queue_obj.consume(handler)

    async def consume_envelopes(self, queue: str, *, handler: EnvelopeHandler) -> str:
        """在队列上注册一个消费者，**以中立信封**的形式交给处理方。

        **与 :meth:`consume` 的差别** —— 后者把 ``aio_pika`` 的
        ``IncomingMessage`` 直接交给回调，SDK 类型就此越出了本包的边界；
        前者先把它**翻译**成 :class:`IncomingEnvelope`（不含任何
        ``aio_pika`` 类型），确认与拒绝以**回调**的形式交给持有者。

        **确认语义由处理方决定** —— 本方法**不代为确认**：信封里的
        ``acknowledge`` / ``reject`` 何时被调用，是**业务语义**
        （活干完了才确认）。这条边界让「处理完成」与「消息被确认」
        **必然同时发生**（CLAUDE.md §4.13 的幂等纪律）。

        :param queue: 队列名。
        :param handler: 信封处理协程。
        :return: 消费者标签（取消消费要用它）。
        """
        queue_obj = await self._channel.get_queue(queue, ensure=True)

        async def _on_delivery(incoming: AbstractIncomingMessage) -> None:
            await handler(_build_envelope(incoming))

        return await queue_obj.consume(_on_delivery)

    async def cancel_consumer(self, queue: str, consumer_tag: str) -> None:
        """取消一个消费者。

        :param queue: 队列名。
        :param consumer_tag: :meth:`consume` 返回的消费者标签。
        """
        queue_obj = await self._channel.get_queue(queue, ensure=True)
        await queue_obj.cancel(consumer_tag)

    async def delete_queue(self, name: str) -> None:
        """删除队列 —— **不存在也算成功**（幂等）。

        **给测试与运维用** —— 队列用完即删，不留残骸；
        「不存在」不报错，因为清理动作必须**可重复执行**。

        :param name: 队列名。
        """
        queue_obj = await self._channel.get_queue(name, ensure=False)
        await queue_obj.delete(if_unused=False, if_empty=False)

    async def delete_exchange(self, name: str) -> None:
        """删除交换机 —— **不存在也算成功**（幂等）。

        :param name: 交换机名。
        """
        exchange_obj = await self._channel.get_exchange(name, ensure=False)
        await exchange_obj.delete(if_unused=False)

    async def queue_message_count(self, name: str) -> int:
        """取队列当前的**消息数**（未消费 + 未确认）—— 诊断与断言用。

        **「消费了」与「确认了」是两件事** —— 队列深度归零只说明消息被
        取走了；确认与否要看它**有没有回到队列**（未确认的消息在连接
        断开后会被重新投递）。因此这条方法主要用于**死信队列**的断言：
        消息进了死信 = 被拒绝了。

        :param name: 队列名。
        :return: 队列中的消息数。
        """
        queue_obj = await self._channel.get_queue(name, ensure=True)
        result = await queue_obj.declare()
        return result.message_count or 0

    async def passive_declare_queue(self, name: str) -> None:
        """对队列做一次 **passive 声明** —— 只问「在不在」，**不创建**。

        用于健康检查：**不新建连接**，只在既有连接上开一个通道。

        :param name: 队列名。
        :raises aio_pika.exceptions.ChannelNotFoundEntity: 队列不存在。
        """
        await self._channel.declare_queue(name, passive=True)

    async def close(self) -> None:
        """关闭通道 —— **幂等**。"""
        if not self._channel.is_closed:
            await self._channel.close()


class RabbitMQResource(ManagedResource):
    """RabbitMQ 连接资源（**进程级连接**）。

    * ``start()`` —— 建立**鲁棒连接**（断线自动重连）。
      未配置 ``EA_RABBITMQ_URL`` 时保持「未启用」，**不报错**。
      **幂等** —— 已建立连接时直接返回。
    * ``stop()`` —— **先关本资源登记的 Channel，再关连接**；必须幂等。

    **为什么用鲁棒连接**：Broker 重启是常态（发布 / 升级）。
    普通连接在断线后不会自己恢复 —— 消费者会静默地不再收消息，
    而生产端仍以为自己在正常投递。
    """

    def __init__(self, settings: Settings) -> None:
        """构造资源。

        :param settings: 进程配置。
        """
        self._settings = settings
        self._connection: AbstractRobustConnection | None = None
        #: 本资源登记的、**尚未关闭**的 Channel 句柄 —— 释放时按登记
        #: 顺序的**逆序**关闭（后开的先关，与栈语义一致）。
        self._channels: list[RabbitMQChannel] = []
        #: 资源状态 —— 三态：未启用 / 已启用 / 已释放。
        self._state = ResourceState.DISABLED

    @property
    def name(self) -> str:
        """资源标识 —— 用于就绪报告与诊断。"""
        return "rabbitmq"

    @property
    def state(self) -> ResourceState:
        """资源状态 —— **内存态查询，不触发任何远端 IO**。"""
        return self._state

    @property
    def configured(self) -> bool:
        """是否已启用（配置了连接串且连接已建立）。"""
        return self._connection is not None

    async def start(self) -> None:
        """建立进程级连接。

        未配置 ``EA_RABBITMQ_URL`` 时**保持未启用状态**（不建连、不报错）——
        API 进程因此不需要 RabbitMQ 即可启动。

        **幂等**：已经建立了连接时**直接返回**，不重复建连。

        **失败不留半初始化状态**：连接建立成功后才写入内部引用；
        建立过程抛错时状态保持「未启用」，等价于「从未建立」。

        :raises RabbitMQConfigurationError: 连接串非法。
        """
        if self._settings.rabbitmq_url is None:
            return
        if self._connection is not None:
            return

        endpoint = parse_rabbitmq_url(self._settings.rabbitmq_url.get_secret_value())
        connection = await connect_rabbitmq(
            endpoint,
            heartbeat=self._settings.rabbitmq_heartbeat_seconds,
            timeout=self._settings.rabbitmq_publish_timeout_seconds,
        )
        self._connection = connection
        self._state = ResourceState.ACTIVE

    async def stop(self) -> None:
        """释放 Channel 与连接。

        **释放顺序：先 Channel 再连接** —— 顺序反了会丢消息
        （连接先断，Channel 上的未确认消息随之蒸发）。

        **幂等**：重复调用不抛异常。

        **Channel 关闭失败不顶掉连接关闭的异常**：清理期的噪音不应该
        掩盖真正的失败原因（与 ``RedisResource.stop()`` 同口径）。
        """
        connection, channels = self._connection, list(self._channels)
        self._connection = None
        self._channels = []
        if connection is None:
            # 从未建立过 → 状态保持「未启用」，释放是空操作。
            return
        self._state = ResourceState.RELEASED
        for channel in reversed(channels):
            try:
                await channel.close()
            except Exception:
                logger.exception("RabbitMQ Channel 关闭失败（已忽略，继续关闭连接）")
        await connection.close()

    def redacted_url(self) -> str | None:
        """返回**脱敏后的连接串**（凭据以 ``***`` 代替），未配置时返回 ``None``。

        诊断与日志用的安全出口 —— **不要** ``repr(connection)`` 取连接信息。
        """
        raw = self._settings.rabbitmq_url
        if raw is None:
            return None
        return redact_connection_url(raw.get_secret_value())

    @property
    def connection(self) -> AbstractRobustConnection:
        """底层连接。

        **不做任何包装** —— 拿到的是 ``aio_pika`` 的连接本体。

        :raises RuntimeError: 连接不可用（未配置或已释放）。
        """
        if self._connection is None:
            raise RuntimeError(self._unavailable_reason())
        return self._connection

    def _unavailable_reason(self) -> str:
        """返回连接不可用的**准确原因**。

        「未配置」与「已释放」是**不同的状态** —— 错误文案必须说清是哪一种。
        """
        if self._state is ResourceState.RELEASED:
            return "RabbitMQ 连接不可用：资源已释放（stop() 已调用）"
        return "RabbitMQ 连接不可用：未配置 EA_RABBITMQ_URL"

    async def open_channel(self) -> RabbitMQChannel:
        """开启一个**作用域内**的 Channel（**不共享**）。

        通道在 ``stop()`` 时被登记的资源**统一关闭**；
        使用方也可以在用完后提前关闭（:meth:`RabbitMQChannel.close`）。

        :return: Channel 句柄（**不含 aio_pika 类型**）。
        :raises RuntimeError: 连接不可用。
        """
        channel = RabbitMQChannel(
            await self._channel_for_use(),
            publish_timeout=self._settings.rabbitmq_publish_timeout_seconds,
        )
        self._channels.append(channel)
        return channel

    async def _channel_for_use(self) -> AbstractRobustChannel:
        """开一个底层通道（**开确认 + 不可路由即抛**）。

        **必须显式 ``initialize()``** —— ``aio_pika`` 的**鲁棒通道**在
        **连接已建立之后**创建时，它的「已恢复」标记**不会被置位**；
        不显式初始化，第一次 await（例如 ``declare_exchange``）会
        **永远等下去**（实测：``await channel.ready()`` 挂死）。
        """
        # ``on_return_raises=True`` 与 ``publisher_confirms=True`` 必须同时开 ——
        # aio-pika 在前者单独开启时会直接拒绝建通道。
        #
        # **同步建通道**（aio-pika 的 ``connection.channel()`` 不是协程），
        # 返回的通道对象随后才可 await 使用。
        channel = self.connection.channel(
            publisher_confirms=True, on_return_raises=True
        )
        await channel.initialize()
        return channel

    @asynccontextmanager
    async def channel_scope(self) -> AsyncIterator[RabbitMQChannel]:
        """以异步上下文管理器的方式使用一个 Channel 作用域。

        退出作用域时**自动关闭**通道 —— 「用完即关」不该靠调用方自觉。

        :return: 产出 :class:`RabbitMQChannel` 的异步上下文管理器。
        """
        channel = await self.open_channel()
        try:
            yield channel
        finally:
            await channel.close()
            if channel in self._channels:
                self._channels.remove(channel)

    async def ping(self) -> bool:
        """一次轻量连通性探测 —— **复用既有连接，不新建连接**。

        做法：在既有连接上开一个通道，对已知队列做一次 **passive 声明**
        —— passive 声明只问「这个队列在不在」，不会创建它。

        :return: 队列存在且通道可用返回 ``True``。
        """
        async with self.channel_scope() as channel:
            await channel.passive_declare_queue(self._settings.rabbitmq_queue)
        return True


def _build_envelope(incoming: AbstractIncomingMessage) -> IncomingEnvelope:
    """把 ``aio_pika`` 的 ``IncomingMessage`` 翻译成**中立信封**。

    **确认与拒绝都做成幂等** —— ``aio_pika`` 的消息在 ack / nack 之后
    会置 ``processed``；重复确认会抛异常。幂等化让「处理方不小心确认了
    两次」退化成**空操作**，而不是把一次业务成功变成一次崩溃。

    :param incoming: 底层消息。
    :return: 中立信封。
    """

    async def acknowledge() -> None:
        """确认（ACK）该消息 —— 已确认过则空操作。"""
        if not incoming.processed:
            await incoming.ack()

    async def reject() -> None:
        """拒绝（NACK，**不重新入队**）该消息 —— 已处理过则空操作。"""
        if not incoming.processed:
            await incoming.nack(requeue=False)

    return IncomingEnvelope(
        body=incoming.body.decode("utf-8"),
        # **``aio_pika`` 把这三个字段声明成可空** —— 实际投递时必有值，
        # 但类型上不保证。空值一律**归一**成「无路由键 / 序号 0 / 未重投」，
        # 而不是把 ``None`` 传进跨层 DTO（那里不允许 ``None``）。
        routing_key=incoming.routing_key or "",
        delivery_tag=incoming.delivery_tag or 0,
        redelivered=bool(incoming.redelivered),
        acknowledge=acknowledge,
        reject=reject,
    )
