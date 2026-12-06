"""登录端点与令牌身份的集成测试（Phase 1.1 · ADR-0037 · 票据 EA-1110-T07 / T08）。

**进程内 ASGI 调用**（既有 ``tests/_support/asgi.py``）—— 不起 uvicorn、
不占端口。

**真数据库** —— 登录要查租户、查用户、查角色、写 ``last_login_at``，
替身证明不了任何事。用**用例级独立临时库**（``standalone_session_factory``）。

覆盖 ADR-0037 D8 的错误契约与 D7 的「令牌身份回查数据库」语义。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.iam.auth_service import AuthService
from enterprise_agent.application.iam.models import UserStatus
from enterprise_agent.application.iam.password import hash_password
from enterprise_agent.application.iam.repository import (
    RoleRepository,
    TenantRepository,
    UserRepository,
    UserRoleRepository,
)
from enterprise_agent.application.iam.token_identity import (
    CompositeIdentityProvider,
    TokenIdentityProvider,
)
from enterprise_agent.application.iam.tokens import TokenIssuer
from enterprise_agent.harness.engine.agent_engine import AgentExecutionResult
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.integration.llm.contracts import TokenUsage

from ..._support.asgi import asgi_client
from ..database.orm_fixtures import engine_url

pytestmark = pytest.mark.integration

_登录路径 = "/api/v1/auth/login"
_执行路径 = "/api/v1/agent/execute"

_密钥 = "k" * 40
_签发方 = "enterprise-agent-test"
_测试口令 = "演示口令-仅测试用"


class 假引擎:
    """记录执行上下文的假引擎。"""

    def __init__(self) -> None:
        self.收到的上下文: list[Any] = []

    async def execute(self, execution_context: Any, query: str) -> AgentExecutionResult:
        self.收到的上下文.append(execution_context)
        return AgentExecutionResult(
            answer="答复",
            model="fake-model",
            usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            finish_reason="stop",
        )


@pytest_asyncio.fixture
async def 登录环境(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    initialized_database: dict[str, str],
) -> dict[str, Any]:
    """造出可登录的租户 / 用户 / 角色，并返回应用装配所需的一切。"""
    租户仓储 = TenantRepository()
    用户仓储 = UserRepository()
    角色仓储 = RoleRepository()
    关联仓储 = UserRoleRepository()

    async with standalone_session_factory() as 会话:
        租户 = await 租户仓储.create(会话, code="acme", name="Acme 公司")
        用户 = await 用户仓储.create(
            会话,
            tenant_id=租户.id,
            username="alice",
            display_name="爱丽丝",
            password_hash=hash_password(_测试口令, iterations=1000),
            status=UserStatus.ACTIVE.value,
        )
        禁用用户 = await 用户仓储.create(
            会话,
            tenant_id=租户.id,
            username="mallory",
            display_name="禁用账号",
            password_hash=hash_password(_测试口令, iterations=1000),
            status=UserStatus.DISABLED.value,
        )
        禁用租户 = await 租户仓储.create(
            会话, code="disabled-tenant", name="已停用的租户", status="DISABLED"
        )
        await 用户仓储.create(
            会话,
            tenant_id=禁用租户.id,
            username="bob",
            display_name="鲍勃",
            password_hash=hash_password(_测试口令, iterations=1000),
            status=UserStatus.ACTIVE.value,
        )
        角色 = await 角色仓储.create(
            会话, tenant_id=租户.id, code="tenant_admin", name="租户管理员"
        )
        await 关联仓储.create(
            会话, user_id=用户.id, role_id=角色.id, tenant_id=租户.id
        )
        await 会话.commit()

    return {
        "factory": standalone_session_factory,
        "disabled_tenant_id": 禁用租户.id,
        "dsn": engine_url(initialized_database["url"]).render_as_string(
            hide_password=False
        ),
        "tenant_id": 租户.id,
        "user_id": 用户.id,
        "disabled_user_id": 禁用用户.id,
    }


async def _应用(环境: dict[str, Any], *, 带开发态身份: bool = False) -> FastAPI:
    """构造装配了真登录服务与真令牌身份的应用实例（**不进入 lifespan**）。

    **数据库资源要单独装配** —— 登录端点要拿会话工厂（写 ``last_login_at``），
    而 lifespan 不进 ⇒ ``app.state.database`` 得自己挂上。
    """
    配置 = Settings(
        environment="development",
        database_url=环境["dsn"],
        auth_token_secret=_密钥,
        auth_token_issuer=_签发方,
        auth_token_ttl_seconds=3600,
        dev_identity_tenant_id="dev-tenant" if 带开发态身份 else "",
        dev_identity_user_id="dev-user" if 带开发态身份 else "",
    )
    应用 = create_app(配置)

    数据库资源 = DatabaseResource(配置)
    await 数据库资源.start()
    应用.state.database = 数据库资源

    签发器 = TokenIssuer(secret=_密钥, issuer=_签发方, ttl_seconds=3600)
    应用.state.auth_service = AuthService(tokens=签发器)
    应用.state.identity_provider = CompositeIdentityProvider(
        token_provider=TokenIdentityProvider(
            tokens=签发器, session_factory=环境["factory"]
        )
    )
    应用.state.agent_engine = 假引擎()
    return 应用


# --------------------------------------------------------------------------------------
# 登录端点
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_正确凭据登录成功(登录环境: dict[str, Any]) -> None:
    """正确凭据 → 200 + 令牌 + 身份摘要。"""
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(
            _登录路径,
            json={"tenant_code": "acme", "username": "alice", "password": _测试口令},
        )

    assert 响应.status_code == 200
    载荷 = 响应.json()
    assert 载荷["token_type"] == "Bearer"
    assert 载荷["expires_in"] == 3600
    assert 载荷["user_id"] == str(登录环境["user_id"])
    assert 载荷["tenant_id"] == str(登录环境["tenant_id"])
    assert 载荷["display_name"] == "爱丽丝"
    assert 载荷["roles"] == ["tenant_admin"]
    assert 载荷["access_token"]


@pytest.mark.asyncio
async def test_错误口令与不存在用户与不存在租户同为401(登录环境: dict[str, Any]) -> None:
    """三种凭据错误 → **同一 401**（不区分原因）。"""
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        for 请求体 in (
            {"tenant_code": "acme", "username": "alice", "password": "错误口令"},
            {"tenant_code": "acme", "username": "不存在", "password": _测试口令},
            {"tenant_code": "不存在", "username": "alice", "password": _测试口令},
        ):
            响应 = await 客户端.post(_登录路径, json=请求体)
            assert 响应.status_code == 401, f"{请求体} 应返回 401"
            错误 = 响应.json()["error"]
            assert 错误["code"] == "AUTHENTICATION_ERROR"
            assert 错误["category"] == "AUTHENTICATION_ERROR"


@pytest.mark.asyncio
async def test_缺字段返回422(登录环境: dict[str, Any]) -> None:
    """缺字段 → **422**（请求参数校验失败）。"""
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_登录路径, json={"tenant_code": "acme"})

    assert 响应.status_code == 422


@pytest.mark.asyncio
async def test_被禁用的账号返回403(登录环境: dict[str, Any]) -> None:
    """用户 ``DISABLED`` → **403**（凭据对，账号不可用）。"""
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(
            _登录路径,
            json={"tenant_code": "acme", "username": "mallory", "password": _测试口令},
        )

    assert 响应.status_code == 403


# --------------------------------------------------------------------------------------
# 令牌身份
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_带令牌执行时身份来自令牌(登录环境: dict[str, Any]) -> None:
    """带合法令牌访问 ``agent/execute`` ⇒ 身份来自**令牌**。"""
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        登录 = await 客户端.post(
            _登录路径,
            json={"tenant_code": "acme", "username": "alice", "password": _测试口令},
        )
        令牌 = 登录.json()["access_token"]

        响应 = await 客户端.post(
            _执行路径,
            json={"query": "你好"},
            headers={"Authorization": f"Bearer {令牌}"},
        )

    assert 响应.status_code == 200
    上下文 = 应用.state.agent_engine.收到的上下文[0]
    assert 上下文.user_id == str(登录环境["user_id"])
    assert 上下文.tenant_id == str(登录环境["tenant_id"])
    assert tuple(上下文.roles) == ("tenant_admin",)


@pytest.mark.asyncio
async def test_篡改令牌被拒(登录环境: dict[str, Any]) -> None:
    """签名被篡改的令牌 → **401**。"""
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(
            _执行路径,
            json={"query": "你好"},
            headers={"Authorization": "Bearer not-a-valid-token"},
        )

    assert 响应.status_code == 401


@pytest.mark.asyncio
async def test_无令牌且无开发态身份时401(登录环境: dict[str, Any]) -> None:
    """既无令牌、又无开发态身份 ⇒ **401**（凭据问题，不是依赖问题）。"""
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": "你好"})

    assert 响应.status_code == 401


@pytest.mark.asyncio
async def test_禁用用户后其未过期令牌立即失效(登录环境: dict[str, Any]) -> None:
    """禁用用户 ⇒ 其**未过期**的令牌立即失效 ⇒ **403**。

    这是「每次解析令牌都回查数据库」的直接后果（ADR-0037 D7）。
    """
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        登录 = await 客户端.post(
            _登录路径,
            json={"tenant_code": "acme", "username": "alice", "password": _测试口令},
        )
        令牌 = 登录.json()["access_token"]

        # 把用户禁用 —— 令牌**还没过期**。
        用户仓储 = UserRepository()
        async with 登录环境["factory"]() as 会话:
            await 用户仓储.update_status(
                会话,
                登录环境["tenant_id"],
                登录环境["user_id"],
                to_status=UserStatus.DISABLED.value,
            )
            await 会话.commit()

        响应 = await 客户端.post(
            _执行路径,
            json={"query": "你好"},
            headers={"Authorization": f"Bearer {令牌}"},
        )

    assert 响应.status_code == 403


@pytest.mark.asyncio
async def test_令牌身份不存在时返回401(登录环境: dict[str, Any]) -> None:
    """令牌里的用户已被删除 ⇒ **401**。"""
    应用 = await _应用(登录环境)
    签发器 = TokenIssuer(secret=_密钥, issuer=_签发方, ttl_seconds=3600)
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=登录环境["tenant_id"])

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(
            _执行路径,
            json={"query": "你好"},
            headers={"Authorization": f"Bearer {令牌}"},
        )

    assert 响应.status_code == 401


@pytest.mark.asyncio
async def test_租户被禁用时返回403(登录环境: dict[str, Any]) -> None:
    """租户被停用 ⇒ **403**（租户编码是公开标识，信息可行动）。

    「凭据无效」与「凭据有效但当前不可用」是**两件不同的事**
    （ADR-0037 D8）—— 运维排障需要区分。
    """
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(
            _登录路径,
            json={
                "tenant_code": "disabled-tenant",
                "username": "bob",
                "password": _测试口令,
            },
        )

    assert 响应.status_code == 403
    错误 = 响应.json()["error"]
    assert 错误["code"] == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_凭据错误的details不区分失败阶段(登录环境: dict[str, Any]) -> None:
    """``details`` **不得**带失败阶段 —— 它会泄露「哪一步没过」。

    「租户不存在」/「用户不存在」/「口令错误」共用同一条 401；
    ``details`` 里若带 ``stage``，非生产环境（``include_error_details``
    为真）就会把它返回给调用方 —— 那等于重新打开了用户名枚举的口子。
    """
    应用 = await _应用(登录环境)

    async with asgi_client(应用) as 客户端:
        for 请求体 in (
            {"tenant_code": "acme", "username": "alice", "password": "错误口令"},
            {"tenant_code": "acme", "username": "不存在", "password": _测试口令},
            {"tenant_code": "不存在", "username": "alice", "password": _测试口令},
        ):
            响应 = await 客户端.post(_登录路径, json=请求体)
            assert 响应.status_code == 401
            明细 = 响应.json()["error"].get("details") or {}
            assert "stage" not in 明细, f"{请求体} 的 details 泄露了失败阶段"
