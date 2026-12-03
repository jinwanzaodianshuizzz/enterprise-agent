"""DDL 脚本的离线解析器（测试支撑）。

**为什么需要它**：ORM 模型的单元测试需要一个**独立于 ORM 实现**的事实来源。
若期望值由 ORM 自身重算，断言恒成立（"同义反复"），证明不了任何事。
本模块直接解析 ``scripts/sql/V0001__initial_schema.sql`` —— DDL 才是事实来源
（ADR-0006：表结构变更的唯一路径是版本化 SQL 脚本）。

**纯离线**：只读本地 SQL 文件，**不连接任何数据库**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

#: DDL 脚本的默认位置（相对仓库根目录）。
默认DDL路径 = Path(__file__).resolve().parents[3] / "scripts" / "sql" / "V0001__initial_schema.sql"

_表头 = re.compile(r"^CREATE TABLE IF NOT EXISTS (\w+)\.(\w+)\s*\($")
_列行 = re.compile(r"^ {4}(\w+)\s+([a-z]+(?:\(\d+\))?)(.*?),?$")
_约束行 = re.compile(r"^ {4}CONSTRAINT (\w+)\s+(.*?),?$")
_主键 = re.compile(r"^PRIMARY KEY \((.*)\)$")
_唯一 = re.compile(r"^UNIQUE \((.*)\)$")
_外键 = re.compile(
    r"^FOREIGN KEY \((.*?)\)\s+REFERENCES\s+(\S+)\s+\((.*?)\)(?:\s+ON DELETE (\w+))?$"
)
_检查 = re.compile(r"^CHECK \((.*)\)$")
_取值清单 = re.compile(r"^(\w+)\s+IN\s+\((.*)\)$")

#: 循环依赖外键的**延后回填**：``ALTER TABLE ... ADD CONSTRAINT ... FOREIGN KEY``。
#:
#: 三组两表循环（父表先建、子表的回指 FK 延后补建）在 DDL 里不是
#: ``CREATE TABLE`` 内的外键约束，而是建表后的 ``ALTER TABLE`` 语句 ——
#: 只扫 ``CREATE TABLE`` 的解析器会漏掉它们，导致 ORM 侧多出一条外键的误报。
_延后外键 = re.compile(
    r"ALTER TABLE\s+(\w+)\.(\w+)\s+ADD CONSTRAINT\s+(\w+)\s+"
    r"FOREIGN KEY\s+\((.*?)\)\s+REFERENCES\s+(\S+)\s+\((.*?)\)"
    r"(?:\s+ON DELETE\s+(\w+))?\s*;",
    re.DOTALL,
)


@dataclass(frozen=True)
class DdlColumn:
    """DDL 中的一列。"""

    name: str
    type_sql: str
    nullable: bool
    default_sql: str | None


@dataclass(frozen=True)
class DdlUnique:
    """DDL 中的主键或唯一约束。"""

    name: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class DdlForeignKey:
    """DDL 中的外键约束。"""

    name: str
    columns: tuple[str, ...]
    target_table: str
    target_columns: tuple[str, ...]
    ondelete: str | None


@dataclass(frozen=True)
class DdlCheck:
    """DDL 中的 CHECK 约束。

    ``values`` 只在谓词形如 ``列 IN ('A', 'B')`` 时有值；
    其余形式的谓词保留在 ``predicate`` 原文里。
    """

    name: str
    predicate: str
    values: tuple[str, ...] | None


@dataclass(frozen=True)
class DdlTable:
    """DDL 中的一张表。"""

    schema: str
    name: str
    columns: tuple[DdlColumn, ...]
    primary_key: DdlUnique | None
    uniques: tuple[DdlUnique, ...]
    foreign_keys: tuple[DdlForeignKey, ...]
    checks: tuple[DdlCheck, ...]

    @property
    def qualified_name(self) -> str:
        """``schema.table`` 形式。"""
        return f"{self.schema}.{self.name}"


def _拆分列清单(raw: str) -> tuple[str, ...]:
    """把 ``a, b`` 拆成 ``("a", "b")``。"""
    return tuple(项.strip() for 项 in raw.split(","))


def _解析列(raw: str, type_sql: str, tail: str) -> DdlColumn:
    """解析列定义的尾部（``NOT NULL`` / ``DEFAULT ...``）。"""
    nullable = "NOT NULL" not in tail
    默认 = re.search(r"DEFAULT\s+(.+?)(?:\s+NOT NULL)?$", tail)
    default_sql = 默认.group(1).strip() if 默认 else None

    return DdlColumn(name=raw, type_sql=type_sql, nullable=nullable, default_sql=default_sql)


def _解析检查(name: str, body: str) -> DdlCheck:
    """解析 CHECK 约束，取值清单形如 ``列 IN ('A', 'B')``。"""
    清单 = _取值清单.match(body.strip())
    if 清单 is None:
        return DdlCheck(name=name, predicate=body.strip(), values=None)

    取值 = tuple(项.strip().strip("'") for 项 in 清单.group(2).split(","))

    return DdlCheck(name=name, predicate=body.strip(), values=取值)


def parse_ddl(path: Path | None = None) -> dict[str, DdlTable]:
    """解析 DDL 脚本，返回 ``{"schema.table": DdlTable}``。

    只解析 ``CREATE TABLE`` 段；索引、序列、函数等其他语句忽略。
    """
    脚本 = (path or 默认DDL路径).read_text(encoding="utf-8")

    表集合: dict[str, DdlTable] = {}
    当前表: str | None = None
    列集合: list[DdlColumn] = []
    主键: DdlUnique | None = None
    唯一集合: list[DdlUnique] = []
    外键集合: list[DdlForeignKey] = []
    检查集合: list[DdlCheck] = []

    def 收尾() -> None:
        """把当前累积的表登记进结果集。"""
        nonlocal 主键, 唯一集合, 外键集合, 检查集合, 列集合
        if 当前表 is None:
            return
        schema, _, name = 当前表.partition(".")
        表集合[当前表] = DdlTable(
            schema=schema,
            name=name,
            columns=tuple(列集合),
            primary_key=主键,
            uniques=tuple(唯一集合),
            foreign_keys=tuple(外键集合),
            checks=tuple(检查集合),
        )
        列集合, 唯一集合, 外键集合, 检查集合 = [], [], [], []
        主键 = None

    for 行 in 脚本.splitlines():
        头 = _表头.match(行)
        if 头 is not None:
            收尾()
            当前表 = f"{头.group(1)}.{头.group(2)}"
            continue

        if 当前表 is None:
            continue

        if 行.strip() == ");":
            收尾()
            当前表 = None
            continue

        约束 = _约束行.match(行)
        if 约束 is not None:
            约束名, 约束体 = 约束.group(1), 约束.group(2).strip()
            主键匹配 = _主键.match(约束体)
            if 主键匹配 is not None:
                主键 = DdlUnique(name=约束名, columns=_拆分列清单(主键匹配.group(1)))
                continue
            唯一匹配 = _唯一.match(约束体)
            if 唯一匹配 is not None:
                唯一集合.append(DdlUnique(name=约束名, columns=_拆分列清单(唯一匹配.group(1))))
                continue
            外键匹配 = _外键.match(约束体)
            if 外键匹配 is not None:
                外键集合.append(
                    DdlForeignKey(
                        name=约束名,
                        columns=_拆分列清单(外键匹配.group(1)),
                        target_table=外键匹配.group(2),
                        target_columns=_拆分列清单(外键匹配.group(3)),
                        ondelete=外键匹配.group(4),
                    )
                )
                continue
            检查匹配 = _检查.match(约束体)
            if 检查匹配 is not None:
                检查集合.append(_解析检查(约束名, 检查匹配.group(1)))
            continue

        列 = _列行.match(行)
        if 列 is not None:
            列集合.append(_解析列(列.group(1), 列.group(2), 列.group(3)))

    收尾()

    _并入延后外键(脚本, 表集合)

    return 表集合


def _并入延后外键(脚本: str, 表集合: dict[str, DdlTable]) -> None:
    """把 ``ALTER TABLE ... ADD CONSTRAINT ... FOREIGN KEY`` 并入已解析的表。

    循环依赖外键（父表先建、子表回指）在 DDL 里是建表后的 ``ALTER TABLE``，
    不在 ``CREATE TABLE`` 体内 —— 只扫 ``CREATE TABLE`` 会漏掉它们。
    """
    for 匹配 in _延后外键.finditer(脚本):
        schema, 表名, 约束名, 列清单, 目标表, 目标列, 删除行为 = 匹配.groups()
        键 = f"{schema}.{表名}"
        表 = 表集合.get(键)
        if 表 is None:
            continue
        新外键 = DdlForeignKey(
            name=约束名,
            columns=_拆分列清单(列清单),
            target_table=目标表,
            target_columns=_拆分列清单(目标列),
            ondelete=删除行为,
        )
        表集合[键] = DdlTable(
            schema=表.schema,
            name=表.name,
            columns=表.columns,
            primary_key=表.primary_key,
            uniques=表.uniques,
            foreign_keys=(*表.foreign_keys, 新外键),
            checks=表.checks,
        )


def 归一化DDL类型(type_sql: str) -> str:
    """把 DDL 类型文本归一化成与 ORM 类型可比的标识。

    归一化口径（混合比对）：**类型语义**归一化，**约束名**逐字。
    """
    类型 = type_sql.strip().lower()
    映射 = {
        "uuid": "Uuid",
        "text": "Text",
        "jsonb": "JSONB",
        "int": "Integer",
        "integer": "Integer",
        "bigint": "BigInteger",
        "boolean": "Boolean",
        "timestamptz": "DateTime(tz)",
    }
    if 类型 in 映射:
        return 映射[类型]
    if 类型.startswith("varchar"):
        长度 = re.search(r"\((\d+)\)", 类型)
        return f"String({长度.group(1)})" if 长度 else "String"
    if 类型.startswith("timestamp"):
        return "DateTime"

    return 类型


def 归一化默认值(default_sql: str | None) -> str | None:
    """归一化 DDL 的 ``DEFAULT`` 表达式。

    * ``now()`` → ``"now()"``
    * ``'ACTIVE'`` → ``"'ACTIVE'"``（保留引号，区分字符串与标识符）
    * ``0`` / ``1`` → 原样
    """
    if default_sql is None:
        return None

    文本 = default_sql.strip()

    return 文本
