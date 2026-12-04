"""模型调用契约（``ChatModel`` 协议 + 响应类型）。

（Phase 1.0 · EA-1000-T06 · 规格 §10.3）

**协议由 Integration 层定义，Harness 层依赖它** —— 依赖方向自上而下
（基线 §2.6）。

**协议只声明当前用到的成员**：只有 ``generate``。不加 ``bind_tools`` /
``stream`` / ``batch`` / ``aclose`` —— 没人调用的成员是「为将来预留的
抽象」，而规格 §15.3 明确禁止这种预留。

**释放能力不进协议**：``AsyncClient`` 的 ``aclose()`` 由**具体实现**暴露，
释放责任在装配层（组合层知道具体实现类型），不污染协议
（规格 §12.3 实现提示）。

**用 ``BaseMessage`` 而非自定义消息类型**：与 State 的 ``messages`` 同源，
避免一层无谓的转换。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from langchain_core.messages import BaseMessage


@dataclass(frozen=True)
class TokenUsage:
    """一次模型调用的 token 用量。

    **上游未返回 token 统计时，``ChatResponse.usage`` 为 ``None``** ——
    **不是零值占位**。零值与「没统计」在成本归因上意义完全不同
    （规格 §10.2）。
    """

    input_tokens: int
    output_tokens: int
    total_tokens: int


@dataclass(frozen=True)
class ChatResponse:
    """一次模型调用的结果。

    **不放**原始上游报文、异常堆栈、API Key、内部诊断细节 ——
    诊断信息走日志（``CLAUDE.md`` §4 红线 14）。
    """

    #: 模型返回的正文。
    content: str
    #: 实际使用的模型标识。
    model: str
    #: token 用量；上游未返回时为 ``None``。
    usage: TokenUsage | None = None
    #: 上游返回的停止原因；上游未返回时为 ``None``。
    finish_reason: str | None = None


@runtime_checkable
class ChatModel(Protocol):
    """供应商无关的模型调用窄接口。

    **只有一个方法** —— 「模型调用点收敛到一处」由此在类型层面保证
    （规格 §3.5 用户故事 45）。将来接 Tool Registry 时，
    扩展点就在这一个方法上。
    """

    async def generate(
        self,
        *,
        messages: Sequence[BaseMessage],
        model: str,
        timeout_seconds: float,
    ) -> ChatResponse:
        """把消息交给模型，拿回回复。

        :param messages: 消息序列（与 State 的 ``messages`` 同源）。
        :param model: 模型标识。**调用参数**而非构造参数 ——
            装配期定默认模型，调用期可覆盖（本阶段不做路由）。
        :param timeout_seconds: 单次调用超时（秒）。
            **调用参数** —— 上限由 Engine 统一管理，调用方不必各自设置。
        :return: 模型回复。
        """
        ...


__all__ = ["ChatModel", "ChatResponse", "TokenUsage"]
