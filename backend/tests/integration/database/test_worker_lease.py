"""Worker 租约的集成测试（Phase 2.0b · 切片 B · EA-2B0-T06）。

覆盖票面要求的三组行为（**真实 PostgreSQL**）：

1. **申请 → 续租 → 释放**，状态流转正确；
2. **失权判定**：``renew`` 在 token 不符 / 已释放 / **已过期** 三种情况下
   返回 ``False``；
3. **令牌单调递增** —— 两次 ``acquire`` 拿到**不同的**令牌
   （令牌来自 **PG 序列**，不是进程内计数）。

另加一条：**Worker 行首次创建、之后复用**。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import enterprise_agent.application.orm_registry  # noqa: F401 —— 登记全部业务表
from enterprise_agent.runtime.worker.lease_manager import (
    LeaseManager,
    WorkerIdentity,
)

from .repo_helpers import (
    seed_config_snapshot,
    seed_session,
    seed_task,
    seed_tenant,
    seed_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.database]


async def _备好任务(session: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    """备好租约所需的租户与 Task，返回 ``(tenant_id, task_id)``。"""
    租户 = await seed_tenant(session)
    用户 = await seed_user(session, 租户)
    快照 = await seed_config_snapshot(session, 租户)
    会话 = await seed_session(session, 租户, user=用户)
    任务 = await seed_task(
        session, 租户, user=用户, agent_session=会话, snapshot=快照
    )
    return 租户.id, 任务.id


def _管理器(instance_id: str = "worker-1") -> LeaseManager:
    """造一个带 Worker 身份的租约管理器。"""
    return LeaseManager(WorkerIdentity(pool_type="agent", instance_id=instance_id))


# --------------------------------------------------------------------------------------
# 申请
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_申请创建租约与worker行(db_session: AsyncSession) -> None:
    """首次申请 → **建 Worker 行** + 写租约行，返回令牌与租约标识。"""
    tenant_id, task_id = await _备好任务(db_session)
    管理器 = _管理器()

    凭证 = await 管理器.acquire(
        db_session,
        tenant_id=tenant_id,
        task_id=task_id,
        ttl_seconds=60.0,
    )
    await db_session.commit()

    assert 凭证.lease_id is not None
    assert 凭证.fencing_token > 0
    assert 凭证.worker_id is not None


@pytest.mark.asyncio
async def test_再次申请复用同一worker行(db_session: AsyncSession) -> None:
    """Worker 行已存在 → **不重复建**（``instance_id`` 唯一）。"""
    tenant_id, task_id = await _备好任务(db_session)
    管理器 = _管理器()

    第一次 = await 管理器.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, ttl_seconds=60.0
    )
    第二次 = await 管理器.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, ttl_seconds=60.0
    )
    await db_session.commit()

    assert 第一次.worker_id == 第二次.worker_id


@pytest.mark.asyncio
async def test_两次申请拿到不同令牌(db_session: AsyncSession) -> None:
    """令牌**单调递增** —— 来自 PG 序列，不是进程内计数。"""
    tenant_id, task_id = await _备好任务(db_session)
    管理器 = _管理器()

    第一次 = await 管理器.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, ttl_seconds=60.0
    )
    第二次 = await 管理器.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, ttl_seconds=60.0
    )
    await db_session.commit()

    assert 第一次.fencing_token != 第二次.fencing_token
    assert 第二次.fencing_token > 第一次.fencing_token


# --------------------------------------------------------------------------------------
# 续租 / 释放
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_申请续租释放状态流转正确(db_session: AsyncSession) -> None:
    """申请 → 续租 → 释放：续租成功、释放后租约不再有效。"""
    tenant_id, task_id = await _备好任务(db_session)
    管理器 = _管理器()

    凭证 = await 管理器.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, ttl_seconds=60.0
    )
    await db_session.commit()

    assert await 管理器.is_valid(
        db_session, 凭证.lease_id, fencing_token=凭证.fencing_token
    )

    assert await 管理器.renew(
        db_session,
        凭证.lease_id,
        fencing_token=凭证.fencing_token,
        ttl_seconds=120.0,
    )
    await db_session.commit()

    assert await 管理器.release(
        db_session, 凭证.lease_id, fencing_token=凭证.fencing_token
    )
    await db_session.commit()

    assert not await 管理器.is_valid(
        db_session, 凭证.lease_id, fencing_token=凭证.fencing_token
    )


@pytest.mark.asyncio
async def test_令牌不符时续租失败(db_session: AsyncSession) -> None:
    """token 不符 → 失权（``renew`` 返回 ``False``）。"""
    tenant_id, task_id = await _备好任务(db_session)
    管理器 = _管理器()

    凭证 = await 管理器.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, ttl_seconds=60.0
    )
    await db_session.commit()

    结果 = await 管理器.renew(
        db_session,
        凭证.lease_id,
        fencing_token=凭证.fencing_token + 1,
        ttl_seconds=60.0,
    )
    await db_session.commit()

    assert 结果 is False


@pytest.mark.asyncio
async def test_已释放时续租失败(db_session: AsyncSession) -> None:
    """已释放 → 失权。"""
    tenant_id, task_id = await _备好任务(db_session)
    管理器 = _管理器()

    凭证 = await 管理器.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, ttl_seconds=60.0
    )
    await db_session.commit()
    await 管理器.release(
        db_session, 凭证.lease_id, fencing_token=凭证.fencing_token
    )
    await db_session.commit()

    结果 = await 管理器.renew(
        db_session,
        凭证.lease_id,
        fencing_token=凭证.fencing_token,
        ttl_seconds=60.0,
    )
    await db_session.commit()

    assert 结果 is False


@pytest.mark.asyncio
async def test_已过期时续租失败(db_session: AsyncSession) -> None:
    """**已过期** → 失权（续租不得「复活」一个已失权的 Worker）。"""
    tenant_id, task_id = await _备好任务(db_session)
    管理器 = _管理器()

    凭证 = await 管理器.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, ttl_seconds=60.0
    )
    await db_session.commit()

    # 把租约的到期时间**拨到过去** —— 模拟「两次心跳之间租约过期」。
    from sqlalchemy import update

    from enterprise_agent.runtime.worker.models import WorkerLease

    await db_session.execute(
        update(WorkerLease)
        .where(WorkerLease.id == 凭证.lease_id)
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await db_session.commit()

    结果 = await 管理器.renew(
        db_session,
        凭证.lease_id,
        fencing_token=凭证.fencing_token,
        ttl_seconds=60.0,
    )
    await db_session.commit()

    assert 结果 is False
    assert not await 管理器.is_valid(
        db_session, 凭证.lease_id, fencing_token=凭证.fencing_token
    )


# --------------------------------------------------------------------------------------
# 抢占（规格 §10.3 · 验收 A8）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_抢占后前任持有者立即失权(db_session: AsyncSession) -> None:
    """**抢占即失权** —— 新持有者进场，前任的租约**当场作废**。

    **这是执行权语义的关键一环**（规格 §10.3）：换一枚新的
    ``fencing_token`` **不足以**让前任失权 —— 前任校验的是
    **自己那一条**租约；只有把那条租约**作废**（``released_at``），
    它的 ``is_valid`` / ``renew`` 才会失败，它才**不得再写状态**。
    """
    租户, 任务 = await _备好任务(db_session)

    前任 = _管理器("worker-a")
    后任 = _管理器("worker-b")

    前任租约 = await 前任.acquire(
        db_session, tenant_id=租户, task_id=任务, ttl_seconds=60
    )
    assert await 前任.is_valid(
        db_session, 前任租约.lease_id, fencing_token=前任租约.fencing_token
    )

    # **抢占** —— 另一个 Worker 申请同一个 Task 的租约。
    后任租约 = await 后任.acquire(
        db_session, tenant_id=租户, task_id=任务, ttl_seconds=60
    )

    assert 后任租约.fencing_token != 前任租约.fencing_token
    # **前任立即失权** —— 租约已作废、续租也失败。
    assert not await 前任.is_valid(
        db_session, 前任租约.lease_id, fencing_token=前任租约.fencing_token
    )
    assert not await 前任.renew(
        db_session,
        前任租约.lease_id,
        fencing_token=前任租约.fencing_token,
        ttl_seconds=60,
    )
    # **后任持有有效租约**。
    assert await 后任.is_valid(
        db_session, 后任租约.lease_id, fencing_token=后任租约.fencing_token
    )
