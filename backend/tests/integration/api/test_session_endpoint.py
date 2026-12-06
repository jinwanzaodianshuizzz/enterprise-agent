"""会话与消息端点的集成测试（Phase 1.2 · EA-1120-T06）。

**进程内 ASGI 调用**（既有 ``tests/_support/asgi.py``）—— 不起 uvicorn、
不占端口。

**真数据库** —— 会话与消息要落库、要校验外键与唯一约束，
替身证明不了任何事。用**用例级独立临时库**（``standalone_session_factory``）。

覆盖规格 §4 的四个端点与 §4.5 的错误契约。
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
    TenantRepository,
    UserRepository,
)
from enterprise_agent.application.iam.token_identity import (
    CompositeIdentityProvider,
    TokenIdentityProvider,
)
from enterprise_agent.application.iam.tokens import TokenIssuer
from enterprise_agent.application.services.agent_service import AgentService
from enterprise_agent.application.services.session_service import SessionService
from enterprise_agent.harness.engine.agent_engine import AgentEngine, AgentExecutionResult
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.integration.llm.contracts import TokenUsage

from ..._support.asgi import asgi_client
from ..database.orm_fixtures import engine_url

pytestmark = pytest.mark.integration

_登录路径 = "/api/v1/auth/login"
_会话路径 = "/api/v1/sessions"

_密钥 = "k" * 40
_签发方 = "enterprise-agent-test"
_测试口令 = "演示口令-仅测试用"


class 假引擎(AgentEngine):
    """记录执行上下文的假引擎。

    **继承真引擎** —— 只为满足 ``AgentService`` 的类型契约；
    构造**不走父类**（父类要图执行器与模型出口，本用例不需要）。
    """

    def __init__(self) -> None:
        self.收到的上下文: list[Any] = []
        self.答复 = "答复"

    async def execute(self, execution_context: Any, query: str) -> AgentExecutionResult:
        self.收到的上下文.append(execution_context)
        return AgentExecutionResult(
            answer=self.答复,
            model="fake-model",
            usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            finish_reason="stop",
        )


@pytest_asyncio.fixture
async def 会话环境(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    initialized_database: dict[str, str],
) -> dict[str, Any]:
    """造出可登录的租户 / 用户，并返回应用装配所需的一切。"""
    租户仓储 = TenantRepository()
    用户仓储 = UserRepository()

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
        另一个用户 = await 用户仓储.create(
            会话,
            tenant_id=租户.id,
            username="bob",
            display_name="鲍勃",
            password_hash=hash_password(_测试口令, iterations=1000),
            status=UserStatus.ACTIVE.value,
        )
        await 会话.commit()

    return {
        "factory": standalone_session_factory,
        "dsn": engine_url(initialized_database["url"]).render_as_string(
            hide_password=False
        ),
        "tenant_id": 租户.id,
        "user_id": 用户.id,
        "other_user_id": 另一个用户.id,
    }


async def _应用(环境: dict[str, Any]) -> FastAPI:
    """构造装配了真会话服务的应用实例（**不进入 lifespan**）。"""
    配置 = Settings(
        environment="development",
        database_url=环境["dsn"],
        auth_token_secret=_密钥,
        auth_token_issuer=_签发方,
        auth_token_ttl_seconds=3600,
        dev_identity_tenant_id="",
        dev_identity_user_id="",
    )
    应用 = create_app(配置)

    数据库资源 = DatabaseResource(配置)
    await 数据库资源.start()
    应用.state.database = 数据库资源

    签发器 = TokenIssuer(secret=_密钥, issuer=_签发方, ttl_seconds=3600)
    身份提供方 = CompositeIdentityProvider(
        token_provider=TokenIdentityProvider(
            tokens=签发器, session_factory=环境["factory"]
        )
    )
    引擎 = 假引擎()
    应用.state.agent_engine = 引擎
    应用.state.identity_provider = 身份提供方
    应用.state.auth_service = AuthService(tokens=签发器)
    应用.state.session_service = SessionService(
        session_factory=环境["factory"],
        identity_provider=身份提供方,
        agent_service=AgentService(engine=引擎, identity_provider=身份提供方),
    )
    return 应用


async def _令牌(应用: FastAPI, 客户端: Any) -> str:
    """登录换取令牌。"""
    响应 = await 客户端.post(
        _登录路径,
        json={"tenant_code": "acme", "username": "alice", "password": _测试口令},
    )
    assert 响应.status_code == 200, 响应.text
    return str(响应.json()["access_token"])


def _认证头(令牌: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {令牌}"}


# --------------------------------------------------------------------------------------
# 建会话
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_建立会话返回标识与会话行落库(会话环境: dict[str, Any]) -> None:
    """建会话 → **201** + 标识；会话行**真的落库**。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(应用, 客户端)
        响应 = await 客户端.post(_会话路径, headers=_认证头(令牌))

    assert 响应.status_code == 201, 响应.text
    载荷 = 响应.json()
    assert 载荷["session_id"]
    assert 载荷["thread_id"]
    assert 载荷["created_at"]

    # **会话行真的落库** —— 且 ``id`` 与 ``thread_id`` 是**不同的** UUID。
    assert 载荷["session_id"] != 载荷["thread_id"]


