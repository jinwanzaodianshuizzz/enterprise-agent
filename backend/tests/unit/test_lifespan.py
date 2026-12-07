"""应用生命周期（lifespan）与资源管理的单元测试。

覆盖：启动 / 关闭正常、启动失败时已建立资源被释放、释放过程有异常保护、
数据库资源在 lifespan 中的登记与释放。

**注意**：``httpx.ASGITransport`` 不触发 ASGI lifespan 事件，
因此 lifespan 必须单独测 —— 这里用 ``asgi-lifespan`` 进入 lifespan 上下文
（ADR-0020 D12 约定的升级路径：lifespan 承载真实资源释放后，
从 starlette 内部的 ``lifespan_context`` 升格为公开的 ``asgi-lifespan`` 包）。
"""

from __future__ import annotations

import ast
import importlib.util
import logging
from pathlib import Path
from typing import Any

import pytest
from asgi_lifespan import LifespanManager
from redis.asyncio.connection import Connection

from enterprise_agent.application.api.app import create_app
from enterprise_agent.infrastructure.database import resource as database_resource
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.lifecycle import (
    ManagedResource,
    ResourceManager,
    ResourceState,
)
from enterprise_agent.infrastructure.redis.resource import RedisResource
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_redis_resource,
)

from .. import settings

pytestmark = pytest.mark.unit


class _假资源:
    """记录启动 / 释放调用的假资源。

    **这是注入的协作者，不是对被测对象的 mock** ——
    被测对象（``ResourceManager``）的顺序、失败回滚、异常隔离逻辑
    被完整执行。

    **记录调用顺序**：只记次数无法区分「按顺序释放」与「按任意顺序释放」——
    顺序是编排器的核心契约，必须能被断言。
    """

    def __init__(
        self,
        名称: str,
        *,
        启动失败: bool = False,
        释放失败: bool = False,
        流水: list[str] | None = None,
    ) -> None:
        self.名称 = 名称
        self.启动失败 = 启动失败
        self.释放失败 = 释放失败
        self.启动次数 = 0
        self.释放次数 = 0
        #: 调用顺序流水（``"启动:<名称>"`` / ``"释放:<名称>"``）。
        #:
        #: **多个假资源共用同一份流水** 才能断言**全局**顺序 ——
        #: 各自持有一份的话，拼接两个列表得到的只是「各自内部的顺序」，
        #: 无法区分「按登记顺序建立、逆序释放」与「任意顺序」。
        #: 不传时各自独立（只需要看单资源行为的用例用得上）。
        self.调用顺序: list[str] = [] if 流水 is None else 流水
        self._状态 = ResourceState.DISABLED

    @property
    def name(self) -> str:
        """资源标识。"""
        return self.名称

    @property
    def state(self) -> ResourceState:
        """资源状态。"""
        return self._状态

    async def start(self) -> None:
        """模拟建立资源。"""
        self.启动次数 += 1
        self.调用顺序.append(f"启动:{self.名称}")
        if self.启动失败:
            raise RuntimeError(f"{self.名称} 启动失败")
        self._状态 = ResourceState.ACTIVE

    async def stop(self) -> None:
        """模拟释放资源。"""
        self.释放次数 += 1
        self.调用顺序.append(f"释放:{self.名称}")
        self._状态 = ResourceState.RELEASED
        if self.释放失败:
            raise RuntimeError(f"{self.名称} 释放失败")


@pytest.mark.asyncio
async def test_lifespan正常启动与关闭() -> None:
    """进入 lifespan 上下文 → 资源建立；退出 → 资源释放。"""
    app = create_app(settings.build_app_settings())

    async with LifespanManager(app):
        管理器 = app.state.resources
        assert len(管理器.started) == 2, "数据库资源 + Redis 资源"
        assert isinstance(管理器.started[0], DatabaseResource)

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
        数据库资源 = app.state.database
        assert 数据库资源.configured is True

    # 关闭后：状态上的引用**被清空**（规格 §5.3）——
    # 「释放之后仍能取到一个半开引擎」是明确的缺陷。
    assert app.state.database is None
    assert 数据库资源.configured is False
    assert 数据库资源.state is ResourceState.RELEASED


