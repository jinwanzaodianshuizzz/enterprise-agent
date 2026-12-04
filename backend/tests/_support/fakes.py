"""测试替身（**只在测试包内**）。

规格 §14.1 替身纪律：假 ``ChatModel`` / 假 ``GraphRunner`` 放在
``backend/tests/`` 内，**不进生产包**。

**脚本未命中时显式失败** —— 假模型返回空回复会让「测试通过」与
「什么都没发生」无法区分。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import httpx
from langchain_core.messages import BaseMessage

from enterprise_agent.integration.llm.contracts import ChatResponse, TokenUsage
from enterprise_agent.integration.llm.errors import LLMUpstreamError


@dataclass
class ScriptedChatModel:
    """按脚本返回的假模型。

    :param 回复: 逐次调用的回复内容；用尽后重复最后一条。
    :raises LLMUpstreamError: 脚本为空 —— **显式失败**，不返回空回复。
    """

    回复: list[str] = field(default_factory=list)
    调用次数: int = 0
    关闭次数: int = 0
    收到的消息: list[list[BaseMessage]] = field(default_factory=list)
    收到的模型名: list[str] = field(default_factory=list)
    收到的超时: list[float] = field(default_factory=list)

    async def generate(
        self,
        *,
        messages: Sequence[BaseMessage],
        model: str,
        timeout_seconds: float,
    ) -> ChatResponse:
        """按脚本返回回复。"""
        if not self.回复:
            raise LLMUpstreamError(
                "假模型脚本未命中：没有可用回复",
                details={"reason": "script_missed"},
            )
        序号 = min(self.调用次数, len(self.回复) - 1)
        self.调用次数 += 1
        self.收到的消息.append(list(messages))
        self.收到的模型名.append(model)
        self.收到的超时.append(timeout_seconds)
        return ChatResponse(
            content=self.回复[序号],
            model=model,
            usage=TokenUsage(input_tokens=1, output_tokens=2, total_tokens=3),
            finish_reason="stop",
        )

    async def aclose(self) -> None:
        """记录释放调用 —— 与具体模型实现同形（释放能力不进协议）。"""
        self.关闭次数 += 1


class 记录传输:
    """记录请求并按脚本回应的 ``httpx`` 传输层替身。

    **不打桩 HTTP 底层**（规格 §14.1）—— 用 ``httpx.MockTransport``，
    而不是 ``mock.patch`` 替换 socket 层。
    """

    def __init__(self, 响应: httpx.Response | Exception) -> None:
        """构造传输层替身。

        :param 响应: 正常返回的响应，或**要抛出的**异常（用于模拟超时 /
            连接失败）。
        """
        self.响应 = 响应
        self.请求: list[httpx.Request] = []

    def 处理(self, 请求: httpx.Request) -> httpx.Response:
        """记录请求并返回脚本响应。"""
        self.请求.append(请求)
        if isinstance(self.响应, Exception):
            raise self.响应
        return self.响应

    @property
    def 传输(self) -> httpx.MockTransport:
        """可直接传给 ``httpx.AsyncClient`` 的传输层。"""
        return httpx.MockTransport(self.处理)


def 构造回复(
    内容: str = "答复",
    *,
    模型: str = "gpt-4o-mini",
    含用量: bool = True,
    停止原因: str | None = "stop",
) -> httpx.Response:
    """构造一个 OpenAI-compatible 的成功响应。"""
    载荷: dict[str, object] = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": 模型,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": 内容},
                "finish_reason": 停止原因,
            }
        ],
    }
    if 含用量:
        载荷["usage"] = {
            "prompt_tokens": 42,
            "completion_tokens": 128,
            "total_tokens": 170,
        }
    return httpx.Response(200, json=载荷)


__all__ = ["ScriptedChatModel", "构造回复", "记录传输"]