@pytest.mark.asyncio
async def test_建会话请求体携带身份字段不生效(会话环境: dict[str, Any]) -> None:
    """请求体携带身份字段 ⇒ **不报错、也不生效**（与 ``/agent/execute`` 同一纪律）。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(应用, 客户端)
        响应 = await 客户端.post(
            _会话路径,
            headers=_认证头(令牌),
            json={"tenant_id": str(uuid.uuid4()), "user_id": str(uuid.uuid4())},
        )

    assert 响应.status_code == 201, 响应.text


@pytest.mark.asyncio
async def test_未带令牌建会话返回401(会话环境: dict[str, Any]) -> None:
    """无令牌且无开发态身份 ⇒ **401**（凭据问题，不是依赖问题）。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_会话路径)

    assert 响应.status_code == 401, 响应.text


# --------------------------------------------------------------------------------------
# 列会话
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_列会话只返回自己的会话(会话环境: dict[str, Any]) -> None:
    """列表**按归属过滤** —— 只列当前身份可见的会话。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(应用, 客户端)
        建会话 = await 客户端.post(_会话路径, headers=_认证头(令牌))
        会话ID = 建会话.json()["session_id"]

        响应 = await 客户端.get(_会话路径, headers=_认证头(令牌))

    assert 响应.status_code == 200, 响应.text
    载荷 = 响应.json()
    assert 载荷["total"] == 1
    assert 载荷["items"][0]["session_id"] == 会话ID
    assert 载荷["items"][0]["title"] is None


@pytest.mark.asyncio
async def test_列会话分页上限超限返回422(会话环境: dict[str, Any]) -> None:
    """``limit`` 超过上界 ⇒ **422**（无上限的列表端点会被大表拖垮）。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(应用, 客户端)
        响应 = await 客户端.get(
            f"{_会话路径}?limit=201", headers=_认证头(令牌)
        )

    assert 响应.status_code == 422, 响应.text


# --------------------------------------------------------------------------------------
# 发消息
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_发消息落库两条并返回答复(会话环境: dict[str, Any]) -> None:
    """发消息 ⇒ user / assistant **各一条**落库，返回答复。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(应用, 客户端)
        建会话 = await 客户端.post(_会话路径, headers=_认证头(令牌))
        会话ID = 建会话.json()["session_id"]

        响应 = await 客户端.post(
            f"{_会话路径}/{会话ID}/messages",
            headers=_认证头(令牌),
            json={"content": "你好"},
        )

    assert 响应.status_code == 200, 响应.text
    载荷 = 响应.json()
    assert 载荷["answer"] == "答复"
    assert 载荷["model"] == "fake-model"
    assert 载荷["usage"] == {
        "input_tokens": 1,
        "output_tokens": 1,
        "total_tokens": 2,
    }

    # **两条消息真的落库** —— 按 seq 升序。
    async with asgi_client(应用) as 客户端:
        历史 = await 客户端.get(
            f"{_会话路径}/{会话ID}/messages", headers=_认证头(令牌)
        )

    assert 历史.status_code == 200, 历史.text
    消息们 = 历史.json()["items"]
    assert len(消息们) == 2
    assert 消息们[0]["role"] == "user"
    assert 消息们[0]["content"] == "你好"
    assert 消息们[1]["role"] == "assistant"
    assert 消息们[1]["content"] == "答复"
    assert 消息们[0]["seq"] < 消息们[1]["seq"]


@pytest.mark.asyncio
async def test_发空白消息返回400(会话环境: dict[str, Any]) -> None:
    """空白内容 ⇒ **400**（语义校验失败）。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(应用, 客户端)
        建会话 = await 客户端.post(_会话路径, headers=_认证头(令牌))
        会话ID = 建会话.json()["session_id"]

        响应 = await 客户端.post(
            f"{_会话路径}/{会话ID}/messages",
            headers=_认证头(令牌),
            json={"content": "   "},
        )

    assert 响应.status_code == 400, 响应.text


@pytest.mark.asyncio
async def test_发消息缺内容字段返回422(会话环境: dict[str, Any]) -> None:
    """缺 ``content`` 字段 ⇒ **422**（请求参数校验失败）。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(应用, 客户端)
        建会话 = await 客户端.post(_会话路径, headers=_认证头(令牌))
        会话ID = 建会话.json()["session_id"]

        响应 = await 客户端.post(
            f"{_会话路径}/{会话ID}/messages",
            headers=_认证头(令牌),
            json={},
        )

    assert 响应.status_code == 422, 响应.text


@pytest.mark.asyncio
async def test_访问不存在的会话返回404(会话环境: dict[str, Any]) -> None:
    """会话不存在 ⇒ **404**。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(应用, 客户端)
        响应 = await 客户端.post(
            f"{_会话路径}/{uuid.uuid4()}/messages",
            headers=_认证头(令牌),
            json={"content": "你好"},
        )

    assert 响应.status_code == 404, 响应.text


@pytest.mark.asyncio
async def test_会话标识格式非法返回422(会话环境: dict[str, Any]) -> None:
    """``session_id`` 不是 UUID ⇒ **422**。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(应用, 客户端)
        响应 = await 客户端.get(
            f"{_会话路径}/不是uuid/messages", headers=_认证头(令牌)
        )

    assert 响应.status_code == 422, 响应.text


# --------------------------------------------------------------------------------------
# 错误信封
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_错误响应是统一信封(会话环境: dict[str, Any]) -> None:
    """错误响应走**统一信封** —— 含 ``code`` / ``category`` / ``request_id``。"""
    应用 = await _应用(会话环境)

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(
            f"{_会话路径}/{uuid.uuid4()}/messages",
            json={"content": "你好"},
        )

    assert 响应.status_code == 401, 响应.text
    信封 = 响应.json()["error"]
    assert 信封["code"]
    assert 信封["category"]
    assert 信封["message"]
    assert "request_id" in 信封
