"""数据库访问基础层的单元测试。

覆盖：连接串规范化、引擎构造、连接池参数、资源生命周期、脱敏输出（ADR-0022）。

**单元层不连真实数据库** —— 这里只验证「怎么配、怎么建、怎么释放」；
真实读写由 ``tests/integration/database/`` 的集成用例覆盖。
"""

from __future__ import annotations

import pytest
from sqlalchemy.pool import QueuePool

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.engine import (
    PSYCOPG_DIALECT,
    DatabaseConfigurationError,
    create_engine,
    create_session_factory,
    normalize_dsn,
)
from enterprise_agent.infrastructure.database.resource import DatabaseResource

pytestmark = pytest.mark.unit

#: 测试用连接串（**不是真实凭据**）。
测试连接串 = "postgresql://tester:超长口令@127.0.0.1:15432/test_db"


# --------------------------------------------------------------------------------------
# 连接串规范化
# --------------------------------------------------------------------------------------


def test_标准连接串被规范化为psycopg异步方言() -> None:
    """``postgresql://`` 必须被补成 ``postgresql+psycopg://``。

    SQLAlchemy 的 ``postgresql://`` 默认指向 psycopg2（同步、本工程未安装），
    不补方言会在运行期报「找不到 psycopg2」。
    """
    assert normalize_dsn(测试连接串).drivername == PSYCOPG_DIALECT


def test_历史写法postgres也被规范化() -> None:
    """``postgres://`` 是历史写法，一并接受。"""
    assert normalize_dsn("postgres://u:p@h:5432/d").drivername == PSYCOPG_DIALECT


def test_已带psycopg方言的连接串保持不变() -> None:
    """已经是目标方言时不重复改写。"""
    连接串 = f"{PSYCOPG_DIALECT}://u:p@h:5432/d"

    assert normalize_dsn(连接串).drivername == PSYCOPG_DIALECT


def test_非PostgreSQL方言被拒绝() -> None:
    """本工程只支持 PostgreSQL，其他方言在配置阶段就拒绝。"""
    with pytest.raises(DatabaseConfigurationError):
        normalize_dsn("mysql://u:p@h:3306/d")


# --------------------------------------------------------------------------------------
# 引擎与会话工厂
# --------------------------------------------------------------------------------------


def test_未配置连接串时不能建引擎() -> None:
    """没有连接串就没有引擎 —— 错误要早到配置阶段。"""
    with pytest.raises(DatabaseConfigurationError):
        create_engine(Settings())


def test_引擎使用psycopg异步方言() -> None:
    """引擎跑在 psycopg 3 异步方言上。"""
    引擎 = create_engine(Settings(database_url=测试连接串))

    try:
        assert 引擎.dialect.name == "postgresql"
        assert 引擎.dialect.driver == "psycopg"
        assert 引擎.url.drivername == PSYCOPG_DIALECT
    finally:
        引擎.sync_engine.dispose()


def test_连接池参数按配置生效() -> None:
    """连接池参数来自配置，不是硬编码。"""
    引擎 = create_engine(
        Settings(
            database_url=测试连接串,
            database_pool_size=3,
            database_max_overflow=2,
            database_pool_timeout=11.0,
        )
    )

    try:
        池 = 引擎.pool
        assert isinstance(池, QueuePool)
        assert 池.size() == 3
        assert 池.timeout() == 11.0
    finally:
        引擎.sync_engine.dispose()


def test_会话工厂可创建() -> None:
    """会话工厂能从引擎创建出来。"""
    引擎 = create_engine(Settings(database_url=测试连接串))

    try:
        工厂 = create_session_factory(引擎)
        assert 工厂 is not None
    finally:
        引擎.sync_engine.dispose()


# --------------------------------------------------------------------------------------
# 资源生命周期
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_资源启动后可用停止后释放() -> None:
    """``start`` 建立引擎与工厂，``stop`` 释放引擎。"""
    资源 = DatabaseResource(Settings(database_url=测试连接串))

    await 资源.start()
    assert 资源.configured is True
    assert 资源.engine is not None

    await 资源.stop()
    assert 资源.configured is False


@pytest.mark.asyncio
async def test_资源停止是幂等的() -> None:
    """``stop`` 重复调用不抛异常 —— 生命周期释放不能因重复调用而失败。"""
    资源 = DatabaseResource(Settings(database_url=测试连接串))

    await 资源.start()
    await 资源.stop()
    await 资源.stop()

    assert 资源.configured is False


@pytest.mark.asyncio
async def test_未配置连接串时资源保持未启用() -> None:
    """没有连接串时资源不建立引擎，也不报错 —— 开发环境无需数据库即可启动。"""
    资源 = DatabaseResource(Settings())

    await 资源.start()

    assert 资源.configured is False
    with pytest.raises(RuntimeError):
        _ = 资源.session_factory

    await 资源.stop()


@pytest.mark.asyncio
async def test_资源输出脱敏连接串() -> None:
    """脱敏输出里没有明文口令 —— 日志与诊断只能用它。"""
    资源 = DatabaseResource(Settings(database_url=测试连接串))

    await 资源.start()
    try:
        脱敏 = 资源.redacted_url()
        assert "超长口令" not in 脱敏
        assert "tester" in 脱敏
    finally:
        await 资源.stop()
