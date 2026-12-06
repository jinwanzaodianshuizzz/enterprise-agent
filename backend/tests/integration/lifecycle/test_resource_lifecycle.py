"""资源生命周期的端到端集成测试（**真实** PostgreSQL + **真实** Redis）。

（Phase 0.6-01 · EA-0601-T07 · Issue #69）

覆盖票面验收标准：

* lifespan 内可访问**真实**依赖；退出后依赖**确实已释放**；
* 释放后的拒绝理由区分「已释放」与「未启用」；
* 两个应用实例的资源对象与连接池**互不相同**，释放其一**不影响**其二；
* 用例结束后**无残留连接**（服务端连接数回到基线）；
* **不使用** mock 替身或 fakeredis。

**断言释放后连接真的没了**，而不只是标志位变化：
数据库侧查 **服务端** 的 ``pg_stat_activity``，Redis 侧查服务端的
``connected_clients`` —— 本地句柄可以被关掉而连接仍在，只有服务端的
计数才是「连接真的没了」的证据。
"""

from __future__ import annotations

import asyncio
import time
from typing import Annotated, Any, cast

import psycopg
import pytest
from asgi_lifespan import LifespanManager
from fastapi import Depends
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.requests import Request

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.api.deps import get_redis_client
from enterprise_agent.application.api.exceptions import DependencyUnavailableError
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.lifecycle import ResourceState
from enterprise_agent.infrastructure.redis.resource import RedisResource

from ... import settings
from ..._support.asgi import asgi_client
from ..database.conftest import ADMIN_DATABASE_URL
from ..database.dsn import to_url_dsn

pytestmark = [pytest.mark.integration, pytest.mark.database]


async def _该库的服务端连接数(库名: str) -> int:
    """查询**服务端**记录的、连到指定库的**客户端**连接数。

    **为什么查服务端而不是本地**：本地句柄可以被关掉而连接仍在
    （比如池没归还）—— 只有服务端的 ``pg_stat_activity`` 才是
    「连接真的没了」的证据。

    用**管理库**连接去查，避免本查询自身算进被查库的连接里。

    **只数 ``backend_type = 'client backend'``** —— PostgreSQL 的
    **后台进程**（``autovacuum worker`` / ``logical replication worker``
    等）也可能连到被查库：它们是 PG 的**内部维护连接**，既不是本应用
    建立的应用连接，**也不受应用释放动作的控制**（应用没有、也不该有
    关闭它们的手段）。把这类连接算进来，断言就会在应用**确实**已释放
    全部连接时仍然失败 —— 实测 autovacuum 恰在跑 ``ANALYZE`` 时
    触发，表现为「退出后仍有 1 条连接」的**偶发**失败。

    ``client backend`` 才是**应用建立的**连接；``pid <> pg_backend_pid()``
    排除本查询自身（它也是 client backend）。
    """
    连接 = await psycopg.AsyncConnection.connect(ADMIN_DATABASE_URL, autocommit=True)
    try:
        游标 = await 连接.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid() "
            "AND backend_type = 'client backend'",
            (库名,),
        )
        行 = await 游标.fetchone()
    finally:
        await 连接.close()
    return int(行[0])  # type: ignore[index]


async def _等待Redis连接数回到(客户端: Redis, 期望: int, 超时秒: float = 5.0) -> None:
    """等待服务端 ``connected_clients`` 回落到**期望值**，超时则断言失败。

    **为什么不能「关闭后立即断言」** —— ``connected_clients`` 是
    **服务端**的计数：客户端 socket 关闭后，服务端回收该连接有延迟
    （客户端 ``close()`` 只是发出 FIN，服务端要等自己的事件循环处理到
    才会把计数减掉）。实测「关闭后立即查询」约 **3%** 的概率仍读到
    未收敛的计数 —— 于是断言会**偶发**失败，而被测代码其实完全正常。

    **轮询而非固定 sleep** —— 收敛快就早返回，慢就继续等，
    不会用固定等待把快路径也拖慢。

    **超时仍失败** —— 真泄漏时连接数永远回不来，必须让用例**红**，
    不能因为放宽时序就把泄漏放过去。
    """
    截止 = time.monotonic() + 超时秒
    末次计数 = -1
    while time.monotonic() < 截止:
        末次计数 = (await 客户端.info("clients"))["connected_clients"]
        if 末次计数 == 期望:
            return
        await asyncio.sleep(0.05)
    pytest.fail(
        f"Redis 服务端连接数未在 {超时秒} 秒内回落到 {期望}，末次读到 {末次计数}"
    )


def _应用配置(库地址: str | None = None) -> Any:
    """构造指向**真实**测试实例的应用配置。"""
    覆盖: dict[str, object] = {"redis_url": settings.test_redis_url()}
    if 库地址 is not None:
        覆盖["database_url"] = to_url_dsn(库地址)
    return settings.build_app_settings(**覆盖)


