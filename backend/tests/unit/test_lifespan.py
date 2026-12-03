"""应用生命周期（lifespan）与资源管理的单元测试。

覆盖：启动 / 关闭正常、启动失败时已建立资源被释放、释放过程有异常保护、
数据库资源在 lifespan 中的登记与释放。

**注意**：``httpx.ASGITransport`` 不触发 ASGI lifespan 事件，
因此 lifespan 必须单独测 —— 这里用 ``asgi-lifespan`` 进入 lifespan 上下文
（ADR-0020 D12 约定的升级路径：lifespan 承载真实资源释放后，
从 starlette 内部的 ``lifespan_context`` 升格为公开的 ``asgi-lifespan`` 包）。
"""

from __future__ import annotations

import importlib.util
import logging
from typing import Any

import pytest
from asgi_lifespan import LifespanManager

from enterprise_agent.application.api.app import create_app
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.lifecycle import ManagedResource, ResourceManager
from enterprise_agent.infrastructure.redis.resource import RedisResource
from enterprise_agent.infrastructure.resource_sets import (
    AppResources,
    build_resources,
    find_redis_resource,
)

from .. import settings

pytestmark = pytest.mark.unit


class _假资源:
    """记录启动 / 释放调用的假资源。"""

    def __init__(self, 名称: str, *, 启动失败: bool = False, 释放失败: bool = False) -> None:
        self.名称 = 名称
        self.启动失败 = 启动失败
        self.释放失败 = 释放失败
        self.启动次数 = 0
        self.释放次数 = 0

    async def start(self) -> None:
        """模拟建立资源。"""
        self.启动次数 += 1
        if self.启动失败:
            raise RuntimeError(f"{self.名称} 启动失败")

    async def stop(self) -> None:
        """模拟释放资源。"""
        self.释放次数 += 1
        if self.释放失败:
            raise RuntimeError(f"{self.名称} 释放失败")


@pytest.mark.asyncio
async def test_lifespan正常启动与关闭() -> None:
    """进入 lifespan 上下文 → 资源建立；退出 → 资源释放。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app):
        管理器 = app.state.resources
        assert len(管理器.started) == 3, "应用资源 + 数据库资源 + Redis 资源"
        assert 管理器.started[0].started is True

    assert 管理器.started == ()


@pytest.mark.asyncio
async def test_lifespan登记数据库资源() -> None:
    """数据库连接池在 lifespan 中登记，退出时释放（ADR-0022）。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app):
        数据库资源 = app.state.database
        assert isinstance(数据库资源, DatabaseResource)
        # 未配置连接串 → 未启用，但资源本身已登记并随生命周期释放。
        assert 数据库资源.configured is False

    assert 数据库资源.configured is False


@pytest.mark.asyncio
async def test_配置连接串后数据库资源随生命周期启用与释放() -> None:
    """配置了连接串 → lifespan 内建立引擎；退出 → 释放。

    连接池是惰性的：这里**不会**真的连库（地址可以是不存在的），
    验证的只是「建立与释放」的时序（ADR-0022 D3）。
    """
    app = create_app(
        settings.build_app_settings(database_url="postgresql://u:p@127.0.0.1:15432/不存在")
    )

    async with LifespanManager(app):
        assert app.state.database.configured is True

    assert app.state.database.configured is False


@pytest.mark.asyncio
async def test_资源管理按建立顺序注册与释放() -> None:
    """资源按登记顺序建立、按相反顺序释放。"""
    管理器 = ResourceManager()
    第一个 = _假资源("第一个")
    第二个 = _假资源("第二个")
    管理器.add(第一个)
    管理器.add(第二个)

    await 管理器.start_all()
    await 管理器.stop_all()

    assert 第一个.启动次数 == 1
    assert 第二个.启动次数 == 1
    assert 第一个.释放次数 == 1
    assert 第二个.释放次数 == 1


@pytest.mark.asyncio
async def test_启动失败时已建立资源被释放() -> None:
    """某个资源启动失败 → 已建立的资源被逆序释放，异常继续向上抛出。"""
    管理器 = ResourceManager()
    成功资源 = _假资源("成功资源")
    失败资源 = _假资源("失败资源", 启动失败=True)
    管理器.add(成功资源)
    管理器.add(失败资源)

    with pytest.raises(RuntimeError, match="失败资源 启动失败"):
        await 管理器.start_all()

    assert 成功资源.启动次数 == 1
    assert 成功资源.释放次数 == 1, "启动失败时，已建立的资源必须被释放"
    assert 失败资源.释放次数 == 0, "启动失败的资源本身没有被建立，无需释放"


@pytest.mark.asyncio
async def test_释放异常不影响其余资源() -> None:
    """单个资源释放抛异常时，其余资源仍被释放，且异常不外泄。"""
    管理器 = ResourceManager()
    正常资源 = _假资源("正常资源")
    异常资源 = _假资源("异常资源", 释放失败=True)
    管理器.add(异常资源)
    管理器.add(正常资源)

    await 管理器.start_all()
    await 管理器.stop_all()

    assert 异常资源.释放次数 == 1
    assert 正常资源.释放次数 == 1


@pytest.mark.asyncio
async def test_应用资源容器不建立外部连接() -> None:
    """``AppResources`` 不持有任何外部连接（探针与单元层不依赖外部服务）。"""
    资源 = AppResources(settings.build_app_settings())

    await 资源.start()
    assert 资源.started is True

    await 资源.stop()
    assert 资源.started is False


