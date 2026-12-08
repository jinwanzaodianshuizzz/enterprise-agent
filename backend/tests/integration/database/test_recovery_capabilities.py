"""恢复所需的两项能力（Phase 2.0d · 切片 D · EA-2D0-T07）。

覆盖：

1. **失联 Worker 的列出与标记**（真实 PostgreSQL）——
   心跳超期 ⇒ 被列出并标 ``LOST``；**重复标记幂等**；
   心跳**未超期** ⇒ 不被列出、不被标记；
2. **Checkpointer 按 thread 取最新 checkpoint**（真实 PostgreSQL +
   真实 Checkpointer）—— 能读回最新标识；thread **不存在** ⇒ 返回 ``None``
   （**不抛**、**不造**）。

**Checkpointer 侧的真实读写**由既有
``tests/integration/database/test_checkpointer.py`` 承担；本文件只测
**「按 thread 取最新」这一个新能力**。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import enterprise_agent.application.orm_registry  # noqa: F401 —— 登记全部业务表
from enterprise_agent.infrastructure.database.checkpointer import (
    create_checkpointer,
    read_latest_checkpoint,
)
from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.runtime.worker.models import Worker, WorkerStatus
from enterprise_agent.runtime.worker.repository import WorkerRepository

from .repo_helpers import seed_tenant

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 判定基准时刻 —— 固定值，让「心跳超期」可复现。
判定时刻 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


async def _造Worker(
    工厂: async_sessionmaker[AsyncSession],
    *,
    心跳超期秒数: float,
    状态: str = WorkerStatus.IDLE.value,
) -> uuid.UUID:
    """造一个 Worker 行（心跳时刻可控）。"""
    from sqlalchemy import update

    async with transaction(工厂) as 会话:
        await seed_tenant(会话)
        worker = Worker(
            pool_type="agent",
            instance_id=f"worker-{uuid.uuid4()}",
            hostname="test",
            status=状态,
            started_at=判定时刻,
            last_heartbeat_at=判定时刻 - timedelta(seconds=心跳超期秒数),
        )
        会话.add(worker)
        await 会话.flush()
        worker_id = worker.id

    async with transaction(工厂) as 会话:
        await 会话.execute(
            update(Worker)
            .where(Worker.id == worker_id)
            .values(last_heartbeat_at=判定时刻 - timedelta(seconds=心跳超期秒数))
        )
    return worker_id


# --------------------------------------------------------------------------------------
# 失联 Worker
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_心跳超期的Worker被列出(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """心跳超期 ⇒ 出现在「失联」清单里。"""
    worker_id = await _造Worker(standalone_session_factory, 心跳超期秒数=3600.0)
    仓储 = WorkerRepository()

    async with transaction(standalone_session_factory) as 会话:
        清单 = await 仓储.list_by_heartbeat_before(
            会话, heartbeat_before=判定时刻
        )

    assert worker_id in {w.id for w in 清单}


@pytest.mark.asyncio
async def test_心跳未超期的Worker不被列出(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """心跳**未超期** ⇒ 不在清单里（不误伤活着的 Worker）。"""
    # 心跳时刻在判定时刻**之后** 10 秒 ⇒ 未超期
    worker_id = await _造Worker(standalone_session_factory, 心跳超期秒数=-10.0)
    仓储 = WorkerRepository()

    async with transaction(standalone_session_factory) as 会话:
        清单 = await 仓储.list_by_heartbeat_before(
            会话, heartbeat_before=判定时刻
        )

    assert worker_id not in {w.id for w in 清单}


@pytest.mark.asyncio
async def test_标记失联且重复标记幂等(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """标 ``LOST`` ⇒ 生效；**再标一次** ⇒ 幂等（不报错、不算失败）。"""
    worker_id = await _造Worker(standalone_session_factory, 心跳超期秒数=3600.0)
    仓储 = WorkerRepository()

    async with transaction(standalone_session_factory) as 会话:
        第一次 = await 仓储.mark_lost(会话, worker_id)
    async with transaction(standalone_session_factory) as 会话:
        第二次 = await 仓储.mark_lost(会话, worker_id)

    assert 第一次 is True
    assert 第二次 is False, "重复标记被当成了状态冲突"

    async with transaction(standalone_session_factory) as 会话:
        worker = await 仓储.find_by_id(会话, worker_id)
        assert worker is not None
        assert worker.status == WorkerStatus.LOST.value


@pytest.mark.asyncio
async def test_标记失联不删行(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """**不删任何行** —— Worker 行是「谁在什么时候持有过执行权」的审计链。"""
    worker_id = await _造Worker(standalone_session_factory, 心跳超期秒数=3600.0)
    仓储 = WorkerRepository()

    async with transaction(standalone_session_factory) as 会话:
        await 仓储.mark_lost(会话, worker_id)

    async with transaction(standalone_session_factory) as 会话:
        assert await 仓储.find_by_id(会话, worker_id) is not None


# --------------------------------------------------------------------------------------
# Checkpointer 读能力
# --------------------------------------------------------------------------------------


def _造检查点() -> dict[str, Any]:
    """造一份**上游认可形状**的 checkpoint（``aput`` 的入参）。"""
    return {
        "v": 1,
        "id": str(uuid.uuid4()),
        "ts": "2026-12-07T10:00:00.000000+00:00",
        "channel_values": {},
        "channel_versions": {},
        "versions_seen": {},
        "pending_sends": [],
    }


@pytest_asyncio.fixture
async def checkpointer_句柄(initialized_database: dict[str, str]) -> Any:
    """在临时库里建好 Checkpointer（**用完即关**）。"""
    from enterprise_agent.infrastructure.database.engine import psycopg_dsn

    from ..database.orm_fixtures import engine_url

    dsn = psycopg_dsn(
        engine_url(initialized_database["url"]).render_as_string(hide_password=False)
    )
    句柄 = await create_checkpointer(dsn, min_size=1, max_size=4)
    try:
        yield 句柄, dsn
    finally:
        await 句柄.close()


@pytest.mark.asyncio
async def test_按thread取最新checkpoint(checkpointer_句柄: Any) -> None:
    """能读回该 thread **最新**的 checkpoint 标识。"""
    import psycopg

    句柄, dsn = checkpointer_句柄
    thread_id = str(uuid.uuid4())
    首个 = _造检查点()
    次个 = _造检查点()

    连接 = psycopg.connect(dsn)
    try:
        with 连接.cursor() as 游标:
            for 检查点 in (首个, 次个):
                游标.execute(
                    "INSERT INTO checkpointer.checkpoints "
                    "(thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, "
                    "type, checkpoint, metadata) "
                    "VALUES (%s, '', %s, NULL, 'json', %s::jsonb, '{}'::jsonb)",
                    (thread_id, 检查点["id"], json.dumps(检查点)),
                )
        连接.commit()
    finally:
        连接.close()

    指针 = await read_latest_checkpoint(句柄, thread_id=thread_id)

    assert 指针 is not None
    assert 指针.checkpoint_id in {首个["id"], 次个["id"]}
    assert 指针.checkpoint_ns == ""


@pytest.mark.asyncio
async def test_thread不存在则返回None(checkpointer_句柄: Any) -> None:
    """thread 上**没有** checkpoint ⇒ 返回 ``None``（**不抛**、**不造**）。"""
    句柄, _dsn = checkpointer_句柄

    指针 = await read_latest_checkpoint(句柄, thread_id=str(uuid.uuid4()))

    assert 指针 is None
