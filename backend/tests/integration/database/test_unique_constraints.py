"""3.3 唯一约束测试：唯一约束与部分唯一索引按设计生效。

覆盖：

* 普通 UNIQUE 约束（单列 / 复合）—— 设计文档逐条列出的 25 条；
* 部分唯一索引 —— 16 条，其中重点是：
  * ``runtime.session_lock`` 的 ``UNIQUE (session_id) WHERE released_at IS NULL``
    （一个 Session 只能有一个活动 Run）；
  * ``runtime.outbox_event`` 的 ``UNIQUE (tenant_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL``（Outbox 业务幂等键）；
  * ``app.agent_config`` / ``app.prompt_template`` 的**成对**部分唯一索引
    （NULL 语义 = 全局，§2.7 模式一）；
  * ``app.tool_permission`` / ``app.knowledge_permission`` /
    ``knowledge.document_access`` 的**分主体**部分唯一索引（§2.7 模式二）。

每条约束都用「合法组合写入成功 + 非法组合被拒绝」的方式验证，不只看 catalog。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest

from . import catalog
from .design_spec import UniqueSpec, load_design_spec
from .row_factory import RowFactory

pytestmark = [pytest.mark.integration, pytest.mark.database]

SPEC = load_design_spec()
CREATED_TABLES = set(SPEC.created_tables)

PLAIN_UNIQUES = sorted(
    (u for u in SPEC.plain_uniques() if u.table in CREATED_TABLES),
    key=lambda u: (u.table, u.columns),
)
PARTIAL_UNIQUES = sorted(
    (u for u in SPEC.partial_uniques() if u.table in CREATED_TABLES),
    key=lambda u: (u.table, u.columns),
)


def _unique_id(spec: UniqueSpec) -> str:
    return f"{spec.table}[{','.join(spec.columns)}]" + (
        f" WHERE {spec.predicate}" if spec.predicate else ""
    )


@dataclass
class PredicatePlan:
    """部分唯一索引谓词的「满足 / 不满足」两套写法。"""

    satisfy: dict[str, Any]
    escape: dict[str, Any]
    predicate_columns: tuple[str, ...]


def build_predicate_plan(factory: RowFactory, table: str, predicate: str) -> PredicatePlan:
    """把谓词翻成造行参数。

    谓词形态只有四种（设计文档 §2.7 模式一 / 模式二）：

    * ``col IS NULL`` / ``col IS NOT NULL``；
    * 裸列名（``is_default``）；
    * 主体三列式里的 ``user_id IS NOT NULL`` 等。
    """
    info = factory.tables[table]
    subject_columns = tuple(info.subject_columns)

    if match := re.fullmatch(r"(\w+) IS NOT NULL", predicate):
        column = match.group(1)
        satisfy: dict[str, Any] = {"require_not_null": {column}}
        escape: dict[str, Any] = {"null_columns": {column}}
    elif match := re.fullmatch(r"(\w+) IS NULL", predicate):
        column = match.group(1)
        satisfy = {"null_columns": {column}}
        escape = {"require_not_null": {column}}
    else:
        column = predicate.strip()
        column_type = info.column(column).type_text
        truthy = True if column_type == "boolean" else "1"
        falsy = False if column_type == "boolean" else "0"
        satisfy = {"overrides": {column: truthy}}
        escape = {"overrides": {column: falsy}}

    if column in subject_columns:
        # 主体三列式：谓词列非空时其余主体列必须为空；
        # 「逃逸行」改用另一个主体列，保持 CHECK (num_nonnulls(...) = 1) 成立。
        satisfy = {**satisfy, "subject_column": column}
        others = [c for c in subject_columns if c != column]
        escape = {**escape, "subject_column": others[0] if others else None}

    return PredicatePlan(satisfy=satisfy, escape=escape, predicate_columns=(column,))


# --------------------------------------------------------------------------------------
# 结构一致性
# --------------------------------------------------------------------------------------


def test_唯一约束集合与设计文档一致(conn: psycopg.Connection) -> None:
    """普通 UNIQUE 约束：一条不多、一条不少。"""
    actual = {(u.table, u.columns) for u in catalog.list_unique_constraints(conn)}
    expected = {(u.table, u.columns) for u in PLAIN_UNIQUES}
    assert actual == expected, (
        f"仅数据库中存在：{sorted(actual - expected)}；"
        f"仅设计文档中存在：{sorted(expected - actual)}"
    )


def test_部分唯一索引集合与设计文档一致(conn: psycopg.Connection) -> None:
    """部分唯一索引（含谓词）：一条不多、一条不少。"""
    actual = {(u.table, u.columns, u.predicate) for u in catalog.list_partial_unique_indexes(conn)}
    expected = {(u.table, u.columns, u.predicate) for u in PARTIAL_UNIQUES}
    assert actual == expected, (
        f"仅数据库中存在：{sorted(actual - expected)}；"
        f"仅设计文档中存在：{sorted(expected - actual)}"
    )


def test_唯一约束数量符合预期() -> None:
    assert len(PLAIN_UNIQUES) == 27
    assert len(PARTIAL_UNIQUES) == 16


# --------------------------------------------------------------------------------------
# 普通唯一约束
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("unique", PLAIN_UNIQUES, ids=_unique_id)
def test_普通唯一约束拒绝重复(
    conn: psycopg.Connection, row_factory: RowFactory, unique: UniqueSpec
) -> None:
    """先写合法行，再写一行唯一列取值完全相同的行 → 必须被拒绝。"""
    first = row_factory.make_and_insert(unique.table, fill_unique_columns=True)

    duplicate_overrides = {column: first[column] for column in unique.columns}
    values = row_factory.make_row(
        unique.table, fill_unique_columns=True, overrides=duplicate_overrides
    )

    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        row_factory.insert(unique.table, values)


@pytest.mark.parametrize("unique", PLAIN_UNIQUES, ids=_unique_id)
def test_普通唯一约束允许不同取值(
    conn: psycopg.Connection, row_factory: RowFactory, unique: UniqueSpec
) -> None:
    """对照组：唯一列取值不同 → 必须写入成功。"""
    row_factory.make_and_insert(unique.table, fill_unique_columns=True)
    values = row_factory.make_row(unique.table, fill_unique_columns=True)
    row_factory.insert(unique.table, values)


# --------------------------------------------------------------------------------------
# 部分唯一索引
# --------------------------------------------------------------------------------------


def _merge_kwargs(
    plan_kwargs: dict[str, Any], overrides: dict[str, Any]
) -> dict[str, Any]:
    """把谓词方案与列覆盖合并成一份 make_row 参数（避免重复的关键字）。"""
    merged = dict(plan_kwargs)
    merged_overrides = dict(merged.pop("overrides", {}) or {})
    merged_overrides.update(overrides)
    merged["overrides"] = merged_overrides
    return merged


@pytest.mark.parametrize("unique", PARTIAL_UNIQUES, ids=_unique_id)
def test_部分唯一索引拒绝重复(
    conn: psycopg.Connection, row_factory: RowFactory, unique: UniqueSpec
) -> None:
    """满足谓词且键列取值相同 → 必须被拒绝。"""
    assert unique.predicate is not None
    plan = build_predicate_plan(row_factory, unique.table, unique.predicate)

    first = row_factory.make_and_insert(unique.table, **plan.satisfy)  # type: ignore[arg-type]

    duplicate_overrides = {column: first[column] for column in unique.columns}
    values = row_factory.make_row(unique.table, **_merge_kwargs(plan.satisfy, duplicate_overrides))

    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        row_factory.insert(unique.table, values)


@pytest.mark.parametrize("unique", PARTIAL_UNIQUES, ids=_unique_id)
def test_部分唯一索引不误伤谓词外的行(
    conn: psycopg.Connection, row_factory: RowFactory, unique: UniqueSpec
) -> None:
    """键列取值相同但**不满足谓词** → 必须写入成功（部分索引的语义）。"""
    assert unique.predicate is not None
    plan = build_predicate_plan(row_factory, unique.table, unique.predicate)

    first = row_factory.make_and_insert(unique.table, **plan.satisfy)  # type: ignore[arg-type]

    escape_overrides = {
        column: first[column] for column in unique.columns if column not in plan.predicate_columns
    }
    values = row_factory.make_row(unique.table, **_merge_kwargs(plan.escape, escape_overrides))
    row_factory.insert(unique.table, values)


# --------------------------------------------------------------------------------------
# 重点场景（设计文档点名的两条）
# --------------------------------------------------------------------------------------


def test_session_lock_同一session只允许一个活动锁(
    conn: psycopg.Connection, row_factory: RowFactory
) -> None:
    """「一个 Session 一个活动 Run」由数据库约束兜底，不依赖应用层检查（ADR-0019 三）。"""
    lock = row_factory.make_and_insert("runtime.session_lock")
    session_id = lock["session_id"]
    assert lock["released_at"] is None

    duplicate = row_factory.make_row("runtime.session_lock", overrides={"session_id": session_id})
    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        row_factory.insert("runtime.session_lock", duplicate)

    released = row_factory.make_row(
        "runtime.session_lock",
        overrides={"session_id": session_id},
        require_not_null={"released_at"},
    )
    row_factory.insert("runtime.session_lock", released)


def test_agent_config_成对部分唯一索引(conn: psycopg.Connection, row_factory: RowFactory) -> None:
    """全局配置（tenant_id IS NULL）按 (config_type, name) 唯一；租户配置按三元组唯一。"""
    global_config = row_factory.make_and_insert("app.agent_config", null_columns={"tenant_id"})
    assert global_config["tenant_id"] is None

    duplicate_global = row_factory.make_row(
        "app.agent_config",
        null_columns={"tenant_id"},
        overrides={"config_type": global_config["config_type"], "name": global_config["name"]},
    )
    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        row_factory.insert("app.agent_config", duplicate_global)

    # 租户作用域：同 (tenant_id, config_type, name) 也必须唯一
    tenant_config = row_factory.make_and_insert("app.agent_config")
    duplicate_tenant = row_factory.make_row(
        "app.agent_config",
        overrides={
            "tenant_id": tenant_config["tenant_id"],
            "config_type": tenant_config["config_type"],
            "name": tenant_config["name"],
        },
    )
    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        row_factory.insert("app.agent_config", duplicate_tenant)


def test_agent_config_全局配置不受租户配置影响(
    conn: psycopg.Connection, row_factory: RowFactory
) -> None:
    """同名同类型的全局配置与租户配置可以共存（两个部分索引互不干扰）。"""
    tenant_config = row_factory.make_and_insert("app.agent_config")
    global_config = row_factory.make_and_insert(
        "app.agent_config",
        null_columns={"tenant_id"},
        overrides={
            "config_type": tenant_config["config_type"],
            "name": tenant_config["name"],
        },
    )
    assert global_config["tenant_id"] is None
