"""DDL 脚本的离线解析器（测试支撑）。

**为什么需要它**：ORM 模型的单元测试需要一个**独立于 ORM 实现**的事实来源。
若期望值由 ORM 自身重算，断言恒成立（"同义反复"），证明不了任何事。
本模块直接解析 ``scripts/sql/`` 下的**版本化 SQL 脚本** —— DDL 才是事实来源
（ADR-0006：表结构变更的唯一路径是版本化 SQL 脚本）。

**多版本按序解析** —— 表结构不是一次成型的：``V0001`` 建出初始 41 张表，
后续版本（如 ``V0002``）用 ``ALTER TABLE`` 加列 / 删列 / 加约束。
解析器**按版本号升序**读取全部 ``V*.sql`` 并**逐个版本**应用其变更 ——
顺序敏感（``DROP CONSTRAINT`` 必须先于 ``DROP COLUMN``），
因此**不能**把所有文件拼成一段再一次性扫描。

**纯离线**：只读本地 SQL 文件，**不连接任何数据库**。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

#: 版本化 SQL 脚本目录（相对仓库根目录）。
版本脚本目录 = Path(__file__).resolve().parents[3] / "scripts" / "sql"

#: DDL 脚本的默认位置（相对仓库根目录）—— **首个**版本脚本。
默认DDL路径 = 版本脚本目录 / "V0001__initial_schema.sql"

_表头 = re.compile(r"^CREATE TABLE IF NOT EXISTS (\w+)\.(\w+)\s*\($")
_列行 = re.compile(r"^ {4}(\"?\w+\"?)\s+([a-z]+(?:\(\d+\))?)(.*?),?$")
_约束行 = re.compile(r"^ {4}CONSTRAINT (\w+)\s+(.*?),?$")
_主键 = re.compile(r"^PRIMARY KEY \((.*)\)$")
_唯一 = re.compile(r"^UNIQUE \((.*)\)$")
_外键 = re.compile(
    r"^FOREIGN KEY \((.*?)\)\s+REFERENCES\s+(\S+)\s+\((.*?)\)(?:\s+ON DELETE (\w+))?$"
)
_检查 = re.compile(r"^CHECK \((.*)\)$")
_取值清单 = re.compile(r"^(\"?\w+\"?)\s+IN\s+\((.*)\)$")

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

#: ``ALTER TABLE ... ADD COLUMN <col> <type> [NULL|NOT NULL] [DEFAULT ...]``
#:
#: **版本化脚本带来的能力** —— 初始 DDL 之后的表结构变更一律走 ``ALTER TABLE``，
#: 解析器必须认识它，否则新增列会被误判成「ORM 多出来的列」。
#:
#: ``IF NOT EXISTS`` 可选 —— 幂等脚本的标配。
_新增列 = re.compile(
    r"ALTER TABLE\s+(\w+)\.(\w+)\s+ADD COLUMN\s+(?:IF NOT EXISTS\s+)?(\w+)\s+"
    r"([a-z]+(?:\(\d+\))?)(.*?);",
    re.DOTALL,
)

#: ``ALTER TABLE ... DROP COLUMN <col>``（``IF EXISTS`` 可选）
_删除列 = re.compile(
    r"ALTER TABLE\s+(\w+)\.(\w+)\s+DROP COLUMN\s+(?:IF EXISTS\s+)?(\w+)\s*;"
)

#: ``ALTER TABLE ... ADD CONSTRAINT <name> UNIQUE (<cols>)``
_新增唯一 = re.compile(
    r"ALTER TABLE\s+(\w+)\.(\w+)\s+ADD CONSTRAINT\s+(\w+)\s+UNIQUE\s*\((.*?)\)\s*;",
    re.DOTALL,
)

#: ``ALTER TABLE ... ADD CONSTRAINT <name> CHECK (<predicate>)``
#:
#: **Phase 2.0b 切片 B（V0003）引入** —— 给既有表补 CHECK 枚举
#: （如 ``runtime.outbox_event.event_type``）走的是 ``ALTER TABLE``，
#: 解析器必须认识它，否则该 CHECK 会被误判成「ORM 声明了但 DDL 没有」。
#:
#: 谓词**非贪婪**匹配到「右括号 + 分号」为止 ——
#: ``CHECK (col IN ('A'))`` 的谓词体是 ``col IN ('A')``，
#: 尾随的那个右括号属于 CHECK 本身。
_新增检查 = re.compile(
    r"ALTER TABLE\s+(\w+)\.(\w+)\s+ADD CONSTRAINT\s+(\w+)\s+CHECK\s*\((.*?)\)\s*;",
    re.DOTALL,
)

#: ``ALTER TABLE ... DROP CONSTRAINT <name>``（``IF EXISTS`` 可选）
#:
#: 删列前**必须**先删依赖该列的外键约束 —— 顺序反了脚本本身就会失败。
_删除约束 = re.compile(
    r"ALTER TABLE\s+(\w+)\.(\w+)\s+DROP CONSTRAINT\s+(?:IF EXISTS\s+)?(\w+)\s*;"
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

    return DdlColumn(
        name=_去引号(raw),
        type_sql=type_sql,
        nullable=nullable,
        default_sql=default_sql,
    )


def _去引号(标识符: str) -> str:
    """去掉标识符的**双引号** —— 解析结果按「真实列名」呈现。

    PostgreSQL 里 ``"role"`` 与 ``role`` 是**同一个**列名
    （带引号只保留大小写，此处引号内已是小写）；
    而 ORM 侧的属性名不带引号。**不归一化**的话两侧永远对不上。
    """
    if len(标识符) >= 2 and 标识符.startswith('"') and 标识符.endswith('"'):
        return 标识符[1:-1]
    return 标识符


def _解析检查(name: str, body: str) -> DdlCheck:
    """解析 CHECK 约束，取值清单形如 ``列 IN ('A', 'B')``。"""
    清单 = _取值清单.match(body.strip())
    if 清单 is None:
        return DdlCheck(name=name, predicate=body.strip(), values=None)

    取值 = tuple(项.strip().strip("'") for 项 in 清单.group(2).split(","))

    return DdlCheck(name=name, predicate=body.strip(), values=取值)


def 版本脚本列表(path: Path | Sequence[Path] | None = None) -> list[Path]:
    """按**版本号升序**返回要解析的脚本。

    **为什么排序** —— 变更脚本的语义是「在前一版本的结构上继续改」，
    顺序错了结论就错了（先删列再删约束会失败）。

    :param path: 指定脚本（单个或一组）；``None`` 时取 ``scripts/sql/`` 下
        全部 ``V*.sql``。
    :return: 脚本路径列表。
    """
    if path is None:
        return sorted(版本脚本目录.glob("V*.sql"), key=_版本号排序键)
    if isinstance(path, Path):
        return [path]
    return sorted(path, key=_版本号排序键)


def _版本号排序键(path: Path) -> tuple[int, str]:
    """从文件名解析版本号，用于排序。

    :param path: 脚本路径。
    :return: ``(版本号, 文件名)`` —— 版本号相同时按文件名兜底排序。
    """
    匹配 = re.match(r"^V(\d+)", path.name)
    版本号 = int(匹配.group(1)) if 匹配 else 0
    return (版本号, path.name)


def parse_ddl(path: Path | Sequence[Path] | None = None) -> dict[str, DdlTable]:
    """解析 DDL 脚本，返回 ``{"schema.table": DdlTable}``。

    **按版本号升序**读取全部版本脚本：先解析 ``CREATE TABLE``，
    再**逐个版本**应用其 ``ALTER TABLE`` 变更（顺序敏感）。

    只解析表结构相关语句；索引、序列、函数、``DO`` 块等其他语句忽略。

    :param path: 指定脚本（单个或一组）；``None`` 时取 ``scripts/sql/`` 下
        全部 ``V*.sql``。
    :return: ``{"schema.table": DdlTable}``。
    """
    脚本列表 = 版本脚本列表(path)

    表集合 = _解析建表(
        "\n".join(脚本.read_text(encoding="utf-8") for 脚本 in 脚本列表)
    )

    # **逐版本应用 ALTER** —— 不能把全部脚本的 ALTER 混在一起扫描：
    # V0001 补建的外键会在 V0002 被 DROP CONSTRAINT 删掉，
    # 混扫会让「先加后删」的顺序失效。
    for 脚本 in 脚本列表:
        _应用alter语句(脚本.read_text(encoding="utf-8"), 表集合)

    return 表集合


def _解析建表(脚本: str) -> dict[str, DdlTable]:
    """解析 ``CREATE TABLE`` 段，返回表集合。

    :param 脚本: 待解析的脚本文本。
    :return: ``{"schema.table": DdlTable}``。
    """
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

    return 表集合


def _替换表(表集合: dict[str, DdlTable], 键: str, 表: DdlTable) -> None:
    """把一张表替换回集合（不可变 dataclass 的更新手法）。"""
    表集合[键] = 表


def _应用alter语句(脚本: str, 表集合: dict[str, DdlTable]) -> None:
    """把一个版本脚本里的 ``ALTER TABLE`` 变更应用到表集合。

    **按源码位置顺序应用** —— 不是「按语句类型分轮处理」。
    分轮处理（先处理所有删约束、再处理所有加列……）会破坏**同一个脚本内**
    的先后关系：「先 ADD CONSTRAINT 再 DROP CONSTRAINT」在分轮模式下
    会变成「删约束在前、加约束在后」—— 结果是约束**留在**解析结果里，
    与真实库不一致。

    **跨脚本的顺序**由 :func:`版本脚本列表` 保证（按版本号升序）；
    **脚本内的顺序**由本函数保证（按 ``match.start()`` 排序）。

    :param 脚本: 单个版本脚本的文本。
    :param 表集合: 原地更新的表集合。
    """
    动作们: list[tuple[int, str, tuple[str, ...]]] = []
    for 匹配 in _删除约束.finditer(脚本):
        动作们.append((匹配.start(), "删除约束", 匹配.groups()))
    for 匹配 in _新增列.finditer(脚本):
        动作们.append((匹配.start(), "新增列", 匹配.groups()))
    for 匹配 in _新增唯一.finditer(脚本):
        动作们.append((匹配.start(), "新增唯一", 匹配.groups()))
    for 匹配 in _新增检查.finditer(脚本):
        动作们.append((匹配.start(), "新增检查", 匹配.groups()))
    for 匹配 in _删除列.finditer(脚本):
        动作们.append((匹配.start(), "删除列", 匹配.groups()))
    for 匹配 in _延后外键.finditer(脚本):
        动作们.append((匹配.start(), "新增外键", 匹配.groups()))

    for _, 动作, 参数 in sorted(动作们, key=lambda 项: 项[0]):
        if 动作 == "删除约束":
            _删约束(表集合, *参数)
        elif 动作 == "新增列":
            _加列(表集合, *参数)
        elif 动作 == "新增唯一":
            _加唯一(表集合, *参数)
        elif 动作 == "新增检查":
            _加检查(表集合, *参数)
        elif 动作 == "删除列":
            _删列(表集合, *参数)
        else:
            _加外键(表集合, *参数)


def _删约束(表集合: dict[str, DdlTable], schema: str, 表名: str, 约束名: str) -> None:
    """删掉一条约束（唯一约束 / 外键 / 检查约束，按名字匹配）。"""
    键 = f"{schema}.{表名}"
    表 = 表集合.get(键)
    if 表 is None:
        return
    _替换表(
        表集合,
        键,
        DdlTable(
            schema=表.schema,
            name=表.name,
            columns=表.columns,
            primary_key=表.primary_key,
            uniques=tuple(唯一 for 唯一 in 表.uniques if 唯一.name != 约束名),
            foreign_keys=tuple(外键 for 外键 in 表.foreign_keys if 外键.name != 约束名),
            checks=tuple(检查 for 检查 in 表.checks if 检查.name != 约束名),
        ),
    )


def _加列(
    表集合: dict[str, DdlTable],
    schema: str,
    表名: str,
    列名: str,
    类型: str,
    尾部: str,
) -> None:
    """加一列（已存在则跳过 —— ``ADD COLUMN IF NOT EXISTS`` 的语义）。"""
    键 = f"{schema}.{表名}"
    表 = 表集合.get(键)
    if 表 is None:
        return
    if any(列.name == 列名 for 列 in 表.columns):
        return
    新列 = _解析列(列名, 类型, 尾部)
    _替换表(
        表集合,
        键,
        DdlTable(
            schema=表.schema,
            name=表.name,
            columns=(*表.columns, 新列),
            primary_key=表.primary_key,
            uniques=表.uniques,
            foreign_keys=表.foreign_keys,
            checks=表.checks,
        ),
    )


def _加唯一(
    表集合: dict[str, DdlTable], schema: str, 表名: str, 约束名: str, 列清单: str
) -> None:
    """加一条唯一约束（``ADD CONSTRAINT ... UNIQUE``）。"""
    键 = f"{schema}.{表名}"
    表 = 表集合.get(键)
    if 表 is None:
        return
    _替换表(
        表集合,
        键,
        DdlTable(
            schema=表.schema,
            name=表.name,
            columns=表.columns,
            primary_key=表.primary_key,
            uniques=(*表.uniques, DdlUnique(name=约束名, columns=_拆分列清单(列清单))),
            foreign_keys=表.foreign_keys,
            checks=表.checks,
        ),
    )


def _加检查(
    表集合: dict[str, DdlTable], schema: str, 表名: str, 约束名: str, 谓词: str
) -> None:
    """加一条 CHECK 约束（``ADD CONSTRAINT ... CHECK``）。

    **已存在则跳过** —— 幂等脚本的语义（``DO`` 块做存在性判断），
    重复执行不会产生第二条同名约束。
    """
    键 = f"{schema}.{表名}"
    表 = 表集合.get(键)
    if 表 is None:
        return
    if any(检查.name == 约束名 for 检查 in 表.checks):
        return
    _替换表(
        表集合,
        键,
        DdlTable(
            schema=表.schema,
            name=表.name,
            columns=表.columns,
            primary_key=表.primary_key,
            uniques=表.uniques,
            foreign_keys=表.foreign_keys,
            checks=(*表.checks, _解析检查(约束名, 谓词)),
        ),
    )


def _删列(表集合: dict[str, DdlTable], schema: str, 表名: str, 列名: str) -> None:
    """删一列 —— **连带摘掉引用该列的唯一约束与外键**。

    **为什么要连带** —— 留着指向已删列的外键，解析结果就与真实库不符
    （真实库里那列已经不存在，外键也不可能还在）。
    """
    键 = f"{schema}.{表名}"
    表 = 表集合.get(键)
    if 表 is None:
        return
    _替换表(
        表集合,
        键,
        DdlTable(
            schema=表.schema,
            name=表.name,
            columns=tuple(列 for 列 in 表.columns if 列.name != 列名),
            primary_key=表.primary_key,
            uniques=tuple(唯一 for 唯一 in 表.uniques if 列名 not in 唯一.columns),
            foreign_keys=tuple(外键 for 外键 in 表.foreign_keys if 列名 not in 外键.columns),
            checks=表.checks,
        ),
    )


def _加外键(
    表集合: dict[str, DdlTable],
    schema: str,
    表名: str,
    约束名: str,
    列清单: str,
    目标表: str,
    目标列: str,
    删除行为: str | None,
) -> None:
    """加一条外键（``ADD CONSTRAINT ... FOREIGN KEY``）。"""
    键 = f"{schema}.{表名}"
    表 = 表集合.get(键)
    if 表 is None:
        return
    新外键 = DdlForeignKey(
        name=约束名,
        columns=_拆分列清单(列清单),
        target_table=目标表,
        target_columns=_拆分列清单(目标列),
        ondelete=删除行为,
    )
    _替换表(
        表集合,
        键,
        DdlTable(
            schema=表.schema,
            name=表.name,
            columns=表.columns,
            primary_key=表.primary_key,
            uniques=表.uniques,
            foreign_keys=(*表.foreign_keys, 新外键),
            checks=表.checks,
        ),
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
        "smallint": "SmallInteger",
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
