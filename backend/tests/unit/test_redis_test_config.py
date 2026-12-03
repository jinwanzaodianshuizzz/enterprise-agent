"""Redis 测试配置入口的单元测试。

（Phase 0.5D-01 · EA-05D01-T02 · Issue #29）

覆盖：测试连接串的默认指向、只认 ``EA_TEST_*`` 前缀、环境变量覆盖。

**不连任何实例** —— 本文件只验证配置入口本身。
"""

from __future__ import annotations

import pytest

from .. import settings

pytestmark = pytest.mark.unit


def test_默认指向独立测试实例() -> None:
    """默认连接串指向 ``compose.test.yaml`` 的独立实例（本机 16379）。

    端口与开发栈的 6379、PostgreSQL 测试实例的 15432 都不同 ——
    集成测试**不连开发库也不连生产库**。
    """
    assert settings.TEST_REDIS_URL == settings.DEFAULT_TEST_REDIS_URL
    assert ":16379" in settings.TEST_REDIS_URL
    assert ":6379" not in settings.TEST_REDIS_URL
    assert ":15432" not in settings.TEST_REDIS_URL


def test_可由EA_TEST前缀变量覆盖(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_TEST_REDIS_URL`` 能覆盖默认地址。"""
    monkeypatch.setenv("EA_TEST_REDIS_URL", "redis://:口令@127.0.0.1:26379/1")

    assert settings.test_redis_url() == "redis://:口令@127.0.0.1:26379/1"


def test_不读取通用URL变量(monkeypatch: pytest.MonkeyPatch) -> None:
    """**不读取**通用变量 —— 避免测试被外部环境误导连到别的实例。

    与数据库测试配置同口径：只认 ``EA_TEST_*`` 前缀。
    """
    monkeypatch.setenv("REDIS_URL", "redis://:外部口令@192.168.1.10:6379/0")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@192.168.1.10:5432/d")

    assert settings.test_redis_url() == settings.DEFAULT_TEST_REDIS_URL
