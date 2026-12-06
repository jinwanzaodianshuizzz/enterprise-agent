"""PostgreSQL catalog 内省工具。

只做「读结构」，不写业务数据。返回结构与 :mod:`design_spec` 中的期望结构对齐，
方便逐项比对。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import psycopg

from .paths import BUSINESS_SCHEMAS


@dataclass(frozen=True)
class CatalogColumn:
    table: str
    name: str
    type_text: str
    nullable: bool
    default: str | None
    position: int


@dataclass(frozen=True)
class CatalogForeignKey:
    table: str
    column: str
    parent_table: str
    parent_column: str
    on_delete: str
    name: str


@dataclass(frozen=True)
class CatalogUnique:
    table: str
    columns: tuple[str, ...]
    predicate: str | None
    name: str


@dataclass(frozen=True)
class CatalogCheck:
    table: str
    name: str
    definition: str


@dataclass(frozen=True)
class CatalogSequence:
    schema: str
    name: str
    data_type: str


#: ``confdeltype`` → ON DELETE 行为
ON_DELETE_BEHAVIOR = {
    "a": "NO ACTION",
    "r": "RESTRICT",
    "c": "CASCADE",
    "n": "SET NULL",
    "d": "SET DEFAULT",
}


def _on_delete_behavior(code: str | None) -> str:
    """把 ``pg_constraint.confdeltype`` 字母码翻译成可读文本。

    未知码（理论上不会出现）返回 ``UNKNOWN`` 而非 ``None`` ——
    断言失败时能一眼看出「拿到的是意料之外的值」。
    """
    if code is None:
        return "UNKNOWN"
    return ON_DELETE_BEHAVIOR.get(code, code)


def normalize_predicate(raw: str) -> str:
    """归一索引谓词（去空白、去最外层括号）。"""
    predicate = " ".join(raw.split())
    while predicate.startswith("(") and predicate.endswith(")"):
        predicate = predicate[1:-1].strip()
    return predicate


def list_tables(conn: psycopg.Connection) -> set[str]:
    """返回业务 Schema 下的 ``schema.table`` 集合。"""
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind = 'r'
          AND n.nspname = ANY(%s)
        """,
        (list(BUSINESS_SCHEMAS),),
    ).fetchall()
    return {f"{row[0]}.{row[1]}" for row in rows}


def list_schemas(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT nspname FROM pg_namespace WHERE nspname = ANY(%s)",
        (list(BUSINESS_SCHEMAS),),
    ).fetchall()
    return {row[0] for row in rows}


def list_columns(conn: psycopg.Connection) -> list[CatalogColumn]:
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname, a.attname,
               format_type(a.atttypid, a.atttypmod),
               a.attnotnull,
               pg_get_expr(d.adbin, d.adrelid),
               a.attnum
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE a.attnum > 0
          AND NOT a.attisdropped
          AND c.relkind = 'r'
          AND n.nspname = ANY(%s)
        ORDER BY n.nspname, c.relname, a.attnum
        """,
        (list(BUSINESS_SCHEMAS),),
    ).fetchall()
    return [
        CatalogColumn(
            table=f"{row[0]}.{row[1]}",
            name=row[2],
            type_text=row[3],
            nullable=not row[4],
            default=row[5],
            position=row[6],
        )
        for row in rows
    ]


def list_primary_keys(conn: psycopg.Connection) -> dict[str, tuple[str, ...]]:
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname, a.attname, k.ord
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
        WHERE con.contype = 'p' AND n.nspname = ANY(%s)
        ORDER BY n.nspname, c.relname, k.ord
        """,
        (list(BUSINESS_SCHEMAS),),
    ).fetchall()
    result: dict[str, list[str]] = {}
    for schema, table, column, _ in rows:
        result.setdefault(f"{schema}.{table}", []).append(column)
    return {table: tuple(columns) for table, columns in result.items()}


def list_foreign_keys(conn: psycopg.Connection) -> list[CatalogForeignKey]:
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname, a.attname,
               pn.nspname, pc.relname, pa.attname,
               con.confdeltype, con.conname
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_class pc ON pc.oid = con.confrelid
        JOIN pg_namespace pn ON pn.oid = pc.relnamespace
        JOIN LATERAL unnest(con.conkey, con.confkey) WITH ORDINALITY AS k(attnum, pattnum, ord)
             ON TRUE
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
        JOIN pg_attribute pa ON pa.attrelid = pc.oid AND pa.attnum = k.pattnum
        WHERE con.contype = 'f' AND n.nspname = ANY(%s)
        ORDER BY n.nspname, c.relname, con.conname
        """,
        (list(BUSINESS_SCHEMAS),),
    ).fetchall()
    return [
        CatalogForeignKey(
            table=f"{row[0]}.{row[1]}",
            column=row[2],
            parent_table=f"{row[3]}.{row[4]}",
            parent_column=row[5],
            on_delete=_on_delete_behavior(row[6]),
            name=row[7],
        )
        for row in rows
    ]


def list_unique_constraints(conn: psycopg.Connection) -> list[CatalogUnique]:
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname, con.conname,
               array_agg(a.attname ORDER BY k.ord)
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
        WHERE con.contype = 'u' AND n.nspname = ANY(%s)
        GROUP BY n.nspname, c.relname, con.conname
        ORDER BY n.nspname, c.relname, con.conname
        """,
        (list(BUSINESS_SCHEMAS),),
    ).fetchall()
    return [
        CatalogUnique(
            table=f"{row[0]}.{row[1]}", columns=tuple(row[3]), predicate=None, name=row[2]
        )
        for row in rows
    ]


