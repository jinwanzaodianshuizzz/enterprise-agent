"""身份提供方的单元测试（Phase 1.0 · EA-1000-T11）。"""

from __future__ import annotations

import dataclasses

import pytest

from enterprise_agent.application.api.exceptions import (
    AuthenticationError,
    DependencyUnavailableError,
    status_for_exception,
)
from enterprise_agent.application.iam.identity import (
    AuthenticatedIdentity,
    IdentityProvider,
    IdentityUnavailableError,
    StaticDevelopmentIdentity,
)
from enterprise_agent.application.iam.token_identity import CompositeIdentityProvider
from enterprise_agent.infrastructure.config.settings import Settings

pytestmark = pytest.mark.unit


def _配置(**覆盖: object) -> Settings:
    """构造一份进程配置。"""
    基础: dict[str, object] = {
        "dev_identity_tenant_id": "t-1",
        "dev_identity_user_id": "u-1",
        "dev_identity_roles": ["admin", "auditor"],
    }
    基础.update(覆盖)
    return Settings(**基础)  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# 协议
# --------------------------------------------------------------------------------------


def test_协议成员集不过度抽象() -> None:
    """``IdentityProvider`` 的公开成员**恰为** ``current_identity``。"""
    公开成员 = {
        名称
        for 名称 in dir(IdentityProvider)
        if not 名称.startswith("_") and callable(getattr(IdentityProvider, 名称, None))
    }

    assert 公开成员 == {"current_identity"}


def test_静态实现满足协议() -> None:
    """静态实现满足协议 —— 将来换实现不改调用方。"""
    assert isinstance(StaticDevelopmentIdentity(_配置()), IdentityProvider)


# --------------------------------------------------------------------------------------
# 静态开发态身份
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_静态身份从配置读取() -> None:
    """租户 / 用户 / 角色从配置读取；**权限恒为空集**。"""
    提供方 = StaticDevelopmentIdentity(_配置())

    身份 = await 提供方.current_identity()

    assert 身份.tenant_id == "t-1"
    assert 身份.user_id == "u-1"
    assert 身份.roles == ("admin", "auditor")
    assert 身份.permissions == ()


@pytest.mark.asyncio
async def test_未配置时抛身份不可用异常() -> None:
    """未配置开发态身份 → :class:`IdentityUnavailableError`。"""
    提供方 = StaticDevelopmentIdentity(_配置(dev_identity_tenant_id="", dev_identity_user_id=""))

    with pytest.raises(IdentityUnavailableError):
        await 提供方.current_identity()


@pytest.mark.asyncio
async def test_半个身份不算已配置() -> None:
    """只有租户或只有用户 → 同样算「未配置」—— 半个身份没有意义。"""
    for 覆盖 in (
        {"dev_identity_user_id": ""},
        {"dev_identity_tenant_id": ""},
    ):
        提供方 = StaticDevelopmentIdentity(_配置(**覆盖))

        assert not 提供方.is_configured
        with pytest.raises(IdentityUnavailableError):
            await 提供方.current_identity()


# --------------------------------------------------------------------------------------
# 错误契约
# --------------------------------------------------------------------------------------


def test_身份不可用异常映射503() -> None:
    """身份不可用 → **HTTP 503**（不是 500）。"""
    异常 = IdentityUnavailableError("身份提供方未装配")

    assert status_for_exception(异常) == 503
    assert 异常.code == "DEPENDENCY_UNAVAILABLE"
    assert 异常.category.value == "UPSTREAM_ERROR"


def test_身份不可用异常是依赖不可用错误() -> None:
    """继承既有的依赖不可用异常 —— 不新增 HTTP 层异常类型。"""
    assert issubclass(IdentityUnavailableError, DependencyUnavailableError)


@pytest.mark.asyncio
async def test_未装配与未配置的理由可区分() -> None:
    """「未装配」与「未配置」**理由文本可区分** —— 诊断含义不同。"""
    未配置 = IdentityUnavailableError(
        "身份提供方未配置开发态身份，相关能力当前不可用",
        details={"reason": "dev_identity_not_configured"},
    )
    未装配 = DependencyUnavailableError(
        "身份提供方未装配，相关能力当前不可用",
        details={"reason": "identity_provider_not_assembled"},
    )

    assert 未配置.message != 未装配.message
    assert 未配置.details["reason"] != 未装配.details["reason"]


def test_身份对象不可变() -> None:
    """身份对象不可变 —— 执行途中不会被改写。"""
    身份 = AuthenticatedIdentity(tenant_id="t", user_id="u")

    with pytest.raises(dataclasses.FrozenInstanceError):
        身份.tenant_id = "x"  # type: ignore[misc]


