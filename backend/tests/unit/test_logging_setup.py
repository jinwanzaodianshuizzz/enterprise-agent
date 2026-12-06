"""日志初始化的单元测试。

覆盖：幂等（不重复注册 Handler）、级别生效、JSON 与文本两种格式，
以及 **Request ID 自动关联**（Phase 0.5E-01 · EA-05E01-T03）。
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from enterprise_agent.infrastructure.config.settings import Environment
from enterprise_agent.infrastructure.logging.request_id import RequestIdFilter
from enterprise_agent.infrastructure.logging.setup import JsonFormatter, configure_logging
from enterprise_agent.shared.request_context import (
    RequestContext,
    bind_request_context,
    reset_request_context,
)

from .. import settings

#: 生产环境必需的令牌签名密钥（≥ 32 字符）——Phase 1.1 · ADR-0037 D5 的启动期护栏要求。
生产令牌密钥 = "k" * 40

pytestmark = pytest.mark.unit


def _本模块注册的handler数量() -> int:
    """统计由本模块注册到根记录器上的 Handler 数量。"""
    return sum(
        1
        for handler in logging.getLogger().handlers
        if getattr(handler, "_enterprise_agent_handler", False)
    )


def _本模块注册的handler() -> logging.Handler:
    """取出本模块注册到根记录器上的那个 Handler。"""
    return next(
        handler
        for handler in logging.getLogger().handlers
        if getattr(handler, "_enterprise_agent_handler", False)
    )


def _构造上下文(请求标识: str) -> RequestContext:
    """构造一个测试用请求上下文。"""
    return RequestContext(
        request_id=请求标识,
        method="GET",
        path="/api/v1/示例",
        client_host="10.0.0.1",
    )


def test_重复初始化不叠加handler() -> None:
    """重复调用不会让同一条日志打印多遍。"""
    配置 = settings.build_app_settings()

    configure_logging(配置)
    第一次 = _本模块注册的handler数量()
    configure_logging(配置)
    configure_logging(配置)
    第二次 = _本模块注册的handler数量()

    assert 第一次 == 1
    assert 第二次 == 1


def test_日志级别按配置生效() -> None:
    """根记录器级别跟随配置。"""
    configure_logging(settings.build_app_settings(log_level="ERROR"))

    assert logging.getLogger().level == logging.ERROR

    configure_logging(settings.build_app_settings(log_level="INFO"))
    assert logging.getLogger().level == logging.INFO


def test_生产环境使用JSON格式() -> None:
    """生产环境默认 JSON 结构化日志。"""
    配置 = settings.build_app_settings(
        environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
        log_json=None,
        enable_openapi_docs=None,
        database_url=settings.测试占位连接串,
    )

    assert 配置.use_json_logging is True

    configure_logging(配置)
    handler = next(
        handler
        for handler in logging.getLogger().handlers
        if getattr(handler, "_enterprise_agent_handler", False)
    )
    assert isinstance(handler.formatter, JsonFormatter)


def test_JSON格式输出可解析且含上下文字段() -> None:
    """JSON 日志包含标准字段与额外上下文（如 request_id）。"""
    记录 = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="访问请求",
        args=(),
        exc_info=None,
    )
    记录.request_id = "abc-123"

    输出 = json.loads(JsonFormatter().format(记录))

    assert 输出["level"] == "INFO"
    assert 输出["message"] == "访问请求"
    assert 输出["request_id"] == "abc-123"


# --------------------------------------------------------------------------------------
# Request ID 自动关联（Phase 0.5E-01 · EA-05E01-T03）
# --------------------------------------------------------------------------------------


def _最后一条JSON日志(输出: str) -> dict[str, Any]:
    """从捕获的输出里取出最后一条 JSON 日志。"""
    行 = [单行 for 单行 in 输出.splitlines() if 单行.strip()]
    return dict(json.loads(行[-1]))


def test_根handler挂着请求id过滤器() -> None:
    """Filter 通过 ``configure_logging`` 挂在**根 Handler** 上。

    挂在 Handler 上才能覆盖所有传播到根记录器的日志 —— 业务代码、
    uvicorn 的记录器都走这条路径。
    """
    configure_logging(settings.build_app_settings())

    过滤器 = [
        挂载
        for 挂载 in _本模块注册的handler().filters
        if isinstance(挂载, RequestIdFilter)
    ]

    assert len(过滤器) == 1


def test_重复初始化后过滤器只挂一次() -> None:
    """``configure_logging`` 幂等 —— 重复调用后 Filter **不叠加**。"""
    for _ in range(3):
        configure_logging(settings.build_app_settings())

    过滤器 = [
        挂载
        for 挂载 in _本模块注册的handler().filters
        if isinstance(挂载, RequestIdFilter)
    ]

    assert len(过滤器) == 1
    assert _本模块注册的handler数量() == 1


def test_请求内业务日志自动带上请求id(capsys: pytest.CaptureFixture[str]) -> None:
    """请求上下文存在时，业务日志的 JSON **顶层**出现 ``request_id``。"""
    configure_logging(settings.build_app_settings(log_json=True, log_level="INFO"))

    token = bind_request_context(_构造上下文("日志-001"))
    try:
        logging.getLogger("test.业务").info("业务日志")
    finally:
        reset_request_context(token)

    记录 = _最后一条JSON日志(capsys.readouterr().out)

    assert 记录["request_id"] == "日志-001"


def test_无上下文时日志不带请求id字段(capsys: pytest.CaptureFixture[str]) -> None:
    """进程启动 / 关闭期的日志**不带** ``request_id`` 字段（不写空值）。"""
    configure_logging(settings.build_app_settings(log_json=True, log_level="INFO"))

    logging.getLogger("test.业务").info("启动期日志")

    记录 = _最后一条JSON日志(capsys.readouterr().out)

    assert "request_id" not in 记录


def test_记录自带的请求id不被过滤器覆盖(capsys: pytest.CaptureFixture[str]) -> None:
    """显式 ``extra={"request_id": ...}`` 的记录不被上下文值覆盖。"""
    configure_logging(settings.build_app_settings(log_json=True, log_level="INFO"))

    token = bind_request_context(_构造上下文("上下文值-002"))
    try:
        logging.getLogger("test.访问日志").info(
            "访问请求",
            extra={"request_id": "显式值-001"},
        )
    finally:
        reset_request_context(token)

    记录 = _最后一条JSON日志(capsys.readouterr().out)

    assert 记录["request_id"] == "显式值-001"
