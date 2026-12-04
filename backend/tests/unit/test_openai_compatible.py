"""OpenAI-compatible 模型实现的单元测试（Phase 1.0 · EA-1000-T07）。

**用 ``httpx.MockTransport``** —— 不打桩 HTTP 底层（规格 §14.1 替身纪律）。
"""

from __future__ import annotations

import json

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import SecretStr

from enterprise_agent.integration.llm.contracts import ChatResponse
from enterprise_agent.integration.llm.errors import (
    LLMNotConfiguredError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUpstreamError,
)
from enterprise_agent.integration.llm.openai_compatible import OpenAICompatibleChatModel

from .._support.fakes import 构造回复, 记录传输

pytestmark = pytest.mark.unit

#: 哨兵 Key —— 断言它不出现在任何异常文本 / 返回值 / details 里。
_哨兵_KEY = "sk-live-SENTINEL-9f3a2c"


def _构造模型(
    *,
    base_url: str = "https://api.example.com/v1",
    model: str = "gpt-4o-mini",
    api_key: str | None = _哨兵_KEY,
    传输: httpx.MockTransport | None = None,
) -> OpenAICompatibleChatModel:
    """构造被测模型实现。"""
    return OpenAICompatibleChatModel(
        base_url=base_url,
        model=model,
        api_key=SecretStr(api_key) if api_key is not None else None,
        transport=传输,
    )


async def _调用(
    模型: OpenAICompatibleChatModel, 消息: list[BaseMessage] | None = None
) -> ChatResponse:
    """发起一次调用（默认一条 user 消息）。"""
    return await 模型.generate(
        messages=消息 if 消息 is not None else [HumanMessage("你好")],
        model="gpt-4o-mini",
        timeout_seconds=5.0,
    )


# --------------------------------------------------------------------------------------
# 请求形态
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_请求URL方法与报文结构() -> None:
    """端点为 ``{base_url}/chat/completions``；报文含 ``model`` 与 ``messages``。"""
    记录 = 记录传输(构造回复("答复"))
    模型 = _构造模型(传输=记录.传输)

    await _调用(模型)

    assert len(记录.请求) == 1
    请求 = 记录.请求[0]
    assert str(请求.url) == "https://api.example.com/v1/chat/completions"
    assert 请求.method == "POST"

    报文 = json.loads(请求.content)
    assert 报文["model"] == "gpt-4o-mini"
    assert 报文["messages"] == [{"role": "user", "content": "你好"}]


@pytest.mark.asyncio
async def test_认证头() -> None:
    """``Authorization: Bearer {key}``。"""
    记录 = 记录传输(构造回复())
    模型 = _构造模型(传输=记录.传输)

    await _调用(模型)

    assert 记录.请求[0].headers["Authorization"] == f"Bearer {_哨兵_KEY}"


@pytest.mark.asyncio
async def test_消息角色映射() -> None:
    """system / human / assistant 三种消息映射到 OpenAI 的 role。"""
    记录 = 记录传输(构造回复())
    模型 = _构造模型(传输=记录.传输)

    await _调用(
        模型,
        [SystemMessage("你是助手"), HumanMessage("问题"), AIMessage("上文")],
    )

    报文 = json.loads(记录.请求[0].content)
    assert 报文["messages"] == [
        {"role": "system", "content": "你是助手"},
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "上文"},
    ]


@pytest.mark.asyncio
async def test_单次超时取自调用参数() -> None:
    """HTTP 超时 = 调用参数 ``timeout_seconds``（不读全局配置、不硬编码）。"""
    记录 = 记录传输(构造回复())
    模型 = _构造模型(传输=记录.传输)

    await 模型.generate(
        messages=[HumanMessage("你好")],
        model="gpt-4o-mini",
        timeout_seconds=1.25,
    )

    超时 = 记录.请求[0].extensions.get("timeout")
    assert 超时 is not None
    assert 超时["read"] == 1.25
    assert 超时["connect"] == 1.25


# --------------------------------------------------------------------------------------
# 成功解析
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_成功响应解析() -> None:
    """各字段解析正确。"""
    记录 = 记录传输(构造回复("答复内容", 模型="上游模型名"))
    模型 = _构造模型(传输=记录.传输)

    响应 = await _调用(模型)

    assert 响应.content == "答复内容"
    assert 响应.model == "上游模型名"
    assert 响应.usage is not None
    assert 响应.usage.input_tokens == 42
    assert 响应.usage.output_tokens == 128
    assert 响应.usage.total_tokens == 170
    assert 响应.finish_reason == "stop"


