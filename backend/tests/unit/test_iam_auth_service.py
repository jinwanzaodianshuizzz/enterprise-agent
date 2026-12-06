"""登录服务的单元测试（Phase 1.1 · ADR-0037 D1 / D2 / D8 / D9 · 票据 EA-1110-T05）。

覆盖：

1. **正确凭据** → 签发令牌 + 记录登录时间 + 带出角色；
2. **租户 / 用户 / 口令任一错** → **同一 401**（不区分原因 ——
   区分即给攻击者用户名枚举的 oracle）；
3. **用户被禁用 / 锁定** → **403**；
4. **没有口令哈希的用户** → 401（本地口令这条路走不通）；
5. **令牌载荷与身份摘要**正确。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from enterprise_agent.application.api.exceptions import (
    AuthenticationError,
    PermissionDeniedError,
)
from enterprise_agent.application.iam.auth_service import AuthService
from enterprise_agent.application.iam.models import UserStatus
from enterprise_agent.application.iam.password import hash_password
from enterprise_agent.application.iam.repository import (
    TenantRecord,
    UserCredentialsRecord,
)
from enterprise_agent.application.iam.tokens import TokenIssuer

pytestmark = pytest.mark.unit

_密钥 = "k" * 40
_签发方 = "enterprise-agent-test"
_测试迭代次数 = 1000


class 假租户仓储:
    """``TenantRepository`` 的最小替身。"""

    def __init__(self, 记录: TenantRecord | None) -> None:
        self.记录 = 记录

    async def find_by_code(self, session: Any, code: str) -> TenantRecord | None:
        if self.记录 is None:
            return None
        return self.记录 if self.记录.code == code else None


class 假用户仓储:
    """``UserRepository`` 的最小替身。"""

    def __init__(self, 记录: UserCredentialsRecord | None) -> None:
        self.记录 = 记录
        self.登录记录: list[tuple[uuid.UUID, uuid.UUID, datetime]] = []

    async def find_credentials_by_username(
        self, session: Any, tenant_id: uuid.UUID, username: str
    ) -> UserCredentialsRecord | None:
        if self.记录 is None:
            return None
        if self.记录.tenant_id != tenant_id or self.记录.username != username:
            return None
        return self.记录

    async def record_login(
        self, session: Any, tenant_id: uuid.UUID, user_id: uuid.UUID, *, at: datetime
    ) -> bool:
        self.登录记录.append((tenant_id, user_id, at))
        return True


class 假角色仓储:
    """``UserRoleRepository`` 的最小替身。"""

    def __init__(self, 角色们: list[str]) -> None:
        self.角色们 = 角色们

    async def list_role_codes(
        self, session: Any, tenant_id: uuid.UUID, user_id: uuid.UUID
    ) -> list[str]:
        return list(self.角色们)


def _造租户记录(*, 状态: str = "ACTIVE") -> TenantRecord:
    """造一条租户记录。"""
    时刻 = datetime.now(UTC)
    return TenantRecord(
        id=uuid.uuid4(),
        code="acme",
        name="Acme 公司",
        status=状态,
        created_at=时刻,
        updated_at=时刻,
    )


def _造用户记录(
    *,
    租户: uuid.UUID,
    口令: str | None = "口令",
    状态: str = UserStatus.ACTIVE.value,
) -> UserCredentialsRecord:
    """造一条用户（认证用）记录。"""
    return UserCredentialsRecord(
        id=uuid.uuid4(),
        tenant_id=租户,
        username="alice",
        display_name="爱丽丝",
        password_hash=None if 口令 is None else hash_password(
            口令, iterations=_测试迭代次数
        ),
        status=状态,
    )


def _造服务(
    *,
    租户: TenantRecord | None,
    用户: UserCredentialsRecord | None,
    角色们: list[str] | None = None,
) -> tuple[AuthService, 假用户仓储]:
    """装配一个被测登录服务。"""
    用户仓储 = 假用户仓储(用户)
    服务 = AuthService(
        tokens=TokenIssuer(secret=_密钥, issuer=_签发方, ttl_seconds=3600),
        tenants=假租户仓储(租户),  # type: ignore[arg-type]
        users=用户仓储,  # type: ignore[arg-type]
        user_roles=假角色仓储(角色们 or []),  # type: ignore[arg-type]
    )
    return 服务, 用户仓储


# --------------------------------------------------------------------------------------
# 成功路径
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_正确凭据签发令牌并记录登录时间() -> None:
    """正确凭据 → 令牌 + ``last_login_at`` + 角色列表。"""
    租户 = _造租户记录()
    用户 = _造用户记录(租户=租户.id)
    服务, 用户仓储 = _造服务(租户=租户, 用户=用户, 角色们=["admin", "reader"])

    结果 = await 服务.login(
        None,  # type: ignore[arg-type]
        tenant_code="acme",
        username="alice",
        password="口令",
    )

    assert 结果.user_id == 用户.id
    assert 结果.tenant_id == 租户.id
    assert 结果.display_name == "爱丽丝"
    assert 结果.roles == ("admin", "reader")
    assert 结果.expires_in == 3600
    assert 结果.access_token
    assert len(用户仓储.登录记录) == 1
    assert 用户仓储.登录记录[0][1] == 用户.id


@pytest.mark.asyncio
async def test_签发的令牌可被解析() -> None:
    """签发的令牌必须能被自己的签发器解析回来。"""
    租户 = _造租户记录()
    用户 = _造用户记录(租户=租户.id)
    服务, _ = _造服务(租户=租户, 用户=用户)

    结果 = await 服务.login(
        None,  # type: ignore[arg-type]
        tenant_code="acme",
        username="alice",
        password="口令",
    )

    签发器 = TokenIssuer(secret=_密钥, issuer=_签发方, ttl_seconds=3600)
    载荷 = 签发器.decode(结果.access_token)
    assert 载荷.user_id == 用户.id
    assert 载荷.tenant_id == 租户.id


# --------------------------------------------------------------------------------------
# 失败路径
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_租户不存在时401() -> None:
    """租户不存在 → 401。"""
    服务, _ = _造服务(租户=None, 用户=None)

    with pytest.raises(AuthenticationError) as 异常信息:
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="不存在",
            username="alice",
            password="口令",
        )

    assert 异常信息.value.http_status_code == 401


@pytest.mark.asyncio
async def test_用户不存在时401() -> None:
    """用户不存在 → 401。"""
    租户 = _造租户记录()
    服务, _ = _造服务(租户=租户, 用户=None)

    with pytest.raises(AuthenticationError):
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="acme",
            username="不存在",
            password="口令",
        )


@pytest.mark.asyncio
async def test_口令错误时401() -> None:
    """口令错误 → 401。"""
    租户 = _造租户记录()
    用户 = _造用户记录(租户=租户.id)
    服务, _ = _造服务(租户=租户, 用户=用户)

    with pytest.raises(AuthenticationError):
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="acme",
            username="alice",
            password="错误口令",
        )


@pytest.mark.asyncio
async def test_三种凭据错误是同一条401() -> None:
    """租户错 / 用户错 / 口令错 → **同一状态码、同一错误码、同一文案**。

    分开就等于给攻击者一个**用户名枚举**的 oracle（ADR-0037 D8）。
    """
    租户 = _造租户记录()
    用户 = _造用户记录(租户=租户.id)

    文案们: set[str] = set()
    码们: set[str] = set()

    for 场景 in (
        ("不存在", "alice", "口令"),
        ("acme", "不存在", "口令"),
        ("acme", "alice", "错误口令"),
    ):
        服务, _ = _造服务(租户=租户, 用户=用户)
        with pytest.raises(AuthenticationError) as 异常信息:
            await 服务.login(
                None,  # type: ignore[arg-type]
                tenant_code=场景[0],
                username=场景[1],
                password=场景[2],
            )
        文案们.add(异常信息.value.message)
        码们.add(异常信息.value.code)

    assert len(文案们) == 1, f"三种错误的文案必须一致：{文案们}"
    assert len(码们) == 1, f"三种错误的错误码必须一致：{码们}"


@pytest.mark.asyncio
async def test_用户被禁用时403() -> None:
    """用户 ``DISABLED`` → **403**（凭据对，但账号不可用）。"""
    租户 = _造租户记录()
    用户 = _造用户记录(租户=租户.id, 状态=UserStatus.DISABLED.value)
    服务, _ = _造服务(租户=租户, 用户=用户)

    with pytest.raises(PermissionDeniedError) as 异常信息:
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="acme",
            username="alice",
            password="口令",
        )

    assert 异常信息.value.http_status_code == 403


@pytest.mark.asyncio
async def test_用户被锁定时403() -> None:
    """用户 ``LOCKED`` → 403。"""
    租户 = _造租户记录()
    用户 = _造用户记录(租户=租户.id, 状态=UserStatus.LOCKED.value)
    服务, _ = _造服务(租户=租户, 用户=用户)

    with pytest.raises(PermissionDeniedError):
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="acme",
            username="alice",
            password="口令",
        )


@pytest.mark.asyncio
async def test_没有口令哈希的用户登不进来() -> None:
    """口令哈希为空 → 401。

    「没有口令」不是错误状态，是「本地口令这条路走不通」
    （例如外部 IdP 同步进来的用户）。
    """
    租户 = _造租户记录()
    用户 = _造用户记录(租户=租户.id, 口令=None)
    服务, _ = _造服务(租户=租户, 用户=用户)

    with pytest.raises(AuthenticationError):
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="acme",
            username="alice",
            password="口令",
        )


# --------------------------------------------------------------------------------------
# 租户状态与时序侧信道
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_租户被禁用时403() -> None:
    """租户状态非 ``ACTIVE`` ⇒ **403**（租户编码是公开标识，信息可行动）。"""
    租户 = _造租户记录(状态="DISABLED")
    用户 = _造用户记录(租户=租户.id)
    服务, _ = _造服务(租户=租户, 用户=用户)

    with pytest.raises(PermissionDeniedError) as 异常信息:
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="acme",
            username="alice",
            password="口令",
        )

    assert 异常信息.value.http_status_code == 403
    assert 异常信息.value.details["reason"] == "TENANT_NOT_ACTIVE"


@pytest.mark.asyncio
async def test_用户不存在时也跑等价哈希拉平时序(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """「用户不存在」路径**必须**跑一次等价哈希 —— 否则响应时间可区分。

    「用户不存在」比「口令错误」快 ⇒ **时序侧信道** ⇒ 可枚举用户名。
    """
    调用次数: list[int] = []

    def _记录(password: str, *, iterations: int) -> str:
        调用次数.append(iterations)
        return "占位哈希"

    monkeypatch.setattr(
        "enterprise_agent.application.iam.auth_service.hash_password", _记录
    )

    租户 = _造租户记录()
    服务, _ = _造服务(租户=租户, 用户=None)

    with pytest.raises(AuthenticationError):
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="acme",
            username="不存在",
            password="口令",
        )

    assert 调用次数, "用户不存在时必须跑一次等价哈希拉平耗时"


@pytest.mark.asyncio
async def test_租户不存在时也跑等价哈希拉平时序(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """「租户不存在」路径同样要跑等价哈希。"""
    调用次数: list[int] = []

    def _记录(password: str, *, iterations: int) -> str:
        调用次数.append(iterations)
        return "占位哈希"

    monkeypatch.setattr(
        "enterprise_agent.application.iam.auth_service.hash_password", _记录
    )

    服务, _ = _造服务(租户=None, 用户=None)

    with pytest.raises(AuthenticationError):
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="不存在",
            username="alice",
            password="口令",
        )

    assert 调用次数, "租户不存在时必须跑一次等价哈希拉平耗时"


@pytest.mark.asyncio
async def test_凭据错误的details不区分失败阶段() -> None:
    """``details`` **不得**带 ``stage`` —— 它是给调用方看的，会泄露失败阶段。"""
    租户 = _造租户记录()
    用户 = _造用户记录(租户=租户.id)
    服务, _ = _造服务(租户=租户, 用户=用户)

    with pytest.raises(AuthenticationError) as 异常信息:
        await 服务.login(
            None,  # type: ignore[arg-type]
            tenant_code="acme",
            username="alice",
            password="错误口令",
        )

    assert "stage" not in 异常信息.value.details
    assert set(异常信息.value.details) == {"reason"}
