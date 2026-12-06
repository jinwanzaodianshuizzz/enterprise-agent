"""ORM ↔ 真实数据库 catalog 的一致性比对（Phase 0.5C-01 · EA-05C01-T04）。

**口径 = 混合（名逐字 + 域语义）**（Spec D13 / 工单 #20 第 5 条）：

* **逐字比对**：约束名、列名、列集合、主键列集合、唯一约束列集合与名称、
  CHECK 约束名。
  约束名**不归一化** —— D3 显式命名的全部意义就是让名称与 DDL 逐字相同，
  名称拼错必须被抓到。
* **语义归一化比对**：CHECK 取值域、列类型、外键目标与 ``ON DELETE`` 行为、
  服务端默认值。

**为什么归一化规则要独立单测**：守卫的正确性不能由守卫自己证明 ——
归一化函数若是错的，守卫会「一致地报错」。因此本模块的归一化函数是**纯函数**，
由 :mod:`tests.unit.test_orm_guard` 单独覆盖。

**比对方向**：只拦「ORM 声明了、库里没有」的一侧。
「库里有、ORM 未映射」**不失败** —— 分批映射的中间状态是合法的
（Spec D13 明确不做该反向断言）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import psycopg
from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.types import (
    BigInteger,
    Boolean,
    DateTime,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    Uuid,
)

from .catalog import (
    list_checks,
    list_columns,
    list_foreign_keys,
    list_primary_keys,
    list_tables,
    list_unique_constraints,
)

__all__ = [
    "CatalogSnapshot",
    "build_snapshot",
    "compare_orm_with_catalog",
    "extract_check_values",
    "normalize_default",
    "normalize_orm_type",
    "normalize_pg_type",
]


# --------------------------------------------------------------------------------------
# 归一化（纯函数，独立单测覆盖）
# --------------------------------------------------------------------------------------


def normalize_pg_type(type_text: str) -> str:
    """把 PostgreSQL 的 ``format_type`` 输出归一化成**规范类型标识**。

    ``format_type`` 的输出形态（PG16 实测）::

        uuid | character varying(64) | timestamp with time zone | jsonb
        | text | integer | bigint | boolean | numeric

    :param type_text: ``format_type(a.atttypid, a.atttypmod)`` 的结果。
    :return: 规范类型标识（两侧统一使用）。
    """
    文本 = type_text.strip().lower()

    if 文本 == "uuid":
        return "uuid"
    if 文本.startswith("character varying"):
        长度 = re.search(r"\((\d+)\)", 文本)
        return f"varchar({长度.group(1)})" if 长度 else "varchar"
    if 文本 in ("timestamp with time zone", "timestamptz"):
        return "timestamptz"
    if 文本 in ("timestamp without time zone", "timestamp"):
        return "timestamp"
    if 文本 == "jsonb":
        return "jsonb"
    if 文本 == "json":
        return "json"
    if 文本 == "text":
        return "text"
    if 文本 in ("integer", "int4"):
        return "integer"
    if 文本 in ("bigint", "int8"):
        return "bigint"
    if 文本 in ("smallint", "int2"):
        return "smallint"
    if 文本 == "boolean":
        return "boolean"
    if 文本 == "numeric":
        return "numeric"

    return 文本


def normalize_orm_type(type_obj: Any) -> str:
    """把 SQLAlchemy 的列类型归一化成与 :func:`normalize_pg_type` 相同的标识。

    **顺序敏感**：SQLAlchemy 里 ``Text`` 是 ``String`` 的子类，
    ``BigInteger`` 是 ``Integer`` 的子类 —— 必须先判子类，
    否则 ``Text`` 会被判成 ``varchar``。

    :param type_obj: ``Column.type``。
    :return: 规范类型标识。
    """
    if isinstance(type_obj, Uuid):
        return "uuid"
    if isinstance(type_obj, DateTime):
        return "timestamptz" if type_obj.timezone else "timestamp"
    if isinstance(type_obj, Boolean):
        return "boolean"
    if isinstance(type_obj, Text):
        return "text"
    if isinstance(type_obj, BigInteger):
        return "bigint"
    # **SmallInteger 必须排在 Integer 之前** —— 它是 Integer 的子类，
    # 先判 Integer 会把 smallint 归成 integer（消息契约版本列）。
    if isinstance(type_obj, SmallInteger):
        return "smallint"
    if isinstance(type_obj, Integer):
        return "integer"
    if isinstance(type_obj, Numeric):
        return "numeric"
    if isinstance(type_obj, String):
        return f"varchar({type_obj.length})" if type_obj.length else "varchar"

    type_name = type(type_obj).__name__.lower()
    if type_name == "jsonb":
        return "jsonb"
    if type_name == "json":
        return "json"

    return type_name


def normalize_default(default_text: str | None) -> str | None:
    """归一化服务端默认值表达式。

    PostgreSQL 反射出的默认值带**类型标注**（``'QUEUED'::text``），
    ORM 侧声明的是 ``'QUEUED'`` —— 两者语义相同、文本不同。
    因此归一化只做一件事：**去掉尾部 ``::类型`` 标注**，其余逐字保留。

    保留引号是刻意的：``'ACTIVE'``（字符串字面量）与 ``ACTIVE``（标识符）
    语义完全不同，不能一并去掉引号。

    :param default_text: 反射或声明的默认值文本；``None`` 表示无默认值。
    :return: 归一化后的文本；``None`` 表示无默认值。
    """
    if default_text is None:
        return None

    文本 = " ".join(default_text.strip().split())
    文本 = re.sub(r"::[A-Za-z_][A-Za-z0-9_]*(\[\])?$", "", 文本)

    return 文本


#: ``列 IN ('A', 'B')`` 形态的 CHECK 谓词（ORM 侧声明）。
_ORM_IN_RE = re.compile(r"^(\w+)\s+IN\s+\((.*)\)$", re.IGNORECASE | re.DOTALL)

#: PostgreSQL 把 ``IN`` 列表改写成 ``列 = ANY (ARRAY[...])``。
_PG_ANY_RE = re.compile(r"^\(?\s*(\w+)\s*(?:::\w+)?\s*=\s*ANY\s*\(", re.IGNORECASE)

#: PostgreSQL 把**单值** ``IN`` 列表化简成等值比较 ``列 = '值'::text``。
_PG_SINGLE_RE = re.compile(r"^\(?\s*(\w+)\s*(?:::\w+)?\s*=\s*'([^']*)'", re.IGNORECASE)

#: 数组字面量里的取值（含 ``::text`` 标注）。
_PG_VALUE_RE = re.compile(r"'([^']*)'(?:::\w+)?")


def extract_check_values(predicate: str) -> tuple[str, tuple[str, ...]]:
    """从 CHECK 谓词里提取取值清单。

    支持四种形态：

    * ORM 侧：``status IN ('A', 'B')``；
    * PostgreSQL 侧：``CHECK ((status = ANY (ARRAY['A'::text, 'B'::text])))``；
    * PostgreSQL 侧的裸谓词：``status = ANY (ARRAY[...])``；
    * PostgreSQL 侧的**单值等值**形态：``status = 'A'::text``
      （PG 会把只有一个取值的 ``IN`` 列表化简成这一形态）。

    两种形态返回的取值清单**顺序一致**时才算一致 —— 守卫比对的是集合，
    但提取函数保持原有顺序，顺序差异由调用方以集合方式比较。

    :param predicate: CHECK 谓词文本。
    :return: ``(列名, 取值清单)``；无法解析时列名为空串、清单为空。
    """
    文本 = " ".join(predicate.strip().split())

    # PostgreSQL 的 ``pg_get_constraintdef`` 会带上 ``CHECK (...)`` 外壳，
    # 去掉外壳后再匹配。
    if 文本.upper().startswith("CHECK "):
        文本 = 文本[len("CHECK ") :].strip()
        if 文本.startswith("(") and 文本.endswith(")"):
            文本 = 文本[1:-1].strip()

    匹配 = _ORM_IN_RE.match(文本)
    if 匹配 is not None:
        取值 = tuple(
            项.strip().strip("'").replace("''", "'") for 项 in 匹配.group(2).split(",")
        )
        return (匹配.group(1), 取值)

    匹配 = _PG_ANY_RE.match(文本)
    if 匹配 is not None:
        数组 = 文本[匹配.end() :]
        结束 = 数组.find("]")
        if 结束 != -1:
            取值 = tuple(_PG_VALUE_RE.findall(数组[:结束]))
            return (匹配.group(1), 取值)

    # **单值等值形态** —— PostgreSQL 把只有一个取值的 ``IN`` 列表化简成
    # ``列 = '值'::text``（见 :data:`_PG_SINGLE_RE` 的说明）。
    匹配 = _PG_SINGLE_RE.match(文本)
    if 匹配 is not None:
        return (匹配.group(1), (匹配.group(2),))

    return ("", ())


# --------------------------------------------------------------------------------------
# Catalog 快照
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CatalogSnapshot:
    """真实数据库的结构快照（只含比对需要的字段）。

    由 :mod:`tests.integration.database.catalog` 的反射函数装配。
    """

    #: 表集合 → ``schema.table``。
    tables: frozenset[str] = frozenset()
    #: 表 → 列信息 ``{列名: (类型, 可空, 默认值)}``。
    columns: dict[str, dict[str, tuple[str, bool, str | None]]] = field(default_factory=dict)
    #: 表 → 主键列元组。
    primary_keys: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: 表 → 外键信息列表 ``(约束名, 列, 目标表, 目标列, ondelete)``。
    foreign_keys: dict[str, tuple[tuple[str, str, str, str, str], ...]] = field(
        default_factory=dict
    )
    #: 表 → 唯一约束 ``(约束名, 列元组)``。
    uniques: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = field(default_factory=dict)
    #: 表 → CHECK 约束 ``(约束名, 谓词)``。
    checks: dict[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)


def build_snapshot(conn: psycopg.Connection) -> CatalogSnapshot:
    """从真实数据库反射出 :class:`CatalogSnapshot`。

    类型与默认值在此**归一化**（:func:`normalize_pg_type` /
    :func:`normalize_default`），让比对逻辑只处理同形态的数据。

    :param conn: 指向真实库的 psycopg 连接。
    """
    列表: dict[str, dict[str, tuple[str, bool, str | None]]] = {}
    for 列 in list_columns(conn):
        列表.setdefault(列.table, {})[列.name] = (
            normalize_pg_type(列.type_text),
            列.nullable,
            normalize_default(列.default),
        )

    外键表: dict[str, list[tuple[str, str, str, str, str]]] = {}
    for 外键 in list_foreign_keys(conn):
        外键表.setdefault(外键.table, []).append(
            (
                外键.name,
                外键.column,
                外键.parent_table,
                外键.parent_column,
                外键.on_delete,
            )
        )

    唯一表: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
    for 唯一 in list_unique_constraints(conn):
        唯一表.setdefault(唯一.table, []).append((唯一.name, 唯一.columns))

    检查表: dict[str, list[tuple[str, str]]] = {}
    for 检查 in list_checks(conn):
        检查表.setdefault(检查.table, []).append((检查.name, 检查.definition))

    return CatalogSnapshot(
        tables=frozenset(list_tables(conn)),
        columns=列表,
        primary_keys=dict(list_primary_keys(conn)),
        foreign_keys={表: tuple(项) for 表, 项 in 外键表.items()},
        uniques={表: tuple(项) for 表, 项 in 唯一表.items()},
        checks={表: tuple(项) for 表, 项 in 检查表.items()},
    )


# --------------------------------------------------------------------------------------
# 比对
# --------------------------------------------------------------------------------------


def compare_orm_with_catalog(
    metadata: Any, snapshot: CatalogSnapshot
) -> list[str]:
    """逐表逐列比对 ORM ``MetaData`` 与真实库快照。

    :param metadata: ORM 的 ``MetaData``（``Base.metadata``）。
    :param snapshot: 真实数据库的结构快照。
    :return: 差异清单（每项一行可读描述）；无差异时为空列表。
    """
    差异: list[str] = []

    for _表名, 表 in sorted(metadata.tables.items()):
        全名 = f"{表.schema}.{表.name}"

        if 全名 not in snapshot.tables:
            差异.append(f"[表缺失] {全名}：ORM 已映射但数据库中不存在")
            continue

        _比对列(表, 全名, snapshot, 差异)
        _比对主键(表, 全名, snapshot, 差异)
        _比对外键(表, 全名, snapshot, 差异)
        _比对唯一约束(表, 全名, snapshot, 差异)
        _比对检查约束(表, 全名, snapshot, 差异)

    return 差异


def _比对列(表: Any, 全名: str, snapshot: CatalogSnapshot, 差异: list[str]) -> None:
    """比对列集合、类型、可空性与服务端默认值。"""
    库列 = snapshot.columns.get(全名, {})
    ORM列 = {列.name: 列 for 列 in 表.columns}

    仅ORM = set(ORM列) - set(库列)
    仅库 = set(库列) - set(ORM列)
    for 名 in sorted(仅ORM):
        差异.append(f"[多余列] {全名}.{名}：ORM 声明了但数据库中不存在")
    for 名 in sorted(仅库):
        差异.append(f"[缺失列] {全名}.{名}：数据库中有但 ORM 未映射")

    for 名 in sorted(set(ORM列) & set(库列)):
        orm列 = ORM列[名]
        类型, 可空, 默认值 = 库列[名]

        orm类型 = normalize_orm_type(orm列.type)
        if orm类型 != 类型:
            差异.append(f"[类型不符] {全名}.{名}：ORM={orm类型} 库={类型}")

        orm可空 = bool(orm列.nullable)
        if orm可空 != 可空:
            差异.append(f"[可空不符] {全名}.{名}：ORM={orm可空} 库={可空}")

        orm默认 = _orm_server_default(orm列)
        库默认 = normalize_default(默认值)
        if normalize_default(orm默认) != 库默认:
            差异.append(
                f"[默认值不符] {全名}.{名}：ORM={orm默认!r} 库={库默认!r}"
            )


def _orm_server_default(列: Any) -> str | None:
    """取 ORM 列的服务端默认值的**声明文本**。

    ORM 侧 ``server_default`` 可能是一个 SQL 表达式（``func.now()``、
    ``text("'QUEUED'")``）—— 统一取 ``arg`` 并渲染成文本。
    """
    默认 = 列.server_default
    if 默认 is None:
        return None

    参数 = getattr(默认, "arg", None)
    if 参数 is None:
        return str(默认)

    文本 = str(参数)
    # ``func.now()`` 的 str() 形态是 ``now()``；``text("'QUEUED'")`` 是 ``'QUEUED'``。
    return 文本


def _比对主键(表: Any, 全名: str, snapshot: CatalogSnapshot, 差异: list[str]) -> None:
    """比对主键列集合。"""
    库主键 = set(snapshot.primary_keys.get(全名, ()))
    ORM主键 = {列.name for 列 in 表.primary_key}

    if 库主键 != ORM主键:
        差异.append(
            f"[主键不符] {全名}：ORM={sorted(ORM主键)} 库={sorted(库主键)}"
        )


def _比对外键(表: Any, 全名: str, snapshot: CatalogSnapshot, 差异: list[str]) -> None:
    """比对外键的约束名、目标表 / 目标列与 ``ON DELETE`` 行为。"""
    库外键 = snapshot.foreign_keys.get(全名, ())
    库按名 = {项[0]: 项 for 项 in 库外键}

    ORM外键: dict[str, tuple[str, str, str, str]] = {}
    for 约束 in 表.foreign_key_constraints:
        列名 = tuple(列.name for 列 in 约束.columns)
        if len(列名) != 1:
            # 复合外键：本期首批映射表没有复合外键，直接标为不可比对。
            差异.append(f"[复合外键] {全名}：约束 {约束.name} 为复合外键，本守卫只比对单列外键")
            continue
        元素 = 约束.elements[0]
        目标表 = f"{元素.column.table.schema}.{元素.column.table.name}"
        ORM外键[约束.name] = (
            列名[0],
            目标表,
            元素.column.name,
            (元素.ondelete or "NO ACTION").upper(),
        )

    仅ORM = set(ORM外键) - set(库按名)
    仅库 = set(库按名) - set(ORM外键)
    for 名 in sorted(仅ORM):
        差异.append(f"[多余外键] {全名}.{名}：ORM 声明了但数据库中不存在")
    for 名 in sorted(仅库):
        差异.append(f"[缺失外键] {全名}.{名}：数据库中有但 ORM 未声明")

    for 名 in sorted(set(ORM外键) & set(库按名)):
        orm列, orm目标表, orm目标列, orm删除 = ORM外键[名]
        _, 库列, 库目标表, 库目标列, 库删除 = 库按名[名]
        if (orm列, orm目标表, orm目标列, orm删除) != (库列, 库目标表, 库目标列, 库删除):
            差异.append(
                f"[外键不符] {全名}.{名}："
                f"ORM=({orm列}→{orm目标表}.{orm目标列}, {orm删除}) "
                f"库=({库列}→{库目标表}.{库目标列}, {库删除})"
            )


def _比对唯一约束(表: Any, 全名: str, snapshot: CatalogSnapshot, 差异: list[str]) -> None:
    """比对唯一约束的**名称**与列集合（复合唯一一并比对）。"""
    库唯一 = {名: 列 for 名, 列 in snapshot.uniques.get(全名, ())}

    ORM唯一: dict[str, tuple[str, ...]] = {}
    for 约束 in 表.constraints:
        if isinstance(约束, UniqueConstraint) and isinstance(约束.name, str):
            ORM唯一[约束.name] = tuple(列.name for 列 in 约束.columns)

    仅ORM = set(ORM唯一) - set(库唯一)
    仅库 = set(库唯一) - set(ORM唯一)
    for 名 in sorted(仅ORM):
        差异.append(f"[多余唯一约束] {全名}.{名}：ORM 声明了但数据库中不存在")
    for 名 in sorted(仅库):
        差异.append(f"[缺失唯一约束] {全名}.{名}：数据库中有但 ORM 未声明")

    for 名 in sorted(set(ORM唯一) & set(库唯一)):
        if set(ORM唯一[名]) != set(库唯一[名]):
            差异.append(
                f"[唯一约束列不符] {全名}.{名}：ORM={ORM唯一[名]} 库={库唯一[名]}"
            )


def _比对检查约束(表: Any, 全名: str, snapshot: CatalogSnapshot, 差异: list[str]) -> None:
    """比对 CHECK 约束的**名称**与取值域。

    名称逐字比对（拼错必须抓到），取值域按集合比对（PG 会把 ``IN`` 列表
    改写成 ``= ANY (ARRAY[...])``，文本必然不同）。
    """
    库检查 = {名: 谓词 for 名, 谓词 in snapshot.checks.get(全名, ())}

    ORM检查: dict[str, tuple[str, tuple[str, ...]]] = {}
    for 约束 in 表.constraints:
        if isinstance(约束, CheckConstraint) and isinstance(约束.name, str):
            列名, 取值 = extract_check_values(str(约束.sqltext))
            ORM检查[约束.name] = (列名, 取值)

    仅ORM = set(ORM检查) - set(库检查)
    仅库 = set(库检查) - set(ORM检查)
    for 名 in sorted(仅ORM):
        差异.append(f"[多余检查约束] {全名}.{名}：ORM 声明了但数据库中不存在")
    for 名 in sorted(仅库):
        差异.append(f"[缺失检查约束] {全名}.{名}：数据库中有但 ORM 未声明")

    for 名 in sorted(set(ORM检查) & set(库检查)):
        orm列, orm取值 = ORM检查[名]
        库列, 库取值 = extract_check_values(库检查[名])
        if orm列 != 库列 or set(orm取值) != set(库取值):
            差异.append(
                f"[检查约束取值域不符] {全名}.{名}："
                f"ORM=({orm列}, {sorted(orm取值)}) 库=({库列}, {sorted(库取值)})"
            )
