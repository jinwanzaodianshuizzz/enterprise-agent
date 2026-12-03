"""ORM 映射基线的单元测试（Phase 0.5C-01 · EA-05C01-T01 · Issue #17）。

覆盖范围（**只测本 Ticket 的 seam，不越界到业务表映射**）：

* **S2 约束命名辅助** —— 输出必须与 ``scripts/sql/V0001__initial_schema.sql``
  里的约束名**逐字相同**。期望值直接抄自 DDL 字面量，不按同一公式重算
  （避免「同源重算的同义反复」——那种断言永远通过，证明不了任何事）。
* **S3 公共列 Mixin 契约** —— 列的类型 / 可空 / 服务端默认值 / 应用侧更新值
  / 主键默认值，经 ORM 元数据观察，**不连数据库**。
* **S1 Base 与 Schema 归属** —— 单一元数据、逐表声明 schema、同名表跨 schema 共存。
* **S4 跨 Schema 外键解析** —— 目标表缺失时**显式失败**（不静默通过），
  目标表存在时按 schema 正确解析。

**探针模型一律挂在本地独立 Base 上**（自带 ``MetaData``），
不注册进共享 ``Base.metadata`` —— 否则测试用表会混进「已映射模型集合」，
污染后续的一致性守卫。

**单元层不连真实数据库**：这里只验证「映射声明成不成立」，
真实库上的一致性由 ``tests/integration/database/`` 的守卫覆盖。
"""

from __future__ import annotations

import ast
import inspect
import uuid
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import JSON, ForeignKey, MetaData, String, Table, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import NoReferencedTableError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import DateTime

from enterprise_agent.infrastructure.database import orm
from enterprise_agent.infrastructure.database.orm import (
    Base,
    CommonColumnsMixin,
    CreatedAtMixin,
    CreatedByMixin,
    TimestampedMixin,
    check_constraint_name,
    enum_check_sqltext,
    enum_default_sqltext,
    foreign_key_name,
    metadata,
    primary_key_name,
    unique_constraint_name,
)
from enterprise_agent.shared.utils.ids import new_uuid7

pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------------------
# 探针模型：本地独立 Base，不污染共享元数据
# --------------------------------------------------------------------------------------


class 探针基类(DeclarativeBase):
    """本地探针基类。

    **刻意不继承生产的 ``Base``** —— 共享 ``Base.metadata`` 是进程级全局对象，
    测试用表注册进去会混进「已映射模型集合」。挂到独立基类上，
    共享元数据在本用例执行前后保持原样。
    """

    metadata = MetaData()


class 探针任务(探针基类, CommonColumnsMixin, TimestampedMixin):
    """带标识列 + 时间戳列的表（``runtime.agent_task`` 的形状）。"""

    __tablename__ = "agent_task"
    __table_args__: Any = {"schema": "runtime"}  # noqa: RUF012

    status: Mapped[str] = mapped_column(String(32), nullable=False)


class 探针事件(探针基类, CommonColumnsMixin):
    """**只有**标识列的表（``runtime.agent_event`` 的形状）。

    DDL 里 ``agent_event`` / ``worker_lease`` / ``execution_checkpoint_ref`` /
    ``outbox_event`` 四张表**没有** ``updated_at`` —— 这类表不能引入
    :class:`TimestampedMixin`，否则 ORM 比 DDL 多一列（Spec D13）。
    """

    __tablename__ = "agent_event"
    __table_args__: Any = {"schema": "runtime"}  # noqa: RUF012

    payload: Mapped[str] = mapped_column(String(64), nullable=False)


class 探针仅创建时间(探针基类, CommonColumnsMixin, CreatedAtMixin):
    """**只有**创建时间列的表（``runtime.agent_event`` 的形状）。

    首批 13 张表**全部**有 ``created_at``（DDL 事实），但其中 6 张
    没有 ``updated_at`` —— 这类表引入 :class:`CreatedAtMixin`，
    引入 :class:`TimestampedMixin` 会多出一列（Spec D13）。
    """

    __tablename__ = "probe_created"
    __table_args__: Any = {"schema": "runtime"}  # noqa: RUF012

    payload: Mapped[str] = mapped_column(String(64), nullable=False)


