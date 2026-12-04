"""Agent State 契约（``EnterpriseAgentState``）。

（Phase 1.0 · EA-1000-T05 · 规格 §8.1~§8.4）

**State 是图内流转数据，不是外部 API 契约** —— 因此用 ``TypedDict``
（LangGraph 的原生 State 载体）而**不是** Pydantic 模型。外部 API 契约
在接入层有自己的模型（请求体 / 响应体），两者不要混同。

**为什么是 ``TypedDict`` 且全部字段必填**：必填性在编译期就暴露「少传了
字段」，而不是在某个节点里以 ``KeyError`` 的形式炸出来。

**消息累积用 reducer**：``Annotated[list[BaseMessage], add_messages]`` ——
节点只管**追加**，不手工维护列表（手工维护迟早出现重复 / 丢失）。

**身份字段用 ``str`` / ``list[str]``** —— 不传 ORM 对象、数据库 Session 或
完整用户实体（``CLAUDE.md`` §5.9）。

**「谁能写」**（规格 §8.2）—— 写权限是**单向**的：

======================  ==========================================================
字段                    谁能写
======================  ==========================================================
``tenant_id``          只有 ``load_context`` 写**一次**，之后**只读**
``user_id``            同上
``roles``              同上
``query``              只有 ``load_context`` 写
``messages``           三个节点都可**追加**（经 reducer）
``final_answer``       ``generate`` 写；``format_answer`` 规整
======================  ==========================================================

**「故意不放」的字段**（规格 §8.2）—— 基线 §3.3 的完整 State 里存在，
但本阶段**没有对应能力**，提前放就是空壳：

* ``session_id`` / ``task_id`` / ``run_id`` / ``thread_id`` —— **Phase 2**
  （需要 Session / Task / Run 持久化与 Checkpointer 才有意义）；
* ``conversation_summary`` —— **Phase 3**（上下文压缩）；
* ``intent`` / ``intent_confidence`` —— **Phase 3**（意图识别与条件路由）；
* ``retrieved_documents`` / ``retrieval_metadata`` —— **Phase 5**（RAG）；
* ``tool_calls`` / ``tool_results`` —— **Phase 4**（工具系统）；
* ``approval_status`` / ``approval_request_id`` —— **Phase 4**（审批）；
* ``iteration_count`` —— **不打算放**：本阶段图是固定线性三节点、无循环，
  迭代计数由 LangGraph 的 ``recursion_limit`` 在**框架层**管，
  State 里再存一份是冗余；
* ``error`` —— **不打算放**：执行失败用**异常**表达，不写进 State。
  一个「失败态」留在 State 里，会让「图执行成功但结果里有 error」成为可能，
  调用方必须到处检查 —— 那是错误处理该干的事，不是状态该干的事。

**节点不得原地修改传入的 state** —— 原地修改会绕过 reducer 语义，
破坏可复现性；节点只返回**自己更新的字段**。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AIMessage, BaseMessage
from langgraph.graph.message import add_messages

from enterprise_agent.integration.llm.contracts import TokenUsage


class EnterpriseAgentState(TypedDict):
    """固定单 Agent 的图内流转数据。

    **全部字段必填**（``TypedDict`` 默认全 required）——
    少传字段在编译期即暴露。

    **身份字段只读**：只有 ``load_context`` 节点写一次，之后任何节点
    都不得改写 —— LLM 不能修改可信身份（``CLAUDE.md`` §4 红线 6）。

    **模型消息里不含身份标识**：身份字段在 State 里，但 ``load_context``
    装配出的模型消息**不包含** ``tenant_id`` / ``user_id`` / ``roles``
    （规格 §9.4、用户故事 40）。
    """

    #: 租户标识 —— 服务端注入，只读。
    tenant_id: str
    #: 用户标识 —— 服务端注入，只读。
    user_id: str
    #: 角色集合 —— 服务端注入，只读。
    roles: list[str]
    #: 用户输入 —— 本阶段唯一的外部输入。
    query: str
    #: 模型对话历史 —— 经 ``add_messages`` reducer 累积。
    messages: Annotated[list[BaseMessage], add_messages]
    #: 唯一对外输出 —— 保证非空字符串。
    final_answer: str


@dataclass(frozen=True)
class RunMetadata:
    """一次执行的**元信息** —— 模型名、token 用量、停止原因。

    **为什么不是 State 字段**：State 的字段集**恰为六个**（验收 A5）——
    加一个 ``usage`` 字段就破坏了「State 只含当前阶段真正需要的字段」
    这条纪律。而 ``messages`` 本来就是「供调用方观测完整交互」的通道：
    assistant 消息携带本次调用的元信息，是**消息自身的属性**，
    不是图的状态。
    """

    #: 实际使用的模型标识；未取到时为 ``None``。
    model: str | None = None
    #: token 用量；上游未返回时为 ``None``。
    usage: TokenUsage | None = None
    #: 上游返回的停止原因；上游未返回时为 ``None``。
    finish_reason: str | None = None


def read_run_metadata(state: EnterpriseAgentState) -> RunMetadata:
    """从图返回的状态里读出本次执行的元信息。

    **只读 assistant 消息的 ``response_metadata``** —— 那是 ``generate``
    节点写入的元信息（见 :func:`~enterprise_agent.harness.graph.nodes._构建元数据`）。

    :param state: 图结束时的状态。
    :return: 元信息；**任何一项取不到就是 ``None``**，不抛异常 ——
        元信息是观测数据，不该让它的缺失把整次执行变成失败。
    """
    message = state.get("messages") or []
    for item in reversed(message):
        if not isinstance(item, AIMessage):
            continue
        metadata = item.response_metadata or {}
        usage = metadata.get("usage")
        return RunMetadata(
            model=_as_optional_str(metadata.get("model")),
            usage=_parse_usage(usage),
            finish_reason=_as_optional_str(metadata.get("finish_reason")),
        )
    return RunMetadata()


def _as_optional_str(value: Any) -> str | None:
    """取字符串值 —— 非字符串一律视为「没有」。"""
    return value if isinstance(value, str) else None


def _parse_usage(value: Any) -> TokenUsage | None:
    """解析 token 用量 —— 形状不对就是「没有」。"""
    if not isinstance(value, dict):
        return None
    try:
        return TokenUsage(
            input_tokens=int(value["input_tokens"]),
            output_tokens=int(value["output_tokens"]),
            total_tokens=int(value["total_tokens"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


__all__ = ["EnterpriseAgentState", "RunMetadata", "read_run_metadata"]
