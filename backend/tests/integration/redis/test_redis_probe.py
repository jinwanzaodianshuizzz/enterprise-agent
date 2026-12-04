"""Redis 探测的真实集成测试。

（Phase 0.7-01 · EA-0701-T06）

覆盖验收标准：

* A16 —— 探测复用 ``RedisResource`` 已有客户端与 ``ping()``，
  **不新建客户端 / 连接池**（探测前后**服务端**连接数不增长）；
* A15 —— 探测期间**不产生业务数据**（不读写键）；
* 真实协议行为 —— 探测对真实实例成功。

**不 mock Redis**（``enterprise-backend-testing`` §4）——
一切断言都打在 ``compose.test.yaml`` 起的独立测试实例上。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from redis.asyncio import Redis

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.health.contracts import ProbeStatus
from enterprise_agent.infrastructure.redis.health import RedisProbe
from enterprise_agent.infrastructure.redis.resource import RedisResource

from ... import settings

pytestmark = [pytest.mark.integration, pytest.mark.contract]

#: 单次探测的超时边界（秒）—— 与生产默认值一致（``EA_HEALTH_PROBE_TIMEOUT_SECONDS``）。
探测超时 = 2.0


@pytest_asyncio.fixture
async def redis资源() -> AsyncIterator[RedisResource]:
    """按**生产代码路径**建立 Redis 资源（真实客户端、真实连接池）。"""
    资源 = RedisResource(Settings(environment="testing", redis_url=settings.test_redis_url()))
    await 资源.start()
    try:
        yield 资源
    finally:
        await 资源.stop()


@pytest.mark.asyncio
async def test_探测对真实实例成功(redis资源: RedisResource) -> None:
    """探测对真实 Redis 成功。"""
    结果 = await RedisProbe(redis资源, timeout_seconds=探测超时).check()

    assert 结果.status is ProbeStatus.OK
    assert 结果.latency_ms >= 0


@pytest.mark.asyncio
async def test_探测复用已有客户端(redis资源: RedisResource) -> None:
    """探测复用**已有客户端** —— 服务端连接数不增长（验收 A16）。

    断言打在**服务端**的 ``connected_clients`` 上 ——
    客户端侧看不到「是不是多建了连接池」。
    """
    探测 = RedisProbe(redis资源, timeout_seconds=探测超时)

    await 探测.check()  # 预热：建立常驻连接
    探测前 = await _服务端连接数(redis资源)

    for _ in range(5):
        await 探测.check()
    探测后 = await _服务端连接数(redis资源)

    assert 探测后 <= 探测前, "探测不得新建连接 —— 必须复用资源已有的客户端"


@pytest.mark.asyncio
async def test_探测不产生任何键(
    redis资源: RedisResource, redis_client: Redis
) -> None:
    """探测期间**不产生业务数据** —— 键数量不变（验收 A15）。"""
    探测 = RedisProbe(redis资源, timeout_seconds=探测超时)

    探测前 = await redis_client.dbsize()
    await 探测.check()
    探测后 = await redis_client.dbsize()

    assert 探测后 == 探测前, "探测不得写入任何键"


@pytest.mark.asyncio
async def test_未启用时探测结果为跳过() -> None:
    """资源未启用（未配置连接串）→ 探测结果 ``skipped``，**不是** ``failed``"""
    未启用 = RedisResource(Settings(environment="testing"))

    结果 = await RedisProbe(未启用, timeout_seconds=探测超时).check()

    assert 结果.status is ProbeStatus.SKIPPED


async def _服务端连接数(资源: RedisResource) -> int:
    """返回**服务端**看到的连接数。"""
    信息 = await 资源.client.info("clients")
    return int(信息.get("connected_clients", 0))


@pytest.mark.asyncio
async def test_redis不可达时探测失败并给出归一化原因() -> None:
    """真实不可达（关闭端口）→ ``failed`` + **归一化原因**（验收 A11 / A18）。

    **不打真实实例** —— 这里刻意指向**关闭端口**，让「连不上」这件事
    真实发生（不 mock Redis 的行为）。
    """
    不可达 = RedisResource(
        Settings(environment="testing", redis_url="redis://:某口令@127.0.0.1:1/0")
    )
    await 不可达.start()
    try:
        结果 = await RedisProbe(不可达, timeout_seconds=探测超时).check()
    finally:
        await 不可达.stop()

    assert 结果.status is ProbeStatus.FAILED
    assert 结果.reason is not None
    assert 结果.reason.value in {
        "timeout",
        "connection_refused",
        "connection_reset",
        "authentication_failed",
        "dns_failure",
        "not_ready",
        "unknown",
    }
    assert "某口令" not in repr(结果), "异常原文不得出现在结果里"
