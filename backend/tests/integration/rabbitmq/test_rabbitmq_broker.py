"""RabbitMQ **适配器级**的集成测试（真实 Broker）。

（Phase 2.0b · 切片 B · EA-2B0-T09 · 票面 §6「连得上、发布、确认、消费一轮」）

**为什么要有这一层** —— ``tests/integration/rabbitmq/test_agent_worker.py``
测的是「消息 → Task → Run → 执行」的**业务闭环**；本文件测的是
**Broker 语义本身**：连接、发布、确认、拒绝、死信。

**Broker 语义不可 mock**（测试规范 §4.2）—— ACK / NACK / 死信
是**必测路径**：用假通道跑这些用例，等于把「消息到底会不会被确认」
这个最要紧的问题留到生产环境才发现。

**隔离** —— 每个用例一套**唯一命名**的拓扑（``ea.test.*`` 前缀 +
UUID 后缀），用例之间不串消息，也不依赖执行顺序。

**拓扑声明复用生产代码** —— 只换一套名字（测试实例的拓扑），
声明语义（交换机类型、绑定、死信参数）必须与生产**逐字一致**。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aio_pika.exceptions import DeliveryError
from apps.agent_worker.topology import TASK_CREATED_ROUTING_KEY, declare_topology

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.rabbitmq.resource import (
    IncomingEnvelope,
    RabbitMQResource,
)

pytestmark = [pytest.mark.integration, pytest.mark.contract]

#: 一条**合法**的消息体 —— 契约的序列化文本形态。
_消息体 = json.dumps({"event_id": "evt-1", "task_id": "task-1"}, ensure_ascii=False)


@pytest.mark.asyncio
async def test_连得上且资源就绪(
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Settings,
    清理拓扑: None,
) -> None:
    """**连得上** —— 资源启动后处于可用状态，ping 通。

    **ping 的语义是「队列在不在」**（对配置里的消费队列做被动声明），
    所以要先声明拓扑 —— 这正是健康探针在生产中的用法。
    """
    async with rabbitmq_resource.channel_scope() as channel:
        await declare_topology(channel, worker_settings)

    assert rabbitmq_resource.state.value == "active"
    assert await rabbitmq_resource.ping() is True


@pytest.mark.asyncio
async def test_发布后可被消费并确认(
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Settings,
    清理拓扑: None,
) -> None:
    """**发布 → 消费 → 确认**走完一轮，队列里不残留消息。"""
    async with rabbitmq_resource.channel_scope() as channel:
        await declare_topology(channel, worker_settings)

        收到: list[IncomingEnvelope] = []
        收到信号 = asyncio.Event()

        async def _处理(信封: IncomingEnvelope) -> None:
            收到.append(信封)
            await 信封.acknowledge()
            收到信号.set()

        消费者标签 = await channel.consume_envelopes(
            worker_settings.rabbitmq_queue, handler=_处理
        )
        try:
            await channel.publish(
                exchange=worker_settings.rabbitmq_exchange,
                routing_key=TASK_CREATED_ROUTING_KEY,
                body=_消息体,
                message_type="TASK_CREATED",
            )
            # **等信号而不是 sleep** —— 固定 sleep 是竞态的温床。
            await asyncio.wait_for(收到信号.wait(), timeout=10)
        finally:
            await channel.cancel_consumer(worker_settings.rabbitmq_queue, 消费者标签)

        assert len(收到) == 1
        assert 收到[0].body == _消息体
        assert 收到[0].routing_key == TASK_CREATED_ROUTING_KEY
        # **确认之后队列里不该有残留**（消息没被重新投递）。
        assert await channel.queue_message_count(worker_settings.rabbitmq_queue) == 0
        # **没进死信** —— 正常处理的消息不该被拒。
        assert (
            await channel.queue_message_count(worker_settings.rabbitmq_dead_letter_queue)
            == 0
        )


@pytest.mark.asyncio
async def test_拒绝的消息进入死信队列(
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Settings,
    清理拓扑: None,
) -> None:
    """**NACK（不重入队）→ 死信** —— 毒消息不能无限循环占着消费者。"""
    async with rabbitmq_resource.channel_scope() as channel:
        await declare_topology(channel, worker_settings)

        收到信号 = asyncio.Event()

        async def _处理(信封: IncomingEnvelope) -> None:
            await 信封.reject()
            收到信号.set()

        消费者标签 = await channel.consume_envelopes(
            worker_settings.rabbitmq_queue, handler=_处理
        )
        try:
            await channel.publish(
                exchange=worker_settings.rabbitmq_exchange,
                routing_key=TASK_CREATED_ROUTING_KEY,
                body=_消息体,
                message_type="TASK_CREATED",
            )
            await asyncio.wait_for(收到信号.wait(), timeout=10)
        finally:
            await channel.cancel_consumer(worker_settings.rabbitmq_queue, 消费者标签)

        # **死信队列里有一条** —— 消息确实被拒了。
        assert (
            await channel.queue_message_count(worker_settings.rabbitmq_dead_letter_queue)
            == 1
        )
        # **原队列空了** —— 拒绝不重入队。
        assert await channel.queue_message_count(worker_settings.rabbitmq_queue) == 0


@pytest.mark.asyncio
async def test_无法路由的消息发布即失败(
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Settings,
    清理拓扑: None,
) -> None:
    """**静默丢弃是最坏的失败** —— 消息没路由到任何队列时必须抛错。

    **为什么这条重要** —— Outbox 会诚实地把事件标成「已发布」；
    若 Broker 那边消息根本不存在，**丢消息且不可察觉**。
    """
    async with rabbitmq_resource.channel_scope() as channel:
        await declare_topology(channel, worker_settings)

        # **断到具体异常类型** —— 断 ``Exception`` 的话，任何无关异常
        # （连接断了、序列化错了）都会让这条用例变绿。
        with pytest.raises(DeliveryError):
            await channel.publish(
                exchange=worker_settings.rabbitmq_exchange,
                # **不存在的路由键** —— 交换机上没有匹配的绑定。
                routing_key="task.no-such-binding",
                body=_消息体,
                message_type="TASK_CREATED",
            )


@pytest.mark.asyncio
async def test_用例之间不串消息(
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Settings,
    清理拓扑: None,
) -> None:
    """**新拓扑一开始是空的** —— 前一个用例的消息不会漏到这里。

    **隔离是纪律，不是运气** —— 用例之间的串消息会让断言「队列深度为 0」
    变成随机失败。
    """
    async with rabbitmq_resource.channel_scope() as channel:
        await declare_topology(channel, worker_settings)

        assert await channel.queue_message_count(worker_settings.rabbitmq_queue) == 0
        assert (
            await channel.queue_message_count(worker_settings.rabbitmq_dead_letter_queue)
            == 0
        )
