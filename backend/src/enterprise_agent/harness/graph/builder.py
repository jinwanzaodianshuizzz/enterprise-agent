"""图构建 —— 定义节点与边，产出**未编译**的图。

（Phase 1.0 · EA-1000-T09 · 规格 §7.1）

图形状（**固定线性、无条件边**）::

    START ──▶ load_context ──▶ generate ──▶ format_answer ──▶ END

**节点与边集中在本模块** —— 规格 §15.3 明确「图的节点与边在 ``builder.py``
里集中定义，插入点唯一」。将来加条件路由（意图识别，Phase 3）时，
插入点只有这一处。

**本阶段刻意没有条件边**：意图识别属 Phase 3，此刻加一个「只有一个分支」
的条件边只会引入一个永远为真的判断。

**编译不在本模块** —— 编译在 :mod:`.executor`（规格 §5.1 的职责切分：
构图产出未编译图，Executor 负责编译与执行）。
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from enterprise_agent.harness.graph.nodes import (
    build_format_answer,
    build_generate,
    build_load_context,
)
from enterprise_agent.harness.state.agent_state import EnterpriseAgentState
from enterprise_agent.integration.llm.contracts import ChatModel

#: 图的**节点名** —— 恰为三个，顺序即执行顺序。
NODE_NAMES: tuple[str, str, str] = ("load_context", "generate", "format_answer")


def build_state_graph(
    *,
    chat_model: ChatModel,
    system_prompt: str,
    model_name: str,
    timeout_seconds: float,
) -> StateGraph[EnterpriseAgentState, None, EnterpriseAgentState, EnterpriseAgentState]:
    """构造**未编译**的固定图。

    :param chat_model: 模型调用实现。
    :param system_prompt: 系统提示词。
    :param model_name: 模型标识（构造期注入节点）。
    :param timeout_seconds: 单次模型调用超时（构造期注入节点）。
    :return: 未编译的图 —— 编译在 :mod:`.executor`。
    """
    graph: StateGraph[
        EnterpriseAgentState, None, EnterpriseAgentState, EnterpriseAgentState
    ] = StateGraph(EnterpriseAgentState)

    graph.add_node("load_context", build_load_context(system_prompt=system_prompt))
    graph.add_node(
        "generate",
        build_generate(
            chat_model=chat_model,
            model_name=model_name,
            timeout_seconds=timeout_seconds,
        ),
    )
    graph.add_node("format_answer", build_format_answer())

    graph.add_edge(START, "load_context")
    graph.add_edge("load_context", "generate")
    graph.add_edge("generate", "format_answer")
    graph.add_edge("format_answer", END)

    return graph


__all__ = ["NODE_NAMES", "build_state_graph"]