def list_partial_unique_indexes(conn: psycopg.Connection) -> list[CatalogUnique]:
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname, i.relname,
               array_agg(a.attname ORDER BY k.ord),
               pg_get_expr(x.indpred, c.oid)
        FROM pg_index x
        JOIN pg_class c ON c.oid = x.indrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_class i ON i.oid = x.indexrelid
        JOIN LATERAL unnest(x.indkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
        WHERE x.indisunique
          AND x.indpred IS NOT NULL
          AND n.nspname = ANY(%s)
        GROUP BY n.nspname, c.relname, i.relname, x.indpred, c.oid
        ORDER BY n.nspname, c.relname, i.relname
        """,
        (list(BUSINESS_SCHEMAS),),
    ).fetchall()
    return [
        CatalogUnique(
            table=f"{row[0]}.{row[1]}",
            columns=tuple(row[3]),
            predicate=normalize_predicate(row[4]),
            name=row[2],
        )
        for row in rows
    ]


def list_checks(conn: psycopg.Connection) -> list[CatalogCheck]:
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname, con.conname, pg_get_constraintdef(con.oid)
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE con.contype = 'c' AND n.nspname = ANY(%s)
        ORDER BY n.nspname, c.relname, con.conname
        """,
        (list(BUSINESS_SCHEMAS),),
    ).fetchall()
    return [
        CatalogCheck(table=f"{row[0]}.{row[1]}", name=row[2], definition=row[3]) for row in rows
    ]


def list_sequences(conn: psycopg.Connection) -> list[CatalogSequence]:
    rows = conn.execute(
        """
        SELECT n.nspname, c.relname, format_type(s.seqtypid, NULL)
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_sequence s ON s.seqrelid = c.oid
        ORDER BY n.nspname, c.relname
        """,
    ).fetchall()
    return [CatalogSequence(schema=row[0], name=row[1], data_type=row[2]) for row in rows]


# --------------------------------------------------------------------------------------
# CHECK 约束语义解析
# --------------------------------------------------------------------------------------

_SUBJECT_RE = re.compile(r"num_nonnulls\((?P<columns>[^)]*)\)\s*=\s*1")
_ARRAY_RE = re.compile(r"ARRAY\[(?P<values>[^\]]*)\]")
_COLUMN_ANY_RE = re.compile(r"(?P<column>\w+)(?:::\w+)?\s*=\s*ANY")
#: **单值等值形态**：``col = 'VALUE'::text``。
#:
#: PostgreSQL 会把**只有一个取值**的 ``IN`` 列表化简成等值比较
#: （``CHECK (col IN ('A'))`` → ``CHECK ((col = 'A'::text))``）——
#: 不认这一形态，单值枚举列（如 ``runtime.outbox_event.event_type``）
#: 就会被解析成 "unknown"，行工厂随即给它填一个**非法**随机值。
_SINGLE_VALUE_RE = re.compile(r"(?P<column>\w+)(?:::\w+)?\s*=\s*'(?P<value>[^']*)'")


def parse_check(definition: str) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """把 ``pg_get_constraintdef`` 的 CHECK 定义解析成 ``(kind, columns, values)``。

    * 主体三列式 → ``("subject", ("user_id", "role_id", "department_id"), ())``
    * 枚举式 → ``("enum", ("status",), ("ACTIVE", "DISABLED"))``
    """
    subject = _SUBJECT_RE.search(definition)
    if subject:
        columns = tuple(part.strip() for part in subject.group("columns").split(","))
        return "subject", columns, ()

    array = _ARRAY_RE.search(definition)
    column = _COLUMN_ANY_RE.search(definition)
    if array and column:
        values = tuple(re.findall(r"'([^']*)'", array.group("values")))
        return "enum", (column.group("column"),), values

    # **单值等值形态** —— 见 _SINGLE_VALUE_RE 的说明。
    single = _SINGLE_VALUE_RE.search(definition)
    if single:
        return "enum", (single.group("column"),), (single.group("value"),)

    return "unknown", (), ()


def fetch_scalar(conn: psycopg.Connection, query: str) -> Any:
    """执行一条返回单列单行的查询，返回该值。

    取代到处写 ``...fetchone()[0]`` 的写法 ——
    后者在类型检查上必然报「可能为 None」，而且行不存在时会抛
    难以理解的 ``TypeError``。这里统一把「取不到行」变成明确的断言失败。
    """
    row = conn.execute(query).fetchone()
    assert row is not None, f"查询未返回任何行：{query}"
    return row[0]
