"""通用行工厂：为任意表生成「满足全部约束」的合法行。

约束测试需要在任意表上插入合法数据 / 非法数据。若为每张表手写夹具，
既冗长又容易与设计漂移；本模块改为**从 catalog 推导**：

* CHECK 约束 → 枚举列取允许集合中的值；
* UNIQUE 约束 → 唯一成员列取随机值（避免互相冲突）；
* NOT NULL 列 → 按类型生成占位值；
* 外键列 → 递归创建父行并引用其主键（遇循环依赖则置空可空列）。

因此「往这张表插一行」永远只需要一行调用，且不需要维护任何硬编码夹具。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import catalog


class CycleDetectedError(Exception):
    """递归创建父行时检测到循环依赖。"""


@dataclass
class ColumnInfo:
    name: str
    type_text: str
    nullable: bool
    has_default: bool
    enum_values: tuple[str, ...] = ()
    is_unique_member: bool = False


@dataclass
class ForeignKeyInfo:
    column: str
    parent_table: str
    parent_column: str


@dataclass
class TableInfo:
    name: str
    schema: str
    table: str
    columns: dict[str, ColumnInfo] = field(default_factory=dict)
    foreign_keys: list[ForeignKeyInfo] = field(default_factory=list)
    subject_columns: tuple[str, ...] = ()
    primary_key: tuple[str, ...] = ()

    def column(self, name: str) -> ColumnInfo:
        return self.columns[name]


class RowFactory:
    """按 catalog 推导的行工厂。"""

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn
        self.tables: dict[str, TableInfo] = {}
        self._load()

    # -- catalog 装载 ------------------------------------------------------------
    def _load(self) -> None:
        tables: dict[str, TableInfo] = {}

        def table_info(table: str) -> TableInfo:
            if table not in tables:
                schema, _, name = table.partition(".")
                tables[table] = TableInfo(name=table, schema=schema, table=name)
            return tables[table]

        for column in catalog.list_columns(self.conn):
            info = table_info(column.table)
            info.columns[column.name] = ColumnInfo(
                name=column.name,
                type_text=column.type_text,
                nullable=column.nullable,
                has_default=column.default is not None,
            )

        for fk in catalog.list_foreign_keys(self.conn):
            table_info(fk.table).foreign_keys.append(
                ForeignKeyInfo(fk.column, fk.parent_table, fk.parent_column)
            )

        for unique in catalog.list_unique_constraints(self.conn):
            info = table_info(unique.table)
            for unique_column in unique.columns:
                if unique_column in info.columns:
                    info.columns[unique_column].is_unique_member = True

        for unique in catalog.list_partial_unique_indexes(self.conn):
            info = table_info(unique.table)
            for unique_column in unique.columns:
                if unique_column in info.columns:
                    info.columns[unique_column].is_unique_member = True

        for check in catalog.list_checks(self.conn):
            kind, columns, values = catalog.parse_check(check.definition)
            info = table_info(check.table)
            if kind == "subject":
                info.subject_columns = columns
            elif kind == "enum" and columns[0] in info.columns:
                info.columns[columns[0]].enum_values = values

        for table, pk_columns in catalog.list_primary_keys(self.conn).items():
            table_info(table).primary_key = pk_columns

        self.tables = tables

    # -- 取值 --------------------------------------------------------------------
    @staticmethod
    def _random_value(type_text: str) -> object:
        if type_text == "uuid":
            return uuid.uuid4()
        if type_text == "integer":
            return 1000
        if type_text == "bigint":
            return 1000
        if type_text == "boolean":
            return True
        if type_text == "jsonb":
            return Jsonb({})
        if type_text.startswith("character varying"):
            return f"v{uuid.uuid4().hex[:12]}"
        if type_text == "timestamp with time zone":
            return datetime.now(UTC)
        return f"v{uuid.uuid4().hex[:12]}"

    def _default_subject_column(self, info: TableInfo) -> str | None:
        for candidate in ("user_id", "role_id", "department_id"):
            if candidate in info.columns:
                return candidate
        return None

    # -- 造行 --------------------------------------------------------------------
    def make_row(
        self,
        table: str,
        *,
        overrides: dict[str, object] | None = None,
        null_columns: set[str] | None = None,
        require_not_null: set[str] | None = None,
        subject_column: str | None = None,
        fill_unique_columns: bool = False,
    ) -> dict[str, object]:
        """生成一行的列值（不落库）。

        :param overrides: 显式列值（含 ``None`` 表示写 NULL），优先级最高。
        :param null_columns: 强制置 NULL 的列。
        :param require_not_null: 强制非空的列（外键列会引用新建的父行）。
        :param subject_column: 「三选一」主体列中哪一列非空。
        :param fill_unique_columns: 是否给「可空但属于唯一约束」的列也填值。
        """
        info = self.tables[table]
        overrides = dict(overrides or {})
        null_columns = set(null_columns or ())
        require_not_null = set(require_not_null or ())

        chosen_subject = subject_column
        if chosen_subject is None and info.subject_columns:
            chosen_subject = self._default_subject_column(info)

        values: dict[str, object] = {}

        # 1) 外键列：递归创建父行
        for fk in info.foreign_keys:
            column = fk.column
            if column in overrides or column in null_columns:
                continue
            if (
                info.subject_columns
                and column in info.subject_columns
                and column != chosen_subject
                and column not in require_not_null
            ):
                # 主体三列式：只让被选中的那一列非空
                continue
            try:
                parent = self._ensure_parent(fk.parent_table)
            except CycleDetectedError:
                if info.columns[column].nullable:
                    continue
                raise
            values[column] = parent[fk.parent_column]

        # 2) 其余列
        for name, column_info in info.columns.items():
            if name in values or name in overrides:
                continue
            if name in null_columns:
                continue
            if column_info.enum_values:
                values[name] = column_info.enum_values[0]
            elif (
                name in require_not_null
                or (not column_info.nullable and not column_info.has_default)
                or (column_info.is_unique_member and fill_unique_columns)
            ):
                values[name] = self._random_value(column_info.type_text)

        values.update(overrides)
        return values

    # -- 造父行 ------------------------------------------------------------------
    def _ensure_parent(self, table: str, stack: tuple[str, ...] = ()) -> dict[str, object]:
        if table in stack:
            raise CycleDetectedError(table)
        info = self.tables[table]
        values: dict[str, object] = {}

        for fk in info.foreign_keys:
            column = fk.column
            if (
                info.subject_columns
                and column in info.subject_columns
                and column != self._default_subject_column(info)
            ):
                continue
            try:
                parent = self._ensure_parent(fk.parent_table, (*stack, table))
            except CycleDetectedError:
                if info.columns[column].nullable:
                    continue
                raise
            values[column] = parent[fk.parent_column]

        for name, column_info in info.columns.items():
            if name in values:
                continue
            if column_info.enum_values:
                values[name] = column_info.enum_values[0]
            elif (
                not column_info.nullable and not column_info.has_default
            ) or column_info.is_unique_member:
                values[name] = self._random_value(column_info.type_text)

        return self.insert(table, values)

    # -- 落库 --------------------------------------------------------------------
    def insert(self, table: str, values: dict[str, object]) -> dict[str, object]:
        columns = list(values)
        statement = sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING *").format(
            sql.Identifier(table.split(".")[0], table.split(".")[1]),
            sql.SQL(", ").join(sql.Identifier(column) for column in columns),
            sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        )
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(statement, [values[column] for column in columns])
            row = cur.fetchone()
        assert row is not None
        return dict(row)

    def make_and_insert(self, table: str, **kwargs: object) -> dict[str, object]:
        """造行并插入，返回落库后的整行。"""
        return self.insert(table, self.make_row(table, **kwargs))  # type: ignore[arg-type]
