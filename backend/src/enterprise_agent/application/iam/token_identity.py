"""令牌身份提供方与组合身份提供方（Phase 1.1 · ADR-0037 D6 / D7）。

**两个提供方**：

* :class:`TokenIdentityProvider` —— 校验 Bearer 令牌，**回查数据库**取用户
  状态与角色，产出可信身份；
* :class:`CompositeIdentityProvider` —— 「Bearer 令牌优先、无令牌回退
  开发态身份」的组合。

**为什么令牌身份要回查数据库** —— 令牌**只证明「签发时这个人是谁」**，
不证明「他现在还有权限」。所以解析令牌后必须回查 ``iam.user``：

* 用户不存在 → 401；
* 用户状态 ``DISABLED`` / ``LOCKED`` → 403；
* 状态 ``ACTIVE`` → 取角色编码装配进身份。

**代价**是每个请求多一次数据库查询；**收益**是禁用一个用户**立即生效**，
而不是等他手上的令牌过期。第一阶段这个取舍是对的。

**``permissions`` 恒为空集** —— 与开发态身份一致。权限判定属 Tool Executor
（Phase 4，``CLAUDE.md`` §4 红线 7），身份对象**不承载授权结论**。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.api.exceptions import (
    AuthenticationError,
    PermissionDeniedError,
)
from enterprise_agent.application.iam.identity import (
    AuthenticatedIdentity,
    IdentityProvider,
)
from enterprise_agent.application.iam.models import UserStatus
from enterprise_agent.application.iam.repository import (
    UserRepository,
    UserRoleRepository,
)
from enterprise_agent.application.iam.tokens import TokenIssuer, TokenValidationError
from enterprise_agent.infrastructure.database.session import read_session

__all__ = ["CompositeIdentityProvider", "TokenIdentityProvider"]


class TokenIdentityProvider:
    """从 Bearer 令牌解析可信身份。

    **依赖注入**：仓储可外部注入（默认自建）；会话工厂**必填** ——
    本提供方自己取会话（Ports 通道不传数据库 Session，同一纪律）。

    :param tokens: 令牌签发器（兼校验器）。
    :param session_factory: 数据库会话工厂 —— 读路径用 ``read_session``，
        **结构上没有提交能力**（ADR-0022 D4）。
    :param users: 用户仓储；``None`` 时自建。
    :param user_roles: 用户角色关联仓储；``None`` 时自建。
    """

    def __init__(
        self,
        *,
        tokens: TokenIssuer,
        session_factory: async_sessionmaker[AsyncSession],
        users: UserRepository | None = None,
        user_roles: UserRoleRepository | None = None,
    ) -> None:
        """构造令牌身份提供方（**不建立连接** —— 会话惰性创建）。"""
        self._tokens = tokens
        self._session_factory = session_factory
        self._users = users if users is not None else UserRepository()
        self._user_roles = (
            user_roles if user_roles is not None else UserRoleRepository()
        )

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        """校验令牌并产出可信身份。

        :param bearer_token: 请求携带的 Bearer 令牌。
        :return: 可信身份。
        :raises AuthenticationError: 未带令牌、令牌无效、用户不存在
            （**同一 401**，不区分原因）。
        :raises PermissionDeniedError: 用户被禁用或锁定（403）。
        """
        if not bearer_token:
            raise AuthenticationError(
                "缺少访问令牌",
                details={"reason": "MISSING_TOKEN"},
            )

        try:
            claims = self._tokens.decode(bearer_token)
        except TokenValidationError as exc:
            raise AuthenticationError(
                "访问令牌无效",
                details={"reason": "INVALID_TOKEN"},
            ) from exc

        async with read_session(self._session_factory) as session:
            user = await self._users.find_by_id(session, claims.user_id)
            if user is None:
                raise AuthenticationError(
                    "访问令牌对应的用户不存在",
                    details={"reason": "USER_NOT_FOUND"},
                )
            if user.status != UserStatus.ACTIVE.value:
                raise PermissionDeniedError(
                    "该账号当前不可用",
                    details={"reason": "ACCOUNT_NOT_ACTIVE", "status": user.status},
                )
            # **租户一致性校验** —— 令牌里的租户必须与库里用户的租户一致。
            # 不一致说明令牌被伪造（签名挡得住）或**密钥被复用**（两个环境
            # 共用一个 secret）—— 后者靠这条校验挡住。
            if user.tenant_id != claims.tenant_id:
                raise AuthenticationError(
                    "访问令牌与用户信息不匹配",
                    details={"reason": "TENANT_MISMATCH"},
                )
            roles = await self._user_roles.list_role_codes(
                session, user.tenant_id, user.id
            )

        return AuthenticatedIdentity(
            tenant_id=str(user.tenant_id),
            user_id=str(user.id),
            roles=tuple(roles),
            permissions=(),
        )


class CompositeIdentityProvider:
    """组合身份提供方 —— **Bearer 令牌优先，无令牌回退开发态身份**。

    **生产环境只有令牌一条路** —— 开发态身份在生产**不装配**
    （``Settings`` 的启动期护栏），所以「回退」在生产**自动不存在**，
    不需要额外的环境判断分支。

    :param token_provider: 令牌身份提供方；``None`` 表示未启用令牌身份。
    :param development_provider: 开发态身份提供方；``None`` 表示未配置。
    """

    def __init__(
        self,
        *,
        token_provider: IdentityProvider | None = None,
        development_provider: IdentityProvider | None = None,
    ) -> None:
        """构造组合身份提供方。"""
        self._token_provider = token_provider
        self._development_provider = development_provider

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        """按优先级解析身份。

        **带令牌时**只看令牌身份 —— **不静默回退**到开发态身份。
        回退意味着「客户端明明递了凭据，服务端却拿另一个身份替他办事」，
        那与「身份由服务端注入」这条纪律相悖（`CLAUDE.md` §4 红线 6）。

        :param bearer_token: 请求携带的 Bearer 令牌。
        :return: 可信身份。
        :raises AuthenticationError: 带了令牌但令牌身份不可用；
            或既无令牌、也无开发态身份可回退。
        """
        if bearer_token:
            if self._token_provider is None:
                # **带了令牌却没有令牌身份来源** —— 部署形态问题
                # （令牌身份未启用），但对调用方就是「你的凭据用不了」。
                raise AuthenticationError(
                    "访问令牌无效",
                    details={"reason": "TOKEN_PROVIDER_UNAVAILABLE"},
                )
            return await self._token_provider.current_identity(bearer_token)
        if self._development_provider is not None:
            return await self._development_provider.current_identity(bearer_token)
        raise AuthenticationError(
            "缺少可用的身份来源",
            details={"reason": "NO_IDENTITY_SOURCE"},
        )
