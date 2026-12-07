"""Task 派发链路的**集成测试**（真实 RabbitMQ + 真实 PostgreSQL）。

（Phase 2.0e · EA-2E0-T05 / T06 · 规格 §10 / §14.1）

**真链路**：HTTP 提交 → Task 落库 → Outbox 事件 → RabbitMQ → Worker 消费
→ 执行 → **回写 assistant 消息（带 ``task_id`` / ``run_id``）** → ACK。

**不 mock 关键链路** —— 投递器、Worker 消费、消息落库**全部是真的**；
只有「模型推理」用假执行器（测试栈没有 LLM）。

覆盖：

* **R3 生效** —— 助手消息**带** ``task_id`` 与 ``run_id``；
* **同会话两条消息带同一个 ``task_id``**（user 的 ``run_id`` 为 ``NULL``）；
* **重复投递只落一条** assistant 消息；
* **执行失败不落** assistant 消息。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from apps.agent_worker.options import WorkerOptions
from apps.agent_worker.topology import declare_topology
from apps.assembly import assemble_worker_components
from fastapi import FastAPI
from sqlalchemy import select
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
from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQResource
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.message.models import AgentMessage
from enterprise_agent.runtime.outbox.models import OutboxEvent
from enterprise_agent.runtime.run.models import AgentRun, RunStatus
from enterprise_agent.runtime.session.models import AgentSession
from enterprise_agent.runtime.task.models import AgentTask, TaskStatus

from ..._support.asgi import asgi_client
from ..._support.worker_fakes import FakeExecutor
from ..database.orm_fixtures import engine_url

pytestmark = [pytest.mark.integration, pytest.mark.database, pytest.mark.contract]

_登录路径 = "/api/v1/auth/login"
_任务路径 = "/api/v1/sessions/{session_id}/tasks"

_密钥 = "k" * 40
_签发方 = "enterprise-agent-test"
_测试口令 = "演示口令-仅测试用"


async def _等待(条件: Callable[[], bool], *, 超时: float = 20.0) -> None:
    """轮询等待条件成立 —— 超时即**失败**（不静默挂死）。"""
    截止 = asyncio.get_running_loop().time() + 超时
    while asyncio.get_running_loop().time() < 截止:
        if 条件():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("等待条件超时")


async def _建配置链(session: AsyncSession, *, 租户id: uuid.UUID) -> ConfigSnapshot:
    """造出**已发布**的配置三级链（Task 的外键指向快照）。"""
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
    """造出租户 / 用户 / 已发布配置链 / 会话（**已提交**）。"""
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
        await _建配置链(会话, 租户id=租户.id)
        await 会话.commit()

    return {
        "factory": standalone_session_factory,
        "dsn": engine_url(initialized_database["url"]).render_as_string(
            hide_password=False
        ),
        "tenant_id": 租户.id,
        "user_id": 用户.id,
        "session_id": 会话行.id,
    }


def _api配置(环境: dict[str, Any]) -> Settings:
    """API 进程配置（**只连数据库** —— API 进程不连 MQ）。"""
    return Settings(
        environment="development",
        database_url=环境["dsn"],
        auth_token_secret=_密钥,
        auth_token_issuer=_签发方,
        auth_token_ttl_seconds=3600,
        dev_identity_tenant_id="",
        dev_identity_user_id="",
    )


async def _应用(环境: dict[str, Any]) -> FastAPI:
    """构造装配了真 Task 服务的应用实例（**不进入 lifespan**）。"""
    配置 = _api配置(环境)
    应用 = create_app(配置)

    # **数据库资源** —— 登录端点要经它取会话工厂。
    数据库资源 = DatabaseResource(配置)
    await 数据库资源.start()
    应用.state.database = 数据库资源

    签发器 = TokenIssuer(secret=_密钥, issuer=_签发方, ttl_seconds=3600)
    身份提供方 = CompositeIdentityProvider(
        token_provider=TokenIdentityProvider(tokens=签发器, session_factory=环境["factory"])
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


async def _令牌(客户端: Any) -> str:
    """登录换取令牌。"""
    响应 = await 客户端.post(
        _登录路径,
        json={"tenant_code": "acme", "username": "alice", "password": _测试口令},
    )
    assert 响应.status_code == 200, 响应.text
    return str(响应.json()["access_token"])


async def _读消息(
    session_factory: async_sessionmaker[AsyncSession],
    session_id: uuid.UUID,
) -> list[AgentMessage]:
    """读会话的消息（按 ``seq`` 升序）。"""
    async with session_factory() as 会话:
        return list(
            (
                await 会话.execute(
                    select(AgentMessage)
                    .where(AgentMessage.session_id == session_id)
                    .order_by(AgentMessage.seq)
                )
            ).scalars().all()
        )


async def _等助手消息(
    session_factory: async_sessionmaker[AsyncSession],
    session_id: uuid.UUID,
    *,
    超时: float = 20.0,
) -> list[AgentMessage]:
    """等到出现 **assistant** 消息为止。"""
    截止 = asyncio.get_running_loop().time() + 超时
    while asyncio.get_running_loop().time() < 截止:
        消息们 = await _读消息(session_factory, session_id)
        if any(消息.role == "assistant" for 消息 in 消息们):
            return 消息们
        await asyncio.sleep(0.05)
    raise AssertionError("等待 assistant 消息超时")


# --------------------------------------------------------------------------------------
# 端到端：HTTP 提交 → Outbox → MQ → Worker → assistant 消息
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_端到端助手消息带task_id与run_id(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Any,
    任务环境: dict[str, Any],
    清理拓扑: None,
) -> None:
    """**全链路**：HTTP 提交 → Worker 消费 → assistant 消息带 ``task_id``（验收 A9）。"""
    executor = FakeExecutor(answer="已为您查到付款记录。")
    options = WorkerOptions(instance_id="test-worker", max_concurrency=2)
    组件 = await assemble_worker_components(
        settings=worker_settings,
        session_factory=standalone_session_factory,
        rabbitmq=rabbitmq_resource,
        executor=executor,
        options=options,
    )
    await declare_topology(组件.consume_channel, worker_settings)

    应用 = await _应用(任务环境)
    stop = asyncio.Event()
    消费 = asyncio.create_task(组件.consumer.run(stop=stop))
    try:
        async with asgi_client(应用) as 客户端:
            令牌 = await _令牌(客户端)
            响应 = await 客户端.post(
                _任务路径.format(session_id=任务环境["session_id"]),
                headers={"Authorization": f"Bearer {令牌}"},
                json={"query": "查询付款记录"},
            )
        assert 响应.status_code == 202, 响应.text
        任务id = uuid.UUID(响应.json()["task_id"])

        # **Outbox 事件已登记** —— 与 Task 同事务。
        async with standalone_session_factory() as 会话:
            事件数 = len(
                (
                    await 会话.execute(
                        select(OutboxEvent).where(OutboxEvent.aggregate_id == 任务id)
                    )
                ).scalars().all()
            )
        assert 事件数 == 1

        # **投递** —— Worker 进程内嵌的投递器把事件送进队列。
        结果 = await 组件.publisher.publish_batch()
        assert 结果.published == 1

        消息们 = await _等助手消息(standalone_session_factory, 任务环境["session_id"])
    finally:
        stop.set()
        await asyncio.gather(消费, return_exceptions=True)

    助手 = [消息 for 消息 in 消息们 if 消息.role == "assistant"]
    提问 = [消息 for 消息 in 消息们 if 消息.role == "user"]
    assert len(助手) == 1
    assert len(提问) == 1

    # —— **R3 生效** —— 助手消息**带** ``task_id`` 与 ``run_id`` ——
    assert 助手[0].task_id == 任务id
    assert 助手[0].run_id is not None
    assert 助手[0].content == "已为您查到付款记录。"

    # —— 同会话两条消息**带同一个** ``task_id``；user 的 ``run_id`` 为 ``NULL`` ——
    assert 提问[0].task_id == 任务id
    assert 提问[0].run_id is None

    # —— ``run_id`` 指向**真实的 Run** ——
    async with standalone_session_factory() as 会话:
        run行 = (
            await 会话.execute(select(AgentRun).where(AgentRun.task_id == 任务id))
        ).scalars().all()
        task行 = (
            await 会话.execute(select(AgentTask).where(AgentTask.id == 任务id))
        ).scalar_one()

    assert len(run行) == 1
    assert 助手[0].run_id == run行[0].id
    assert task行.status == TaskStatus.SUCCEEDED.value
    assert run行[0].status == RunStatus.SUCCEEDED.value


@pytest.mark.asyncio
async def test_重复投递只落一条助手消息(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Any,
    任务环境: dict[str, Any],
    清理拓扑: None,
) -> None:
    """同一条消息**投递两次** → 只落**一条** assistant 消息。"""
    executor = FakeExecutor(answer="答复")
    options = WorkerOptions(instance_id="test-worker", max_concurrency=2)
    组件 = await assemble_worker_components(
        settings=worker_settings,
        session_factory=standalone_session_factory,
        rabbitmq=rabbitmq_resource,
        executor=executor,
        options=options,
    )
    await declare_topology(组件.consume_channel, worker_settings)

    async with standalone_session_factory() as 会话:
        task = await 组件.runtime.task_manager.create_task(
            会话,
            tenant_id=任务环境["tenant_id"],
            session_id=任务环境["session_id"],
            user_id=任务环境["user_id"],
            input_payload={"query": "查询付款记录"},
            config_snapshot_id=await _快照id(standalone_session_factory, 任务环境["tenant_id"]),
        )
        await 会话.commit()
        任务id = task.id

    stop = asyncio.Event()
    消费 = asyncio.create_task(组件.consumer.run(stop=stop))
    try:
        await 组件.publisher.publish_batch()

        # **等第一条消息处理完** —— Run 已到终态。
        await _等助手消息(standalone_session_factory, 任务环境["session_id"])

        # **再投一次同一条消息** —— 模拟「至少一次」投递语义。
        async with standalone_session_factory() as 会话:
            事件 = (
                await 会话.execute(
                    select(OutboxEvent).where(OutboxEvent.aggregate_id == 任务id)
                )
            ).scalar_one()
            载荷 = 事件.payload
        assert isinstance(载荷, str)
        await 组件.publish_port.publish("task.created", 载荷, message_type="TASK_CREATED")

        # **多等一会儿** —— 让第二条消息也被消费掉。
        await asyncio.sleep(1.5)
    finally:
        stop.set()
        await asyncio.gather(消费, return_exceptions=True)

    消息们 = await _读消息(standalone_session_factory, 任务环境["session_id"])
    助手 = [消息 for 消息 in 消息们 if 消息.role == "assistant"]

    assert len(助手) == 1
    assert len(executor.calls) == 1


async def _快照id(
    session_factory: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
) -> uuid.UUID:
    """取该租户已发布快照的标识。"""
    async with session_factory() as 会话:
        快照 = (
            await 会话.execute(
                select(ConfigSnapshot).where(ConfigSnapshot.tenant_id == tenant_id)
            )
        ).scalars().one()
        return 快照.id


@pytest.mark.asyncio
async def test_执行失败不落助手消息(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Any,
    任务环境: dict[str, Any],
    清理拓扑: None,
) -> None:
    """执行**失败** → **不落** assistant 消息，Task 为 ``FAILED``。"""
    executor = FakeExecutor(error=RuntimeError("模型炸了"))
    options = WorkerOptions(instance_id="test-worker", max_concurrency=2)
    组件 = await assemble_worker_components(
        settings=worker_settings,
        session_factory=standalone_session_factory,
        rabbitmq=rabbitmq_resource,
        executor=executor,
        options=options,
    )
    await declare_topology(组件.consume_channel, worker_settings)

    async with standalone_session_factory() as 会话:
        task = await 组件.runtime.task_manager.create_task(
            会话,
            tenant_id=任务环境["tenant_id"],
            session_id=任务环境["session_id"],
            user_id=任务环境["user_id"],
            input_payload={"query": "查询付款记录"},
            config_snapshot_id=await _快照id(standalone_session_factory, 任务环境["tenant_id"]),
        )
        await 会话.commit()
        任务id = task.id

    stop = asyncio.Event()
    消费 = asyncio.create_task(组件.consumer.run(stop=stop))
    try:
        await 组件.publisher.publish_batch()
        await _等状态(
            standalone_session_factory,
            任务id,
            TaskStatus.FAILED.value,
        )
    finally:
        stop.set()
        await asyncio.gather(消费, return_exceptions=True)

    # **没有 assistant 消息** —— 执行失败时只转终态。
    消息们 = await _读消息(standalone_session_factory, 任务环境["session_id"])
    assert [消息.role for 消息 in 消息们] == []


async def _任务状态(
    session_factory: async_sessionmaker[AsyncSession],
    task_id: uuid.UUID,
) -> str | None:
    """读 Task 的当前状态。"""
    async with session_factory() as 会话:
        行 = (
            await 会话.execute(select(AgentTask).where(AgentTask.id == task_id))
        ).scalar_one_or_none()
        return None if 行 is None else 行.status


async def _等状态(
    session_factory: async_sessionmaker[AsyncSession],
    task_id: uuid.UUID,
    目标: str,
    *,
    超时: float = 20.0,
) -> str:
    """等到 Task 到达**目标状态**为止 —— 超时即失败。"""
    截止 = asyncio.get_running_loop().time() + 超时
    while asyncio.get_running_loop().time() < 截止:
        状态 = await _任务状态(session_factory, task_id)
        if 状态 == 目标:
            return 状态
        await asyncio.sleep(0.05)
    raise AssertionError(f"等待 Task 状态 {目标} 超时")
