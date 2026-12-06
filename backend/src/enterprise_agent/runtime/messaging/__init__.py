"""Runtime 消息契约与投递器（Phase 2.0b · 切片 B · EA-2B0-T01 / T05）。

**本包有两块**：

* **契约**（:mod:`enterprise_agent.runtime.messaging.contracts`）——
  定义「Outbox 事件长什么样」；
* **投递器**（:mod:`enterprise_agent.runtime.messaging.outbox_publisher`）——
  把契约好的事件**可靠地**投进 RabbitMQ。

**为什么契约与传输分离**：消息的**形状**是业务事实（哪几个字段、
什么版本、能不能多带字段），而**怎么送**是基础设施事实。两者混在一个模块里，
换传输方式就会改到业务契约，换契约就会改到传输代码。

**本模块只导出契约，不导出投递器** —— 投递器依赖 ``runtime/outbox/`` 的仓储，
而 ``runtime/outbox/models.py`` 又依赖本包的**契约**（``event_type`` 的
CHECK 取值清单由枚举生成）。在 ``__init__`` 里导出投递器会形成**导入环**：
``messaging/__init__`` → ``outbox_publisher`` → ``outbox/repository`` →
``outbox/models`` → ``messaging/contracts`` → ``messaging/__init__``。
调用方按**完整模块路径**取投递器
（``from enterprise_agent.runtime.messaging.outbox_publisher import ...``）。

**契约模块零 Ports 依赖** —— ``contracts.py`` 不 import ``runtime/ports/``：
契约是 Runtime **内部**的形状定义，不是跨层窄接口。
跨层通道（Runtime ↔ Harness / 组合层）在
``runtime/ports/messaging_port.py``，那才是对外暴露的东西。
（投递器**用**那个端口 —— 它是消费方，不提供实现。）
"""

from enterprise_agent.runtime.messaging.contracts import (
    OutboxEventType,
    TaskDispatchMessage,
)

__all__ = ["OutboxEventType", "TaskDispatchMessage"]
