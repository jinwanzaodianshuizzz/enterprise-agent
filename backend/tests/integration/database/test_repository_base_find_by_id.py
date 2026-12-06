"""Repository 基座 ``find_by_id`` 的**回归哨兵**（Phase 2.0A · EA-2A0-T06 实施期发现）。

**背景** —— 基座的 ``find_by_id`` 曾用 ``session.get(model, id)``（**不带**
``populate_existing``）。``session.get()`` 默认返回 identity map 里已有的实例、
**不刷新**它的属性。而一次 ``UPDATE`` 会把该实例的**服务端默认值列**
（``updated_at``）标记为**过期**（expired）—— 随后的属性访问触发**惰性加载**，
而惰性加载需要 greenlet 上下文，在 DTO 转换这种**同步**调用里会抛
``MissingGreenlet``。

**触发条件很窄，但真实存在** —— 实测**三个条件缺一不可**：

1. 必须**先 ``find_by_id`` 一次**（把实例加载进 identity map）——
   否则随后的 UPDATE 找不到要处理的实例，**什么都不会过期**，bug 隐而不显；
2. 必须**再 UPDATE**，且**中间不 commit** ——
   夹具 ``db_session`` 用 ``expire_on_commit=False`` + savepoint 绑定，
   commit 之后实例不再被 UPDATE 过期；
3. 读到的必须是**服务端默认值列** —— UPDATE 时其余列被 SQLAlchemy
   **就地更新**，只有 ``updated_at``（服务端生成）会过期。

这正是 Manager 层状态推进的形状（**读当前状态 → 条件更新 → 再读**），
所以它**必然**踩到。

**本用例的作用** —— 锁定「读→写→再读」这条路径上 ``find_by_id``
仍能读到数据库当前值，防止基座被改回 ``session.get()`` 默认形态。
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.runtime.run.models import RunStatus
from enterprise_agent.runtime.run.repository import RunRepository

from .repo_helpers import (
    seed_config_snapshot,
    seed_run,
    seed_session,
    seed_task,
    seed_tenant,
    seed_user,
)

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_读写再读能拿到数据库当前值(db_session: AsyncSession) -> None:
    """「读 → 写 → 再读」之后 ``find_by_id`` 必须读到**新值**，且不抛 ``MissingGreenlet``。

    **回归目标** —— 基座曾用 ``session.get(model, id)``（默认形态），
    UPDATE 之后返回的是**过期实例**，DTO 转换触发惰性加载 → ``MissingGreenlet``。
    """
    repo = RunRepository()

    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    run = await seed_run(db_session, tenant, task=task)
    await db_session.flush()

    # ① **先读一次** —— 把实例加载进 identity map。
    # 这一步是触发条件的关键：实例不在 identity map 里时，随后的 UPDATE
    # 找不到要处理的实例，什么都不会过期，bug 隐而不显。
    读一次 = await repo.find_by_id(db_session, run.id)
    assert 读一次 is not None

    # ② 更新 —— **中间不 commit**
    更新成功 = await repo.update_status(
        db_session,
        run.id,
        from_status=RunStatus.PENDING.value,
        to_status=RunStatus.RUNNING.value,
    )
    assert 更新成功

    # ③ 再读
    记录 = await repo.find_by_id(db_session, run.id)

    assert 记录 is not None
    assert 记录.status == RunStatus.RUNNING.value
    # **关键断言在服务端默认值列上** —— ``updated_at`` 是服务端默认值列，
    # UPDATE 后**只有它过期**（其余列被 SQLAlchemy 就地更新）。
    # 只断言 ``status`` 会漏掉这个 bug —— 实测：只读 status 时旧形态照样通过，
    # 读 ``updated_at`` 才炸 ``MissingGreenlet``。
    assert 记录.updated_at is not None


@pytest.mark.asyncio
async def test_未更新时读到初始状态(db_session: AsyncSession) -> None:
    """对照组：未更新时 ``find_by_id`` 读到的是初始状态。"""
    repo = RunRepository()

    tenant = await seed_tenant(db_session)
    user = await seed_user(db_session, tenant)
    snapshot = await seed_config_snapshot(db_session, tenant)
    agent_session = await seed_session(db_session, tenant, user=user)
    task = await seed_task(
        db_session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    run = await seed_run(db_session, tenant, task=task)
    await db_session.flush()

    记录 = await repo.find_by_id(db_session, run.id)

    assert 记录 is not None
    assert 记录.status == RunStatus.PENDING.value
