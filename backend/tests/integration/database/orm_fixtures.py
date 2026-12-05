"""SQLAlchemy Async 引擎级夹具（Phase 0.5C-01 · EA-05C01-T03 · Issue #19）。

**两种隔离机制并存，命名上严格区分**（Spec D12）：

====================== ========================================= =========================
夹具                    隔离机制                                  适用
====================== ========================================= =========================
``db_engine``           会话级共享库 + 用例级外层事务回滚          纯 CRUD / 状态迁移
``db_session``          同上（绑定到该外层事务）                   条件更新 / 事务协作
``initialized_database`` 每用例一份独立库                          DDL / 约束 / 部分索引
====================== ========================================= =========================

**快路径为什么这样设计**：用例拿到的是**外层事务**上的一个连接，
ORM 会话以 ``join_transaction_mode="create_savepoint"`` 绑定到它 ——
于是 ``session.commit()`` 只**释放 savepoint**，不提交外层事务；
用例结束外层事务回滚 → 全部写入撤销，用例之间零污染。

**为什么引擎是用例级、库是会话级**：``AsyncEngine`` 的连接池在
psycopg 异步下与创建它的 event loop 绑定，而本工程的 event loop 作用域是
**用例级**（``pyproject.toml`` 的 ``asyncio_default_*_loop_scope``）。
会话级引擎会把上一用例的连接池带进下一个用例的 loop。
因此「共享」的是**已初始化的数据库**（会话级 ``test_database``），
引擎本身按用例创建、用例结束即 ``dispose``。

本模块只提供夹具，不含任何测试逻辑。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from urllib.parse import urlparse

import pytest_asyncio
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

__all__ = ["db_engine", "db_session", "engine_url", "standalone_session_factory"]


def engine_url(database_url: str) -> URL:
    """把 libpq 连接串（conninfo）转成 psycopg 3 异步方言的 SQLAlchemy URL。

    测试夹具拿到的是 ``psycopg.conninfo.make_conninfo`` 产出的 **conninfo**
    形态（``user=... dbname=...``），而 SQLAlchemy 的 ``make_url`` 只认
    URL 形态（``postgresql://...``）—— 直接喂给 ``make_url`` 会抛
    ``ArgumentError``。因此这里显式转换。

    **方言必须是 ``postgresql+psycopg``**：``postgresql://`` 默认指向
    psycopg2（同步、本工程未安装），与
    :mod:`enterprise_agent.infrastructure.database.engine` 的规范一致。

    :param database_url: libpq conninfo 或 URL 形态的连接串。
    :return: 可直接交给 ``create_async_engine`` 的 URL。
    """
    parsed = urlparse(database_url)
    if parsed.scheme in ("postgresql", "postgres", "postgresql+psycopg"):
        return URL.create(
            drivername="postgresql+psycopg",
            username=parsed.username,
            password=parsed.password,
            host=parsed.hostname,
            port=parsed.port,
            database=parsed.path.lstrip("/"),
        )

    info = {key: str(value) for key, value in conninfo_to_dict(database_url).items()}
    return URL.create(
        drivername="postgresql+psycopg",
        username=info.get("user"),
        password=info.get("password"),
        host=info.get("host"),
        port=int(info["port"]) if info.get("port") else None,
        database=info.get("dbname"),
    )


@pytest_asyncio.fixture
async def db_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    """用例级异步引擎，指向**会话级共享**的已初始化测试库。

    引擎按用例创建、用例结束即释放（见模块 docstring 的「为什么引擎是用例级」）。
    ``NullPool`` 让本用例内的连接不跨用例复用 —— 事件循环是用例级的，
    跨 loop 复用连接会直接报错。

    :param database_url: 会话级共享测试库的连接串。
    """
    engine = create_async_engine(engine_url(database_url), poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """用例级 ORM 会话，绑定在**外层事务**上。

    外层事务由本夹具开启，用例结束回滚 → 用例之间的写入互不可见。
    会话以 ``join_transaction_mode="create_savepoint"`` 绑定到该连接：
    ``session.commit()`` 只释放 savepoint，**不提交外层事务**。

    :param db_engine: 用例级异步引擎。
    """
    async with db_engine.connect() as connection:
        outer_transaction = await connection.begin()
        factory = async_sessionmaker(
            bind=connection,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        )
        async with factory() as session:
            try:
                yield session
            finally:
                await outer_transaction.rollback()


@pytest_asyncio.fixture
async def standalone_session_factory(
    initialized_database: dict[str, str],
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """**独立库路径**的会话工厂 —— 用于验证真实的事务边界。

    快路径（:func:`db_session`）的外层事务永不提交，
    因此**无法**验证「``transaction()`` 正常退出后写入可见」——
    那种语义必须在**能真正提交**的独立库上验证。

    本夹具对应 :func:`initialized_database`（每用例一份独立库），
    库用完即销毁，写入不会污染其他用例。

    :param initialized_database: 用例级已初始化的临时库。
    """
    engine = create_async_engine(
        engine_url(initialized_database["url"]), poolclass=NullPool
    )
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
