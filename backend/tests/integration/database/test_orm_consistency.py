"""ORM ↔ 真实数据库一致性守卫（Phase 0.5C-01 · EA-05C01-T04 · Issue #20）。

**守什么**：ORM 声明的结构与真实库**逐项一致**（Spec D13）。

**方向**：只拦「ORM 声明了、库里没有」的一侧。
「库里有、ORM 未映射」**不失败** —— 分批映射的中间状态是合法的。

**模型装配入口采用显式导入清单**（工单 #17 第 6 条）：
本文件**逐个 import** 已映射的 17 张表所在的模型模块 ——
清单可评审；漏导入会因跨 schema 外键字符串解析失败而**立刻失败**，
不会静默少比一张表。
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest

# —— 显式导入清单（已映射的 18 张表）——
from enterprise_agent.application.config.models import (  # noqa: F401
    AgentConfig,
    ConfigRevision,
    ConfigSnapshot,
)
from enterprise_agent.application.iam.models import Tenant, User  # noqa: F401
from enterprise_agent.infrastructure.database.orm import metadata
from enterprise_agent.runtime.checkpoint.models import (  # noqa: F401
    ExecutionCheckpointRef,
)
from enterprise_agent.runtime.event.models import AgentEvent  # noqa: F401
from enterprise_agent.runtime.message.models import AgentMessage  # noqa: F401
from enterprise_agent.runtime.outbox.models import OutboxEvent  # noqa: F401
from enterprise_agent.runtime.run.models import AgentRun  # noqa: F401
from enterprise_agent.runtime.session.models import AgentSession  # noqa: F401
from enterprise_agent.runtime.task.models import AgentTask  # noqa: F401
from enterprise_agent.runtime.worker.models import Worker, WorkerLease  # noqa: F401

from .orm_guard import CatalogSnapshot, build_snapshot, compare_orm_with_catalog

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 已映射的 **18 张**表（首批 13 张 + ``runtime.session_lock``
#: + ``runtime.execution_checkpoint_run_ref`` + ``iam.role`` / ``iam.user_role``
#: + ``runtime.agent_message``）。
EXPECTED_TABLES = frozenset(
    {
        "iam.tenant",
        "iam.user",
        "iam.role",
        "iam.user_role",
        "runtime.agent_session",
        "runtime.session_lock",
        "runtime.agent_task",
        "runtime.agent_run",
        "runtime.agent_event",
        "runtime.agent_message",
        "runtime.worker",
        "runtime.worker_lease",
        "runtime.execution_checkpoint_ref",
        "runtime.execution_checkpoint_run_ref",
        "runtime.outbox_event",
        "app.agent_config",
        "app.config_revision",
        "app.config_snapshot",
    }
)


@pytest.fixture(scope="module")
def snapshot(database_url: str) -> Iterator[CatalogSnapshot]:
    """真实库的结构快照（模块级 —— 反射是只读且较慢）。"""
    连接 = psycopg.connect(database_url)
    try:
        yield build_snapshot(连接)
    finally:
        连接.close()


def test_已映射表集合恰好18张() -> None:
    """ORM 映射的表集合**恰好**等于已映射清单（18 张）。"""
    实际 = frozenset(f"{表.schema}.{表.name}" for 表 in metadata.tables.values())
    assert 实际 == EXPECTED_TABLES


def test_正向断言逐项一致(snapshot: CatalogSnapshot) -> None:
    """D13 的正向断言全部通过。

    比对口径是**混合**的：约束名逐字、取值域 / 类型 / 默认值语义归一化
    （详见 :mod:`tests.integration.database.orm_guard`）。
    """
    差异 = compare_orm_with_catalog(metadata, snapshot)
    assert not 差异, "ORM 映射与真实库不一致：\n" + "\n".join(差异)


def test_反向断言生效_映射不存在的表会失败(snapshot: CatalogSnapshot) -> None:
    """ORM 映射了 DDL 中不存在的表 → 守卫**失败**。

    构造方式：在独立的 ``MetaData`` 上挂一张库里没有的表，
    比对结果必须包含「表缺失」条目。
    """
    from sqlalchemy import Column, MetaData, String, Table

    临时 = MetaData()
    Table(
        "orm_guard_probe_table",
        临时,
        Column("id", String, primary_key=True),
        schema="runtime",
    )

    差异 = compare_orm_with_catalog(临时, snapshot)
    assert 差异, "守卫对不存在的表没有报错 —— 反向断言失效"
    assert any("[表缺失]" in 项 for 项 in 差异), 差异


def test_反向断言生效_多映射一列会失败() -> None:
    """ORM 声明了库里不存在的列 → 守卫失败（多余列）。"""
    from sqlalchemy import Column, MetaData, String, Table

    临时 = MetaData()
    Table(
        "agent_task",
        临时,
        Column("id", String, primary_key=True),
        Column("完全不存在的一列", String),
        schema="runtime",
    )

    补全 = CatalogSnapshot(
        tables=frozenset({"runtime.agent_task"}),
        columns={"runtime.agent_task": {"id": ("varchar(64)", False, None)}},
    )
    差异 = compare_orm_with_catalog(临时, 补全)
    assert any("[多余列]" in 项 for 项 in 差异), 差异


def test_反向断言生效_漏映射一列会失败() -> None:
    """库里有、ORM 漏映射的列 → 守卫失败（缺失列）。

    列集合**完全一致**是 D13 的正向断言 —— 漏映射同样是映射写错。
    """
    from sqlalchemy import Column, MetaData, String, Table

    临时 = MetaData()
    Table(
        "agent_task",
        临时,
        Column("id", String, primary_key=True),
        schema="runtime",
    )

    补全 = CatalogSnapshot(
        tables=frozenset({"runtime.agent_task"}),
        columns={
            "runtime.agent_task": {
                "id": ("varchar(64)", False, None),
                "库里有的一列": ("varchar(64)", True, None),
            }
        },
    )
    差异 = compare_orm_with_catalog(临时, 补全)
    assert any("[缺失列]" in 项 for 项 in 差异), 差异


def test_库里有而ORM未映射不失败(snapshot: CatalogSnapshot) -> None:
    """「DDL 有而 ORM 未映射」**不**导致守卫失败。

    用真实的全量表集合验证：库里远不止 ORM 映射的 17 张，
    但正向断言依然全绿。
    """
    库中表数 = len(snapshot.tables)
    assert 库中表数 > len(EXPECTED_TABLES), (
        "库里表数应多于已映射的 17 张 —— 若相等则本用例失去意义"
    )

    差异 = compare_orm_with_catalog(metadata, snapshot)
    assert not 差异, "\n".join(差异)


def test_未映射表清单可输出(snapshot: CatalogSnapshot) -> None:
    """未映射表清单可计算（供人工对照，**不作为失败条件**）。"""
    已映射 = frozenset(f"{表.schema}.{表.name}" for 表 in metadata.tables.values())
    未映射 = sorted(snapshot.tables - 已映射)
    assert 未映射, "库里应有未映射的表"
    # ``runtime.agent_message`` 已于 Phase 1.2 映射 —— 不再是未映射表。
    assert "runtime.agent_message" not in 未映射
    assert "runtime.agent_task_context" in 未映射
