"""图执行的窄接口（``GraphRunner``）。

（Phase 1.0 · EA-1000-T08 · 规格 §6.3）

**为什么值得存在**：``AgentEngine`` 需要「跑一次图」，LangGraph Executor
需要 ``langgraph``。若 Engine 直接依赖 Executor：

* Engine 的单元测试必须**真的跑 LangGraph**（慢，且把图结构绑死在
  Engine 测试里）；
* ``langgraph`` 的 import 边界会扩散到 ``harness/engine/``。

引入一个**只有两个方法**的协议，Engine 只依赖协议，就能：

* 用一个二十行的假 Runner 测 Engine 的编排逻辑；
* 让「图」与「编排」两条变更线互不干扰。

**代价是一层薄接口** —— 属于**有具体收益的最小抽象**，不是为未来预留的
投机接口。协议只声明当前用到的成员（规格 §15.3）：不加 ``resume`` /
``interrupt`` / ``astream``。

**协议中不出现图框架的类型** —— 编译产物以**不透明句柄**暴露
（:data:`CompiledGraph`）。Engine 因此与 LangGraph **零耦合**。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from enterprise_agent.shared.execution_context import ExecutionContext

#: **编译产物的不透明句柄**。
#:
#: 协议层刻意**不暴露图框架的类型** —— 否则 Engine 就间接依赖了 LangGraph，
#: 「用假 Runner 测 Engine」的前提随之消失。具体实现返回真正的编译产物，
#: 调用方若需要它，应当依赖**具体实现**而不是本协议。
CompiledGraph = object


@runtime_checkable
class GraphRunner(Protocol):
    """「我能跑一次图并给我结果」的窄接口。"""

    async def compile(self) -> CompiledGraph:
        """编译图并持有编译产物。

        **幂等**：重复调用返回**同一产物**（不重复编译）。

        :return: 编译产物（不透明句柄）。
        :raises Exception: 编译失败**原样抛出** —— 不吞。
        """
        ...

    async def invoke(
        self,
        state: Mapping[str, Any],
        *,
        context: ExecutionContext,
        config: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """执行一次图。

        :param state: **全新构造**的初始状态（不得复用调用方的对象）。
        :param context: 请求级上下文 —— 节点内经运行时上下文通道读取。
        :param config: 执行配置（承载 ``recursion_limit`` 等）。
        :return: 图结束时的状态。
        """
        ...


__all__ = ["CompiledGraph", "GraphRunner"]