class 探针状态(StrEnum):
    """取值顺序抄自 DDL ``tenant_status_check`` 的字面量顺序。"""

    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"


class 探针用户(探针基类, CreatedByMixin):
    """带创建者列的表（``iam.user`` 的形状，自引用外键）。"""

    __tablename__ = "user"
    __table_args__: Any = {"schema": "iam"}  # noqa: RUF012

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False)


class 探针运行用户(探针基类):
    """与 ``探针用户`` **同名**但不同 schema 的表，并跨 schema 引用前者。"""

    __tablename__ = "user"
    __table_args__: Any = {"schema": "runtime"}  # noqa: RUF012

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("iam.user.id"))

class 探针会话(探针基类, CreatedByMixin):
    """另一张带创建者列的表 —— 用于验证外键名**按宿主表**生成。"""

    __tablename__ = "agent_session"
    __table_args__: Any = {"schema": "runtime"}  # noqa: RUF012

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)


class 未注册基类(DeclarativeBase):
    """外键目标**故意不存在**的元数据 —— 用于验证「漏导入即显式失败」。"""

    metadata = MetaData()


class 未注册外键表(未注册基类):
    """外键指向 ``iam.user.id``，但该元数据里没有这张表。"""

    __tablename__ = "dangling"
    __table_args__: Any = {"schema": "runtime"}  # noqa: RUF012

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("iam.user.id"))


# --------------------------------------------------------------------------------------
# 断言辅助
# --------------------------------------------------------------------------------------


def _服务端默认值文本(列: Any) -> str | None:
    """返回列的服务端默认值渲染文本；无默认值时返回 ``None``。"""
    默认值 = 列.server_default
    if 默认值 is None:
        return None
    return str(getattr(默认值, "arg", 默认值))


def _应用侧更新文本(列: Any) -> str | None:
    """返回列的应用侧更新值渲染文本；未设置时返回 ``None``。

    SQLAlchemy 会把 ``onupdate=func.now()`` 包成 ``ColumnElementColumnDefault``，
    直接 ``str(列.onupdate)`` 得到的是包装器描述串，必须取 ``.arg`` 才是真正的 SQL 表达式。
    """
    更新值 = 列.onupdate
    if 更新值 is None:
        return None
    return str(getattr(更新值, "arg", 更新值))


def _触发元数据解析(元数据: MetaData) -> None:
    """触发元数据排序 —— 外键目标缺失时此处抛错。"""
    _ = 元数据.sorted_tables


# --------------------------------------------------------------------------------------
# 组 A · 约束命名辅助（期望值取自 DDL 字面量）
# --------------------------------------------------------------------------------------


def test_主键约束名是表名加pkey() -> None:
    """主键约束名 = ``<表名>_pkey``（DDL 实测形态）。"""
    assert primary_key_name("agent_task") == "agent_task_pkey"


def test_外键约束名是表名加列名加fkey() -> None:
    """外键约束名 = ``<表名>_<列名>_fkey``。"""
    assert foreign_key_name("agent_task", "tenant_id") == "agent_task_tenant_id_fkey"


def test_检查约束名是表名加列名加check() -> None:
    """检查约束名 = ``<表名>_<列名>_check``。"""
    assert check_constraint_name("agent_task", "status") == "agent_task_status_check"


def test_单列唯一约束名是表名加列名加key() -> None:
    """单列唯一约束名 = ``<表名>_<列名>_key``。"""
    assert unique_constraint_name("tenant", "code") == "tenant_code_key"


