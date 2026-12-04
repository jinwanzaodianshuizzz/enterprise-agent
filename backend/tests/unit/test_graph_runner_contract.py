"""``GraphRunner`` 窄接口的契约测试（Phase 1.0 · EA-1000-T08）。

**核心价值**：Engine 只依赖本协议 —— 因此 Engine 的单元测试可以用假
Runner，不必跑真图；``langgraph`` 的 import 边界也因此被挡在
``harness/graph/executor.py`` 之内。
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

import pytest

from enterprise_agent.harness.graph.contracts import GraphRunner

pytestmark = pytest.mark.unit


def test_公开成员恰为compile与invoke() -> None:
    """``GraphRunner`` 的公开成员**恰为** ``compile`` 与 ``invoke``。

    规格 §15.3：不加 ``resume`` / ``interrupt`` / ``astream`` ——
    没人调用的成员是「为将来预留的抽象」。
    """
    公开成员 = {
        名称
        for 名称 in dir(GraphRunner)
        if not 名称.startswith("_") and callable(getattr(GraphRunner, 名称, None))
    }

    assert 公开成员 == {"compile", "invoke"}


def test_协议签名中不出现langgraph类型() -> None:
    """协议**不暴露图框架的类型** —— 否则 Engine 就间接依赖了 LangGraph。"""
    for 名称 in ("compile", "invoke"):
        函数 = getattr(GraphRunner, 名称)
        注解 = [
            str(参数.annotation) for 参数 in inspect.signature(函数).parameters.values()
        ]
        文本 = " ".join(注解)

        assert "langgraph" not in 文本, f"{名称} 的签名泄露了 langgraph 类型"
        assert "StateGraph" not in 文本
        assert "CompiledStateGraph" not in 文本
        assert "Pregel" not in 文本


def test_invoke的关键字参数() -> None:
    """``context`` 与 ``config`` 是**关键字参数** —— 调用方必须显式传。

    ``context`` 走关键字是 LangGraph 的硬要求（放进 ``config`` 不生效），
    接口层把它固化下来，调用方就不可能写错。
    """
    签名 = inspect.signature(GraphRunner.invoke)

    assert 签名.parameters["context"].kind is inspect.Parameter.KEYWORD_ONLY
    assert 签名.parameters["config"].kind is inspect.Parameter.KEYWORD_ONLY


def test_invoke接受状态与上下文() -> None:
    """``invoke`` 的入参形状 —— 状态、上下文、配置。"""
    签名 = inspect.signature(GraphRunner.invoke)
    参数 = set(签名.parameters)

    assert "state" in 参数
    assert "context" in 参数
    assert "config" in 参数


def test_协议可运行时判定() -> None:
    """协议是 ``runtime_checkable`` —— 结构化子类型检查可用。"""
    assert getattr(GraphRunner, "_is_runtime_protocol", False) is True


def test_协议不依赖图框架() -> None:
    """**本协议模块不 import langgraph** —— 依赖边界因此可控。

    这条断言直接对应「Engine 与 ``langgraph`` 零耦合」这条纪律
    （规格 §6.3）：如果 ``contracts.py`` 导入了 langgraph，本测试会失败。

    **用 AST 判定 import，而不是文本匹配** —— 模块的文档字符串里
    正当地提到 ``langgraph``（解释「为什么不用它」），文本匹配会误伤
    （与架构守卫同源的理由）。
    """
    import ast
    import sys

    模块 = sys.modules[GraphRunner.__module__]
    源码 = inspect.getsource(模块)
    树 = ast.parse(源码)

    导入的模块: set[str] = set()
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Import):
            导入的模块.update(别名.name for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom) and 节点.module:
            导入的模块.add(节点.module)

    assert not any(名.startswith("langgraph") for 名 in 导入的模块), (
        f"协议模块不得 import langgraph: {sorted(导入的模块)}"
    )


def test_假实现可满足协议() -> None:
    """一个**最小**实现即可满足协议 —— 证明接口确实窄。"""

    class 假Runner:
        async def compile(self) -> object:
            return object()

        async def invoke(
            self,
            state: Mapping[str, Any],
            *,
            context: Any,
            config: Mapping[str, Any],
        ) -> Mapping[str, Any]:
            return state

    assert isinstance(假Runner(), GraphRunner)
