"""Redis **频道名**的唯一出处（Runtime Layer）。

（Phase 2.0c · 切片 C · EA-2C0-T02 / T06 · ADR-0042 D7 / D10）

**为什么单独一个模块** —— 频道名是**跨进程协议**：Worker 按它发布，
API 进程按它订阅。两处各写一份字面量，迟早漂移 —— 而漂移的后果是
「事件发出去了但没人收到」这种**静默失效**。

**协议归代码，配置归部署**（ADR-0042 D7）—— 频道名**不进配置项**：
channel 名由 ``task_id`` 派生，是**内部协议**不是部署参数；进配置会允许
运维改出一条与另一侧不一致的规则（两处读同一配置项也可能不一致）。

**两类频道**

======================  ====================================  ==================
频道                    用途                                  生产者 / 消费者
======================  ====================================  ==================
``ea:events:task:{id}`` **执行事件**的通知（「有新事件了」）      Worker → SSE
``ea:cancel:task:{id}`` **取消请求**的通知（「请停下来」）        API → Worker
======================  ====================================  ==================

**Redis 只是加速器** —— 两个频道传的都是**信号**，不是数据本身：

* 事件的内容在 PostgreSQL 的 ``runtime.agent_event`` 里；
* 取消的事实来源在 PostgreSQL 的 ``runtime.agent_task.status`` 里
  （只信 Redis 的话，通知一丢就永远取消不掉 —— ADR-0042 D10）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

__all__ = [
    "CANCEL_CHANNEL_PREFIX",
    "EVENT_CHANNEL_PREFIX",
    "EventNotifier",
    "EventSubscription",
    "cancel_channel",
    "event_channel",
]

#: **执行事件**通知频道的前缀。
EVENT_CHANNEL_PREFIX = "ea:events:task:"

#: **取消请求**通知频道的前缀。
CANCEL_CHANNEL_PREFIX = "ea:cancel:task:"


def event_channel(task_id: str) -> str:
    """取某个 Task 的**执行事件**通知频道名。

    :param task_id: 任务标识。
    :return: 频道名（``ea:events:task:{task_id}``）。
    """
    return f"{EVENT_CHANNEL_PREFIX}{task_id}"


def cancel_channel(task_id: str) -> str:
    """取某个 Task 的**取消请求**通知频道名。

    :param task_id: 任务标识。
    :return: 频道名（``ea:cancel:task:{task_id}``）。
    """
    return f"{CANCEL_CHANNEL_PREFIX}{task_id}"


class EventNotifier(Protocol):
    """事件通知的**窄接口** —— 由基础设施层的 Redis 适配器实现。

    **为什么是 Protocol 而不是直接用 Redis 客户端** —— ``redis`` SDK 的
    **唯一合法归属**是 ``infrastructure/redis/``（架构守卫规则五）；
    Runtime 与 Application 拿到的是**一个方法**的窄接口，
    SDK 类型不越过边界。

    **异常原样抛出** —— 「通知失败要不要影响主流程」由调用方决定
    （Event Manager 静默吞掉；取消服务同样吞掉）。

    **单一出处** —— 四个调用方（Event Manager / 取消服务 / Worker 装配 /
    SSE 服务）曾各写一份**形状相同**的 Protocol；副本即删除
    （ADR-0031 D2），故收在此处。
    """

    async def publish(self, channel: str, message: str) -> None:
        """向频道发布一条消息。

        :param channel: 频道名。
        :param message: 消息正文（文本）。
        """
        ...


class EventSubscription(Protocol):
    """事件通知**订阅**的窄接口 —— 由基础设施层的 Redis 适配器实现。

    **与** :class:`EventNotifier` **同源**（同一族「通知通道」接口），
    同样只有基础设施层才认识 ``redis`` SDK。
    """

    def messages(self, channel: str) -> AsyncIterator[str]:
        """订阅频道并逐条产出消息正文。

        :param channel: 频道名。
        """
        ...