def test_复合唯一约束名拼接全部列名() -> None:
    """复合唯一约束名 = ``<表名>_<列1>_<列2>_key``；列数不定，逐列拼接。

    复合唯一列数不固定，**无法用同一个模板表达**（Spec D3）——
    这正是必须显式命名、不能依赖 ``naming_convention`` 的原因。
    """
    assert unique_constraint_name("user", "tenant_id", "username") == (
        "user_tenant_id_username_key"
    )
    assert unique_constraint_name("user", "tenant_id", "auth_source", "external_id") == (
        "user_tenant_id_auth_source_external_id_key"
    )


@pytest.mark.parametrize(
    ("生成函数", "表名", "列名", "期望名"),
    [
        (check_constraint_name, "agent_task", "status", "agent_task_status_check"),
        (check_constraint_name, "outbox_event", "status", "outbox_event_status_check"),
        (check_constraint_name, "worker", "status", "worker_status_check"),
        (foreign_key_name, "agent_task", "tenant_id", "agent_task_tenant_id_fkey"),
        (foreign_key_name, "user", "created_by", "user_created_by_fkey"),
        (unique_constraint_name, "tenant", "code", "tenant_code_key"),
        (unique_constraint_name, "worker", "instance_id", "worker_instance_id_key"),
    ],
)
def test_命名辅助与DDL中真实约束名逐字一致(
    生成函数: Callable[[str, str], str], 表名: str, 列名: str, 期望名: str
) -> None:
    """期望值直接抄自 ``scripts/sql/V0001__initial_schema.sql``。

    这里**不按同一公式重算**期望值 —— 那样断言恒成立，等于没测。
    """
    assert 生成函数(表名, 列名) == 期望名


def test_枚举检查文本渲染为列in取值清单() -> None:
    """枚举 → CHECK 约束文本：``列 IN ('A', 'B')``。

    期望值逐字抄自 DDL 的 ``tenant_status_check``。
    枚举成员顺序 = DDL 取值顺序 —— 两者是**同一份事实**。
    """
    assert enum_check_sqltext("status", 探针状态) == "status IN ('ACTIVE', 'DISABLED')"


def test_枚举检查文本与约束名组合后与DDL逐字一致() -> None:
    """命名辅助 + 枚举文本 = DDL 里那条约束的完整形态。"""
    约束名 = check_constraint_name("tenant", "status")
    文本 = enum_check_sqltext("status", 探针状态)

    assert (约束名, 文本) == ("tenant_status_check", "status IN ('ACTIVE', 'DISABLED')")


def test_枚举默认值文本带引号() -> None:
    """枚举成员 → 字符串默认值文本：``'ACTIVE'``。

    必须带引号 —— 裸 ``ACTIVE`` 会被 PostgreSQL 当成标识符而非字符串字面量。
    """
    assert enum_default_sqltext(探针状态.ACTIVE) == "'ACTIVE'"


def test_枚举默认值取值必在同枚举的检查清单内() -> None:
    """默认值与 CHECK 取值域同源 —— 不会出现「默认值不在取值域内」。"""
    默认值 = enum_default_sqltext(探针状态.ACTIVE)

    assert 默认值 in enum_check_sqltext("status", 探针状态)


# --------------------------------------------------------------------------------------
# 组 B · 公共列 Mixin 契约
# --------------------------------------------------------------------------------------


def test_标识Mixin只提供主键列() -> None:
    """标识 Mixin 只给 ``id`` —— 时间戳列**不**捆绑在里面。

    DDL 里并非每张表都有 ``updated_at``（首批 13 张表中 6 张没有），
    捆绑进去会让 ORM 比 DDL 多一列，一致性守卫必然失败（Spec D13）。
    """
    列名集合 = set(探针事件.__table__.c.keys())

    assert 列名集合 == {"id", "payload"}


def test_时间戳Mixin提供创建与更新时间列() -> None:
    """时间戳 Mixin 给 ``created_at`` + ``updated_at``（两个）。"""
    列名集合 = set(探针任务.__table__.c.keys())

    assert 列名集合 == {"id", "created_at", "updated_at", "status"}


