"""声明式 ORM 基线（Phase 0.5C-01 · EA-05C01-T01 · Issue #17）。

职责边界：

* 本模块只提供**纯技术能力** —— 声明式 ``Base``、唯一 ``MetaData``、
  公共列 Mixin、约束命名辅助。**不含任何业务语义**，
  也不感知任何业务层模块（依赖方向自上而下，见 CLAUDE.md §3）。
* 具体表映射落在**拥有该表业务语义的那一层**（``runtime.*`` → Runtime 层，
  ``iam.*`` → Application 层 IAM 子包），**不在本模块集中登记**。
* 约束**必须显式命名**（Spec D3）—— 复合唯一约束的列数不定，
  模板化不可行；命名辅助只提供**生成规则**，具体 ``name=`` 由模型侧写。
* ``jsonb`` 列统一用 PostgreSQL 专用 ``JSONB``（由本模块导出，
  业务层**不直接 import 方言**，也不退回通用 ``JSON``）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, MetaData, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from enterprise_agent.shared.utils.ids import new_uuid7

__all__ = [
    "JSONB",
    "Base",
    "CommonColumnsMixin",
    "CreatedAtMixin",
    "CreatedByMixin",
    "TimestampedMixin",
    "check_constraint_name",
    "enum_check_sqltext",
    "enum_default_sqltext",
    "foreign_key_name",
    "metadata",
    "primary_key_name",
    "unique_constraint_name",
]


class Base(DeclarativeBase):
    """全部业务模型共用的声明式基类。

    **只允许一个 ``MetaData``** —— 多个元数据会让跨 schema 的字符串外键引用
    （如 ``"iam.user.id"``）无处解析。Schema **逐表**声明
    （``__table_args__ = {"schema": "runtime"}``），不靠 ``metadata.schema``，
    因为首批模型横跨 ``runtime`` / ``iam`` 两个 schema。
    """

    metadata = MetaData()


#: 供一致性守卫读取的**统一元数据视图**（Spec D13）。
#: 与 ``Base.metadata`` 是同一个对象。
metadata = Base.metadata


class CommonColumnsMixin:
    """公共列 Mixin：**只含标识列**。

    * ``id`` → ``uuid NOT NULL``，**无数据库默认值**；
      由应用侧 ``default=new_uuid7`` 生成（UUIDv7 的**唯一生成入口**，
      见 ``enterprise_agent.shared.utils.ids``）。

    时间戳列单独成 :class:`TimestampedMixin` —— DDL 里并非每张表都有
    ``updated_at``（首批 13 张表中有 6 张没有），把时间戳捆绑进公共列会让
    ORM 比 DDL **多一列**，一致性守卫必然失败（Spec D13）。
    """

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=new_uuid7,
    )


class CreatedAtMixin:
    """创建时间 Mixin：**只有** ``created_at``。

    * ``created_at`` → ``timestamptz NOT NULL DEFAULT now()``。

    首批映射的 13 张表**全部**有 ``created_at``（DDL 事实），
    但其中 6 张**没有** ``updated_at``（事件、租约、Checkpoint 引用、
    Outbox 事件、配置修订、配置快照）—— 这类表混入
    :class:`TimestampedMixin` 会比 DDL **多一列**，一致性守卫必然失败。

    因此把 ``created_at`` 单独成 Mixin，由 :class:`TimestampedMixin`
    继承并**追加** ``updated_at``：「有创建时间」是共性，
    「有更新时间」才是可选项。

    **裁决记录（工单 #18 第 8 条与 DDL 事实冲突）**：工单原文写「DDL 无
    ``updated_at`` 的 6 张表**只混** ``CommonColumnsMixin``」，但 DDL 事实是
    **13 张表全部有** ``created_at`` —— 只混 ``CommonColumnsMixin`` 会缺
    ``created_at`` 列，与工单自己要求的「列集合完全一致」（Spec D13）直接冲突。
    故拆出本 Mixin：这 6 张表改混 ``CommonColumnsMixin + CreatedAtMixin``。
    该裁决须由 ADR-0023（Issue #26「文档与 ADR-0023 同步」）收录。
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class TimestampedMixin(CreatedAtMixin):
    """时间戳 Mixin：创建/更新时间。

    * ``created_at`` / ``updated_at`` → ``timestamptz NOT NULL DEFAULT now()``。
    * ``updated_at`` 额外带 ``onupdate=func.now()`` —— **不建数据库触发器**
      （ADR-0015 默认项 1），因此 ORM 侧必须自带更新值。

    **仅在目标表 DDL 确有这两个列时才混入**（与 :class:`CreatedByMixin`
    同一条规则）：DDL 里没有 ``updated_at`` 的表（事件、租约、Checkpoint 引用、
    Outbox 事件、配置修订、配置快照）不能引入本 Mixin，
    只能引入 :class:`CreatedAtMixin`。

    注意：``updated_at`` 由 **SQLAlchemy 层**维护 —— ORM flush 与 Core 层
    ``update()`` 语句**都会**带上 ``onupdate``（SQLAlchemy 会把带 ``onupdate``
    的列注入 UPDATE 的 SET 子句）；但**绕过 SQLAlchemy 的原生 SQL**
    （外部工具写入、数据库侧批处理）不会刷新该列。
    """

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class CreatedByMixin:
    """创建者列 Mixin：可空 ``uuid`` + 外键 ``iam.user.id``。

    **仅在目标表 DDL 确有 ``created_by`` 列时才混入**（Spec D4）——
    DDL 里没有该列的表不能引入本 Mixin，否则 ORM 与 DDL 不一致。

    外键用**字符串形式**（``"iam.user.id"``）跨 schema 引用，
    因此**不产生跨包 import**（Spec D3）—— 也意味着目标模型模块未注册时
    元数据解析会**显式失败**，而不是静默少比一张表。

    约束名按**宿主表名**自动生成（``<宿主表>_created_by_fkey``）——
    用 ``declared_attr`` 而非普通 ``mapped_column``：Mixin 本身不知道宿主表名，
    只有在映射时才能拿到 ``cls.__tablename__``（实测 SQLAlchemy 2.0.58 支持）。
    这样既满足「约束显式命名」（Spec D3），又不会因「列级 ForeignKey +
    表级 ForeignKeyConstraint 同列」而产生**重复外键**（实测会生成两条）。

    删除行为固定为 ``RESTRICT`` —— DDL 里全部 124 处外键都是
    ``ON DELETE RESTRICT``，ORM 侧必须一致（Spec D13 要比对删除行为）。
    """

    #: 宿主表名 —— 由 declarative 在映射时填充（Mixin 自身不含表名）。
    __tablename__: str

    @declared_attr
    def created_by(cls) -> Mapped[uuid.UUID | None]:  # noqa: N805
        """可空的创建者列，引用 ``iam.user.id``。"""
        return mapped_column(
            Uuid,
            ForeignKey(
                "iam.user.id",
                name=f"{cls.__tablename__}_created_by_fkey",
                ondelete="RESTRICT",
            ),
            nullable=True,
        )


