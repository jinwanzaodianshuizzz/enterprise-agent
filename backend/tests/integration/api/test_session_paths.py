"""会话获取路径的集成测试
（Phase 0.5C-01 · EA-05C01-T08 · Issue #24）。

覆盖工单要求：

1. **API 依赖**能取到**可用**的会话工厂（进程内 ASGI 调用）；
2. **组合层装配辅助**可装配并可释放（**幂等**）；
3. **未配置连接串**时语义不变 —— 数据库资源保持「未启用」，
   **不静默伪造**一个不可用的工厂；
4. ``ExecutionContext`` / ``RuntimeExecutionContext`` **不携带**会话或 ORM 对象。

真实 PostgreSQL，**不 mock**。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Annotated

import pytest
from apps.assembly import DatabaseSessionProvider
from asgi_lifespan import LifespanManager
from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.api.deps import get_session_factory
from enterprise_agent.application.api.exceptions import DependencyUnavailableError
from enterprise_agent.infrastructure.config.settings import Settings

from ... import settings
from ..._support.asgi import asgi_client
from ..database.dsn import to_url_dsn

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 源码根目录 —— 用于「上下文对象不携带会话 / ORM」的**结构断言**。
源码根 = Path(__file__).resolve().parents[3] / "src" / "enterprise_agent"


# --------------------------------------------------------------------------------------
# API 路径：依赖注入取会话工厂
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_API依赖能取到可用会话工厂(initialized_database: dict[str, str]) -> None:
    """依赖注入取到的工厂**真的能用** —— 能建立会话并执行语句。

    走完整链路：``create_app()`` → lifespan 登记数据库资源 →
    依赖注入取出工厂 → 业务侧用工厂开会话执行查询。
    """
    应用配置 = settings.build_app_settings(
        database_url=to_url_dsn(initialized_database["url"])
    )
    app = create_app(应用配置)

    @app.get("/__probe__/session-factory")
    async def 探针(
        工厂: Annotated[
            async_sessionmaker[AsyncSession], Depends(get_session_factory)
        ],
    ) -> dict[str, int]:
        """取到工厂 → 开会话 → 执行一句查询。"""
        async with 工厂() as 会话:
            值 = (await 会话.execute(text("SELECT 1"))).scalar_one()
        return {"value": 值}

    async with LifespanManager(app), asgi_client(app) as 客户端:
        响应 = await 客户端.get("/__probe__/session-factory")

    assert 响应.status_code == 200
    assert 响应.json() == {"value": 1}


@pytest.mark.asyncio
async def test_未配置连接串时依赖不伪造工厂() -> None:
    """未配置 ``EA_DATABASE_URL`` → 依赖**报错**，不返回不可用的工厂。

    既有行为不变（Phase 0.5B）：数据库资源保持「未启用」，进程照常启动。

    **报错形态在 Phase 0.6-01 · EA-0601-T04 · Issue #66 起统一为 503**
    （``DependencyUnavailableError``）——「未配置」与「已释放」都是
    部署形态 / 生命周期阶段，不是代码缺陷（规格 §6.3）。
    """
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app):
        # 资源已登记但未启用
        assert app.state.database.configured is False

        请求 = Request({"type": "http", "method": "GET", "path": "/", "app": app})
        with pytest.raises(DependencyUnavailableError) as 异常:
            get_session_factory(请求)

    assert 异常.value.http_status_code == 503


# --------------------------------------------------------------------------------------
# 组合层路径：装配辅助单元
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_组合层装配辅助可装配并可释放(initialized_database: dict[str, str]) -> None:
    """装配 → 取得可用工厂 → 释放，**重复释放不报错**（幂等）。"""
    提供者 = DatabaseSessionProvider(
        Settings(database_url=to_url_dsn(initialized_database["url"]))
    )

    await 提供者.start()
    assert 提供者.configured is True

    工厂 = 提供者.session_factory
    async with 工厂() as 会话:
        assert (await 会话.execute(text("SELECT 1"))).scalar_one() == 1

    await 提供者.stop()
    # 幂等：再停一次不抛异常
    await 提供者.stop()

    # 释放后工厂不可用 —— 不静默返回一个已废弃的工厂
    with pytest.raises(RuntimeError):
        _ = 提供者.session_factory


@pytest.mark.asyncio
async def test_组合层装配辅助在未配置连接串时保持未启用() -> None:
    """未配置连接串 → 保持「未启用」，装配与释放都**不报错**。"""
    提供者 = DatabaseSessionProvider(settings.build_app_settings())

    await 提供者.start()
    assert 提供者.configured is False

    await 提供者.stop()


# --------------------------------------------------------------------------------------
# 上下文对象契约（Spec D7 约束）
# --------------------------------------------------------------------------------------


def _采集上下文类字段() -> dict[str, set[str]]:
    """用 ``ast`` 采集 ``ExecutionContext`` / ``RuntimeExecutionContext`` 的字段名。

    **用 AST 判定，不用文本 grep** —— 文本匹配会命中注释与文档字符串。
    """
    结果: dict[str, set[str]] = {}
    for 路径 in 源码根.rglob("*.py"):
        树 = ast.parse(路径.read_text(encoding="utf-8"), filename=str(路径))
        for 节点 in ast.walk(树):
            if not isinstance(节点, ast.ClassDef):
                continue
            if 节点.name not in ("ExecutionContext", "RuntimeExecutionContext"):
                continue
            字段: set[str] = set()
            for 子节点 in 节点.body:
                if isinstance(子节点, ast.AnnAssign) and isinstance(
                    子节点.target, ast.Name
                ):
                    字段.add(子节点.target.id)
            结果[节点.name] = 字段
    return 结果


def test_上下文对象不携带会话或ORM字段() -> None:
    """``ExecutionContext`` / ``RuntimeExecutionContext`` **不携带**会话或 ORM 对象。

    会话只作为**方法参数**在调用链上流动，不进任何跨层契约对象
    （Spec D7 / CLAUDE.md §5.9）。

    当前这两个类型**尚未实现**（Phase 1 Harness 落地），因此本断言现在
    是「空集合也合规」—— 但它**会**在类型落地的那一刻生效，
    防止有人顺手把会话塞进上下文。
    """
    禁用字段 = {"session", "session_factory", "db_session", "orm", "orm_object"}

    for 名称, 字段 in _采集上下文类字段().items():
        违规 = 字段 & 禁用字段
        assert not 违规, f"{名称} 不应携带会话 / ORM 字段: {sorted(违规)}"
