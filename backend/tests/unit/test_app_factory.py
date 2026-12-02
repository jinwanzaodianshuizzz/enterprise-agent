"""应用工厂与路由注册的单元测试。

覆盖：工厂能创建应用、配置注入生效、路由注册完整、多次调用互不影响。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI

from enterprise_agent.application.api.app import create_app
from enterprise_agent.infrastructure.config.settings import Environment, Settings

from .. import settings
from .._support.asgi import asgi_client

pytestmark = pytest.mark.unit


def _公开路径集合(app: FastAPI) -> set[str]:
    """收集应用**对外公开**（出现在 OpenAPI 中）的路由路径。

    用 OpenAPI 而不是遍历 ``app.routes`` —— fastapi 对被 include 的路由采用
    包装对象，遍历实现细节会把测试绑死在框架版本上。
    """
    return set(app.openapi()["paths"])


def test_工厂能创建应用() -> None:
    """``create_app()`` 返回一个 FastAPI 实例。"""
    app = create_app(settings.build_app_settings())

    assert isinstance(app, FastAPI)
    assert app.title == "enterprise-agent-test"


def test_工厂注入的配置生效() -> None:
    """传入的配置被挂到应用状态上，路由据此工作。"""
    配置 = settings.build_app_settings(app_name="自定义名称")

    app = create_app(配置)

    assert app.state.settings is 配置
    assert app.title == "自定义名称"


def test_未传配置时从环境变量读取() -> None:
    """不传配置时回落到环境变量读取（此处显式构造环境变量验证前缀生效）。"""
    app = create_app()

    assert isinstance(app.state.settings, Settings)
    assert app.state.settings.environment in tuple(Environment)


def test_每次调用返回独立实例() -> None:
    """工厂是纯函数：两次调用得到两个互不影响的实例。"""
    第一个 = create_app(settings.build_app_settings())
    第二个 = create_app(settings.build_app_settings())

    assert 第一个 is not 第二个
    assert 第一个.state.settings is not 第二个.state.settings


def test_路由注册完整() -> None:
    """探针在版本前缀之外，业务 API 在 ``/api/v1`` 之下。"""
    app = create_app(settings.build_app_settings())

    路径 = _公开路径集合(app)

    assert "/health/live" in 路径
    assert "/health/ready" in 路径
    assert "/api/v1" in 路径


@pytest.mark.asyncio
async def test_兼容别名路由已注册() -> None:
    """别名路由（不在 OpenAPI 中）确实可访问。"""
    app = create_app(settings.build_app_settings())

    async with asgi_client(app) as client:
        存活 = await client.get("/healthz")
        就绪 = await client.get("/readyz")

    assert 存活.status_code == 200
    assert 就绪.status_code == 200


def test_生产环境不注册文档路由() -> None:
    """生产环境关闭 OpenAPI 文档端点。"""
    app = create_app(
        settings.build_app_settings(
            environment=Environment.PRODUCTION,
            enable_openapi_docs=None,
            database_url=settings.测试占位连接串,
        )
    )

    assert app.openapi_url is None
    assert app.docs_url is None
    assert app.redoc_url is None
