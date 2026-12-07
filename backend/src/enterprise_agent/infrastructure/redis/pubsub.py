"""Redis Pub/Sub 适配器（Infrastructure Layer）。

（Phase 2.0c · 切片 C · EA-2C0-T02 / T05 · ADR-0042 D7）

**为什么在基础设施层** —— ``redis`` SDK 的**唯一合法归属**是
``infrastructure/redis/``（架构守卫规则五）。Runtime 与 Application
**不得**直接 import 它 —— 它们拿到的是本模块暴露的**窄接口**
（通知 / 订阅两个方法），SDK 类型不越过这层边界。

**本模块只做「通知」与「订阅」两件事** —— Redis Pub/Sub 在本工程里
**只负责通知，不负责保存事件**（基线 §11.3）：

* 事件的**事实来源**是 PostgreSQL 的 ``runtime.agent_event``；
* Redis 里**不存事件**，只发「有新事件了」的信号；
* 订阅方收到信号后**按 ``seq`` 从 PG 拉实际内容**。

**降级语义**（ADR-0042 D8）—— Redis 缺失或不可用时：

* Worker 的事件**仍落 PG**（通知失败被静默吞掉）；
* SSE 仍可经 ``Last-Event-ID`` 从 PG **补发**全部历史事件，
  只是**失去实时性**。

因此 Redis **永远是加速器，不是事实来源**。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from enterprise_agent.infrastructure.redis.client import Redis

logger = logging.getLogger(__name__)

__all__ = ["RedisEventBus"]


class RedisEventBus:
    """Redis Pub/Sub 的**通知与订阅**（基础设施层适配器）。

    :param client: 原生异步 Redis 客户端 —— 由 :class:`RedisResource` 持有。
    """

    def __init__(self, client: Redis) -> None:
        """构造总线（**不建立连接** —— 连接池由资源持有）。"""
        self._client = client

    async def publish(self, channel: str, message: str) -> None:
        """向频道发布一条消息。

        **异常原样抛出** —— 调用方（Event Manager）负责决定「通知失败
        要不要影响主流程」；适配器不替上层做这个决定。

        :param channel: 频道名。
        :param message: 消息正文（文本）。
        """
        await self._client.publish(channel, message)

    async def messages(self, channel: str) -> AsyncIterator[str]:
        """订阅频道，**逐条产出**收到的消息正文。

        **订阅与取消订阅成对** —— 退出时（正常结束、异常、取消）都
        退订并关闭订阅连接；否则每条断开的 SSE 连接会在 Redis 上留一个
        孤儿订阅者。

        :param channel: 频道名。
        """
        pubsub = self._client.pubsub()
        await pubsub.subscribe(channel)
        try:
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    # 订阅 / 退订确认帧 —— 不是业务消息。
                    continue
                body = message.get("data")
                if isinstance(body, bytes):
                    body = body.decode("utf-8")
                if isinstance(body, str):
                    yield body
        finally:
            try:
                await pubsub.unsubscribe(channel)
            except Exception:  # pragma: no cover —— 退订失败只记日志
                logger.debug("Redis 退订失败（已忽略）", exc_info=True)
            # ``aclose`` 在 redis 6.x 里**没有类型标注** —— mypy 的
            # ``no-untyped-call`` 在此报错是上游的类型缺口，不是本工程的
            # 调用错误（``close()`` 在 redis 5.x 才是正确名字）。
            await pubsub.aclose()  # type: ignore[no-untyped-call]
