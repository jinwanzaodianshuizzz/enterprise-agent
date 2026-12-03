"""HTTP 接入层的业务语义异常。

**为什么不在 ``shared/``**：认证失败、权限拒绝、资源不存在等语义属于
**接入层自己的语义**，HTTP 状态码也只在 HTTP 场景下有意义 ——
放进 ``shared/`` 会让共享层反向依赖 HTTP 协议
（``CLAUDE.md`` §5.9、Phase 0.4A 阶段文档「shared 只放跨层异常基类」）。

**跨层基类**在 :mod:`enterprise_agent.shared.exceptions`：
``EnterpriseAgentError`` 只承载协议无关的信息（``message`` / ``code`` /
``category`` / ``details``）。本模块在其上补齐 HTTP 状态码。

**状态码来源**：默认由 ``category`` 按统一映射推导
（映射表见 ``docs/api/http-error-envelope.md``），子类也可显式覆盖
``status_code`` —— 例如「业务校验失败」与「请求参数校验失败」同属
``VALIDATION_ERROR``，但前者是 400、后者是 422。
"""

from __future__ import annotations

from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError

#: 错误分类 → HTTP 状态码。
#:
#: 与 ``docs/api/http-error-envelope.md`` 的映射表一致；422 属于
#: 「请求参数校验失败」专用路径（见 ``errors.py``），不在此表内。
_STATUS_BY_CATEGORY: dict[ErrorCategory, int] = {
    ErrorCategory.VALIDATION_ERROR: 400,
    ErrorCategory.AUTHENTICATION_ERROR: 401,
    ErrorCategory.PERMISSION_DENIED: 403,
    ErrorCategory.RESOURCE_NOT_FOUND: 404,
    ErrorCategory.APPROVAL_REQUIRED: 409,
    ErrorCategory.RATE_LIMITED: 429,
    ErrorCategory.TIMEOUT: 504,
    ErrorCategory.UPSTREAM_ERROR: 502,
    ErrorCategory.INTERNAL_ERROR: 500,
}


def status_for_category(category: ErrorCategory) -> int:
    """按错误分类推导 HTTP 状态码。

    :param category: 统一错误分类。
    :return: 对应的 HTTP 状态码。
    """
    return _STATUS_BY_CATEGORY.get(category, 500)


class HttpBusinessError(EnterpriseAgentError):
    """HTTP 接入层业务异常基类。

    状态码默认由 ``category`` 推导；子类或实例可显式覆盖。
    """

    #: 显式覆盖的 HTTP 状态码；``None`` 表示按 ``category`` 推导。
    status_code: int | None = None

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        category: ErrorCategory | None = None,
        status_code: int | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        """构造 HTTP 业务异常。

        :param message: 面向调用方的安全描述 —— 不得包含凭据、堆栈或内部路径。
        :param code: 覆盖默认错误码。
        :param category: 覆盖默认错误分类。
        :param status_code: 覆盖按分类推导出的 HTTP 状态码。
        :param details: 内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        super().__init__(message, code=code, category=category, details=details)
        if status_code is not None:
            self.status_code = status_code

    @property
    def http_status_code(self) -> int:
        """本异常对应的 HTTP 状态码。"""
        if self.status_code is not None:
            return self.status_code
        return status_for_category(self.category)


class ValidationError(HttpBusinessError):
    """入参不合法 —— 语义化校验失败（HTTP 400）。"""

    code = ErrorCategory.VALIDATION_ERROR.value
    category = ErrorCategory.VALIDATION_ERROR


class AuthenticationError(HttpBusinessError):
    """身份认证失败（缺少凭据、凭据无效）—— HTTP 401。"""

    code = ErrorCategory.AUTHENTICATION_ERROR.value
    category = ErrorCategory.AUTHENTICATION_ERROR


class PermissionDeniedError(HttpBusinessError):
    """权限不足 —— 身份有效但无权执行目标操作（HTTP 403）。"""

    code = ErrorCategory.PERMISSION_DENIED.value
    category = ErrorCategory.PERMISSION_DENIED


class ResourceNotFoundError(HttpBusinessError):
    """目标资源不存在 —— HTTP 404。

    **与** :class:`~enterprise_agent.shared.exceptions.ResourceNotFoundError`
    **是不同层的类型**：本类带 HTTP 状态码，供错误信封使用；
    跨层的业务异常在 ``shared/``，由 Repository 的 ``get_by_id`` 抛出。
    两者**不要混用**。
    """

    code = ErrorCategory.RESOURCE_NOT_FOUND.value
    category = ErrorCategory.RESOURCE_NOT_FOUND


class ApprovalRequiredError(HttpBusinessError):
    """高风险操作需要审批后才能继续 —— HTTP 409。"""

    code = ErrorCategory.APPROVAL_REQUIRED.value
    category = ErrorCategory.APPROVAL_REQUIRED


class UpstreamError(HttpBusinessError):
    """外部依赖（业务系统 / 上游服务）返回失败 —— HTTP 502。"""

    code = ErrorCategory.UPSTREAM_ERROR.value
    category = ErrorCategory.UPSTREAM_ERROR


class DependencyUnavailableError(HttpBusinessError):
    """当前**不可用**的依赖 —— HTTP 503。

    **语义**：服务本身正常，但**它依赖的某项能力此刻用不了**
    （Redis 未启用 / 已释放、限流触发等）—— 调用方稍后重试有意义。

    **与 :class:`UpstreamError` 的区别**：``UpstreamError`` 是**上游返回了
    失败结果**（502）；本类是**依赖不具备**（503）。两者共用
    ``UPSTREAM_ERROR`` 分类（``CLAUDE.md`` §5.6 的九个分类**不新增**，
    映射表允许 ``UPSTREAM_ERROR`` → 502 / 503），但**错误码不同** ——
    调用方据此区分「上游坏了」与「依赖没开」。

    **为什么不落成 500**：500 的语义是「服务端内部错误」——
    未配置 Redis 是**部署形态**而非代码缺陷，落成 500 会让运维从
    「查日志里的堆栈」开始，而实际只需要看一眼 ``EA_REDIS_URL``。
    """

    code = "DEPENDENCY_UNAVAILABLE"
    category = ErrorCategory.UPSTREAM_ERROR
    status_code = 503


def status_for_exception(exc: EnterpriseAgentError) -> int:
    """按异常实例推导 HTTP 状态码。

    HTTP 语义异常（:class:`HttpBusinessError`）用自己的状态码；
    协议无关基类（:class:`~enterprise_agent.shared.exceptions.EnterpriseAgentError`）
    按 ``category`` 映射 —— 基类刻意不带 HTTP 概念（见 shared 层模块说明）。

    :param exc: 业务异常实例。
    :return: 对应的 HTTP 状态码。
    """
    if isinstance(exc, HttpBusinessError):
        return exc.http_status_code
    return status_for_category(exc.category)


__all__ = [
    "ApprovalRequiredError",
    "AuthenticationError",
    "DependencyUnavailableError",
    "HttpBusinessError",
    "PermissionDeniedError",
    "ResourceNotFoundError",
    "UpstreamError",
    "ValidationError",
    "status_for_category",
    "status_for_exception",
]
