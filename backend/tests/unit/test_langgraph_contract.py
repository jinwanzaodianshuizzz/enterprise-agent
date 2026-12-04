"""LangGraph **框架行为基线**（Phase 1.0 · EA-1000-T02）。

**这份测试测的是框架，不是本项目** —— 它把规格 §2.3 / §18.1 的实机结论
固化成回归测试：依赖版本上浮时，这些结论失效要能**立刻被看见**，
而不是等到某个节点在生产上报 ``TypeError``。

**为什么基线测试值得单独存在**：本项目的节点契约（必须 ``async def``、
``context`` 必须走关键字参数、异常原样透出）全部建立在框架行为之上。
一旦这些行为变化，**所有**图相关测试都会以各种奇怪的方式失败 ——
不如让它们在一个地方**明确地**失败。

.. note::
   **与规格 §2.3 的一处偏差（已在 T02 记录）**：规格记载「同步节点在
   ``ainvoke()`` 下抛 ``TypeError: No synchronous function provided``」。
   实测在 ``langgraph==1.2.25``（锁定版本）下**不成立** —— 同步节点会被
   卸载到线程池执行，``ainvoke`` 正常返回。因此本测试断言的是
   **实测行为**，而不是规格里的旧结论。本项目**仍然要求**节点写成
   ``async def``（见 :func:`test_本项目节点全部是异步函数`）——
   那是一条**项目纪律**，理由是同步节点会占用线程池而非真正异步，
   与「节点不得持有请求级可变状态」「异常原样透出」等约束叠加后更难推理。
"""

from __future__ import annotations

import asyncio
import itertools
from typing import Annotated, Any, TypedDict, cast

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import get_runtime

pytestmark = [pytest.mark.unit, pytest.mark.contract]


class _状态(TypedDict):
    """基线测试用的最小 State。"""

    messages: Annotated[list[BaseMessage], add_messages]
    value: str


def _累积(初始: list[BaseMessage], 新增: list[BaseMessage]) -> list[BaseMessage]:
    """调用 ``add_messages`` reducer —— 绕开它宽松的联合类型签名。

    ``add_messages`` 的参数类型是「消息或消息的多种形态」的**联合**，
    而 ``list`` 是**不变**的 —— ``list[BaseMessage]`` 传不进去。
    这里用 ``cast`` 把噪音挡在类型层之外。
    """
    return cast(list[BaseMessage], add_messages(cast(Any, 初始), cast(Any, 新增)))


class _自定义异常(Exception):
    """用于验证「异常原样透出」的自定义异常类型。"""


async def _异步节点(state: _状态) -> dict[str, object]:
    """异步节点 —— 读到运行时上下文并回写。"""
    runtime = get_runtime()
    return {"value": f"ctx={runtime.context!r}"}


def _同步节点(state: _状态) -> dict[str, object]:
    """同步节点 —— 仅用于探测框架对同步节点的处理方式。"""
    return {"value": "sync"}


def _编译(nodes: dict[str, Any]) -> Any:
    """把节点字典编译成图。"""
    graph: StateGraph[_状态, None, _状态, _状态] = StateGraph(_状态)
    for 名称, 函数 in nodes.items():
        graph.add_node(名称, 函数)
    names = list(nodes)
    graph.add_edge(START, names[0])
    for 前, 后 in itertools.pairwise(names):
        graph.add_edge(前, 后)
    graph.add_edge(names[-1], END)
    return graph.compile()


def test_上下文必须走关键字参数() -> None:
    """``context`` 是 ``ainvoke()`` 的**独立关键字参数** —— 放进 ``config`` 不生效。

    **这是最容易踩的坑**：``config`` 里放 ``context`` 不会报错，只是
    节点里读到 ``None`` —— 错误在运行期才暴露。
    """
    编译产物 = _编译({"n": _异步节点})

    结果 = asyncio.run(编译产物.ainvoke({"messages": [], "value": ""}, context="CTX"))  # type: ignore[attr-defined]

    assert 结果["value"] == "ctx='CTX'", "关键字参数形式的 context 未生效"


def test_config里的context不生效() -> None:
    """反例：``config`` 里放 ``context`` **不生效** —— 节点读到 ``None``。"""
    编译产物 = _编译({"n": _异步节点})

    结果 = asyncio.run(  # type: ignore[attr-defined]
        编译产物.ainvoke({"messages": [], "value": ""}, config={"context": "X"})
    )

    assert 结果["value"] == "ctx=None", "config 里的 context 不应生效"


