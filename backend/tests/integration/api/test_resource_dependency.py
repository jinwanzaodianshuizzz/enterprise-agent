"""资源依赖不可用时的接入层契约（进程内 ASGI 调用）。

（Phase 0.6-01 · EA-0601-T04 · Issue #66）

覆盖规格 §5.1 / §6.3 / §7.4：

* **装配顺序** —— 先「全部资源启动成功」，后挂载状态引用；
  启动失败时应用状态上**不留**资源引用；
* **统一错误契约** —— 资源「未启用」与「已释放」都产出 **503**，
  但**诊断理由可区分**；
* **装配异常仍为 500** —— 应用状态上根本没有资源是**应用缺陷**，
  与「依赖此刻不可用」不可混同；
* **错误响应形状**沿用既有错误信封，且**不含堆栈与凭据**。

**不依赖任何外部服务**：未配置连接串即可触发「未启用」路径；
「已释放」路径由 lifespan 的正常关闭产生（释放的是本地对象，
不是远端连接 —— Redis 连接池是惰性的，全程没有真实往返）。
"""

from __future__ import annotations

from typing import Annotated

import pytest
from asgi_lifespan import LifespanManager
from fastapi import Depends
from starlette.requests import Request

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.api.deps import (
    get_redis_client,
    get_session_factory,
)
from enterprise_agent.application.api.exceptions import DependencyUnavailableError
from enterprise_agent.infrastructure.redis import resource as redis_resource
from enterprise_agent.infrastructure.redis.client import Redis

from ... import settings
from ..._support.asgi import asgi_client

pytestmark = [pytest.mark.integration, pytest.mark.contract]

#: 一个**格式合法**的 Redis 连接串 —— 指向本机测试实例，
#: 但本文件全程**不执行任何命令**（连接池惰性建连）。
#:
#: 口令是**测试专用的一次性值**，与开发 / 生产环境的口令无任何关系；
#: 本文件只用它验证「口令不出现在响应体里」。
可用Redis连接串 = "redis://:redis-test-only-pw@127.0.0.1:16379/0"


def _请求(app: object) -> Request:
    """构造一个指向给定应用的请求对象。"""
    return Request({"type": "http", "method": "GET", "path": "/", "app": app})


