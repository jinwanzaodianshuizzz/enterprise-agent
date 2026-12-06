"""Application Layer 的 HTTP 接入实现。

职责：所有外部请求的接入点 —— 路由注册、请求校验、鉴权编排、响应转换、
统一错误信封、请求上下文与访问日志。

**边界**：API 层只做校验、鉴权、编排调用与响应转换，
不直接编写 Agent 业务逻辑（``CLAUDE.md`` §6.1）。

**为什么 ``create_app`` 是**惰性**导出的**（2026-12-06 修正）——
本模块此前**急切** ``from ...app import create_app``，于是**任何**
``application.api.*`` 子模块的导入都会把**整个应用装配图**拖进来
（``app`` → ``deps`` → ``application.iam`` → ``application.api.exceptions``
→ **回到本包**）。

**后果** —— **导入顺序决定成败**：先导入
``enterprise_agent.application.iam.identity``（或任何 ``iam`` 模块）
就会撞上「部分初始化的模块」错误：

.. code-block:: text

    ImportError: cannot import name 'IdentityProvider' from partially
    initialized module 'enterprise_agent.application.iam.identity'

这类缺陷**测试抓不到** —— 现有用例恰好都先导入 ``application.api.app``，
顺序「碰巧」是对的。

**惰性导出（PEP 562）** —— ``create_app`` 在**首次访问**时才导入；
导入 ``application.api.exceptions`` / ``.deps`` 等子模块**不再**触发
``app.py`` 的加载，循环被打断。``from enterprise_agent.application.api
import create_app`` 的**既有用法保持不变**。
"""

from __future__ import annotations

from typing import Any

__all__ = ["create_app"]


def __getattr__(name: str) -> Any:
    """惰性导出 ``create_app``（PEP 562）。

    :param name: 被访问的属性名。
    :return: ``create_app`` 函数。
    :raises AttributeError: 属性名不是 ``create_app``。
    """
    if name == "create_app":
        from enterprise_agent.application.api.app import create_app

        return create_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    """让 ``dir()`` 仍能看到 ``create_app``。"""
    return sorted(__all__)
