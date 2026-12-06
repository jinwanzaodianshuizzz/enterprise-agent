"""本地登录的服务层编排（Phase 1.1 · ADR-0037 D1 / D2 / D8 / D9）。

**登录流程**（规格 §五）：

```text
查租户（iam.tenant.code）      ── 不存在 ──► 401
查用户（tenant_id, username）  ── 不存在 ──► 401
校验用户状态                    ── 禁用/锁定 ──► 403
校验口令                        ── 不匹配 ──► 401
取角色编码（iam.user_role → iam.role）
记录 last_login_at
签发令牌
```

**「用户不存在」与「口令错误」是同一条 401**（ADR-0037 D8）——
分成「用户不存在 404」与「口令错误 401」等于给攻击者一个**用户名枚举**
的 oracle。两者**同一状态码、同一错误码、同一文案**。

**403 与 401 的区分是有意的** —— 「你的凭据是对的，但这个账号现在不能用」
与「你的凭据不对」是**两件不同的事**，运维排障需要区分；
而用户**是否存在**（口令错误那一侧）**不区分**。

**服务层不做权限判定** —— ``permissions`` 恒为空集；权限判定属 Tool
Executor（Phase 4，``CLAUDE.md`` §4 红线 7）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.application.api.exceptions import (
    AuthenticationError,
    PermissionDeniedError,
)
from enterprise_agent.application.iam.models import TenantStatus, UserStatus
from enterprise_agent.application.iam.password import hash_password, verify_password
from enterprise_agent.application.iam.repository import (
    TenantRepository,
    UserCredentialsRecord,
    UserRepository,
    UserRoleRepository,
)
from enterprise_agent.application.iam.tokens import TokenIssuer

__all__ = ["AuthService", "LoginResult"]

#: 「凭据无效」的**统一文案** —— 用户不存在与口令错误都用它。
#:
#: **必须是同一句** —— 文案不同就等于告诉攻击者「这个用户名存在，
#: 只是口令错了」。诊断信息一律走 ``details``（只写日志，不返回调用方）。
_INVALID_CREDENTIALS_MESSAGE = "租户、用户名或口令不正确"

#: 时序拉平用的迭代次数 —— **刻意用小值**。
#:
#: 目的是让「用户/租户不存在」路径的耗时与「口令错误」路径**大致相当**，
#: 不是精确相等（PBKDF2 的耗时随迭代次数线性增长，用真值会让
#: 「用户不存在」比「口令错误」还慢 —— 那同样是可区分的信号）。
#:
#: **为什么不用真值** —— 真值（600000 次）单次约 0.3 秒；
#: 小值（1000 次）约 0.5 毫秒。两者的差已远大于网络抖动，
#: 而**绝对**耗时的量级差异不会成为信号。
_TIMING_EQUALIZER_ITERATIONS = 1000


@dataclass(frozen=True)
class LoginResult:
    """登录成功的结果。

    :param access_token: 访问令牌。
    :param expires_in: 有效期（秒）。
    :param user_id: 用户标识。
    :param tenant_id: 租户标识。
    :param display_name: 显示名。
    :param roles: 角色编码列表。
    """

    access_token: str
    expires_in: int
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    display_name: str
    roles: tuple[str, ...]


class AuthService:
    """登录编排。

    **依赖注入**：仓储与令牌签发器可外部注入（默认自建）——
    组合层负责装配，生产代码不感知「仓储从哪来」。

    **不开事务** —— 接收**外部传入**的 ``AsyncSession``，事务边界由调用方
    划定（与 Runtime 三个 Manager 同一纪律）。

    :param tenants: 租户仓储。
    :param users: 用户仓储。
    :param user_roles: 用户角色关联仓储。
    :param tokens: 令牌签发器。

    **不收 ``password_hash_iterations``** —— 口令哈希的迭代次数写在
    **哈希串自己**里（ADR-0037 D3），校验时从串里取；
    这里再收一个「当前配置值」只会诱使人拿它去校验 —— 那会让**存量
    哈希**（按各自记录的迭代次数算的）全部校验失败。
    """

    def __init__(
        self,
        *,
        tokens: TokenIssuer,
        tenants: TenantRepository | None = None,
        users: UserRepository | None = None,
        user_roles: UserRoleRepository | None = None,
    ) -> None:
        """构造登录服务（**不建立连接** —— 仓储本身无状态）。"""
        self._tokens = tokens
        self._tenants = tenants if tenants is not None else TenantRepository()
        self._users = users if users is not None else UserRepository()
        self._user_roles = (
            user_roles if user_roles is not None else UserRoleRepository()
        )

    async def login(
        self,
        session: AsyncSession,
        *,
        tenant_code: str,
        username: str,
        password: str,
    ) -> LoginResult:
        """执行本地登录。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_code: 租户编码（``iam.tenant.code``，全局唯一）。
        :param username: 登录名（**租户内**唯一）。
        :param password: 明文口令。
        :return: 登录结果（含令牌与身份摘要）。
        :raises AuthenticationError: 租户 / 用户不存在，或口令不匹配
            —— **三者同一条 401**。
        :raises PermissionDeniedError: 用户被禁用或锁定（403）。
        """
        tenant = await self._tenants.find_by_code(session, tenant_code.strip())
        if tenant is None:
            # **租户不存在** —— 与「用户不存在」「口令错误」同一条 401。
            #
            # 但**仍要跑一次等价的口令哈希**（见 :func:`_equalize_timing`）：
            # 「租户/用户不存在」路径若**跳过** PBKDF2，响应时间会显著
            # 短于「口令错误」路径 —— 那是一条**时序侧信道**，照样能枚举
            # 出哪些用户名存在，与「错误文案统一」是同一件事的两面。
            self._equalize_timing()
            raise AuthenticationError(
                _INVALID_CREDENTIALS_MESSAGE,
                details={"reason": "INVALID_CREDENTIALS"},
            )

        if tenant.status != TenantStatus.ACTIVE.value:
            # **租户被禁用** —— 403（不是 401）。
            #
            # 租户编码是**公开的业务标识**（登录表单里用户自己填的），
            # 「你的租户被停用了」是**可行动**的信息（找管理员），
            # 与「你的口令不对」不是一回事。
            raise PermissionDeniedError(
                "该租户当前不可用",
                details={"reason": "TENANT_NOT_ACTIVE", "status": tenant.status},
            )

        user = await self._users.find_credentials_by_username(
            session, tenant.id, username.strip()
        )
        if user is None:
            # **用户不存在** —— 同样要跑一次等价哈希（时序侧信道）。
            self._equalize_timing()
            raise AuthenticationError(
                _INVALID_CREDENTIALS_MESSAGE,
                details={"reason": "INVALID_CREDENTIALS"},
            )

        if user.status != UserStatus.ACTIVE.value:
            raise PermissionDeniedError(
                "该账号当前不可用",
                details={"reason": "ACCOUNT_NOT_ACTIVE", "status": user.status},
            )

        if not self._password_matches(password, user.password_hash):
            raise AuthenticationError(
                _INVALID_CREDENTIALS_MESSAGE,
                details={"reason": "INVALID_CREDENTIALS"},
            )

        roles = await self._user_roles.list_role_codes(
            session, tenant.id, user.id
        )

        await self._users.record_login(
            session, tenant.id, user.id, at=datetime.now(UTC)
        )

        token = self._tokens.issue(user_id=user.id, tenant_id=tenant.id)

        return LoginResult(
            access_token=token,
            expires_in=self._tokens.ttl_seconds,
            user_id=user.id,
            tenant_id=tenant.id,
            display_name=self._display_name(user),
            roles=tuple(roles),
        )

    @staticmethod
    def _equalize_timing() -> None:
        """跑一次**等价**的口令哈希，把「用户/租户不存在」的耗时拉平。

        **为什么** —— 「用户不存在」路径若直接返回，响应时间显著短于
        「口令错误」路径（后者要走一遍 PBKDF2）—— 那是一条**时序侧信道**，
        足以枚举出「哪些用户名存在」，与「错误文案统一」是同一件事的两面。

        **代价** —— 用户不存在时也要付一次 PBKDF2 的时间。
        这是**刻意的**：它换来的是「无法用响应时间区分用户是否存在」。
        """
        hash_password("占位口令", iterations=_TIMING_EQUALIZER_ITERATIONS)

    def _password_matches(self, password: str, password_hash: str | None) -> bool:
        """口令是否与库里的哈希匹配。

        **哈希为空 ⇒ 不匹配** —— 没有口令哈希的用户**不能**用本地口令登录
        （例如外部 IdP 同步进来的用户）。**不抛异常** ——
        「没有口令」不是错误状态，是「这条路走不通」。
        """
        if not password_hash:
            return False
        return verify_password(password, password_hash)

    @staticmethod
    def _display_name(user: UserCredentialsRecord) -> str:
        """取显示名 —— 缺失时回落到登录名。"""
        if user.display_name.strip():
            return user.display_name
        return user.username