@pytest.mark.asyncio
async def test_上游未返回用量时为None() -> None:
    """上游未返回 usage → ``usage is None``（**不是零值占位**）。"""
    记录 = 记录传输(构造回复(含用量=False))
    模型 = _构造模型(传输=记录.传输)

    响应 = await _调用(模型)

    assert 响应.usage is None


@pytest.mark.asyncio
async def test_上游未返回停止原因为None() -> None:
    """上游未返回 finish_reason → ``None``。"""
    记录 = 记录传输(构造回复(停止原因=None))
    模型 = _构造模型(传输=记录.传输)

    响应 = await _调用(模型)

    assert 响应.finish_reason is None


# --------------------------------------------------------------------------------------
# 错误归一化（规格 §12.1 逐条）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_超时归类为TIMEOUT() -> None:
    """**场景 #7**：超时 → ``LLMTimeoutError`` / ``TIMEOUT``。"""
    记录 = 记录传输(httpx.ReadTimeout("timed out"))
    模型 = _构造模型(传输=记录.传输)

    with pytest.raises(LLMTimeoutError) as 异常:
        await _调用(模型)

    assert 异常.value.code == "MODEL_TIMEOUT"
    assert 异常.value.category.value == "TIMEOUT"


@pytest.mark.asyncio
async def test_限流归类为RATE_LIMITED() -> None:
    """**场景 #8**：HTTP 429 → ``LLMRateLimitedError`` / ``RATE_LIMITED``。"""
    记录 = 记录传输(httpx.Response(429, json={"error": "slow down"}))
    模型 = _构造模型(传输=记录.传输)

    with pytest.raises(LLMRateLimitedError) as 异常:
        await _调用(模型)

    assert 异常.value.code == "MODEL_RATE_LIMITED"
    assert 异常.value.category.value == "RATE_LIMITED"


@pytest.mark.parametrize("状态码", [400, 401, 403, 404, 500, 502, 503])
@pytest.mark.asyncio
async def test_各类非2xx归类为上游错误(状态码: int) -> None:
    """**场景 #6**：5xx / 4xx / 401 / 403 一律归上游错误。

    **401 / 403 也归上游错误** —— 凭据失效是**部署问题**，不是调用方问题。
    """
    记录 = 记录传输(httpx.Response(状态码, json={"error": "boom"}))
    模型 = _构造模型(传输=记录.传输)

    with pytest.raises(LLMUpstreamError) as 异常:
        await _调用(模型)

    assert 异常.value.code == "MODEL_UPSTREAM_ERROR"
    assert 异常.value.category.value == "UPSTREAM_ERROR"


@pytest.mark.asyncio
async def test_连接失败归类为上游错误() -> None:
    """传输层异常 → 上游错误。"""
    记录 = 记录传输(httpx.ConnectError("no route"))
    模型 = _构造模型(传输=记录.传输)

    with pytest.raises(LLMUpstreamError):
        await _调用(模型)


@pytest.mark.asyncio
async def test_响应体非法JSON归类为上游错误() -> None:
    """报文不可解析 → 上游错误。"""
    记录 = 记录传输(httpx.Response(200, content=b"not-json"))
    模型 = _构造模型(传输=记录.传输)

    with pytest.raises(LLMUpstreamError) as 异常:
        await _调用(模型)

    assert 异常.value.details["reason"] == "invalid_json"


@pytest.mark.parametrize(
    ("载荷", "期望原因"),
    [
        ({}, "missing_choices"),
        ({"choices": []}, "missing_choices"),
        ({"choices": ["不是对象"]}, "invalid_choice"),
        ({"choices": [{"message": {}}]}, "missing_content"),
        ({"choices": [{"message": {"content": 42}}]}, "missing_content"),
    ],
)
@pytest.mark.asyncio
async def test_缺必要字段归类为上游错误(载荷: dict[str, object], 期望原因: str) -> None:
    """响应体缺必要字段 → 上游错误，``details`` 给出归一化原因。"""
    记录 = 记录传输(httpx.Response(200, json=载荷))
    模型 = _构造模型(传输=记录.传输)

    with pytest.raises(LLMUpstreamError) as 异常:
        await _调用(模型)

    assert 异常.value.details["reason"] == 期望原因


# --------------------------------------------------------------------------------------
# 凭据不外泄（场景 #10）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_APIKey不出现在异常文本与details中() -> None:
    """**场景 #10**：Key 不进入异常文本与 ``details``。"""
    记录 = 记录传输(httpx.Response(500, json={"error": {"message": f"bad key {_哨兵_KEY}"}}))
    模型 = _构造模型(传输=记录.传输)

    with pytest.raises(LLMUpstreamError) as 异常:
        await _调用(模型)

    assert _哨兵_KEY not in str(异常.value)
    assert _哨兵_KEY not in str(异常.value.details)
    assert _哨兵_KEY not in 异常.value.message


