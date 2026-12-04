"""LLM 集成契约的单元测试（Phase 1.0 · EA-1000-T06）。

覆盖：协议成员集、响应类型字段与默认值、错误码 / 分类映射、
以及「上游原文不进入异常文本与 details」这条关键取舍。
"""

from __future__ import annotations

import dataclasses

import pytest

from enterprise_agent.application.api.exceptions import status_for_exception
from enterprise_agent.integration.llm.contracts import ChatModel, ChatResponse, TokenUsage
from enterprise_agent.integration.llm.errors import (
    LLMError,
    LLMNotConfiguredError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUpstreamError,
)
from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError

pytestmark = pytest.mark.unit

#: 假上游报文 —— 含**看起来敏感**的片段，用于断言它不会外泄。
_敏感上游报文 = (
    '{"error": {"message": "invalid api key sk-live-LEAKED-9f3a", '
    '"type": "invalid_request_error", "prompt": "用户提示词片段"}}'
)


# --------------------------------------------------------------------------------------
# 协议成员集
# --------------------------------------------------------------------------------------


def test_协议公开成员恰为一个() -> None:
    """``ChatModel`` 的**公开方法恰为** ``generate``。

    规格 §15.3：不加 ``bind_tools`` / ``stream`` / ``batch`` / ``aclose`` ——
    没人调用的成员是「为将来预留的抽象」。
    """
    公开成员 = {
        名称
        for 名称 in dir(ChatModel)
        if not 名称.startswith("_") and callable(getattr(ChatModel, 名称, None))
    }

    assert 公开成员 == {"generate"}


def test_协议不含aclose() -> None:
    """释放能力**不进协议** —— 释放责任在装配层（规格 §12.3）。"""
    assert not hasattr(ChatModel, "aclose")


# --------------------------------------------------------------------------------------
# 响应类型
# --------------------------------------------------------------------------------------


def test_ChatResponse字段与默认值() -> None:
    """``usage`` / ``finish_reason`` 默认为 ``None``（不是零值占位）。"""
    响应 = ChatResponse(content="你好", model="gpt-4o-mini")

    assert 响应.content == "你好"
    assert 响应.model == "gpt-4o-mini"
    assert 响应.usage is None
    assert 响应.finish_reason is None


def test_TokenUsage字段() -> None:
    """``TokenUsage`` 的三个字段。"""
    用量 = TokenUsage(input_tokens=42, output_tokens=128, total_tokens=170)

    assert (用量.input_tokens, 用量.output_tokens, 用量.total_tokens) == (42, 128, 170)


def test_响应对象不可变() -> None:
    """响应是不可变的 —— 执行结果不应在流转途中被改写。"""
    响应 = ChatResponse(content="x", model="m")

    with pytest.raises(dataclasses.FrozenInstanceError):
        响应.content = "y"  # type: ignore[misc]


# --------------------------------------------------------------------------------------
# 错误码与分类（规格 §12.1 逐条）
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("异常类型", "期望码", "期望分类"),
    [
        (LLMUpstreamError, "MODEL_UPSTREAM_ERROR", ErrorCategory.UPSTREAM_ERROR),
        (LLMRateLimitedError, "MODEL_RATE_LIMITED", ErrorCategory.RATE_LIMITED),
        (LLMTimeoutError, "MODEL_TIMEOUT", ErrorCategory.TIMEOUT),
        (LLMNotConfiguredError, "MODEL_NOT_CONFIGURED", ErrorCategory.UPSTREAM_ERROR),
    ],
)
def test_错误码与分类逐条对应(
    异常类型: type[LLMError], 期望码: str, 期望分类: ErrorCategory
) -> None:
    """错误码 / 分类**逐条**对照规格 §12.1 的表。"""
    assert 异常类型.code == 期望码
    assert 异常类型.category is 期望分类


@pytest.mark.parametrize(
    ("异常类型", "期望状态码"),
    [
        (LLMUpstreamError, 502),
        (LLMRateLimitedError, 429),
        (LLMTimeoutError, 504),
    ],
)
def test_异常经状态映射得出HTTP状态码(异常类型: type[LLMError], 期望状态码: int) -> None:
    """状态码由**既有**的 ``category → status`` 映射自动得出，不新增 HTTP 异常类型。"""
    assert status_for_exception(异常类型("上游失败")) == 期望状态码


def test_九类错误分类未新增取值() -> None:
    """错误分类仍是**九个**封闭取值。"""
    assert len(ErrorCategory) == 9


def test_模型异常继承跨层基类() -> None:
    """``LLMError`` 是 ``EnterpriseAgentError`` 家族的一员 —— 接入层自动收敛。"""
    assert issubclass(LLMError, EnterpriseAgentError)


def test_未配置异常不含HTTP概念() -> None:
    """Integration 层**不认 HTTP** —— 没有状态码属性。"""
    异常 = LLMNotConfiguredError("模型接入参数未配置")

    assert not hasattr(异常, "status_code")
    assert not hasattr(异常, "http_status_code")


# --------------------------------------------------------------------------------------
# 不回显上游原文
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "异常类型",
    [LLMUpstreamError, LLMRateLimitedError, LLMTimeoutError, LLMNotConfiguredError],
)
def test_异常文本不含上游原文(异常类型: type[LLMError]) -> None:
    """``message`` 是面向调用方的**安全描述** —— 不含上游报文。"""
    异常 = 异常类型(
        "模型上游调用失败",
        details={"reason": "http_5xx", "status_code": 500},
    )

    assert "sk-live-LEAKED-9f3a" not in str(异常)
    assert "用户提示词片段" not in str(异常)
    assert "sk-live-LEAKED-9f3a" not in str(异常.details)
    assert "用户提示词片段" not in str(异常.details)


def test_details只承载归一化原因与状态码() -> None:
    """``details`` 只放**归一化原因**与 HTTP 状态码。"""
    异常 = LLMUpstreamError(
        "模型上游调用失败",
        details={"reason": "http_429", "status_code": 429},
    )

    assert 异常.details == {"reason": "http_429", "status_code": 429}


def test_上游报文作为原始输入不会自动进入异常() -> None:
    """即便调用方把上游报文塞进 details，也**不**会被自动加进 message。

    归一化是**调用方的责任**（本层的实现遵守），协议本身不做「自动净化」——
    那会制造一种「传进去就安全了」的错觉。
    """
    异常 = LLMUpstreamError("模型上游调用失败", details={"body": _敏感上游报文})

    assert "sk-live-LEAKED-9f3a" not in 异常.message
