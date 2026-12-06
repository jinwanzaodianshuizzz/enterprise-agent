"""并发测试夹具（Phase 2.0A · EA-2A0-T01）。

**为什么单独成文件**：快路径夹具（:mod:`tests.integration.database.orm_fixtures`）
都是**用例级单 session**，并发夹具是**多 session 且能真正提交**—— 两者生命周期
与语义都不同，混在一起会让人误用（例如在并发用例里拿到 ``db_session``，
写出「并发」断言实则共享一个外层事务）。

**核心约束（三条红线）**：

1. **用例级独立临时库**：基于既有的 ``initialized_database`` 夹具
   （每用例建库 + 跑 ``init_db.sql`` + 用完销毁），**不碰会话级共享的
   ``test_database``** —— 共享库被并发用例的显式 ``commit`` 污染后，
   会连带影响其他用例。
2. **不共享外层事务**：每个 session 从引擎**各自取连接**（``NullPool`` →
   各自独立连接），``commit()`` 是**真提交**，对外部连接可见。
   这与 ``db_session`` 的 savepoint 语义**恰好相反**。
3. **不自动回滚**：并发用例要验证「提交后另一方看得见」，需要显式 ``commit``。
   夹具在用例结束时只做**资源清理**（关会话 + 释放引擎），
   数据随用例级临时库一起销毁。

**安全护栏**：库名走既有 ``create_database`` 夹具 → 前缀 ``ea_test_`` +
``CREATED_DATABASES`` 白名单**双重校验**（:mod:`tests.integration.database.safety`）；
用例失败时**保留现场**并由 ``pytest_sessionfinish`` 输出**脱敏清理命令**
（沿用既有机制，不另造一套）。

本模块只提供夹具，不含任何测试逻辑。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from .orm_fixtures import engine_url

__all__ = ["concurrent_engine", "concurrent_sessions"]


@pytest_asyncio.fixture
async def concurrent_engine(initialized_database: dict[str, str]) -> AsyncIterator[AsyncEngine]:
    """用例级并发引擎：指向**用例级独立临时库**的 ``NullPool`` 引擎。

    **不复用**会话级共享库（``test_database``）—— 并发用例会显式 ``commit``，
    写进共享库会污染其他用例。

    ``NullPool`` 保证每个 session 取连接时都**新建**一条独立连接，
    两个并发 session 因此落在**两个不同的 PostgreSQL 后端进程**上。

    :param initialized_database: 用例级已初始化的临时库（含 ``url``）。
    """
    engine = create_async_engine(
        engine_url(initialized_database["url"]), poolclass=NullPool
    )
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def concurrent_sessions(
    concurrent_engine: AsyncEngine,
) -> AsyncIterator[tuple[AsyncSession, AsyncSession]]:
    """两个**互相独立**的 ``AsyncSession``，各持独立连接，**不共享外层事务**。

    **立即各取一条连接**（``session.connection()``）：SQLAlchemy 的 session 是
    惰性取连接的 —— 若等到用例里第一次查询才取，两次查询若顺序发生，
    前一个 session 可能已把连接还回池子，断言「两个连接」就失去意义。
    在夹具里就把两条连接同时握在手上，「确实是两个连接」才是夹具的**保证**，
    而不是用例的运气。

    **不自动回滚**：两个 session 各自独立提交，提交结果对**其他连接**可见。
    清理只做资源释放（关会话），数据生命周期由用例级临时库负责。

    :param concurrent_engine: 用例级并发引擎。
    """
    factory = async_sessionmaker(concurrent_engine, expire_on_commit=False)
    session_a = factory()
    session_b = factory()
    try:
        # 各自取一条连接并**同时**持有 —— 保证「两个独立连接」在用例开始时即成立。
        await session_a.connection()
        await session_b.connection()
        yield session_a, session_b
    finally:
        await session_a.close()
        await session_b.close()
