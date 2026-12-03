"""Redis 连接通路的集成测试（真实实例）。

（Phase 0.5D-01 · EA-05D01-T03 · Issue #30）

覆盖：``ping()``、原生客户端的 ``PING``、一次读写往返、**key 前缀隔离**、
按前缀清理、并发读写。

真实 Redis 测试实例，**不 mock**。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import cast

import pytest
from redis.asyncio import Redis

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redis.resource import RedisResource

from ... import settings
from .conftest import 按前缀扫描, 按前缀清理

pytestmark = [pytest.mark.integration, pytest.mark.contract]


@pytest.mark.asyncio
async def test_资源的ping成功(redis_client: Redis) -> None:
    """``RedisResource.ping()`` 对真实实例返回真。

    走的是**生产代码路径**：``Settings`` → 资源 → 原生客户端。
    """
    资源 = RedisResource(Settings(redis_url=settings.test_redis_url()))
    await 资源.start()
    try:
        assert await 资源.ping() is True
    finally:
        await 资源.stop()


@pytest.mark.asyncio
async def test_客户端直连PING成功(redis_client: Redis) -> None:
    """原生客户端的 ``PING`` 直连成功。"""
    assert await redis_client.ping() is True


@pytest.mark.asyncio
async def test_基础读写往返(redis_client: Redis, redis_key_prefix: str) -> None:
    """``SET`` / ``GET`` / ``DEL`` 往返成立。

    **直接用原生客户端** —— 本阶段不经过任何封装层（Spec D5）。
    """
    键 = f"{redis_key_prefix}往返"

    assert await redis_client.set(键, "值") is True
    assert await redis_client.get(键) == "值"
    assert await redis_client.delete(键) == 1
    assert await redis_client.get(键) is None


@pytest.mark.asyncio
async def test_返回值是字符串而非字节(redis_client: Redis, redis_key_prefix: str) -> None:
    """``decode_responses=True`` 生效 —— 取回的是 ``str`` 而非 ``bytes``。"""
    键 = f"{redis_key_prefix}类型"

    await redis_client.set(键, "中文值")

    取回 = await redis_client.get(键)
    assert isinstance(取回, str)
    assert 取回 == "中文值"


@pytest.mark.asyncio
async def test_key前缀隔离(
    redis_client: Redis, redis_prefixes: Callable[[], str]
) -> None:
    """两个前缀下的**同名** key 互不可见。"""
    前缀一 = redis_prefixes()
    前缀二 = redis_prefixes()
    键名 = "同名键"

    await redis_client.set(f"{前缀一}{键名}", "一")
    await redis_client.set(f"{前缀二}{键名}", "二")

    assert await redis_client.get(f"{前缀一}{键名}") == "一"
    assert await redis_client.get(f"{前缀二}{键名}") == "二"


@pytest.mark.asyncio
async def test_按前缀清理后残留为零(
    redis_client: Redis, redis_prefixes: Callable[[], str]
) -> None:
    """按前缀清理后，该前缀下的残留 key 数为零。"""
    前缀 = redis_prefixes()
    for 序号 in range(5):
        await redis_client.set(f"{前缀}键{序号}", "值")

    assert len(await 按前缀扫描(redis_client, 前缀)) == 5

    await redis_client.delete(f"{前缀}键0", f"{前缀}键1")
    assert await 按前缀清理(redis_client, 前缀) == 3
    assert await 按前缀扫描(redis_client, 前缀) == []


@pytest.mark.asyncio
async def test_并发读写全部成功(redis_client: Redis, redis_key_prefix: str) -> None:
    """同一客户端并发执行多次读写全部成功 —— 连接池在并发下可复用。"""
    数量 = 20

    async def 往返(序号: int) -> str | None:
        键 = f"{redis_key_prefix}并发{序号}"
        await redis_client.set(键, str(序号))
        取回 = await redis_client.get(键)
        return cast("str | None", 取回)

    结果 = await asyncio.gather(*(往返(序号) for 序号 in range(数量)))

    assert 结果 == [str(序号) for 序号 in range(数量)]
