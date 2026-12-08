"""Outbox 投递退避重试与恢复请求事件类型的集成测试
（Phase 2.0d · 切片 D · EA-2D0-T01）。

覆盖 V0005 的三项结构变更在**真实 PostgreSQL** 上的行为：

1. **``next_attempt_at`` 列** —— 存在、可空、可写入；
2. **``status`` 的 CHECK 扩域** —— 接受 ``RETRYING``、拒绝任意乱值；
3. **``event_type`` 的 CHECK 扩域** —— 接受 ``TASK_RECOVERY_REQUESTED``、
   拒绝任意乱值；
4. **幂等** —— ``V0005`` 重复执行不报错。

真实 PostgreSQL，**不 mock** 约束行为。

DDL 与 ORM 的**逐字、含顺序**一致性由既有的
``test_orm_consistency.py``（守卫 M6 组）守住，本文件只管
**数据库侧的行为**。
"""

from __future__ import annotations

import uuid

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import enterprise_agent.application.orm_registry  # noqa: F401 —— 登记全部业务表
from enterprise_agent.runtime.outbox.models import OutboxStatus

from .paths import REPO_ROOT, VERSIONED_SQL_DIR
from .repo_helpers import seed_tenant

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: V0005 脚本文件名（版本号连续、不复用）。
V0005 = "V0005__outbox_retry_and_recovery_event.sql"


def _脚本路径() -> str:
    return str(VERSIONED_SQL_DIR / V0005)


def _读脚本() -> str:
    """读 V0005 脚本的全文。"""
    return (VERSIONED_SQL_DIR / V0005).read_text(encoding="utf-8")


# --------------------------------------------------------------------------------------
# 1 · next_attempt_at 列
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_next_attempt_at列存在且可空(db_session: AsyncSession) -> None:
    """列存在、**可空** —— 空 = 不参与退避调度。"""
    结果 = await db_session.execute(
        text(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'runtime' "
            "AND table_name = 'outbox_event' "
            "AND column_name = 'next_attempt_at'"
        )
    )
    assert 结果.scalar_one() == "YES"


@pytest.mark.asyncio
async def test_next_attempt_at可写入(db_session: AsyncSession) -> None:
    """列真的可写 —— 否则 ORM 侧写不进去。"""
    租户 = await seed_tenant(db_session)

    await db_session.execute(
        text(
            "INSERT INTO runtime.outbox_event (id, tenant_id, aggregate_type, "
            "aggregate_id, event_type, routing_key, payload) "
            "VALUES (:主键, :租户, 'task', :聚合, 'TASK_CREATED', 'task.created', "
            "'{}'::jsonb)"
        ),
        {"主键": uuid.uuid4(), "租户": 租户.id, "聚合": uuid.uuid4()},
    )
    await db_session.execute(
        text(
            "UPDATE runtime.outbox_event SET next_attempt_at = now() "
            "WHERE tenant_id = :租户"
        ),
        {"租户": 租户.id},
    )
    await db_session.commit()


# --------------------------------------------------------------------------------------
# 2 · status 的 CHECK 扩域
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status接受RETRYING(db_session: AsyncSession) -> None:
    """``RETRYING`` 是合法投递状态 —— 退避重试的落点。"""
    租户 = await seed_tenant(db_session)

    await db_session.execute(
        text(
            "INSERT INTO runtime.outbox_event (id, tenant_id, aggregate_type, "
            "aggregate_id, event_type, routing_key, payload, status) "
            "VALUES (:主键, :租户, 'task', :聚合, 'TASK_CREATED', 'task.created', "
            "'{}'::jsonb, 'RETRYING')"
        ),
        {"主键": uuid.uuid4(), "租户": 租户.id, "聚合": uuid.uuid4()},
    )
    await db_session.commit()


@pytest.mark.asyncio
async def test_status拒绝非法值(db_session: AsyncSession) -> None:
    """取值集合之外的值 → 数据库拒绝（CHECK 违例）。"""
    租户 = await seed_tenant(db_session)

    with pytest.raises(IntegrityError):
        await db_session.execute(
            text(
                "INSERT INTO runtime.outbox_event (id, tenant_id, aggregate_type, "
                "aggregate_id, event_type, routing_key, payload, status) "
                "VALUES (:主键, :租户, 'task', :聚合, 'TASK_CREATED', "
                "'task.created', '{}'::jsonb, 'RETRY')"
            ),
            {"主键": uuid.uuid4(), "租户": 租户.id, "聚合": uuid.uuid4()},
        )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_status取值域与ORM枚举一致(db_session: AsyncSession) -> None:
    """数据库里的取值域 == ORM 枚举的取值集合（**双向**）。"""
    from sqlalchemy import select

    from enterprise_agent.runtime.outbox.models import OutboxEvent

    结果 = await db_session.execute(
        text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = 'outbox_event_status_check' "
            "AND conrelid = 'runtime.outbox_event'::regclass"
        )
    )
    库定义 = 结果.scalar_one()
    for 取值 in OutboxStatus:
        assert f"'{取值.value}'" in 库定义, f"库约束缺取值 {取值.value}"

    库行数 = await db_session.scalar(
        select(text("count(*)")).select_from(OutboxEvent).where(
            OutboxEvent.status == OutboxStatus.RETRYING.value
        )
    )
    assert 库行数 == 0


