"""Task 创建端点的集成测试（Phase 2.0e · EA-2E0-T04 · 规格 §7）。

**进程内 ASGI 调用**（既有 ``tests/_support/asgi.py``）—— 不起 uvicorn、
不占端口。

**真数据库** —— Task / 消息 / Outbox 都要落库，要校验外键、唯一约束与
**事务原子性**，替身证明不了任何事。用**用例级独立临时库**
（``standalone_session_factory``）。

覆盖规格 §7 的**完整对外契约**：202 响应形态、幂等、错误码、
身份纪律、同事务三行。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 导入即把业务表登记进共享 MetaData。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.config.models import (
    AgentConfig,
    ConfigRevision,
    ConfigScope,
    ConfigSnapshot,
    ConfigStatus,
    ConfigType,
)
from enterprise_agent.application.config.repository import ConfigSnapshotRepository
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
from enterprise_agent.application.runtime_components import assemble_runtime_components
from enterprise_agent.application.services.task_service import TaskService
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.message.models import AgentMessage
from enterprise_agent.runtime.outbox.models import OutboxEvent
from enterprise_agent.runtime.session.models import AgentSession
from enterprise_agent.runtime.task.models import AgentTask

from ..._support.asgi import asgi_client
from ..database.orm_fixtures import engine_url

pytestmark = [pytest.mark.integration, pytest.mark.contract]

_登录路径 = "/api/v1/auth/login"
_任务路径 = "/api/v1/sessions/{session_id}/tasks"

_密钥 = "k" * 40
_签发方 = "enterprise-agent-test"
_测试口令 = "演示口令-仅测试用"


# --------------------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------------------


async def _建配置链(session: AsyncSession, *, 租户id: uuid.UUID) -> ConfigSnapshot:
    """造出**已发布**的配置三级链。"""
    配置 = AgentConfig(
        tenant_id=None,
        scope=ConfigScope.GLOBAL.value,
        config_type=ConfigType.AGENT_RUNTIME.value,
        name=f"集成测试配置-{uuid.uuid4().hex[:8]}",
        status=ConfigStatus.PUBLISHED.value,
    )
    session.add(配置)
    await session.flush()

    修订 = ConfigRevision(
        config_id=配置.id,
        revision_no=1,
        config_content={"model_name": "fake-model"},
        status=ConfigStatus.PUBLISHED.value,
        published_at=datetime.now(UTC),
    )
    session.add(修订)
    await session.flush()

    快照 = ConfigSnapshot(
        tenant_id=租户id,
        config_id=配置.id,
        revision_id=修订.id,
        config_version=1,
        config_content={"model_name": "fake-model"},
        content_hash="hash-" + uuid.uuid4().hex[:16],
        published_at=datetime.now(UTC),
    )
    session.add(快照)
    await session.flush()
    return 快照


@pytest_asyncio.fixture
async def 任务环境(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    initialized_database: dict[str, str],
) -> dict[str, Any]:
    """造出租户 / 用户 / 已发布配置链 / 会话。"""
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
        会话行 = AgentSession(
            tenant_id=租户.id,
            thread_id=uuid.uuid4(),
            title="测试会话",
            created_by=用户.id,
        )
        会话.add(会话行)
        await _建配置链(会话, 租户id=租户.id)
        await 会话.commit()

    return {
        "factory": standalone_session_factory,
        "dsn": engine_url(initialized_database["url"]).render_as_string(
            hide_password=False
        ),
        "tenant_id": 租户.id,
        "user_id": 用户.id,
        "other_user_id": 另一个用户.id,
        "session_id": 会话行.id,
    }


async def _应用(环境: dict[str, Any]) -> FastAPI:
    """构造装配了真 Task 服务的应用实例（**不进入 lifespan**）。"""
    配置 = Settings(
        environment="development",
        database_url=环境["dsn"],
        auth_token_secret=_密钥,
        auth_token_issuer=_签发方,
        auth_token_ttl_seconds=3600,
        dev_identity_tenant_id="",
        dev_identity_user_id="",
        agent_max_query_length=50,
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
    应用.state.identity_provider = 身份提供方
    应用.state.auth_service = AuthService(tokens=签发器)

    运行时组件 = assemble_runtime_components(环境["factory"])
    应用.state.runtime_components = 运行时组件
    应用.state.task_service = TaskService(
        session_factory=环境["factory"],
        identity_provider=身份提供方,
        tasks=运行时组件.task_manager,
        messages=MessageManager(),
        sessions=运行时组件.session_manager,
        configs=ConfigSnapshotRepository(),
    )
    return 应用


async def _令牌(客户端: Any, *, 用户名: str = "alice") -> str:
    """登录换取令牌。"""
    响应 = await 客户端.post(
        _登录路径,
        json={"tenant_code": "acme", "username": 用户名, "password": _测试口令},
    )
    assert 响应.status_code == 200, 响应.text
    return str(响应.json()["access_token"])


def _认证头(令牌: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {令牌}"}


async def _计数(session: AsyncSession, 模型: Any, **条件: Any) -> int:
    """统计满足条件的行数。"""
    语句 = select(func.count()).select_from(模型)
    for 字段, 值 in 条件.items():
        语句 = 语句.where(getattr(模型, 字段) == 值)
    结果 = await session.execute(语句)
    return int(结果.scalar_one())


# --------------------------------------------------------------------------------------
# 成功路径
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_返回202与四字段响应体(任务环境: dict[str, Any]) -> None:
    """**202** + ``{request_id, task_id, session_id, status}``（验收 A1）。"""
    应用 = await _应用(任务环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers=_认证头(令牌),
            json={"query": "帮我查一下上季度的付款记录"},
        )

    assert 响应.status_code == 202, 响应.text
    载荷 = 响应.json()
    assert set(载荷) == {"request_id", "task_id", "session_id", "status"}
    assert 载荷["task_id"]
    assert 载荷["session_id"] == str(任务环境["session_id"])
    assert 载荷["status"] == "QUEUED"


@pytest.mark.asyncio
async def test_同事务落三行(任务环境: dict[str, Any]) -> None:
    """**同一个事务**落三行：user 消息 + Task + Outbox 事件（验收 A2）。"""
    应用 = await _应用(任务环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers=_认证头(令牌),
            json={"query": "帮我查一下上季度的付款记录"},
        )
    assert 响应.status_code == 202, 响应.text
    任务id = uuid.UUID(响应.json()["task_id"])

    async with 任务环境["factory"]() as 会话:
        assert await _计数(会话, AgentTask, id=任务id) == 1
        assert await _计数(会话, AgentMessage, task_id=任务id) == 1
        assert await _计数(会话, OutboxEvent, aggregate_id=任务id) == 1

        消息 = (
            await 会话.execute(select(AgentMessage).where(AgentMessage.task_id == 任务id))
        ).scalars().one()
        assert 消息.role == "user"
        # **user 消息的 ``run_id`` 为 NULL** —— Run 由 Worker 执行时创建。
        assert 消息.run_id is None


@pytest.mark.asyncio
async def test_请求体带身份字段被忽略(任务环境: dict[str, Any]) -> None:
    """请求体携带身份字段 ⇒ **不报错、也不生效**。"""
    应用 = await _应用(任务环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers=_认证头(令牌),
            json={
                "query": "查付款记录",
                "tenant_id": str(uuid.uuid4()),
                "user_id": str(uuid.uuid4()),
            },
        )

    assert 响应.status_code == 202, 响应.text

    async with 任务环境["factory"]() as 会话:
        任务 = (await 会话.execute(select(AgentTask))).scalars().one()
        assert 任务.tenant_id == 任务环境["tenant_id"]
        assert 任务.user_id == 任务环境["user_id"]


# --------------------------------------------------------------------------------------
# 幂等
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_同键重复提交只产生一份(任务环境: dict[str, Any]) -> None:
    """同一个 ``Idempotency-Key`` 重复提交 → **一份**（验收 A4）。"""
    应用 = await _应用(任务环境)
    键 = str(uuid.uuid4())

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        头 = {**_认证头(令牌), "Idempotency-Key": 键}
        第一次 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers=头,
            json={"query": "查付款记录"},
        )
        第二次 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers=头,
            json={"query": "查付款记录"},
        )

    assert 第一次.status_code == 202, 第一次.text
    assert 第二次.status_code == 202, 第二次.text
    # **同一个 ``task_id``** —— 幂等命中与首次**同形**。
    assert 第二次.json()["task_id"] == 第一次.json()["task_id"]

    async with 任务环境["factory"]() as 会话:
        assert await _计数(会话, AgentTask) == 1
        assert await _计数(会话, AgentMessage) == 1
        assert await _计数(会话, OutboxEvent) == 1


@pytest.mark.asyncio
async def test_幂等键命中另一个会话报冲突(任务环境: dict[str, Any]) -> None:
    """幂等键命中**另一个会话**的 Task → **400** ``TASK_IDEMPOTENCY_CONFLICT``。"""
    应用 = await _应用(任务环境)
    键 = str(uuid.uuid4())

    async with 任务环境["factory"]() as 会话:
        另一个会话 = AgentSession(
            tenant_id=任务环境["tenant_id"],
            thread_id=uuid.uuid4(),
            title="另一个会话",
            created_by=任务环境["user_id"],
        )
        会话.add(另一个会话)
        await 会话.commit()
        另一个会话id = 另一个会话.id

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        头 = {**_认证头(令牌), "Idempotency-Key": 键}
        第一次 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers=头,
            json={"query": "查付款记录"},
        )
        第二次 = await 客户端.post(
            _任务路径.format(session_id=另一个会话id),
            headers=头,
            json={"query": "查付款记录"},
        )

    assert 第一次.status_code == 202, 第一次.text
    assert 第二次.status_code == 400, 第二次.text
    assert 第二次.json()["error"]["code"] == "TASK_IDEMPOTENCY_CONFLICT"


@pytest.mark.asyncio
async def test_非法幂等键返回400(任务环境: dict[str, Any]) -> None:
    """``Idempotency-Key`` 非法 → **400** ``VALIDATION_ERROR``（验收 A3）。"""
    应用 = await _应用(任务环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers={**_认证头(令牌), "Idempotency-Key": "not-a-uuid"},
            json={"query": "查付款记录"},
        )

    assert 响应.status_code == 400, 响应.text
    信封 = 响应.json()["error"]
    assert 信封["code"] == "VALIDATION_ERROR"
    assert 信封["category"] == "VALIDATION_ERROR"
    assert 信封["request_id"]


# --------------------------------------------------------------------------------------
# 错误路径
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_会话不可见返回404(任务环境: dict[str, Any]) -> None:
    """越权访问他人会话 → **404** ``RESOURCE_NOT_FOUND``（验收 A6）。"""
    应用 = await _应用(任务环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端, 用户名="bob")
        响应 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers=_认证头(令牌),
            json={"query": "查付款记录"},
        )

    assert 响应.status_code == 404, 响应.text
    assert 响应.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


@pytest.mark.asyncio
async def test_无快照租户返回503(任务环境: dict[str, Any]) -> None:
    """本租户无已发布快照 → **503**（验收 A7）。"""
    应用 = await _应用(任务环境)

    async with 任务环境["factory"]() as 会话:
        await 会话.execute(
            delete(ConfigSnapshot).where(
                ConfigSnapshot.tenant_id == 任务环境["tenant_id"]
            )
        )
        await 会话.commit()

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers=_认证头(令牌),
            json={"query": "查付款记录"},
        )

    assert 响应.status_code == 503, 响应.text
    信封 = 响应.json()["error"]
    assert 信封["code"] == "DEPENDENCY_UNAVAILABLE"
    assert 信封["category"] == "UPSTREAM_ERROR"


@pytest.mark.asyncio
async def test_空query返回400(任务环境: dict[str, Any]) -> None:
    """``query`` 为空 / 纯空白 → **400** ``VALIDATION_ERROR``。"""
    应用 = await _应用(任务环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        for 载荷 in ({"query": ""}, {"query": "   "}, {}):
            响应 = await 客户端.post(
                _任务路径.format(session_id=任务环境["session_id"]),
                headers=_认证头(令牌),
                json=载荷,
            )
            assert 响应.status_code == 400, f"{载荷} → {响应.text}"
            assert 响应.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_超长query返回400(任务环境: dict[str, Any]) -> None:
    """``query`` 超长 → **400**（上限取 ``EA_AGENT_MAX_QUERY_LENGTH``）。"""
    应用 = await _应用(任务环境)

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            headers=_认证头(令牌),
            json={"query": "x" * 51},
        )

    assert 响应.status_code == 400, 响应.text
    assert 响应.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_未带令牌返回401(任务环境: dict[str, Any]) -> None:
    """未带令牌 → **401**。"""
    应用 = await _应用(任务环境)

    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(
            _任务路径.format(session_id=任务环境["session_id"]),
            json={"query": "查付款记录"},
        )

    assert 响应.status_code == 401, 响应.text


# --------------------------------------------------------------------------------------
# 事务原子性
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_消息落库失败则三行都不落(任务环境: dict[str, Any]) -> None:
    """消息落库失败 → 事务回滚 → **三行都不落**（验收 A2 的回滚侧）。

    **注入一次失败** —— 让消息编排器在追加时抛错；
    事务随之回滚，Task 与 Outbox 事件也必须一起消失。
    """
    应用 = await _应用(任务环境)

    class 会炸的消息编排器(MessageManager):
        async def append_message(self, session: AsyncSession, **kwargs: Any) -> Any:
            raise RuntimeError("消息表炸了")

    运行时组件 = assemble_runtime_components(任务环境["factory"])
    应用.state.task_service = TaskService(
        session_factory=任务环境["factory"],
        identity_provider=应用.state.identity_provider,
        tasks=运行时组件.task_manager,
        messages=会炸的消息编排器(),
        sessions=运行时组件.session_manager,
        configs=ConfigSnapshotRepository(),
    )

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        with pytest.raises(RuntimeError):
            await 客户端.post(
                _任务路径.format(session_id=任务环境["session_id"]),
                headers=_认证头(令牌),
                json={"query": "查付款记录"},
            )

    async with 任务环境["factory"]() as 会话:
        assert await _计数(会话, AgentTask) == 0
        assert await _计数(会话, AgentMessage) == 0
        assert await _计数(会话, OutboxEvent) == 0
