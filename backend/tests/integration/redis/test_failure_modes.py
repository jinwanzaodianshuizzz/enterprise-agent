"""Redis 故障场景的集成测试（真实失败，不 mock）。

（Phase 0.5D-01 · EA-05D01-T07 · Issue #34）

覆盖：错误口令 → 认证错误具体类；不可达地址 → 连接错误具体类；
读超时 → 超时错误具体类；三种异常的**文本都不含口令**。

**真实失败而非 mock**（测试规范 §4.2）：用真实客户端打真实实例 ——
错误口令打到**真的**测试实例上，不可达地址打到**真的**关闭端口上，
超时打到**真的**「连上但不回话」的本地服务端上。
"""

from __future__ import annotations

import asyncio

import pytest
from redis import exceptions as redis_exceptions

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redis.client import create_redis_client

from .conftest import TEST_REDIS_URL

pytestmark = [pytest.mark.integration, pytest.mark.security]

#: 错误口令（**明显虚构**的测试值）—— 只用于制造认证失败。
错误口令 = "绝对不对的口令"


def _错误口令连接串() -> str:
    """构造一个「端口对、口令错」的连接串。

    **按 URL 结构替换口令**，不做字面量替换 —— 替换字面量
    ``"redis-test-only-pw"`` 只在默认连接串下成立；一旦用
    ``EA_TEST_REDIS_URL`` 覆盖成别的口令，那个字面量不存在，
    替换会退化成空操作 → 用例拿**正确口令**去连，认证成功，
    ``pytest.raises`` 反而失败。URL 结构替换与实际口令无关。
    """
    方案, 分隔, 余下 = TEST_REDIS_URL.partition("://")
    if not 分隔:
        return TEST_REDIS_URL
    凭据, 分隔, 主机部分 = 余下.rpartition("@")
    if not 分隔:
        return TEST_REDIS_URL
    # 凭据形如 ``:口令`` —— 只保留用户名部分（本工程无 ACL 用户名）。
    用户名 = 凭据.split(":", 1)[0]
    return f"{方案}://{用户名}:{错误口令}@{主机部分}"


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


@pytest.mark.asyncio
async def test_读超时抛出超时错误() -> None:
    """读超时 → ``redis.exceptions.TimeoutError``（Spec D8 的第三类）。

    **真实超时**，不是 mock：本地起一个**真的** TCP 服务端 ——
    它接受连接但**永不回应**，客户端的 ``socket_timeout`` 到点即抛超时。
    不 mock 被测对象（客户端与连接池），也不 mock 网络。
    """
    挂起 = asyncio.Event()

    async def _只握手不说话(
        读取: asyncio.StreamReader, 写入: asyncio.StreamWriter
    ) -> None:
        """接受连接后挂起，直到用例结束。"""
        await 挂起.wait()

    服务端 = await asyncio.start_server(_只握手不说话, "127.0.0.1", 0)
    端口 = 服务端.sockets[0].getsockname()[1]
    try:
        连接池, 客户端 = create_redis_client(
            Settings(
                redis_url=f"redis://127.0.0.1:{端口}/0",
                redis_socket_connect_timeout=2.0,
                redis_socket_timeout=0.3,
            )
        )
        try:
            with pytest.raises(redis_exceptions.TimeoutError):
                await 客户端.ping()
        finally:
            await 客户端.aclose()
            await 连接池.disconnect()
    finally:
        服务端.close()
        await 服务端.wait_closed()
        挂起.set()


@pytest.mark.asyncio
async def test_超时的异常文本不含口令() -> None:
    """超时异常的文本里**不出现口令**（超时的连接串同样带口令）。"""

    async def _只握手不说话(
        读取: asyncio.StreamReader, 写入: asyncio.StreamWriter
    ) -> None:
        await asyncio.Event().wait()

    服务端 = await asyncio.start_server(_只握手不说话, "127.0.0.1", 0)
    端口 = 服务端.sockets[0].getsockname()[1]
    try:
        连接池, 客户端 = create_redis_client(
            Settings(
                redis_url=f"redis://:某口令@127.0.0.1:{端口}/0",
                redis_socket_connect_timeout=2.0,
                redis_socket_timeout=0.3,
            )
        )
        try:
            with pytest.raises(redis_exceptions.TimeoutError) as 异常:
                await 客户端.ping()
        finally:
            await 客户端.aclose()
            await 连接池.disconnect()
    finally:
        服务端.close()
        await 服务端.wait_closed()

    assert "某口令" not in str(异常.value)
