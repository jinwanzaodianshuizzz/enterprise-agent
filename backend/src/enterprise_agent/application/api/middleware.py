"""请求上下文与访问日志中间件。

两个中间件都用**原生 ASGI 形态**实现（不使用 ``BaseHTTPMiddleware``）：

* 少一层包裹，异常传播路径更短、行为更接近 ASGI 规范；
* 不引入框架内私有属性的依赖（除 lifespan 上下文，见 D12）。

中间件顺序（starlette 的 ``add_middleware`` 是**后进先出**，
即越晚添加的越外层）::

    外层  RequestContextMiddleware（建立 / 清理请求上下文 + 生成 / 透传 request_id）
          AccessLogMiddleware（结构化访问日志 + 耗时）
          CORSMiddleware
          UnhandledExceptionMiddleware（未预期异常 → 统一 500 信封）
    内层  路由 → 异常处理器
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.shared.request_context import (
    RequestContext,
    bind_request_context,
    reset_request_context,
)
from enterprise_agent.shared.utils.ids import new_uuid7

logger = logging.getLogger(__name__)

#: ASGI 作用域类型 —— 只有 HTTP 作用域需要处理。
Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

#: 合规的请求 ID 字符集 —— 只允许字母、数字、下划线与连字符。
#:
#: **必须用 ``\Z`` 而不是 ``$``**：Python 的 ``$``（未开 ``MULTILINE``）匹配的是
#: 「字符串末尾**或末尾换行之前**」—— ``"abc-123\n"`` 会被判为**匹配**！
#: 那样一个带换行的客户端可控值就能进入响应头与日志 —— **日志注入**。
#: ``\Z`` 只匹配真正的字符串末尾。
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+\Z")


def _sanitize_request_id(value: str | None, max_length: int) -> str | None:
    """校验客户端传入的请求 ID。

    客户端可控的值必须**先校验再使用** —— 否则日志注入与超长值都会成问题。

    **不裁剪空白**：规格 D2 定的字符集是 ``^[A-Za-z0-9_-]+$`` —— **不含空白**；
    A3 要求「含空白的 ID **丢弃并替换**为新生成值」。因此**首尾空白同样算非法**
    （``" abc "`` 整体非法，而不是裁成 ``"abc"`` 后沿用）。

    这里**不做 strip** 的另一个理由：裁剪会让「非法值」与「合法值」产生
    两套解释 —— 同一个客户端请求，换一个 HTTP 客户端（是否自动去 OWS）
    就得到不同的 request_id，行为不可预期。
    """
    if not value:
        return None
    if len(value) > max_length:
        return None
    if not _REQUEST_ID_PATTERN.match(value):
        return None
    return value


def _extract_client_host(scope: Scope) -> str | None:
    """取出 ASGI 作用域里的对端地址。

    **只取作用域里的对端地址**，不解析 ``X-Forwarded-For`` /
    ``X-Real-IP`` —— 代理头可被客户端任意伪造，直接采信等于把
    「来源 IP」变成可伪造字段（Spec D10）。

    当前阶段该值只作上下文信息，**不参与任何判定**（限流、审计都在范围外）。
    """
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client:
        host = client[0]
        if isinstance(host, str) and host:
            return host
    return None


class RequestContextMiddleware:
    """建立 / 清理请求上下文，并生成 / 透传 ``request_id``。

    请求 ID 是「请求入口 → 服务端日志 → 后续 Runtime 的
    ``ExecutionContext.request_id``」的串联点（Phase 0.4A 用户故事 9）。

    **职责边界**（Spec「核心组件」表）：本中间件**只管上下文与标识** ——
    不记访问日志、不处理异常语义（那分别属于
    :class:`AccessLogMiddleware` 与错误边界）。

    **双写**（Spec D8）：同一个 :class:`RequestContext` 实例同时写入
    ``scope["state"]``（HTTP 接入层读取）与 ``contextvars``（跨层读取），
    两者**同源同值**，不存在分叉的可能。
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
            # 走工程统一的 UUID 入口（ADR-0015）—— UUIDv7 时间有序，
            # request_id 天然按发生时间排序。输出格式与旧的 uuid4().hex
            # 完全一致（32 位小写十六进制），既有校验与断言不受影响。
            request_id = new_uuid7().hex

        context = RequestContext(
            request_id=request_id,
            method=str(scope.get("method") or ""),
            # ASGI 的 ``path`` 天然不含 query string —— query 常含 token。
            path=str(scope.get("path") or ""),
            client_host=_extract_client_host(scope),
        )

        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["request_context"] = context

        async def send_with_request_id(message: Message) -> None:
            """在响应头里回写 request_id。"""
            if message["type"] == "http.response.start":
                response_headers = message.setdefault("headers", [])
                response_headers.append((self._header_name, request_id.encode("latin-1")))
            await send(message)

        # 绑定与解绑**成对**（Spec「请求处理流程」）：无论下游正常返回还是
        # 抛异常，``finally`` 都会执行 → 上下文不跨请求泄漏。
        # 解绑用 token 精确还原，不是「置空」。
        token = bind_request_context(context)
        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            reset_request_context(token)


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
