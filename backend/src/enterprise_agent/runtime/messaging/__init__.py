"""Runtime 消息契约（Phase 2.0b · 切片 B · EA-2B0-T01）。

**本包是 Runtime 内部的契约层** —— 它定义「Outbox 事件长什么样」，
不定义「怎么把它送到 RabbitMQ」（后者属
:mod:`enterprise_agent.infrastructure.rabbitmq` 与
``runtime/ports/messaging_port.py``）。

**为什么契约与传输分离**：消息的**形状**是业务事实（哪几个字段、
什么版本、能不能多带字段），而**怎么送**是基础设施事实。两者混在一个模块里，
换传输方式就会改到业务契约，换契约就会改到传输代码。

**零 Ports 依赖** —— 本包不 import ``runtime/ports/``：
契约是 Runtime **内部**的形状定义，不是跨层窄接口。
跨层通道（Runtime ↔ Harness / 组合层）在
``runtime/ports/messaging_port.py``，那才是对外暴露的东西。
"""

from enterprise_agent.runtime.messaging.contracts import (
    OutboxEventType,
    TaskDispatchMessage,
)

__all__ = ["OutboxEventType", "TaskDispatchMessage"]