@pytest.mark.asyncio
async def test_APIKey不出现在返回值中() -> None:
    """Key 不进入返回值。"""
    记录 = 记录传输(构造回复("答复"))
    模型 = _构造模型(传输=记录.传输)

    响应 = await _调用(模型)

    assert _哨兵_KEY not in repr(响应)


# --------------------------------------------------------------------------------------
# 惰性创建与释放
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_客户端惰性创建() -> None:
    """未调用时不创建客户端 —— 启动期**不建连**。"""
    模型 = _构造模型(传输=记录传输(构造回复()).传输)

    assert 模型._client is None

    await _调用(模型)

    assert 模型._client is not None


@pytest.mark.asyncio
async def test_aclose后可重建() -> None:
    """``aclose()`` 释放客户端；再次调用会**重建**（幂等释放）。"""
    记录 = 记录传输(构造回复())
    模型 = _构造模型(传输=记录.传输)

    await _调用(模型)
    首个客户端 = 模型._client
    assert 首个客户端 is not None

    await 模型.aclose()
    assert 模型._client is None

    await _调用(模型)
    assert 模型._client is not None
    assert 模型._client is not 首个客户端


@pytest.mark.asyncio
async def test_aclose可重复调用() -> None:
    """``aclose()`` **幂等** —— 重复调用不报错。"""
    模型 = _构造模型(传输=记录传输(构造回复()).传输)

    await 模型.aclose()
    await 模型.aclose()


# --------------------------------------------------------------------------------------
# 未配置态（规格 §五已确认裁决 #1）
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("base_url", "model"),
    [
        ("", "gpt-4o-mini"),
        ("https://api.example.com/v1", ""),
        ("", ""),
    ],
)
@pytest.mark.asyncio
async def test_未配置时构造成功但调用抛未配置异常(base_url: str, model: str) -> None:
    """``base_url`` / 模型名为空 → **构造成功**，调用抛 ``LLMNotConfiguredError``。"""
    记录 = 记录传输(构造回复())
    模型 = _构造模型(base_url=base_url, model=model, 传输=记录.传输)

    with pytest.raises(LLMNotConfiguredError) as 异常:
        await _调用(模型)

    assert 异常.value.code == "MODEL_NOT_CONFIGURED"
    assert 异常.value.category.value == "UPSTREAM_ERROR"


@pytest.mark.asyncio
async def test_未配置时不发出任何请求() -> None:
    """未配置态**不发请求** —— 失败发生在调用上游之前。"""
    记录 = 记录传输(构造回复())
    模型 = _构造模型(base_url="", 传输=记录.传输)

    with pytest.raises(LLMNotConfiguredError):
        await _调用(模型)

    assert 记录.请求 == []


# --------------------------------------------------------------------------------------
# 不做重试
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_失败不重试() -> None:
    """**不做重试** —— 失败即失败，一次上游调用就是一次。"""
    记录 = 记录传输(httpx.Response(500, json={"error": "boom"}))
    模型 = _构造模型(传输=记录.传输)

    with pytest.raises(LLMUpstreamError):
        await _调用(模型)

    assert len(记录.请求) == 1


# --------------------------------------------------------------------------------------
# 审计问题 #2：畸形 base_url 不得逃逸成 500
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_畸形地址归类为上游错误() -> None:
    """**审计问题 #2**：畸形 ``base_url`` → 上游错误（502），**不是** 500。

    ``httpx.InvalidURL`` **不是** ``TransportError`` 的子类（实测
    ``MRO = (InvalidURL, Exception)``）—— 不显式捕获，它会穿过本层
    逃逸成 ``INTERNAL_ERROR``，违反规格 §12.1「模型调用失败的统一出口」。

    用**真实畸形 URL**（而非替身）—— 替身无法复现该异常。
    """
    模型 = _构造模型(base_url="http://[::1")

    with pytest.raises(LLMUpstreamError) as 异常:
        await _调用(模型)

    assert 异常.value.code == "MODEL_UPSTREAM_ERROR"
    assert 异常.value.details["reason"] == "invalid_base_url"


@pytest.mark.asyncio
async def test_畸形地址不泄露原始URL() -> None:
    """畸形地址的错误信息**不回显** URL 细节。"""
    模型 = _构造模型(base_url="http://[::1")

    with pytest.raises(LLMUpstreamError) as 异常:
        await _调用(模型)

    assert "[::1" not in 异常.value.message
    assert "Invalid port" not in str(异常.value.details)
