"""健康探针端点的单元测试。

（Phase 0.7-01 · EA-0701-T07 · 修订 Phase 0.4B 既有断言）

覆盖：存活 / 就绪语义、阶段可见性、别名路径、响应不泄露敏感信息。

**断言修订说明**（规格 §8.5）：``app`` 夹具**不进入 lifespan**，
因此应用阶段恒为 ``INITIALIZING`` —— 就绪探针据此回答 **503**
（这正是「未完成初始化不得被误报为就绪」的修正，验收 A5）。
需要「已就绪」形态的用例在本文件内**自行构造应用并进入 lifespan**。
"""

from __future__ import annotations

import pytest
from asgi_lifespan import LifespanManager

from enterprise_agent.application.api.app import create_app
from enterprise_agent.infrastructure.health.contracts import ProbeStatus
from enterprise_agent.infrastructure.health.service import (
    CheckItem,
    CheckKind,
    HealthReport,
)
from enterprise_agent.infrastructure.lifecycle import ProcessPhase

from .. import settings
from .._support.asgi import asgi_client

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_存活探针返回存活状态(app) -> None:  # type: ignore[no-untyped-def]
    """``/health/live`` 返回 200 与存活标记。"""
    async with asgi_client(app) as client:
        response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json()["status"] == "alive"


@pytest.mark.asyncio
async def test_存活探针携带进程阶段(app) -> None:  # type: ignore[no-untyped-def]
    """``/health/live`` 响应含 ``phase`` —— 排障时不必翻日志（验收 A2）。"""
    async with asgi_client(app) as client:
        response = await client.get("/health/live")

    assert response.json()["phase"] == "INITIALIZING"


@pytest.mark.asyncio
async def test_未完成初始化时就绪探针不就绪(app) -> None:  # type: ignore[no-untyped-def]
    """应用**未进入 lifespan**（资源尚未建立）→ 就绪 **503**、阶段 ``INITIALIZING``。

    这修正了此前「还没初始化完也报就绪」的行为（规格 §2.5 P2，验收 A5）。
    """
    async with asgi_client(app) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    主体 = response.json()
    assert 主体["status"] == "not_ready"
    assert 主体["phase"] == "INITIALIZING"


@pytest.mark.asyncio
async def test_运行时就绪探针返回就绪状态() -> None:
    """进入 lifespan（资源已建立）→ 就绪 **200**、阶段 ``SERVING``（验收 A6）。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app), asgi_client(app) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 200
    主体 = response.json()
    assert 主体["status"] == "ready"
    assert 主体["phase"] == "SERVING"
    assert 主体["environment"] == "testing"
    assert 主体["checks"], "就绪探针必须报告检查项"


@pytest.mark.asyncio
async def test_关键依赖全部正常时就绪返回二百() -> None:
    """关键依赖探测**全部正常** → 就绪 **200**（验收 A6）。

    **用替身而不是真实依赖** —— 本文件是单元测试；真实依赖的连通性
    由集成测试（``tests/integration/api/test_health_contract.py``）负责。
    这里的断言是「判定内核给出 ready 时，HTTP 层确实映射成 200」。
    """
    app = create_app(settings.build_app_settings())

    class 全绿服务:
        """判定内核的替身 —— 关键依赖全部正常。"""

        async def evaluate(self):  # type: ignore[no-untyped-def]
            return HealthReport(
                ready=True,
                phase=ProcessPhase.SERVING,
                checks=(
                    CheckItem(
                        name="configuration",
                        status=ProbeStatus.OK,
                        critical=True,
                        kind=CheckKind.CONFIGURATION,
                    ),
                    CheckItem(
                        name="database",
                        status=ProbeStatus.OK,
                        critical=True,
                        latency_ms=3,
                    ),
                ),
                optional=(),
            )

    async with LifespanManager(app):
        app.state.health_service = 全绿服务()
        async with asgi_client(app) as client:
            响应 = await client.get("/health/ready")

    assert 响应.status_code == 200
    主体 = 响应.json()
    assert 主体["status"] == "ready"
    assert 主体["phase"] == "SERVING"
    assert [项["name"] for 项 in 主体["checks"]] == ["configuration", "database"]


@pytest.mark.asyncio
async def test_排空阶段就绪不就绪且存活仍成功() -> None:
    """进程处于 ``DRAINING``（正在优雅停机）→ 就绪 **503**、存活 **200**。

    **HTTP 层的阶段可见性**（验收 A2 / A7）—— 排障时要能一眼区分
    「刚起来还没连上库」「正在优雅停机」「资源已释放」三种 503。
    """
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app), asgi_client(app) as client:
        # 手动推进到 ``DRAINING`` —— 模拟关闭期。
        app.state.phase_tracker.advance(ProcessPhase.DRAINING)
        存活 = await client.get("/health/live")
        就绪 = await client.get("/health/ready")

    assert 存活.status_code == 200, "排空期仍在正常响应 HTTP —— 存活恒 200"
    assert 存活.json()["phase"] == "DRAINING"
    assert 就绪.status_code == 503, "排空期不得接流量"
    assert 就绪.json()["phase"] == "DRAINING"
    assert 就绪.json()["status"] == "not_ready"


@pytest.mark.asyncio
async def test_关闭后存活仍成功且就绪不就绪() -> None:
    """lifespan 退出后：存活 **200**（阶段 ``STOPPED``）、就绪 **503**（验收 A7）。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app):
        pass

    async with asgi_client(app) as client:
        存活 = await client.get("/health/live")
        就绪 = await client.get("/health/ready")

    assert 存活.status_code == 200
    assert 存活.json()["phase"] == "STOPPED"
    assert 就绪.status_code == 503
    assert 就绪.json()["phase"] == "STOPPED"


