"""Worker 的**执行入口**（组合层 · 可注入的窄接口）。

（Phase 2.0b · 切片 B · EA-2B0-T07 · 规格 §3 US-07）

**这个模块解决什么** —— 「Worker 拿到一条消息后要跑一次 Agent」这件事，
Worker 骨架**不该知道**具体怎么跑：

* 切片 B **不接 Checkpointer**（属切片 C）—— 将来接入时，骨架不该改；
* 单元测试不该为了验证「重复消息不重复执行」而真的去调模型。

于是把「跑一次」抽成一个**窄接口**（:class:`TaskExecutor`）：
Worker 骨架只依赖它，具体实现（:class:`AgentEngineExecutor`）把 Harness 的
:class:`~enterprise_agent.harness.engine.agent_engine.AgentEngine` 包一层。

**为什么放在组合层** —— 执行入口是**装配点**：
Runtime 层不认识 Harness，Harness 层不认识 Worker 的执行流程
（CLAUDE.md §5.9：Worker 是跨层边界上的宿主进程，由它完成两者的装配）。
"""

from __future__ import annotations

from typing import Protocol

from enterprise_agent.harness.engine.agent_engine import AgentEngine
from enterprise_agent.shared.execution_context import ExecutionContext

__all__ = ["AgentEngineExecutor", "TaskExecutor"]


class TaskExecutor(Protocol):
    """「跑一次 Task」的窄接口。

    **返回值是答复文本** —— Worker 只关心「这次执行的结果是什么」，
    不关心它是哪个模型、用了多少 token（那些是 Harness 的内部细节）。
    """

    async def execute(self, context: ExecutionContext, query: str) -> str:
        """执行一次任务并返回答复。

        :param context: 可信执行上下文（身份由服务端注入）。
        :param query: 用户输入文本。
        :return: 答复文本。
        """
        ...


class AgentEngineExecutor:
    """:class:`TaskExecutor` 的 **Harness** 实现。

    **只做一件事** —— 把 Engine 的结构化结果收敛成**答复文本**：
    Worker 的状态回写只关心「成功 / 失败」，不需要模型的元数据。

    :param engine: Harness 的执行引擎。
    """

    def __init__(self, engine: AgentEngine) -> None:
        """构造执行器。

        :param engine: Harness 的执行引擎。
        """
        self._engine = engine

    async def execute(self, context: ExecutionContext, query: str) -> str:
        """执行一次任务并返回答复文本。

        **异常原样上抛** —— 执行失败由调用方（Worker 的消息处理器）
        决定状态回写；这里**不吞、不包装**（与 Engine 的纪律一致）。

        :param context: 可信执行上下文。
        :param query: 用户输入文本。
        :return: 答复文本（保证非空 —— Engine 的契约）。
        """
        result = await self._engine.execute(context, query)
        return result.answer
