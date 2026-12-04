"""固定图的**契约测试**（Phase 1.0 · EA-1000-T09）。

覆盖规格 §14.2 的场景 #12 / #13 / #14 / #16 —— 这些是「本项目的图」的性质，
与 T02 的**框架**基线测试互补（不重复测同一件事）。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from enterprise_agent.harness.graph.builder import build_state_graph
from enterprise_agent.harness.graph.errors import AgentMaxIterationsExceededError
from enterprise_agent.harness.graph.executor import LangGraphExecutor
from enterprise_agent.harness.state.agent_state import EnterpriseAgentState
from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.execution_context import ExecutionContext

from .._support.fakes import ScriptedChatModel

pytestmark = [pytest.mark.unit, pytest.mark.contract]


def _上下文(请求标识: str = "req-1") -> ExecutionContext:
    """构造一个执行上下文。"""
    return ExecutionContext(tenant_id="t-1", user_id="u-1", request_id=请求标识)


def _初始状态(查询: str = "问题") -> EnterpriseAgentState:
    """构造初始状态。"""
    return {
        "tenant_id": "t-1",
        "user_id": "u-1",
        "roles": ["admin"],
        "query": 查询,
        "messages": [],
        "final_answer": "",
    }


def _执行器(模型: ScriptedChatModel, *, 最大迭代: int = 10) -> LangGraphExecutor:
    """构造执行器。"""
    图 = build_state_graph(
        chat_model=模型,
        system_prompt="你是企业助手",
        model_name="gpt-4o-mini",
        timeout_seconds=5.0,
    )
    return LangGraphExecutor(graph=图, max_iterations=最大迭代)


# --------------------------------------------------------------------------------------
# 场景 #12：一次完整执行
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_一次执行产出非空答复() -> None:
    """**场景 #12**：一次完整执行产出**非空** ``final_answer``，消息内容正确。"""
    模型 = ScriptedChatModel(回复=["答复内容"])
    执行器 = _执行器(模型)

    状态 = await 执行器.invoke(
        _初始状态(),
        context=_上下文(),
        config={"recursion_limit": 10},
    )

    assert 状态["final_answer"] == "答复内容"
    assert len(状态["messages"]) == 3
    assert 状态["messages"][-1].content == "答复内容"


@pytest.mark.asyncio
async def test_消息顺序为system_user_assistant() -> None:
    """消息顺序正确 —— system / user / assistant。"""
    模型 = ScriptedChatModel(回复=["答复内容"])
    执行器 = _执行器(模型)

    状态 = await 执行器.invoke(
        _初始状态("问题内容"),
        context=_上下文(),
        config={},
    )

    assert [type(项).__name__ for 项 in 状态["messages"]] == [
        "SystemMessage",
        "HumanMessage",
        "AIMessage",
    ]
    assert 状态["messages"][1].content == "问题内容"


# --------------------------------------------------------------------------------------
# 场景 #13：并发隔离
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_五路并发互不干扰() -> None:
    """**场景 #13**：同一编译产物 **5 路并发** → 各请求的 context 与 state 互不干扰。"""

    class _回显模型:
        async def generate(self, **kwargs: Any) -> Any:
            消息 = kwargs["messages"]
            return _回复(消息[-1].content)

    def _回复(文本: str) -> Any:
        from enterprise_agent.integration.llm.contracts import ChatResponse

        return ChatResponse(content=f"答复：{文本}", model="m")

    图 = build_state_graph(
        chat_model=_回显模型(),
        system_prompt="你是企业助手",
        model_name="m",
        timeout_seconds=5.0,
    )
    # **只经公开面操作**（审计问题 #20）—— 用构造参数换图，不改私有属性。
    执行器 = LangGraphExecutor(graph=图, max_iterations=10)
    await 执行器.compile()

    async def _一次(序号: int) -> str:
        状态 = await 执行器.invoke(
            _初始状态(f"问题-{序号}"),
            context=_上下文(f"req-{序号}"),
            config={},
        )
        return str(状态["final_answer"])

    结果 = await asyncio.gather(*(_一次(序号) for 序号 in range(5)))

    assert 结果 == [f"答复：问题-{序号}" for 序号 in range(5)]


