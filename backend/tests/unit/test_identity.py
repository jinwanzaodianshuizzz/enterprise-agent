"""身份提供方的单元测试（Phase 1.0 · EA-1000-T11）。"""

from __future__ import annotations

import dataclasses

import pytest

from enterprise_agent.application.api.exceptions import (
    DependencyUnavailableError,
    status_for_exception,
)
from enterprise_agent.application.iam.identity import (
    AuthenticatedIdentity,
    IdentityProvider,
    IdentityUnavailableError,
    StaticDevelopmentIdentity,
)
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
