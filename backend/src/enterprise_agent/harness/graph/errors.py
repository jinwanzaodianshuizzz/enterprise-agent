"""图执行层的异常。

（Phase 1.0 · EA-1000-T09 · 规格 §7.4）

**唯一在图执行层做的翻译**：迭代超限。

``langgraph.errors.GraphRecursionError`` → 本项目的
:class:`AgentMaxIterationsExceededError`。翻译放在 **Executor** 而非 Engine
—— Engine **不 import langgraph**（规格 §6.3），因此它看不到框架的异常类型。

**分类取 ``VALIDATION_ERROR``**：语义是「请求复杂度超出本阶段允许的执行
预算，调用方应**简化请求后重试**」，不是「稍后再试」。这与既有约定同构
—— ``application/api/exceptions.py`` 已明确「业务校验失败与请求参数校验失败
同属 ``VALIDATION_ERROR``，前者 400、后者 422」。**不新增错误分类**
（九类封闭）。

**异常定义在 ``shared.exceptions.EnterpriseAgentError`` 家族** —— 接入层的
既有异常处理器据此产出同形错误信封，无需新增 HTTP 层异常类型。
"""

from __future__ import annotations

from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError


class AgentMaxIterationsExceededError(EnterpriseAgentError):
    """图的迭代次数超出上限。

    **HTTP 400**（``VALIDATION_ERROR`` → 400，见
    ``application/api/exceptions.py`` 的 ``category → status`` 映射）。
    """

    code = "AGENT_MAX_ITERATIONS_EXCEEDED"
    category = ErrorCategory.VALIDATION_ERROR


__all__ = ["AgentMaxIterationsExceededError"]
