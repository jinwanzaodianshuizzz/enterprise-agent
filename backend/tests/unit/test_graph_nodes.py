"""图节点的单元测试（Phase 1.0 · EA-1000-T08）。

逐节点测**纯函数式行为**：消息装配、assistant 消息追加、答复规整。
"""

from __future__ import annotations

import inspect

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from enterprise_agent.harness.graph.nodes import (
    build_format_answer,
    build_generate,
    build_load_context,
)
from enterprise_agent.harness.prompts import DEFAULT_FALLBACK_ANSWER
from enterprise_agent.harness.state.agent_state import EnterpriseAgentState

from .._support.fakes import ScriptedChatModel

pytestmark = pytest.mark.unit


def _初始状态(**覆盖: object) -> EnterpriseAgentState:
    """构造一份初始状态。"""
    基础: dict[str, object] = {
        "tenant_id": "t-1",
        "user_id": "u-1",
        "roles": ["admin"],
        "query": "公司的年假政策是什么？",
        "messages": [],
        "final_answer": "",
    }
    基础.update(覆盖)
    return 基础  # type: ignore[return-value]


# --------------------------------------------------------------------------------------
# 节点纪律
# --------------------------------------------------------------------------------------


def test_三个节点全部是异步函数() -> None:
    """**节点必须是 ``async def``**（规格 §7.2 / §13.8 D8#1）。"""
    假模型 = ScriptedChatModel(回复=["答复"])
    节点们 = [
        build_load_context(system_prompt="你是助手"),
        build_generate(chat_model=假模型, model_name="m", timeout_seconds=5.0),
        build_format_answer(),
    ]

    for 节点 in 节点们:
        名字 = str(getattr(节点, "__name__", ""))
        assert inspect.iscoroutinefunction(节点), f"{名字} 必须是 async def"


def test_节点名恰为三个() -> None:
    """节点名**恰为** ``load_context`` / ``generate`` / ``format_answer``。"""
    假模型 = ScriptedChatModel(回复=["答复"])

    def _名字(节点: object) -> str:
        return str(getattr(节点, "__name__", ""))

    assert _名字(build_load_context(system_prompt="p")) == "load_context"
    assert (
        _名字(build_generate(chat_model=假模型, model_name="m", timeout_seconds=5.0))
        == "generate"
    )
    assert _名字(build_format_answer()) == "format_answer"


# --------------------------------------------------------------------------------------
# load_context
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_load_context装配system与user消息() -> None:
    """消息装配正确 —— 首条 system、次条 user。"""
    节点 = build_load_context(system_prompt="你是企业助手")

    结果 = await 节点(_初始状态())

    消息 = 结果["messages"]
    assert isinstance(消息[0], SystemMessage)
    assert 消息[0].content == "你是企业助手"
    assert isinstance(消息[1], HumanMessage)
    assert 消息[1].content == "公司的年假政策是什么？"


@pytest.mark.asyncio
async def test_load_context消息不含身份标识() -> None:
    """**模型消息不含** tenant / user / roles（规格 §9.4、用户故事 40）。"""
    节点 = build_load_context(system_prompt="你是企业助手")

    结果 = await 节点(_初始状态(tenant_id="租户机密", user_id="用户机密"))

    文本 = " ".join(str(项.content) for 项 in 结果["messages"])
    assert "租户机密" not in 文本
    assert "用户机密" not in 文本
    assert "admin" not in 文本


@pytest.mark.asyncio
async def test_load_context写入身份字段() -> None:
    """身份字段被写入（且只写一次）。"""
    节点 = build_load_context(system_prompt="p")

    结果 = await 节点(_初始状态())

    assert 结果["tenant_id"] == "t-1"
    assert 结果["user_id"] == "u-1"
    assert 结果["roles"] == ["admin"]
    assert 结果["query"] == "公司的年假政策是什么？"


@pytest.mark.asyncio
async def test_load_context不就地修改传入状态() -> None:
    """**节点不就地修改**传入的 state。"""
    节点 = build_load_context(system_prompt="p")
    状态 = _初始状态()
    原始消息 = 状态["messages"]

    await 节点(状态)

    assert 状态["messages"] is 原始消息
    assert 状态["messages"] == []
    assert 状态["final_answer"] == ""


# --------------------------------------------------------------------------------------
# generate
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generate追加assistant消息并写答复() -> None:
    """assistant 消息被追加；``final_answer`` 被写入。"""
    假模型 = ScriptedChatModel(回复=["答复内容"])
    节点 = build_generate(chat_model=假模型, model_name="gpt-4o-mini", timeout_seconds=5.0)

    状态 = _初始状态(messages=[HumanMessage("问题")])

    结果 = await 节点(状态)

    消息 = 结果["messages"]
    assert len(消息) == 1
    assert isinstance(消息[0], AIMessage)
    assert 消息[0].content == "答复内容"
    assert 结果["final_answer"] == "答复内容"


@pytest.mark.asyncio
async def test_generate把模型名与超时传给模型() -> None:
    """模型名与单次超时**由构造期注入**（规格 §五已确认裁决 #2）。"""
    假模型 = ScriptedChatModel(回复=["答复"])
    节点 = build_generate(chat_model=假模型, model_name="gpt-4o-mini", timeout_seconds=7.5)

    await 节点(_初始状态(messages=[HumanMessage("问题")]))

    assert 假模型.收到的模型名 == ["gpt-4o-mini"]
    assert 假模型.收到的超时 == [7.5]


