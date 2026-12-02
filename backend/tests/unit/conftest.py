"""单元测试层的夹具。

单元层**不依赖任何外部服务**，因此这里不放数据库 / 消息队列相关夹具。

当前只提供一个异步夹具样例 —— 用于验证 pytest-asyncio 的异步夹具解析、
注入与清理路径（`enterprise-backend-testing` SKILL §6.1：夹具是隔离域的载体，
其生命周期行为本身需要被验证）。

.. note::
   异步夹具必须用 :func:`pytest_asyncio.fixture` 装饰 —— ``asyncio_mode = "strict"``
   下，普通的 ``pytest.fixture`` 不会把协程夹具交给 asyncio 插件处理。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest_asyncio


@pytest_asyncio.fixture
async def async_resource() -> AsyncIterator[str]:
    """异步夹具样例 —— 产出一个字符串，退出时做一次异步清理。

    退出阶段的清理动作刻意放在 ``finally`` 里：**即使用例失败，
    异步资源也必须被释放**（与 SKILL §6.1「失败也要尽可能清理」一致）。
    """
    await asyncio.sleep(0)
    try:
        yield "异步资源"
    finally:
        await asyncio.sleep(0)
