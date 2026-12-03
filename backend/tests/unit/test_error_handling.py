"""统一错误信封与异常处理的单元测试。

覆盖：404、请求校验失败、业务异常、未知异常四类路径，
并验证信封结构与 ``request_id`` 贯穿。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.api.exceptions import (
    DependencyUnavailableError,
    ValidationError,
    status_for_exception,
)
from enterprise_agent.infrastructure.config.settings import Environment
from enterprise_agent.shared.exceptions import EnterpriseAgentError

from .. import settings
from .._support.asgi import asgi_client

pytestmark = pytest.mark.unit


class _入参(BaseModel):
    """测试用的请求体模型。"""

    数量: int


def _构造应用() -> FastAPI:
    """构造一个带测试专用路由的应用实例。

    测试路由**不进入生产代码** —— 它们只为触发特定异常路径。
    """
    app = create_app(settings.build_app_settings())

    @app.post("/_测试/校验")
    async def 校验路由(入参: _入参) -> dict[str, int]:
        return {"数量": 入参.数量}

    @app.get("/_测试/业务异常")
    async def 业务异常路由() -> dict[str, str]:
        raise ValidationError("入参不合法", details={"字段": "数量"})

    @app.get("/_测试/未知异常")
    async def 未知异常路由() -> dict[str, str]:
        raise RuntimeError("内部细节：数据库口令 abc123")

    @app.get("/_测试/依赖不可用")
    async def 依赖不可用路由() -> dict[str, str]:
        raise DependencyUnavailableError(
            "Redis 未启用或已释放，相关能力当前不可用",
            details={"原因": "Redis 客户端不可用：未配置 EA_REDIS_URL"},
        )

    return app


def _校验信封(响应体: dict[str, Any]) -> None:
    """断言响应体符合统一错误信封结构。

    四个必需字段恒在；``details`` 是可选扩展（ADR-0021 D2）。
    """
    assert set(响应体) == {"error"}
    错误 = 响应体["error"]
    assert set(错误) <= {"code", "category", "message", "request_id", "details"}
    assert {"code", "category", "message", "request_id"} <= set(错误)
    assert isinstance(错误["code"], str) and 错误["code"]
    assert isinstance(错误["category"], str) and 错误["category"]
    assert isinstance(错误["message"], str) and 错误["message"]


@pytest.mark.asyncio
async def test_未知路径返回404信封(app) -> None:  # type: ignore[no-untyped-def]
    """框架级 404 也走统一信封，而不是 FastAPI 默认的 ``detail``。"""
    async with asgi_client(app) as client:
        response = await client.get("/不存在的路径")

    assert response.status_code == 404
    主体 = response.json()
    _校验信封(主体)
    assert 主体["error"]["category"] == "RESOURCE_NOT_FOUND"


@pytest.mark.asyncio
async def test_响应头与信封携带同一个request_id(app) -> None:  # type: ignore[no-untyped-def]
    """``request_id`` 在响应头与错误信封中一致，可用于定位日志。"""
    async with asgi_client(app) as client:
        response = await client.get("/不存在的路径")

    assert response.headers["x-request-id"] == response.json()["error"]["request_id"]


@pytest.mark.asyncio
async def test_客户端传入的request_id被沿用(app) -> None:  # type: ignore[no-untyped-def]
    """客户端传入的合规 request_id 被沿用，便于跨系统串联。"""
    async with asgi_client(app) as client:
        response = await client.get("/health/live", headers={"X-Request-ID": "abc-123"})

    assert response.headers["x-request-id"] == "abc-123"


@pytest.mark.asyncio
async def test_非法request_id被替换为新值(app) -> None:  # type: ignore[no-untyped-def]
    """不合规的 request_id（含空格等）被丢弃并重新生成。"""
    async with asgi_client(app) as client:
        response = await client.get("/health/live", headers={"X-Request-ID": "bad id with space"})

    assert response.headers["x-request-id"] != "bad id with space"
    assert response.headers["x-request-id"]


@pytest.mark.asyncio
async def test_请求校验失败返回422信封() -> None:
    """请求体校验失败 → 422 统一信封。"""
    app = _构造应用()

    async with asgi_client(app) as client:
        response = await client.post("/_测试/校验", json={"数量": "不是数字"})

    assert response.status_code == 422
    主体 = response.json()
    _校验信封(主体)
    assert 主体["error"]["category"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_业务异常返回对应状态与分类() -> None:
    """业务异常 → 400，分类为 VALIDATION_ERROR。"""
    app = _构造应用()

    async with asgi_client(app) as client:
        response = await client.get("/_测试/业务异常")

    assert response.status_code == 400
    主体 = response.json()
    _校验信封(主体)
    assert 主体["error"]["category"] == "VALIDATION_ERROR"
    assert 主体["error"]["message"] == "入参不合法"


@pytest.mark.asyncio
async def test_依赖不可用返回503且与上游失败可区分() -> None:
    """依赖不可用 → 503；``code`` 与「上游返回失败」的 502 **可区分**。

    两者共用 ``UPSTREAM_ERROR`` 分类（九个分类不新增），但语义不同 ——
    调用方按 ``code`` 分支，不看 ``message`` 文本。
    """
    app = _构造应用()

    async with asgi_client(app) as client:
        response = await client.get("/_测试/依赖不可用")

    assert response.status_code == 503
    主体 = response.json()
    _校验信封(主体)
    assert 主体["error"]["category"] == "UPSTREAM_ERROR"
    assert 主体["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert 主体["error"]["code"] != "UPSTREAM_ERROR"


@pytest.mark.asyncio
async def test_未知异常返回500且不泄露内部细节() -> None:
    """未预期异常 → 500 通用文案；异常内容与堆栈不进响应体。"""
    app = _构造应用()

    # raise_app_exceptions=False：让统一处理器产出的 500 响应被返回，
    # 而不是把异常直接抛给客户端。
    async with asgi_client(app, raise_app_exceptions=False) as client:
        response = await client.get("/_测试/未知异常")

    assert response.status_code == 500
    主体 = response.json()
    _校验信封(主体)
    assert 主体["error"]["category"] == "INTERNAL_ERROR"
    assert 主体["error"]["message"] == "服务器内部错误"
    assert "abc123" not in response.text
    assert "Traceback" not in response.text


@pytest.mark.asyncio
async def test_未知异常响应带请求id与CORS响应头() -> None:
    """500 响应同样带 ``X-Request-ID`` 与 CORS 头。

    回归测试：500 曾由最外层的 ``ServerErrorMiddleware`` 产出，
    不经过 CORS 与请求上下文中间件 —— 跨域调用方读不到信封，也失去
    ``request_id`` 串联点。
    """
    app = _构造应用()

    async with asgi_client(app, raise_app_exceptions=False) as client:
        response = await client.get(
            "/_测试/未知异常", headers={"Origin": "http://localhost:5173"}
        )

    assert response.status_code == 500
    主体 = response.json()
    _校验信封(主体)
    assert response.headers["x-request-id"] == 主体["error"]["request_id"]
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


@pytest.mark.asyncio
async def test_未知异常默认仍抛给客户端() -> None:
    """默认 ``raise_app_exceptions=True``：异常照旧抛给客户端（ADR-0021 D5）。

    错误边界只**补齐响应头**，不改变「异常照旧上抛」的语义 ——
    「失败不伪装成通过」的纪律不变。
    """
    app = _构造应用()

    async with asgi_client(app) as client:
        with pytest.raises(RuntimeError):
            await client.get("/_测试/未知异常")


def test_跨层基类不带HTTP状态码() -> None:
    """``shared/`` 基类刻意不带 HTTP 概念 —— 状态码由接入层按分类映射。

    回归测试：基类曾带 ``status_code``，让共享层反向依赖 HTTP 协议
    （与自身模块说明、Phase 0.4A 阶段文档冲突）。
    """
    异常 = EnterpriseAgentError("内部错误")

    assert not hasattr(异常, "status_code")
    assert status_for_exception(异常) == 500
    assert status_for_exception(ValidationError("入参不合法")) == 400


@pytest.mark.asyncio
async def test_业务异常在非生产环境附带细节() -> None:
    """非生产环境：业务诊断明细作为可选 ``details`` 返回（ADR-0021 D2）。"""
    app = _构造应用()

    async with asgi_client(app) as client:
        response = await client.get("/_测试/业务异常")

    错误 = response.json()["error"]
    assert 错误["details"] == {"字段": "数量"}


@pytest.mark.asyncio
async def test_业务异常在生产环境省略细节() -> None:
    """生产环境：业务诊断明细不外泄（红线 14 / ADR-0021 D2）。"""
    app = create_app(
        settings.build_app_settings(
            environment=Environment.PRODUCTION,
            enable_openapi_docs=None,
            database_url=settings.测试占位连接串,
        )
    )

    @app.get("/_测试/业务异常")
    async def 业务异常路由() -> dict[str, str]:
        raise ValidationError("入参不合法", details={"字段": "数量"})

    async with asgi_client(app) as client:
        response = await client.get("/_测试/业务异常")

    错误 = response.json()["error"]
    assert "details" not in 错误
    assert 错误["message"] == "入参不合法"


@pytest.mark.asyncio
async def test_校验失败附带字段级明细() -> None:
    """422 始终附带字段级明细 —— 属于调用方视角信息（ADR-0021 D2）。"""
    app = _构造应用()

    async with asgi_client(app) as client:
        response = await client.post("/_测试/校验", json={"数量": "不是数字"})

    错误 = response.json()["error"]
    assert "details" in 错误
    字段明细 = 错误["details"]["fields"]
    assert 字段明细, "必须指出是哪个字段有问题"
    assert all({"field", "type", "message"} <= set(项) for 项 in 字段明细)
    # 明细不得回显用户输入值
    assert "不是数字" not in str(字段明细)
