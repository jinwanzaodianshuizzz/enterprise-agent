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

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import enterprise_agent.application.orm_registry  # noqa: F401 —— 登记全部业务表
from enterprise_agent.runtime.worker.lease_manager import (
    LeaseManager,
    WorkerIdentity,
)
from enterprise_agent.runtime.worker.models import Worker, WorkerLease

from .concurrent_fixtures import concurrent_engine as concurrent_engine
from .concurrent_fixtures import concurrent_sessions as concurrent_sessions
from .repo_helpers import (
    seed_config_snapshot,
    seed_run,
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


async def _备好任务与两个Run(
    session: AsyncSession,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    """备好租户、Task 与**两个 attempt 的 Run**。

    返回 ``(tenant_id, task_id, 第一次的 run_id, 第二次的 run_id)``。

    **两个 Run 必须属于同一个 Task** —— 租约的抢占作用域是 **Task**
    （「同一 Task 的不同 attempt 之间」才是接管关系）。若分属两个 Task，
    就不构成抢占场景了。

    **为什么要真实 Run 行** —— ``worker_lease.run_id`` 有指向
    ``agent_run`` 的外键，传随机 UUID 会被数据库拒绝。
    """
    租户 = await seed_tenant(session)
    用户 = await seed_user(session, 租户)
    快照 = await seed_config_snapshot(session, 租户)
    会话 = await seed_session(session, 租户, user=用户)
    任务 = await seed_task(
        session, 租户, user=用户, agent_session=会话, snapshot=快照
    )
    第一次 = await seed_run(session, 租户, task=任务, attempt=1)
    第二次 = await seed_run(session, 租户, task=任务, attempt=2)
    return 租户.id, 任务.id, 第一次.id, 第二次.id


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


# --------------------------------------------------------------------------------------
# 并发：Worker 行登记幂等（重复投递的并发窗口）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_并发登记worker行只建一行(
    concurrent_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """**真并发**下同一 ``instance_id`` 只建一行 Worker，双方拿到同一个 id。

    **为什么必须幂等** —— 同一进程可能并发申请租约（重复投递时两个消息
    同时到达），两个协程都会「查不到 → 建一行」，撞
    ``worker_instance_id_key`` 唯一约束。裸 ``IntegrityError`` 逃出去会让
    **整条消息被 reject 进死信队列** —— Task 就此丢失。

    **提交时序（裁决 29）** —— 唯一索引冲突是「阻塞等待」：成功方
    **先 commit**，失败方才真正撞到约束并走「撞约束读回」。

    **数据必须在并发夹具自己的库里造** —— ``concurrent_sessions`` 走的是
    **用例级独立临时库**，与 ``db_session`` 的会话级共享库**不是同一个库**。
    """
    会话甲, 会话乙 = concurrent_sessions
    身份 = WorkerIdentity(pool_type="agent", instance_id="并发-worker")
    管理器 = LeaseManager(身份)

    async def _登记(会话: AsyncSession) -> uuid.UUID | None:
        """登记 Worker 行 —— 成功则提交（成功方先 commit），失败则回滚。"""
        try:
            标识 = await 管理器.ensure_worker(会话)
        except Exception:
            await 会话.rollback()
            return None
        await 会话.commit()
        return 标识

    结果甲, 结果乙 = await asyncio.wait_for(
        asyncio.gather(_登记(会话甲), _登记(会话乙)),
        timeout=30,
    )

    assert 结果甲 is not None and 结果乙 is not None, (
        f"两个并发登记都应拿到 Worker 行（撞约束的一方读回既有行，不是报错）："
        f"甲={结果甲!r} 乙={结果乙!r}"
    )
    assert 结果甲 == 结果乙, f"两次必须返回同一个 Worker 行：甲={结果甲} 乙={结果乙}"

    总数 = await 会话甲.scalar(
        select(func.count()).select_from(Worker).where(Worker.instance_id == "并发-worker")
    )
    assert 总数 == 1


@pytest.mark.asyncio
async def test_同一Run上后到者申请租约不作废先到者(
    concurrent_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """同一 Run 上**后到者**申请租约，**先到者的租约不得被作废**。

    **这是 CI 红灯「重复投递只建一条 Run 且只执行一次」的根因** ——
    原实现里「申请租约」阶段会**无条件作废同一 Task/Run 上的既有租约**，
    于是重复投递的两个副本里，**败者把胜者的租约作废了**：胜者随后
    「执行前租约已失效」而放弃回写，**双方都不写终态**，Task 永久卡在
    RUNNING，验收用例在「等待终态」处超时。

    **为什么必须都有效** —— 同一个 Run 上的多条租约是**竞争**关系，
    仲裁点是 Run 状态机的条件更新（``PENDING → RUNNING``），不是租约作废。

    **为什么是「先后」而不是「同时」** —— 原缺陷的形状是**败者作废胜者
    已提交的租约**：两个 Worker 并发消费同一消息时，先提交租约的那个可能
    已被后到的那个看见并作废。这里让**先到者先提交**，**后到者**才能
    看见它 —— 未提交的租约对另一个事务不可见（READ COMMITTED），
    那样的并发窗口**复现不出**原缺陷。
    """
    会话甲, 会话乙 = concurrent_sessions
    tenant_id = await seed_tenant(会话甲)
    用户 = await seed_user(会话甲, tenant_id)
    快照 = await seed_config_snapshot(会话甲, tenant_id)
    会话 = await seed_session(会话甲, tenant_id, user=用户)
    任务 = await seed_task(
        会话甲, tenant_id, user=用户, agent_session=会话, snapshot=快照
    )
    Run行 = await seed_run(会话甲, tenant_id, task=任务, attempt=1)
    await 会话甲.commit()

    管理器甲 = LeaseManager(WorkerIdentity(pool_type="agent", instance_id="并发-a"))
    管理器乙 = LeaseManager(WorkerIdentity(pool_type="agent", instance_id="并发-b"))

    # **先到者** —— 申请并提交（后到者要能看见它）。
    甲凭证 = await 管理器甲.acquire(
        会话甲,
        tenant_id=tenant_id.id,
        task_id=任务.id,
        run_id=Run行.id,
        ttl_seconds=60.0,
    )
    await 会话甲.commit()

    # **后到者** —— 在**同一个 Run** 上申请租约。
    乙凭证 = await 管理器乙.acquire(
        会话乙,
        tenant_id=tenant_id.id,
        task_id=任务.id,
        run_id=Run行.id,
        ttl_seconds=60.0,
    )
    await 会话乙.commit()

    async with 会话甲 as 读会话:
        甲行 = await 读会话.get(WorkerLease, 甲凭证.lease_id)
        乙行 = await 读会话.get(WorkerLease, 乙凭证.lease_id)

    assert 甲行 is not None and 乙行 is not None
    assert 甲行.released_at is None, (
        "同 Run 的租约不得被作废 —— 胜者会因此失权放弃回写，双方都不写终态"
    )
    assert 乙行.released_at is None, "后到者自己的租约不该被自己作废"


# --------------------------------------------------------------------------------------
# 抢占作用域：同 Run 竞争 vs 跨 Run 接管
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_同一Run上的他人租约不被作废(db_session: AsyncSession) -> None:
    """**同一 Run 上的租约不被作废** —— 那是竞争，由 Run 状态机仲裁。

    **为什么必须这样** —— 同一条消息被重复投递时，两个 Worker 会同时申请
    同一个 Run 的租约。若申请阶段就作废对方的租约，**败者会废掉胜者的
    租约** —— 胜者随后「执行前租约已失效」而放弃回写，**双方都不写终态**，
    Task 永久卡在 RUNNING。
    """
    tenant_id, task_id, run_id, _另一个run = await _备好任务与两个Run(db_session)
    管理器甲 = _管理器("worker-a")
    管理器乙 = _管理器("worker-b")

    甲凭证 = await 管理器甲.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, run_id=run_id, ttl_seconds=60.0
    )
    await db_session.commit()

    await 管理器乙.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, run_id=run_id, ttl_seconds=60.0
    )
    await db_session.commit()

    assert await 管理器甲.is_valid(
        db_session, 甲凭证.lease_id, fencing_token=甲凭证.fencing_token
    ), "同一 Run 上的租约不得被作废"


@pytest.mark.asyncio
async def test_别的Run上的遗留租约被作废(db_session: AsyncSession) -> None:
    """**别的 Run 上的遗留租约被作废** —— 那是接管，前任必须立即失权。

    **为什么必须这样** —— 新 attempt 接管该 Task 时，前任 attempt 的租约
    若仍然有效，它就**还能写状态** —— 「被抢占即失权」这条等价判据
    （规格 §10.3）当场断掉。
    """
    tenant_id, task_id, 甲run_id, 乙run_id = await _备好任务与两个Run(db_session)
    管理器甲 = _管理器("worker-a")
    管理器乙 = _管理器("worker-b")

    甲凭证 = await 管理器甲.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, run_id=甲run_id, ttl_seconds=60.0
    )
    await db_session.commit()

    await 管理器乙.acquire(
        db_session, tenant_id=tenant_id, task_id=task_id, run_id=乙run_id, ttl_seconds=60.0
    )
    await db_session.commit()

    assert not await 管理器甲.is_valid(
        db_session, 甲凭证.lease_id, fencing_token=甲凭证.fencing_token
    ), "别的 Run 上的遗留租约必须被作废 —— 前任须立即失权"
