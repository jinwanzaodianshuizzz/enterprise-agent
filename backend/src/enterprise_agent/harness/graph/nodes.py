"""固定图的三个节点函数。

（Phase 1.0 · EA-1000-T08 · 规格 §7.1 / §7.2）

图形状（**固定线性、无条件边**）::

    START ──▶ load_context ──▶ generate ──▶ format_answer ──▶ END

**节点契约**（规格 §7.2）—— 逐条都是硬约束：

* **必须是 ``async def``** —— 同步节点会被卸载到线程池执行，与
  「不得持有请求级可变状态」等约束叠加后行为难以推理；
* **纯函数式** —— 入参只有 ``state``（+ 构造期注入的依赖），
  返回值只含**自己更新**的字段；
* **不原地修改**传入的 state —— 原地修改会绕过 reducer 语义，
  破坏可复现性；
* **不持有请求级可变状态** —— 不得使用模块级可变容器、不得把请求数据
  写进闭包变量。**这是「图实例跨请求复用」成立的前提**（规格 §7.3）；
* **异常原样抛出** —— 节点内**不得** ``try/except`` 吞掉异常；
  只允许把异常翻译成更具体的异常，**不允许静默继续**（规格 §18.3 #6）；
* **节点内不读环境变量 / 不读数据库 / 不读 Redis**。

**模型消息不含身份标识**：``load_context`` 装配出的消息只有 system 与 user
两条，**不含** ``tenant_id`` / ``user_id`` / ``roles`` —— 除非未来明确需要，
模型不应看到身份标识（规格 §9.4、用户故事 40）。

**模型名与单次调用超时由构造期注入**（规格 §五已确认裁决 #2）——
Engine **不感知**模型参数（保持规格 §10.1 的构造签名不变）。

**system prompt 的两个来源**（规格 §13.8 D8#1 补充）：

* **构图期默认值** —— ``build_load_context(system_prompt=...)`` 构造时注入；
* **运行期覆盖** —— Agent Engine 每次执行经 ``configurable`` 通道下发
  （:data:`~enterprise_agent.harness.graph.contracts.SYSTEM_PROMPT_CONFIG_KEY`），
  **覆盖优先于构图期默认值**。

**为什么需要运行期覆盖**：system prompt 若只在构图期确定，Engine 就没有
「按执行覆盖」的能力 —— 装配层喂给两处的同一个常量会让这个能力看起来
存在、实则静默失效（Phase 1.0 验收审计问题 #1）。
"""

from __future__ import annotations

import logging
import time
from typing import Any, Protocol

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.config import get_config
from langgraph.runtime import get_runtime

from enterprise_agent.harness.graph.contracts import SYSTEM_PROMPT_CONFIG_KEY
from enterprise_agent.harness.prompts import DEFAULT_FALLBACK_ANSWER
from enterprise_agent.harness.state.agent_state import EnterpriseAgentState
from enterprise_agent.integration.llm.contracts import ChatModel

logger = logging.getLogger(__name__)


def _read_runtime_context() -> Any | None:
    """读取本次执行的运行时上下文 —— **不在图执行中时返回 ``None````。

    **为什么需要「没有就当没有」**：``get_runtime()`` 在图执行之外会抛
    ``RuntimeError``。节点必须能**被独立调用测试**（规格 §3.3 用户故事 31），
    因此这里读的是「有没有」而不是「有没有就抛」。

    **这里的 ``try/except`` 不违反「节点不得吞异常」**（规格 §18.3 #6）：
    那条纪律针对的是**执行失败** —— 吞掉它会让 LangGraph 把失败当成
    正常完成，返回一个缺字段的 state，最终表现为语义模糊的 500。
    这里捕获的是「**当前不在图执行中**」这一**环境事实**，
    且**只捕获 ``RuntimeError``** —— 模型调用失败、状态缺失等一律照常抛出。

    **为什么不读框架的私有常量**：``CONF`` / ``CONFIG_KEY_RUNTIME`` 位于
    ``langgraph._internal``，依赖它们等于依赖框架内部实现。
    """
    try:
        return get_runtime()
    except RuntimeError:
        return None


def _read_configured_prompt() -> str | None:
    """读取运行期下发的 system prompt —— **没有下发时返回 ``None````。

    **通道**：``configurable``（LangGraph 的「用户自定义配置」通道）。
    它在图执行期间**原样送达节点**（节点内用
    :func:`langgraph.config.get_config` 读取），且不与框架自身的
    checkpoint 配置键冲突 —— 本项目的键带 ``enterprise_agent.`` 前缀。

    **不在图执行中时**：``get_config()`` 抛 ``RuntimeError`` —— 与
    :func:`_read_runtime_context` 同理，捕获它（只捕获 ``RuntimeError``）
    以支持节点的独立调用测试。
    """
    try:
        config = get_config()
    except RuntimeError:
        return None
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return None
    value = configurable.get(SYSTEM_PROMPT_CONFIG_KEY)
    if isinstance(value, str) and value.strip():
        return value
    return None


