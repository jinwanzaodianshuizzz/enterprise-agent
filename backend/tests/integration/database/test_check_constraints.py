"""3.4 CHECK 约束测试：枚举取值与「三选一」主体约束按设计生效。

覆盖：

* 数据库里的 CHECK 约束集合与设计文档推导出的集合**完全一致**
  （既不缺，也不多 —— 不引入设计文档没要求的 CHECK）；
* 每个枚举型 CHECK：合法值写入成功，非法值被数据库拒绝；
* 每个主体三列式 CHECK：恰好一项非空才允许写入，0 项 / 2 项非空都被拒绝。

设计文档没有要求的取值集合不会被臆造：本测试的期望全部来自
``docs/database/database-design.md`` 的解析结果。
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from . import catalog
from .design_spec import CheckSpec, load_design_spec
from .row_factory import RowFactory

pytestmark = [pytest.mark.integration, pytest.mark.database]

SPEC = load_design_spec()
CREATED_TABLES = set(SPEC.created_tables)

ENUM_CHECKS = sorted(
    (c for c in SPEC.checks() if c.kind == "enum" and c.table in CREATED_TABLES),
    key=lambda c: (c.table, c.column or ""),
)
SUBJECT_CHECKS = sorted(
    (c for c in SPEC.checks() if c.kind == "subject" and c.table in CREATED_TABLES),
    key=lambda c: c.table,
)

#: 明确不在任何枚举集合里的取值
INVALID_VALUE = "__INVALID_VALUE__"


def _check_id(check: CheckSpec) -> str:
    return f"{check.table}.{check.column}"


def _可空枚举列(check: CheckSpec) -> bool:
    """该枚举 CHECK 所在列是否可空。

    ``CheckSpec.column`` 与 ``TableSpec.column()`` 的返回都可能是 None ——
    这里集中做一次判空，避免每个用例各写一遍断言。
    """
    if check.column is None:
        return False
    column = SPEC.tables[check.table].column(check.column)
    return column is not None and column.nullable


# --------------------------------------------------------------------------------------
# 结构一致性
# --------------------------------------------------------------------------------------


def test_check约束集合与设计文档一致(conn: psycopg.Connection) -> None:
    """逐条比对 CHECK 约束：既不缺，也不多。"""
    actual: set[tuple[Any, ...]] = set()
    for check in catalog.list_checks(conn):
        kind, columns, values = catalog.parse_check(check.definition)
        if kind == "enum":
            actual.add((check.table, "enum", columns[0], values))
        elif kind == "subject":
            actual.add((check.table, "subject", columns, ()))
        else:
            pytest.fail(f"无法解析的 CHECK 约束：{check.table}.{check.name} → {check.definition}")

    expected: set[tuple[Any, ...]] = set()
    for spec_check in SPEC.checks():
        if spec_check.table not in CREATED_TABLES:
            continue
        if spec_check.kind == "enum":
            expected.add((spec_check.table, "enum", spec_check.column, spec_check.values))
        else:
            expected.add((spec_check.table, "subject", spec_check.columns, ()))

    assert actual == expected, (
        f"仅数据库中存在：{sorted(actual - expected)}；"
        f"仅设计文档中存在：{sorted(expected - actual)}"
    )


def test_check约束数量符合预期() -> None:
    assert len(ENUM_CHECKS) == 50
    assert len(SUBJECT_CHECKS) == 3


# --------------------------------------------------------------------------------------
# 枚举型 CHECK
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("check", ENUM_CHECKS, ids=_check_id)
def test_枚举check拒绝非法值(
    conn: psycopg.Connection, row_factory: RowFactory, check: CheckSpec
) -> None:
    """写入取值集合之外的值 → 数据库必须拒绝（23514 CHECK 违例）。"""
    assert check.column is not None
    values = row_factory.make_row(check.table, overrides={check.column: INVALID_VALUE})

    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        row_factory.insert(check.table, values)


@pytest.mark.parametrize(
    ("check", "value"),
    [(check, value) for check in ENUM_CHECKS for value in check.values],
    ids=[
        f"{check.table}.{check.column}={value}" for check in ENUM_CHECKS for value in check.values
    ],
)
def test_枚举check接受合法值(
    conn: psycopg.Connection, row_factory: RowFactory, check: CheckSpec, value: str
) -> None:
    """写入取值集合之内的每个值 → 必须写入成功。"""
    assert check.column is not None
    values = row_factory.make_row(check.table, overrides={check.column: value})
    row = row_factory.insert(check.table, values)
    assert row[check.column] == value


@pytest.mark.parametrize(
    "check",
    [c for c in ENUM_CHECKS if _可空枚举列(c)],
    ids=lambda c: f"{c.table}.{c.column}",
)
def test_枚举check允许NULL(
    conn: psycopg.Connection, row_factory: RowFactory, check: CheckSpec
) -> None:
    """可空列写 NULL 不受 CHECK 约束影响（SQL 标准语义：NULL 结果为 UNKNOWN）。"""
    assert check.column is not None
    values = row_factory.make_row(check.table, overrides={check.column: None})
    row_factory.insert(check.table, values)


# --------------------------------------------------------------------------------------
# 主体三列式 CHECK
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("check", SUBJECT_CHECKS, ids=lambda c: c.table)
def test_主体check拒绝全部为空(
    conn: psycopg.Connection, row_factory: RowFactory, check: CheckSpec
) -> None:
    """三列全空 → 违反 num_nonnulls(...) = 1。"""
    overrides: dict[str, Any] = {column: None for column in check.columns}
    values = row_factory.make_row(check.table, overrides=overrides)

    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        row_factory.insert(check.table, values)


@pytest.mark.parametrize("check", SUBJECT_CHECKS, ids=lambda c: c.table)
def test_主体check拒绝两项非空(
    conn: psycopg.Connection, row_factory: RowFactory, check: CheckSpec
) -> None:
    """两列同时非空 → 同样违反 num_nonnulls(...) = 1。"""
    first, second = check.columns[0], check.columns[1]
    values = row_factory.make_row(
        check.table,
        subject_column=first,
        require_not_null={second},
        null_columns={column for column in check.columns if column not in (first, second)},
    )

    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        row_factory.insert(check.table, values)


@pytest.mark.parametrize("check", SUBJECT_CHECKS, ids=lambda c: c.table)
def test_主体check接受恰好一项非空(
    conn: psycopg.Connection, row_factory: RowFactory, check: CheckSpec
) -> None:
    """恰好一列非空 → 写入成功。"""
    chosen = check.columns[0]
    values = row_factory.make_row(
        check.table,
        subject_column=chosen,
        null_columns={column for column in check.columns if column != chosen},
    )
    row = row_factory.insert(check.table, values)
    assert row[chosen] is not None
    for column in check.columns:
        if column != chosen:
            assert row[column] is None
