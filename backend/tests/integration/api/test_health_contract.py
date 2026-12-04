"""健康探针的端到端契约测试（进程内 ASGI 调用）。

（Phase 0.7-01 · EA-0701-T08）

覆盖规格 §10.2 的集成层矩阵：

* 关键依赖**真实不可达** → 503 且判定项 ``failed`` + 带归一化原因；
* 可选依赖**真实不可达** → 200，失败项落在 ``optional``；
* 关键依赖**真实可达** → **200**、``status == "ready"``（验收 A6）；
* liveness **不触发任何探测**（零外部 IO）；
* 并发打 ``/health/ready`` → 实际探测**执行 1 次**（并发合并）；
* 响应全文**不含敏感特征串**。

**替身纪律**：只有「计数探测」是替身（替换**本系统自己的协议实现**，
用来观测执行次数）；「依赖不可达」一律用**真实连接串**打到关闭端口，
**不 mock PostgreSQL / Redis 的行为**。
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit, urlunsplit

import pytest
from asgi_lifespan import LifespanManager

from enterprise_agent.application.api.app import create_app

from ... import settings
from ..._support.asgi import asgi_client
from ..._support.probes import 计数探测

pytestmark = [pytest.mark.integration, pytest.mark.contract]

#: 指向**关闭端口**的 PostgreSQL 连接串 —— 关键依赖真实不可达。
不可达数据库连接串 = "postgresql://ea_test:testpass@127.0.0.1:1/ea_test"

#: 指向**关闭端口**的 Redis 连接串 —— 可选依赖真实不可达。
不可达Redis连接串 = "redis://:某口令@127.0.0.1:1/0"


def _可达数据库连接串(库名: str) -> str:
    """把管理库的 URL 换成目标库名 —— **URL 形态**。

    ``initialized_database`` 给的是 psycopg 的 conninfo（``key=value`` 串），
    而 ``Settings`` 校验的是 **URL 形态**的连接串（方言 / scheme / host /
    port / db 五项）—— 这里按 URL 重新拼一份。
    """
    部分 = urlsplit(settings.ADMIN_DATABASE_URL)
    return urlunsplit(部分._replace(path=f"/{库名}"))


@pytest.mark.asyncio
async def test_关键依赖全部正常时就绪返回二百(initialized_database: dict[str, str]) -> None:
    """关键依赖**真实可达** → **200**、``status == "ready"``（验收 A6）。

    **打的是真实库** —— 不是替身：替身只证明「HTTP 映射正确」，
    证明不了「真实依赖正常时就绪」。
    """
    app = create_app(
        settings.build_app_settings(
            database_url=_可达数据库连接串(initialized_database["name"])
        )
    )

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    assert 响应.status_code == 200
    载荷 = 响应.json()
    assert 载荷["status"] == "ready"
    检查 = {项["name"]: 项 for 项 in 载荷["checks"]}
    assert 检查["database"]["status"] == "ok"
    assert 检查["database"]["critical"] is True


@pytest.mark.asyncio
async def test_关键依赖真实不可达时就绪不就绪() -> None:
    """关键依赖连不上 → **503**，判定项 ``failed`` 且带归一化原因（验收 A8）。"""
    app = create_app(settings.build_app_settings(database_url=不可达数据库连接串))

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    assert 响应.status_code == 503
    载荷 = 响应.json()
    assert 载荷["status"] == "not_ready"
    检查 = {项["name"]: 项 for 项 in 载荷["checks"]}
    assert 检查["database"]["status"] == "failed"
    assert 检查["database"]["critical"] is True
    assert 检查["database"]["reason"], "失败项必须带归一化原因"
    assert 检查["database"]["reason"] in {
        "timeout",
        "connection_refused",
        "connection_reset",
        "authentication_failed",
        "dns_failure",
        "not_ready",
        "unknown",
    }


@pytest.mark.asyncio
async def test_可选依赖真实不可达时仍然就绪() -> None:
    """可选依赖连不上 → **200**，失败项落在 ``optional`` 分区（验收 A9）。"""
    app = create_app(settings.build_app_settings(redis_url=不可达Redis连接串))

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    assert 响应.status_code == 200
    载荷 = 响应.json()
    可选 = {项["name"]: 项 for 项 in 载荷["optional"]}
    assert 可选["redis"]["status"] == "failed"
    assert 可选["redis"]["reason"]
    assert "redis" not in [项["name"] for 项 in 载荷["checks"]]


@pytest.mark.asyncio
async def test_存活探针不触发任何探测() -> None:
    """liveness **零外部 IO** —— 探测执行次数为 0（验收 A3）。"""
    app = create_app(settings.build_app_settings())
    探测 = 计数探测("database", 关键=True)

    async with LifespanManager(app):
        app.state.health_service.bind([探测], [])
        async with asgi_client(app) as 客户端:
            响应 = await 客户端.get("/health/live")

        assert 响应.status_code == 200
        assert 探测.调用次数 == 0, "liveness 不得触发任何依赖探测"


@pytest.mark.asyncio
async def test_并发就绪请求只执行一次探测() -> None:
    """并发 N 次就绪请求 → 实际探测**恰好 1 次**（验收 A23）。"""
    app = create_app(settings.build_app_settings())
    探测 = 计数探测("database", 关键=True)

    async with LifespanManager(app):
        # bind 会清空缓存 —— 确保本用例观测的是「这一批并发请求」。
        app.state.health_service.bind([探测], [])
        async with asgi_client(app) as 客户端:
            响应们 = await asyncio.gather(
                *[客户端.get("/health/ready") for _ in range(10)]
            )

    assert all(响应.status_code == 200 for 响应 in 响应们)
    assert 探测.调用次数 == 1, "并发探针必须合并为一次实际执行"


@pytest.mark.asyncio
async def test_就绪响应不含敏感特征串() -> None:
    """响应全文**不含**敏感特征串（验收 A25）。"""
    app = create_app(
        settings.build_app_settings(
            database_url=不可达数据库连接串, redis_url=不可达Redis连接串
        )
    )

    async with LifespanManager(app), asgi_client(app) as 客户端:
        存活 = await 客户端.get("/health/live")
        就绪 = await 客户端.get("/health/ready")

    for 响应 in (存活, 就绪):
        文本 = 响应.text.lower()
        for 关键词 in (
            "password",
            "passwd",
            "secret",
            "token",
            "postgresql://",
            "redis://",
            "api_key",
            "@",
            "127.0.0.1",
            "testpass",
            "某口令",
        ):
            assert 关键词 not in 文本, f"响应泄露了 {关键词}"


@pytest.mark.asyncio
async def test_就绪失败不产生堆栈或异常原文() -> None:
    """失败响应里**没有**异常原文与堆栈（验收 A18 / A25）。"""
    app = create_app(settings.build_app_settings(database_url=不可达数据库连接串))

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    文本 = 响应.text
    for 关键词 in ("Traceback", "OperationalError", "psycopg", "sqlalchemy"):
        assert 关键词 not in 文本