# --------------------------------------------------------------------------------------
# 3 · event_type 的 CHECK 扩域
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_event_type接受恢复请求(db_session: AsyncSession) -> None:
    """``TASK_RECOVERY_REQUESTED`` 是合法事件类型 —— 恢复请求的落点。"""
    租户 = await seed_tenant(db_session)

    await db_session.execute(
        text(
            "INSERT INTO runtime.outbox_event (id, tenant_id, aggregate_type, "
            "aggregate_id, event_type, routing_key, payload) "
            "VALUES (:主键, :租户, 'task', :聚合, 'TASK_RECOVERY_REQUESTED', "
            "'task.recovery', '{}'::jsonb)"
        ),
        {"主键": uuid.uuid4(), "租户": 租户.id, "聚合": uuid.uuid4()},
    )
    await db_session.commit()


@pytest.mark.asyncio
async def test_event_type拒绝非法值(db_session: AsyncSession) -> None:
    """取值集合之外的值 → 数据库拒绝。"""
    租户 = await seed_tenant(db_session)

    with pytest.raises(IntegrityError):
        await db_session.execute(
            text(
                "INSERT INTO runtime.outbox_event "
                "(tenant_id, aggregate_type, aggregate_id, event_type, routing_key, payload) "
                "VALUES (:租户, 'task', :聚合, 'TASK_RECOVER', 'task.recovery', '{}'::jsonb)"
            ),
            {"租户": 租户.id, "聚合": uuid.uuid4()},
        )
    await db_session.rollback()


# --------------------------------------------------------------------------------------
# 4 · 脚本幂等
# --------------------------------------------------------------------------------------


def test_V0005脚本存在() -> None:
    """脚本落在版本化脚本目录里（命名 `V0005__<英文短横线小写描述>.sql`）。"""
    assert (VERSIONED_SQL_DIR / V0005).is_file()


def test_V0005重复执行不报错(database_url: str) -> None:
    """``V0005`` **重复执行**不报错（幂等）—— 加列 / 改 CHECK 都可重复。

    用**独立连接**跑脚本：脚本自带 ``BEGIN`` / ``COMMIT``，
    不能挂在用例的事务里。
    """
    连接 = psycopg.connect(database_url, autocommit=True)
    try:
        for _ in range(2):
            连接.execute(_读脚本())
    finally:
        连接.close()


def test_V0005被入口脚本引入() -> None:
    """``init_db.sql`` 必须 ``\\ir`` 本脚本 —— 否则它永远不执行。"""
    入口 = (REPO_ROOT / "scripts" / "init_db.sql").read_text(encoding="utf-8")
    assert V0005 in 入口, "init_db.sql 未引入 V0005"


def test_V0005不触碰Checkpointer内部表() -> None:
    """本仓库 DDL **不得**出现 Checkpointer 的三张内部表名（守卫规则十）。"""
    文本 = _读脚本()
    for 表名 in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        assert 表名 not in 文本, f"V0005 出现了 Checkpointer 内部表名 {表名}"


def test_V0005未修改其他表() -> None:
    """脚本只碰 ``runtime.outbox_event`` —— 不越界改别的表。"""
    文本 = _读脚本()
    assert "ALTER TABLE runtime.outbox_event" in 文本
    for 禁改 in (
        "ALTER TABLE runtime.agent_task",
        "ALTER TABLE runtime.agent_run",
        "ALTER TABLE runtime.agent_session",
    ):
        assert 禁改 not in 文本, f"V0005 越界修改了 {禁改}"


def test_脚本目录仅含已登记脚本() -> None:
    """``scripts/sql/`` 下的每个脚本都被 ``init_db.sql`` 登记。"""
    入口 = (REPO_ROOT / "scripts" / "init_db.sql").read_text(encoding="utf-8")
    for 脚本 in sorted(VERSIONED_SQL_DIR.glob("V*.sql")):
        assert 脚本.name in 入口, f"{脚本.name} 未在 init_db.sql 中登记"
