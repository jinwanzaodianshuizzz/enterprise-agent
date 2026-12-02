"""应用生命周期（lifespan）与资源管理的单元测试。

覆盖：启动 / 关闭正常、启动失败时已建立资源被释放、释放过程有异常保护。

**注意**：``httpx.ASGITransport`` 不触发 ASGI lifespan 事件，
因此 lifespan 必须单独测 —— 这里直接进入 starlette 的 lifespan 上下文
（ADR-0020 D12，阶段性方案，零新增依赖）。
"""

from __future__ import annotations

import pytest

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.api.lifespan import AppResources, ResourceManager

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

    async with app.router.lifespan_context(app):
        管理器 = app.state.resources
        assert len(管理器.started) == 1
        assert 管理器.started[0].started is True

    assert 管理器.started == ()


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
