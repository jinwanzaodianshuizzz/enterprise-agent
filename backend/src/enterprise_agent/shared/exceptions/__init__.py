"""跨层异常基类。

**边界**：本模块只放**跨层通用**的异常基类 —— 它携带的信息与传输协议无关：

* 面向调用方的安全信息 —— ``message`` / ``code`` / ``category``；
* 内部诊断信息 —— ``details`` 与堆栈，只进日志，不进 HTTP 响应
  （``CLAUDE.md`` §4 红线 14、§5.6）；
* **异常日志标记原语** —— 「该异常已被应用层记录过」这一事实，由接入层
  写入、由基础设施层读取（Phase 0.5E-01 · EA-05E01-T04），详见
  :mod:`enterprise_agent.shared.exceptions.logging_markers`。

**协议专属语义不上浮到本模块**：HTTP 状态码、业务语义异常（认证失败、权限拒绝等）
属于各层自己的语义，应留在对应层内 —— HTTP 接入层的语义异常见
:mod:`enterprise_agent.application.api.exceptions`（``CLAUDE.md`` §5.9、
Phase 0.4A 阶段文档「shared 只放跨层异常基类」）。

因此基类**刻意不带** ``status_code``：它会让 shared 反向依赖 HTTP 协议。
需要状态码的调用方按 ``category`` 映射，或使用自己层内的异常类型。
"""

from __future__ import annotations

from typing import Any

from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions.logging_markers import (
    is_exception_logged,
    mark_exception_logged,
)


class EnterpriseAgentError(Exception):
    """企业级异常基类（协议无关）。

    默认映射为「内部错误」；子类按语义覆盖 ``code`` / ``category``。
    传输协议相关的字段（如 HTTP 状态码）由各层自己的异常类型提供。
    """

    #: 稳定的错误码 —— 供调用方做分支判断，不要依赖 ``message`` 文本。
    code: str = ErrorCategory.INTERNAL_ERROR.value
    #: 统一错误分类。
    category: ErrorCategory = ErrorCategory.INTERNAL_ERROR

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        category: ErrorCategory | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造业务异常。

        :param message: 面向调用方的安全描述 —— 不得包含凭据、堆栈或内部路径。
        :param code: 覆盖默认错误码。
        :param category: 覆盖默认错误分类。
        :param details: 内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if category is not None:
            self.category = category
        self.details: dict[str, Any] = details or {}


class ResourceNotFoundError(EnterpriseAgentError):
    """目标资源不存在。

    **为什么在 ``shared/``**：Repository 的 ``get_by_id`` 语义（不存在即业务错误）
    被 Runtime 层与 Application 层 IAM 仓储**共同使用** ——
    它是真正跨层的语义，且**不带任何协议概念**（无 HTTP 状态码）。

    **它让「找不到」与「数据库故障」可区分**（Spec D6）：前者抛本异常，
    后者（连接失败、约束冲突、序列化失败等）由 SQLAlchemy / psycopg 抛出，
    Repository **不捕获、不包装**（包装会掩盖故障类型）。

    HTTP 接入层有同名的 :class:`~enterprise_agent.application.api.exceptions.ResourceNotFoundError`
    （带状态码），两者是**不同层**的类型，不要混用。
    """

    code = ErrorCategory.RESOURCE_NOT_FOUND.value
    category = ErrorCategory.RESOURCE_NOT_FOUND


__all__ = [
    "EnterpriseAgentError",
    "ResourceNotFoundError",
    "is_exception_logged",
    "mark_exception_logged",
]
