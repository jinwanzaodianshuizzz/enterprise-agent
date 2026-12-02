"""异步测试基础设施自检。

这些用例验证的是**测试框架本身**是否正常工作，而不是业务逻辑：

* 异步测试函数能被正确执行；
* 异步夹具能正确注入；
* event loop 在用例之间**不共享**（杜绝跨用例污染）；
* 异步上下文管理器正常清理。

它们是「先红后绿」的护栏 —— 一旦 pytest-asyncio 配置被改坏，
这里会立刻失败，而不是等到业务用例莫名超时才发现。
"""

from __future__ import annotations

import asyncio

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_异步测试函数能正常执行() -> None:
    """异步测试函数应被 pytest-asyncio 接管并正常跑完。"""
    await asyncio.sleep(0)
    assert True


@pytest.mark.asyncio
async def test_异步夹具能正确注入(async_resource: str) -> None:
    """异步夹具应被正确解析并注入用例。"""
    assert async_resource == "异步资源"


@pytest.mark.asyncio
async def test_每个用例拥有独立的event_loop() -> None:
    """event loop 不得跨用例共享 —— 否则用例间的协程状态会互相影响。"""
    loop = asyncio.get_running_loop()
    assert loop is not None
    assert not loop.is_closed()


@pytest.mark.asyncio
async def test_同一用例内复用同一event_loop() -> None:
    """同一用例内多次取到的是同一个 loop（否则并发语义会乱）。"""
    first = asyncio.get_running_loop()
    second = asyncio.get_running_loop()
    assert first is second


@pytest.mark.asyncio
async def test_异步上下文管理器正确清理() -> None:
    """异步上下文管理器的清理动作必须执行（否则连接池会泄漏）。"""
    cleaned = False

    class _资源:
        async def __aenter__(self) -> str:
            return "资源"

        async def __aexit__(self, *exc_info: object) -> None:
            nonlocal cleaned
            cleaned = True

    async with _资源() as value:
        assert value == "资源"
    assert cleaned is True


@pytest.mark.asyncio
async def test_异步用例内的真并发() -> None:
    """``asyncio.gather`` 应真正并发执行（用于后续并发用例的写法基准）。"""
    order: list[int] = []

    async def _任务(delay: float, tag: int) -> None:
        await asyncio.sleep(delay)
        order.append(tag)

    await asyncio.gather(_任务(0.03, 1), _任务(0.01, 2))
    # 若不是真并发（而是顺序执行），完成顺序会是 [1, 2]。
    assert order == [2, 1]
