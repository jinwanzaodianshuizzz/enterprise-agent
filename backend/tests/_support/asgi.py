"""进程内 ASGI 调用能力。

形态已确认（`enterprise-backend-testing` SKILL §5.5）：**不起 uvicorn、不占端口**，
用 httpx 家族的异步客户端 + ASGITransport 直接在进程内调用 ASGI 应用。

为什么需要这一层封装（而不是每个用例自己写 ``httpx.AsyncClient(...)``）：

* **生命周期**：``AsyncClient`` 必须关闭，否则连接池泄漏；
  用上下文管理器保证「一定关」。
* **参数一致**：``base_url`` / ``timeout`` 在一处定义，避免各用例各写各的。
* **后续接入点**：FastAPI 应用落地后，只需在 ``tests/conftest.py`` 里加一个
  ``app`` 夹具，本模块的接口不需要改。

**当前状态**：FastAPI 尚未引入（版本未锁定），因此本模块**不创建任何应用**，
只提供「给定一个 ASGI 可调用对象 → 返回一个已配置好的客户端」的能力。
调用方可以传入任意 ASGI 应用（包括测试自建的最小应用）来验证本模块可用。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx

#: ASGI 应用的可调用类型。
#:
#: 用 ``Callable[..., Any]`` 而非精确的 ASGI 签名 —— 精确签名在不同
#: starlette / fastapi 版本间有差异，测试支撑代码不应被版本细节绑死。
AsgiApp = Callable[..., Any]

#: 进程内调用的默认 base_url —— httpx 要求 ASGI 模式下必须有 base_url。
DEFAULT_BASE_URL = "http://testserver"

#: 默认超时（秒）—— 进程内调用本应毫秒级完成，
#: 超过这个时间说明是被测代码卡住了，而不是「网络慢」。
DEFAULT_TIMEOUT = 10.0


def build_asgi_client(
    app: AsgiApp,
    *,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = DEFAULT_TIMEOUT,
    **client_kwargs: Any,
) -> httpx.AsyncClient:
    """构造一个直连给定 ASGI 应用的异步客户端。

    .. note::
       调用方**必须**关闭返回的客户端 —— 优先用 :func:`asgi_client` 上下文管理器。

    :param app: ASGI 应用（``app(scope, receive, send)``）。
    :param base_url: base URL，httpx 在 ASGI 模式下必需。
    :param timeout: 请求超时（秒）。
    :param client_kwargs: 透传给 ``httpx.AsyncClient`` 的其余参数。
    """
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(
        transport=transport,
        base_url=base_url,
        timeout=timeout,
        **client_kwargs,
    )


@asynccontextmanager
async def asgi_client(
    app: AsgiApp,
    *,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = DEFAULT_TIMEOUT,
    **client_kwargs: Any,
) -> AsyncIterator[httpx.AsyncClient]:
    """ASGI 客户端上下文管理器 —— 退出时**一定**关闭客户端。

    ::

        async with asgi_client(app) as client:
            response = await client.get("/health")
    """
    client = build_asgi_client(app, base_url=base_url, timeout=timeout, **client_kwargs)
    try:
        yield client
    finally:
        await client.aclose()