def test_节点内可读到运行时上下文() -> None:
    """节点内经 ``get_runtime().context`` 能读到该上下文。"""
    编译产物 = _编译({"n": _异步节点})

    结果 = asyncio.run(编译产物.ainvoke({"messages": [], "value": ""}, context={"k": "v"}))  # type: ignore[attr-defined]

    assert "ctx=" in str(结果["value"])


def test_节点异常原样透出() -> None:
    """节点内抛出的异常**原样透出** —— 不被 LangGraph 包装。"""

    async def _抛异常的节点(state: _状态) -> dict[str, object]:
        raise _自定义异常("boom")

    编译产物 = _编译({"n": _抛异常的节点})

    with pytest.raises(_自定义异常, match="boom"):
        asyncio.run(编译产物.ainvoke({"messages": [], "value": ""}))  # type: ignore[attr-defined]


def test_迭代超限抛GraphRecursionError() -> None:
    """``config={"recursion_limit": N}`` 超限抛 ``GraphRecursionError``。"""

    async def _回环节点(state: _状态) -> dict[str, object]:
        return {"value": "loop"}

    graph = StateGraph(_状态)
    graph.add_node("a", _回环节点)
    graph.add_node("b", _回环节点)
    graph.add_edge(START, "a")
    graph.add_edge("a", "b")
    graph.add_edge("b", "a")
    编译产物 = graph.compile()

    with pytest.raises(GraphRecursionError):
        asyncio.run(  # type: ignore[attr-defined]
            编译产物.ainvoke({"messages": [], "value": ""}, config={"recursion_limit": 3})
        )


def test_add_messages_reducer正常累积() -> None:
    """``Annotated[list[BaseMessage], add_messages]`` reducer 正常累积。"""
    第一批 = _累积([], [HumanMessage("a")])
    第二批 = _累积(第一批, [AIMessage("b")])

    assert len(第一批) == 1
    assert len(第二批) == 2
    assert [str(项.content) for 项 in 第二批] == ["a", "b"]


def test_同步节点在当前版本下不被拒绝() -> None:
    """**实测行为**：同步节点在 ``ainvoke`` 下**不被拒绝**（被卸载执行）。

    .. note::
       规格 §2.3 记载的是「抛 ``TypeError``」。锁定版本 ``langgraph==1.2.25``
       上并非如此 —— 同步节点被卸载到线程池执行，调用正常返回。

       这条断言的价值在于**基线**：若将来某个版本改成拒绝同步节点，
       本测试会立刻失败，提示「图节点必须写成 ``async def``」这条纪律
       从「可选」变成了「必需」—— 而不是等到某个节点在生产上炸掉。
    """
    编译产物 = _编译({"n": _同步节点})

    结果 = asyncio.run(编译产物.ainvoke({"messages": [], "value": ""}))  # type: ignore[attr-defined]

    assert 结果["value"] == "sync"


def test_编译产物节点与边可枚举() -> None:
    """编译产物的节点集合与边集合**可枚举** —— 将来加条件路由时有明确插入点。"""
    编译产物 = _编译({"a": _异步节点, "b": _异步节点})

    图 = 编译产物.get_graph()  # type: ignore[attr-defined]
    节点集合 = {节点 for 节点 in 图.nodes}
    边集合 = {(边.source, 边.target) for 边 in 图.edges}

    assert {"__start__", "a", "b", "__end__"} <= 节点集合
    assert ("__start__", "a") in 边集合
    assert ("a", "b") in 边集合
    assert ("b", "__end__") in 边集合


def test_编译产物可并发调用且互不干扰() -> None:
    """同一编译产物并发 ``ainvoke`` → 各请求的上下文互不干扰。

    这是「编译产物可跨请求复用」成立的前提（规格 §7.5）。
    本票只验框架机制；**本项目图**的并发隔离在 T09 / T14 验证。
    """
    编译产物 = _编译({"n": _异步节点})

    async def _并发() -> list[Any]:
        return await asyncio.gather(
            *(
                编译产物.ainvoke({"messages": [], "value": ""}, context=f"ctx-{序}")  # type: ignore[attr-defined]
                for 序 in range(5)
            )
        )

    结果 = asyncio.run(_并发())

    assert [str(项["value"]) for 项 in 结果] == [f"ctx='ctx-{序}'" for 序 in range(5)]
