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
from enterprise_agent.runtime.ports.event_port import EventPort

#: 图的**节点名** —— 恰为三个，顺序即执行顺序。
NODE_NAMES: tuple[str, str, str] = ("load_context", "generate", "format_answer")

#: 本图完成一次执行所需的**最小** ``recursion_limit``。
#:
#: **为什么是节点数 + 1**：LangGraph 的 ``recursion_limit`` 计的是
#: **super-step 数** —— 三个节点各占一个 super-step，加上收尾的那一步，
#: 最少需要 4（实测：配 1 / 2 / 3 全部立刻 ``GraphRecursionError``）。
#:
#: **它是「配错即失败」的下界** —— 配置低于此值时，**每个请求**都会
#: 立刻触发迭代超限（而不是只影响复杂请求）。
MIN_RECURSION_LIMIT = len(NODE_NAMES) + 1


def build_state_graph(
    *,
    chat_model: ChatModel,
    system_prompt: str,
    model_name: str,
    timeout_seconds: float,
    event_port: EventPort | None = None,
) -> StateGraph[EnterpriseAgentState, None, EnterpriseAgentState, EnterpriseAgentState]:
    """构造**未编译**的固定图。

    :param chat_model: 模型调用实现。
    :param system_prompt: 系统提示词 —— **构图期默认值**。
        运行期由 Agent Engine 经 ``configurable`` 通道下发覆盖值
        （见 :data:`~enterprise_agent.harness.graph.contracts.SYSTEM_PROMPT_CONFIG_KEY`）。
    :param model_name: 模型标识（构造期注入节点）。
    :param timeout_seconds: 单次模型调用超时（构造期注入节点）。
    :param event_port: 事件发布出口 —— **透传给 ``generate`` 节点**，
        由节点在模型调用前后发出 ``LLM_STARTED`` / ``LLM_COMPLETED``
        （Phase 2.0c · 切片 C · ADR-0042 D4）。**可空**：为空时节点
        行为与接入事件之前完全一致。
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
            event_port=event_port,
        ),
    )
    graph.add_node("format_answer", build_format_answer())

    graph.add_edge(START, "load_context")
    graph.add_edge("load_context", "generate")
    graph.add_edge("generate", "format_answer")
    graph.add_edge("format_answer", END)

    return graph


__all__ = ["NODE_NAMES", "build_state_graph"]
