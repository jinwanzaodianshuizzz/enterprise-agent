"""测试全局入口。

职责边界：

* **配置入口**：所有环境变量的读取集中在 :mod:`tests.settings`。
* **不重复数据库专属逻辑**：连接串、psql 定位、临时库生命周期、
  失败留痕等属于数据库套件的职责，留在 ``tests/integration/database/conftest.py``。

这里**不放** autouse 的环境断言 —— unit 层用例不依赖任何外部服务，
不应因为数据库实例配置有误而失败。
"""

from __future__ import annotations

from urllib.parse import urlparse

import pytest

from . import settings


def _safe_endpoint(database_url: str) -> str:
    """从连接串里取出可安全展示的端点（主机/端口/库名），**不含口令**。

    报告头会进 CI 日志，连接串可能带口令 —— 展示时必须脱敏。
    """
    try:
        parsed = urlparse(database_url)
    except ValueError:  # pragma: no cover - 非 URL 形态的 DSN
        return "<无法解析>"
    host = parsed.hostname or "?"
    port = f":{parsed.port}" if parsed.port else ""
    database = parsed.path.lstrip("/") or "?"
    return f"{host}{port}/{database}"


def pytest_report_header(config: pytest.Config) -> list[str]:
    """在测试报告头部打印关键配置 —— CI 日志里能直接看出测试连的是哪个实例。

    只展示端点，**不展示口令**。
    """
    return [
        f"测试管理库端点: {_safe_endpoint(settings.ADMIN_DATABASE_URL)}",
        f"psql 客户端: {settings.PSQL_BINARY or '<未找到>'}",
    ]
