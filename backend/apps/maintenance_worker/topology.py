"""RabbitMQ **拓扑声明**（组合层）—— 维护队列。

（Phase 2.0d · 切片 D · EA-2D0-T09 · ADR-0044 D18 / D19）

**谁声明拓扑** —— **只有 Worker 进程声明**（切片 B 的纪律：
投递器只 publish，不声明）。本模块由 Maintenance Worker 在启动时调用。

**拓扑的四件套**：

============================  ==========================================
交换机                        ``ea.events``（topic，durable）—— **复用**
路由键                        ``task.recovery``
队列                          ``ea.maintenance.tasks``（durable）
死信交换机 / 死信队列          ``ea.events.dlx`` / ``ea.maintenance.tasks.dlq``
============================  ==========================================

**交换机复用既有那个** —— 派发事件（``task.created``）与恢复请求
（``task.recovery``）**共用** ``ea.events``，靠**路由键**分流。
两个交换机会让「同一份事件流」分裂成两条互不相认的路径。

**队列名来自配置** —— ``EA_MAINTENANCE_QUEUE`` / ``EA_MAINTENANCE_DEAD_LETTER_QUEUE``；
**不硬编码**（部署形态归配置）。

**本模块零 ``aio_pika`` import** —— 架构守卫规则五（SDK 归属唯一）。
"""

from __future__ import annotations

import logging

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQChannel

logger = logging.getLogger(__name__)

__all__ = ["RECOVERY_ROUTING_KEY", "declare_maintenance_topology"]

#: 恢复请求的路由键 —— 与 ``runtime.recovery.scan`` 的常量**逐字一致**。
RECOVERY_ROUTING_KEY = "task.recovery"


async def declare_maintenance_topology(
    channel: RabbitMQChannel, settings: Settings
) -> None:
    """声明本 Worker 需要的**全部拓扑**（幂等）。

    :param channel: 作用域内的 Channel 句柄。
    :param settings: 进程配置 —— 交换机 / 队列 / 死信的名字都在这里。
    """
    await channel.declare_exchange(settings.rabbitmq_exchange)
    await channel.declare_exchange(settings.rabbitmq_dead_letter_exchange)

    # **死信队列** —— 消费端 NACK(requeue=False) 的消息落在这里。
    # 用 ``#`` 绑定：死信消息的路由键由原消息决定，不必与队列名对齐。
    await channel.declare_queue(settings.maintenance_dead_letter_queue)
    await channel.bind(
        queue=settings.maintenance_dead_letter_queue,
        exchange=settings.rabbitmq_dead_letter_exchange,
        routing_key="#",
    )

    # **消费队列** —— durable；拒绝的消息进死信交换机。
    await channel.declare_queue(
        settings.maintenance_queue,
        dead_letter_exchange=settings.rabbitmq_dead_letter_exchange,
        dead_letter_routing_key=settings.maintenance_dead_letter_queue,
    )
    await channel.bind(
        queue=settings.maintenance_queue,
        exchange=settings.rabbitmq_exchange,
        routing_key=RECOVERY_ROUTING_KEY,
    )

    logger.info(
        "RabbitMQ 维护拓扑已声明：exchange=%s queue=%s dlq=%s",
        settings.rabbitmq_exchange,
        settings.maintenance_queue,
        settings.maintenance_dead_letter_queue,
    )