@pytest.mark.asyncio
async def test_资源管理按建立顺序注册与释放() -> None:
    """资源按登记顺序建立、按相反顺序释放。

    **断言的是顺序，不只是次数** —— 只数次数的话，
    「按顺序释放」与「按任意顺序释放」无法区分。
    """
    管理器 = ResourceManager()
    流水: list[str] = []
    第一个 = _假资源("第一个", 流水=流水)
    第二个 = _假资源("第二个", 流水=流水)
    管理器.add(第一个)
    管理器.add(第二个)

    await 管理器.start_all()
    await 管理器.stop_all()

    assert 第一个.启动次数 == 1
    assert 第二个.启动次数 == 1
    assert 第一个.释放次数 == 1
    assert 第二个.释放次数 == 1
    assert 流水 == [
        "启动:第一个",
        "启动:第二个",
        "释放:第二个",
        "释放:第一个",
    ], "建立顺序必须等于登记顺序，释放顺序必须与之相反"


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
async def test_多个资源成功后失败则全部已成功资源都被释放() -> None:
    """**多个**资源已成功、随后一个失败 → 全部已成功资源都被释放。

    只覆盖「1 成功 + 1 失败」是不够的：第二个资源成功时，
    逆序释放路径要连续弹栈两次 —— 只测一个成功资源无法暴露
    「弹栈只弹一次」这类缺陷。
    """
    管理器 = ResourceManager()
    第一个 = _假资源("第一个")
    第二个 = _假资源("第二个")
    失败资源 = _假资源("失败资源", 启动失败=True)
    管理器.add(第一个)
    管理器.add(第二个)
    管理器.add(失败资源)

    with pytest.raises(RuntimeError, match="失败资源 启动失败"):
        await 管理器.start_all()

    assert 第一个.释放次数 == 1, "第一个资源已成功建立，必须被释放"
    assert 第二个.释放次数 == 1, "第二个资源已成功建立，必须被释放"
    assert 失败资源.释放次数 == 0, "启动失败的资源本身没有被建立，无需释放"
    assert 第一个.调用顺序 == ["启动:第一个", "释放:第一个"]
    assert 第二个.调用顺序 == ["启动:第二个", "释放:第二个"]


