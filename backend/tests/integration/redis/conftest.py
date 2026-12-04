"""Redis 集成测试夹具。

隔离策略（测试规范 §6.2 / §11.2）：

* **独立测试实例**：整个套件跑在 ``compose.test.yaml`` 起的独立 Redis 上
  （本机 16379），既不连开发栈的 6379，也不连任何生产实例；
* **逐用例 key 前缀**：每个用例在**自己的** key 前缀里运行 ——
  用例之间互不影响，也不依赖执行顺序；
* **失败留痕**：用例失败（含 setup 阶段失败）时**保留**该前缀下的 key，
  并打印前缀与脱敏清理命令 —— 绝不自动删除失败用例的现场。

**不使用 ``KEYS``**：``KEYS`` 会阻塞 Redis 主线程，清理一律用 ``SCAN`` 迭代。
**不使用 ``fakeredis``**：替身会掩盖真实行为（测试规范 §5.2）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable

import pytest
import pytest_asyncio
from redis.asyncio import Redis

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redis.client import create_redis_client

from ... import settings

#: 用例级 key 前缀的固定部分 —— 只有带此前缀的 key 才允许被本套件删除。
KEY_PREFIX = "ea_test:"

#: 失败用例集合（由 ``pytest_runtest_makereport`` 填充）。
FAILED_TESTS: set[str] = set()

#: 因失败而被保留下来、未自动删除的 key 前缀。
#:
#: 单独记一份，是为了让 ``pytest_sessionfinish`` 在会话结束时统一汇总 ——
#: 只靠夹具里的 ``print()``，输出会被 pytest 捕获，只在失败报告里可见；
#: 走 terminal reporter 才能保证**一定**被看到（与数据库夹具同构）。
RETAINED_PREFIXES: list[str] = []

#: 保留现场清单**是否已经汇总输出过**。
#:
#: 同一份清单可能被触达两次 —— 本模块作为 pytest 插件会被 pytest 调用一次，
#: ``tests/integration/lifecycle/`` 的 conftest 也会显式调用一次（那边的失败
#: 用例同样会往本模块的清单里写）。重复输出同一份清单只是噪音，
#: 因此整场会话**只打印一次**。
_保留现场已汇总 = False


# --------------------------------------------------------------------------------------
# 失败现场保留
# --------------------------------------------------------------------------------------


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):  # type: ignore[no-untyped-def]
    """记录失败用例，供夹具决定「保留现场」还是「清理」。

    **setup 与 call 两个阶段都要记**：只在 ``call`` 阶段记录时，夹具本身
    抛错（setup 失败）会让用例被计为「通过清理路径」——
    恰恰是最需要留痕的场景丢失了现场（测试规范 §11.2）。
    """
    report = yield
    if report.when in ("setup", "call") and report.failed:
        FAILED_TESTS.add(item.nodeid)
    return report


def pytest_sessionfinish(session, exitstatus) -> None:  # type: ignore[no-untyped-def]
    """会话结束时汇总被保留的 key 前缀与清理方式。

    **为什么要有这一步**：夹具里的 ``print()`` 输出会被 pytest 捕获，
    只在失败报告里可见；而 **setup 阶段失败**时，``redis_prefixes`` 夹具的
    ``finally`` 根本不会执行（它依赖的 ``redis_client`` 已先失败），
    现场清单无处可查。走 terminal reporter 保证**一定**被看到
    （与数据库夹具同构）。

    **幂等**：同一份清单可能被触达两次（本模块作为 pytest 插件 + 被
    ``tests/integration/lifecycle/`` 的 conftest 显式调用），整场会话
    **只打印一次**。
    """
    global _保留现场已汇总
    if _保留现场已汇总:
        return
    if not RETAINED_PREFIXES:
        return
    _保留现场已汇总 = True
    reporter = session.config.pluginmanager.getplugin("terminalreporter")
    message = [
        "以下 Redis key 前缀因存在失败用例被保留（未自动删除），可手动查看或清理：",
    ]
    for 前缀 in RETAINED_PREFIXES:
        message.append(f"  - {前缀}")
        message.append(
            "      docker compose -f deploy/compose/compose.test.yaml exec -T redis-test "
            f"redis-cli --scan --pattern '{前缀}*' | xargs -r redis-cli DEL"
        )
    if reporter is not None:
        reporter.write_sep("=", "保留的测试现场")
        for line in message:
            reporter.write_line(line)


# --------------------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------------------


@pytest_asyncio.fixture
async def redis_client() -> AsyncIterator[Redis]:
    """用例级 Redis 客户端（**真实实例**，不 mock）。

    走的是**生产代码路径**（``create_redis_client``）—— 测试因此同时验证
    「配置 → 连接池 → 客户端」这条通路本身。

    **用例级而非会话级**：本仓库的异步夹具循环作用域固定为 function
    （``asyncio_default_fixture_loop_scope = "function"``），会话级异步夹具
    会与用例的事件循环不匹配。建客户端本身是惰性的，成本可忽略。

    Redis 不可用时**直接失败**而不是跳过：跳过等于用「没跑」掩盖问题。
    """
    配置 = Settings(redis_url=settings.test_redis_url())
    连接池, 客户端 = create_redis_client(配置)
    try:
        try:
            await 客户端.ping()
        except Exception as exc:
            pytest.fail(
                "Redis 测试实例不可用："
                f"{type(exc).__name__}: {exc}\n"
                "请先启动测试实例：\n"
                "  docker compose -f deploy/compose/compose.test.yaml up -d"
            )
        yield 客户端
    finally:
        await 客户端.aclose()
        await 连接池.disconnect()


async def 按前缀扫描(客户端: Redis, 前缀: str) -> list[str]:
    """扫描某个前缀下的全部 key。

    **用 ``SCAN`` 而不是 ``KEYS``** —— ``KEYS`` 会阻塞 Redis 主线程。

    :param 客户端: Redis 客户端。
    :param 前缀: key 前缀。
    :return: 命中的 key 列表。
    """
    命中: list[str] = []
    游标 = 0
    while True:
        游标, 键集合 = await 客户端.scan(cursor=游标, match=f"{前缀}*", count=200)
        命中.extend(键集合)
        if 游标 == 0:
            return 命中


async def 按前缀清理(客户端: Redis, 前缀: str) -> int:
    """删除某个前缀下的全部 key，返回删除的 key 数量。"""
    键集合 = await 按前缀扫描(客户端, 前缀)
    if 键集合:
        await 客户端.delete(*键集合)
    return len(键集合)


@pytest_asyncio.fixture
async def redis_prefixes(
    redis_client: Redis, request: pytest.FixtureRequest
) -> AsyncIterator[Callable[[], str]]:
    """用例级 key 前缀工厂：产出唯一前缀，用例结束按前缀清理。

    每个用例可以申请多个前缀（用于「前缀隔离」这类断言）。

    用例失败时前缀下的 key **保留**，并打印前缀与脱敏清理命令 ——
    现场是排查缺陷的唯一证据。
    """
    已建: list[str] = []

    def 工厂() -> str:
        前缀 = f"{KEY_PREFIX}{uuid.uuid4().hex}:"
        已建.append(前缀)
        return 前缀

    try:
        yield 工厂
    finally:
        if request.node.nodeid in FAILED_TESTS:
            _打印保留现场(已建)
        else:
            for 前缀 in 已建:
                await 按前缀清理(redis_client, 前缀)


def _打印保留现场(前缀集合: list[str]) -> None:
    """打印被保留的 key 前缀与**脱敏**清理命令。

    失败现场是排查缺陷的唯一证据 —— 绝不自动删除（测试规范 §11.2）。
    清理命令里不出现口令：``redis-cli`` 在容器内已带 ``REDISCLI_AUTH``。

    同时登记到 :data:`RETAINED_PREFIXES` —— 由 ``pytest_sessionfinish``
    在会话结束时汇总输出（夹具里的 ``print()`` 会被 pytest 捕获，
    不保证被看到）。
    """
    for 前缀 in 前缀集合:
        print(f"保留的 Redis key 前缀: {前缀}")
        print(
            "  清理命令: "
            "docker compose -f deploy/compose/compose.test.yaml exec -T redis-test "
            f"redis-cli --scan --pattern '{前缀}*' | xargs -r redis-cli DEL"
        )
        RETAINED_PREFIXES.append(前缀)


@pytest.fixture
def redis_key_prefix(redis_prefixes: Callable[[], str]) -> str:
    """单个用例级 key 前缀（多数用例只需一个）。"""
    return redis_prefixes()
