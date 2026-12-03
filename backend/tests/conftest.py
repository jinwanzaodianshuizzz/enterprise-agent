"""测试全局入口。

职责边界：

* **配置入口**：所有环境变量的读取集中在 :mod:`tests.settings`。
* **全局 Fixtures**：只放**跨层通用**且当前确有用途的夹具。
  数据库专属逻辑（连接串、psql 定位、临时库生命周期、失败留痕等）
  留在 ``tests/integration/database/conftest.py``。
* **不重复数据库专属逻辑**：不同层各自实现一遍连接管理，是隔离失效的温床。

这里**不放** autouse 的环境断言 —— unit 层用例不依赖任何外部服务，
不应因为数据库实例配置有误而失败。

尚未落地的模块（RabbitMQ / Milvus / MinIO）
**不预留**夹具 —— 等对应模块真正开发时再按当时的接口形状补，
避免写出与最终接口对不上的空壳夹具。

Redis 已有专属夹具（``tests/integration/redis/conftest.py``）——
独立测试实例、逐用例 key 前缀、失败留痕。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from fastapi import FastAPI

from enterprise_agent.application.api.app import create_app

from . import settings
from ._support.asgi import build_asgi_client

# --------------------------------------------------------------------------------------
# 全局配置快照
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TestEnvironment:
    """测试运行环境的**不可变快照**。

    在会话开始时一次性解析，之后所有夹具与用例都读这份快照 ——
    避免同一进程内配置中途被改（``os.environ`` 是全局可变状态）。
    """

    repo_root: Path
    admin_database_url: str
    admin_host: str
    admin_port: int | None
    admin_database: str
    psql_binary: str | None
    allow_nonlocal_admin: bool
    allow_destructive: bool
    require_explicit_admin_url: bool
    generic_url_env_vars: tuple[str, ...]


def _build_environment() -> TestEnvironment:
    """解析当前测试环境配置（一次性）。"""
    parsed = urlparse(settings.ADMIN_DATABASE_URL)
    return TestEnvironment(
        repo_root=settings.REPO_ROOT,
        admin_database_url=settings.ADMIN_DATABASE_URL,
        admin_host=parsed.hostname or "",
        admin_port=parsed.port,
        admin_database=(parsed.path or "").lstrip("/"),
        psql_binary=settings.PSQL_BINARY,
        allow_nonlocal_admin=settings.ALLOW_NONLOCAL_ADMIN,
        allow_destructive=settings.ALLOW_DESTRUCTIVE,
        require_explicit_admin_url=settings.REQUIRE_EXPLICIT_ADMIN_URL,
        generic_url_env_vars=settings.generic_url_env_vars_present(),
    )


def _safe_endpoint(database_url: str) -> str:
    """从连接串里取出可安全展示的端点（主机/端口/库名），**不含口令**。

    报告头会进 CI 日志，连接串可能带口令 —— 展示时必须脱敏。
    """
    try:
        parsed = urlparse(database_url)
    except ValueError:  # pragma: no cover - 非 URL 形态的 DSN
        return "<无法解析>"
    host = parsed.hostname or "?"
    port = f":{parsed.port}" if parsed.port else ""
    database = parsed.path.lstrip("/") or "?"
    return f"{host}{port}/{database}"


# --------------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def test_environment() -> TestEnvironment:
    """测试环境配置快照（会话级，只读）。"""
    return _build_environment()


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """仓库根目录。"""
    return settings.REPO_ROOT


@pytest.fixture(scope="session")
def app() -> FastAPI:
    """FastAPI 应用实例（会话级，只装配一次）。

    注入的是**测试专用配置**（``tests.settings.build_app_settings``）——
    不读本机环境变量，避免开发者残留的 ``EA_*`` 变量影响测试结果。

    生命周期（lifespan）**不在本夹具内启动**：``httpx.ASGITransport``
    不触发 lifespan 事件，需要覆盖 lifespan 的用例请显式进入
    ``app.router.lifespan_context(app)``（见 ``tests/unit/test_lifespan.py``）。
    """
    return create_app(settings.build_app_settings())


@pytest.fixture
def sentinel_secret() -> str:
    """哨兵凭据值 —— 用于断言「敏感值没有出现在 X 里」。

    刻意使用**明显虚构**的取值（SKILL §6.4）：真实凭据绝不进测试代码，
    而哨兵值要足够独特，断言才有意义。
    """
    return f"SENTINEL_SECRET_{uuid.uuid4().hex}"


@pytest.fixture
def make_asgi_client() -> Callable[..., httpx.AsyncClient]:
    """构造进程内 ASGI 客户端的工厂。

    FastAPI 应用落地后，只需在应用层补一个 ``app`` 夹具，
    本工厂的用法**不需要改动**：

    ::

        async def test_健康检查(app, make_asgi_client):
            client = make_asgi_client(app)
            try:
                response = await client.get("/health")
            finally:
                await client.aclose()
    """
    return build_asgi_client


# --------------------------------------------------------------------------------------
# 报告
# --------------------------------------------------------------------------------------


def pytest_report_header(config: pytest.Config) -> list[str]:
    """在测试报告头部打印关键配置 —— CI 日志里能直接看出测试连的是哪个实例。

    只展示端点，**不展示口令**。
    """
    environment = _build_environment()
    lines = [
        f"测试管理库端点: {_safe_endpoint(environment.admin_database_url)}",
        f"psql 客户端: {environment.psql_binary or '<未找到>'}",
    ]
    if environment.generic_url_env_vars:
        lines.append(
            "提示: 检测到通用数据库 URL 环境变量 "
            f"{list(environment.generic_url_env_vars)} —— 测试**不读取**它们，"
            "测试目标只由 EA_TEST_ADMIN_DATABASE_URL 决定。"
        )
    return lines


@pytest.fixture(autouse=True)
def _no_cross_test_state_leak() -> Iterator[None]:
    """确保用例之间不残留可变全局状态。

    本项目当前还没有需要清理的全局可变状态（无全局缓存、无单例连接池）；
    这个夹具是一道**占位护栏** —— 一旦将来引入此类状态，
    在这里统一清理比事后逐个排查可靠。

    它现在是空操作，但保留在代码里是为了让「跨用例状态隔离」这件事
    在代码里**可见**，而不是靠默契。
    """
    yield
