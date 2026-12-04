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

**协议中不出现图框架的类型** —— 编译产物以**最小只读视图**
（:class:`CompiledGraph`）暴露：只声明调用方真正用到的两个成员
（``ainvoke`` / ``get_graph``），签名里的类型一律是 ``Any`` /
``Mapping``，**不 import 任何图框架的模块**。Engine 因此与 LangGraph
**零耦合**。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from enterprise_agent.shared.execution_context import ExecutionContext

#: **运行期覆盖 system prompt 所用的配置键**（``configurable`` 子键）。
#:
#: **为什么走 ``configurable``**：它是 LangGraph 里**用户自定义配置**的
#: 归属地，且在图执行期间**原样送达节点**（节点内用
#: :func:`langgraph.config.get_config` 读取）。
#:
#: **为什么需要这条通道**：system prompt 是**图执行期**的输入
#: （``AgentEngine`` 的 ``prompt`` 参数），而节点是在**构图期**构造的
#: —— 两者不是同一个生命周期。没有这条通道，Engine 的 prompt 就只能
#: 「构造期注入一次」，任何运行期覆盖都会静默失效。
#:
#: **值取自哪**：``harness/graph/nodes.py`` 读取该键；**写入方**是
#: ``harness/engine/agent_engine.py``（Engine 通过 ``invoke(config=...)``
#: 下发）。**两端共用这一个常量**，不各写各的字符串。
SYSTEM_PROMPT_CONFIG_KEY = "enterprise_agent.system_prompt"


@runtime_checkable
class CompiledGraph(Protocol):
    """编译产物的**最小只读视图**。

    **刻意不 import 图框架** —— 只声明调用方真正用到的两个成员，
    类型一律放宽为 ``Any`` / ``Mapping``。这样：

    * Engine 与测试都**不依赖** LangGraph 的具体类型；
    * 调用方仍能**类型安全地**使用产物（不必再写 ``# type: ignore``）。
    """

    async def ainvoke(
        self,
        input: Any,
        config: Any = None,
        *,
        context: Any = None,
        **kwargs: Any,
    ) -> Mapping[str, Any]:
        """执行一次图。

        :param input: 初始状态。
        :param config: 执行配置（承载 ``recursion_limit`` 与 ``configurable``）。
        :param context: 请求级上下文。
        :return: 图结束时的状态。
        """
        ...

    def get_graph(self) -> Any:
        """取图的结构描述（节点 / 边）—— 供契约测试断言图的形状。"""
        ...


@runtime_checkable
class GraphRunner(Protocol):
    """「我能跑一次图并给我结果」的窄接口。"""

    async def compile(self) -> CompiledGraph:
        """编译图并持有编译产物。

        **幂等**：重复调用返回**同一产物**（不重复编译）。

        :return: 编译产物（最小只读视图）。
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
        :param config: 执行配置（承载 ``recursion_limit`` 与 ``configurable``）。
        :return: 图结束时的状态。
        """
        ...


__all__ = ["SYSTEM_PROMPT_CONFIG_KEY", "CompiledGraph", "GraphRunner"]
