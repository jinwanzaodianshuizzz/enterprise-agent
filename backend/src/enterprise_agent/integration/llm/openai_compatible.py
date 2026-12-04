"""OpenAI-compatible 模型实现。

（Phase 1.0 · EA-1000-T07 · 规格 §10.4 / §12.1）

对 ``{base_url}/chat/completions`` 发起 OpenAI-compatible 调用。

**不引入 ``openai`` / ``langchain-openai`` SDK** —— 只需一种报文形态，
厂商 SDK 体积大，且会把厂商类型渗进 Integration 层接口（规格 §13.2）。

**客户端惰性创建**：第一次调用时才建 ``httpx.AsyncClient``，**不在启动期
建连** —— 与 Phase 0.5B / 0.5D 的惰性连接纪律一致。启动期不因模型端点
不可达而失败（构图与编译不需要模型连通）。

**API Key 绝不外泄**：来自 ``Settings`` 的 ``SecretStr``，只出现在
``Authorization`` 头里 —— 不进入返回值、日志、State、异常文本与 ``details``。

**不做重试** —— 重试涉及幂等与费用，属 Model Manager 范畴（Phase 3）；
本阶段失败即失败，错误分类清晰（规格 §10.3）。

**释放能力不进协议**：``aclose()`` 由本类暴露，释放责任在装配层
（组合层知道具体实现类型），不污染 :class:`~.contracts.ChatModel` 协议
（规格 §12.3 实现提示）。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import SecretStr

from enterprise_agent.integration.llm.contracts import ChatResponse, TokenUsage
from enterprise_agent.integration.llm.errors import (
    LLMNotConfiguredError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUpstreamError,
)

logger = logging.getLogger(__name__)

#: OpenAI-compatible 的聊天补全路径。
_CHAT_COMPLETIONS_PATH = "/chat/completions"

#: ``BaseMessage`` → OpenAI ``role`` 的映射。
#
#: **只映射当前用到的三种** —— system / user / assistant。
#: 工具调用消息（Phase 4）不在本阶段范围内。
_ROLE_BY_TYPE: dict[type[BaseMessage], str] = {
    SystemMessage: "system",
    HumanMessage: "user",
    AIMessage: "assistant",
}


def _log_upstream_failure(reason: str, status_code: int | None) -> None:
    """记录一条上游失败的 **warning** —— 只带归一化 reason 与状态码。

    **为什么需要它**：应用层只在 debug 级别记录 ``details``（规格 §12.4
    「诊断明细走 debug」），生产默认 INFO 下运维只能看到
    ``MODEL_UPSTREAM_ERROR`` 这个码，**无法区分 401 / 429 / 500**。

    **只记归一化字段**：``reason`` 是本层定义的固定字符串，``status_code``
    是整数 —— **不记上游报文、不记 URL、不记 API Key**（``CLAUDE.md``
    §4 红线 11 / 14）。
    """
    logger.warning("模型上游调用失败 reason=%s status_code=%s", reason, status_code)


def _to_upstream_message(message: BaseMessage) -> dict[str, Any]:
    """把一条 ``BaseMessage`` 转成 OpenAI-compatible 的消息形态。

    :param 消息: LangChain 消息。
    :return: ``{"role": ..., "content": ...}`` 形态的字典。
    :raises LLMUpstreamError: 消息类型当前不被支持 ——
        「不支持」是上游契约不匹配，归上游错误。
    """
    role = _ROLE_BY_TYPE.get(type(message))
    if role is None:
        raise LLMUpstreamError(
            "模型调用失败：不支持的消息类型",
            details={"reason": "unsupported_message_type"},
        )
    content = message.content
    return {"role": role, "content": content if isinstance(content, str) else str(content)}


class OpenAICompatibleChatModel:
    """OpenAI-compatible ``/chat/completions`` 实现。

    **未配置态**：``base_url`` 或模型名为空时，**构造照常成功**（不阻止
    启动期构图与编译），但实例处于「未配置」状态；``generate()`` 被调用时
    抛 :class:`~.errors.LLMNotConfiguredError`（规格 §五已确认裁决 #1）。
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: SecretStr | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """构造模型实现。

        :param base_url: OpenAI-compatible 端点前缀（形如
            ``https://api.example.com/v1``）。
        :param model: 默认模型标识。
        :param api_key: API Key（机密类型）。留空表示该端点不要求认证。
        :param transport: 可选的 HTTP 传输层。**测试期**用于注入
            ``httpx.MockTransport``（规格 §14.1 替身纪律：不打桩 HTTP 底层）；
            生产期留空即可。
        """
        self._base_url = base_url.strip()
        self._default_model = model.strip()
        self._api_key = api_key
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    # —— 内部辅助 ——

    @property
    def _is_configured(self) -> bool:
        """模型接入参数是否齐备。

        **只判端点与模型名** —— Key 可选（部分本地部署不需要认证）。
        """
        return bool(self._base_url) and bool(self._default_model)

    def _endpoint(self) -> str:
        """拼出完整端点 URL。"""
        return f"{self._base_url.rstrip('/')}{_CHAT_COMPLETIONS_PATH}"

    def _get_client(self) -> httpx.AsyncClient:
        """取客户端 —— **惰性创建**，首次调用时才建。

        惰性的理由：启动期**不建连** —— 模型端点不可达不该让进程起不来
        （与 Phase 0.5B / 0.5D 的数据库 / Redis 惰性连接纪律一致）。
        """
        if self._client is None:
            self._client = httpx.AsyncClient(transport=self._transport)
        return self._client

    def _auth_headers(self) -> dict[str, str]:
        """构造请求头 —— Key 只出现在这里。"""
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key is not None:
            plaintext = self._api_key.get_secret_value().strip()
            if plaintext:
                headers["Authorization"] = f"Bearer {plaintext}"
        return headers

    # —— ChatModel 协议 ——

    async def generate(
        self,
        *,
        messages: Sequence[BaseMessage],
        model: str,
        timeout_seconds: float,
    ) -> ChatResponse:
        """发起一次模型调用。

        :param messages: 消息序列。
        :param model: 模型标识；为空时回落到构造期注入的默认模型。
        :param timeout_seconds: 单次调用超时（秒）。
        :return: 模型回复。
        :raises LLMNotConfiguredError: 模型接入参数未配置（**不发出任何请求**）。
        :raises LLMTimeoutError: 调用超时。
        :raises LLMRateLimitedError: 上游限流。
        :raises LLMUpstreamError: 其余上游失败。
        """
        if not self._is_configured:
            raise LLMNotConfiguredError(
                "模型接入参数未配置，相关能力当前不可用",
                details={"reason": "model_not_configured"},
            )

        actual_model = model.strip() or self._default_model
        payload = {
            "model": actual_model,
            "messages": [_to_upstream_message(item) for item in messages],
        }

        try:
            response = await self._get_client().post(
                self._endpoint(),
                json=payload,
                headers=self._auth_headers(),
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            _log_upstream_failure("timeout", None)
            raise LLMTimeoutError(
                "模型调用超时",
                details={"reason": "timeout"},
            ) from exc
        except httpx.InvalidURL as exc:
            # **``InvalidURL`` 不是 ``TransportError`` 的子类**（实测
            # ``MRO = (InvalidURL, Exception)``）—— 它由**畸形 base_url**
            # 触发，在构造请求时抛出，**不发出任何网络流量**。
            #
            # 不显式捕获，它会穿过本层逃逸成 500（``INTERNAL_ERROR``），
            # 违反规格 §12.1「模型调用失败的统一出口」。
            _log_upstream_failure("invalid_base_url", None)
            raise LLMUpstreamError(
                "模型上游地址不合法",
                details={"reason": "invalid_base_url"},
            ) from exc
        except httpx.TransportError as exc:
            # **不把异常原文放进 details** —— 原文可能含主机名、路径细节。
            _log_upstream_failure("transport_error", None)
            raise LLMUpstreamError(
                "模型上游连接失败",
                details={"reason": "transport_error"},
            ) from exc

        return self._parse_response(response, actual_model)

    def _parse_response(self, response: httpx.Response, request_model: str) -> ChatResponse:
        """把上游响应解析成 :class:`ChatResponse`。

        **错误归一化**（规格 §12.1）：非 2xx / 报文不可解析 / 缺必要字段
        一律归上游错误；429 单独归限流。
        """
        status_code = response.status_code
        if status_code == 429:
            _log_upstream_failure("http_429", status_code)
            raise LLMRateLimitedError(
                "模型上游限流",
                details={"reason": "http_429", "status_code": status_code},
            )
        if status_code >= 400:
            # **401 / 403 也归上游错误** —— 凭据失效是**部署问题**，
            # 不是调用方问题；因此不回显上游报文。
            _log_upstream_failure(f"http_{status_code}", status_code)
            raise LLMUpstreamError(
                "模型上游返回失败",
                details={"reason": f"http_{status_code}", "status_code": status_code},
            )

        try:
            data = response.json()
        except ValueError as exc:
            _log_upstream_failure("invalid_json", status_code)
            raise LLMUpstreamError(
                "模型上游返回了不可解析的响应",
                details={"reason": "invalid_json", "status_code": status_code},
            ) from exc

        if not isinstance(data, dict):
            _log_upstream_failure("invalid_payload", status_code)
            raise LLMUpstreamError(
                "模型上游返回了不可解析的响应",
                details={"reason": "invalid_payload", "status_code": status_code},
            )

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            _log_upstream_failure("missing_choices", status_code)
            raise LLMUpstreamError(
                "模型上游响应缺少必要字段",
                details={"reason": "missing_choices", "status_code": status_code},
            )
        first_choice = choices[0]
        if not isinstance(first_choice, dict):
            _log_upstream_failure("invalid_choice", status_code)
            raise LLMUpstreamError(
                "模型上游响应缺少必要字段",
                details={"reason": "invalid_choice", "status_code": status_code},
            )
        message = first_choice.get("message")
        if not isinstance(message, dict):
            _log_upstream_failure("missing_message", status_code)
            raise LLMUpstreamError(
                "模型上游响应缺少必要字段",
                details={"reason": "missing_message", "status_code": status_code},
            )
        content = message.get("content")
        if not isinstance(content, str):
            _log_upstream_failure("missing_content", status_code)
            raise LLMUpstreamError(
                "模型上游响应缺少必要字段",
                details={"reason": "missing_content", "status_code": status_code},
            )

        finish_reason = first_choice.get("finish_reason")
        return ChatResponse(
            content=content,
            model=str(data.get("model") or request_model),
            usage=self._parse_usage(data.get("usage")),
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
        )

    @staticmethod
    def _parse_usage(raw: Any) -> TokenUsage | None:
        """解析 token 用量 —— 上游未返回时为 ``None``（**不是零值占位**）。"""
        if not isinstance(raw, dict):
            return None
        try:
            input_tokens = int(raw["prompt_tokens"])
            output_tokens = int(raw["completion_tokens"])
            total_tokens = int(raw["total_tokens"])
        except (KeyError, TypeError, ValueError):
            return None
        return TokenUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
        )

    # —— 释放（不进 ChatModel 协议）——

    async def aclose(self) -> None:
        """释放 HTTP 客户端 —— **幂等**。

        释放后再次调用会**重建**客户端（``_取客户端`` 惰性创建）。

        **不进协议**：释放责任在装配层（组合层知道具体实现类型）。
        """
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()


__all__ = ["OpenAICompatibleChatModel"]