# --------------------------------------------------------------------------------------
# 场景 #14：无跨调用状态残留
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_第二次调用看不到第一次的消息() -> None:
    """**场景 #14**：第二次调用**看不到**第一次的 ``messages``（无 Checkpointer）。"""
    模型 = ScriptedChatModel(回复=["答复"])
    执行器 = _执行器(模型)

    第一次 = await 执行器.invoke(_初始状态("问题一"), context=_上下文(), config={})
    第二次 = await 执行器.invoke(_初始状态("问题二"), context=_上下文(), config={})

    assert len(第一次["messages"]) == 3
    assert len(第二次["messages"]) == 3, "第二次调用继承了第一次的消息"
    assert 第二次["messages"][1].content == "问题二"


@pytest.mark.asyncio
async def test_执行器不就地修改传入状态() -> None:
    """执行器**不就地修改**传入的状态 —— 每次传入全新容器。"""
    模型 = ScriptedChatModel(回复=["答复"])
    执行器 = _执行器(模型)
    状态 = _初始状态()

    await 执行器.invoke(状态, context=_上下文(), config={})

    assert 状态["messages"] == []
    assert 状态["final_answer"] == ""


# --------------------------------------------------------------------------------------
# 场景 #16：迭代超限
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_迭代超限翻译为项目异常() -> None:
    """**场景 #16**：迭代超限 → ``AGENT_MAX_ITERATIONS_EXCEEDED`` / ``VALIDATION_ERROR``。"""
    from langgraph.graph import START, StateGraph

    from enterprise_agent.harness.state.agent_state import EnterpriseAgentState

    async def _自环(state: EnterpriseAgentState) -> dict[str, Any]:
        return {"final_answer": "x"}

    图 = StateGraph(EnterpriseAgentState)
    图.add_node("a", _自环)
    图.add_node("b", _自环)
    图.add_edge(START, "a")
    图.add_edge("a", "b")
    图.add_edge("b", "a")
    执行器 = LangGraphExecutor(graph=图, max_iterations=3)

    with pytest.raises(AgentMaxIterationsExceededError) as 异常:
        await 执行器.invoke(_初始状态(), context=_上下文(), config={})

    assert 异常.value.code == "AGENT_MAX_ITERATIONS_EXCEEDED"
    assert 异常.value.category is ErrorCategory.VALIDATION_ERROR


@pytest.mark.asyncio
async def test_调用方给出的recursion_limit优先() -> None:
    """调用方在 ``config`` 里给出的 ``recursion_limit`` 生效。"""
    from langgraph.graph import START, StateGraph

    from enterprise_agent.harness.state.agent_state import EnterpriseAgentState

    async def _自环(state: EnterpriseAgentState) -> dict[str, Any]:
        return {"final_answer": "x"}

    图 = StateGraph(EnterpriseAgentState)
    图.add_node("a", _自环)
    图.add_node("b", _自环)
    图.add_edge(START, "a")
    图.add_edge("a", "b")
    图.add_edge("b", "a")
    执行器 = LangGraphExecutor(graph=图, max_iterations=100)

    with pytest.raises(AgentMaxIterationsExceededError):
        await 执行器.invoke(_初始状态(), context=_上下文(), config={"recursion_limit": 3})


# --------------------------------------------------------------------------------------
# 编译幂等与异常透出
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_编译幂等() -> None:
    """``compile()`` 重复调用返回**同一产物**。"""
    执行器 = _执行器(ScriptedChatModel(回复=["答复"]))

    第一次 = await 执行器.compile()
    第二次 = await 执行器.compile()

    assert 第一次 is 第二次


@pytest.mark.asyncio
async def test_节点异常经执行器原样透出() -> None:
    """节点异常经 Executor **不被包装**。"""

    class _自定义异常(Exception):
        pass

    class _炸裂模型:
        async def generate(self, **kwargs: Any) -> Any:
            raise _自定义异常("炸了")

    图 = build_state_graph(
        chat_model=_炸裂模型(),
        system_prompt="p",
        model_name="m",
        timeout_seconds=1.0,
    )
    执行器 = LangGraphExecutor(graph=图, max_iterations=10)

    with pytest.raises(_自定义异常, match="炸了"):
        await 执行器.invoke(_初始状态(), context=_上下文(), config={})


