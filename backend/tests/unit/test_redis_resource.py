"""Redis 资源生命周期的单元测试。

（Phase 0.5D-01 · EA-05D01-T04 · Issue #31）

覆盖：未启用时**不产生任何 Redis 对象**、已配置时**不建立连接**、
``stop()`` 幂等、释放后客户端不可用。

**不建连**：本文件全程不连接任何 Redis 实例 ——
``ping()`` 的真实往返在 ``tests/integration/redis/`` 里验证。
"""

from __future__ import annotations

import pytest
from redis.asyncio.connection import Connection

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redis.resource import RedisResource

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_未配置时不启用且不报错() -> None:
    """未配置 ``EA_REDIS_URL`` → ``start()`` 保持「未启用」，不抛异常。

    开发与单元测试环境因此不需要 Redis 即可启动。
    """
    资源 = RedisResource(Settings())

    await 资源.start()

    assert 资源.configured is False


@pytest.mark.asyncio
async def test_未启用时取客户端抛错() -> None:
    """未启用时取客户端抛 ``RuntimeError`` —— 不返回假客户端。"""
    资源 = RedisResource(Settings())
    await 资源.start()

    with pytest.raises(RuntimeError, match="未配置 EA_REDIS_URL"):
        _ = 资源.client


@pytest.mark.asyncio
async def test_已配置时启用但不建立连接(monkeypatch: pytest.MonkeyPatch) -> None:
    """已配置 → 建立池与客户端，但**不建立任何 TCP 连接**。

    判定只依赖 redis-py 的**公开**方法 ``Connection.connect``。
    """
    建立次数 = 0
    原方法 = Connection.connect

    async def _计数连接(self: Connection) -> None:
        nonlocal 建立次数
        建立次数 += 1
        await 原方法(self)

    monkeypatch.setattr(Connection, "connect", _计数连接)

    资源 = RedisResource(Settings(redis_url="redis://:s3cr3t@127.0.0.1:16379/0"))
    await 资源.start()

    assert 资源.configured is True
    assert 建立次数 == 0, "start() 建立了连接 —— 惰性连接保证被破坏"


@pytest.mark.asyncio
async def test_释放幂等() -> None:
    """``stop()`` 重复调用不抛异常。"""
    资源 = RedisResource(Settings(redis_url="redis://:s3cr3t@127.0.0.1:16379/0"))
    await 资源.start()

    await 资源.stop()
    await 资源.stop()

    assert 资源.configured is False


@pytest.mark.asyncio
async def test_释放后客户端不可用() -> None:
    """释放后取客户端抛错 —— 资源状态与实际对象一致。"""
    资源 = RedisResource(Settings(redis_url="redis://:s3cr3t@127.0.0.1:16379/0"))
    await 资源.start()
    await 资源.stop()

    with pytest.raises(RuntimeError, match="未配置 EA_REDIS_URL"):
        _ = 资源.client


@pytest.mark.asyncio
async def test_未启用时ping抛错() -> None:
    """未启用时 ``ping()`` 抛错 —— 不返回「假的失败结果」。"""
    资源 = RedisResource(Settings())
    await 资源.start()

    with pytest.raises(RuntimeError, match="未配置 EA_REDIS_URL"):
        await 资源.ping()
