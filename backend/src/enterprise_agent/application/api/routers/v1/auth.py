"""本地登录端点（Phase 1.1 · ADR-0037 D8）。

``POST {EA_API_PREFIX}/auth/login`` —— 用租户编码 + 登录名 + 口令换一枚令牌。

**请求体不含任何「以防万一」的身份字段** —— 与 ``POST /agent/execute``
同一纪律（``CLAUDE.md`` §4 红线 6）：客户端**连表达身份的字段都没有**。

**错误契约**（ADR-0037 D8）：

* 缺字段 / 类型不对 → **422**（请求参数校验失败）；
* 租户不存在 / 用户不存在 / 口令错误 → **同一 401**（不区分原因 ——
  区分即给攻击者用户名枚举的 oracle）；
* 用户 ``DISABLED`` / ``LOCKED`` → **403**；
* 令牌身份未启用 → **503**（部署形态，不是代码缺陷）。

**路由只做三件事**（``CLAUDE.md`` §6.1）：请求体校验 → 取依赖 → 调服务 →
转响应。**无认证业务逻辑**。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.api.deps import (
    get_auth_service,
    get_session_factory,
)
from enterprise_agent.application.iam.auth_service import AuthService
from enterprise_agent.infrastructure.database.session import transaction

router = APIRouter(tags=["v1"])

class LoginRequest(BaseModel):
    """登录请求体。

    **多余字段一律忽略**（``extra="ignore"``）—— 携带身份字段
    **不报错、也不生效**（与 ``POST /agent/execute`` 同一纪律）。
    """

    model_config = ConfigDict(extra="ignore")

    #: 租户编码 —— ``iam.tenant.code``（全局唯一）。
    #:
    #: **为什么必须带租户** —— ``iam.user`` 的用户名**只在租户内唯一**，
    #: 没有全局唯一的用户名。
    tenant_code: str
    #: 登录名（租户内唯一）。
    username: str
    #: 明文口令。
    password: str


@router.post(
    "/auth/login",
    summary="本地登录并签发令牌",
    response_description="访问令牌与身份摘要",
)
async def login(
    body: LoginRequest,
    # **B008 豁免**：`Depends(...)` 是 FastAPI 的标准依赖注入写法。
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),  # noqa: B008
) -> dict[str, Any]:
    """用租户编码 + 登录名 + 口令换一枚访问令牌。

    **成功（200）**：``{access_token, token_type, expires_in, user_id,
    tenant_id, display_name, roles}``。

    **失败**：统一错误信封 —— 状态码映射见 ADR-0037 D8。
    """
    # **事务边界由路由划定** —— 登录要写 ``last_login_at``，
    # 因此走写事务（``transaction``），不是只读会话。
    async with transaction(session_factory) as session:
        result = await auth_service.login(
            session,
            tenant_code=body.tenant_code,
            username=body.username,
            password=body.password,
        )

    return {
        "access_token": result.access_token,
        "token_type": "Bearer",
        "expires_in": result.expires_in,
        "user_id": str(result.user_id),
        "tenant_id": str(result.tenant_id),
        "display_name": result.display_name,
        "roles": list(result.roles),
    }


__all__ = ["LoginRequest", "router"]
