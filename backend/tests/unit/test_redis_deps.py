"""Redis 依赖注入的单元测试。

（Phase 0.5D-01 · EA-05D01-T06 · Issue #33）

覆盖：装配就绪时取到**真实客户端**；未启用 / 未装配时**明确报错**，
绝不返回 ``None`` 或假客户端。

**不建连**：本文件只断言取用路径与失败语义；
``ping()`` 的真实往返在 ``tests/integration/redis/`` 里验证。
"""

from __future__ import annotations

import pytest
from asgi_lifespan import LifespanManager
from starlette.requests import Request

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.api.deps import (
    get_redis_client,
    get_redis_resource,
    get_session_factory,
)
from enterprise_agent.infrastructure.redis.client import Redis
from enterprise_agent.infrastructure.redis.resource import RedisResource

from .. import settings

pytestmark = pytest.mark.unit


def _请求(app: object) -> Request:
    """构造一个指向给定应用的请求对象。"""
    return Request({"type": "http", "method": "GET", "path": "/", "app": app})


@pytest.mark.asyncio
async def test_未装配时取资源抛错() -> None:
    """应用状态上没有 Redis 资源 → 抛 ``RuntimeError``（装配流程异常）。

    lifespan 未运行时 ``app.state.redis`` 不存在。
    """
    app = create_app(settings.build_app_settings())
    assert not hasattr(app.state, "redis")

    with pytest.raises(RuntimeError, match="未装配 Redis 资源"):
        get_redis_resource(_请求(app))


@pytest.mark.asyncio
async def test_未启用时取客户端抛错() -> None:
    """未配置 ``EA_REDIS_URL`` → 抛 ``RuntimeError``，**不返回假客户端**。

    资源已登记（lifespan 已运行）但保持「未启用」——
    与 ``get_session_factory()`` 的既有口径一致（不静默伪造不可用对象）。
    """
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app):
        资源 = get_redis_resource(_请求(app))
        assert 资源.configured is False

        with pytest.raises(RuntimeError):
            get_redis_client(_请求(app))


@pytest.mark.asyncio
async def test_装配就绪时取到真实客户端() -> None:
    """资源已登记时取到的是**原生** ``redis.asyncio.Redis`` 实例。"""
    应用配置 = settings.build_app_settings(redis_url="redis://:s3cr3t@127.0.0.1:16379/0")
    app = create_app(应用配置)

    async with LifespanManager(app):
        资源 = get_redis_resource(_请求(app))
        assert isinstance(资源, RedisResource)
        assert 资源.configured is True

        客户端 = get_redis_client(_请求(app))
        assert isinstance(客户端, Redis)
        assert 客户端 is 资源.client


@pytest.mark.asyncio
async def test_既有数据库依赖不受影响() -> None:
    """新增 Redis 依赖**不回退**既有的数据库依赖语义。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app):
        # 未配置连接串 → 数据库资源保持「未启用」，取工厂明确报错。
        assert app.state.database.configured is False
        with pytest.raises(RuntimeError):
            get_session_factory(_请求(app))