@pytest.mark.asyncio
async def test_lifespan内可访问真实依赖(生命周期应用: Any) -> None:  # type: ignore[no-untyped-def]
    """lifespan 内：数据库**真的能查**、Redis **真的能 ping**。"""
    工厂 = 生命周期应用.state.database.session_factory
    async with 工厂() as 会话:
        值 = (await 会话.execute(text("SELECT 1"))).scalar_one()
    assert 值 == 1

    客户端 = 生命周期应用.state.redis.client
    assert await 客户端.ping() is True


@pytest.mark.asyncio
async def test_退出后资源状态为已释放且引用被清空(
    initialized_database: dict[str, str],
) -> None:
    """规格 I1 / I8：退出 lifespan → 资源状态 ``RELEASED``，``app.state`` 引用被清空。

    **I8（夹具自身不残留资源）的断言放在夹具里**（见
    ``tests/integration/lifecycle/conftest.py`` 的 ``生命周期应用``）——
    夹具退出后由夹具自己断言「资源已释放、引用已清空」。
    之所以不能放在用例体里：夹具退出的时机在**用例体之后**，
    用例体内断言不到「退出后」的状态；而依赖夹具的其它夹具**先于**它退出，
    同样断言不到。

    本用例覆盖的是**手工管理的** lifespan 的同一组不变量
    （退出 → 状态已释放 → 引用已清空）。
    """
    应用 = create_app(_应用配置(initialized_database["url"]))

    async with LifespanManager(应用):
        数据库资源 = 应用.state.database
        Redis资源 = 应用.state.redis
        assert 数据库资源.state is ResourceState.ACTIVE
        assert Redis资源.state is ResourceState.ACTIVE
        assert 应用.state.database is not None
        assert 应用.state.redis is not None

    # 用 ``cast`` 读状态：直接读 ``资源.state`` 会让类型检查器把
    # 「此前断言过 ``is ResourceState.ACTIVE``」的窄化结论带到后面 ——
    # 退出后断言 ``is ResourceState.RELEASED`` 就会被误判为「恒不重叠」。
    assert cast(ResourceState, 数据库资源.state) is ResourceState.RELEASED, (
        "退出后资源状态必须是已释放"
    )
    assert cast(ResourceState, Redis资源.state) is ResourceState.RELEASED, (
        "退出后资源状态必须是已释放"
    )
    assert 应用.state.database is None, "释放后 app.state 上的引用必须被清空"
    assert 应用.state.redis is None, "释放后 app.state 上的引用必须被清空"


@pytest.mark.asyncio
async def test_退出后数据库依赖确实已释放(
    initialized_database: dict[str, str],
) -> None:
    """退出 lifespan → 数据库资源不可用，且**服务端连接真的没了**。

    **为什么用服务端计数**：SQLAlchemy 的 ``dispose()`` 只是把连接归还
    并清空池，**引擎对象本身仍能再次建连**（SQLAlchemy 的既定语义）。
    因此「旧引擎连不上」并不是本工程能承诺的性质 ——
    能承诺的是「资源不再交出会话工厂」+「连接真的被释放」。
    """
    应用 = create_app(_应用配置(initialized_database["url"]))

    async with LifespanManager(应用):
        资源 = 应用.state.database
        assert isinstance(资源, DatabaseResource)
        引擎 = 资源.engine
        assert isinstance(引擎, AsyncEngine)
        async with 引擎.connect() as 连接:
            await 连接.execute(text("SELECT 1"))
        assert await _该库的服务端连接数(initialized_database["name"]) > 0

    # 资源不再交出会话工厂 —— 理由是「已释放」，不是「未配置」。
    with pytest.raises(RuntimeError) as 异常:
        _ = 资源.session_factory
    assert "已释放" in str(异常.value)
    assert "未配置" not in str(异常.value)
    assert 资源.state is ResourceState.RELEASED

    # **连接真的没了** —— 服务端已无该库的活动连接。
    assert await _该库的服务端连接数(initialized_database["name"]) == 0


@pytest.mark.asyncio
async def test_退出后Redis依赖确实已释放(redis_client: Redis) -> None:
    """退出 lifespan → Redis 资源不可用，且**服务端连接真的没了**。"""
    应用 = create_app(_应用配置())
    基线 = (await redis_client.info("clients"))["connected_clients"]

    async with LifespanManager(应用):
        资源 = 应用.state.redis
        assert isinstance(资源, RedisResource)
        客户端 = 资源.client
        assert await 客户端.ping() is True
        assert (await redis_client.info("clients"))["connected_clients"] > 基线

    with pytest.raises(RuntimeError) as 异常:
        _ = 资源.client
    assert "已释放" in str(异常.value)
    assert "未配置" not in str(异常.value)
    assert 资源.state is ResourceState.RELEASED

    # **连接真的没了** —— 服务端连接数回到基线。
    await _等待Redis连接数回到(redis_client, 基线)


