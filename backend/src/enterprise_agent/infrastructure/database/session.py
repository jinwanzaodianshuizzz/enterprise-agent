"""会话与事务边界（Infrastructure Layer）。

**核心约定（ADR-0022 D4）**：

* **写操作**走 :func:`transaction` —— 事务边界显式，成功提交、异常回滚；
* **读操作**走 :func:`read_session` —— **绝不隐式提交**，退出即回滚。

为什么把「读」和「写」分成两个入口：SQLAlchemy 的 Session 默认非自动提交，
只要不在 ``session.begin()`` 里，任何 ``execute()`` 都不会落库。
但同一份 Session 复用给读写时，很容易出现「顺手改了个字段，退出时被提交」
的隐性写入。分成两个入口后，**读路径在结构上就没有提交能力**。

这两个函数就是本工程语境下的 Unit of Work：一个事务 = 一个工作单元，
提交点是显式的，调用方能一眼看出「这段逻辑会不会写库」。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@asynccontextmanager
async def transaction(factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """写事务上下文：正常退出提交，异常退出回滚。

    用法::

        async with transaction(factory) as session:
            session.add(entity)
            await session.flush()

    ``session.flush()`` 把 INSERT 送到数据库但不提交；
    真正的提交发生在这个上下文**正常退出**时。
    """
    async with factory() as session, session.begin():
        yield session


@asynccontextmanager
async def read_session(factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """只读会话上下文：**不提交**，退出时回滚。

    只读路径上的任何写操作都不会落库 —— 会话关闭时事务被回滚。
    """
    async with factory() as session:
        yield session


__all__ = ["read_session", "transaction"]
