"""Runtime 层的**会话作用域**类型（Phase 2.0A · EA-2A0-T08 · ADR-0033 D1）。

**会话作用域是什么** —— 一个「进入即产出会话、退出即交还」的异步上下文
管理器工厂：

.. code-block:: python

    SessionScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]

**为什么需要它** —— Runtime Ports 的签名**不携带数据库会话**
（边界文档 §5.1：跨层上下文不传递数据库 Session），而 Ports 的实现体
（Harness 调用方）**自己**要访问 PostgreSQL —— 于是实现体必须自己取会话。
取会话的方式由**组合层**注入：组合层用基础设施层的 ``transaction()`` /
``read_session()`` 构造作用域，再交给 Runtime 侧的实现体。

**为什么落在这里而不是某个实现模块** —— 会话作用域是**所有** Ports 实现的
通用注入形状（切片 C 的 Event Manager 必然复用同一形状）。把它定义在某个
实现模块里，会让后到的实现模块**跨子模块 import** 前一个子模块 ——
耦合会长在错误的层次上。本模块是 Runtime 层的**中立位置**。

**事务边界不在本模块** —— 作用域由**注入方**构造，事务的成败与边界由
基础设施层的 ``transaction()`` / ``read_session()`` 决定；本模块只定义
「怎么拿到一个作用域」这**类型**，不提供任何默认实现
（默认实现会替调用方决定事务边界 —— 那正是要避免的事）。
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

from sqlalchemy.ext.asyncio import AsyncSession

__all__ = ["SessionScope"]

#: 会话作用域 —— 返回一个异步上下文管理器，产出一个 ``AsyncSession``。
#:
#: **不提供默认实现** —— 组合层必须显式用 ``transaction()`` / ``read_session()``
#: 构造，事务边界才落在基础设施层（ADR-0033 D1）。
SessionScope = Callable[[], AbstractAsyncContextManager[AsyncSession]]
