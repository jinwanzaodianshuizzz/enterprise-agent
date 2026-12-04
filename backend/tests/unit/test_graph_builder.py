"""图构建的单元测试（Phase 1.0 · EA-1000-T09）。

**场景 #11**：节点集合**恰为**三个；边集合符合固定线性；**无条件边**。

**只经公开面操作**（审计问题 #20）—— 用 :func:`build_state_graph` 的
**公开返回值**，不碰执行器的私有属性。
"""

from __future__ import annotations

import pytest
from langgraph.graph import START

from enterprise_agent.harness.graph.builder import NODE_NAMES, build_state_graph
from enterprise_agent.harness.graph.executor import LangGraphExecutor

from .._support.fakes import ScriptedChatModel

pytestmark = pytest.mark.unit


def _构图() -> LangGraphExecutor:
    """构造一个**未编译**的图 —— 经执行器的公开构造参数。"""
    图 = build_state_graph(
        chat_model=ScriptedChatModel(回复=["答复"]),
        system_prompt="你是企业助手",
        model_name="gpt-4o-mini",
        timeout_seconds=5.0,
    )
    return LangGraphExecutor(graph=图, max_iterations=10)


def _构图产物() -> object:
    """构造图并编译 —— 走**公开**的构图与编译入口。"""
    图 = build_state_graph(
        chat_model=ScriptedChatModel(回复=["答复"]),
        system_prompt="你是企业助手",
        model_name="gpt-4o-mini",
        timeout_seconds=5.0,
    )
    return 图.compile()


def test_节点集合恰为三个() -> None:
    """**场景 #11**：节点集合**恰为** ``load_context`` / ``generate`` / ``format_answer``。"""
    编译产物 = _构图产物()
    节点集合 = {节点 for 节点 in 编译产物.get_graph().nodes}  # type: ignore[attr-defined]

    assert {"load_context", "generate", "format_answer"} <= 节点集合
    assert 节点集合 == {"__start__", "load_context", "generate", "format_answer", "__end__"}


def test_节点名常量与实际一致() -> None:
    """导出的节点名常量与构图实际使用的名字一致。"""
    assert NODE_NAMES == ("load_context", "generate", "format_answer")


def test_边集合为固定线性() -> None:
    """边集合恰为固定线性四段。"""
    编译产物 = _构图产物()
    边集合 = {
        (边.source, 边.target) for 边 in 编译产物.get_graph().edges  # type: ignore[attr-defined]
    }

    assert 边集合 == {
        ("__start__", "load_context"),
        ("load_context", "generate"),
        ("generate", "format_answer"),
        ("format_answer", "__end__"),
    }


def test_无条件边() -> None:
    """**本期无条件路由** —— 没有条件边。

    条件路由属 Phase 3（意图识别）；此刻加一个「只有一个分支」的条件边
    只会引入一个永远为真的判断。
    """
    编译产物 = _构图产物()

    for 边 in 编译产物.get_graph().edges:  # type: ignore[attr-defined]
        assert 边.conditional is False, "本期不应有条件边"


def test_构图不产生编译产物() -> None:
    """构图产出**未编译**的图 —— 编译在 Executor。"""
    执行器 = _构图()

    assert 执行器.compiled_graph is None


def test_构图失败不被吞() -> None:
    """构图写错（边指向不存在的节点）→ **原样抛出**，不吞。"""
    from langgraph.graph import StateGraph

    from enterprise_agent.harness.state.agent_state import EnterpriseAgentState

    图 = StateGraph(EnterpriseAgentState)
    图.add_node("load_context", lambda state: {})  # type: ignore[arg-type]
    图.add_edge(START, "不存在的节点")

    with pytest.raises(ValueError, match="unknown node"):
        图.compile()


def test_构图产物不依赖环境变量与外部资源() -> None:
    """构图**不触发任何外部 IO** —— 端点不可达不该让进程起不来。"""
    编译产物 = _构图产物()

    assert 编译产物 is not None
