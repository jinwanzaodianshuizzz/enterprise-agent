"""Agent State 契约的单元测试（Phase 1.0 · EA-1000-T05）。

核心断言是**验收 A5**：State 的字段集**精确**等于规格 §8.1 ——
多一个少一个都失败。
"""

from __future__ import annotations

import typing
from typing import Any, cast

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph.message import add_messages

from enterprise_agent.harness.state import agent_state as agent_state模块
from enterprise_agent.harness.state.agent_state import EnterpriseAgentState

pytestmark = pytest.mark.unit


def _累积(初始: list[BaseMessage], 新增: list[BaseMessage]) -> list[BaseMessage]:
    """调用 ``add_messages`` reducer —— 绕开它宽松的联合类型签名。

    ``add_messages`` 的参数类型是「消息或消息的多种形态」的**联合**，
    而 ``list`` 是**不变**的 —— ``list[BaseMessage]`` 传不进去。
    这里用 ``cast`` 把噪音挡在类型层之外。
    """
    return cast(list[BaseMessage], add_messages(cast(Any, 初始), cast(Any, 新增)))


def test_字段集精确等于规格所列() -> None:
    """**验收 A5**：字段集**恰为**六个，多一个少一个都失败。"""
    assert set(EnterpriseAgentState.__annotations__) == {
        "tenant_id",
        "user_id",
        "roles",
        "query",
        "messages",
        "final_answer",
    }


def test_字段数恰为六() -> None:
    """数量断言 —— 与字段集断言互为双保险。"""
    assert len(EnterpriseAgentState.__annotations__) == 6


def test_全部字段必填() -> None:
    """``TypedDict`` 默认全 required —— 少传字段在编译期即暴露。"""
    assert EnterpriseAgentState.__required_keys__ == frozenset(
        EnterpriseAgentState.__annotations__
    )
    assert EnterpriseAgentState.__optional_keys__ == frozenset()


def test_类型提示可解析() -> None:
    """``Annotated`` 包装能被 ``get_type_hints`` 正确解析（不被当作普通注解）。"""
    提示 = typing.get_type_hints(EnterpriseAgentState, include_extras=True)

    assert 提示["tenant_id"] is str
    assert 提示["user_id"] is str
    assert 提示["roles"] == list[str]
    assert 提示["query"] is str
    assert 提示["final_answer"] is str


def test_消息字段使用add_messages_reducer() -> None:
    """``messages`` 的 reducer 是 ``add_messages`` —— 节点只管追加。"""
    提示 = typing.get_type_hints(EnterpriseAgentState, include_extras=True)
    元数据 = getattr(提示["messages"], "__metadata__", ())

    assert any(项 is add_messages for 项 in 元数据)


def test_reducer累积行为正确() -> None:
    """两次追加 → 长度正确、顺序正确、不重复不丢失。"""
    第一批 = _累积([], [HumanMessage("a")])
    第二批 = _累积(第一批, [AIMessage("b")])

    assert len(第一批) == 1
    assert len(第二批) == 2
    assert [str(项.content) for 项 in 第二批] == ["a", "b"]


@pytest.mark.parametrize(
    "禁止字段",
    [
        "session_id",
        "task_id",
        "run_id",
        "thread_id",
        "error",
        "iteration_count",
        "conversation_summary",
        "intent",
        "intent_confidence",
        "retrieved_documents",
        "retrieval_metadata",
        "tool_calls",
        "tool_results",
        "approval_status",
        "approval_request_id",
    ],
)
def test_故意不放的字段确不存在(禁止字段: str) -> None:
    """**故意不放**的字段一律不出现（规格 §8.2）。"""
    assert 禁止字段 not in EnterpriseAgentState.__annotations__


def test_不承载ORM与会话类型() -> None:
    """身份字段用 ``str`` / ``list[str]`` —— 不传 ORM 实体 / DB Session。"""
    提示 = typing.get_type_hints(EnterpriseAgentState, include_extras=True)
    文本 = " ".join(str(值) for 值 in 提示.values())

    for 禁止 in ("ORM", "AsyncSession", "DeclarativeBase"):
        assert 禁止 not in 文本


def test_文档写明谁能写() -> None:
    """模块 docstring 必须写明「谁能写」（规格 §8.2）。"""
    模块文档 = agent_state模块.__doc__ or ""

    assert "谁能写" in 模块文档
    assert "load_context" in 模块文档
    assert "generate" in 模块文档
    assert "format_answer" in 模块文档
    assert "只读" in 模块文档


def test_文档写明故意不放的字段与补齐时机() -> None:
    """模块 docstring 必须列出「故意不放」的字段及补齐时机（规格 §8.2）。"""
    模块文档 = agent_state模块.__doc__ or ""

    for 字段 in (
        "session_id",
        "task_id",
        "run_id",
        "thread_id",
        "conversation_summary",
        "intent",
        "intent_confidence",
        "retrieved_documents",
        "retrieval_metadata",
        "tool_calls",
        "tool_results",
        "approval_status",
        "approval_request_id",
        "iteration_count",
        "error",
    ):
        assert 字段 in 模块文档, f"文档未提及故意不放的字段 {字段}"

    for 阶段 in ("Phase 2", "Phase 3", "Phase 4", "Phase 5"):
        assert 阶段 in 模块文档, f"文档未写明补齐阶段 {阶段}"


def test_文档写明节点不得原地修改状态() -> None:
    """模块 docstring 必须写明「节点不得原地修改传入的 state」（规格 §8.3）。"""
    模块文档 = agent_state模块.__doc__ or ""

    assert "原地修改" in 模块文档


def test_未创建规格点名的空目录() -> None:
    """规格 §15.3：``harness/context`` 等空目录**不得**被创建。

    **目录不存在就是「未实现」的诚实表达** —— 空目录会让后来人以为
    「这里已经有东西了，只是还没填」。
    """
    import pathlib

    import enterprise_agent.harness as harness包

    根 = pathlib.Path(harness包.__file__).parent
    for 目录 in ("context", "middleware", "knowledge", "approval"):
        assert not (根 / 目录).exists(), f"harness/{目录}/ 不应被创建"