def test_创建时间Mixin只提供创建时间列() -> None:
    """创建时间 Mixin 只给 ``created_at`` —— **没有** ``updated_at``。

    DDL 里首批 13 张表**全部**有 ``created_at``，但其中 6 张**没有**
    ``updated_at`` —— 这类表只能混本 Mixin，混时间戳 Mixin 会多出一列。
    """
    列名集合 = set(探针仅创建时间.__table__.c.keys())

    assert 列名集合 == {"id", "created_at", "payload"}


def test_时间戳Mixin继承创建时间Mixin() -> None:
    """``TimestampedMixin`` 继承 ``CreatedAtMixin`` —— 只**追加** ``updated_at``。

    「有创建时间」是全部表的共性，「有更新时间」才是可选项 —— 两者的关系
    用继承表达，避免两份 ``created_at`` 列定义各自漂移。
    """
    assert issubclass(TimestampedMixin, CreatedAtMixin)


def test_两个Mixin的创建时间列定义一致() -> None:
    """两个 Mixin 提供的 ``created_at`` 是同一份列定义。

    只混 ``CreatedAtMixin`` 的表与混 ``TimestampedMixin`` 的表，
    ``created_at`` 的类型、默认值、可空性必须完全一致。
    """
    仅创建时间列 = 探针仅创建时间.__table__.c.created_at
    时间戳表列 = 探针任务.__table__.c.created_at

    assert isinstance(仅创建时间列.type, DateTime)
    assert 仅创建时间列.type.timezone is True
    assert 仅创建时间列.nullable is False
    assert _服务端默认值文本(仅创建时间列) == "now()"
    assert _服务端默认值文本(时间戳表列) == "now()"


def test_主键是uuid类型且没有服务端默认值() -> None:
    """主键由**应用层**生成 UUIDv7，数据库侧无默认值（ADR-0015 / Spec D4）。"""
    主键列 = 探针任务.__table__.c.id

    assert isinstance(主键列.type, Uuid)
    assert 主键列.server_default is None


def test_主键默认值由应用层生成uuid7() -> None:
    """主键默认值是 ``new_uuid7`` —— **UUIDv7 的唯一生成入口**。

    断言两件事：默认值是**可调用**的（不是 SQL 表达式），
    且它最终调用的是 ``new_uuid7``（``__wrapped__`` 是包装前的原函数）。
    """
    主键列 = 探针任务.__table__.c.id

    默认值 = 主键列.default
    assert 默认值 is not None
    assert 默认值.is_callable is True

    生成函数 = getattr(默认值, "arg", None)
    assert 生成函数 is not None
    assert getattr(生成函数, "__wrapped__", None) is new_uuid7

    生成值 = 生成函数(None)
    assert isinstance(生成值, uuid.UUID)
    assert 生成值.version == 7


def test_时间戳列是带时区时间类型且不可空() -> None:
    """``timestamptz`` ↔ ``DateTime(timezone=True)``，且 NOT NULL。"""
    for 列名 in ("created_at", "updated_at"):
        列 = 探针任务.__table__.c[列名]

        assert isinstance(列.type, DateTime), 列名
        assert 列.type.timezone is True, 列名
        assert 列.nullable is False, 列名


def test_创建时间与更新时间的服务端默认值都是now() -> None:
    """``DEFAULT now()`` ↔ ``server_default=func.now()``。"""
    for 列名 in ("created_at", "updated_at"):
        列 = 探针任务.__table__.c[列名]

        assert _服务端默认值文本(列) == "now()", 列名


def test_更新时间的应用侧更新值是now() -> None:
    """``updated_at`` 由**应用侧** ``onupdate=func.now()`` 维护。

    **不使用数据库触发器**（ADR-0015 默认项 1）——
    因此 ORM 侧必须有 ``onupdate``，否则更新时间永远不刷新。
    """
    列 = 探针任务.__table__.c.updated_at

    assert _应用侧更新文本(列) == "now()"


