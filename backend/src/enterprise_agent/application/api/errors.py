"""HTTP 异常处理与统一错误信封。

**错误信封契约**（ADR-0020 D2）::

    {
      "error": {
        "code": "...",
        "category": "...",
        "message": "...",
        "request_id": "..."
      }
    }

与工具调用契约 ``ToolResult`` / ``ToolError``（``CLAUDE.md`` §5.6）**共用错误分类
枚举，但不共用数据结构** —— 工具错误要能安全回传给 LLM 继续推理，
HTTP 错误要给前端展示与排障，信息需求不同。

**内部诊断信息与面向调用方的信息严格分离**：异常堆栈、``details`` 只进日志，
不进响应体（``CLAUDE.md`` §4 红线 14、§5.6）。

**未预期异常（500）的产出方是 :class:`UnhandledExceptionMiddleware`**，
不是 FastAPI 的 ``Exception`` 处理器 —— 后者挂在整栈最外层的
``ServerErrorMiddleware`` 上，其响应不经过 CORS 与请求上下文中间件，
会丢掉 CORS 头与 ``X-Request-ID``（详见该中间件说明）。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from enterprise_agent.application.api.deps import get_settings
from enterprise_agent.application.api.exceptions import status_for_exception
from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError, mark_exception_logged

logger = logging.getLogger(__name__)

#: 面向调用方的通用内部错误文案 —— 不含任何内部细节。
_GENERIC_INTERNAL_MESSAGE = "服务器内部错误"


class ErrorBody(BaseModel):
    """错误信封的 ``error`` 字段。

    前四个字段是**必需**的（ADR-0020 D2）；``details`` 是**可选**扩展
    （ADR-0021 D2），只承载**面向调用方的安全信息** —— 堆栈、凭据、
    内部路径一律不进这里（``CLAUDE.md`` §4 红线 14、§5.6）。
    """

    code: str = Field(description="稳定错误码，供调用方分支判断")
    category: ErrorCategory = Field(description="统一错误分类")
    message: str = Field(description="面向调用方的安全描述")
    request_id: str = Field(description="请求追踪 ID，与服务端日志一一对应")
    details: dict[str, Any] | None = Field(
        default=None, description="可选的调用方视角明细（如字段级校验信息）"
    )


class ErrorEnvelope(BaseModel):
    """统一错误信封。"""

    error: ErrorBody


def _extract_request_id(request: Request) -> str:
    """取出当前请求的追踪 ID。

    取不到时返回空字符串 —— 错误信封的 ``request_id`` 不允许缺失
    （前端需要它定位日志），但也不能因此让错误处理本身再抛异常。
    """
    state = request.scope.get("state")
    if isinstance(state, dict):
        value = state.get("request_id")
        if isinstance(value, str):
            return value
    return ""


def _details_allowed(request: Request) -> bool:
    """当前环境是否允许把内部诊断明细放进响应。

    生产环境恒为 ``False``（``CLAUDE.md`` §4 红线 14、ADR-0021 D2）。
    """
    try:
        settings = get_settings(request)
    except RuntimeError:  # pragma: no cover - 应用未正确装配时的兜底
        return False
    return settings.include_error_details


def _extract_field_details(exc: RequestValidationError) -> list[dict[str, str]]:
    """把 pydantic 的校验错误压成**调用方安全**的字段级明细。

    只保留字段路径、错误类型与提示文案 —— **不携带**输入值、
    不携带任何上下文对象（可能含敏感数据）。
    """
    details: list[dict[str, str]] = []
    for error in exc.errors():
        location = error.get("loc") or ()
        details.append(
            {
                "field": ".".join(str(part) for part in location),
                "type": str(error.get("type", "")),
                "message": str(error.get("msg", "")),
            }
        )
    return details


def _build_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    category: ErrorCategory,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    """构造统一错误信封响应。

    :param details: 可选的调用方视角明细；``None`` 表示不返回该字段。
    """
    envelope = ErrorEnvelope(
        error=ErrorBody(
            code=code,
            category=category,
            message=message,
            request_id=_extract_request_id(request),
            details=details,
        )
    )
    return JSONResponse(
        status_code=status_code,
        content=envelope.model_dump(mode="json", exclude_none=True),
    )


def _category_for_status(status_code: int) -> ErrorCategory:
    """把 HTTP 状态码映射到统一错误分类。"""
    if status_code == 401:
        return ErrorCategory.AUTHENTICATION_ERROR
    if status_code == 403:
        return ErrorCategory.PERMISSION_DENIED
    if status_code == 404:
        return ErrorCategory.RESOURCE_NOT_FOUND
    if status_code == 409:
        return ErrorCategory.APPROVAL_REQUIRED
    if status_code == 429:
        return ErrorCategory.RATE_LIMITED
    if status_code == 502:
        return ErrorCategory.UPSTREAM_ERROR
    if status_code == 503:
        return ErrorCategory.UPSTREAM_ERROR
    if status_code == 504:
        return ErrorCategory.TIMEOUT
    if status_code >= 500:
        return ErrorCategory.INTERNAL_ERROR
    return ErrorCategory.VALIDATION_ERROR


async def _handle_business_error(request: Request, exc: Exception) -> JSONResponse:
    """业务异常（``EnterpriseAgentError``）→ 错误信封。"""
    assert isinstance(exc, EnterpriseAgentError)
    logger.warning(
        "业务异常 code=%s category=%s request_id=%s",
        exc.code,
        exc.category.value,
        _extract_request_id(request),
        exc_info=False,
    )
    if exc.details:
        logger.debug("业务异常内部细节: %s", exc.details)
    # 业务诊断明细属内部信息：生产环境不外泄（ADR-0021 D2）。
    public_details = exc.details if _details_allowed(request) else None
    return _build_response(
        request,
        status_code=status_for_exception(exc),
        code=exc.code,
        category=exc.category,
        message=exc.message,
        details=public_details or None,
    )


async def _handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    """请求体 / 查询参数校验失败 → 422 错误信封。

    字段级细节只进日志：信封结构由 ADR-0020 锁定为四个字段，
    不擅自扩展（详见 Phase 0.4B 汇报「未解决问题」）。

    **日志与响应的明细同源**：两者都用 :func:`_extract_field_details`
    —— 只含 ``field`` / ``type`` / ``message``，**不含** pydantic 的
    ``input``（用户提交的原值，例如口令）。既有实现把 ``exc.errors()``
    整体写进日志，等于把用户原值落进日志文件（``CLAUDE.md`` §4 红线 14）。
    """
    assert isinstance(exc, RequestValidationError)
    logger.warning("请求参数校验失败 request_id=%s", _extract_request_id(request))
    logger.debug("参数校验细节: %s", _extract_field_details(exc))
    # 字段级校验信息属**调用方视角**（前端需要它指出是哪个字段不合法），
    # 与内部诊断信息不同，因此始终返回（ADR-0021 D2）。
    return _build_response(
        request,
        status_code=422,
        code=ErrorCategory.VALIDATION_ERROR.value,
        category=ErrorCategory.VALIDATION_ERROR,
        message="请求参数校验失败",
        details={"fields": _extract_field_details(exc)},
    )


async def _handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    """框架级 HTTP 异常（404 / 405 等）→ 错误信封。"""
    assert isinstance(exc, StarletteHTTPException)
    category = _category_for_status(exc.status_code)
    detail = exc.detail if isinstance(exc.detail, str) else None
    message = detail or category.value
    return _build_response(
        request,
        status_code=exc.status_code,
        code=category.value,
        category=category,
        message=message,
    )


async def _handle_unknown_error(request: Request, exc: Exception) -> JSONResponse:
    """未预期异常 → 500 错误信封（**最外层兜底**）。

    **不记日志**：未预期异常已由 :class:`UnhandledExceptionMiddleware` 记录
    堆栈。这里只兜住「连内层边界都没兜住」的极端情况（例如 CORS / 请求上下文
    中间件自身抛错）—— 此时响应由 Starlette 的 ``ServerErrorMiddleware`` 发出，
    不经过 CORS 与请求上下文，拿不到 CORS 头与 ``X-Request-ID``。

    堆栈与异常内容**只进日志**，响应体只给通用文案。
    """
    return _build_response(
        request,
        status_code=500,
        code=ErrorCategory.INTERNAL_ERROR.value,
        category=ErrorCategory.INTERNAL_ERROR,
        message=_GENERIC_INTERNAL_MESSAGE,
    )


class UnhandledExceptionMiddleware:
    """未预期异常的错误边界 —— 统一 500 错误信封的**唯一产出方**。

    **为什么不能交给 FastAPI 的 ``Exception`` 处理器**：FastAPI 把
    ``Exception`` / 500 处理器交给整栈**最外层**的 ``ServerErrorMiddleware``。
    它产出的响应是直接向外发出的，**不经过** CORS 中间件与
    ``RequestContextMiddleware`` —— 于是 500 响应既没有 CORS 头，也没有
    ``X-Request-ID``：浏览器跨域调用只能看到网络错误、读不到错误信封，
    也失去 ``request_id`` 的串联点。

    **本中间件的位置**：用户中间件的**最内层**（CORS 内侧、路由外侧）。
    它自己产出信封并直接发送，响应向外回传时才会依次被 CORS 与请求上下文
    补上 CORS 头与 ``X-Request-ID``。

    **异常在发出响应后继续抛出**：服务器仍会记录它，测试客户端的
    ``raise_app_exceptions=True`` 语义也保持不变（ADR-0021 D5）。

    **记录后给异常打「已记录」标记**：uvicorn 的 ``run_asgi`` 会**无条件**
    再记一条 "Exception in ASGI application" —— 同一次故障出现两条记录，
    排障时会被误判成「发生了两次故障」。打了标记，基础设施层就会丢弃
    那条重复记录（未经过错误边界的异常照常保留 —— 绝不丢日志）。
    """

    def __init__(self, app: ASGIApp) -> None:
        """初始化中间件。

        :param app: 下游 ASGI 应用。
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理一次 ASGI 调用。"""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def send_with_state(message: Message) -> None:
            """记录响应是否已经开始 —— 已开始的响应不能再补发一次。"""
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_with_state)
        except Exception as exc:
            if not response_started:
                request = Request(scope, receive)
                logger.exception("未处理异常 request_id=%s", _extract_request_id(request))
                # 只有**本层确实记录过堆栈**才打标记 —— 响应已开始时本层
                # 没有记录，那条 uvicorn 记录就是唯一的记录，不能丢。
                mark_exception_logged(exc)
                response = _build_response(
                    request,
                    status_code=500,
                    code=ErrorCategory.INTERNAL_ERROR.value,
                    category=ErrorCategory.INTERNAL_ERROR,
                    message=_GENERIC_INTERNAL_MESSAGE,
                )
                await response(scope, receive, send_with_state)
            raise


def register_exception_handlers(app: FastAPI) -> None:
    """注册统一异常处理器。

    路由内不需要写 try/except —— 所有异常都在这里收敛成同一个信封形状。
    """
    app.add_exception_handler(EnterpriseAgentError, _handle_business_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(Exception, _handle_unknown_error)


def error_payload(
    *,
    code: str,
    category: ErrorCategory,
    message: str,
    request_id: str,
) -> dict[str, Any]:
    """构造错误信封字典 —— 供非 FastAPI 场景（如 Worker 侧日志输出）复用。"""
    return ErrorEnvelope(
        error=ErrorBody(code=code, category=category, message=message, request_id=request_id)
    ).model_dump(mode="json", exclude_none=True)


__all__ = [
    "ErrorBody",
    "ErrorEnvelope",
    "UnhandledExceptionMiddleware",
    "error_payload",
    "register_exception_handlers",
]
