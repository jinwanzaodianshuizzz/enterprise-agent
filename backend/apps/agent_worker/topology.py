"""RabbitMQ **拓扑声明**（组合层）。

（Phase 2.0b · 切片 B · EA-2B0-T07 · 规格 §11.1）

**谁声明拓扑** —— **Worker 进程在启动时声明**（规格 §11.1）；
投递器**只 publish，不声明**（少一处拓扑所有权，规格 §8 纪律三）。

**声明是幂等的** —— RabbitMQ 的声明语义本身就是幂等的：同名同参的
重复声明不报错。因此多个 Worker 实例同时启动不会互相踩。

**交换机类型用适配器的默认值（topic）** —— 本模块**不 import
``aio_pika``**（架构守卫规则五：SDK 归属唯一），交换机类型由
:meth:`~enterprise_agent.infrastructure.rabbitmq.resource.RabbitMQChannel.declare_exchange`
的默认参数给出（``topic``）。死信交换机同样用 topic —— 死信消息的
路由键与原消息一致，用 ``#`` 绑定即可兜住。

**拓扑的四件套**（规格 §11.1 逐字）：

============================  ==========================================
交换机                        ``ea.events``（topic，durable）
路由键                        ``task.created``
队列                          ``ea.agent.tasks``（durable）
死信交换机 / 死信队列          ``ea.events.dlx`` / ``ea.agent.tasks.dlq``
============================  ==========================================
"""

from __future__ import annotations

import logging

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQChannel

logger = logging.getLogger(__name__)

__all__ = ["TASK_CREATED_ROUTING_KEY", "declare_topology"]

#: Task 创建事件的路由键 —— 与 ``outbox_event.routing_key`` 列、
#: 与 :class:`~enterprise_agent.runtime.task.manager.TaskManager` 登记事件时
#: 写入的路由键**逐字一致**（规格 §11.1）。
#:
#: **为什么路由键不可由事件类型枚举派生** —— ``TASK_CREATED``.lower() 是
#: ``task_created``，而拓扑用的是 ``task.created``。两者是**不同的字符串**，
#: 「派生」只会得到一个看起来对、实际不匹配的路由键。
TASK_CREATED_ROUTING_KEY = "task.created"


async def declare_topology(channel: RabbitMQChannel, settings: Settings) -> None:
    """声明本 Worker 需要的**全部拓扑**（幂等）。

    :param channel: 作用域内的 Channel 句柄。
    :param settings: 进程配置 —— 交换机 / 队列 / 死信的名字都在这里。
    """
    await channel.declare_exchange(settings.rabbitmq_exchange)
    await channel.declare_exchange(settings.rabbitmq_dead_letter_exchange)

    # **死信队列** —— 消费端 NACK(requeue=False) 的消息落在这里。
    # 用 ``#`` 绑定：死信消息的路由键由原消息决定，不必与队列名对齐。
    await channel.declare_queue(settings.rabbitmq_dead_letter_queue)
    await channel.bind(
        queue=settings.rabbitmq_dead_letter_queue,
        exchange=settings.rabbitmq_dead_letter_exchange,
        routing_key="#",
    )

    # **消费队列** —— durable；拒绝的消息进死信交换机。
    await channel.declare_queue(
        settings.rabbitmq_queue,
        dead_letter_exchange=settings.rabbitmq_dead_letter_exchange,
        dead_letter_routing_key=settings.rabbitmq_dead_letter_queue,
    )
    await channel.bind(
        queue=settings.rabbitmq_queue,
        exchange=settings.rabbitmq_exchange,
        routing_key=TASK_CREATED_ROUTING_KEY,
    )

    logger.info(
        "RabbitMQ 拓扑已声明：exchange=%s queue=%s dlq=%s",
        settings.rabbitmq_exchange,
        settings.rabbitmq_queue,
        settings.rabbitmq_dead_letter_queue,
    )
