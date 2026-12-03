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
    """释放后取客户端抛错 —— 资源状态与实际对象一致。

    错误文案说的是**实际状态**：「已释放」而不是「未配置」——
    把「资源被停掉」误判成「没配 Redis」会让排障走错方向。
    """
    资源 = RedisResource(Settings(redis_url="redis://:s3cr3t@127.0.0.1:16379/0"))
    await 资源.start()
    await 资源.stop()

    with pytest.raises(RuntimeError, match="已释放"):
        _ = 资源.client


@pytest.mark.asyncio
async def test_未启用时ping抛错() -> None:
    """未启用时 ``ping()`` 抛错 —— 不返回「假的失败结果」。"""
    资源 = RedisResource(Settings())
    await 资源.start()

    with pytest.raises(RuntimeError, match="未配置 EA_REDIS_URL"):
        await 资源.ping()


@pytest.mark.asyncio
async def test_客户端关闭失败时仍断开连接池(monkeypatch: pytest.MonkeyPatch) -> None:
    """``aclose()`` 抛错时**仍会**断开连接池 —— 否则连接泄漏。

    释放顺序是「先客户端、后连接池」，因此用 ``try/finally`` 保证
    连接池一定被断开；异常本身不被吞掉（由上层异常保护兜住）。
    """
    资源 = RedisResource(Settings(redis_url="redis://:s3cr3t@127.0.0.1:16379/0"))
    await 资源.start()

    连接池 = 资源._pool
    客户端 = 资源._client
    assert 连接池 is not None and 客户端 is not None

    断开次数 = 0

    async def _计数断开(self: object) -> None:
        nonlocal 断开次数
        断开次数 += 1

    async def _关闭失败(self: object) -> None:
        raise RuntimeError("关闭失败")

    monkeypatch.setattr(type(客户端), "aclose", _关闭失败)
    monkeypatch.setattr(type(连接池), "disconnect", _计数断开)

    with pytest.raises(RuntimeError, match="关闭失败"):
        await 资源.stop()

    assert 断开次数 == 1, "连接池未被断开 —— 连接会泄漏"


def test_脱敏连接串不含口令() -> None:
    """资源提供**脱敏**的连接串出口 —— 不含明文口令。"""
    资源 = RedisResource(Settings(redis_url="redis://:绝密口令@127.0.0.1:16379/0"))

    脱敏 = 资源.redacted_url()

    assert 脱敏 is not None
    assert "绝密口令" not in 脱敏
    assert "***" in 脱敏


def test_未配置时脱敏连接串为None() -> None:
    """未配置连接串 → 无可脱敏的东西，返回 ``None``。"""
    资源 = RedisResource(Settings())

    assert 资源.redacted_url() is None
