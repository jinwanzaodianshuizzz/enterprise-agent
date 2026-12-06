"""可信身份提供方。

（Phase 1.0 · EA-1000-T11 · 规格 §13.6 / §9.5）

**「可信身份由服务端注入」这件事的物理落点** —— 客户端连表达身份的字段
都没有（接入层请求体不含 ``tenant_id`` / ``user_id`` / ``roles``），
因此身份**只可能**来自这里。

**协议先行**：基线 §5.1 已确认「定义统一的 ``IdentityProvider`` /
``AuthProvider`` 接口」。本阶段提供**一个**可用的实现（静态开发态身份），
将来换正式 IAM 时**不改调用方**。

**协议只声明当前用到的成员**（规格 §13.8 D8#7）—— 一个 ``current_identity``。

**身份是「事实」，不是「授权结论」**（规格 §9.5）：``roles`` / ``permissions``
是身份自带的属性，**权限判定**属 Tool Executor（Phase 4），
Harness 侧对身份的态度是**消费，不判定**。

**生产环境禁止配置开发态身份** —— 由 ``Settings`` 的模型级规则守住
（拒绝启动，见 ``infrastructure/config/settings.py``）。因此生产环境里
本模块的静态实现**根本不会被装配**，端点据此返回 **503**，
**不返回 500** —— 那是**部署形态**，不是代码缺陷。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from enterprise_agent.application.api.exceptions import DependencyUnavailableError
from enterprise_agent.infrastructure.config.settings import Settings


class IdentityUnavailableError(DependencyUnavailableError):
    """身份提供方不可用 —— **HTTP 503**。

    **两种触发场景**（诊断理由不同，状态码相同）：

    * **未装配** —— 接入层依赖注入取不到身份提供方；
    * **未配置** —— 静态开发态身份没配 ``EA_DEV_IDENTITY_*``。

    **为什么不落成 500**：500 的语义是「服务端内部错误」。身份源缺失是
    **部署形态**，落成 500 会让运维从「查日志里的堆栈」开始，而实际只
    需要看一眼 ``EA_DEV_IDENTITY_*``（规格 §13.6）。
    """

    code = "DEPENDENCY_UNAVAILABLE"


@dataclass(frozen=True)
class AuthenticatedIdentity:
    """一次请求的可信身份。

    **事实，不是授权结论** —— ``permissions`` 是身份自带的属性，
    「这个人能不能做 X」由 Tool Executor 判定（Phase 4）。

    :param tenant_id: 租户标识。
    :param user_id: 用户标识。
    :param roles: 角色集合。
    :param permissions: 权限集合。
    """

    tenant_id: str
    user_id: str
    roles: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()


@runtime_checkable
class IdentityProvider(Protocol):
    """「当前请求的可信身份是谁」的窄接口。

    **Phase 1.1 起接受可选的 Bearer 令牌**（ADR-0037 D6）—— 协议是
    「本次请求是谁」的**唯一**入口，要让它看见令牌，最自然的做法就是把
    令牌**作为参数**传进来；另开旁路会让「令牌身份」与「静态身份」
    两套语义并存。
    """

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        """取当前请求的可信身份。

        :param bearer_token: 请求携带的 Bearer 令牌；``None`` 表示没带。
        :raises IdentityUnavailableError: 身份源不可用（未装配 / 未配置）。
        """
        ...


class StaticDevelopmentIdentity:
    """开发态静态身份 —— 从进程配置读固定的租户 / 用户 / 角色。

    **仅供开发与测试环境使用**：生产环境配置开发态身份会被 ``Settings``
    **拒绝启动**（模型级规则），因此生产环境里本实现根本不会被装配。

    **权限恒为空集**：开发态身份不携带权限 —— 权限判定属 Tool Executor
    （Phase 4），本阶段没有工具系统。
    """

    def __init__(self, settings: Settings) -> None:
        """构造静态身份提供方。

        :param settings: 进程配置。
        """
        self._tenant_id = settings.dev_identity_tenant_id.strip()
        self._user_id = settings.dev_identity_user_id.strip()
        self._roles = tuple(settings.dev_identity_roles)

    @property
    def is_configured(self) -> bool:
        """租户与用户**都**配置了才算已配置 —— 半个身份没有意义。"""
        return bool(self._tenant_id) and bool(self._user_id)

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        """返回静态身份。

        **忽略 ``bearer_token``** —— 开发态身份是**写死**的，
        优先级由组合身份提供方决定（Bearer 令牌优先）。

        :param bearer_token: 请求携带的 Bearer 令牌（本实现不用）。
        :raises IdentityUnavailableError: 未配置开发态身份。
        """
        del bearer_token
        if not self.is_configured:
            raise IdentityUnavailableError(
                "身份提供方未配置开发态身份，相关能力当前不可用",
                details={"reason": "dev_identity_not_configured"},
            )
        return AuthenticatedIdentity(
            tenant_id=self._tenant_id,
            user_id=self._user_id,
            roles=self._roles,
            permissions=(),
        )


__all__ = [
    "AuthenticatedIdentity",
    "IdentityProvider",
    "IdentityUnavailableError",
    "StaticDevelopmentIdentity",
]
