"""3.2 外键测试：外键定义与行为符合设计文档。

校验内容：

* 数据库里的外键集合与设计文档推导出的外键集合**完全一致**；
* 每条外键的删除行为都是 ``ON DELETE RESTRICT``（ADR-0015 默认项 6）；
* 每条外键的列都有索引（ADR-0015 默认项 7）；
* 每条外键在**父行不存在**时拒绝写入（真正落库验证，不只看 catalog）。
"""

from __future__ import annotations

import uuid
from typing import Any

import psycopg
import pytest

from . import catalog
from .design_spec import ForeignKeySpec, load_design_spec
from .row_factory import RowFactory

pytestmark = [pytest.mark.integration, pytest.mark.database]

SPEC = load_design_spec()
CREATED_TABLES = set(SPEC.created_tables)

EXPECTED_FOREIGN_KEYS = sorted(
    (fk for fk in SPEC.foreign_keys() if fk.table in CREATED_TABLES),
    key=lambda fk: (fk.table, fk.column, fk.parent_table, fk.parent_column),
)


def _actual_foreign_keys(conn: psycopg.Connection) -> set[ForeignKeySpec]:
    return {
        ForeignKeySpec(fk.table, fk.column, fk.parent_table, fk.parent_column)
        for fk in catalog.list_foreign_keys(conn)
    }


def test_外键集合与设计文档一致(conn: psycopg.Connection) -> None:
    """逐条比对：设计文档要求的外键一条不多、一条不少。"""
    expected = {
        ForeignKeySpec(fk.table, fk.column, fk.parent_table, fk.parent_column)
        for fk in EXPECTED_FOREIGN_KEYS
    }
    actual = _actual_foreign_keys(conn)
    assert actual == expected, (
        f"仅数据库中存在：{sorted((f.table, f.column) for f in actual - expected)}；"
        f"仅设计文档中存在：{sorted((f.table, f.column) for f in expected - actual)}"
    )


def test_外键数量符合预期(conn: psycopg.Connection) -> None:
    assert len(EXPECTED_FOREIGN_KEYS) == 123


@pytest.mark.parametrize("fk", EXPECTED_FOREIGN_KEYS, ids=lambda fk: f"{fk.table}.{fk.column}")
def test_外键删除行为为RESTRICT(conn: psycopg.Connection, fk: ForeignKeySpec) -> None:
    """全部外键使用 ON DELETE RESTRICT —— 审计类数据不随主体删除而消失。"""
    actual = {(item.table, item.column): item for item in catalog.list_foreign_keys(conn)}
    assert (fk.table, fk.column) in actual
    assert actual[(fk.table, fk.column)].on_delete == "RESTRICT"


@pytest.mark.parametrize("fk", EXPECTED_FOREIGN_KEYS, ids=lambda fk: f"{fk.table}.{fk.column}")
def test_外键列有索引(conn: psycopg.Connection, fk: ForeignKeySpec) -> None:
    """ADR-0015 默认项 7：所有 FK 列建索引。"""
    rows = conn.execute(
        """
        SELECT 1
        FROM pg_index x
        JOIN pg_class c ON c.oid = x.indrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s
          AND x.indkey[0] = (
              SELECT a.attnum FROM pg_attribute a
              WHERE a.attrelid = c.oid AND a.attname = %s
          )
        """,
        (fk.table.split(".")[0], fk.table.split(".")[1], fk.column),
    ).fetchall()
    assert rows, f"{fk.table}.{fk.column} 缺少索引（ADR-0015 默认项 7）"


@pytest.mark.parametrize("fk", EXPECTED_FOREIGN_KEYS, ids=lambda fk: f"{fk.table}.{fk.column}")
def test_父行不存在时拒绝写入(
    conn: psycopg.Connection, row_factory: RowFactory, fk: ForeignKeySpec
) -> None:
    """引用一个不存在的父行 → 数据库必须拒绝写入（23503 外键违例）。"""
    info = row_factory.tables[fk.table]
    column = info.column(fk.column)

    bogus: object
    bogus = uuid.uuid4() if column.type_text == "uuid" else f"__不存在__{uuid.uuid4().hex[:12]}"

    overrides: dict[str, Any] = {fk.column: bogus}
    # 主体三列式：若被测外键本身就是主体列，把其余主体列置空，
    # 保证撞上的是外键违例而不是 CHECK 违例
    if fk.column in info.subject_columns:
        for subject in info.subject_columns:
            if subject != fk.column:
                overrides[subject] = None

    values = row_factory.make_row(fk.table, overrides=overrides)

    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        row_factory.insert(fk.table, values)


@pytest.mark.parametrize("fk", EXPECTED_FOREIGN_KEYS, ids=lambda fk: f"{fk.table}.{fk.column}")
def test_父行存在时写入成功(
    conn: psycopg.Connection, row_factory: RowFactory, fk: ForeignKeySpec
) -> None:
    """对照组：父行存在时同样的写入必须成功（否则上一条只是在测「表是空的」）。"""
    info = row_factory.tables[fk.table]
    kwargs: dict[str, Any] = {}
    if fk.column in info.subject_columns:
        # 主体三列式：让被测列成为唯一非空的主体列
        kwargs["subject_column"] = fk.column
    values = row_factory.make_row(fk.table, **kwargs)
    row = row_factory.insert(fk.table, values)
    assert row[fk.column] is not None


def test_跨schema外键已启用(conn: psycopg.Connection) -> None:
    """ADR-0015 默认项 5：approval → runtime、knowledge → app 等跨 Schema 引用是硬约束。"""
    cross_schema = [
        fk
        for fk in catalog.list_foreign_keys(conn)
        if fk.table.split(".")[0] != fk.parent_table.split(".")[0]
    ]
    assert cross_schema, "应存在跨 Schema 外键"
    schemas = {fk.table.split(".")[0] for fk in cross_schema} | {
        fk.parent_table.split(".")[0] for fk in cross_schema
    }
    assert {"approval", "knowledge", "runtime", "app"} <= schemas
