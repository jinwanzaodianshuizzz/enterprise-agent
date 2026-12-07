"""SSE 事件流端点与取消端点的集成测试。

（Phase 2.0c · 切片 C · EA-2C0-T05 / T06 · 规格 §11 / §12）

**进程内 ASGI 调用**（既有 ``tests/_support/asgi.py``）—— 不起 uvicorn、
不占端口。**真数据库** —— 事件落库、补发的游标语义、取消的状态机
都要真的过一遍数据库。

**为什么事件是「预置」而不是「现产生」** —— Worker 在另一个进程里跑；
端点这一侧要验的是**帧格式、补发语义、鉴权**，
这些用**预置的事件行**表达最直接（端到端的「Worker 真的发了事件」
由 ``tests/integration/rabbitmq/`` 的 Worker 链路用例承担）。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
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
from enterprise_agent.application.iam.repository import TenantRepository, UserRepository
from enterprise_agent.application.iam.token_identity import (
    CompositeIdentityProvider,
    TokenIdentityProvider,
)
from enterprise_agent.application.iam.tokens import TokenIssuer
from enterprise_agent.application.runtime_components import assemble_runtime_components
from enterprise_agent.application.services.event_stream_service import EventStreamService
from enterprise_agent.application.services.task_cancel_service import TaskCancelService
from enterprise_agent.application.services.task_service import TaskService
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.runtime.event.models import AgentEvent
from enterprise_agent.runtime.event.repository import EventRepository
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.session.models import AgentSession
from enterprise_agent.runtime.task.models import AgentTask, TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository

from ..._support.asgi import asgi_client
from ..database.orm_fixtures import engine_url

pytestmark = [pytest.mark.integration, pytest.mark.contract]

_登录路径 = "/api/v1/auth/login"
_任务路径 = "/api/v1/sessions/{session_id}/tasks"
_事件路径 = "/api/v1/sessions/{session_id}/tasks/{task_id}/events"
_取消路径 = "/api/v1/sessions/{session_id}/tasks/{task_id}/cancel"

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
        name=f"事件流测试配置-{uuid.uuid4().hex[:8]}",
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
async def 事件环境(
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
        会话行 = AgentSession(
            tenant_id=租户.id,
            thread_id=uuid.uuid4(),
            title="测试会话",
            created_by=用户.id,
        )
        会话.add(会话行)
        快照 = await _建配置链(会话, 租户id=租户.id)
        await 会话.commit()

    return {
        "factory": standalone_session_factory,
        "dsn": engine_url(initialized_database["url"]).render_as_string(
            hide_password=False
        ),
        "tenant_id": 租户.id,
        "user_id": 用户.id,
        "session_id": 会话行.id,
        "config_snapshot_id": 快照.id,
    }


async def _应用(环境: dict[str, Any]) -> FastAPI:
    """构造装配了真服务的应用实例（**不进入 lifespan**）。"""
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
    应用.state.event_stream_service = EventStreamService(
        session_factory=环境["factory"],
        identity_provider=身份提供方,
        sessions=运行时组件.session_manager,
        tasks=TaskRepository(),
        events=EventRepository(),
        bus=None,
        keepalive_seconds=15.0,
    )
    应用.state.task_cancel_service = TaskCancelService(
        session_factory=环境["factory"],
        identity_provider=身份提供方,
        sessions=运行时组件.session_manager,
        tasks=运行时组件.task_manager,
        task_repository=TaskRepository(),
        notifier=None,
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


async def _建任务(
    环境: dict[str, Any],
    *,
    状态: str = TaskStatus.QUEUED.value,
) -> uuid.UUID:
    """落一条 Task（**直接写库**，绕开创建端点的配置链依赖）。"""
    async with 环境["factory"]() as 会话:
        任务 = AgentTask(
            tenant_id=环境["tenant_id"],
            session_id=环境["session_id"],
            user_id=环境["user_id"],
            status=状态,
            input_payload={"query": "查一下付款记录"},
            config_snapshot_id=环境["config_snapshot_id"],
        )
        会话.add(任务)
        await 会话.commit()
        return 任务.id


async def _落事件(
    环境: dict[str, Any],
    *,
    task_id: uuid.UUID,
    事件类型: str,
    序号: int,
    载荷: dict[str, Any] | None = None,
) -> None:
    """落一条执行事件。"""
    async with 环境["factory"]() as 会话:
        会话.add(
            AgentEvent(
                tenant_id=环境["tenant_id"],
                session_id=环境["session_id"],
                task_id=task_id,
                seq=序号,
                event_type=事件类型,
                payload=载荷,
            )
        )
        await 会话.commit()


def _解析帧(正文: str) -> list[dict[str, Any]]:
    """把 SSE 正文解析成帧列表（``id`` / ``event`` / ``data``）。"""
    帧: list[dict[str, Any]] = []
    for 块 in 正文.split("\n\n"):
        块 = 块.strip()
        if not 块 or 块.startswith(":"):
            continue
        帧.append(_解析单帧(块))
    return 帧


def _解析单帧(块: str) -> dict[str, Any]:
    """解析单帧。"""
    帧: dict[str, Any] = {}
    for 行 in 块.splitlines():
        字段, _, 值 = 行.partition(":")
        值 = 值.lstrip()
        if 字段 == "data":
            帧["data"] = json.loads(值)
        else:
            帧[字段] = 值
    return 帧


# --------------------------------------------------------------------------------------
# SSE 帧格式与补发
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_帧格式正确且终态后关闭连接(事件环境: dict[str, Any]) -> None:
    """帧格式：``id:`` = ``seq``、``event:`` = 类型、``data:`` 是合法 JSON。

    **终态事件推完即关闭连接**（规格 D6）—— 本用例能读到完整正文，
    正说明连接真的关上了。
    """
    任务id = await _建任务(事件环境)
    await _落事件(
        事件环境, task_id=任务id, 事件类型="TASK_STARTED", 序号=1, 载荷={}
    )
    await _落事件(
        事件环境,
        task_id=任务id,
        事件类型="MESSAGE_COMPLETED",
        序号=2,
        载荷={"message_id": "m-1", "content": "答案"},
    )
    await _落事件(
        事件环境, task_id=任务id, 事件类型="TASK_COMPLETED", 序号=3, 载荷={}
    )

    应用 = await _应用(事件环境)
    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.get(
            _事件路径.format(
                session_id=事件环境["session_id"], task_id=任务id
            ),
            headers=_认证头(令牌),
        )

    assert 响应.status_code == 200, 响应.text
    assert 响应.headers["content-type"].startswith("text/event-stream")
    assert 响应.headers["cache-control"] == "no-cache"
    assert 响应.headers["x-accel-buffering"] == "no"

    帧 = _解析帧(响应.text)
    assert [f["id"] for f in 帧] == ["1", "2", "3"]
    assert [f["event"] for f in 帧] == [
        "TASK_STARTED",
        "MESSAGE_COMPLETED",
        "TASK_COMPLETED",
    ]
    数据 = 帧[1]["data"]
    assert 数据["seq"] == 2
    assert 数据["event_type"] == "MESSAGE_COMPLETED"
    assert 数据["payload"]["content"] == "答案"
    assert 数据["task_id"] == str(任务id)
    assert "created_at" in 数据


@pytest.mark.asyncio
async def test_带LastEventID时只补发之后的(事件环境: dict[str, Any]) -> None:
    """``Last-Event-ID: 1`` → 只推 ``seq > 1`` 的事件（**不丢不重**）。"""
    任务id = await _建任务(事件环境)
    for 序号 in (1, 2, 3):
        await _落事件(
            事件环境, task_id=任务id, 事件类型="TASK_STARTED", 序号=序号, 载荷={}
        )
    await _落事件(
        事件环境, task_id=任务id, 事件类型="TASK_COMPLETED", 序号=4, 载荷={}
    )

    应用 = await _应用(事件环境)
    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.get(
            _事件路径.format(
                session_id=事件环境["session_id"], task_id=任务id
            ),
            headers={**_认证头(令牌), "Last-Event-ID": "1"},
        )

    帧 = _解析帧(响应.text)
    assert [f["id"] for f in 帧] == ["2", "3", "4"]


@pytest.mark.asyncio
async def test_非法LastEventID按不带处理(事件环境: dict[str, Any]) -> None:
    """``Last-Event-ID`` 非法 → **按不带处理**，从 ``seq = 0`` 起补全。"""
    任务id = await _建任务(事件环境)
    await _落事件(
        事件环境, task_id=任务id, 事件类型="TASK_STARTED", 序号=1, 载荷={}
    )
    await _落事件(
        事件环境, task_id=任务id, 事件类型="TASK_COMPLETED", 序号=2, 载荷={}
    )

    应用 = await _应用(事件环境)
    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.get(
            _事件路径.format(
                session_id=事件环境["session_id"], task_id=任务id
            ),
            headers={**_认证头(令牌), "Last-Event-ID": "not-a-number"},
        )

    assert 响应.status_code == 200, 响应.text
    帧 = _解析帧(响应.text)
    assert [f["id"] for f in 帧] == ["1", "2"]


@pytest.mark.asyncio
async def test_不可见任务返回404而非SSE(事件环境: dict[str, Any]) -> None:
    """跨会话 / 不可见的 Task → **404**（JSON 错误信封，**不是** SSE）。"""
    任务id = await _建任务(事件环境)

    应用 = await _应用(事件环境)
    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.get(
            _事件路径.format(
                session_id=uuid.uuid4(), task_id=任务id
            ),
            headers=_认证头(令牌),
        )

    assert 响应.status_code == 404, 响应.text
    assert not 响应.headers["content-type"].startswith("text/event-stream")
    assert 响应.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


# --------------------------------------------------------------------------------------
# 取消端点
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_取消排队中的任务直接转取消(事件环境: dict[str, Any]) -> None:
    """``QUEUED`` 的 Task → **直接** ``CANCELLED``（基线 §14.3）。"""
    任务id = await _建任务(事件环境)

    应用 = await _应用(事件环境)
    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.post(
            _取消路径.format(
                session_id=事件环境["session_id"], task_id=任务id
            ),
            headers=_认证头(令牌),
        )

    assert 响应.status_code == 202, 响应.text
    载荷 = 响应.json()
    assert set(载荷) == {"request_id", "task_id", "session_id", "status"}
    assert 载荷["task_id"] == str(任务id)
    assert 载荷["status"] == "CANCELLED"

    async with 事件环境["factory"]() as 会话:
        任务 = await TaskRepository().find_by_id(会话, 任务id)
    assert 任务 is not None
    assert 任务.status == TaskStatus.CANCELLED.value


@pytest.mark.asyncio
async def test_取消执行中的任务转待取消(事件环境: dict[str, Any]) -> None:
    """``RUNNING`` 的 Task → ``CANCEL_REQUESTED``（由 Worker 收敛）。"""
    任务id = await _建任务(事件环境, 状态=TaskStatus.RUNNING.value)

    应用 = await _应用(事件环境)
    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.post(
            _取消路径.format(
                session_id=事件环境["session_id"], task_id=任务id
            ),
            headers=_认证头(令牌),
        )

    assert 响应.status_code == 202, 响应.text
    assert 响应.json()["status"] == "CANCEL_REQUESTED"


@pytest.mark.asyncio
async def test_取消是幂等的(事件环境: dict[str, Any]) -> None:
    """连调两次 → **不报错**，状态一致（验收 A19）。"""
    任务id = await _建任务(事件环境)

    应用 = await _应用(事件环境)
    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        第一次 = await 客户端.post(
            _取消路径.format(
                session_id=事件环境["session_id"], task_id=任务id
            ),
            headers=_认证头(令牌),
        )
        第二次 = await 客户端.post(
            _取消路径.format(
                session_id=事件环境["session_id"], task_id=任务id
            ),
            headers=_认证头(令牌),
        )

    assert 第一次.status_code == 202, 第一次.text
    assert 第二次.status_code == 202, 第二次.text
    assert 第一次.json()["status"] == 第二次.json()["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_不可见任务取消返回404(事件环境: dict[str, Any]) -> None:
    """不可见 → **404**。"""
    任务id = await _建任务(事件环境)

    应用 = await _应用(事件环境)
    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)
        响应 = await 客户端.post(
            _取消路径.format(
                session_id=uuid.uuid4(), task_id=任务id
            ),
            headers=_认证头(令牌),
        )

    assert 响应.status_code == 404, 响应.text
    assert 响应.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


# --------------------------------------------------------------------------------------
# 实时推送（真 Redis）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_事件发布后经Redis通知实时推送(事件环境: dict[str, Any]) -> None:
    """事件落库并通知 Redis → SSE 流**实时**收到并推完（验收 A6 / A5）。

    **真 Redis**（``redis-test`` 实例）—— Pub/Sub 的行为用替身测不出来
    （规格 §15.4）。

    **Pub/Sub 不留 key** —— 因此本用例无需 key 前缀清理。
    """

    from enterprise_agent.infrastructure.redis.client import create_redis_client
    from enterprise_agent.infrastructure.redis.pubsub import RedisEventBus
    from enterprise_agent.runtime.event.manager import EventManager

    from ... import settings as 测试设置

    配置 = Settings(
        environment="development",
        redis_url=测试设置.test_redis_url(),
    )
    池, 客户端 = create_redis_client(配置)
    总线 = RedisEventBus(客户端)

    任务id = await _建任务(事件环境)
    管理器 = EventManager(session_factory=事件环境["factory"], notifier=总线)

    应用 = await _应用(事件环境)
    应用.state.event_stream_service = EventStreamService(
        session_factory=事件环境["factory"],
        identity_provider=应用.state.identity_provider,
        sessions=应用.state.runtime_components.session_manager,
        tasks=TaskRepository(),
        events=EventRepository(),
        bus=总线,
        keepalive_seconds=15.0,
    )

    try:
        async with asgi_client(应用) as 客户端请求:
            令牌 = await _令牌(客户端请求)

            async def _稍后发事件() -> None:
                """等 SSE 连接**订阅上**之后再发事件。"""
                await asyncio.sleep(0.3)
                await 管理器.publish(str(任务id), "TASK_STARTED", {})
                await 管理器.publish(str(任务id), "TASK_COMPLETED", {})

            响应, _ = await asyncio.gather(
                客户端请求.get(
                    _事件路径.format(
                        session_id=事件环境["session_id"], task_id=任务id
                    ),
                    headers=_认证头(令牌),
                ),
                _稍后发事件(),
            )
    finally:
        await 客户端.aclose()
        await 池.disconnect()

    assert 响应.status_code == 200, 响应.text
    帧 = _解析帧(响应.text)
    assert [f["id"] for f in 帧] == ["1", "2"]
    assert [f["event"] for f in 帧] == ["TASK_STARTED", "TASK_COMPLETED"]


@pytest.mark.asyncio
async def test_空闲后收到保活注释帧(事件环境: dict[str, Any]) -> None:
    """空闲超过保活间隔 → 收到 ``:keepalive`` **注释帧**（验收 A8）。

    **为什么是注释帧** —— SSE 规范内的注释行，浏览器自动忽略、
    不触发事件；业务事件要往 17 值枚举加第 18 个值、**要改 DDL CHECK**
    （规格 D3 / 裁决 J3）。
    """
    from enterprise_agent.runtime.event.manager import EventManager

    任务id = await _建任务(事件环境)
    管理器 = EventManager(session_factory=事件环境["factory"])

    应用 = await _应用(事件环境)
    应用.state.event_stream_service = EventStreamService(
        session_factory=事件环境["factory"],
        identity_provider=应用.state.identity_provider,
        sessions=应用.state.runtime_components.session_manager,
        tasks=TaskRepository(),
        events=EventRepository(),
        bus=None,
        # **保活间隔调小** —— 让用例在秒级内看到保活帧。
        keepalive_seconds=0.3,
    )

    async with asgi_client(应用) as 客户端:
        令牌 = await _令牌(客户端)

        async def _稍后发终态() -> None:
            await asyncio.sleep(0.8)
            await 管理器.publish(str(任务id), "TASK_COMPLETED", {})

        响应, _ = await asyncio.gather(
            客户端.get(
                _事件路径.format(
                    session_id=事件环境["session_id"], task_id=任务id
                ),
                headers=_认证头(令牌),
            ),
            _稍后发终态(),
        )

    assert 响应.status_code == 200, 响应.text
    # **保活帧在正文里** —— 且它**不是**业务帧（没有 `id:` / `event:`）。
    assert ":keepalive" in 响应.text
    帧 = _解析帧(响应.text)
    assert [f["event"] for f in 帧] == ["TASK_COMPLETED"]