class NodeCallable(Protocol):
    """节点函数的类型 —— 接受状态，返回**自己更新的字段**。

    **用 Protocol 而不是 ``Callable`` 别名**：mypy 无法把
    ``Callable[[S], Awaitable[dict]]`` 匹配到 LangGraph 的节点协议
    （框架侧 ``_Node`` 是带**逆变**类型参数的 Protocol），
    表现为「无可匹配的重载变体」。写成 Protocol 即可正常推断。

    **必须是异步**：``async def __call__`` —— 同步节点会被卸载到线程池
    执行（规格 §7.2 / §13.8 D8#1）。
    """

    async def __call__(self, state: EnterpriseAgentState) -> dict[str, Any]:
        """执行节点。"""
        ...


def build_load_context(*, system_prompt: str) -> NodeCallable:
    """构造 ``load_context`` 节点。

    **产出**：``messages``（首条 system + 首条 user）、身份字段与 ``query``。

    身份字段由本节点**写一次**，之后只读 —— 基线 §3.3 要求可信身份在
    State 内且「LLM 不能修改可信身份字段」。

    :param system_prompt: **构图期默认**的 system prompt（构造期注入）。
        运行期若下发了覆盖值（:data:`SYSTEM_PROMPT_CONFIG_KEY`），
        **覆盖优先**。
    :return: 节点函数。
    """

    async def load_context(state: EnterpriseAgentState) -> dict[str, Any]:
        """把服务端注入的身份与用户输入装配成模型消息。"""
        query = state["query"]
        effective_prompt = _read_configured_prompt() or system_prompt
        return {
            "tenant_id": state["tenant_id"],
            "user_id": state["user_id"],
            "roles": list(state["roles"]),
            "query": query,
            "messages": [
                SystemMessage(content=effective_prompt),
                HumanMessage(content=query),
            ],
        }

    return load_context


def build_generate(
    *,
    chat_model: ChatModel,
    model_name: str,
    timeout_seconds: float,
) -> NodeCallable:
    """构造 ``generate`` 节点。

    **产出**：``messages`` 追加一条 assistant 消息、``final_answer``。

    **失败则抛异常，不写错误态** —— 节点里不吞异常、不写 ``error`` 字段
    （State 刻意没有 ``error`` 字段，见 :mod:`..state.agent_state`）。

    :param chat_model: 模型调用实现（构造期注入）。
    :param model_name: 模型标识（构造期注入）。
    :param timeout_seconds: 单次调用超时（构造期注入）。
    :return: 节点函数。
    """

    async def generate(state: EnterpriseAgentState) -> dict[str, Any]:
        """调用模型并把回复写回状态。"""
        runtime = _read_runtime_context()
        context = getattr(runtime, "context", None)
        request_id = getattr(context, "request_id", "")

        started_at = time.perf_counter()
        response = await chat_model.generate(
            messages=list(state["messages"]),
            model=model_name,
            timeout_seconds=timeout_seconds,
        )
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)

        logger.info(
            "节点执行完成 node=generate request_id=%s model=%s 耗时毫秒=%s "
            "token用量=%s 结果=成功",
            request_id,
            response.model,
            elapsed_ms,
            None if response.usage is None else response.usage.total_tokens,
        )

        return {
            "messages": [
                AIMessage(
                    content=response.content,
                    response_metadata=_build_metadata(response),
                )
            ],
            "final_answer": response.content,
        }

    return generate


def _build_metadata(response: Any) -> dict[str, Any]:
    """把模型响应折叠成 assistant 消息的 ``response_metadata``。

    **为什么走消息元数据而不是 State 字段**：State 的字段集**恰为六个**
    （验收 A5），加一个 ``usage`` 字段就破坏了「State 只含当前阶段真正
    需要的字段」这条纪律。而 ``messages`` 本来就是「供调用方观测完整
    交互」的通道 —— assistant 消息携带本次调用的模型名、token 用量与
    停止原因，是消息自身的属性，不是图的状态。

    **不记完整回复**：元数据里只有**元信息**，没有正文 ——
    正文已经在消息内容里。
    """
    metadata: dict[str, Any] = {"model": response.model}
    if response.usage is not None:
        metadata["usage"] = {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "total_tokens": response.usage.total_tokens,
        }
    if response.finish_reason is not None:
        metadata["finish_reason"] = response.finish_reason
    return metadata


def build_format_answer(*, fallback: str = DEFAULT_FALLBACK_ANSWER) -> NodeCallable:
    """构造 ``format_answer`` 节点。

    **产出**：规整后的 ``final_answer`` —— **保证输出恒为非空字符串**。

    :param fallback: 答复缺失时的兜底文案。
        **与 Agent Engine 的兜底文案是同一份常量**
        （:data:`~enterprise_agent.harness.prompts.DEFAULT_FALLBACK_ANSWER`）——
        两处各写一份字面量，任一侧改动即静默漂移。
    :return: 节点函数。
    """

    async def format_answer(state: EnterpriseAgentState) -> dict[str, Any]:
        """规整答复 —— 去空白，缺省兜底。"""
        raw = state.get("final_answer", "")
        text = raw.strip() if isinstance(raw, str) else ""
        return {"final_answer": text or fallback}

    return format_answer


__all__ = [
    "NodeCallable",
    "build_format_answer",
    "build_generate",
    "build_load_context",
]
