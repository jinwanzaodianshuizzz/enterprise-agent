"""模型侧错误（Integration 层）。

（Phase 1.0 · EA-1000-T06 · 规格 §12.1）

**模型调用失败的统一出口** —— 供应商差异（OpenAI / vLLM / Ollama）全部在
这一层归一化，往上只看到**九类封闭的**统一错误分类。

**关键取舍：不向调用方回显上游错误原文**（规格 §12.1）。

上游报文可能包含提示词片段、账号信息、内部路由细节。``message`` 是面向
调用方的**安全描述**；``details`` 里只放**归一化后的原因**与 HTTP 状态码，
不放原文。这与 Phase 0.7「异常原文既不进响应也不进日志」的既有纪律一致。

**Integration 层不抛 HTTP 语义异常** —— 它不认 HTTP，状态码由
``category → status`` 映射自动得出（``application/api/exceptions.py``）。
「模型接入参数未配置」这一**部署形态**对应的 503，决定权在 Application 层
（规格 §五已确认裁决 #1）。
"""

from __future__ import annotations

from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError


class LLMError(EnterpriseAgentError):
    """模型调用失败的统一异常。

    **按上游现象分类**（规格 §12.1）：

    ==========================  =======================  ======================
    上游现象                    code                    category
    ==========================  =======================  ======================
    连接 / DNS 失败 / 5xx       ``MODEL_UPSTREAM_ERROR`` ``UPSTREAM_ERROR``
    HTTP 429                    ``MODEL_RATE_LIMITED``  ``RATE_LIMITED``
    连接 / 读取超时             ``MODEL_TIMEOUT``       ``TIMEOUT``
    ==========================  =======================  ======================

    HTTP 401 / 403 归 ``UPSTREAM_ERROR`` —— **凭据失效是部署问题，
    不是调用方问题**，因此不回显上游报文，也不落成 401/403。
    """

    code = "MODEL_UPSTREAM_ERROR"
    category = ErrorCategory.UPSTREAM_ERROR


class LLMUpstreamError(LLMError):
    """上游返回了不可用的结果 —— 连接失败、非 2xx、报文不可解析。"""

    code = "MODEL_UPSTREAM_ERROR"
    category = ErrorCategory.UPSTREAM_ERROR


class LLMRateLimitedError(LLMError):
    """上游限流（HTTP 429）—— 调用方稍后重试有意义。"""

    code = "MODEL_RATE_LIMITED"
    category = ErrorCategory.RATE_LIMITED


class LLMTimeoutError(LLMError):
    """单次模型调用超时。"""

    code = "MODEL_TIMEOUT"
    category = ErrorCategory.TIMEOUT


class LLMNotConfiguredError(LLMError):
    """模型接入参数未配置 —— 这是**部署形态**，不是代码缺陷。

    **进程照常启动**（规格 §五已确认裁决 #1）：启动期构图与编译
    **不依赖模型连通性**，因此 ``EA_MODEL_BASE_URL`` / ``EA_MODEL_NAME``
    为空**不构成启动失败**；端点在执行期据此返回 **503**。

    **Integration 层不抛 HTTP 语义的异常** —— 503 的决定权在
    Application 层（规格 §五已确认裁决 #1）。
    """

    code = "MODEL_NOT_CONFIGURED"
    category = ErrorCategory.UPSTREAM_ERROR


__all__ = [
    "LLMError",
    "LLMNotConfiguredError",
    "LLMRateLimitedError",
    "LLMTimeoutError",
    "LLMUpstreamError",
]