# --------------------------------------------------------------------------------------
# 组 4 · 令牌身份与组合身份（Phase 1.1 · ADR-0037 D6 / D7）
# --------------------------------------------------------------------------------------


class _假令牌提供方:
    """记录收到的 Bearer 令牌的身份提供方。"""

    def __init__(self, 身份: AuthenticatedIdentity | None = None) -> None:
        self.身份 = 身份 or AuthenticatedIdentity(
            tenant_id="t-2", user_id="u-2", roles=("reader",), permissions=()
        )
        self.收到的令牌: list[str | None] = []

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        self.收到的令牌.append(bearer_token)
        return self.身份


@pytest.mark.asyncio
async def test_组合身份有令牌时走令牌() -> None:
    """带 Bearer 令牌 ⇒ **走令牌身份**（优先于开发态身份）。"""
    令牌方 = _假令牌提供方()
    开发方 = _假令牌提供方(
        AuthenticatedIdentity(tenant_id="t-1", user_id="u-1", roles=(), permissions=())
    )
    组合 = CompositeIdentityProvider(
        token_provider=令牌方,  # type: ignore[arg-type]
        development_provider=开发方,  # type: ignore[arg-type]
    )

    身份 = await 组合.current_identity("令牌值")

    assert 身份.tenant_id == "t-2"
    assert 令牌方.收到的令牌 == ["令牌值"]
    assert 开发方.收到的令牌 == [], "有令牌时不应走开发态身份"


@pytest.mark.asyncio
async def test_组合身份无令牌时回退开发态身份() -> None:
    """没带令牌 ⇒ 回退到开发态身份。"""
    令牌方 = _假令牌提供方()
    开发方 = _假令牌提供方(
        AuthenticatedIdentity(tenant_id="t-1", user_id="u-1", roles=(), permissions=())
    )
    组合 = CompositeIdentityProvider(
        token_provider=令牌方,  # type: ignore[arg-type]
        development_provider=开发方,  # type: ignore[arg-type]
    )

    身份 = await 组合.current_identity(None)

    assert 身份.tenant_id == "t-1"
    assert 令牌方.收到的令牌 == []


@pytest.mark.asyncio
async def test_组合身份两者都没有时401() -> None:
    """既无令牌身份、又无开发态身份 ⇒ **401**（不是 503）。

    「没有凭据」是**凭据问题**，不是依赖问题。
    """
    组合 = CompositeIdentityProvider()

    with pytest.raises(AuthenticationError) as 异常信息:
        await 组合.current_identity(None)

    assert 异常信息.value.http_status_code == 401


@pytest.mark.asyncio
async def test_组合身份只有开发态身份时无令牌也可用() -> None:
    """只装配了开发态身份 ⇒ 无令牌也能拿到身份（开发态的既有行为）。"""
    开发方 = _假令牌提供方(
        AuthenticatedIdentity(tenant_id="t-1", user_id="u-1", roles=(), permissions=())
    )
    组合 = CompositeIdentityProvider(development_provider=开发方)  # type: ignore[arg-type]

    身份 = await 组合.current_identity(None)

    assert 身份.tenant_id == "t-1"


@pytest.mark.asyncio
async def test_静态身份忽略令牌参数() -> None:
    """开发态身份**忽略** ``bearer_token`` —— 它是写死的。"""
    提供方 = StaticDevelopmentIdentity(
        _配置(dev_identity_tenant_id="t-1", dev_identity_user_id="u-1")
    )

    身份 = await 提供方.current_identity("令牌值")

    assert 身份.tenant_id == "t-1"


@pytest.mark.asyncio
async def test_组合身份带令牌但无令牌来源时401() -> None:
    """带了令牌却**没有**令牌身份来源 ⇒ **401**，**不静默回退**到开发态身份。

    回退意味着「客户端递了凭据，服务端却拿另一个身份替他办事」——
    与「身份由服务端注入」这条纪律相悖（CLAUDE.md §4 红线 6）。
    """
    开发方 = _假令牌提供方(
        AuthenticatedIdentity(tenant_id="t-1", user_id="u-1", roles=(), permissions=())
    )
    组合 = CompositeIdentityProvider(development_provider=开发方)  # type: ignore[arg-type]

    with pytest.raises(AuthenticationError) as 异常信息:
        await 组合.current_identity("某个令牌")

    assert 异常信息.value.http_status_code == 401
    assert 异常信息.value.details["reason"] == "TOKEN_PROVIDER_UNAVAILABLE"
    assert 开发方.收到的令牌 == [], "带令牌时不得落到开发态身份"
