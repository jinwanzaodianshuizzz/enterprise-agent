"""消息端口的**测试替身**（Phase 2.0b · 切片 B · EA-2B0-T05）。

**为什么单独成文件** —— 假消息端口同时被两个测试文件用到：

* ``tests/unit/test_outbox_publisher.py`` —— 测投递器的编排逻辑；
* ``tests/integration/database/test_outbox_publisher.py`` —— 测真实
  PostgreSQL 上的抢占 / 标记 / 并发。

两份实现**形状几乎相同**（记录发布、按路由键失败、可选耗时），
各自写一遍就是两处会漂移的副本。

**这个替身替的是什么** —— 只替**传输通道**（发一条消息出去），
**不替**数据库行为：``FOR UPDATE SKIP LOCKED`` 的锁语义、事务边界、
条件更新的受影响行数，全部由**真实 PostgreSQL** 承担
（``tests/integration/database/test_outbox_publisher.py``）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

__all__ = ["FakeMessagePort", "PublishedCall"]


@dataclass(frozen=True)
class PublishedCall:
    """一次发布调用的记录。

    :param routing_key: 路由键。
    :param body: 消息体文本。
    :param message_type: 消息类型标识。
    """

    routing_key: str
    body: str
    message_type: str


class FakeMessagePort:
    """假的消息端口 —— 记录发布，并可指定对某条消息抛错。

    :param fail_key: 命中该子串的**路由键**即抛错（模拟投递失败）。
    :param delay: 每次发布前的**人为耗时**（秒）—— 用来把两个投递器的
        事务**撑到重叠**，让并发用例真正撞上行锁。
    """

    def __init__(self, *, fail_key: str | None = None, delay: float = 0.0) -> None:
        self.published: list[PublishedCall] = []
        self._fail_key = fail_key
        self._delay = delay

    async def publish(
        self, routing_key: str, body: str, *, message_type: str
    ) -> None:
        """记录一次发布 —— 路由键命中失败键即抛错。

        :param routing_key: 路由键。
        :param body: 消息体文本。
        :param message_type: 消息类型标识。
        :raises RuntimeError: 路由键命中失败键。
        """
        if self._delay:
            # **在事务里 sleep** —— 真实投递是网络 IO，投递期间事务是开着的。
            # 这段停顿让并发用例的两个投递器**真正重叠**。
            await asyncio.sleep(self._delay)
        if self._fail_key is not None and self._fail_key in routing_key:
            raise RuntimeError("模拟投递失败")
        self.published.append(
            PublishedCall(
                routing_key=routing_key, body=body, message_type=message_type
            )
        )

    @property
    def published_routing_keys(self) -> list[str]:
        """已发布的路由键列表 —— 断言「每条事件只投递一次」用。"""
        return [调用.routing_key for 调用 in self.published]