# --------------------------------------------------------------------------------------
# 装配顺序：先 start 成功，后挂状态
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_启动失败时应用状态上无资源引用(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """某个资源启动失败 → 应用状态上**不留**资源引用。

    失败路径上状态引用尚未挂载 —— 进程直接退出，
    状态上残留半初始化引用会让排障误判「资源已就绪」。
    """

    def _建立失败(配置: object) -> object:
        raise RuntimeError("Redis 建立失败")

    monkeypatch.setattr(redis_resource, "create_redis_client", _建立失败)

    app = create_app(settings.build_app_settings(redis_url=可用Redis连接串))

    with pytest.raises(RuntimeError, match="Redis 建立失败"):
        async with LifespanManager(app):
            pass

    assert not hasattr(app.state, "database"), "启动失败时状态上残留了数据库资源引用"
    assert not hasattr(app.state, "redis"), "启动失败时状态上残留了 Redis 资源引用"
    assert not hasattr(app.state, "resources"), "启动失败时状态上残留了编排器引用"


# --------------------------------------------------------------------------------------
# 关闭后：503 + 理由可区分
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_关闭后依赖注入产出503且理由为已释放() -> None:
    """lifespan 关闭后取客户端 → **503**，理由指向「已释放」。"""
    app = create_app(settings.build_app_settings(redis_url=可用Redis连接串))

    async with LifespanManager(app):
        pass

    with pytest.raises(DependencyUnavailableError) as 异常:
        get_redis_client(_请求(app))

    assert 异常.value.http_status_code == 503
    assert 异常.value.code == "DEPENDENCY_UNAVAILABLE"
    assert "已释放" in 异常.value.message


@pytest.mark.asyncio
async def test_未启用与已释放的理由可区分() -> None:
    """「未启用」与「已释放」→ 503 相同、**理由不同**。

    排障时这两种情况要走的路完全不同：前者看配置项，
    后者看应用是否已经关闭。
    """
    未启用应用 = create_app(settings.build_app_settings())
    async with LifespanManager(未启用应用):
        with pytest.raises(DependencyUnavailableError) as 未启用异常:
            get_redis_client(_请求(未启用应用))

    已释放应用 = create_app(settings.build_app_settings(redis_url=可用Redis连接串))
    async with LifespanManager(已释放应用):
        pass
    with pytest.raises(DependencyUnavailableError) as 已释放异常:
        get_redis_client(_请求(已释放应用))

    assert "未启用" in 未启用异常.value.message
    assert "已释放" in 已释放异常.value.message
    assert 未启用异常.value.message != 已释放异常.value.message


@pytest.mark.asyncio
async def test_关闭后数据库依赖同样产出503() -> None:
    """数据库侧的访问器与 Redis 侧**同口径**（规格 §6.3）。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app):
        pass

    with pytest.raises(DependencyUnavailableError) as 异常:
        get_session_factory(_请求(app))

    assert 异常.value.http_status_code == 503


# --------------------------------------------------------------------------------------
# 进程内 ASGI 端到端：状态码、信封形状、无堆栈无凭据
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_关闭后经HTTP取用得到503() -> None:
    """进程内 ASGI 端到端：关闭后请求 → **503** + 统一错误信封。"""
    app = create_app(settings.build_app_settings(redis_url=可用Redis连接串))

    @app.get("/__probe__/redis-client")
    async def 探针(
        客户端: Annotated[Redis, Depends(get_redis_client)],
    ) -> dict[str, str]:
        """取到客户端 —— 走的是原生 ``redis.asyncio.Redis``。"""
        return {"type": type(客户端).__name__}

    async with LifespanManager(app):
        pass

    async with asgi_client(app) as 客户端:
        响应 = await 客户端.get("/__probe__/redis-client")

    assert 响应.status_code == 503
    主体 = 响应.json()
    assert set(主体) == {"error"}
    assert {"code", "category", "message", "request_id"} <= set(主体["error"])
    assert 主体["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert 主体["error"]["category"] == "UPSTREAM_ERROR"

    文本 = 响应.text
    assert "Traceback" not in 文本
    assert 'File "' not in 文本
    assert "redis-test-only-pw" not in 文本


@pytest.mark.asyncio
async def test_装配异常仍为500() -> None:
    """应用状态上根本没有资源 → **500**（装配异常，不是依赖不可用）。

    两者都是拒绝，但诊断含义完全不同：500 意味着**应用缺陷**。
    """
    app = create_app(settings.build_app_settings())

    @app.get("/__probe__/redis-client")
    async def 探针(
        客户端: Annotated[Redis, Depends(get_redis_client)],
    ) -> dict[str, str]:
        """取到客户端 —— 未装配时不可能走到这里。"""
        return {"type": type(客户端).__name__}

    # **不进入 lifespan** —— 应用状态上因此没有任何资源引用。
    #
    # ``raise_app_exceptions=False``：500 错误信封由错误边界产出，
    # 但异常**仍会**继续向上抛（ADR-0021 D5）—— 客户端必须选择
    # 「接收已产出的响应」而不是「接收异常」。
    async with asgi_client(app, raise_app_exceptions=False) as 客户端:
        响应 = await 客户端.get("/__probe__/redis-client")

    assert 响应.status_code == 500
    主体 = 响应.json()
    assert set(主体) == {"error"}
    assert 主体["error"]["code"] == "INTERNAL_ERROR"
    assert 主体["error"]["category"] == "INTERNAL_ERROR"
    assert "Traceback" not in 响应.text
