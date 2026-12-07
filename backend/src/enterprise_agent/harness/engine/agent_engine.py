"""Agent Engine —— 编排一次执行。

（Phase 1.0 · EA-1000-T10 · 规格 §10.1 / §10.2 / §10.5）

**只依赖窄接口**：``GraphRunner``（跑图）与 ``ChatModel``（模型出口）。
**不 import ``langgraph``** —— 因此 Engine 的单元测试可以用假 Runner，
不必跑真图，图框架的变更也波及不到编排逻辑（规格 §6.3）。

**为什么没有 ``initialize`` / ``resume`` / ``cancel``**（基线 §3.1 的建议接口
有这四个）—— 这是对基线的**阶段性裁剪**，不是推翻：

============  ======  ==========================================================
方法          本阶段  理由
============  ======  ==========================================================
``execute``   ✅      核心路径
``initialize`` ❌      基线里它绑定「本次执行的配置快照 + 运行时标识」。
                     本阶段无配置快照（Phase 6）、无运行时标识（Phase 2）。
                     **装配期构造即等价**，不需要一个空的初始化步骤
``resume``    ❌      恢复依赖 Checkpointer + Interrupt（Phase 2 / 审批
                     Phase 4），本阶段无恢复点
``cancel``    ❌      取消依赖 Task 状态与 ``CANCEL_REQUESTED`` 语义
                     （Runtime，Phase 2），本阶段无 Task 可取消
============  ======  ==========================================================

**扩展边界承诺**：``execute()`` 的签名 ``(execution_context, query) ->
AgentExecutionResult`` 在 Phase 2 保持**不变** —— Worker 只是换调用方、
换调用位置（规格 §13.5 的迁移承诺）。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from enterprise_agent.harness.engine.errors import (
    AgentExecutionTimeoutError,
    AgentValidationError,
)
from enterprise_agent.harness.engine.limits import ExecutionLimits
from enterprise_agent.harness.graph.contracts import SYSTEM_PROMPT_CONFIG_KEY, GraphRunner
from enterprise_agent.harness.prompts import DEFAULT_FALLBACK_ANSWER, DEFAULT_SYSTEM_PROMPT
from enterprise_agent.harness.state.agent_state import (
    EnterpriseAgentState,
    read_run_metadata,
)
from enterprise_agent.integration.llm.contracts import ChatModel, TokenUsage
from enterprise_agent.shared.execution_context import ExecutionContext

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AgentExecutionResult:
    """一次执行的**结构化结果**。

    **不放**原始上游报文、异常堆栈、API Key、内部诊断细节 ——
    诊断信息走日志（``CLAUDE.md`` §4 红线 14）。

    :param answer: 最终答复 —— **保证非空字符串**。
    :param model: 实际使用的模型标识；未取到时为空串。
    :param usage: token 用量；上游未返回时为 ``None``。
    :param finish_reason: 上游返回的停止原因；上游未返回时为 ``None``。
    """

    answer: str
    model: str = ""
    usage: TokenUsage | None = None
    finish_reason: str | None = None


class AgentEngine:
    """编排一次执行：建初始 state → 调图 → 转换结果。"""

    def __init__(
        self,
        *,
        graph_runner: GraphRunner,
        chat_model: ChatModel,
        prompt: str = DEFAULT_SYSTEM_PROMPT,
        limits: ExecutionLimits,
    ) -> None:
        """构造执行引擎。

        :param graph_runner: 图执行窄接口（**注入** —— Engine 不知道图框架）。
        :param chat_model: 模型调用出口。**本阶段节点在构造期持有同一个
            实现**（规格 §五已确认裁决 #2），Engine 暂不直接调用它 ——
            保留它是为了让 Engine 的依赖集**完整**：将来接模型路由 / 工具
            时，Engine 需要一个可替换的模型出口，而不必改构造签名。
        :param prompt: system prompt —— **每次执行**经 ``configurable``
            通道下发给图（:data:`SYSTEM_PROMPT_CONFIG_KEY`），
            **覆盖**构图期的默认值。这是**运行期**生效的 —— 调用方
            自定义 Engine 的 prompt 真的会出现在模型看到的 system 消息里。
        :param limits: 执行上限（由装配层从进程配置注入）。
        """
        self._graph_runner = graph_runner
        self._chat_model = chat_model
        self._prompt = prompt
        self._limits = limits

    @property
    def chat_model(self) -> ChatModel:
        """模型调用出口 —— 供将来接模型路由 / 工具时使用。"""
        return self._chat_model

    @property
    def graph_runner(self) -> GraphRunner:
        """图执行窄接口 —— 供集成测试断言「编译产物跨请求复用」。

        **为什么暴露它**：验收 A3 要求证明「每请求不重新编译」。
        编译产物的**身份**不变即是证据（重新编译会产出新产物）；
        而产物只经由图执行器可达。
        """
        return self._graph_runner

    @property
    def limits(self) -> ExecutionLimits:
        """本次执行使用的上限。"""
        return self._limits

    async def execute(
        self,
        execution_context: ExecutionContext,
        query: str,
    ) -> AgentExecutionResult:
        """执行一次 Agent 交互。

        **五步流程**（规格 §10.5）：

        1. 校验 ``query`` 非空（空白串 → :class:`AgentValidationError`）；
        2. 构造初始 state —— **每次新建容器**，不复用调用方对象；
        3. ``asyncio.timeout`` 包裹图执行；
        4. 取 ``final_answer``（缺失 / 空 → 固定兜底文案）；
        5. 组装 :class:`AgentExecutionResult`。

        :param execution_context: 可信身份与请求关联信息。
        :param query: 用户输入。
        :return: 执行结果；``answer`` **保证非空**。
        :raises AgentValidationError: ``query`` 为空白串。
        :raises AgentExecutionTimeoutError: 超出总执行超时。
        :raises Exception: 其余异常**原样上抛** —— Engine 不吞、不包装。
        """
        if not isinstance(query, str) or not query.strip():
            raise AgentValidationError("query 不能为空")

        initial_state = self._build_initial_state(execution_context, query)

        timeout_scope = asyncio.timeout(self._limits.execution_timeout_seconds)
        try:
            async with timeout_scope:
                result = await self._graph_runner.invoke(
                    initial_state,
                    context=execution_context,
                    config=self._build_config(execution_context),
                )
        except TimeoutError as exc:
            # **只翻译「总超时」**：``超时上下文.expired()`` 为真才说明
            # 是本次的总预算到期；内层冒出来的 ``TimeoutError``
            # （例如模型侧）**原样上抛**，不被误标成总超时。
            if timeout_scope.expired():
                logger.warning(
                    "Agent 执行超出总超时 request_id=%s",
                    execution_context.request_id,
                )
                raise AgentExecutionTimeoutError(
                    "Agent 执行超出本阶段允许的总执行时长",
                    details={"reason": "execution_timeout"},
                ) from exc
            raise

        return self._to_result(result)

    def _build_config(self, execution_context: ExecutionContext) -> dict[str, Any]:
        """构造本次执行的图配置。

        **三件事**：

        * ``recursion_limit`` —— 迭代上限（由 ``ExecutionLimits`` 注入）；
        * ``configurable`` 里的 system prompt —— **运行期覆盖**构图期的
          默认提示词（规格 §13.8 D8#1 补充）；
        * ``configurable`` 里的 ``thread_id`` —— **Checkpointer 的线程标识**
          （Phase 2.0c · 切片 C）。接了 Checkpointer 的图**必须**带它
          （LangGraph 的硬要求），否则执行直接报错。

        **为什么 prompt 走 ``configurable``**：它是 LangGraph 的
        「用户自定义配置」通道，图执行期间**原样送达节点**，且不与框架
        自身的 checkpoint 配置键冲突。``thread_id`` 走的是同一个通道 ——
        它**就是**框架自己的 checkpoint 配置键。

        **没有 ``thread_id`` 就不放这个键** —— 未装配 Checkpointer 的
        进程（API 进程）走的是**无 checkpointer** 的图；放一个空值反而
        会让框架以为「有线程但没给 id」。
        """
        configurable: dict[str, Any] = {SYSTEM_PROMPT_CONFIG_KEY: self._prompt}
        if execution_context.thread_id is not None:
            configurable["thread_id"] = execution_context.thread_id
        return {
            "recursion_limit": self._limits.max_iterations,
            "configurable": configurable,
        }

    def _build_initial_state(
        self,
        execution_context: ExecutionContext,
        query: str,
    ) -> EnterpriseAgentState:
        """构造初始状态 —— **每次新建容器**（规格 §13.8 D8#5）。

        **不复用调用方对象、不浅拷贝**：``roles`` 复制成新列表，
        ``messages`` 是新列表 —— 否则上一次执行的消息会渗进下一次。

        :param execution_context: 可信身份与请求关联信息。
        :param query: 用户输入。
        :return: 初始状态。
        """
        return {
            "tenant_id": execution_context.tenant_id,
            "user_id": execution_context.user_id,
            "roles": list(execution_context.roles),
            "query": query,
            "messages": [],
            "final_answer": "",
        }

    def _to_result(self, result: Mapping[str, Any]) -> AgentExecutionResult:
        """把图返回的状态转换成 :class:`AgentExecutionResult`。

        **答复恒非空**（规格 §10.5 第 4 步）：缺失 / 空 → 固定兜底文案。
        空答复会让下游（前端、SDK）无法区分「模型没话说」与「执行有 bug」。
        """
        raw = result.get("final_answer")
        answer = raw.strip() if isinstance(raw, str) else ""
        metadata = read_run_metadata(result)  # type: ignore[arg-type]

        return AgentExecutionResult(
            answer=answer or DEFAULT_FALLBACK_ANSWER,
            model=metadata.model or "",
            usage=metadata.usage,
            finish_reason=metadata.finish_reason,
        )


__all__ = ["AgentEngine", "AgentExecutionResult"]