def test_创建者列可空且引用iam用户表() -> None:
    """``created_by`` 可空，引用 ``iam.user.id``，且无服务端默认值。"""
    列 = 探针用户.__table__.c.created_by

    assert 列.nullable is True
    assert 列.server_default is None
    assert {外键.target_fullname for 外键 in 列.foreign_keys} == {"iam.user.id"}


def test_创建者外键的删除行为是restrict() -> None:
    """外键删除行为 = ``RESTRICT``，与 DDL 一致。

    DDL 里全部 124 处外键都是 ``ON DELETE RESTRICT``（实测无其他行为），
    ORM 侧必须逐字一致 —— Spec D13 的守卫要比对删除行为。
    """
    列 = 探针用户.__table__.c.created_by

    外键 = next(iter(列.foreign_keys))

    assert 外键.ondelete == "RESTRICT"


def test_创建者外键名按宿主表生成() -> None:
    """外键约束名 = ``<宿主表>_created_by_fkey``，**逐宿主表不同**。

    Mixin 不知道宿主表名，只有在映射时才能拿到 —— 因此用 ``declared_attr``
    在映射期生成名字。DDL 里同名形态逐字一致
    （``user_created_by_fkey`` / ``agent_session_created_by_fkey``）。

    若这里退化成一个共享名字，所有宿主表的外键就会共用一个约束名 ——
    与 DDL 不一致，且 PostgreSQL 会拒绝建表。
    """
    期望 = {
        "iam.user": "user_created_by_fkey",
        "runtime.agent_session": "agent_session_created_by_fkey",
    }
    表清单 = (cast(Table, 探针用户.__table__), cast(Table, 探针会话.__table__))
    实际 = {
        f"{表.schema}.{表.name}": next(iter(表.foreign_key_constraints)).name
        for 表 in 表清单
    }

    assert 实际 == 期望


def test_创建者外键每列只生成一条约束() -> None:
    """一张表上**只有一条**外键约束指向 ``iam.user.id``。

    列级 ``ForeignKey`` 与表级 ``ForeignKeyConstraint`` 同时作用于同一列时，
    SQLAlchemy 会生成**两条**外键约束（实测）—— 必须在两种写法间二选一。
    """
    for 表 in (cast(Table, 探针用户.__table__), cast(Table, 探针会话.__table__)):
        约束集合 = [
            约束
            for 约束 in 表.foreign_key_constraints
            if 约束.elements[0].target_fullname == "iam.user.id"
        ]

        assert len(约束集合) == 1, f"{表.name} 的创建者外键重复：{约束集合}"


def test_导出的是postgresql专用jsonb类型() -> None:
    """``jsonb`` 列用 PostgreSQL 专用 ``JSONB``，不退回通用 ``JSON``。

    由基础设施层统一导出，业务层不直接 import 方言。
    """
    assert orm.JSONB is JSONB
    assert orm.JSONB is not JSON


# --------------------------------------------------------------------------------------
# 组 C · Base 与 Schema 归属
# --------------------------------------------------------------------------------------


def test_基类暴露唯一元数据() -> None:
    """全部模型共用**同一个** ``MetaData``，不得出现第二个。

    多个 ``MetaData`` 会让跨 schema 外键的字符串引用无处解析。
    """
    assert Base.metadata is metadata
    assert isinstance(metadata, MetaData)


def test_元数据不预设默认schema() -> None:
    """Schema **逐表**声明，不靠元数据默认值 —— 首批模型跨 ``runtime`` / ``iam``。"""
    assert metadata.schema is None


def test_表可按表声明schema() -> None:
    """表的 schema 由 ``__table_args__`` 指定。"""
    assert 探针任务.__table__.schema == "runtime"
    assert 探针用户.__table__.schema == "iam"