@pytest.mark.asyncio
async def test_探针不依赖任何外部服务(app) -> None:  # type: ignore[no-untyped-def]
    """liveness 恒 200；readiness 的 503 来自**阶段**，不是外部依赖故障。

    这是刻意的：可选基础设施不作为启动硬依赖，探针不得因外部依赖不可用而失败。
    """
    async with asgi_client(app) as client:
        存活 = await client.get("/health/live")
        就绪 = await client.get("/health/ready")

    assert 存活.status_code == 200
    assert 就绪.status_code == 503
    assert 就绪.json()["phase"] == "INITIALIZING"


@pytest.mark.asyncio
async def test_兼容别名路径可用(app) -> None:  # type: ignore[no-untyped-def]
    """``/healthz`` 与 ``/readyz`` 是 ADR-0020 D1 约定的别名。"""
    async with asgi_client(app) as client:
        存活 = await client.get("/healthz")
        就绪 = await client.get("/readyz")

    assert 存活.status_code == 200
    assert 存活.json()["status"] == "alive"
    assert 就绪.status_code == 503
    assert 就绪.json()["status"] == "not_ready"


@pytest.mark.asyncio
async def test_兼容别名与规范路径语义一致() -> None:
    """别名与规范路径**状态码与响应体一致**（验收 A4 / A13）。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app), asgi_client(app) as client:
        存活规范 = await client.get("/health/live")
        存活别名 = await client.get("/healthz")
        就绪规范 = await client.get("/health/ready")
        就绪别名 = await client.get("/readyz")

    assert 存活规范.status_code == 存活别名.status_code
    assert 存活规范.json() == 存活别名.json()
    assert 就绪规范.status_code == 就绪别名.status_code
    assert 就绪规范.json() == 就绪别名.json()


@pytest.mark.asyncio
async def test_探针响应不包含敏感信息() -> None:
    """探针响应里不得出现连接串、口令、密钥一类内容。

    **应用进入 lifespan** —— 未进入时响应里根本没有探测结果，
    断言等于什么都没验过（规格 §8.5）。
    """
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app), asgi_client(app) as client:
        存活 = await client.get("/health/live")
        就绪 = await client.get("/health/ready")

    for 响应 in (存活, 就绪):
        文本 = 响应.text.lower()
        for 关键词 in (
            "password",
            "passwd",
            "secret",
            "token",
            "postgres://",
            "postgresql://",
            "redis://",
            "api_key",
            "@",
        ):
            assert 关键词 not in 文本, f"响应泄露了 {关键词}"


@pytest.mark.asyncio
async def test_就绪探针自身故障返回五百错误信封() -> None:
    """就绪探针**自身**故障 → **500 错误信封**，**不是 503**（规格 §13.6）。

    503 表示「依赖不可用、服务正常」；500 表示「应用缺陷」——
    两者不可混同（就绪探针自己坏了，不是数据库坏了）。
    """
    app = create_app(settings.build_app_settings())

    class 故障服务:
        """判定内核自身故障的替身 —— 抛异常而不是返回判定结果。"""

        async def evaluate(self):  # type: ignore[no-untyped-def]
            raise RuntimeError("判定内核炸了")

    async with LifespanManager(app):
        app.state.health_service = 故障服务()
        async with asgi_client(app, raise_app_exceptions=False) as client:
            响应 = await client.get("/health/ready")

    assert 响应.status_code == 500, "探针自身故障必须是 500 —— 503 表示依赖不可用"
    载荷 = 响应.json()
    assert 载荷["error"]["code"] == "INTERNAL_ERROR"
