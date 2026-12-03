"""Redis 测试配置入口的单元测试。

（Phase 0.5D-01 · EA-05D01-T02 · Issue #29）

覆盖：测试连接串的默认指向、只认 ``EA_TEST_*`` 前缀、环境变量覆盖。

**不连任何实例** —— 本文件只验证配置入口本身。

**注意**：断言「默认指向」时必须先**清掉** ``EA_TEST_REDIS_URL`` ——
否则「默认值」与「当前生效值」被混为一谈：一旦按文档用
``EA_TEST_REDIS_URL`` 覆盖实例，这两个用例必然失败
（把「默认行为」当成了「不变式」）。
"""

from __future__ import annotations

import pytest

from .. import settings

pytestmark = pytest.mark.unit


def test_默认指向独立测试实例(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认连接串指向 ``compose.test.yaml`` 的独立实例（本机 16379）。

    端口与开发栈的 6379、PostgreSQL 测试实例的 15432 都不同 ——
    集成测试**不连开发库也不连生产库**。
    """
    # 「默认行为」只在**没有覆盖**时成立 —— 必须先清掉覆盖变量。
    monkeypatch.delenv("EA_TEST_REDIS_URL", raising=False)

    连接串 = settings.test_redis_url()

    assert 连接串 == settings.DEFAULT_TEST_REDIS_URL
    assert ":16379" in 连接串
    assert ":6379" not in 连接串
    assert ":15432" not in 连接串


def test_可由EA_TEST前缀变量覆盖(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_TEST_REDIS_URL`` 能覆盖默认地址。"""
    monkeypatch.setenv("EA_TEST_REDIS_URL", "redis://:口令@127.0.0.1:26379/1")

    assert settings.test_redis_url() == "redis://:口令@127.0.0.1:26379/1"


def test_每次调用都读环境变量(monkeypatch: pytest.MonkeyPatch) -> None:
    """函数形式 —— 改了环境变量**立刻**生效，不存在导入期快照。"""
    monkeypatch.setenv("EA_TEST_REDIS_URL", "redis://:口令@127.0.0.1:26379/1")
    assert settings.test_redis_url() == "redis://:口令@127.0.0.1:26379/1"

    monkeypatch.setenv("EA_TEST_REDIS_URL", "redis://:口令@127.0.0.1:26380/2")
    assert settings.test_redis_url() == "redis://:口令@127.0.0.1:26380/2"


def test_不读取通用URL变量(monkeypatch: pytest.MonkeyPatch) -> None:
    """**不读取**通用变量 —— 避免测试被外部环境误导连到别的实例。

    与数据库测试配置同口径：只认 ``EA_TEST_*`` 前缀。
    """
    # 必须**同时**清掉 ``EA_TEST_REDIS_URL`` —— 否则断的是一个
    # 与被测意图无关的变量（本用例要证明的是「通用变量不被读取」）。
    monkeypatch.delenv("EA_TEST_REDIS_URL", raising=False)
    monkeypatch.setenv("REDIS_URL", "redis://:外部口令@192.168.1.10:6379/0")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@192.168.1.10:5432/d")

    assert settings.test_redis_url() == settings.DEFAULT_TEST_REDIS_URL


def test_不存在导入期快照() -> None:
    """模块里**没有**「导入期求值一次」的连接串常量。

    两套口径并存时，同一份配置会在**两个不同的时机**生效：
    夹具拿的是导入期快照、用例拿的是实时读取 ——
    于是「改了环境变量却没生效」这类问题极难排查。
    """
    assert not hasattr(settings, "TEST_REDIS_URL")