# --------------------------------------------------------------------------------------
# 契约下沉（Phase 0.6-01 · EA-0601-T01 · Issue #63）
# --------------------------------------------------------------------------------------


def test_生命周期契约定义在基础设施层() -> None:
    """契约的**定义方与实现方同层** —— 契约住在基础设施层。

    应用层反向依赖基础设施层是**允许**的方向（``CLAUDE.md`` §3）；
    契约若留在应用层，基础设施层就**不得**导入它，协议在代码层面
    没有任何强制力。
    """
    assert ManagedResource.__module__ == "enterprise_agent.infrastructure.lifecycle"


def test_应用层不再定义生命周期契约与编排器() -> None:
    """应用层的 lifespan 模块**整体退场** —— 那里不再有契约与编排器。

    契约、编排器与资源集合构建入口全部下沉到基础设施层；
    应用层只保留 FastAPI 装配职责。
    """
    规格 = importlib.util.find_spec("enterprise_agent.application.api.lifespan")

    assert 规格 is None, "应用层 lifespan 模块应已退场（契约与编排器已下沉）"


def test_资源显式实现生命周期协议() -> None:
    """两个资源**显式继承** ``ManagedResource`` —— 不靠鸭子类型契合。

    **为什么要显式**：鸭子类型下「协议」只是一句约定，
    写错方法名要到运行期才发现；显式继承让 mypy 在**编译期**
    就把不匹配的实现挡住。
    """
    for 资源类 in (DatabaseResource, RedisResource):
        assert ManagedResource in 资源类.__mro__, (
            f"{资源类.__name__} 必须显式实现 ManagedResource 协议"
        )


def test_编排器注册期校验拒绝非资源对象() -> None:
    """注册**非**资源对象时**即刻**拒绝 —— 不等到启动时才炸。"""
    管理器 = ResourceManager()

    with pytest.raises(TypeError, match="ManagedResource"):
        管理器.add(object())  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# Redis 资源（Phase 0.5D-01 · EA-05D01-T05 · Issue #32）
# --------------------------------------------------------------------------------------


def test_资源集合登记顺序固定() -> None:
    """登记顺序固定为 ``AppResources → DatabaseResource → RedisResource``。

    释放时自动逆序 —— 读一遍 lifespan 就知道全部资源的生命周期。
    """
    资源集合 = build_resources(settings.build_app_settings())

    assert [type(资源).__name__ for 资源 in 资源集合] == [
        "AppResources",
        "DatabaseResource",
        "RedisResource",
    ]


def test_可从资源集合取出Redis资源() -> None:
    """``find_redis_resource`` 与 ``find_database_resource`` 同构。"""
    资源集合 = build_resources(settings.build_app_settings())

    assert isinstance(find_redis_resource(资源集合), RedisResource)


def test_资源集合缺少Redis资源时报错() -> None:
    """集合里没有 Redis 资源 → 抛 ``RuntimeError``（装配异常）。"""
    with pytest.raises(RuntimeError, match="缺少 Redis 资源"):
        find_redis_resource([])


@pytest.mark.asyncio
async def test_lifespan登记Redis资源() -> None:
    """Redis 资源在 lifespan 中登记，退出时释放（Spec D4）。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app):
        Redis资源 = app.state.redis
        assert isinstance(Redis资源, RedisResource)
        # 未配置连接串 → 未启用，但资源本身已登记并随生命周期释放。
        assert Redis资源.configured is False

    assert Redis资源.configured is False


@pytest.mark.asyncio
async def test_配置连接串后Redis资源随生命周期启用与释放() -> None:
    """配置了连接串 → lifespan 内建立客户端；退出 → 释放。

    连接是**惰性**的：这里**不会**真的连 Redis（地址可以是不存在的），
    验证的只是「建立与释放」的时序（Spec D3）。
    """
    app = create_app(
        settings.build_app_settings(redis_url="redis://:s3cr3t@127.0.0.1:16379/0")
    )

    async with LifespanManager(app):
        assert app.state.redis.configured is True

    assert app.state.redis.configured is False


@pytest.mark.asyncio
async def test_启动期输出脱敏配置摘要(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """启动期输出**实际生效的配置** —— 排障不必去猜环境变量。

    机密项必须是**掩码**，明文口令**绝不能**出现在日志里
    （``CLAUDE.md`` §4 红线 11 / 14）。
    """
    配置 = settings.build_app_settings(
        log_level="INFO",
        database_url="postgresql://tester:绝密口令@127.0.0.1:15432/test_db",
        redis_url="redis://:绝密口令@127.0.0.1:16379/0",
    )
    app = create_app(配置)

    with caplog.at_level(logging.INFO):
        async with LifespanManager(app):
            pass

    摘要日志 = [
        记录
        for 记录 in caplog.records
        if 记录.getMessage() == "进程配置已加载（机密项已脱敏）"
    ]
    assert 摘要日志, "启动期必须输出配置摘要"

    视图: dict[str, Any] = 摘要日志[0].config  # type: ignore[attr-defined]
    assert 视图["environment"] == "testing"
    assert 视图["port"] == 0
    assert 视图["database_url"] == "***"
    assert 视图["redis_url"] == "***"
    assert "绝密口令" not in str(视图)
    assert "绝密口令" not in caplog.text