@pytest.mark.asyncio
async def test_generate失败时异常原样透出() -> None:
    """**场景 #15**：节点抛出的异常**原样透出** —— 不包装、不吞掉。"""

    class _自定义异常(Exception):
        pass

    class _炸裂模型:
        async def generate(self, **kwargs: object) -> object:
            raise _自定义异常("炸了")

    节点 = build_generate(chat_model=_炸裂模型(), model_name="m", timeout_seconds=1.0)  # type: ignore[arg-type]

    with pytest.raises(_自定义异常, match="炸了"):
        await 节点(_初始状态(messages=[HumanMessage("问题")]))


@pytest.mark.asyncio
async def test_generate不就地修改传入状态() -> None:
    """节点不就地修改传入的 state。"""
    假模型 = ScriptedChatModel(回复=["答复"])
    节点 = build_generate(chat_model=假模型, model_name="m", timeout_seconds=1.0)
    状态 = _初始状态(messages=[HumanMessage("问题")])

    await 节点(状态)

    assert 状态["messages"] == [HumanMessage("问题")]
    assert 状态["final_answer"] == ""


# --------------------------------------------------------------------------------------
# format_answer
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_format_answer去空白() -> None:
    """答复去空白。"""
    节点 = build_format_answer()

    结果 = await 节点(_初始状态(final_answer="  答复内容  "))

    assert 结果["final_answer"] == "答复内容"


@pytest.mark.asyncio
async def test_format_answer空值走兜底() -> None:
    """空值 → 兜底文案，**非空**。"""
    节点 = build_format_answer()

    结果 = await 节点(_初始状态(final_answer="   "))

    assert 结果["final_answer"] == DEFAULT_FALLBACK_ANSWER
    assert 结果["final_answer"].strip() != ""


@pytest.mark.asyncio
async def test_format_answer缺字段走兜底() -> None:
    """``final_answer`` 缺失 → 兜底文案。"""
    节点 = build_format_answer()
    状态: EnterpriseAgentState = {
        "tenant_id": "t-1",
        "user_id": "u-1",
        "roles": [],
        "query": "q",
        "messages": [],
    }  # type: ignore[typeddict-item]

    结果 = await 节点(状态)

    assert 结果["final_answer"] == DEFAULT_FALLBACK_ANSWER


@pytest.mark.asyncio
async def test_format_answer输出恒非空() -> None:
    """**输出恒为非空字符串** —— 任何输入都不会产出空串。"""
    节点 = build_format_answer()

    for 输入 in ("", "   ", "\n\t"):
        结果 = await 节点(_初始状态(final_answer=输入))
        assert isinstance(结果["final_answer"], str)
        assert 结果["final_answer"].strip() != ""


# --------------------------------------------------------------------------------------
# generate 的事件产生（Phase 2.0c · 切片 C · EA-2C0-T03）
# --------------------------------------------------------------------------------------


class _假事件出口:
    """假的 ``EventPort`` —— 记录发布调用；可配置为「发布失败」。"""

    def __init__(self, *, 失败: bool = False) -> None:
        self.失败 = 失败
        self.调用: list[dict[str, object]] = []

    async def publish(
        self,
        task_id: str,
        event_type: str,
        payload: dict[str, object] | None,
        run_id: str | None = None,
    ) -> None:
        """记录一次发布；配置为失败时抛错。"""
        self.调用.append(
            {"task_id": task_id, "event_type": event_type, "payload": payload, "run_id": run_id}
        )
        if self.失败:
            raise RuntimeError("事件表炸了")


async def _跑一次图(*, 事件出口: object | None) -> None:
    """跑一次固定图（**在图执行中** —— 节点才读得到 runtime context）。"""
    from enterprise_agent.harness.graph.builder import build_state_graph
    from enterprise_agent.harness.graph.executor import LangGraphExecutor
    from enterprise_agent.shared.execution_context import ExecutionContext

    假模型 = ScriptedChatModel(回复=["答复"])
    图 = build_state_graph(
        chat_model=假模型,
        system_prompt="你是助手",
        model_name="gpt-4o-mini",
        timeout_seconds=5.0,
        event_port=事件出口,  # type: ignore[arg-type]
    )
    执行器 = LangGraphExecutor(graph=图, max_iterations=10)
    await 执行器.invoke(
        _初始状态(messages=[]),
        context=ExecutionContext(
            tenant_id="t-1",
            user_id="u-1",
            session_id="s-1",
            task_id="task-1",
            run_id="run-1",
        ),
        config={"configurable": {}},
    )


@pytest.mark.asyncio
async def test_generate在模型调用前后各发一条事件() -> None:
    """模型调用**前后**各发一条事件，顺序正确（验收 A12）。

    **载荷只有元信息** —— 没有模型内部思维链（基线 §11.1）。
    """
    事件出口 = _假事件出口()

    await _跑一次图(事件出口=事件出口)

    assert [调用["event_type"] for 调用 in 事件出口.调用] == [
        "LLM_STARTED",
        "LLM_COMPLETED",
    ]
    开始 = 事件出口.调用[0]
    assert 开始["task_id"] == "task-1"
    assert 开始["run_id"] == "run-1"
    assert 开始["payload"] == {"model": "gpt-4o-mini"}


@pytest.mark.asyncio
async def test_发布事件失败时节点仍正常返回() -> None:
    """``publish`` 抛异常 → **节点仍正常返回**（验收 A3 / 规格 D1）。

    **事件是观测数据** —— 它发布失败不该让整个执行失败。
    """
    事件出口 = _假事件出口(失败=True)

    await _跑一次图(事件出口=事件出口)

    assert len(事件出口.调用) == 2, "两条事件都应尝试过发布"


@pytest.mark.asyncio
async def test_没有事件出口时节点行为不变() -> None:
    """``event_port=None`` → 节点行为与接入事件之前**完全一致**（验收 T03 4.3）。"""
    await _跑一次图(事件出口=None)
