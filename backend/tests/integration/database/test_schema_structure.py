"""3.1 结构测试：数据库结构与设计文档一致。

校验内容：

* 5 个业务 Schema 存在；
* Phase 0.2B 初始 DDL 的 **41 张表**全部存在，且不多不少；
* ``app.skill_definition`` **有意不预建**（ADR-0017 六，延后至 Phase 4）；
* **逐表逐列**核对列名 / 类型 / 可空 / 默认值（不只数表数量）；
* 逐表核对主键定义。
"""

from __future__ import annotations

import psycopg
import pytest

from . import catalog
from .design_spec import load_design_spec, normalize_catalog_default
from .paths import BUSINESS_SCHEMAS, DEFERRED_TABLES

pytestmark = [pytest.mark.integration, pytest.mark.database]

SPEC = load_design_spec()
CREATED_TABLES = sorted(SPEC.created_tables)
EXPECTED_TABLE_COUNT = 41


def test_五个业务schema齐全(conn: psycopg.Connection) -> None:
    """iam / app / runtime / approval / knowledge 五个 Schema 必须存在。"""
    assert set(BUSINESS_SCHEMAS) == {"iam", "app", "runtime", "approval", "knowledge"}
    assert catalog.list_schemas(conn) == set(BUSINESS_SCHEMAS)


def test_初始表数量为41(conn: psycopg.Connection) -> None:
    """Phase 0.2B 初始 DDL 恰好创建 41 张表（设计文档 42 张减去有意延期的 1 张）。"""
    assert EXPECTED_TABLE_COUNT == 41
    assert len(CREATED_TABLES) == EXPECTED_TABLE_COUNT
    assert len(catalog.list_tables(conn)) == EXPECTED_TABLE_COUNT


@pytest.mark.parametrize("table", CREATED_TABLES)
def test_表存在(conn: psycopg.Connection, table: str) -> None:
    """逐表确认存在。"""
    assert table in catalog.list_tables(conn)


def test_不存在设计文档之外的表(conn: psycopg.Connection) -> None:
    """数据库里不能多出设计文档没有定义的表。"""
    assert catalog.list_tables(conn) == set(CREATED_TABLES)


@pytest.mark.parametrize("table", sorted(DEFERRED_TABLES))
def test_延期的表未被预建(conn: psycopg.Connection, table: str) -> None:
    """``app.skill_definition`` 有意缺省，Phase 0.2B 不得预建（ADR-0017 六）。"""
    assert table in SPEC.tables, "设计文档应仍然定义该表"
    assert table not in catalog.list_tables(conn)


@pytest.mark.parametrize("table", CREATED_TABLES)
def test_列定义与设计文档一致(conn: psycopg.Connection, table: str) -> None:
    """逐表逐列核对：列名、类型、可空、默认值。"""
    expected = SPEC.tables[table]
    actual = {column.name: column for column in catalog.list_columns(conn) if column.table == table}

    assert set(actual) == set(expected.column_names), (
        f"{table} 的列集合与设计文档不一致："
        f"多出 {sorted(set(actual) - set(expected.column_names))}，"
        f"缺少 {sorted(set(expected.column_names) - set(actual))}"
    )

    for column in expected.columns:
        found = actual[column.name]
        assert found.type_text == column.type_text, (
            f"{table}.{column.name} 类型应为 {column.type_text}，实际 {found.type_text}"
        )
        assert found.nullable == column.nullable, (
            f"{table}.{column.name} 可空性应为 "
            f"{'可空' if column.nullable else 'NOT NULL'}，实际 {found.nullable}"
        )
        assert normalize_catalog_default(found.default) == column.default, (
            f"{table}.{column.name} 默认值应为 {column.default!r}，"
            f"实际 {normalize_catalog_default(found.default)!r}"
        )


@pytest.mark.parametrize("table", CREATED_TABLES)
def test_主键定义与设计文档一致(conn: psycopg.Connection, table: str) -> None:
    """逐表核对主键列（顺序敏感，复合主键按声明顺序）。"""
    expected = SPEC.tables[table].primary_key
    assert expected is not None, f"设计文档未解析出 {table} 的主键"
    actual = catalog.list_primary_keys(conn).get(table, ())
    assert tuple(actual) == tuple(expected.columns)


def test_每张表都有主键(conn: psycopg.Connection) -> None:
    """41 张表都必须有主键（ADR-0015 一：UUIDv7 主键）。"""
    primary_keys = catalog.list_primary_keys(conn)
    missing = sorted(set(CREATED_TABLES) - set(primary_keys))
    assert missing == []


def test_主键列类型与设计文档一致(conn: psycopg.Connection) -> None:
    """主键列的类型逐条对齐设计文档（ADR-0015 一：UUIDv7 主键）。"""
    columns = {(column.table, column.name): column for column in catalog.list_columns(conn)}
    for table, pk_columns in catalog.list_primary_keys(conn).items():
        for column in pk_columns:
            expected = SPEC.tables[table].column(column)
            assert expected is not None, f"设计文档缺少列 {table}.{column}"
            assert columns[(table, column)].type_text == expected.type_text


def test_主键列除IAM例外外均为uuid(conn: psycopg.Connection) -> None:
    """ADR-0015 一：主键统一 uuid；IAM 两处例外 —— 权限码与外部部门编码。"""
    exceptions = {
        ("iam.permission", "code"),  # 权限码直接作主键
        ("iam.role_permission", "permission_code"),  # 复合主键的第二列 = 权限码
        ("iam.user_department", "department_id"),  # 外部组织架构部门编码
    }
    columns = {(column.table, column.name): column for column in catalog.list_columns(conn)}
    for table, pk_columns in catalog.list_primary_keys(conn).items():
        for column in pk_columns:
            if (table, column) in exceptions:
                continue
            assert columns[(table, column)].type_text == "uuid", (
                f"{table}.{column} 的主键类型应为 uuid"
            )
