"""进程内 ASGI 调用能力。

形态已确认（`enterprise-backend-testing` SKILL §5.5）：**不起 uvicorn、不占端口**，
用 httpx 家族的异步客户端 + ASGITransport 直接在进程内调用 ASGI 应用。

为什么需要这一层封装（而不是每个用例自己写 ``httpx.AsyncClient(...)``）：

* **生命周期**：``AsyncClient`` 必须关闭，否则连接池泄漏；
  用上下文管理器保证「一定关」。
* **参数一致**：``base_url`` / ``timeout`` 在一处定义，避免各用例各写各的。
* **后续接入点**：FastAPI 应用落地后，只需在 ``tests/conftest.py`` 里加一个
  ``app`` 夹具，本模块的接口不需要改。

**当前状态**：FastAPI 已引入（fastapi 0.165.0 / starlette 1.10.0，锁定于
``backend/uv.lock``），应用实例由 ``tests/conftest.py`` 的 ``app`` 夹具提供；
本模块仍然**不创建任何应用**，只提供「给定一个 ASGI 可调用对象 → 返回一个
已配置好的客户端」的能力。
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
    raise_app_exceptions: bool = True,
    **client_kwargs: Any,
) -> httpx.AsyncClient:
    """构造一个直连给定 ASGI 应用的异步客户端。

    .. note::
       调用方**必须**关闭返回的客户端 —— 优先用 :func:`asgi_client` 上下文管理器。

    :param app: ASGI 应用（``app(scope, receive, send)``）。
    :param base_url: base URL，httpx 在 ASGI 模式下必需。
    :param timeout: 请求超时（秒）。
    :param raise_app_exceptions: 应用内部抛出的异常是否向客户端传播。
        默认 ``True``（失败不伪装成通过）；需要断言「异常已被统一处理器
        转成 500 响应」时置为 ``False``，此时由应用自己产出的响应会被返回。
    :param client_kwargs: 透传给 ``httpx.AsyncClient`` 的其余参数。
    """
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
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
    raise_app_exceptions: bool = True,
    **client_kwargs: Any,
) -> AsyncIterator[httpx.AsyncClient]:
    """ASGI 客户端上下文管理器 —— 退出时**一定**关闭客户端。

    ::

        async with asgi_client(app) as client:
            response = await client.get("/health")
    """
    client = build_asgi_client(
        app,
        base_url=base_url,
        timeout=timeout,
        raise_app_exceptions=raise_app_exceptions,
        **client_kwargs,
    )
    try:
        yield client
    finally:
        await client.aclose()
