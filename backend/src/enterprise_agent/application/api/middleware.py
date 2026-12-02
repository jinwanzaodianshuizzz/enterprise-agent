"""请求上下文与访问日志中间件。

两个中间件都用**原生 ASGI 形态**实现（不使用 ``BaseHTTPMiddleware``）：

* 少一层包裹，异常传播路径更短、行为更接近 ASGI 规范；
* 不引入框架内私有属性的依赖（除 lifespan 上下文，见 D12）。

中间件顺序（starlette 的 ``add_middleware`` 是**后进先出**，
即越晚添加的越外层）::

    外层  RequestContextMiddleware（生成 / 透传 request_id）
          AccessLogMiddleware（结构化访问日志 + 耗时）
          CORSMiddleware
          UnhandledExceptionMiddleware（未预期异常 → 统一 500 信封）
    内层  路由 → 异常处理器
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from enterprise_agent.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

#: ASGI 作用域类型 —— 只有 HTTP 作用域需要处理。
Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

#: 合规的请求 ID 字符集 —— 只允许字母、数字、下划线与连字符。
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


def _sanitize_request_id(value: str | None, max_length: int) -> str | None:
    """校验客户端传入的请求 ID。

    客户端可控的值必须**先校验再使用** —— 否则日志注入与超长值都会成问题。
    """
    if not value:
        return None
    candidate = value.strip()
    if not candidate or len(candidate) > max_length:
        return None
    if not _REQUEST_ID_PATTERN.match(candidate):
        return None
    return candidate


class RequestContextMiddleware:
    """生成 / 透传 ``request_id``，并回写到响应头。

    请求 ID 是「请求入口 → 服务端日志 → 后续 Runtime 的
    ``ExecutionContext.request_id``」的串联点（Phase 0.4A 用户故事 9）。
    """

    def __init__(self, app: Callable[..., Awaitable[None]], settings: Settings) -> None:
        """初始化中间件。

        :param app: 下游 ASGI 应用。
        :param settings: 提供请求头名称与长度上限。
        """
        self.app = app
        self._header_name = settings.request_id_header.lower().encode("latin-1")
        self._max_length = settings.max_request_id_length
        self._accept_incoming = settings.accept_incoming_request_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理一次 ASGI 调用。"""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        request_id = None
        if self._accept_incoming:
            incoming = headers.get(self._header_name)
            if incoming is not None:
                request_id = _sanitize_request_id(
                    incoming.decode("latin-1", errors="ignore"), self._max_length
                )
        if request_id is None:
            request_id = uuid.uuid4().hex

        state = scope.setdefault("state", {})
        state["request_id"] = request_id

        async def send_with_request_id(message: Message) -> None:
            """在响应头里回写 request_id。"""
            if message["type"] == "http.response.start":
                response_headers = message.setdefault("headers", [])
                response_headers.append((self._header_name, request_id.encode("latin-1")))
            await send(message)

        await self.app(scope, receive, send_with_request_id)


class AccessLogMiddleware:
    """输出结构化访问日志。

    记录的是**非敏感元数据**：方法、路径、状态码、耗时、request_id。
    请求体、查询串中的敏感值、凭据一律不记录（``CLAUDE.md`` §4 红线 14）。
    """

    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        """初始化中间件。

        :param app: 下游 ASGI 应用。
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理一次 ASGI 调用。"""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        state = scope.get("state") or {}
        request_id = state.get("request_id", "")
        started = time.perf_counter()
        status_code = 500

        async def send_with_capture(message: Message) -> None:
            """捕获响应状态码。"""
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_with_capture)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.info(
                "访问请求 method=%s path=%s status=%s duration_ms=%s request_id=%s",
                scope.get("method", "-"),
                scope.get("path", "-"),
                status_code,
                duration_ms,
                request_id,
                extra={
                    "method": scope.get("method", "-"),
                    "path": scope.get("path", "-"),
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                    "request_id": request_id,
                },
            )


__all__ = ["AccessLogMiddleware", "RequestContextMiddleware"]
