"""中间件契约的回归守护
（Phase 0.5E-01 · EA-05E01-T06 补充 · Issue #44）。

**为什么单独一个文件**：规格里三条验收项此前**只有实现、没有守护** ——
它们描述的是「行为约束」，而行为约束一旦没有断言，任何人改代码都不会变红。
本文件把这三条**固化成断言**。

1. **A11 —— 中间件注册顺序与职责边界不变**。顺序是本阶段的**红线**：
   错误边界必须位于 CORS **内侧**，否则它产出的 500 信封会在最外层生成，
   **丢掉** ``CORS`` 头与 ``X-Request-ID``。顺序错了测试全绿 —— 直到线上
   出问题时才发现 500 响应没有 CORS 头。

2. **A9 / D15 —— 访问日志只记 path，绝不记 query string**。查询串里常有
   token、口令一类的敏感值（红线 14）。当前实现取 ASGI 的 ``scope["path"]``
   （天然不含查询串）—— 但**没有断言**守着它：有人改成
   ``scope["query_string"]`` 或把查询串拼进 path，测试仍然全绿。

3. **D10 —— ``client_host`` 只取作用域对端地址，不采信代理头**。
   ``X-Forwarded-For`` / ``X-Real-IP`` 可被客户端任意伪造 —— 直接采信等于
   把「来源 IP」变成可伪造字段。当前实现只读 ``scope["client"]``，但同样
   **没有反向断言**：加了代理头之后 ``client_host`` 是否仍不被污染，无人验证。

**接缝**：进程内 ASGI 调用（``tests/_support/asgi.py``）—— 不起真实端口。
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI, Request

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.api.middleware import (
    AccessLogMiddleware,
    RequestContextMiddleware,
)
from enterprise_agent.infrastructure.logging.setup import JsonFormatter
from enterprise_agent.shared.request_context import current_request_context

from ..._support.asgi import asgi_client
from ...settings import build_app_settings

pytestmark = [pytest.mark.integration, pytest.mark.contract]


# --------------------------------------------------------------------------------------
# 测试专用路由（只存在于测试应用）
# --------------------------------------------------------------------------------------


async def _读上下文(request: Request) -> dict[str, Any]:
    """回显服务端读到的请求上下文 —— 用于观察 ``client_host``。"""
    上下文 = current_request_context()
    return {
        "client_host": 上下文.client_host if 上下文 is not None else None,
        "path": 上下文.path if 上下文 is not None else None,
    }


# --------------------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------------------


@pytest.fixture
def 契约应用() -> FastAPI:
    """装配好的应用实例（含测试专用路由）。"""
    应用 = create_app(build_app_settings())
    应用.add_api_route("/测试/上下文", _读上下文, methods=["GET"])
    return 应用


@pytest.fixture
def 日志捕获() -> Iterator[io.StringIO]:
    """捕获日志输出（复刻生产根 Handler 的 Formatter 组合）。

    根记录器级别临时降到 ``DEBUG``（访问日志是 INFO 级），退出时还原。
    """
    缓冲 = io.StringIO()
    处理器 = logging.StreamHandler(缓冲)
    处理器.setFormatter(JsonFormatter())

    根 = logging.getLogger()
    原级别 = 根.level
    根.setLevel(logging.DEBUG)
    根.addHandler(处理器)
    try:
        yield 缓冲
    finally:
        根.removeHandler(处理器)
        根.setLevel(原级别)


def _解析日志(缓冲: io.StringIO) -> list[dict[str, Any]]:
    """把捕获到的日志解析成 JSON 记录列表。"""
    记录: list[dict[str, Any]] = []
    for 行 in 缓冲.getvalue().splitlines():
        if 行.strip():
            记录.append(json.loads(行))
    return 记录


def _访问日志(缓冲: io.StringIO) -> list[dict[str, Any]]:
    """挑出访问日志记录 —— 由 ``AccessLogMiddleware`` 产出。"""
    return [记录 for 记录 in _解析日志(缓冲) if 记录.get("path") is not None]


# --------------------------------------------------------------------------------------
# A11 —— 中间件注册顺序
# --------------------------------------------------------------------------------------


def test_A11_中间件注册顺序为请求上下文在最外层(契约应用: FastAPI) -> None:
    """A11：中间件顺序固定为「请求上下文 → 访问日志 → CORS → 错误边界 → 路由」。

    starlette 的 ``add_middleware`` 把新中间件插到列表**最前**，且
    ``build_middleware_stack`` 按列表顺序**由外向内**包裹 ——
    因此 ``app.user_middleware`` 的列表顺序就是**外→内**。

    **这条断言的价值在于「顺序反了会变红」**：错误边界若被移到 CORS 外侧，
    它产出的 500 信封就在最外层生成 —— **丢掉** CORS 头与 ``X-Request-ID``，
    而既有测试全部照常通过。
    """
    类型序列 = [中间件.cls for 中间件 in 契约应用.user_middleware]

    assert 类型序列 == [
        # 外 → 内
        RequestContextMiddleware,
        AccessLogMiddleware,
        _CORS类型(),
        _错误边界类型(),
    ], f"中间件注册顺序不符：{类型序列}"  # type: ignore[comparison-overlap]


def _错误边界类型() -> type[Any]:
    """错误边界中间件类型（从应用装配里取，避免硬编码 import 路径）。"""
    from enterprise_agent.application.api.errors import UnhandledExceptionMiddleware

    return UnhandledExceptionMiddleware


def _CORS类型() -> type[Any]:
    """CORS 中间件类型。"""
    from starlette.middleware.cors import CORSMiddleware

    return CORSMiddleware


@pytest.mark.asyncio
async def test_A11_错误边界位于CORS内侧保证500响应带CORS头(契约应用: FastAPI) -> None:
    """A11 的**行为面**：500 信封必须同时带 CORS 头与 ``X-Request-ID``。

    顺序错位的后果在这里直接可见 —— 响应头少一个，调用方的浏览器就拿不到
    跨域错误详情。
    """
    应用 = 契约应用
    应用.add_api_route("/测试/未预期异常", _未预期异常路由, methods=["GET"])

    async with asgi_client(应用, raise_app_exceptions=False) as 客户端:
        响应 = await 客户端.get(
            "/测试/未预期异常",
            headers={"Origin": "http://localhost:5173"},
        )

    assert 响应.status_code == 500
    assert 响应.headers.get("access-control-allow-origin"), "500 响应缺少 CORS 头"
    assert 响应.headers.get("x-request-id"), "500 响应缺少 X-Request-ID"


async def _未预期异常路由() -> None:
    """抛出未预期异常。"""
    raise RuntimeError("测试用未预期异常")


# --------------------------------------------------------------------------------------
# A9 / D15 —— 访问日志不含查询串
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_A9_访问日志不含查询串(契约应用: FastAPI, 日志捕获: io.StringIO) -> None:
    """A9 / D15：访问日志只记 path，**查询串绝不进日志**。

    查询串常携带 token 一类的敏感值（红线 14）。
    """
    敏感值 = "口令-SENTINEL-9f3a"

    async with asgi_client(契约应用) as 客户端:
        await 客户端.get(f"/测试/上下文?token={敏感值}&page=2")

    访问 = _访问日志(日志捕获)
    assert len(访问) == 1, f"应有 1 条访问日志，实际 {len(访问)} 条"
    记录 = 访问[0]
    assert 记录["path"] == "/测试/上下文", f"访问日志的 path 不对：{记录['path']}"
    assert "?" not in 记录["path"]
    assert 敏感值 not in json.dumps(记录, ensure_ascii=False), "查询串进了访问日志"
    assert "token=" not in json.dumps(记录, ensure_ascii=False), "查询串进了访问日志"


@pytest.mark.asyncio
async def test_A9_访问日志含状态码耗时与请求ID(
    契约应用: FastAPI, 日志捕获: io.StringIO
) -> None:
    """A9：访问日志记录**非敏感元数据** —— 方法 / 路径 / 状态码 / 耗时 / request_id。"""
    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.get("/测试/上下文")

    访问 = _访问日志(日志捕获)
    assert len(访问) == 1, f"应有 1 条访问日志，实际 {len(访问)} 条"
    记录 = 访问[0]
    assert 记录["method"] == "GET"
    assert 记录["status_code"] == 响应.status_code
    assert 记录["request_id"] == 响应.headers.get("x-request-id")
    assert isinstance(记录["duration_ms"], (int, float))


@pytest.mark.asyncio
async def test_A9_异常路径同样记录访问日志(
    契约应用: FastAPI, 日志捕获: io.StringIO
) -> None:
    """A9：异常路径下访问日志**照常记录**（状态码记 500）—— 不许丢日志。"""
    应用 = 契约应用
    应用.add_api_route("/测试/未预期异常", _未预期异常路由, methods=["GET"])

    async with asgi_client(应用, raise_app_exceptions=False) as 客户端:
        响应 = await 客户端.get("/测试/未预期异常")

    assert 响应.status_code == 500
    访问 = _访问日志(日志捕获)
    assert len(访问) == 1, f"应有 1 条访问日志，实际 {len(访问)} 条"
    assert 访问[0]["status_code"] == 500


# --------------------------------------------------------------------------------------
# D10 —— 不采信代理头
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_D10_代理头不影响上下文的对端地址(契约应用: FastAPI) -> None:
    """D10：``X-Forwarded-For`` / ``X-Real-IP`` **不得**污染 ``client_host``。

    代理头可被客户端任意伪造 —— 采信它等于把「来源 IP」变成可伪造字段。
    """
    伪造地址 = "203.0.113.66"

    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.get(
            "/测试/上下文",
            headers={
                "X-Forwarded-For": 伪造地址,
                "X-Real-IP": 伪造地址,
                "Forwarded": f"for={伪造地址}",
            },
        )

    assert 响应.status_code == 200
    内容 = 响应.json()
    assert 内容["client_host"] != 伪造地址, "上下文采信了可伪造的代理头"
