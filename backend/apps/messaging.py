"""``MessagePort`` 的 RabbitMQ 实现（组合层装配）。

（Phase 2.0b · 切片 B · EA-2B0-T07 · 规格 §9.5 / §11.2；
Phase 2.0d 切片 D · EA-2D0-T09 —— 由 ``apps/agent_worker/`` 移到组合层根）

**这个模块是什么** —— 把基础设施层的 :class:`RabbitMQChannel`（中立信封 +
声明 + 发布）**适配**成 Runtime 侧的窄接口 :class:`MessagePort`。
Runtime 与组合层只认端口，**不认具体 Broker**。

**为什么落在组合层（``apps/``）而不是基础设施层或 Runtime 层** ——

* **不能落基础设施层** —— 端口协议
  （:class:`~enterprise_agent.runtime.ports.messaging_port.MessagePort`）
  是 **Runtime 层**的契约；基础设施层 import Runtime 就是**反向依赖**
  （架构守卫规则②：基础设施不得反向依赖业务层）；
* **不该落 Runtime 层** —— Runtime 不该知道「RabbitMQ」这个具体 Broker：
  端口的意义正是把「发消息 / 收消息」与「用哪个 Broker」分开。

于是只剩组合层 —— **依赖注入的装配处**（``apps/assembly.py`` 已经是
Runtime 与 Harness 的装配点）。

**为什么在组合层根而不是某个进程目录下**（切片 D 的修订）——
本适配器**不专属**任何一个进程：Agent Worker（切片 B）与
Maintenance Worker（切片 D）**共用**同一份实现 ⇒ 放在
``apps/agent_worker/`` 下会让 Maintenance Worker 变成
「借用别人的私有模块」，而同一份确认 / 拒绝语义一旦分叉成两份，
「消息被确认了但活没干完」这类缺陷就会**只在一半的进程里出现**。
**确认语义只有一处** —— 这与「端口实现复用同一份，不做两个副本」
是同一条纪律。

**确认语义的落点** —— 端口规定「确认与拒绝由适配器独占」：
本类**独占**确认权 —— 处理正常返回即 **ACK**，处理抛异常即 **NACK**
（**不重新入队**，去处是死信队列）。这样「处理完了没有」不会变成
调用方的自觉，而那正是最容易出错的一环（处理中途崩溃 → 消息已被确认
→ 活没干完）。

**并发闸门在本类** —— 「处理完成」与「消息被确认」必须绑定，因此
**确认发生在处理任务内部**；要让多条消息并行处理，闸门就得卡在
「开始处理」这一侧，而不是卡在端口的调用方那一侧。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

from enterprise_agent.infrastructure.rabbitmq.resource import (
    IncomingEnvelope,
    RabbitMQChannel,
)
from enterprise_agent.runtime.ports.messaging_port import (
    MessageHandler,
    MessagePort,
    ReceivedMessage,
)

logger = logging.getLogger(__name__)

__all__ = ["RabbitMQMessagePort"]


class RabbitMQMessagePort(MessagePort):
    """``MessagePort`` 的 RabbitMQ 实现。

    **显式实现端口协议** —— 端口是 ``Protocol``，显式继承让
    「这个类就是端口的实现」在类型层面**可校验**（签名对不上会直接
    在 mypy 报错），而不是靠运行期凑巧对上。

    **依赖注入**：Channel 由组合层打开并注入 —— Channel **不共享**
    （契约 ``channel_scope="scope"``）：投递器与消费循环各持各的通道。

    :param channel: 作用域内的 Channel 句柄。
    :param exchange: 事件交换机名（topic）—— 发布时的目标交换机。
    :param max_concurrency: 单进程**同时处理**的消息条数上限。
    :param drain_timeout: 停机时**等在途收尾**的上限（秒）—— 超时即
        **取消**剩余任务，不让停机无限期挂住。
    """

    def __init__(
        self,
        *,
        channel: RabbitMQChannel,
        exchange: str,
        max_concurrency: int = 1,
        drain_timeout: float = 30.0,
    ) -> None:
        """构造端口实现（**不建立连接** —— 通道由注入方持有）。

        :param channel: 作用域内的 Channel 句柄。
        :param exchange: 事件交换机名。
        :param max_concurrency: 同时处理的消息条数上限；必须 ≥ 1。
        :param drain_timeout: 在途收尾的等待上限（秒）；必须 > 0。
        :raises ValueError: 并发上限小于 1，或收尾超时不大于 0。
        """
        if max_concurrency < 1:
            raise ValueError("max_concurrency 必须 ≥ 1")
        if drain_timeout <= 0:
            raise ValueError("drain_timeout 必须 > 0")
        self._channel = channel
        self._exchange = exchange
        self._max_concurrency = max_concurrency
        self._drain_timeout = drain_timeout

    # -- 发布 ------------------------------------------------------------------

    async def publish(
        self,
        routing_key: str,
        body: str,
        *,
        message_type: str,
    ) -> None:
        """发布一条消息（**开确认 + 不可路由即抛**，见 Channel 侧说明）。

        :param routing_key: 路由键。
        :param body: 消息体文本。
        :param message_type: 消息类型标识（契约的类型名）。
        """
        await self._channel.publish(
            exchange=self._exchange,
            routing_key=routing_key,
            body=body,
            message_type=message_type,
        )

    # -- 确认与拒绝 ------------------------------------------------------------

    @staticmethod
    async def _acknowledge(envelope: IncomingEnvelope) -> None:
        """确认消息 —— **失败只记日志**。

        **为什么不让它抛** —— 确认失败几乎总是「通道已经关了」
        （进程正在停机）。此时消息**会被 Broker 重新投递**（未确认），
        由消费端幂等兜底；而让异常逃出去只会让停机路径变成一条
        「Task exception was never retrieved」的噪音。
        """
        try:
            await envelope.acknowledge()
        except Exception:
            logger.exception("确认消息失败（通道可能已关闭）")

    @staticmethod
    async def _reject(envelope: IncomingEnvelope) -> None:
        """拒绝消息（**不重新入队**）—— **失败只记日志**。"""
        try:
            await envelope.reject()
        except Exception:
            logger.exception("拒绝消息失败（通道可能已关闭）")

    # -- 消费 ------------------------------------------------------------------

    def consume(
        self,
        queue: str,
        *,
        handler: MessageHandler,
    ) -> AsyncIterator[ReceivedMessage]:
        """消费一个队列 —— **回调处理 + 迭代器观察**（端口语义）。

        **本方法返回的是异步生成器** —— 消费在**首次迭代**时才真正开始
        （注册消费者需要 IO）。生成器的 ``finally`` 负责**取消消费者**
        并**等在途任务收尾** —— 迭代结束即消费结束（端口把迭代器当作
        消费的**生命周期句柄**）。

        :param queue: 队列名。
        :param handler: 消息处理回调。
        :return: 已处理消息的异步迭代器。
        """
        return self._consume(queue, handler=handler)

    async def _consume(
        self,
        queue: str,
        *,
        handler: MessageHandler,
    ) -> AsyncIterator[ReceivedMessage]:
        """消费循环的实现体（**真正开始消费**的那一段）。"""
        processed: asyncio.Queue[ReceivedMessage] = asyncio.Queue()
        gate = asyncio.Semaphore(self._max_concurrency)
        in_flight: set[asyncio.Task[None]] = set()

        async def _process(envelope: IncomingEnvelope) -> None:
            """处理一条消息并**决定确认还是拒绝**。"""
            message = ReceivedMessage(
                body=envelope.body,
                routing_key=envelope.routing_key,
                delivery_tag=envelope.delivery_tag,
                redelivered=envelope.redelivered,
            )
            try:
                # **闸门在任务内部** —— Broker 回调必须立刻返回：
                # 回调里等闸门会让停机时的回调悬挂（没人给闸门放行）。
                # 真正的在途上限由 Broker 侧的 ``prefetch`` 兜底 ——
                # 未确认的消息不会被无限投递。
                async with gate:
                    await handler(message)
            except Exception:
                # **不重新入队** —— 毒消息（契约不合、Task 不存在）再投一次
                # 只会再失败一次，却要占住消费者。去处是死信队列。
                logger.exception(
                    "消息处理失败，转入死信：routing_key=%s delivery_tag=%s",
                    message.routing_key,
                    message.delivery_tag,
                )
                await self._reject(envelope)
                return
            await self._acknowledge(envelope)
            await processed.put(message)

        def _forget(task: asyncio.Task[None]) -> None:
            """任务结束 —— 从在途集合里移除，并**取走异常**。

            **取走异常是必须的** —— 没人 await 的任务异常会被 asyncio
            记成「Task exception was never retrieved」的告警：
            那条告警说的是「没人负责」，不是「出了什么错」。
            """
            in_flight.discard(task)
            if task.cancelled():
                return
            error = task.exception()
            if error is not None:
                logger.error("消息处理任务异常结束", exc_info=error)

        async def _on_delivery(envelope: IncomingEnvelope) -> None:
            """Broker 回调入口 —— **立刻返回**，处理在独立任务里进行。

            **立刻返回是刻意的** —— 只有「确认」与「处理完成」绑定，
            并行处理才成立；这里返回得早，Broker 才能把下一条消息
            递过来（未确认的消息受 ``prefetch`` 约束，不会无限堆积）。
            """
            task = asyncio.create_task(_process(envelope))
            in_flight.add(task)
            task.add_done_callback(_forget)

        consumer_tag = await self._channel.consume_envelopes(queue, handler=_on_delivery)
        try:
            while True:
                yield await processed.get()
        finally:
            # **取消消费 + 等在途收尾** —— 迭代结束即「不再取新消息，
            # 跑完在途」（规格 §9.1 的优雅停机口径）。
            #
            # **取消失败只记日志** —— 通道可能已经断了（停机路径上很常见）；
            # 让它抛出去只会把「停机」变成「崩溃」。
            try:
                await self._channel.cancel_consumer(queue, consumer_tag)
            except Exception:
                logger.exception("取消消费者失败（通道可能已关闭）")
            if in_flight:
                # **等在途收尾，但有上限** —— 停机不能无限期挂住：
                # 超时即**取消**剩余任务（未确认的消息会被 Broker 重新
                # 投递，由消费端幂等兜底 —— 规格 §8.2 的「至少一次」语义）。
                pending = set(in_flight)
                _, unfinished = await asyncio.wait(
                    pending, timeout=self._drain_timeout
                )
                for task in unfinished:
                    logger.warning("在途任务未在超时内收尾，已取消：%s", task.get_name())
                    task.cancel()
