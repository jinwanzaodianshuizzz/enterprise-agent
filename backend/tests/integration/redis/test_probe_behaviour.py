"""探针行为与「Redis 不可用不影响进程」的集成测试。

（Phase 0.5D-01 · EA-05D01-T07 · Issue #34）

覆盖（Spec D7）：

* **liveness 恒定成功** —— Redis 故障绝不影响 ``/health/live``；
* **readiness 判定不因 Redis 改变** —— Redis **不纳入**就绪判定
  （非必需依赖：基线 §13.4 中 Redis 是缓存 / Pub/Sub / 限流 / 协调，
  不是事实来源）；
* **应用照常启动** —— 以错误 Redis 配置启动，进程不因此起不来。

``application/api/routers/health.py`` **零改动** —— 本文件只把既有行为锁死。
"""

from __future__ import annotations

import pytest
from asgi_lifespan import LifespanManager

from enterprise_agent.application.api.app import create_app

from ... import settings
from ..._support.asgi import asgi_client

pytestmark = [pytest.mark.integration]

#: 一个「格式合法但不可用」的 Redis 连接串 —— 端口是关闭端口。
不可用连接串 = "redis://:某口令@127.0.0.1:1/0"


@pytest.mark.asyncio
async def test_redis不可用时应用照常启动() -> None:
    """以错误的 Redis 配置启动 → **进程照常起来**，不抛异常。

    这正是「惰性连接 + Redis 不是必需依赖」的价值：
    Redis 挂掉不应该让 API 进程起不来。
    """
    应用配置 = settings.build_app_settings(redis_url=不可用连接串)
    app = create_app(应用配置)

    async with LifespanManager(app):
        assert app.state.redis.configured is True


@pytest.mark.asyncio
async def test_redis不可用时liveness仍然成功() -> None:
    """``/health/live`` 返回 200 —— 编排系统不得误判进程死亡。"""
    应用配置 = settings.build_app_settings(redis_url=不可用连接串)
    app = create_app(应用配置)

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/live")

    assert 响应.status_code == 200
    assert 响应.json()["status"] == "alive"


@pytest.mark.asyncio
async def test_redis不可用时readiness判定不变() -> None:
    """``/health/ready`` 返回 200，Redis **不参与**判定。

    **Phase 0.7-01 后的口径**：Redis 是**可选依赖** —— 探测失败**不阻断**就绪
    （响应 200），且其结果落在**独立的 ``optional`` 分区**，与判定项
    ``checks`` 物理隔离（ADR-0025 D4 / D7）。
    """
    应用配置 = settings.build_app_settings(redis_url=不可用连接串)
    app = create_app(应用配置)

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/health/ready")

    assert 响应.status_code == 200
    载荷 = 响应.json()
    assert 载荷["status"] == "ready"
    检查项 = [项["name"] for 项 in 载荷["checks"]]
    assert "redis" not in 检查项
    # 可选依赖的结果出现在独立分区 —— 明确可见，但不影响判定。
    可选项 = {项["name"]: 项 for 项 in 载荷["optional"]}
    assert 可选项["redis"]["status"] == "failed"
    assert 可选项["redis"]["critical"] is False
    assert 可选项["redis"]["reason"]


@pytest.mark.asyncio
async def test_探针响应文本不含口令() -> None:
    """探针响应**文本**里**不出现口令**（Issue #34 验收标准）。

    以带口令的 Redis 配置启动 —— 探针响应里既不该有 Redis 相关信息，
    更不该有口令（响应体会被前端与日志消费）。
    """
    应用配置 = settings.build_app_settings(redis_url=不可用连接串)
    app = create_app(应用配置)

    async with LifespanManager(app), asgi_client(app) as 客户端:
        存活响应 = await 客户端.get("/health/live")
        就绪响应 = await 客户端.get("/health/ready")

    for 响应 in (存活响应, 就绪响应):
        assert "某口令" not in 响应.text