def test_同名表可以在不同schema共存() -> None:
    """同名表在不同 schema 下互不冲突 —— 这正是逐表声明 schema 的意义。"""
    键集合 = set(探针基类.metadata.tables.keys())

    assert "iam.user" in 键集合
    assert "runtime.user" in 键集合


# --------------------------------------------------------------------------------------
# 组 D · 跨 Schema 外键解析
# --------------------------------------------------------------------------------------


def test_外键目标未注册时显式失败() -> None:
    """目标表未注册 → **显式抛错**，不静默通过。

    这是「显式导入清单」成立的前提：漏导入某个模型模块时，
    装配/守卫必须**立刻失败**，而不是悄悄少比一张表。
    """
    with pytest.raises(NoReferencedTableError):
        _触发元数据解析(未注册基类.metadata)


def test_外键目标注册后按schema正确解析() -> None:
    """目标表已注册 → 字符串引用按 schema 正确解析到目标列。"""
    _触发元数据解析(探针基类.metadata)

    外键列 = 探针运行用户.__table__.c.tenant_id
    解析目标 = {外键.column for 外键 in 外键列.foreign_keys}

    assert 解析目标 == {探针用户.__table__.c.id}


# --------------------------------------------------------------------------------------
# 组 E · 架构约束（AST 判定，不用文本 grep）
# --------------------------------------------------------------------------------------


def _解析源文件() -> ast.Module:
    """读取并解析 ``orm.py`` 的语法树。

    源文件由 ``Base`` 的定义位置反查 —— ``Base`` 定义在 ``orm.py`` 里，
    因此不需要额外 import 该模块（避免为拿路径而引入模块别名）。
    """
    源文件 = Path(inspect.getfile(Base))

    return ast.parse(源文件.read_text(encoding="utf-8"))


def _导入的模块集合(语法树: ast.Module) -> set[str]:
    """收集所有被导入的模块名（含 ``from x import y`` 的 ``x``）。"""
    模块集合: set[str] = set()
    for 节点 in ast.walk(语法树):
        if isinstance(节点, ast.Import):
            模块集合.update(别名.name for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom) and 节点.module:
            模块集合.add(节点.module)
    return 模块集合


def test_映射基线不导入任何业务层模块() -> None:
    """基础设施层不得反向依赖业务语义（CLAUDE.md §3 依赖方向自上而下）。"""
    模块集合 = _导入的模块集合(_解析源文件())

    违规前缀 = (
        "enterprise_agent.runtime",
        "enterprise_agent.application",
        "enterprise_agent.harness",
    )

    违规 = [模块 for 模块 in 模块集合 if 模块.startswith(违规前缀)]

    assert 违规 == [], f"基础设施层不得导入业务层模块：{模块集合}"


def test_映射基线不使用扫描式自动发现() -> None:
    """不提供 ``importlib`` / ``pkgutil`` 扫描式模型发现。

    自动发现会让「漏导入」变成静默行为（Spec D10 的显式导入清单要求）。
    """
    模块集合 = _导入的模块集合(_解析源文件())

    违规 = [
        模块
        for 模块 in 模块集合
        if 模块 == "importlib"
        or 模块.startswith("importlib.")
        or 模块 == "pkgutil"
        or 模块.startswith("pkgutil.")
    ]

    assert 违规 == []


def test_映射基线不调用create_all或drop_all() -> None:
    """不使用 ``create_all`` / ``drop_all``（ADR-0006、CLAUDE.md §6.2）。"""
    语法树 = _解析源文件()

    违规调用: list[str] = []
    for 节点 in ast.walk(语法树):
        if not isinstance(节点, ast.Call):
            continue
        函数 = 节点.func
        if isinstance(函数, ast.Attribute) and 函数.attr in {"create_all", "drop_all"}:
            违规调用.append(函数.attr)
        elif isinstance(函数, ast.Name) and 函数.id in {"create_all", "drop_all"}:
            违规调用.append(函数.id)

    assert 违规调用 == []
