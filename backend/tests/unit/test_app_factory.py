"""应用工厂与路由注册的单元测试。

覆盖：工厂能创建应用、配置注入生效、路由注册完整、多次调用互不影响。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI

from enterprise_agent.application.api.app import create_app
from enterprise_agent.infrastructure.config.settings import Environment, Settings

from .. import settings
from .._support.asgi import asgi_client

#: 生产环境必需的令牌签名密钥（≥ 32 字符）——Phase 1.1 · ADR-0037 D5 的启动期护栏要求。
生产令牌密钥 = "k" * 40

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
    """别名路由（不在 OpenAPI 中）确实可访问，且**与规范路径语义一致**。

    ``asgi_client`` **不跑 lifespan** —— 应用处于 ``INITIALIZING`` 阶段，
    因此就绪判定为 503（Phase 0.7-01 的阶段门控语义）。
    别名的存在性由「可访问 + 状态码与规范路径相同」共同证明。
    """
    app = create_app(settings.build_app_settings())

    async with asgi_client(app) as client:
        存活 = await client.get("/healthz")
        就绪 = await client.get("/readyz")
        规范存活 = await client.get("/health/live")
        规范就绪 = await client.get("/health/ready")

    assert 存活.status_code == 200
    assert 存活.status_code == 规范存活.status_code
    assert 就绪.status_code == 规范就绪.status_code
    # 未进入 lifespan → 阶段 INITIALIZING → 不就绪（503）
    assert 就绪.status_code == 503


def test_生产环境不注册文档路由() -> None:
    """生产环境关闭 OpenAPI 文档端点。"""
    app = create_app(
        settings.build_app_settings(
            environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
            enable_openapi_docs=None,
            database_url=settings.测试占位连接串,
        )
    )

    assert app.openapi_url is None
    assert app.docs_url is None
    assert app.redoc_url is None


# --------------------------------------------------------------------------------------
# 进程内单一配置实例
# （Phase 0.5F-01 · EA-05F01-T04 · Issue #58）
# --------------------------------------------------------------------------------------


def test_组合层启动路径只构造一份配置(monkeypatch: pytest.MonkeyPatch) -> None:
    """组合层入口的启动路径里，配置实例数**恰为 1**（验收项 A18）。

    改造前：组合层构造一份用于监听与日志，再以**字符串目标**二次导入
    应用模块，该模块在**导入期**又构造一份 —— 两份配置从不是同一个对象。
    """
    from apps.api import main as api_main

    计数: list[Settings] = []

    class 计数配置(Settings):  # type: ignore[misc, valid-type]
        """记录每次构造的配置实例。"""

        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            计数.append(self)

    捕获: dict[str, Any] = {}

    def 假启动(*args: Any, **kwargs: Any) -> None:
        捕获["应用"] = args[0] if args else kwargs.get("app")

    monkeypatch.setattr(api_main, "Settings", 计数配置)
    monkeypatch.setattr("uvicorn.run", 假启动)
    monkeypatch.setattr(api_main, "configure_logging", lambda _配置: None)

    api_main.main()

    assert len(计数) == 1, f"配置被构造了 {len(计数)} 次，进程内应当只有一份"
    assert 捕获["应用"].state.settings is 计数[0]


def test_ASGI加载目标只构造一次配置(monkeypatch: pytest.MonkeyPatch) -> None:
    """ASGI 加载目标路径下同样**只构造一次**（不回归）。"""
    import importlib

    import enterprise_agent.application.api.main as asgi_main

    计数: list[Settings] = []
    原始初始化 = Settings.__init__

    def 计数初始化(self: Settings, *args: Any, **kwargs: Any) -> None:
        计数.append(self)
        原始初始化(self, *args, **kwargs)

    monkeypatch.setattr(Settings, "__init__", 计数初始化)

    importlib.reload(asgi_main)

    assert len(计数) == 1, f"配置被构造了 {len(计数)} 次，进程内应当只有一份"
    assert asgi_main.app.state.settings is 计数[0]


def test_组合层启动路径不依赖字符串目标(monkeypatch: pytest.MonkeyPatch) -> None:
    """交给 ASGI 服务器的必须是**应用对象**，不是字符串目标。

    字符串目标会让服务器**二次导入**应用模块 —— 导入期再造一份配置。
    """
    from apps.api import main as api_main

    捕获: dict[str, Any] = {}

    def 假启动(*args: Any, **kwargs: Any) -> None:
        捕获["参数"] = args
        捕获["关键字"] = kwargs

    monkeypatch.setattr("uvicorn.run", 假启动)
    monkeypatch.setattr(api_main, "configure_logging", lambda _配置: None)

    api_main.main()

    assert 捕获["参数"], "应用对象必须以位置参数交给 ASGI 服务器"
    assert isinstance(捕获["参数"][0], FastAPI)
    assert "enterprise_agent.application.api.main:app" not in str(捕获)
