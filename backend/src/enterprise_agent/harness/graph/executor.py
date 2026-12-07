"""LangGraph Executor —— 编译、执行、迭代上限、结果转换。

（Phase 1.0 · EA-1000-T09 · 规格 §5.1 / §7.3 / §7.4 / §7.5）

**Harness 层唯一持有图框架执行细节的模块** —— 节点、边、状态契约都在
别处，这里只做「编译产物 + 执行 + 上限 + 翻译」。

**编译产物可跨请求复用**（规格 §7.3）：

* LangGraph 的编译产物持有的是**图结构**，不是请求数据；
* 每次 ``ainvoke`` 的初始 state 与 ``context`` 都是独立的；
* **前提**：节点不得持有请求级可变状态（规格 §7.2）——
  这条纪律是「可复用」成立的前提，由节点单测与代码审查共同守住。

**Checkpointer 的接入是可选的**（Phase 2.0c · 切片 C · ADR-0042 D11）——
编译时**可以**传 ``checkpointer``；不传则图**不落任何持久状态**。
接入的前置条件由**组合层**保证：Worker 进程装配 Checkpointer，
API 进程不装配（API 不跑图）。**本执行器不感知 Checkpointer 的具体实现**
—— 它只接受一个 ``BaseCheckpointSaver``（``langgraph`` 自带的基类），
**不 import 任何 Checkpointer 的实现包**（架构守卫规则五）。

**编译产物不持有外部连接** → Checkpointer 的连接池由**基础设施层**的
资源持有并释放，本执行器只持有那个对象引用。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphRecursionError
from langgraph.graph import StateGraph

from enterprise_agent.harness.graph.contracts import CompiledGraph
from enterprise_agent.harness.graph.errors import AgentMaxIterationsExceededError
from enterprise_agent.harness.state.agent_state import EnterpriseAgentState
from enterprise_agent.shared.execution_context import ExecutionContext

logger = logging.getLogger(__name__)


class LangGraphExecutor:
    """``GraphRunner`` 协议的实现 —— 编译并执行固定图。"""

    def __init__(
        self,
        *,
        graph: StateGraph[EnterpriseAgentState, None, EnterpriseAgentState, EnterpriseAgentState],
        max_iterations: int,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
    ) -> None:
        """构造执行器。

        :param graph: **未编译**的图（由 :func:`..graph.builder.build_state_graph` 产出）。
        :param max_iterations: 默认迭代上限 —— 装配层从进程配置注入。
            调用方在 ``config`` 里显式给出 ``recursion_limit`` 时以调用方为准
            （本执行器**不是**安全边界，只是默认值）。
        :param checkpointer: Checkpointer；``None`` 表示**不落持久状态**
            （API 进程走的是这条路）。
        """
        self._graph = graph
        self._max_iterations = max_iterations
        self._checkpointer = checkpointer
        self._compiled: CompiledGraph | None = None

    @property
    def compiled_graph(self) -> CompiledGraph | None:
        """已编译的图产物 —— **未编译时为 ``None``。

        供契约测试断言图的形状（节点集合 / 边集合），并断言
        「跨请求复用同一产物」（产物**身份**不变 ⇒ 未重新编译）。
        """
        return self._compiled

    async def compile(self) -> CompiledGraph:
        """编译图并持有产物。

        **幂等**：重复调用返回**同一产物**（不重复编译）。

        :return: 编译产物。
        :raises Exception: 编译失败**原样抛出** —— 构图写错是代码缺陷，
            应当在启动期暴露，而不是让第一个用户请求吃一发 500。
        """
        if self._compiled is None:
            self._compiled = self._graph.compile(checkpointer=self._checkpointer)
        return self._compiled

    async def invoke(
        self,
        state: Mapping[str, Any],
        *,
        context: ExecutionContext,
        config: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """执行一次图。

        **状态隔离**（规格 §7.5）：每次调用传入**全新构造**的初始状态。

        本层复制**映射本身**（新 ``dict``），并把其中的**列表容器**换成
        **新列表** —— 规格 §7.5 要求「浅拷贝不可用，必须新建容器」：
        浅拷贝只换掉映射，里面的列表仍与调用方共享。

        **上下文通道**（规格 §13.8 D8#2）：``context`` 必须是 ``ainvoke()``
        的**关键字参数** —— 放进 ``config`` 里**不生效**（实测确认）。

        :param state: 初始状态。
        :param context: 请求级上下文。
        :param config: 执行配置；``recursion_limit`` 承载迭代上限。
        :return: 图结束时的状态。
        :raises AgentMaxIterationsExceededError: 迭代超限（已翻译）。
        """
        compiled = await self.compile()
        merged_config = {"recursion_limit": self._max_iterations, **dict(config)}

        try:
            result = await compiled.ainvoke(
                _copy_state(state),
                context=context,
                config=merged_config,
            )
        except GraphRecursionError as exc:
            # **翻译在本层** —— Engine 不 import langgraph，看不到框架的异常类型。
            logger.warning(
                "图迭代次数超出上限: recursion_limit=%s", merged_config["recursion_limit"]
            )
            raise AgentMaxIterationsExceededError(
                "图迭代次数超出本阶段允许的执行预算，请简化请求后重试",
                details={"reason": "recursion_limit_exceeded"},
            ) from exc

        return result


def _copy_state(state: Mapping[str, Any]) -> dict[str, Any]:
    """复制初始状态 —— **新映射 + 新列表容器**。

    **为什么不是 ``dict(state)``**：浅拷贝只换掉了映射本身，
    其中的**列表**仍与调用方共享 —— 调用方事后改动列表，图就会看到
    改过的内容（规格 §7.5 要求「浅拷贝不可用，必须新建容器」）。

    **只换列表**：State 里的容器类型只有列表（``roles`` / ``messages``）；
    其余是不可变标量，透传即可。
    """
    return {key: list(value) if isinstance(value, list) else value for key, value in state.items()}


__all__ = ["LangGraphExecutor"]
