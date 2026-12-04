"""生命周期集成测试的夹具。

（Phase 0.6-01 · EA-0601-T07 · Issue #69）

**复用既有隔离机制**（不重复造）：

* PostgreSQL —— 复用 ``tests/integration/database/`` 的**用例级临时库**
  （``initialized_database``：建库 → 跑 ``init_db.sql`` → 用完销毁）
  与**安全护栏**（``admin_target_guard``：管理库只允许指向本机测试实例）；
* Redis —— 复用 ``tests/integration/redis/`` 的**独立测试实例**客户端
  （``redis_client``）。

**失败留痕**同样复用 —— 但**不能**靠「把两边的钩子都 import 进来」。

**为什么不能直接 import**（本目录曾经踩过的坑）：pytest 只把**当前
conftest 模块自身命名空间里**的 ``pytest_*`` 钩子注册为插件钩子。
两边的钩子**同名**（``pytest_runtest_makereport`` / ``pytest_sessionfinish``），
第二次 import 会**覆盖**第一次的名字 —— 结果只有 Redis 一边的钩子被注册，
数据库一侧的失败记录**从未生效**：PG 临时库在用例失败时被**静默删除**，
最需要留痕的场景恰恰丢了现场。

因此这里**只复用夹具**，钩子则**在本目录自己实现**（下方），
显式把失败记录写进**两个** conftest 各自的失败集合。

**不 mock 基础设施** —— 替身会掩盖真实释放行为（测试规范 §5.2）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from fastapi import FastAPI

from enterprise_agent.application.api.app import create_app
from enterprise_agent.infrastructure.lifecycle import ResourceState

from ... import settings
from ..database import conftest as _db_conftest
from ..database.conftest import (  # noqa: F401 —— 复用既有夹具
    admin_connection,
    admin_target_guard,
    create_database,
    initialized_database,
    psql_binary,
)
from ..database.dsn import to_url_dsn
from ..redis import conftest as _redis_conftest
from ..redis.conftest import (  # noqa: F401 —— 复用既有夹具
    redis_client,
    redis_prefixes,
)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):  # type: ignore[no-untyped-def]
    """把失败用例记进**两边**的失败集合 —— 临时库与 key 前缀都被保留。

    **setup 与 call 两个阶段都记**：只在 ``call`` 阶段记录时，夹具自身
    抛错（setup 失败）会让用例被计为「通过清理路径」，现场被静默清理
    （测试规范 §11.2）。

    teardown 阶段不记：那时夹具的清理逻辑已经执行完毕，补记无意义。

    **两侧都写**（而不是只写一边）：PG 临时库与 Redis key 前缀是**两套
    独立的隔离域**，各自的夹具只看**自己**的失败集合。
    """
    report = yield
    if report.when in ("setup", "call") and report.failed:
        _db_conftest.FAILED_TESTS.add(item.nodeid)
        _redis_conftest.FAILED_TESTS.add(item.nodeid)
    return report


def pytest_sessionfinish(session, exitstatus) -> None:  # type: ignore[no-untyped-def]
    """会话结束时**汇总两边**保留的现场（临时库 + key 前缀）。

    与两侧各自实现同构：走 terminal reporter 输出，**一定**能被看到
    （夹具里的 ``print()`` 会被 pytest 捕获，只在失败报告里可见）。
    """
    _db_conftest.pytest_sessionfinish(session, exitstatus)
    _redis_conftest.pytest_sessionfinish(session, exitstatus)


@pytest_asyncio.fixture
async def 生命周期应用(
    initialized_database: dict[str, str],  # noqa: F811 —— 与同名的既有夹具一致（pytest 靠参数名注入）
) -> AsyncIterator[FastAPI]:
    """**已进入 lifespan** 的应用实例 —— 资源已建立，随时可访问。

    与既有的会话级 ``app`` 夹具**刻意不同**：那个夹具不进入 lifespan
    （它不需要外部资源），因而**无法**验证「经 lifespan 建立与释放」。

    **退出时一定释放**（``LifespanManager`` 的 ``finally``）——
    即使用例失败，资源也不会泄漏到后续用例。

    **规格 I8 的断言就在这里**（夹具退出之后）：夹具退出后资源必须是
    ``RELEASED``、``app.state`` 上的引用必须被清空。
    **为什么不能放在用例体里**：夹具退出的时机在**用例体之后**，
    用例体里断言不到「退出后」的状态；依赖本夹具的其它夹具**先于**它退出，
    同样断言不到 —— 只有夹具自己知道释放完成的那一刻。
    """
    应用配置 = settings.build_app_settings(
        database_url=to_url_dsn(initialized_database["url"]),
        redis_url=settings.test_redis_url(),
    )
    应用 = create_app(应用配置)
    async with LifespanManager(应用):
        # **必须在退出 lifespan 之前抓住资源引用** —— 退出时应用的
        # ``finally`` 会把 ``app.state`` 上的引用**置空**，
        # 退出后再从 ``app.state`` 取就只剩 ``None``，
        # 「资源是否已释放」这条断言会变成永不执行的死代码。
        数据库资源 = 应用.state.database
        Redis资源 = 应用.state.redis
        yield 应用

    # —— 夹具退出后：资源必须已释放、引用必须已清空（规格 I8）——
    for 资源 in (数据库资源, Redis资源):
        assert 资源 is not None, "夹具建立资源后必须拿到资源引用"
        assert 资源.state is ResourceState.RELEASED, (
            f"夹具退出后资源 {资源.name} 必须已释放，实际状态 {资源.state}"
        )
    assert 应用.state.database is None, "夹具退出后 app.state.database 必须被清空"
    assert 应用.state.redis is None, "夹具退出后 app.state.redis 必须被清空"
