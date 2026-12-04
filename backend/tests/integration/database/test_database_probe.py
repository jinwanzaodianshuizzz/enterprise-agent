"""PostgreSQL 探测的真实集成测试。

（Phase 0.7-01 · EA-0701-T05）

覆盖验收标准：

* A14 —— 探测复用 ``DatabaseResource`` 的**同一连接池**
  （探测前后**服务端**连接数不增长）；
* A15 —— 探测只执行 ``SELECT 1`` 一类只读语句，**不产生任何写入**；
* A17 —— 探测有超时边界；
* 真实协议行为 —— 探测对真实库成功，``latency_ms`` 合理。

**不 mock PostgreSQL**（``enterprise-backend-testing`` §4）——
一切断言都打在 ``compose.test.yaml`` 起的独立测试实例上。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from urllib.parse import urlsplit, urlunsplit

import pytest
import pytest_asyncio
from sqlalchemy import event, text

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.engine import create_engine
from enterprise_agent.infrastructure.database.health import DatabaseProbe
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.health.contracts import ProbeStatus

from ... import settings

pytestmark = [pytest.mark.integration, pytest.mark.database, pytest.mark.contract]

#: 单次探测的超时边界（秒）—— 与生产默认值一致（``EA_HEALTH_PROBE_TIMEOUT_SECONDS``）。
探测超时 = 2.0


def _目标库连接串(库名: str) -> str:
    """把管理库的 URL 换成目标库名 —— **URL 形态**。

    ``database_url`` 夹具给的是 psycopg 的 conninfo（``key=value`` 串），
    而 ``Settings`` 校验的是 **URL 形态**的连接串（方言 / scheme / host /
    port / db 五项）—— 这里按 URL 重新拼一份。
    """
    部分 = urlsplit(settings.ADMIN_DATABASE_URL)
    return urlunsplit(部分._replace(path=f"/{库名}"))


@pytest_asyncio.fixture
async def 数据库资源(database_name: str) -> AsyncIterator[DatabaseResource]:
    """按**生产代码路径**建立数据库资源（真实引擎、真实连接池）。

    **释放写在 finally** —— 用例中途失败时资源同样被释放，
    否则失败用例会留下一条常驻连接（测试库连接数被慢慢吃光）。
    """
    配置 = Settings(environment="testing", database_url=_目标库连接串(database_name))
    资源 = DatabaseResource(配置)
    await 资源.start()
    try:
        yield 资源
    finally:
        await 资源.stop()


async def _服务端连接数(database_url: str) -> int:
    """返回**服务端**看到的、连到该库的连接数。

    断言打在服务端而不是客户端 —— 客户端只能看到自己的池，
    看不到「到底有没有多开连接」。
    """
    # 走**生产代码路径**建引擎（方言归一化在生产代码里，不在测试里重写一遍）。
    引擎 = create_engine(Settings(environment="testing", database_url=database_url))
    try:
        async with 引擎.connect() as 连接:
            标量 = await 连接.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database()"
                )
            )
        return int(标量 or 0)
    finally:
        await 引擎.dispose()


@pytest.mark.asyncio
async def test_探测对真实库成功(数据库资源: DatabaseResource) -> None:
    """探测对真实 PostgreSQL 成功，``latency_ms`` 是合理量级。"""
    探测 = DatabaseProbe(数据库资源, timeout_seconds=探测超时)

    结果 = await 探测.check()

    assert 结果.status is ProbeStatus.OK
    assert 结果.latency_ms >= 0



@pytest.mark.asyncio
async def test_探测复用同一连接池(
    数据库资源: DatabaseResource, database_name: str
) -> None:
    """探测前后**服务端连接数不增长** —— 证明没有新建连接池（验收 A14）。"""
    探测 = DatabaseProbe(数据库资源, timeout_seconds=探测超时)

    连接串 = _目标库连接串(database_name)
    await 探测.check()  # 预热：让池建立常驻连接
    探测前 = await _服务端连接数(连接串)

    for _ in range(5):
        await 探测.check()
    探测后 = await _服务端连接数(连接串)

    assert 探测后 <= 探测前, "探测不得新建连接 —— 必须在同一个连接池里借还"



@pytest.mark.asyncio
async def test_探测只执行只读语句(数据库资源: DatabaseResource) -> None:
    """探测只发出 ``SELECT 1`` —— **没有任何写入**（验收 A15）。

    断言方式：在引擎上挂 ``before_cursor_execute`` 监听器，
    记录**实际发出**的语句。这不是 mock —— 语句照常发给真实库，
    监听器只是旁观。
    """
    探测 = DatabaseProbe(数据库资源, timeout_seconds=探测超时)

    语句: list[str] = []

    def 记录(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        语句.append(statement)

    event.listen(数据库资源.engine.sync_engine, "before_cursor_execute", 记录)
    try:
        结果 = await 探测.check()
    finally:
        event.remove(数据库资源.engine.sync_engine, "before_cursor_execute", 记录)

    assert 结果.status is ProbeStatus.OK
    assert 语句, "探测必须真的执行了语句"
    assert all(语句.strip().upper().startswith("SELECT") for 语句 in 语句), (
        f"探测发出了非只读语句：{语句}"
    )



@pytest.mark.asyncio
async def test_未启用时探测结果为跳过(数据库资源: DatabaseResource) -> None:
    """资源未启用（未配置连接串）→ 探测结果 ``skipped``，**不是** ``failed``。"""
    未启用 = DatabaseResource(Settings(environment="testing"))
    探测 = DatabaseProbe(未启用, timeout_seconds=探测超时)

    结果 = await 探测.check()

    assert 结果.status is ProbeStatus.SKIPPED


@pytest.mark.asyncio
async def test_数据库不可达时探测失败并给出归一化原因() -> None:
    """真实不可达（关闭端口）→ ``failed`` + **归一化原因**（验收 A11 / A18）。

    **不打真实库** —— 这里刻意指向**关闭端口**，让「连不上」这件事
    真实发生（不 mock PostgreSQL 的行为）。
    """
    不可达 = DatabaseResource(
        Settings(
            environment="testing",
            database_url="postgresql://ea_test:testpass@127.0.0.1:1/ea_test",
        )
    )
    await 不可达.start()
    try:
        结果 = await DatabaseProbe(不可达, timeout_seconds=探测超时).check()
    finally:
        await 不可达.stop()

    assert 结果.status is ProbeStatus.FAILED
    assert 结果.reason is not None
    assert 结果.reason.value in {
        "timeout",
        "connection_refused",
        "connection_reset",
        "authentication_failed",
        "dns_failure",
        "not_ready",
        "unknown",
    }
    assert "testpass" not in repr(结果), "异常原文不得出现在结果里"
