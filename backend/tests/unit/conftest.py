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
import os
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio


@pytest.fixture(autouse=True)
def _隔离应用环境变量() -> None:
    """清除进程里的 ``EA_*`` 应用配置变量（``EA_TEST_*`` 除外）。

    应用的进程配置走 ``EA_*`` 前缀（ADR-0020 D5）。若开发者本机残留了
    这些变量（例如在 shell 里 export 过），单元测试的结果就会依赖本机状态 ——
    这正是 ``tests/settings.py``「集中读配置、不各自兜底」纪律要防的问题。

    单元层不依赖外部服务，因此**必须**在无外部环境变量的条件下可重复运行。
    """
    for 变量 in list(os.environ):
        if 变量.startswith("EA_") and not 变量.startswith("EA_TEST_"):
            del os.environ[变量]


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
