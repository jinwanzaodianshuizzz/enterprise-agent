"""日志初始化的单元测试。

覆盖：幂等（不重复注册 Handler）、级别生效、JSON 与文本两种格式。
"""

from __future__ import annotations

import json
import logging

import pytest

from enterprise_agent.infrastructure.config.settings import Environment
from enterprise_agent.infrastructure.logging.setup import JsonFormatter, configure_logging

from .. import settings

pytestmark = pytest.mark.unit


def _本模块注册的handler数量() -> int:
    """统计由本模块注册到根记录器上的 Handler 数量。"""
    return sum(
        1
        for handler in logging.getLogger().handlers
        if getattr(handler, "_enterprise_agent_handler", False)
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
        environment=Environment.PRODUCTION,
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
