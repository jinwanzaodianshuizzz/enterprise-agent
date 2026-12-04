"""执行层异常。

（Phase 1.0 · EA-1000-T10 · 规格 §12.2）

**只在两个点做翻译**（规格 §12.2）：

1. **总执行超时**（``asyncio`` 的超时）→ :class:`AgentExecutionTimeoutError`；
2. **空白 query** → :class:`AgentValidationError`。

其余异常（含模型侧 ``LLMError``）**原样上抛** —— 它们已经是
``EnterpriseAgentError`` 家族，接入层的既有异常处理器会自动产出同形信封。

**本阶段不新增任何 HTTP 层异常类型** —— 状态码由既有
``category → status`` 映射自动得出：

* ``VALIDATION_ERROR`` → **400**（空白 query）；
* ``TIMEOUT`` → **504**（总执行超时）。

**为什么不用 ``application.api.exceptions.ValidationError``**：那是**接入层**
的异常类型，Harness **不得**依赖 Application（依赖方向自上而下）。
"""

from __future__ import annotations

from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError


class AgentValidationError(EnterpriseAgentError):
    """执行入参不合法 —— 语义化校验失败（HTTP 400）。

    **场景**：``query`` 为空白串。
    """

    code = ErrorCategory.VALIDATION_ERROR.value
    category = ErrorCategory.VALIDATION_ERROR


class AgentExecutionTimeoutError(EnterpriseAgentError):
    """单次执行超出总超时（HTTP 504）。"""

    code = "AGENT_EXECUTION_TIMEOUT"
    category = ErrorCategory.TIMEOUT


__all__ = ["AgentExecutionTimeoutError", "AgentValidationError"]