@pytest.mark.asyncio
async def test_两个应用实例资源互不串扰(
    initialized_database: dict[str, str],
    redis_client: Redis,
) -> None:
    """两个应用实例各持**独立**资源；释放其一**不影响**其二。"""
    配置 = _应用配置(initialized_database["url"])
    甲 = create_app(配置)
    乙 = create_app(配置)

    # **乙在外、甲在内** —— 内层（甲）先退出，外层（乙）继续存活，
    # 才能验证「释放其一不影响其二」。
    #
    # **不得对同一个应用重复进入 lifespan** —— 同一应用实例的 lifespan
    # 不可重入：重复进入会再建一套资源，退出时又把旧的释放掉，
    # 得到的生命周期轨迹是假的。
    async with LifespanManager(乙):
        乙数据库 = 乙.state.database
        乙Redis = 乙.state.redis

        async with LifespanManager(甲):
            甲数据库 = 甲.state.database
            甲Redis = 甲.state.redis

            assert 甲数据库 is not 乙数据库
            assert 甲Redis is not 乙Redis
            assert 甲数据库.engine is not 乙数据库.engine
            assert 甲数据库.engine.pool is not 乙数据库.engine.pool
            assert 甲Redis.client is not 乙Redis.client
            assert (
                甲Redis.client.connection_pool is not 乙Redis.client.connection_pool
            )

        # 甲已退出 —— 甲的资源已释放。
        assert 甲数据库.state is ResourceState.RELEASED
        assert 甲Redis.state is ResourceState.RELEASED

        # 乙不受影响：照常查库、照常 ping。
        工厂 = 乙数据库.session_factory
        async with 工厂() as 会话:
            assert (await 会话.execute(text("SELECT 1"))).scalar_one() == 1
        assert await 乙Redis.client.ping() is True
        assert 乙数据库.state is ResourceState.ACTIVE
        assert 乙Redis.state is ResourceState.ACTIVE


@pytest.mark.asyncio
async def test_退出后无残留连接(
    initialized_database: dict[str, str],
    redis_client: Redis,
) -> None:
    """退出后**服务端**连接数回到基线 —— 没有残留连接。"""
    应用 = create_app(_应用配置(initialized_database["url"]))
    Redis基线 = (await redis_client.info("clients"))["connected_clients"]
    PG基线 = await _该库的服务端连接数(initialized_database["name"])

    async with LifespanManager(应用):
        # **必须真的执行一次语句** —— 只 ``connect()`` 不发查询时，
        # 服务端可能还没建立连接，计数不会上涨（连接是**惰性**建立的）。
        async with 应用.state.database.engine.connect() as 连接:
            await 连接.execute(text("SELECT 1"))
        await 应用.state.redis.client.ping()
        assert await _该库的服务端连接数(initialized_database["name"]) > PG基线
        assert (await redis_client.info("clients"))["connected_clients"] > Redis基线

    assert await _该库的服务端连接数(initialized_database["name"]) == PG基线
    await _等待Redis连接数回到(redis_client, Redis基线)


@pytest.mark.asyncio
async def test_退出后依赖注入给出503且理由为已释放(
    initialized_database: dict[str, str],
) -> None:
    """退出后经**依赖注入**取用 → 503，理由「已释放」。"""
    应用 = create_app(_应用配置(initialized_database["url"]))

    @应用.get("/__probe__/redis-client")
    async def 探针(
        客户端: Annotated[Redis, Depends(get_redis_client)],
    ) -> dict[str, str]:
        """取到客户端 —— 走的是原生 ``redis.asyncio.Redis``。"""
        return {"type": type(客户端).__name__}

    async with LifespanManager(应用):
        pass

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.get("/__probe__/redis-client")

    assert 响应.status_code == 503
    主体 = 响应.json()
    assert 主体["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "已释放" in 主体["error"]["message"]


@pytest.mark.asyncio
async def test_依赖注入在释放前可用(生命周期应用: Any) -> None:  # type: ignore[no-untyped-def]
    """释放前经依赖注入取到的客户端**真的能用**（不是伪造对象）。"""
    请求 = Request({"type": "http", "method": "GET", "path": "/", "app": 生命周期应用})

    客户端 = get_redis_client(请求)

    assert isinstance(客户端, Redis)
    assert await 客户端.ping() is True


@pytest.mark.asyncio
async def test_未启用与已释放在依赖注入层同样可区分() -> None:
    """未配置（未启用）与已释放 → 503 相同、**理由不同**。"""

    def _请求(应用: Any) -> Request:
        return Request({"type": "http", "method": "GET", "path": "/", "app": 应用})

    未启用应用 = create_app(settings.build_app_settings())
    async with LifespanManager(未启用应用):
        with pytest.raises(DependencyUnavailableError) as 未启用异常:
            get_redis_client(_请求(未启用应用))

    已释放应用 = create_app(_应用配置())
    async with LifespanManager(已释放应用):
        pass
    with pytest.raises(DependencyUnavailableError) as 已释放异常:
        get_redis_client(_请求(已释放应用))

    assert "未启用" in 未启用异常.value.message
    assert "已释放" in 已释放异常.value.message
