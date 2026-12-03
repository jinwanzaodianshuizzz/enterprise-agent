"""Redis 故障场景的集成测试（真实失败，不 mock）。

（Phase 0.5D-01 · EA-05D01-T07 · Issue #34）

覆盖：错误口令 → 认证错误具体类；不可达地址 → 连接错误具体类；
两种异常的**文本都不含口令**。

**真实失败而非 mock**（测试规范 §4.2）：用真实客户端打真实实例 ——
错误口令打到**真的**测试实例上，不可达地址打到**真的**关闭端口上。
"""

from __future__ import annotations

import pytest
from redis import exceptions as redis_exceptions

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redis.client import create_redis_client

from .conftest import TEST_REDIS_URL

pytestmark = [pytest.mark.integration, pytest.mark.security]

#: 错误口令（**明显虚构**的测试值）—— 只用于制造认证失败。
错误口令 = "绝对不对的口令"


def _错误口令连接串() -> str:
    """构造一个「端口对、口令错」的连接串。"""
    return TEST_REDIS_URL.replace("redis-test-only-pw", 错误口令)


@pytest.mark.asyncio
async def test_错误口令抛出认证错误() -> None:
    """错误口令 → ``redis.exceptions.AuthenticationError``。

    断言**具体异常类**，不用 ``Exception`` 兜底 —— 错误分类必须明确。
    """
    连接池, 客户端 = create_redis_client(Settings(redis_url=_错误口令连接串()))
    try:
        with pytest.raises(redis_exceptions.AuthenticationError):
            await 客户端.ping()
    finally:
        await 客户端.aclose()
        await 连接池.disconnect()


@pytest.mark.asyncio
async def test_不可达地址抛出连接错误() -> None:
    """不可达地址 → ``redis.exceptions.ConnectionError``。"""
    连接池, 客户端 = create_redis_client(Settings(redis_url="redis://127.0.0.1:1/0"))
    try:
        with pytest.raises(redis_exceptions.ConnectionError):
            await 客户端.ping()
    finally:
        await 客户端.aclose()
        await 连接池.disconnect()


@pytest.mark.asyncio
async def test_认证失败的异常文本不含口令() -> None:
    """认证失败的异常文本里**不出现口令** —— 异常会进日志。"""
    连接池, 客户端 = create_redis_client(Settings(redis_url=_错误口令连接串()))
    try:
        with pytest.raises(redis_exceptions.AuthenticationError) as 异常:
            await 客户端.ping()
    finally:
        await 客户端.aclose()
        await 连接池.disconnect()

    assert 错误口令 not in str(异常.value)


@pytest.mark.asyncio
async def test_连接失败的异常文本不含口令() -> None:
    """连接失败的异常文本里**不出现口令**。"""
    连接池, 客户端 = create_redis_client(
        Settings(redis_url="redis://:某口令@127.0.0.1:1/0")
    )
    try:
        with pytest.raises(redis_exceptions.ConnectionError) as 异常:
            await 客户端.ping()
    finally:
        await 客户端.aclose()
        await 连接池.disconnect()

    assert "某口令" not in str(异常.value)
