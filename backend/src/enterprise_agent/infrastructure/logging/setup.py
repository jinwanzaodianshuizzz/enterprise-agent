"""统一日志初始化入口。

职责边界（``CLAUDE.md`` §3、§4 红线 11 / 14）：

* 统一日志格式 —— 生产环境 JSON，开发环境可读文本；
* 级别由配置驱动（``EA_LOG_LEVEL``）；
* **请求标识自动关联** —— 根 Handler 上挂 :class:`RequestIdFilter`，
  让任意层级的日志自动带上当前请求的 ``request_id``（记录已自带该字段
  时不覆盖，无请求上下文时不写该字段）；
* **异常去重** —— ``uvicorn.error`` 记录器上挂
  :class:`AlreadyLoggedExceptionFilter`，丢弃应用层已记录过的那条重复异常
  日志（未经过错误边界的异常照常保留）；
* **幂等** —— 重复调用不会叠加 Handler（应用工厂可能被多次调用）；
* 不引入分布式链路追踪（Langfuse 属可观测性范畴，本阶段不引入）。

**不记录敏感信息**：本模块只负责格式化，不负责业务脱敏；
凭据、密钥不得写入日志（调用方责任）。请求 ID、路径、状态码、耗时属于
非敏感元数据，可安全记录。
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.logging.already_logged import AlreadyLoggedExceptionFilter
from enterprise_agent.infrastructure.logging.request_id import RequestIdFilter

#: 标记本模块注册的 Handler —— 幂等重建时据此移除旧 Handler。
_HANDLER_MARKER = "_enterprise_agent_handler"

#: 访问日志里不参与 JSON 输出的标准字段（避免与业务字段混淆）。
_RESERVED = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


class JsonFormatter(logging.Formatter):
    """JSON 结构化日志格式化器。

    标准字段固定输出；``record`` 上的额外字段（通过 ``extra=`` 传入，
    例如 ``request_id`` / ``status_code`` / ``duration_ms``）一并输出为顶层键。
    """

    def format(self, record: logging.LogRecord) -> str:
        """把一条日志格式化成一行 JSON。"""
        payload: dict[str, Any] = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """可读文本日志格式化器（开发环境默认）。"""

    def __init__(self) -> None:
        super().__init__(fmt="%(asctime)s %(levelname)-8s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        """格式化并追加非敏感的上下文字段。"""
        base = super().format(record)
        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _RESERVED and not key.startswith("_")
        }
        if extras:
            base = f"{base} | {json.dumps(extras, ensure_ascii=False, default=str)}"
        return base


def configure_logging(settings: Settings) -> None:
    """按配置初始化根日志记录器。

    **幂等**：重复调用会先移除本模块此前注册的 Handler，再重新注册 ——
    不会出现「同一条日志打印两遍」。

    :param settings: 进程配置（决定级别与格式）。
    """
    level = getattr(logging, settings.log_level.upper(), None)
    if not isinstance(level, int):
        level = logging.INFO

    root = logging.getLogger()
    root.setLevel(level)

    # 移除本模块此前注册的 Handler（幂等重建）。
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARKER, False):
            root.removeHandler(handler)
            handler.close()

    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(JsonFormatter() if settings.use_json_logging else TextFormatter())
    # 让任意层级的日志自动带上当前请求的 request_id（Phase 0.5E-01 ·
    # EA-05E01-T03）。Filter 只在字段缺失时补写，与既有 extra= 用法共存。
    handler.addFilter(RequestIdFilter())
    setattr(handler, _HANDLER_MARKER, True)
    root.addHandler(handler)

    # uvicorn 自带访问日志会与本项目的访问日志重复，关掉它，统一由
    # AccessLog 中间件输出结构化访问日志。
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.handlers.clear()
    access_logger.propagate = False
    access_logger.setLevel(logging.WARNING)

    # uvicorn 自身的错误日志交给根记录器统一格式化。
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True

    # 异常去重：应用层错误边界已记录过堆栈的异常，uvicorn 不再重复记一条
    # （规格 D12）。过滤器必须挂在**记录器**上 —— uvicorn 自己的
    # ``logger.error(...)`` 才会经过它；挂在 Handler 上只对已传播到根
    # 记录器的记录生效。
    #
    # 幂等：先摘掉本模块此前挂过的同类过滤器，再挂一个 —— 重复调用
    # ``configure_logging`` 不会让过滤器叠加。
    uvicorn_error_logger = logging.getLogger("uvicorn.error")
    uvicorn_error_logger.filters = [
        attached
        for attached in uvicorn_error_logger.filters
        if not isinstance(attached, AlreadyLoggedExceptionFilter)
    ]
    uvicorn_error_logger.addFilter(AlreadyLoggedExceptionFilter())


__all__ = ["JsonFormatter", "TextFormatter", "configure_logging"]
