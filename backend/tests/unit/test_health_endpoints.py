"""健康探针端点的单元测试。

覆盖：存活 / 就绪语义、别名路径、响应不泄露敏感信息。
"""

from __future__ import annotations

import pytest

from .._support.asgi import asgi_client

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_存活探针返回存活状态(app) -> None:  # type: ignore[no-untyped-def]
    """``/health/live`` 返回 200 与存活标记。"""
    async with asgi_client(app) as client:
        response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json()["status"] == "alive"


@pytest.mark.asyncio
async def test_就绪探针返回就绪状态(app) -> None:  # type: ignore[no-untyped-def]
    """``/health/ready`` 返回 200 与就绪标记。"""
    async with asgi_client(app) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 200
    主体 = response.json()
    assert 主体["status"] == "ready"
    assert 主体["environment"] == "testing"
    assert 主体["checks"], "就绪探针必须报告检查项"


@pytest.mark.asyncio
async def test_探针不依赖任何外部服务(app) -> None:  # type: ignore[no-untyped-def]
    """liveness 与 readiness 在没有任何外部依赖时仍成功。

    这是刻意的：可选基础设施不作为启动硬依赖，探针不得因外部依赖不可用而失败。
    """
    async with asgi_client(app) as client:
        存活 = await client.get("/health/live")
        就绪 = await client.get("/health/ready")

    assert 存活.status_code == 200
    assert 就绪.status_code == 200


@pytest.mark.asyncio
async def test_兼容别名路径可用(app) -> None:  # type: ignore[no-untyped-def]
    """``/healthz`` 与 ``/readyz`` 是 ADR-0020 D1 约定的别名。"""
    async with asgi_client(app) as client:
        存活 = await client.get("/healthz")
        就绪 = await client.get("/readyz")

    assert 存活.status_code == 200
    assert 存活.json()["status"] == "alive"
    assert 就绪.status_code == 200
    assert 就绪.json()["status"] == "ready"


@pytest.mark.asyncio
async def test_探针响应不包含敏感信息(app) -> None:  # type: ignore[no-untyped-def]
    """探针响应里不得出现连接串、口令、密钥一类内容。"""
    async with asgi_client(app) as client:
        存活 = await client.get("/health/live")
        就绪 = await client.get("/health/ready")

    for 响应 in (存活, 就绪):
        文本 = 响应.text.lower()
        for 关键词 in ("password", "passwd", "secret", "token", "postgres://", "api_key"):
            assert 关键词 not in 文本
