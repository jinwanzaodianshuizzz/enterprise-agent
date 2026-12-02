"""应用骨架的对外契约测试（进程内 ASGI 调用）。

与单元测试的分工：

* 单元测试（``tests/unit/``）验证**单个模块**的行为；
* 本文件验证**装配后的应用**对外表现出的契约 —— 路由清单、OpenAPI 结构、
  错误信封形状、版本前缀。

仍然**不依赖任何外部服务**：进程内调用 + 完整应用装配即可覆盖契约。
"""

from __future__ import annotations

import pytest

from ..._support.asgi import asgi_client

pytestmark = [pytest.mark.integration, pytest.mark.contract]


@pytest.mark.asyncio
async def test_OpenAPI可生成且包含探针与业务路径(app) -> None:  # type: ignore[no-untyped-def]
    """OpenAPI 文档能生成，且包含探针与版本前缀下的业务路径。"""
    async with asgi_client(app) as client:
        response = await client.get("/openapi.json")

    assert response.status_code == 200
    文档 = response.json()
    assert "openapi" in 文档
    assert "/health/live" in 文档["paths"]
    assert "/health/ready" in 文档["paths"]
    assert "/api/v1" in 文档["paths"]


@pytest.mark.asyncio
async def test_业务路径挂在版本前缀之下(app) -> None:  # type: ignore[no-untyped-def]
    """业务 API 全部在 ``/api/v1`` 之下，探针不在版本前缀之下。"""
    async with asgi_client(app) as client:
        业务 = await client.get("/api/v1")
        探针 = await client.get("/health/live")

    assert 业务.status_code == 200
    assert 业务.json()["api_version"] == "v1"
    assert 探针.status_code == 200


@pytest.mark.asyncio
async def test_错误响应结构稳定(app) -> None:  # type: ignore[no-untyped-def]
    """所有错误路径产出同一个信封结构 —— 前端可以只写一套解析逻辑。"""
    async with asgi_client(app) as client:
        响应 = await client.get("/不存在的路径")

    主体 = 响应.json()
    assert set(主体) == {"error"}
    assert set(主体["error"]) == {"code", "category", "message", "request_id"}
