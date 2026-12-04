"""就绪探针反映资源状态的集成测试（进程内 ASGI 调用）。

（Phase 0.6-01 · EA-0601-T05 · Issue #67；Phase 0.7-01 · EA-0701-T07 修订）

覆盖规格 §5 / §8 与票面验收标准：

* 就绪判定**反映资源状态** —— 资源被释放后报告不就绪（503）；
* **未启用**的可选资源**不影响**就绪（部署形态不是缺陷）；
* **外部依赖不可达**时判定**不变** —— 可选依赖不可达仍就绪，
  失败项落在 ``optional`` 分区（Phase 0.7 修订：Redis 从「完全不出现」
  改为「出现但不影响判定」）；
* **存活探针不受任何资源状态影响**；
* 响应**结构** —— 顶层含 ``phase`` / ``optional``，检查项区分
  判定项与探测项。
"""

from __future__ import annotations

import pytest
from asgi_lifespan import LifespanManager

from enterprise_agent.application.api.app import create_app

from ... import settings
from ..._support.asgi import asgi_client

pytestmark = [pytest.mark.integration, pytest.mark.contract]

#: 格式合法但**指向关闭端口**的 Redis 连接串 —— 连不上，
#: 用它验证「可选依赖不可达不影响就绪判定」。
不可达Redis连接串 = "redis://:某口令@127.0.0.1:1/0"


@pytest.mark.asyncio
async def test_资源被释放后就绪探针报告不就绪() -> None:
    """lifespan 关闭（资源被释放）→ 就绪探针 **503** 且阶段为 ``STOPPED``。"""
    app = create_app(settings.build_app_settings(redis_url=不可达Redis连接串))

    async with LifespanManager(app):
        pass

    async with asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    assert 响应.status_code == 503
    载荷 = 响应.json()
    assert 载荷["status"] == "not_ready"
    assert 载荷["phase"] == "STOPPED"


@pytest.mark.asyncio
async def test_未启用的可选资源不影响就绪() -> None:
    """未配置 ``EA_REDIS_URL``（资源「未启用」）→ 就绪判定**不变**。

    可选依赖不是就绪的硬条件 —— 未配置是**部署形态**，不是缺陷。
    """
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    assert 响应.status_code == 200
    载荷 = 响应.json()
    assert 载荷["status"] == "ready"
    检查 = {项["name"]: 项["status"] for 项 in 载荷["checks"]}
    assert 检查["configuration"] == "ok"
    assert 检查["database"] == "skipped", "未配置的依赖应为 skipped 而不是 failed"
    可选 = {项["name"]: 项["status"] for 项 in 载荷["optional"]}
    assert 可选["redis"] == "skipped"


@pytest.mark.asyncio
async def test_外部依赖不可达时就绪判定不变() -> None:
    """Redis **连不上** → 就绪判定**仍然不变**（503 不出现）。

    Redis 是**可选依赖** —— 它挂了不影响接流量，但失败必须**可见**：
    失败项落在 ``optional`` 分区，且**不**出现在判定项里。
    """
    app = create_app(settings.build_app_settings(redis_url=不可达Redis连接串))

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    assert 响应.status_code == 200
    载荷 = 响应.json()
    assert 载荷["status"] == "ready"
    检查 = {项["name"]: 项["status"] for 项 in 载荷["checks"]}
    assert "redis" not in 检查, "可选依赖不得混进判定项"
    可选 = {项["name"]: 项 for 项 in 载荷["optional"]}
    assert 可选["redis"]["status"] == "failed"
    assert 可选["redis"]["reason"], "失败项必须带归一化原因"
    assert 可选["redis"]["critical"] is False


@pytest.mark.asyncio
async def test_存活探针在资源不可用时仍成功() -> None:
    """资源已释放 → ``/health/live`` 仍 **200**。

    编排系统据此判断「进程死了」并反复重启 —— 而进程其实正常，
    只是已经关闭。存活判定必须恒定成功。
    """
    app = create_app(settings.build_app_settings(redis_url=不可达Redis连接串))

    async with LifespanManager(app):
        pass

    async with asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/live")

    assert 响应.status_code == 200
    assert 响应.json()["status"] == "alive"


@pytest.mark.asyncio
async def test_就绪响应结构与契约一致() -> None:
    """响应结构：顶层五个键；检查项按「判定项 / 探测项」区分字段。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    载荷 = 响应.json()
    assert set(载荷) == {"status", "environment", "phase", "checks", "optional"}
    for 项 in 载荷["checks"] + 载荷["optional"]:
        assert 项["status"] in {"ok", "failed", "skipped"}
        if 项["name"] == "configuration":
            assert set(项) == {"name", "status"}
        else:
            assert set(项) <= {"name", "status", "critical", "latency_ms", "reason"}
            assert isinstance(项["latency_ms"], int)
            assert isinstance(项["critical"], bool)


@pytest.mark.asyncio
async def test_探针响应不含口令() -> None:
    """探针响应**不得**出现口令 —— 响应体会被前端与日志消费。"""
    app = create_app(settings.build_app_settings(redis_url=不可达Redis连接串))

    async with LifespanManager(app), asgi_client(app) as 客户端:
        存活响应 = await 客户端.get("/health/live")
        就绪响应 = await 客户端.get("/health/ready")

    for 响应 in (存活响应, 就绪响应):
        assert "某口令" not in 响应.text