@pytest.mark.asyncio
async def test_释放异常不影响其余资源(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """单个资源释放抛异常时，其余资源仍被释放，且异常不外泄。

    **异常必须留下日志痕迹** —— 释放失败被吞掉是契约的一部分，
    但「被吞掉且无迹可寻」等于把故障藏起来：排障时无从得知
    哪个资源没能正常释放。
    """
    管理器 = ResourceManager()
    正常资源 = _假资源("正常资源")
    异常资源 = _假资源("异常资源", 释放失败=True)
    管理器.add(异常资源)
    管理器.add(正常资源)

    with caplog.at_level(logging.ERROR):
        await 管理器.start_all()
        await 管理器.stop_all()

    assert 异常资源.释放次数 == 1
    assert 正常资源.释放次数 == 1

    释放日志 = [
        记录 for 记录 in caplog.records if "资源释放失败" in 记录.getMessage()
    ]
    assert 释放日志, "释放失败必须留下日志"
    assert 释放日志[0].exc_info is not None, "日志必须带异常栈，否则无从定位原因"
    assert "异常资源" in 释放日志[0].getMessage(), "日志必须指出是哪个资源释放失败"


@pytest.mark.asyncio
async def test_编排器重复释放是空操作() -> None:
    """``stop_all()`` 第二次调用是**空操作** —— 不重复释放、不抛异常。

    幂等在编排器这一层与在资源自身那一层**都要成立**：
    资源自己的 ``stop()`` 幂等只保证「重复调用不炸」，
    编排器不重复调用才是「资源不被释放两次」的保证
    （释放两次意味着关闭的连接被再关一次、状态被二次改写）。
    """
    管理器 = ResourceManager()
    资源 = _假资源("资源")
    管理器.add(资源)

    await 管理器.start_all()
    await 管理器.stop_all()
    await 管理器.stop_all()

    assert 资源.释放次数 == 1, "重复释放不得重复调用资源的 stop()"
    assert 资源.调用顺序 == ["启动:资源", "释放:资源"]
    assert 管理器.started == (), "释放后已建立列表必须为空"


@pytest.mark.asyncio
async def test_释放异常后再次释放仍是空操作() -> None:
    """**释放抛过异常**之后再次 ``stop_all()`` —— 仍是空操作、不抛异常。

    规格 U6 的原文是「**释放异常后**再次释放」——
    只覆盖「正常释放后再释放」少了一半：释放抛异常的那条路径
    同样会把资源从已建立列表里摘除，第二次调用必须照样是空操作。
    """
    管理器 = ResourceManager()
    异常资源 = _假资源("异常资源", 释放失败=True)
    正常资源 = _假资源("正常资源")
    管理器.add(异常资源)
    管理器.add(正常资源)

    await 管理器.start_all()
    await 管理器.stop_all()  # 异常资源的 stop() 抛错，被编排器吞掉

    # 第二次释放：不得抛异常，也不得重复调用 stop()。
    await 管理器.stop_all()

    assert 异常资源.释放次数 == 1, "释放失败后再次释放不得重复调用 stop()"
    assert 正常资源.释放次数 == 1, "释放失败后再次释放不得重复调用 stop()"
    assert 管理器.started == ()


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


def test_API角色资源集合登记顺序固定() -> None:
    """API 角色的登记顺序固定为 ``DatabaseResource → RedisResource``。

    释放时自动逆序 —— 读一遍 lifespan 就知道全部资源的生命周期。

    **恰为两项** —— 不含任何「只持有进程配置」的占位资源：
    资源集合 = 一组需要生命周期管理的外部资源，
    混入不持有外部连接的配置容器会稀释这一语义（规格 §2.5 P4）。
    """
    资源集合 = build_resources(ProcessRole.API, settings.build_app_settings())

    assert [type(资源).__name__ for 资源 in 资源集合] == [
        "DatabaseResource",
        "RedisResource",
    ]


def test_可从资源集合取出Redis资源() -> None:
    """``find_redis_resource`` 与 ``find_database_resource`` 同构。"""
    资源集合 = build_resources(ProcessRole.API, settings.build_app_settings())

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
        Redis资源 = app.state.redis
        assert Redis资源.configured is True

    # 关闭后：状态上的引用**被清空**（规格 §5.3）。
    assert app.state.redis is None
    assert Redis资源.configured is False
    assert Redis资源.state is ResourceState.RELEASED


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



def _当前状态(资源: ManagedResource) -> ResourceState:
    """读取资源当前状态。

    **刻意走独立函数调用** —— mypy 会把上一次的 ``is`` 断言**收窄**到
    成员表达式（``资源.state``）上，于是「先断言 ACTIVE、再断言 RELEASED」
    会被误判成「两个不可能同时成立的类型」。

    函数调用结果**不被收窄** —— 三态迁移的断言因此可以如实写出来。
    """
    return 资源.state


# --------------------------------------------------------------------------------------
# 资源状态三态与生命周期语义（Phase 0.6-01 · EA-0601-T02 · Issue #64）
# --------------------------------------------------------------------------------------

#: 一个**不可达**的数据库地址 —— 任何真实的连接尝试都会失败。
不可达数据库 = "postgresql://测试:绝密口令@127.0.0.1:1/不存在"


@pytest.mark.asyncio
async def test_数据库资源状态三态迁移() -> None:
    """未启用 → 已启用 → 已释放，**三态语义统一**。

    「未配置」与「已释放」是**不同的状态** —— 混为一谈会让排障
    把「资源被停掉」误判成「没配数据库」。
    """
    资源 = DatabaseResource(settings.build_app_settings())

    assert _当前状态(资源) is ResourceState.DISABLED

    await 资源.start()
    assert _当前状态(资源) is ResourceState.DISABLED, "未配置连接串时不得变为已启用"

    已配置资源 = DatabaseResource(settings.build_app_settings(database_url=不可达数据库))
    await 已配置资源.start()
    assert _当前状态(已配置资源) is ResourceState.ACTIVE

    await 已配置资源.stop()
    assert _当前状态(已配置资源) is ResourceState.RELEASED


@pytest.mark.asyncio
async def test_Redis资源状态三态迁移() -> None:
    """Redis 资源与数据库资源的**三态语义一致**。"""
    资源 = RedisResource(settings.build_app_settings())

    assert _当前状态(资源) is ResourceState.DISABLED

    await 资源.start()
    assert _当前状态(资源) is ResourceState.DISABLED, "未配置连接串时不得变为已启用"

    已配置资源 = RedisResource(
        settings.build_app_settings(redis_url="redis://:绝密口令@127.0.0.1:16379/0")
    )
    await 已配置资源.start()
    assert _当前状态(已配置资源) is ResourceState.ACTIVE

    await 已配置资源.stop()
    assert _当前状态(已配置资源) is ResourceState.RELEASED


@pytest.mark.asyncio
async def test_重复启动不产生第二个引擎() -> None:
    """重复 ``start()`` **不重建引擎** —— 旧引擎被孤立即连接池泄漏。"""
    资源 = DatabaseResource(settings.build_app_settings(database_url=不可达数据库))

    await 资源.start()
    原引擎 = 资源._engine
    assert 原引擎 is not None

    await 资源.start()

    assert 资源._engine is 原引擎, "二次 start() 重建了引擎 —— 旧连接池被孤立泄漏"
    await 资源.stop()


@pytest.mark.asyncio
async def test_重复启动不产生第二个Redis客户端() -> None:
    """重复 ``start()`` **不重建 Redis 客户端** —— 旧客户端与旧池被孤立。

    **数据库侧的同类断言不能替代这一条** —— 两者是不同的资源实现
    （不同的幂等判据、不同的释放路径）。池与客户端一旦被孤立，
    既不会被 ``aclose()`` 也不会被 ``disconnect()``，连接就此泄漏。
    """
    资源 = RedisResource(
        settings.build_app_settings(redis_url="redis://:绝密口令@127.0.0.1:16379/0")
    )

    await 资源.start()
    原客户端 = 资源._client
    原连接池 = 资源._pool
    assert 原客户端 is not None
    assert 原连接池 is not None

    await 资源.start()

    assert 资源._client is 原客户端, "二次 start() 重建了客户端 —— 旧客户端被孤立泄漏"
    assert 资源._pool is 原连接池, "二次 start() 重建了连接池 —— 旧连接池被孤立泄漏"

    await 资源.stop()


@pytest.mark.asyncio
async def test_状态查询不触发远端IO(monkeypatch: pytest.MonkeyPatch) -> None:
    """查询资源状态**不发起任何远端 IO**（规格 §3.3）。

    判定方式：把连接指向**不可达**地址 —— 任何真实的连接尝试都会抛错；
    状态查询正常返回即证明没有发生 IO。Redis 侧再叠加一次
    「连接建立次数」计数，双重保险。
    """
    建连次数 = 0
    原方法 = Connection.connect

    async def _计数连接(self: Connection) -> None:
        nonlocal 建连次数
        建连次数 += 1
        await 原方法(self)

    monkeypatch.setattr(Connection, "connect", _计数连接)

    数据库资源 = DatabaseResource(settings.build_app_settings(database_url=不可达数据库))
    await 数据库资源.start()
    Redis资源 = RedisResource(
        settings.build_app_settings(redis_url="redis://:绝密口令@127.0.0.1:1/0")
    )
    await Redis资源.start()

    assert _当前状态(数据库资源) is ResourceState.ACTIVE
    assert _当前状态(Redis资源) is ResourceState.ACTIVE
    assert 建连次数 == 0, "查询状态触发了连接建立 —— 状态查询必须是纯内存态"

    await 数据库资源.stop()
    await Redis资源.stop()


@pytest.mark.asyncio
async def test_释放后取用得到已释放理由() -> None:
    """释放后取用得到的是「已释放」理由 —— **不是**「未配置」。"""
    资源 = DatabaseResource(settings.build_app_settings(database_url=不可达数据库))
    await 资源.start()
    await 资源.stop()

    with pytest.raises(RuntimeError, match="已释放"):
        _ = 资源.session_factory
    with pytest.raises(RuntimeError, match="已释放"):
        _ = 资源.engine


@pytest.mark.asyncio
async def test_未配置与已释放的理由可区分且不含凭据() -> None:
    """两种拒绝理由**可区分**，且**都不含凭据**。

    理由文本会进 503 响应与日志 —— 凭据一律不进
    （``CLAUDE.md`` §4 红线 11 / 14）。
    """
    未配置资源 = DatabaseResource(settings.build_app_settings())
    await 未配置资源.start()

    with pytest.raises(RuntimeError, match="未配置") as 未配置异常:
        _ = 未配置资源.session_factory

    已释放资源 = DatabaseResource(settings.build_app_settings(database_url=不可达数据库))
    await 已释放资源.start()
    await 已释放资源.stop()

    with pytest.raises(RuntimeError, match="已释放") as 已释放异常:
        _ = 已释放资源.session_factory

    assert str(未配置异常.value) != str(已释放异常.value)
    assert "绝密口令" not in str(未配置异常.value)
    assert "绝密口令" not in str(已释放异常.value)


@pytest.mark.asyncio
async def test_停止幂等且状态不回退() -> None:
    """``stop()`` 重复调用是空操作 —— 状态**不回退**到「未启用」。"""
    资源 = DatabaseResource(settings.build_app_settings(database_url=不可达数据库))
    await 资源.start()

    await 资源.stop()
    await 资源.stop()

    assert _当前状态(资源) is ResourceState.RELEASED


@pytest.mark.asyncio
async def test_释放失败向上抛出不被吞掉(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """资源自身的 ``stop()`` 释放失败时**向上抛** —— 不吞异常。

    两层契约的里层：资源负责让真实失败原因可见，
    由编排层的异常保护兜住（规格 §3.5）。
    """
    资源 = DatabaseResource(settings.build_app_settings(database_url=不可达数据库))
    await 资源.start()
    引擎 = 资源._engine
    assert 引擎 is not None

    async def _释放失败(self: object) -> None:
        raise RuntimeError("释放失败")

    monkeypatch.setattr(type(引擎), "dispose", _释放失败)

    with pytest.raises(RuntimeError, match="释放失败"):
        await 资源.stop()


@pytest.mark.asyncio
async def test_启动失败不留半初始化状态(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """建立过程失败 → **不留半初始化状态**（等价于「从未建立」）。"""
    def _建引擎失败(settings: object) -> object:
        raise RuntimeError("引擎创建失败")

    monkeypatch.setattr(database_resource, "create_engine", _建引擎失败)

    资源 = DatabaseResource(settings.build_app_settings(database_url=不可达数据库))

    with pytest.raises(RuntimeError, match="引擎创建失败"):
        await 资源.start()

    assert _当前状态(资源) is ResourceState.DISABLED
    assert 资源.configured is False
    with pytest.raises(RuntimeError):
        _ = 资源.session_factory


# --------------------------------------------------------------------------------------
# 角色化资源集合（Phase 0.6-01 · EA-0601-T03 · Issue #65）
# --------------------------------------------------------------------------------------


def test_WORKER角色资源集合含数据库与RabbitMQ与Redis() -> None:
    """Worker 类角色的资源集合 = **数据库 + RabbitMQ + Redis**。

    **Redis 于 Phase 2.0c 切片 C 进入**（ADR-0042 D7）—— 切片 B 的 D9
    把 Redis 排除在 Worker 之外，理由原文是「Redis 的用武之地是切片 C
    的事件流」，即**为本切片预留的临时排除**。切片 C 落地后 Worker 需要
    Redis 发布执行事件通知与订阅取消请求。

    **但 Redis 仍是可选依赖** —— 未配置 ``EA_REDIS_URL`` 时该资源保持
    「未启用」，不建客户端、不报错、不阻断启动（ADR-0042 D8）。
    """
    资源集合 = build_resources(ProcessRole.WORKER, settings.build_app_settings())

    assert [type(资源).__name__ for 资源 in 资源集合] == [
        "DatabaseResource",
        "RabbitMQResource",
        "RedisResource",
    ]
    assert any(isinstance(资源, RedisResource) for 资源 in 资源集合)


def test_未登记的角色被拒绝() -> None:
    """未登记的进程角色**直接拒绝** —— 不猜资源集合。"""
    with pytest.raises(ValueError, match="未登记的进程角色"):
        build_resources("不存在的角色", settings.build_app_settings())


def test_进程角色是枚举且与字符串等价() -> None:
    """角色是**枚举**而非裸字符串 —— 且与字符串取值等价。

    **枚举**：角色是领域概念（决定一个进程持有哪些基础设施资源），
    裸字符串会让「拼错角色名」与「角色不存在」难以区分。

    **与字符串等价**：既有调用方按裸字符串传角色仍然可用 ——
    枚举化不应成为破坏性变更。
    """
    assert ProcessRole.API.value == "api"
    assert ProcessRole.WORKER.value == "worker"
    # StrEnum 成员就是 str 的子类 —— 赋给 str 变量后与同值字符串相等。
    api_别名: str = ProcessRole.API
    assert api_别名 == "api"

    枚举集合 = build_resources(ProcessRole.API, settings.build_app_settings())
    字符串集合 = build_resources("api", settings.build_app_settings())

    assert [type(资源).__name__ for 资源 in 枚举集合] == [
        type(资源).__name__ for 资源 in 字符串集合
    ]


def test_进程配置的取用路径未变() -> None:
    """移除占位资源**不改变**进程配置的取用方式。

    配置仍经 ``deps.get_settings`` 从 ``app.state.settings`` 取 ——
    占位资源的退场不得牵连这条路径。
    """
    from starlette.requests import Request

    from enterprise_agent.application.api.deps import get_settings

    app = create_app(settings.build_app_settings())
    请求 = Request({"type": "http", "method": "GET", "path": "/", "app": app})

    assert get_settings(请求) is app.state.settings


def test_资源实例只由资源集合入口创建() -> None:
    """基础设施资源**只**由资源集合入口创建 —— 创建点唯一。

    **为什么要有这道守护**：规格 §6.1 要求「一个客户端、一个创建点」。
    模块自行 ``DatabaseResource(settings)`` 就是长出第二个创建点，
    两个连接池同时存在、只有一个被释放 —— 连接泄漏且无人察觉。

    判定用 **AST**（不是文本 grep）—— 注释与文档字符串里正当地提到
    资源类名不会被误伤。
    """
    源码根 = Path(__file__).resolve().parents[2] / "src" / "enterprise_agent"
    组合层根 = Path(__file__).resolve().parents[2] / "apps"
    允许位置 = "infrastructure/resource_sets.py"
    违规: list[str] = []

    for 根 in (源码根, 组合层根):
        for 路径 in sorted(根.rglob("*.py")):
            树 = ast.parse(路径.read_text(encoding="utf-8"), filename=str(路径))
            for 节点 in ast.walk(树):
                if not isinstance(节点, ast.Call):
                    continue
                函数 = 节点.func
                名称 = (
                    函数.id
                    if isinstance(函数, ast.Name)
                    else 函数.attr
                    if isinstance(函数, ast.Attribute)
                    else ""
                )
                if 名称 in {"DatabaseResource", "RedisResource"}:
                    相对 = 路径.as_posix()
                    if not 相对.endswith(允许位置):
                        违规.append(f"{相对}:{节点.lineno}")

    assert 违规 == [], (
        "基础设施资源只能在资源集合入口创建 —— "
        f"以下位置自行 new 了资源：{违规}"
    )