@pytest.mark.asyncio
async def test_上下文经上下文通道到达节点() -> None:
    """``context`` 走**关键字参数** —— 节点内能读到它。

    这条同时守住「``context`` 不能放进 ``config``」这条实测结论
    （规格 §13.8 D8#2）。
    """
    收到的: list[str] = []

    class _记录模型:
        async def generate(self, **kwargs: Any) -> Any:
            from enterprise_agent.integration.llm.contracts import ChatResponse

            运行时 = _读运行时()
            收到的.append(str(getattr(getattr(运行时, "context", None), "request_id", "")))
            return ChatResponse(content="答复", model="m")

    def _读运行时() -> Any:
        from langgraph.runtime import get_runtime

        try:
            return get_runtime()
        except RuntimeError:
            return None

    图 = build_state_graph(
        chat_model=_记录模型(),
        system_prompt="p",
        model_name="m",
        timeout_seconds=1.0,
    )
    执行器 = LangGraphExecutor(graph=图, max_iterations=10)

    await 执行器.invoke(_初始状态(), context=_上下文("req-77"), config={})

    assert 收到的 == ["req-77"]


# --------------------------------------------------------------------------------------
# 审计问题 #1：system prompt 的运行期覆盖
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_运行期提示词覆盖构图期默认值() -> None:
    """**审计问题 #1**：自定义 prompt **真的**出现在模型看到的 system 消息里。

    构图期给了 ``构图期默认值``，运行期经 ``configurable`` 通道下发
    ``运行期提示词`` —— **运行期优先**。
    """
    from enterprise_agent.harness.graph.contracts import SYSTEM_PROMPT_CONFIG_KEY

    收到的: list[list[str]] = []

    class _记录模型:
        async def generate(self, **kwargs: Any) -> Any:
            from enterprise_agent.integration.llm.contracts import ChatResponse

            收到的.append([str(项.content) for 项 in kwargs["messages"]])
            return ChatResponse(content="答复", model="m")

    图 = build_state_graph(
        chat_model=_记录模型(),
        system_prompt="构图期默认值",
        model_name="m",
        timeout_seconds=1.0,
    )
    执行器 = LangGraphExecutor(graph=图, max_iterations=10)

    await 执行器.invoke(
        _初始状态(),
        context=_上下文(),
        config={"configurable": {SYSTEM_PROMPT_CONFIG_KEY: "运行期提示词"}},
    )

    assert 收到的 == [["运行期提示词", "问题"]]


@pytest.mark.asyncio
async def test_未下发覆盖时沿用构图期默认值() -> None:
    """没有下发覆盖值时，节点沿用**构图期默认值**。"""
    收到的: list[list[str]] = []

    class _记录模型:
        async def generate(self, **kwargs: Any) -> Any:
            from enterprise_agent.integration.llm.contracts import ChatResponse

            收到的.append([str(项.content) for 项 in kwargs["messages"]])
            return ChatResponse(content="答复", model="m")

    图 = build_state_graph(
        chat_model=_记录模型(),
        system_prompt="构图期默认值",
        model_name="m",
        timeout_seconds=1.0,
    )
    执行器 = LangGraphExecutor(graph=图, max_iterations=10)

    await 执行器.invoke(_初始状态(), context=_上下文(), config={})

    assert 收到的 == [["构图期默认值", "问题"]]


# --------------------------------------------------------------------------------------
# 审计问题 #5：状态容器的隔离（浅拷贝不够）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_执行器不共享调用方的列表容器() -> None:
    """**审计问题 #5**：执行器**不共享**调用方的列表容器。

    浅拷贝只换掉映射本身；列表仍与调用方共享 —— 调用方事后改动列表，
    图就会看到改过的内容。
    """
    原始消息: list[Any] = []
    收到的: list[list[Any]] = []

    class _记录模型:
        async def generate(self, **kwargs: Any) -> Any:
            from enterprise_agent.integration.llm.contracts import ChatResponse

            收到的.append(list(kwargs["messages"]))
            return ChatResponse(content="答复", model="m")

    图 = build_state_graph(
        chat_model=_记录模型(),
        system_prompt="p",
        model_name="m",
        timeout_seconds=1.0,
    )
    执行器 = LangGraphExecutor(graph=图, max_iterations=10)

    状态 = _初始状态()
    状态["messages"] = 原始消息

    await 执行器.invoke(状态, context=_上下文(), config={})

    # 调用方的列表**没有被图写入**任何消息 —— 图用的是它自己的副本。
    assert 原始消息 == []
    # 模型确实收到了图装配出的两条消息（system + user）。
    assert len(收到的[0]) == 2
