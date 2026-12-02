"""进程内 ASGI 调用能力的自检。

验证的是**测试支撑代码本身**是否可用（`enterprise-backend-testing` SKILL §5.5）：

* ``httpx.AsyncClient`` + ``httpx.ASGITransport`` 能在进程内完成一次请求；
* 上下文管理器退出后客户端一定被关闭；
* 请求 / 响应 / 异常路径都能走通。

**不创建 FastAPI 应用** —— FastAPI 尚未引入（版本未锁定）。
这里用一个**最小的原生 ASGI 可调用对象**验证调用链本身可用，
它不冒充业务应用，只证明「进程内 ASGI 调用」这条路是通的。
"""

from __future__ import annotations

from typing import Any

import pytest

from .._support.asgi import DEFAULT_BASE_URL, asgi_client, build_asgi_client

pytestmark = pytest.mark.unit


async def _最小ASGI应用(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """最小 ASGI 应用 —— 只回一个固定 JSON。

    刻意用原生 ASGI 签名（不依赖任何 Web 框架），
    这样测试支撑代码不会与未来的 starlette / fastapi 版本耦合。
    """
    assert scope["type"] == "http"
    body = b'{"status":"ok"}'
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _抛错ASGI应用(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """最小 ASGI 应用 —— 故意抛异常。"""
    raise RuntimeError("应用内部错误")


@pytest.mark.asyncio
async def test_进程内ASGI调用可用() -> None:
    """ASGITransport 能在进程内完成一次完整的请求 / 响应。"""
    async with asgi_client(_最小ASGI应用) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_客户端使用默认base_url() -> None:
    """httpx 在 ASGI 模式下要求 base_url —— 默认值必须是合法绝对 URL。"""
    client = build_asgi_client(_最小ASGI应用)
    try:
        assert str(client.base_url) == DEFAULT_BASE_URL
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_上下文管理器退出后客户端已关闭() -> None:
    """客户端必须在退出上下文时被关闭 —— 否则连接池泄漏。"""
    async with asgi_client(_最小ASGI应用) as client:
        await client.get("/health")

    assert client.is_closed


@pytest.mark.asyncio
async def test_应用抛出异常时异常向上传播() -> None:
    """应用内部的异常必须原样传播，不能被客户端吞掉 —— 否则失败会被伪装成通过。"""
    with pytest.raises(RuntimeError, match="应用内部错误"):
        async with asgi_client(_抛错ASGI应用) as client:
            await client.get("/boom")


@pytest.mark.asyncio
async def test_非200响应可被断言() -> None:
    """响应状态码与响应头都能正常读取。"""

    async def _返回404(scope: dict[str, Any], receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 404,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": '{"detail":"未找到"}'.encode()})

    async with asgi_client(_返回404) as client:
        response = await client.get("/missing")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"


@pytest.mark.asyncio
async def test_自定义base_url生效() -> None:
    """base_url 可覆盖 —— 不同租户 / 不同网关场景下会用到。"""
    async with asgi_client(_最小ASGI应用, base_url="http://tenant-a.local") as client:
        response = await client.get("/health")
    assert response.status_code == 200