# --------------------------------------------------------------------------------------
# 约束命名辅助
#
# 命名规则与 DDL（``scripts/sql/V0001__initial_schema.sql``）**逐字一致**：
#   主键     <表>_pkey
#   外键     <表>_<列>_fkey
#   检查     <表>_<列>_check
#   单列唯一 <表>_<列>_key
#   复合唯一 <表>_<列1>_<列2>_key（列数不定，逐列拼接）
#
# 这些函数只负责**生成名字**；把名字写进模型是模型侧的
# ``name=`` 责任（辅助函数不读元数据，不猜列序）。
# --------------------------------------------------------------------------------------


def primary_key_name(table_name: str) -> str:
    """主键约束名：``<表>_pkey``。"""
    return f"{table_name}_pkey"


def foreign_key_name(table_name: str, column_name: str) -> str:
    """外键约束名：``<表>_<列>_fkey``。"""
    return f"{table_name}_{column_name}_fkey"


def check_constraint_name(table_name: str, column_name: str) -> str:
    """检查约束名：``<表>_<列>_check``。"""
    return f"{table_name}_{column_name}_check"


def unique_constraint_name(table_name: str, *column_names: str) -> str:
    """唯一约束名：``<表>_<列1>_<列2>_key``。

    复合唯一约束的**列数不定**，无法用同一个模板表达，
    这正是必须显式命名、不能依赖 ``MetaData.naming_convention`` 的原因。
    """
    return f"{table_name}_{'_'.join(column_names)}_key"


# --------------------------------------------------------------------------------------
# CHECK 约束文本
#
# DDL 里所有枚举型列都用同一种写法：
#   CHECK (<列> IN ('A', 'B', ...))
#
# 取值清单既出现在 DDL，又出现在 Python 侧的 StrEnum 里 ——
# 两者必须是**同一份事实**。让枚举成为唯一入口、CHECK 文本由枚举生成，
# 就不会出现「改了枚举忘了改 DDL」的漂移。
#
# 成员**顺序**也是契约：一致性守卫逐字比对 DDL 的取值清单顺序，
# 因此枚举成员的声明顺序必须与 DDL 中的书写顺序一致。
#
# 状态列的 ``server_default`` 取值也来自**同一份枚举**
# （见 :func:`enum_default_sqltext`）—— 否则枚举一改，
# 默认值就会落在 CHECK 取值域之外。
# --------------------------------------------------------------------------------------


def enum_check_sqltext(column_name: str, enum_type: type[StrEnum]) -> str:
    """由枚举生成 CHECK 约束文本：``<列> IN ('A', 'B')``。

    * 枚举成员的**声明顺序**即取值清单顺序 —— 必须与 DDL 书写顺序一致。
    * 单引号按 SQL 惯例转义（``'`` → ``''``）。
    """
    values_sql = ", ".join(
        f"'{_escape_single_quotes(member.value)}'" for member in enum_type
    )
    return f"{column_name} IN ({values_sql})"


def enum_default_sqltext(member: StrEnum) -> str:
    """由枚举成员生成**带引号**的字符串默认值文本：``'ACTIVE'``。

    状态列的 ``server_default`` 与其 CHECK 取值域是**同一份事实** ——
    用枚举成员生成默认值，就不会出现「改了枚举、忘了改默认值」的漂移。

    必须带引号：裸 ``ACTIVE`` 会被 PostgreSQL 当成标识符而非字符串字面量。
    """
    return f"'{_escape_single_quotes(member.value)}'"


def _escape_single_quotes(text_value: str) -> str:
    """把文本里的单引号按 SQL 字面量惯例转义（``'`` → ``''``）。"""
    return text_value.replace("'", "''")
