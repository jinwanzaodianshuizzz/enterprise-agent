"""数据库访问基础层的集成测试（真实 PostgreSQL）。

覆盖：连接与查询、写事务提交、事务异常回滚、只读会话不落库（ADR-0022）。

**每个用例一份独立的已初始化临时库** —— 写库用例之间互不影响，
也不污染会话级共享库。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.engine import create_engine, create_session_factory
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.shared.utils.ids import new_uuid7

from .dsn import to_url_dsn

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 测试用租户编码。
租户编码 = "ASYNC_TEST_TENANT"


def _配置(数据库: dict[str, str]) -> Settings:
    """按临时库构造进程配置。"""
    return Settings(database_url=to_url_dsn(数据库["url"]))


@pytest.mark.asyncio
async def test_异步引擎能连接并查询(initialized_database: dict[str, str]) -> None:
    """引擎能连上库并执行查询 —— 基础链路可用。"""
    引擎 = create_engine(_配置(initialized_database))
    try:
        工厂 = create_session_factory(引擎)
        async with read_session(工厂) as 会话:
            结果 = await 会话.execute(text("SELECT 1"))
            assert 结果.scalar_one() == 1
    finally:
        await 引擎.dispose()


@pytest.mark.asyncio
async def test_写事务提交后数据可见(initialized_database: dict[str, str]) -> None:
    """写事务正常退出即提交 —— 换一个新会话能读到。"""
    引擎 = create_engine(_配置(initialized_database))
    租户id = new_uuid7()
    try:
        工厂 = create_session_factory(引擎)
        async with transaction(工厂) as 会话:
            await 会话.execute(
                text(
                    "INSERT INTO iam.tenant (id, code, name, status) "
                    "VALUES (:id, :code, :name, 'ACTIVE')"
                ),
                {"id": 租户id, "code": 租户编码, "name": "异步访问租户"},
            )

        async with read_session(工厂) as 会话:
            结果 = await 会话.execute(
                text("SELECT name FROM iam.tenant WHERE code = :code"),
                {"code": 租户编码},
            )
            assert 结果.scalar_one() == "异步访问租户"
    finally:
        await 引擎.dispose()


@pytest.mark.asyncio
async def test_事务异常时回滚(initialized_database: dict[str, str]) -> None:
    """事务内抛异常 → 回滚，数据不落库。"""
    引擎 = create_engine(_配置(initialized_database))
    try:
        工厂 = create_session_factory(引擎)
        with pytest.raises(RuntimeError, match="故意失败"):
            async with transaction(工厂) as 会话:
                await 会话.execute(
                    text(
                        "INSERT INTO iam.tenant (id, code, name, status) "
                        "VALUES (:id, :code, :name, 'ACTIVE')"
                    ),
                    {"id": new_uuid7(), "code": 租户编码, "name": "不该留下的租户"},
                )
                raise RuntimeError("故意失败")

        async with read_session(工厂) as 会话:
            结果 = await 会话.execute(text("SELECT count(*) FROM iam.tenant"))
            assert 结果.scalar_one() == 0
    finally:
        await 引擎.dispose()


@pytest.mark.asyncio
async def test_只读会话不提交写操作(initialized_database: dict[str, str]) -> None:
    """只读会话里的写操作**不落库** —— 读路径在结构上没有提交能力。"""
    引擎 = create_engine(_配置(initialized_database))
    try:
        工厂 = create_session_factory(引擎)
        async with transaction(工厂) as 会话:
            await 会话.execute(
                text(
                    "INSERT INTO iam.tenant (id, code, name, status) "
                    "VALUES (:id, :code, :name, 'ACTIVE')"
                ),
                {"id": new_uuid7(), "code": 租户编码, "name": "原名"},
            )

        async with read_session(工厂) as 会话:
            await 会话.execute(
                text("UPDATE iam.tenant SET name = :新名 WHERE code = :code"),
                {"新名": "不该生效的名字", "code": 租户编码},
            )

        async with read_session(工厂) as 会话:
            结果 = await 会话.execute(
                text("SELECT name FROM iam.tenant WHERE code = :code"),
                {"code": 租户编码},
            )
            assert 结果.scalar_one() == "原名"
    finally:
        await 引擎.dispose()
