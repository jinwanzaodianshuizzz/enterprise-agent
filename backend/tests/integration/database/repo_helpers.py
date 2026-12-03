"""Repository 集成测试的**数据准备辅助**（Phase 0.5C-01 · EA-05C01-T05 ~ T07）。

本模块只提供「造出满足外键前提的行」的工具 ——
``runtime.agent_task`` 的外键链是 ``iam.tenant`` → ``iam.user`` /
``app.agent_config`` → ``app.config_revision`` → ``app.config_snapshot``
→ ``runtime.agent_session`` → ``runtime.agent_task``，
任何一条用例想碰 Task / Run / Event，都得先把这条链搭起来。

**这些辅助直接写 ORM 对象**，而不是走 Repository ——
它们是「测试脚手架」，不是被测行为；Repository 自身的读写正确性
由各用例单独断言。

本模块不含任何测试逻辑。
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.application.config.models import (
    AgentConfig,
    ConfigRevision,
    ConfigScope,
    ConfigSnapshot,
    ConfigType,
)
from enterprise_agent.application.iam.models import Tenant, User
from enterprise_agent.runtime.run.models import AgentRun
from enterprise_agent.runtime.session.models import AgentSession
from enterprise_agent.runtime.task.models import AgentTask
from enterprise_agent.shared.utils.ids import new_uuid7

__all__ = [
    "seed_config_snapshot",
    "seed_run",
    "seed_session",
    "seed_task",
    "seed_tenant",
    "seed_user",
]


async def seed_tenant(session: AsyncSession, *, code: str | None = None) -> Tenant:
    """建一个租户（**不提交**）。"""
    tenant = Tenant(code=code or f"t-{uuid.uuid4().hex[:10]}", name="测试租户")
    session.add(tenant)
    await session.flush()
    return tenant


async def seed_user(
    session: AsyncSession,
    tenant: Tenant,
    *,
    username: str | None = None,
    email: str | None = None,
) -> User:
    """建一个用户（**不提交**）。"""
    suffix = uuid.uuid4().hex[:8]
    user = User(
        tenant_id=tenant.id,
        username=username or f"u-{suffix}",
        display_name="测试用户",
        email=email,
    )
    session.add(user)
    await session.flush()
    return user


async def seed_config_snapshot(session: AsyncSession, tenant: Tenant) -> ConfigSnapshot:
    """建一条完整的配置链并返回**快照**（Task 的外键指向它）。

    链路：``agent_config`` → ``config_revision`` → ``config_snapshot``。
    ``agent_config.current_revision_id`` 留空 —— 那是**延后回填**的循环外键，
    建表期不填。
    """
    config = AgentConfig(
        tenant_id=tenant.id,
        scope=ConfigScope.TENANT.value,
        config_type=ConfigType.AGENT_RUNTIME.value,
        name="测试配置",
    )
    session.add(config)
    await session.flush()

    revision = ConfigRevision(
        config_id=config.id,
        revision_no=1,
        config_content={"model": "test"},
    )
    session.add(revision)
    await session.flush()

    snapshot = ConfigSnapshot(
        tenant_id=tenant.id,
        config_id=config.id,
        revision_id=revision.id,
        config_version=1,
        config_content={"model": "test"},
        content_hash="hash-" + uuid.uuid4().hex[:16],
    )
    session.add(snapshot)
    await session.flush()
    return snapshot


async def seed_session(
    session: AsyncSession,
    tenant: Tenant,
    *,
    user: User | None = None,
) -> AgentSession:
    """建一个会话（**不提交**）。"""
    row = AgentSession(
        tenant_id=tenant.id,
        thread_id=new_uuid7(),
        title="测试会话",
        created_by=user.id if user is not None else None,
    )
    session.add(row)
    await session.flush()
    return row


async def seed_task(
    session: AsyncSession,
    tenant: Tenant,
    *,
    user: User,
    agent_session: AgentSession,
    snapshot: ConfigSnapshot,
) -> AgentTask:
    """建一个 Task（**不提交**）。"""
    task = AgentTask(
        tenant_id=tenant.id,
        session_id=agent_session.id,
        user_id=user.id,
        input_payload={"q": "你好"},
        config_snapshot_id=snapshot.id,
    )
    session.add(task)
    await session.flush()
    return task


async def seed_run(
    session: AsyncSession,
    tenant: Tenant,
    *,
    task: AgentTask,
    attempt: int = 1,
) -> AgentRun:
    """建一个 Run（**不提交**）。"""
    run = AgentRun(
        tenant_id=tenant.id,
        task_id=task.id,
        attempt=attempt,
    )
    session.add(run)
    await session.flush()
    return run
