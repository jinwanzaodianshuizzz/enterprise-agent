"""把 ``docs/database/database-design.md`` 解析成可断言的数据库设计期望。

设计文档是数据库结构的事实来源（基线 §13、ADR-0006 / 0015 ~ 0019）。
本模块只做「文档 → 结构化期望」的解析，不含任何数据库连接逻辑；
测试再拿解析结果与真实 catalog 比对，从而做到「文档改了就一定会红」。

解析四类期望：

* **列定义**：逐表的列名 / 类型 / 可空 / 默认值 / 主键。
* **外键**：列说明中的 ``→ `schema.table.col``` 箭头、``- **外键**`` 清单，
  外加 §2 推出的全局规则（``tenant_id`` → ``iam.tenant.id``、
  ``created_by`` → ``iam.user.id``）。
* **唯一约束**：``- **唯一约束**`` 清单里的普通唯一约束与部分唯一索引
  （含 §2.7 模式一 / 模式二的成对与分主体索引）。
* **CHECK 约束**：列说明里显式列出的取值集合、§8「枚举取值清单」、
  以及 ``- **约束**`` 里声明的「三选一」主体约束。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .paths import DEFERRED_TABLES, DESIGN_DOC

# --------------------------------------------------------------------------------------
# 文档解析正则
# --------------------------------------------------------------------------------------

#: `#### 2.1.1 `runtime.agent_session`` 形式的表标题
TABLE_HEADING_RE = re.compile(r"^####\s+[\d.]+\s+`([\w.]+)`")

#: 逐表列定义行：`| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】... |`
COLUMN_ROW_RE = re.compile(
    r"^\|\s*`(?P<name>\w+)`\s*"
    r"\|\s*`(?P<type>[^`]+)`\s*"
    r"\|\s*(?P<nullability>[^|]+?)\s*"
    r"\|\s*(?P<default>[^|]+?)\s*"
    r"\|\s*(?P<description>[^|]*?)\s*"
    r"\|\s*(?P<source>[^|]*?)\s*\|"
)

#: 列说明里的外键箭头：`→ `iam.user.id``
DESCRIPTION_FK_RE = re.compile(r"→\s*`(?P<parent_table>[\w]+(?:\.[\w]+)*)\.(?P<parent_col>\w+)`")

#: `- **外键**：` 清单里的 `xxx` → `schema.table.col``
FOREIGN_KEY_BULLET_RE = re.compile(
    r"`(?P<child>\w+)`\s*→\s*`(?P<parent_table>[\w]+(?:\.[\w]+)*)\.(?P<parent_col>\w+)`"
)

#: 部分唯一索引：`UNIQUE (a, b) WHERE c IS NULL`
PARTIAL_UNIQUE_RE = re.compile(r"UNIQUE\s*\((?P<columns>[^)]*)\)\s*WHERE\s*(?P<predicate>[^`\n]+)")

#: 普通唯一约束：`(a, b)` 或 `a`
PLAIN_UNIQUE_GROUP_RE = re.compile(r"`(?P<columns>\([^`]+\)|[\w]+)`")

#: 说明列里成组的取值：`` `A` / `B` / `C` ``
INLINE_VALUE_GROUP_RE = re.compile(r"`[A-Za-z0-9_]+`(?:\s*/\s*`[A-Za-z0-9_]+`)+")

#: §8「枚举取值清单」的表格行：`| Task 状态 | `QUEUED` / ... | §9.1 行 958–966 |`
ENUM_TABLE_ROW_RE = re.compile(r"^\|\s*(?P<name>[^|]+?)\s*\|\s*(?P<values>[^|]+?)\s*\|")

#: §2.7 模式二的主体三列
SUBJECT_COLUMNS = ("user_id", "role_id", "department_id")

#: §8 枚举名 → 列的映射（列的取值在设计文档正文中未逐一展开，指向 §8 汇总表）
SECTION8_ENUM_BY_COLUMN: dict[str, str] = {
    "runtime.agent_task.status": "Task 状态",
    "runtime.agent_run.status": "Run 状态",
    "knowledge.document.status": "文档状态",
    "runtime.agent_event.event_type": "AgentEvent 类型",
    "runtime.outbox_event.event_type": "Outbox 事件类型",
    "runtime.agent_task.error_code": "工具错误分类",
    "runtime.agent_run.error_code": "工具错误分类",
    "runtime.tool_execution.error_category": "工具错误分类",
    "runtime.worker.pool_type": "Worker Pool 类型",
    "app.tool_definition.tool_type": "工具类型",
    "approval.approval_policy.tool_type": "工具类型",
    "app.tool_definition.risk_level": "风险等级",
    "app.tool_revision.risk_level": "风险等级",
    "approval.approval_request.risk_level": "风险等级",
    "approval.approval_policy.risk_level": "风险等级",
}

#: 文档类型标记 → PostgreSQL catalog 类型文本
DOC_TYPE_TO_CATALOG = {
    "int": "integer",
    "bigint": "bigint",
    "smallint": "smallint",
    "text": "text",
    "uuid": "uuid",
    "jsonb": "jsonb",
    "boolean": "boolean",
    "timestamptz": "timestamp with time zone",
    "varchar(64)": "character varying(64)",
    "varchar(128)": "character varying(128)",
    "varchar(255)": "character varying(255)",
    "varchar(512)": "character varying(512)",
}


# --------------------------------------------------------------------------------------
# 期望数据结构
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ColumnSpec:
    """逐表列定义期望。"""

    table: str
    name: str
    type_text: str
    nullable: bool
    default: str | None
    description: str


@dataclass(frozen=True)
class PrimaryKeySpec:
    table: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class ForeignKeySpec:
    """外键期望。"""

    table: str
    column: str
    parent_table: str
    parent_column: str


@dataclass(frozen=True)
class UniqueSpec:
    """唯一约束期望。

    ``predicate`` 为 ``None`` 表示普通 UNIQUE 约束（表级），否则为部分唯一索引的谓词。
    """

    table: str
    columns: tuple[str, ...]
    predicate: str | None = None


@dataclass(frozen=True)
class CheckSpec:
    """CHECK 约束期望。

    ``kind == "enum"`` 时 ``column`` / ``values`` 有意义；
    ``kind == "subject"`` 时 ``columns`` 为「三选一」的主体列。
    """

    table: str
    kind: str
    column: str | None = None
    columns: tuple[str, ...] = ()
    values: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[str, str, tuple[str, ...]]:
        return (self.table, self.kind, self.columns or (self.column or "",))


@dataclass
class TableSpec:
    """单表的设计期望。"""

    name: str
    columns: list[ColumnSpec] = field(default_factory=list)
    primary_key: PrimaryKeySpec | None = None
    foreign_keys: list[ForeignKeySpec] = field(default_factory=list)
    uniques: list[UniqueSpec] = field(default_factory=list)
    checks: list[CheckSpec] = field(default_factory=list)

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    def column(self, name: str) -> ColumnSpec | None:
        for col in self.columns:
            if col.name == name:
                return col
        return None


@dataclass
class DesignSpec:
    """整份设计文档的解析结果。"""

    tables: dict[str, TableSpec] = field(default_factory=dict)

    @property
    def created_tables(self) -> tuple[str, ...]:
        """Phase 0.2B 初始 DDL 应当创建的表（排除有意延期的表）。"""
        return tuple(sorted(t for t in self.tables if t not in DEFERRED_TABLES))

    def foreign_keys(self) -> set[ForeignKeySpec]:
        result: set[ForeignKeySpec] = set()
        for table in self.tables.values():
            result.update(table.foreign_keys)
        return result

    def uniques(self) -> set[UniqueSpec]:
        result: set[UniqueSpec] = set()
        for table in self.tables.values():
            result.update(table.uniques)
        return result

    def plain_uniques(self) -> set[UniqueSpec]:
        return {u for u in self.uniques() if u.predicate is None}

    def partial_uniques(self) -> set[UniqueSpec]:
        return {u for u in self.uniques() if u.predicate is not None}

    def checks(self) -> set[CheckSpec]:
        result: set[CheckSpec] = set()
        for table in self.tables.values():
            result.update(table.checks)
        return result


# --------------------------------------------------------------------------------------
# 归一化辅助
# --------------------------------------------------------------------------------------


def normalize_doc_default(raw: str) -> str | None:
    """把文档里的默认值写法归一成与 catalog 可比较的字面量。"""
    token = raw.strip()
    if token == "—":
        return None
    if token.startswith("`") and token.endswith("`"):
        token = token[1:-1].strip()
    return token


def normalize_catalog_default(raw: str | None) -> str | None:
    """把 ``pg_get_expr`` 的输出归一成字面量形式（去掉字符串常量的类型标注）。"""
    if raw is None:
        return None
    expr = raw.strip()
    match = re.search(r"::[\w ]+(\(\d+\))?$", expr)
    if match:
        head = expr[: match.start()]
        if head.startswith("'") and head.endswith("'"):
            expr = head
    return expr


def normalize_predicate(raw: str) -> str:
    """归一部分唯一索引谓词：去空白、去最外层括号。"""
    predicate = " ".join(raw.split())
    while predicate.startswith("(") and predicate.endswith(")"):
        predicate = predicate[1:-1].strip()
    return predicate


# --------------------------------------------------------------------------------------
# 文档解析
# --------------------------------------------------------------------------------------


def _split_table_sections(lines: list[str]) -> list[tuple[str, list[str]]]:
    """把文档切成「表标题 → 表正文行」的若干段。"""
    sections: list[tuple[str, list[str]]] = []
    current_name: str | None = None
    current_body: list[str] = []

    for line in lines:
        heading = TABLE_HEADING_RE.match(line)
        if heading:
            if current_name is not None:
                sections.append((current_name, current_body))
            current_name = heading.group(1)
            current_body = []
            continue
        if current_name is not None and not re.match(r"^#{2,3} ", line):
            current_body.append(line)
    if current_name is not None:
        sections.append((current_name, current_body))
    return sections


def _parse_columns(table: str, body: list[str]) -> list[ColumnSpec]:
    columns: list[ColumnSpec] = []
    for line in body:
        match = COLUMN_ROW_RE.match(line)
        if not match:
            continue
        type_token = match.group("type").strip()
        columns.append(
            ColumnSpec(
                table=table,
                name=match.group("name"),
                type_text=DOC_TYPE_TO_CATALOG.get(type_token, type_token),
                nullable=match.group("nullability").strip() == "可空",
                default=normalize_doc_default(match.group("default")),
                description=match.group("description").strip(),
            )
        )
    return columns


def _parse_bullets(body: list[str]) -> dict[str, str]:
    """收集 ``- **主键**`` / ``- **唯一约束**`` / ``- **外键**`` / ``- **约束**`` 段落。

    返回值是「段落名 → 段落全文」，其中段落全文包含其下的缩进子项。
    """
    bullets: dict[str, str] = {}
    current_key: str | None = None
    current_lines: list[str] = []

    for line in body:
        top = re.match(r"^-\s+\*\*(?P<key>[^*]+)\*\*[：:]\s*(?P<rest>.*)$", line)
        if top:
            if current_key is not None:
                bullets[current_key] = "\n".join(current_lines)
            current_key = top.group("key").strip()
            current_lines = [top.group("rest")]
            continue
        if current_key is not None:
            if line.startswith("  - ") or line.startswith("    "):
                current_lines.append(line.strip())
            elif line.strip() == "":
                continue
            else:
                bullets[current_key] = "\n".join(current_lines)
                current_key = None
                current_lines = []
    if current_key is not None:
        bullets[current_key] = "\n".join(current_lines)
    return bullets


def _parse_primary_key(
    table: str, columns: list[ColumnSpec], bullets: dict[str, str]
) -> PrimaryKeySpec | None:
    """主键优先取 ``- **主键**`` 段落；缺失时回退到说明列标注「主键」的列。"""
    text = bullets.get("主键", "")
    match = re.search(r"`([^`]+)`", text)
    if match:
        raw = match.group(1).strip()
        if raw.startswith("("):
            return PrimaryKeySpec(table=table, columns=tuple(_split_columns(raw)))
        return PrimaryKeySpec(table=table, columns=(raw,))

    fallback = [
        col.name
        for col in columns
        if col.description.startswith("主键") or col.description.startswith("**主键**")
    ]
    if fallback:
        return PrimaryKeySpec(table=table, columns=tuple(fallback))
    return None


def _split_columns(raw: str) -> list[str]:
    inner = raw.strip()
    if inner.startswith("(") and inner.endswith(")"):
        inner = inner[1:-1]
    return [part.strip().strip("`") for part in inner.split(",") if part.strip()]


def _parse_foreign_keys(
    table: str, columns: list[ColumnSpec], bullets: dict[str, str]
) -> list[ForeignKeySpec]:
    """外键来源：列说明箭头 + ``- **外键**`` 清单 + §2 全局规则。"""
    found: set[ForeignKeySpec] = set()

    for col in columns:
        for match in DESCRIPTION_FK_RE.finditer(col.description):
            found.add(
                ForeignKeySpec(
                    table=table,
                    column=col.name,
                    parent_table=match.group("parent_table"),
                    parent_column=match.group("parent_col"),
                )
            )

    for match in FOREIGN_KEY_BULLET_RE.finditer(bullets.get("外键", "")):
        found.add(
            ForeignKeySpec(
                table=table,
                column=match.group("child"),
                parent_table=match.group("parent_table"),
                parent_column=match.group("parent_col"),
            )
        )

    column_names = {col.name for col in columns}
    # §2 全局规则：租户业务数据一律引用 iam.tenant.id（ADR-0015 二）。
    if "tenant_id" in column_names and table != "iam.tenant":
        found.add(
            ForeignKeySpec(
                table=table,
                column="tenant_id",
                parent_table="iam.tenant",
                parent_column="id",
            )
        )
    # §2 全局规则：created_by 引用 iam.user.id（ADR-0015 默认项 1）。
    if "created_by" in column_names:
        found.add(
            ForeignKeySpec(
                table=table,
                column="created_by",
                parent_table="iam.user",
                parent_column="id",
            )
        )
    return sorted(found, key=lambda fk: (fk.column, fk.parent_table, fk.parent_column))


def _object_column_for_subject_index(table: str, foreign_keys: list[ForeignKeySpec]) -> str | None:
    """主体授权三列式里，被授权对象的列（tool_definition_id / knowledge_base_id / document_id）。

    ``tenant_id`` / ``created_by`` / 主体三列都不是「被授权对象」，需要排除。
    """
    candidates = [
        fk.column
        for fk in foreign_keys
        if fk.column not in SUBJECT_COLUMNS and fk.column not in ("tenant_id", "created_by")
    ]
    return candidates[0] if candidates else None


def _parse_uniques(
    table: str, foreign_keys: list[ForeignKeySpec], bullets: dict[str, str]
) -> list[UniqueSpec]:
    """解析 ``- **唯一约束**`` 段落。

    段落正文可能包含多行子项，因此按行解析：

    * 形如 ``UNIQUE (a, b) WHERE c IS NULL`` 的行 → 部分唯一索引；
    * 引用 §2.7 模式二 / 「按主体类型分别建立」的行 → 展开成三个分主体部分唯一索引；
    * 行首是 `` `(a, b)` `` 或 `` `col` `` 的行 → 普通唯一约束。
    """
    text = bullets.get("唯一约束", "")
    if not text.strip():
        return []
    if "**无**" in text:
        return []

    uniques: list[UniqueSpec] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip().removeprefix("- ").strip()
        if not line:
            continue

        partial = PARTIAL_UNIQUE_RE.search(line)
        if partial:
            uniques.append(
                UniqueSpec(
                    table=table,
                    columns=tuple(_split_columns(partial.group("columns"))),
                    predicate=normalize_predicate(partial.group("predicate")),
                )
            )
            continue

        if "模式二" in line or "按主体类型分别建立" in line:
            object_column = _object_column_for_subject_index(table, foreign_keys)
            if object_column is None:
                continue
            for subject in SUBJECT_COLUMNS:
                uniques.append(
                    UniqueSpec(
                        table=table,
                        columns=("tenant_id", object_column, subject),
                        predicate=f"{subject} IS NOT NULL",
                    )
                )
            continue

        plain = PLAIN_UNIQUE_GROUP_RE.match(line)
        if plain:
            raw = plain.group("columns")
            if raw.startswith("("):
                uniques.append(
                    UniqueSpec(table=table, columns=tuple(_split_columns(raw)), predicate=None)
                )
            else:
                uniques.append(UniqueSpec(table=table, columns=(raw,), predicate=None))

    # 「`code` 为主键」的表述不构成独立的 UNIQUE 约束
    return [u for u in uniques if not (len(u.columns) == 1 and "为主键" in text)]


def _parse_section8_enums(doc_text: str) -> dict[str, tuple[str, ...]]:
    """解析 §8「枚举取值清单」表格。"""
    marker = "枚举取值清单"
    index = doc_text.find(marker)
    if index < 0:
        return {}
    lines = doc_text[index:].split("\n")
    enums: dict[str, tuple[str, ...]] = {}
    for line in lines[1:]:
        if re.match(r"^#{2,4} ", line):
            break
        match = ENUM_TABLE_ROW_RE.match(line)
        if not match:
            continue
        name = match.group("name").strip()
        values = tuple(re.findall(r"`([^`]+)`", match.group("values")))
        if name and values:
            enums[name] = values
    return enums


def _parse_per_table_enum(body: list[str], column: str) -> tuple[str, ...] | None:
    """解析「**`xxx` 取值**」后面那张取值表（如 `app.agent_config.config_type`）。"""
    pattern = re.compile(rf"^\*\*`{re.escape(column)}`\s*取值")
    for index, line in enumerate(body):
        if not pattern.match(line.strip()):
            continue
        values: list[str] = []
        for follow in body[index + 1 :]:
            if re.match(r"^#{2,4} ", follow) or follow.strip() == "":
                if values:
                    break
                continue
            cell = re.match(r"^\|\s*`([^`]+)`\s*\|", follow.strip())
            if cell:
                values.append(cell.group(1))
            elif values:
                break
        if values:
            return tuple(values)
    return None


def _inline_values(description: str) -> tuple[str, ...] | None:
    """从说明列里取第一组 `` `A` / `B` `` 形式的取值。

    取值组后面若跟着省略号（``…``）或「等」，说明这是**开放集合**（不是枚举），
    设计文档未要求 CHECK 约束，此时不产出期望。
    """
    match = INLINE_VALUE_GROUP_RE.search(description)
    if not match:
        return None
    trailing = description[match.end() :].lstrip().lstrip("/").lstrip()
    if trailing.startswith(("…", "等")):
        return None
    return tuple(re.findall(r"`([^`]+)`", match.group(0)))


def _parse_checks(
    table: str,
    columns: list[ColumnSpec],
    bullets: dict[str, str],
    section8: dict[str, tuple[str, ...]],
    body: list[str],
) -> list[CheckSpec]:
    """解析 CHECK 约束期望。"""
    checks: list[CheckSpec] = []

    for col in columns:
        values = _inline_values(col.description)
        if values is None:
            enum_name = SECTION8_ENUM_BY_COLUMN.get(f"{table}.{col.name}")
            if enum_name is not None:
                values = section8.get(enum_name)
        if values is None:
            values = _parse_per_table_enum(body, col.name)
        if values:
            checks.append(
                CheckSpec(
                    table=table,
                    kind="enum",
                    column=col.name,
                    values=tuple(values),
                )
            )

    # 主体三列式约束：`CHECK (num_nonnulls(user_id, role_id, department_id) = 1)`
    constraint_text = bullets.get("约束", "")
    if "三选一" in constraint_text or "num_nonnulls" in constraint_text:
        checks.append(CheckSpec(table=table, kind="subject", columns=tuple(SUBJECT_COLUMNS)))

    return checks


def load_design_spec(doc_path: Path | None = None) -> DesignSpec:
    """解析设计文档，返回结构化期望。"""
    path = doc_path or DESIGN_DOC
    doc_text = path.read_text(encoding="utf-8")
    lines = doc_text.split("\n")
    section8 = _parse_section8_enums(doc_text)

    spec = DesignSpec()
    for table, body in _split_table_sections(lines):
        columns = _parse_columns(table, body)
        bullets = _parse_bullets(body)
        primary_key = _parse_primary_key(table, columns, bullets)
        foreign_keys = _parse_foreign_keys(table, columns, bullets)
        table_spec = TableSpec(
            name=table,
            columns=columns,
            primary_key=primary_key,
            foreign_keys=foreign_keys,
            uniques=_parse_uniques(table, foreign_keys, bullets),
            checks=_parse_checks(table, columns, bullets, section8, body),
        )
        spec.tables[table] = table_spec
    return spec
