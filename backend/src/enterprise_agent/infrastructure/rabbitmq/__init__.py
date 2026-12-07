"""RabbitMQ 基础设施适配器（Infrastructure Layer）。

（Phase 2.0b · 切片 B · EA-2B0-T02）

**本包是 ``aio_pika`` 的唯一合法归属**（架构守卫规则五 · ADR-0034 D3）：
SDK 归属表把 ``aio_pika`` 登记为「已落地受限条目」，归属路径
``infrastructure/rabbitmq``。别处 import 它一律判失败。

**为什么它待在基础设施层**：RabbitMQ 是**外部消息中间件** ——
和 PostgreSQL / Redis 同类。业务层（Runtime / Harness / Application）
通过 ``runtime/ports/`` 的窄接口拿「发一条消息 / 收一条消息」的能力，
**不直接**碰 SDK。

**三块内容**（**按需单独导入**）：

* :mod:`.client` —— 连接串解析与连接创建（**怎么连**）::

      from enterprise_agent.infrastructure.rabbitmq.client import parse_rabbitmq_url

* :mod:`.resource` —— 进程级连接资源与 Channel 作用域
  （**谁持有、谁释放**）::

      from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQResource

* :mod:`.health` —— 依赖探测（**复用既有连接**）::

      from enterprise_agent.infrastructure.rabbitmq.health import RabbitMQProbe

**本包不转发任何符号** —— 与 :mod:`enterprise_agent.infrastructure.redis`
同口径。转发的代价是**导入环**：``config/settings.py`` 需要
``client.parse_rabbitmq_url`` 校验连接串，而 ``resource.py`` 需要
``config/settings.Settings``；本包一旦同时转发两者，两个模块就会
在导入期互相等待。**按需导入子模块**既避开环，也避免「import 本包
就等于把 aio-pika 拉进内存」。

**拓扑不在本包声明** —— 交换机 / 队列由 **Worker 进程**在启动时声明
（投递器只 publish，不声明；少一处拓扑所有权）。
"""

from __future__ import annotations

__all__: list[str] = []
