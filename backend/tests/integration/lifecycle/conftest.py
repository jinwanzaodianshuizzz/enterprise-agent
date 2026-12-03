"""生命周期集成测试的夹具。

（Phase 0.6-01 · EA-0601-T07 · Issue #69）

**复用既有隔离机制**（不重复造）：

* PostgreSQL —— 复用 ``tests/integration/database/`` 的**用例级临时库**
  （``initialized_database``：建库 → 跑 ``init_db.sql`` → 用完销毁）
  与**安全护栏**（``admin_target_guard``：管理库只允许指向本机测试实例）；
* Redis —— 复用 ``tests/integration/redis/`` 的**独立测试实例**客户端
  （``redis_client``）。

**失败留痕**同样复用：两边的 ``pytest_runtest_makereport`` 钩子一并导入，
因此本目录的用例失败时，临时库与 Redis key 前缀**同样被保留**。

**不 mock 基础设施** —— 替身会掩盖真实释放行为（测试规范 §5.2）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest_asyncio
from asgi_lifespan import LifespanManager
from fastapi import FastAPI

from enterprise_agent.application.api.app import create_app

from ... import settings
from ..database.conftest import (  # noqa: F401 —— 复用既有夹具
    admin_connection,
    admin_target_guard,
    create_database,
    initialized_database,
    psql_binary,
    pytest_runtest_makereport,
)
from ..database.dsn import to_url_dsn
from ..redis.conftest import (  # noqa: F401 —— 复用既有夹具
    pytest_runtest_makereport,  # noqa: F811 —— 与上面的同名钩子都需注册
    pytest_sessionfinish,
    redis_client,
    redis_prefixes,
)


@pytest_asyncio.fixture
async def 生命周期应用(
    initialized_database: dict[str, str],  # noqa: F811 —— 与同名的既有夹具一致（pytest 靠参数名注入）
) -> AsyncIterator[FastAPI]:
    """**已进入 lifespan** 的应用实例 —— 资源已建立，随时可访问。

    与既有的会话级 ``app`` 夹具**刻意不同**：那个夹具不进入 lifespan
    （它不需要外部资源），因而**无法**验证「经 lifespan 建立与释放」。

    **退出时一定释放**（``LifespanManager`` 的 ``finally``）——
    即使用例失败，资源也不会泄漏到后续用例。
    """
    应用配置 = settings.build_app_settings(
        database_url=to_url_dsn(initialized_database["url"]),
        redis_url=settings.test_redis_url(),
    )
    应用 = create_app(应用配置)
    async with LifespanManager(应用):
        yield 应用
