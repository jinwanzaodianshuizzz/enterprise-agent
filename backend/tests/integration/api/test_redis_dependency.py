"""Redis 依赖不可用时的 HTTP 契约（进程内 ASGI 调用）。

**为什么要有这一层**：单元测试验证的是「依赖抛什么异常」；
这一层验证的是**接入层最终产出什么** —— 状态码是不是 503、
错误信封形状是不是与其它错误路径一致。

**不依赖任何外部服务**：未配置 ``EA_REDIS_URL`` 即可触发「依赖不可用」
这条路径 —— 恰恰是生产环境允许的形态（Redis 不是事实来源，
基线 §13.4）。
"""

from __future__ import annotations

from typing import Annotated

import pytest
from asgi_lifespan import LifespanManager
from fastapi import Depends

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.api.deps import get_redis_client
from enterprise_agent.infrastructure.redis.client import Redis

from ... import settings
from ..._support.asgi import asgi_client

pytestmark = [pytest.mark.integration, pytest.mark.contract]


@pytest.mark.asyncio
async def test_Redis未启用时依赖产出503() -> None:
    """未配置 ``EA_REDIS_URL`` → 依赖产出 **503**，不是 500。

    503 的语义是「服务正常，依赖此刻不可用」—— 未配置 Redis 是
    **部署形态**而非代码缺陷；落成 500 会把运维引向「查堆栈」，
    而实际只需要看一眼 ``EA_REDIS_URL``。
    """
    app = create_app(settings.build_app_settings())

    @app.get("/__probe__/redis-client")
    async def 探针(
        客户端: Annotated[Redis, Depends(get_redis_client)],
    ) -> dict[str, str]:
        """取到客户端 —— 走的是原生 ``redis.asyncio.Redis``。"""
        return {"type": type(客户端).__name__}

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/__probe__/redis-client")

    assert 响应.status_code == 503
    主体 = 响应.json()
    assert set(主体) == {"error"}
    assert {"code", "category", "message", "request_id"} <= set(主体["error"])
    assert 主体["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert 主体["error"]["category"] == "UPSTREAM_ERROR"


@pytest.mark.asyncio
async def test_Redis未启用时的响应不含堆栈或凭据() -> None:
    """503 响应体**不含**堆栈与凭据。

    ``details`` 在非生产环境**允许**出现业务诊断明细（ADR-0021 D2），
    但明细内容必须**只承载安全信息** —— 堆栈与凭据一律不进响应体
    （``CLAUDE.md`` §4 红线 14）。
    """
    app = create_app(settings.build_app_settings())

    @app.get("/__probe__/redis-client")
    async def 探针(
        客户端: Annotated[Redis, Depends(get_redis_client)],
    ) -> dict[str, str]:
        """取到客户端 —— 走的是原生 ``redis.asyncio.Redis``。"""
        return {"type": type(客户端).__name__}

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/__probe__/redis-client")

    文本 = 响应.text
    assert "Traceback" not in 文本
    assert "File \"" not in 文本
    assert "口令" not in 文本
    assert "password" not in 文本.lower()
