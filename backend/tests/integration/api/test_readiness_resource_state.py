"""就绪探针反映资源状态的集成测试（进程内 ASGI 调用）。

（Phase 0.6-01 · EA-0601-T05 · Issue #67）

覆盖规格 §5.2 / §6.2 与票面验收标准：

* 就绪判定**反映资源状态** —— 资源被释放后报告不就绪（503）；
* **未启用**的可选资源**不影响**就绪（部署形态不是缺陷）；
* **外部依赖不可达**时判定**不变** —— 判定看的是**资源状态**
  （内存态），不是**连通性**（ADR-0024 D7 的立场未被推翻）；
* **存活探针不受任何资源状态影响**；
* 响应**结构不变** —— 仍是「名称 + 状态」的检查项列表。

**零远端 IO**：判定只看内存态资源状态 —— 若判定改用连通性，
「外部依赖不可达」一例会因 Redis 连不上而失败。
"""

from __future__ import annotations

import pytest
from asgi_lifespan import LifespanManager

from enterprise_agent.application.api.app import create_app

from ... import settings
from ..._support.asgi import asgi_client

pytestmark = [pytest.mark.integration, pytest.mark.contract]

#: 格式合法但**指向关闭端口**的 Redis 连接串 —— 连不上，
#: 用它验证「就绪判定不做连通性检查」。
不可达Redis连接串 = "redis://:某口令@127.0.0.1:1/0"


@pytest.mark.asyncio
async def test_资源被释放后就绪探针报告不就绪() -> None:
    """lifespan 关闭（资源被释放）→ 就绪探针 **503** 且列出失败项。"""
    app = create_app(settings.build_app_settings(redis_url="redis://:某口令@127.0.0.1:16379/0"))

    async with LifespanManager(app):
        pass

    async with asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    assert 响应.status_code == 503
    载荷 = 响应.json()
    assert 载荷["status"] == "not_ready"
    检查 = {项["name"]: 项["status"] for 项 in 载荷["checks"]}
    assert 检查["redis"] == "failed", "已释放的资源必须出现在就绪报告里"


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
    assert [项["name"] for 项 in 载荷["checks"]] == ["configuration"]


@pytest.mark.asyncio
async def test_外部依赖不可达时就绪判定不变() -> None:
    """Redis **连不上** → 就绪判定**仍然不变**（503 不出现）。

    若判定改用连通性，这里必然失败 —— 正因如此，它才是
    「判定零远端 IO」的有效断言。
    """
    app = create_app(settings.build_app_settings(redis_url=不可达Redis连接串))

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    assert 响应.status_code == 200
    载荷 = 响应.json()
    assert 载荷["status"] == "ready"
    assert [项["name"] for 项 in 载荷["checks"]] == ["configuration"]


@pytest.mark.asyncio
async def test_存活探针在资源不可用时仍成功() -> None:
    """资源已释放 → ``/health/live`` 仍 **200**。

    编排系统据此判断「进程死了」并反复重启 —— 而进程其实正常，
    只是已经关闭。存活判定必须恒定成功。
    """
    app = create_app(settings.build_app_settings(redis_url="redis://:某口令@127.0.0.1:16379/0"))

    async with LifespanManager(app):
        pass

    async with asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/live")

    assert 响应.status_code == 200
    assert 响应.json()["status"] == "alive"


@pytest.mark.asyncio
async def test_就绪响应结构与既有契约一致() -> None:
    """检查项结构不变 —— 每项只有「名称」与「状态」两个字段。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    载荷 = 响应.json()
    assert set(载荷) == {"status", "environment", "checks"}
    for 项 in 载荷["checks"]:
        assert set(项) == {"name", "status"}
        assert 项["status"] in {"ok", "failed"}


@pytest.mark.asyncio
async def test_探针响应不含口令() -> None:
    """探针响应**不得**出现口令 —— 响应体会被前端与日志消费。"""
    app = create_app(settings.build_app_settings(redis_url=不可达Redis连接串))

    async with LifespanManager(app), asgi_client(app) as 客户端:
        存活响应 = await 客户端.get("/health/live")
        就绪响应 = await 客户端.get("/health/ready")

    for 响应 in (存活响应, 就绪响应):
        assert "某口令" not in 响应.text
