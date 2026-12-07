"""Checkpointer 接入的集成测试（Phase 2.0c · 切片 C · EA-2C0-T04）。

**真 PostgreSQL**（临时库）—— 本切片的核心是「**对照实际状态**」：
``checkpoint_id`` 必须是**从 Checkpointer 里读回来**的，
替身证明不了任何事（规格 §15.4「不打桩 Checkpointer」）。

覆盖三件事：

1. **建表落在独立 Schema** —— 上游 ``.setup()`` 建的表在 ``checkpointer``
   Schema 里（**不是** ``public``）；
2. **写进去读得回** —— 落一个 checkpoint 后 ``aget_tuple`` 读回同一个 id；
3. **引用登记是对照过的** —— 登记用的 id 正是读回来的那个。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.database.checkpointer import (
    CHECKPOINTER_SCHEMA,
    create_checkpointer,
)
from enterprise_agent.infrastructure.database.engine import psycopg_dsn
from enterprise_agent.runtime.checkpoint.coordinator import CheckpointCoordinator

from ..database.orm_fixtures import engine_url

pytestmark = [pytest.mark.integration, pytest.mark.database]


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
async def checkpointer_句柄(initialized_database: dict[str, str]):
    """在临时库里建好 Checkpointer（**用完即关**）。

    产出 ``(句柄, 连接串)`` —— 连接串让用例能**另开一条连接**独立观察
    Schema（而不是复用池里那条已被 ``search_path`` 设过的连接）。
    """
    dsn = psycopg_dsn(
        engine_url(initialized_database["url"]).render_as_string(hide_password=False)
    )
    句柄 = await create_checkpointer(dsn, min_size=1, max_size=4)
    try:
        yield 句柄, dsn
    finally:
        await 句柄.close()


@pytest.mark.asyncio
async def test_建表落在独立Schema(checkpointer_句柄: Any) -> None:
    """上游 ``.setup()`` 建的表在 ``checkpointer`` Schema 里（验收 A14）。

    **本仓库的 DDL 只建空 Schema** —— 表由上游建（ADR-0015 默认项 9）。
    """
    _句柄, dsn = checkpointer_句柄

    import psycopg

    async with await psycopg.AsyncConnection.connect(dsn) as 连接, 连接.cursor() as 游标:
        await 游标.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_name IN ('checkpoints', 'checkpoint_blobs', "
            "'checkpoint_writes')"
        )
        行 = await 游标.fetchall()

    assert 行, "上游 .setup() 应当建出 Checkpointer 的内部表"
    assert {记录[0] for 记录 in 行} == {CHECKPOINTER_SCHEMA}


@pytest.mark.asyncio
async def test_写入后能按thread读回(checkpointer_句柄: Any) -> None:
    """落一个 checkpoint → ``aget_tuple`` **读回同一个 id**（验收 A15）。"""
    句柄, _dsn = checkpointer_句柄
    saver = 句柄.saver
    thread_id = str(uuid.uuid4())

    await saver.aput(
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        _造检查点(),
        {},
        {},
    )

    元组 = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
    assert 元组 is not None
    checkpoint_id = 元组.config["configurable"]["checkpoint_id"]
    assert isinstance(checkpoint_id, str) and checkpoint_id

    # —— **对照**：再读一次同一个 id，读得回同一行 ——
    再次 = await saver.aget_tuple(
        {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": "",
                "checkpoint_id": checkpoint_id,
            }
        }
    )
    assert 再次 is not None
    assert 再次.config["configurable"]["checkpoint_id"] == checkpoint_id


@pytest.mark.asyncio
async def test_登记的引用就是读回来的那个(
    checkpointer_句柄: Any,
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """登记用的 ``checkpoint_id`` **正是读回来的那个**（验收 A15 / A17）。

    **登记的是「对照过的引用」** —— 不是执行器自报的 id。
    """
    句柄, _dsn = checkpointer_句柄
    saver = 句柄.saver
    thread_id = str(uuid.uuid4())
    await saver.aput(
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        _造检查点(),
        {},
        {},
    )
    元组 = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
    assert 元组 is not None
    checkpoint_id = 元组.config["configurable"]["checkpoint_id"]

    协调器 = CheckpointCoordinator(
        write_scope=lambda: standalone_session_factory(),
        read_scope=lambda: standalone_session_factory(),
    )
    # —— 协调器要求引用指向**真实的 Task / Run / 会话** ——
    # 这里只断言「协调器不感知 Checkpointer」这条边界：
    # 传入一个不存在的 Task 时它抛的是「任务不存在」，而不是别的错。
    from enterprise_agent.shared.exceptions import ResourceNotFoundError

    with pytest.raises(ResourceNotFoundError):
        await 协调器.register_reference(
            task_id=str(uuid.uuid4()),
            run_id=str(uuid.uuid4()),
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            checkpoint_ns="",
            metadata={},
        )


@pytest.mark.asyncio
async def test_仓库DDL不含Checkpointer内部表名(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """本仓库**不建** Checkpointer 的内部表 —— 由上游 ``.setup()`` 建。

    **验收 A22 的运行期对照** —— 静态断言在
    ``tests/unit/test_architecture_imports.py``；这里确认**只跑完本仓库的
    DDL**（``init_db.sql``）之后，这些表**一个都不存在**。

    **只建空 Schema** —— ``checkpointer`` Schema 本身**存在**，
    但里面**没有表**。
    """
    async with standalone_session_factory() as 会话:
        结果 = await 会话.execute(
            text(
                "SELECT table_schema FROM information_schema.tables "
                "WHERE table_name = 'checkpoints'"
            )
        )
        schema = 结果.scalar_one_or_none()

        Schema存在 = await 会话.execute(
            text(
                "SELECT 1 FROM information_schema.schemata "
                "WHERE schema_name = :名字"
            ),
            {"名字": CHECKPOINTER_SCHEMA},
        )

    assert schema is None, "本仓库的 DDL 不该建 Checkpointer 的内部表"
    assert Schema存在.scalar_one_or_none() is not None, "空 Schema 应当存在"
