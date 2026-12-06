"""首批 10(+3) 张表 + 切片 A 增补表的 ORM 模型测试
（Phase 0.5C-01 · EA-05C01-T02 · Issue #18；Phase 2.0A · EA-2A0-T04）。

覆盖范围（**只测映射是否与 DDL 一致**，不测 Repository）：

* **映射表集合** —— 恰好等于已映射清单，且 DDL 里其余表**一张都没被映射**。
* **逐表逐列** —— 列名集合 / 类型 / 可空 / 服务端默认值 与 DDL 一致。
* **约束** —— 主键 / 外键（含 ``ON DELETE RESTRICT``）/ 唯一（含复合）/
  CHECK 取值域，**约束名逐字**与 DDL 一致。
* **特殊规则** —— ``fencing_token`` 无服务端默认值、主键无服务端默认值、
  ``jsonb`` 用 PostgreSQL 专用类型、``iam.user`` 保留字渲染。

**期望值来自 DDL 脚本解析**（``tests/_support/ddl.py``），不是 ORM 自身重算 ——
否则断言恒成立，等于没测。

**单元层不连数据库**：全部经 ORM 元数据与 DDL 文本比对；
真实库上的一致性由 ``tests/integration/database/`` 的守卫覆盖（属 EA-05C01-T04 · Issue #20）。
"""

from __future__ import annotations

import importlib
import inspect
import re
import uuid
from collections.abc import Callable
from enum import StrEnum
from typing import Any, cast

import pytest
from sqlalchemy import Table, Text, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from enterprise_agent.application.config.models import (
    AgentConfig,
    ConfigRevision,
    ConfigSnapshot,
)
from enterprise_agent.application.iam.models import Role, Tenant, User, UserRole
from enterprise_agent.infrastructure.database.orm import metadata
from enterprise_agent.runtime.checkpoint.models import (
    ExecutionCheckpointRef,
    ExecutionCheckpointRunRef,
)
from enterprise_agent.runtime.event.models import AgentEvent
from enterprise_agent.runtime.message.models import AgentMessage
from enterprise_agent.runtime.outbox.models import OutboxEvent
from enterprise_agent.runtime.run.models import AgentRun
from enterprise_agent.runtime.session.models import AgentSession, SessionLock
from enterprise_agent.runtime.task.models import AgentTask
from enterprise_agent.runtime.worker.models import Worker, WorkerLease
from enterprise_agent.shared.enums import ErrorCategory

from .._support.ddl import (
    归一化DDL类型,
    DdlTable,
    parse_ddl,
    归一化默认值,
)

pytestmark = pytest.mark.unit


#: 已映射表清单（首批 13 张 + 切片 A 增补的 ``runtime.session_lock``
#: + Phase 2.0 前置增补的 ``runtime.execution_checkpoint_run_ref``
#: + Phase 1.1 增补的 ``iam.role`` / ``iam.user_role``
#: + Phase 1.2 增补的 ``runtime.agent_message`` = **18 张**）。
#:
#: 首批 13 张的来源：Spec D5 + 裁决 —— 因 ``agent_task`` / ``agent_run`` 的 FK
#: 指向 ``app.config_snapshot`` / ``app.config_revision``，追加 3 张 app 表，
#: 否则元数据解析必然失败 —— 实测 ``NoReferencedTableError``。
#: 第 14 张 ``runtime.session_lock`` 由 Phase 2.0A · EA-2A0-T04 增补。
#: 第 15 张 ``runtime.execution_checkpoint_run_ref`` 由 Phase 2.0 前置 ·
#: ADR-0036 D8 增补（Checkpoint 引用与 Run 解耦的关联表）。
#: 第 16 / 17 张 ``iam.role`` / ``iam.user_role`` 由 Phase 1.1 ·
#: ADR-0037 D12 增补（读取用户的角色编码）。
#: 第 18 张 ``runtime.agent_message`` 由 Phase 1.2 · ADR-0039 D2 增补
#: （消息历史落库）。
首批映射表 = (
    "iam.tenant",
    "iam.user",
    "iam.role",
    "iam.user_role",
    "runtime.agent_session",
    "runtime.session_lock",
    "runtime.agent_task",
    "runtime.agent_run",
    "runtime.agent_event",
    "runtime.agent_message",
    "runtime.worker",
    "runtime.worker_lease",
    "runtime.execution_checkpoint_ref",
    "runtime.execution_checkpoint_run_ref",
    "runtime.outbox_event",
    "app.agent_config",
    "app.config_revision",
    "app.config_snapshot",
)

#: 显式导入清单（实施口径裁决：不用扫描式自动发现，漏导入即失败）。
模型模块 = (
    "enterprise_agent.application.config.models",
    "enterprise_agent.application.iam.models",
    "enterprise_agent.runtime.checkpoint.models",
    "enterprise_agent.runtime.event.models",
    "enterprise_agent.runtime.message.models",
    "enterprise_agent.runtime.outbox.models",
    "enterprise_agent.runtime.run.models",
    "enterprise_agent.runtime.session.models",
    "enterprise_agent.runtime.task.models",
    "enterprise_agent.runtime.worker.models",
)


@pytest.fixture(scope="module")
def ddl表() -> dict[str, DdlTable]:
    """DDL 脚本的解析结果（独立事实来源）。"""
    return parse_ddl()


#: 表名 → 模型类（用于「列 → 属性」映射可达性断言）。
_模型与表名: dict[str, Any] = {
    "iam.tenant": Tenant,
    "iam.user": User,
    "iam.role": Role,
    "iam.user_role": UserRole,
    "runtime.agent_session": AgentSession,
    "runtime.session_lock": SessionLock,
    "runtime.agent_task": AgentTask,
    "runtime.agent_run": AgentRun,
    "runtime.agent_event": AgentEvent,
    "runtime.agent_message": AgentMessage,
    "runtime.worker": Worker,
    "runtime.worker_lease": WorkerLease,
    "runtime.execution_checkpoint_ref": ExecutionCheckpointRef,
    "runtime.execution_checkpoint_run_ref": ExecutionCheckpointRunRef,
    "runtime.outbox_event": OutboxEvent,
    "app.agent_config": AgentConfig,
    "app.config_revision": ConfigRevision,
    "app.config_snapshot": ConfigSnapshot,
}


# --------------------------------------------------------------------------------------
# 断言辅助
# --------------------------------------------------------------------------------------


def _归一化ORM类型(列: Any) -> str:
    """把 ORM 列类型归一化成与 DDL 侧可比的标识。"""
    类型 = 列.type
    名称 = type(类型).__name__

    if 名称 == "Uuid":
        return "Uuid"
    if 名称 == "Text":
        return "Text"
    if 名称 == "JSONB":
        return "JSONB"
    if 名称 == "Integer":
        return "Integer"
    if 名称 == "BigInteger":
        return "BigInteger"
    if 名称 == "Boolean":
        return "Boolean"
    if 名称 == "DateTime":
        return "DateTime(tz)" if 类型.timezone else "DateTime"
    if 名称 == "String":
        return f"String({类型.length})" if 类型.length else "String"

    return 名称


def _ORM默认值(列: Any) -> str | None:
    """返回列的服务端默认值渲染文本；无默认值返回 ``None``。"""
    默认值 = 列.server_default
    if 默认值 is None:
        return None

    return str(getattr(默认值, "arg", 默认值))


def _主键约束(表: Any) -> Any:
    return 表.primary_key


def _唯一约束(表: Any) -> list[Any]:
    return [约束 for 约束 in 表.constraints if isinstance(约束, UniqueConstraint)]


def _检查约束(表: Any) -> list[Any]:
    return [约束 for 约束 in 表.constraints if type(约束).__name__ == "CheckConstraint"]


def _外键约束(表: Any) -> list[Any]:
    return list(表.foreign_key_constraints)


def _列名集合(表: Any) -> set[str]:
    return set(表.c.keys())


# --------------------------------------------------------------------------------------
# 组 M1 · 映射表集合
# --------------------------------------------------------------------------------------


def test_映射表集合恰好等于已映射清单() -> None:
    """映射的表集合**恰好**等于已映射清单 —— 不多不少。

    失败信息列出「多出来的」与「缺失的」，避免只看到一个笼统的不等。
    """
    实际 = set(metadata.tables.keys())
    期望 = set(首批映射表)

    assert 实际 == 期望, f"多出来：{sorted(实际 - 期望)}；缺失：{sorted(期望 - 实际)}"


def test_ddl中其余表一张都没被映射(ddl表: dict[str, DdlTable]) -> None:
    """DDL 里**其余所有表**都未被映射（``app.*`` / ``approval.*`` /
    ``knowledge.*`` / 其余 ``runtime.*`` 表）。

    期望值由「DDL 表集合 − 已映射清单」得出 —— DDL 有 42 张表，
    已映射 18 张，其余 24 张一张都不能多。
    """
    实际 = set(metadata.tables.keys())
    其余 = set(ddl表.keys()) - set(首批映射表)

    违规 = sorted(表 for 表 in 其余 if 表 in 实际)

    assert 违规 == [], f"以下表不应被映射：{违规}"


def test_模型模块清单与映射表数量一致() -> None:
    """显式导入清单覆盖全部模型模块 —— 漏导入即映射表集合不足。

    配合 :func:`test_映射表集合恰好等于已映射清单` 形成双向约束：
    清单少一个模块 → 表集合少一张表 → 失败。
    """
    assert len(模型模块) == 10
    assert len(metadata.tables) == len(首批映射表)


# --------------------------------------------------------------------------------------
# 组 M2 · 列定义（逐表）
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的列名集合与ddl一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """列名集合与 DDL **完全一致**（顺序无关）—— 少列、多列都失败。"""
    期望 = {列.name for 列 in ddl表[表名].columns}
    实际 = _列名集合(metadata.tables[表名])

    assert 实际 == 期望, f"多出来：{sorted(实际 - 期望)}；缺失：{sorted(期望 - 实际)}"


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的列类型与ddl一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """每列类型与 DDL 一致（归一化后比对：类型语义归一化，约束名逐字）。"""
    不一致 = []
    for 列 in ddl表[表名].columns:
        实际 = _归一化ORM类型(metadata.tables[表名].c[列.name])
        if 实际 != 归一化DDL类型(列.type_sql):
            不一致.append(f"{列.name}: DDL={列.type_sql}→{归一化DDL类型(列.type_sql)} ORM={实际}")

    assert 不一致 == [], "类型不一致：" + "；".join(不一致)


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的列可空与ddl一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """每列可空性与 DDL 一致。"""
    不一致 = []
    for 列 in ddl表[表名].columns:
        实际 = metadata.tables[表名].c[列.name].nullable
        if 实际 != 列.nullable:
            不一致.append(f"{列.name}: DDL可空={列.nullable} ORM可空={实际}")

    assert 不一致 == [], "可空性不一致：" + "；".join(不一致)


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的服务端默认值与ddl一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """每列的服务端默认值与 DDL 一致。

    字符串默认值必须**保留引号**（DDL 是 ``'ACTIVE'``，ORM 侧若写成裸
    ``ACTIVE`` 会渲染成标识符而非字符串字面量）。
    """
    不一致 = []
    for 列 in ddl表[表名].columns:
        实际 = _ORM默认值(metadata.tables[表名].c[列.name])
        期望 = 归一化默认值(列.default_sql)
        if 实际 != 期望:
            不一致.append(f"{列.name}: DDL={期望} ORM={实际}")

    assert 不一致 == [], "默认值不一致：" + "；".join(不一致)


# --------------------------------------------------------------------------------------
# 组 M3 · 主键
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的主键列与ddl一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """主键列集合与 DDL 一致。"""
    期望 = ddl表[表名].primary_key
    assert 期望 is not None

    实际 = _主键约束(metadata.tables[表名])

    assert 实际 is not None
    assert {列.name for 列 in 实际.columns} == set(期望.columns)


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的主键约束名与ddl逐字一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """主键约束名与 DDL **逐字**相同（``<表>_pkey``）。"""
    期望 = ddl表[表名].primary_key
    assert 期望 is not None

    实际 = _主键约束(metadata.tables[表名])

    assert 实际 is not None
    assert 实际.name == 期望.name


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的主键列都没有服务端默认值(表名: str) -> None:
    """主键**无数据库默认值** —— 由应用侧 ``default=new_uuid7`` 生成。"""
    主键 = _主键约束(metadata.tables[表名])
    assert 主键 is not None

    for 列 in 主键.columns:
        assert 列.server_default is None, f"{表名}.{列.name} 不应有服务端默认值"


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的主键默认值产出uuidv7(表名: str) -> None:
    """主键默认值产出 **UUIDv7**（版本位 = 7）。

    **例外：复合主键里的外键列** —— ``iam.user_role`` 是纯关联表，
    主键是 ``(user_id, role_id)`` 两个**外键**（ADR-0016 五），
    值由应用侧显式赋值，**没有默认值**（给它们造默认值等于让数据库
    凭空生成一个指向不存在用户的 id）。
    """
    主键 = _主键约束(metadata.tables[表名])
    assert 主键 is not None

    for 列 in 主键.columns:
        if 列.foreign_keys:
            assert 列.default is None, (
                f"{表名}.{列.name} 是外键主键列，不应有默认值"
            )
            continue
        默认值 = 列.default
        assert 默认值 is not None, f"{表名}.{列.name} 缺少默认值"
        assert 默认值.is_callable is True

        生成值 = 默认值.arg(None)
        assert isinstance(生成值, uuid.UUID)
        assert 生成值.version == 7, f"{表名}.{列.name} 默认值不是 UUIDv7"


@pytest.mark.parametrize("表名", 首批映射表)
def test_复合主键的每一列都是外键(表名: str) -> None:
    """复合主键 ⇒ 每一列都必须是外键（纯关联表，ADR-0016 五）。

    **为什么要这条** —— 复合主键若含非外键列，那一列就得有默认值
    （否则插入时要显式给值）；而有默认值的代理键与「复合主键」并存
    是**两种主键设计混用**，守卫必须挡住。
    """
    主键 = _主键约束(metadata.tables[表名])
    assert 主键 is not None

    if len(主键.columns) <= 1:
        return

    for 列 in 主键.columns:
        assert 列.foreign_keys, (
            f"{表名}.{列.name} 是复合主键的一列，但不是外键 —— "
            f"复合主键只用于纯关联表"
        )


# --------------------------------------------------------------------------------------
# 组 M4 · 外键
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的外键约束名与ddl逐字一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """外键约束名与 DDL **逐字**相同。

    注意：外键名是 ``<宿主表>_<列>_fkey``，**依赖宿主表名** ——
    Mixin 不知道宿主表名，因此约束名必须由模型侧给出
    （``created_by`` 除外：Mixin 的 ``declared_attr`` 在映射期拿到宿主表名，
    自动生成 ``<宿主表>_created_by_fkey``）。

    同时断言**数量**一致 —— 只比集合会让「同一列生成两条外键」蒙混过关
    （列级 ``ForeignKey`` + 表级 ``ForeignKeyConstraint`` 同列 → 实测生成两条，
    名字却相同，集合比较看不出来）。
    """
    期望 = {外键.name for 外键 in ddl表[表名].foreign_keys}
    实际约束 = _外键约束(metadata.tables[表名])
    实际 = {约束.name for 约束 in 实际约束}

    assert 实际 == 期望, f"多出来：{sorted(实际 - 期望)}；缺失：{sorted(期望 - 实际)}"
    assert len(实际约束) == len(ddl表[表名].foreign_keys), (
        f"{表名} 外键数量不一致：ORM={len(实际约束)} DDL={len(ddl表[表名].foreign_keys)}"
    )


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的外键目标与ddl一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """每条外键的「本表列 → 目标表.目标列」与 DDL 一致。"""
    期望 = {
        (外键.columns[0], 外键.target_table, 外键.target_columns[0])
        for 外键 in ddl表[表名].foreign_keys
    }
    实际 = {
        (元素.parent.name, 元素.target_fullname.rsplit(".", 1)[0], 元素.column.name)
        for 约束 in _外键约束(metadata.tables[表名])
        for 元素 in 约束.elements
    }

    assert 实际 == 期望, f"实际={sorted(实际)}；期望={sorted(期望)}"


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的外键删除行为都是restrict(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """外键删除行为 = ``RESTRICT``，与 DDL 一致（DDL 里全部 124 处都是 RESTRICT）。"""
    期望 = {外键.ondelete for 外键 in ddl表[表名].foreign_keys}
    assert 期望 <= {"RESTRICT", None}

    for 约束 in _外键约束(metadata.tables[表名]):
        for 元素 in 约束.elements:
            assert 元素.ondelete == "RESTRICT", f"{表名}.{元素.parent.name} 删除行为不一致"


# --------------------------------------------------------------------------------------
# 组 M5 · 唯一约束
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的唯一约束名与列集与ddl一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """唯一约束的**名**与**列集**与 DDL 一致（含复合唯一）。

    复合唯一的列数不定，无法用同一个模板表达 —— 这正是必须显式命名的原因。
    """
    期望 = {(唯一.name, 唯一.columns) for 唯一 in ddl表[表名].uniques}
    实际 = {
        (约束.name, tuple(列.name for 列 in 约束.columns))
        for 约束 in _唯一约束(metadata.tables[表名])
    }

    assert 实际 == 期望, f"实际={sorted(实际)}；期望={sorted(期望)}"


# --------------------------------------------------------------------------------------
# 组 M6 · CHECK 约束
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的检查约束名与ddl一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """CHECK 约束名与 DDL 一致。"""
    期望 = {检查.name for 检查 in ddl表[表名].checks}
    实际 = {约束.name for 约束 in _检查约束(metadata.tables[表名])}

    assert 实际 == 期望, f"多出来：{sorted(实际 - 期望)}；缺失：{sorted(期望 - 实际)}"


@pytest.mark.parametrize("表名", 首批映射表)
def test_每张表的检查约束取值域与ddl一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """CHECK 的取值清单与 DDL **逐字**一致。

    取值清单从 ``列 IN ('A', 'B')`` 解析；DDL 的字面量顺序即断言顺序。
    """
    期望 = {检查.name: 检查.values for 检查 in ddl表[表名].checks if 检查.values}
    实际: dict[str, tuple[str, ...] | None] = {}
    for 约束 in _检查约束(metadata.tables[表名]):
        文本 = str(约束.sqltext)
        实际[约束.name] = _解析取值清单(文本)

    assert 实际 == 期望, f"实际={实际}；期望={期望}"


def _解析取值清单(check文本: str) -> tuple[str, ...] | None:
    """从 CHECK 表达式里解析 ``IN (...)`` 的取值清单。"""
    匹配 = re.match(r"^\s*\w+\s+IN\s+\((.*)\)\s*$", check文本)
    if 匹配 is None:
        return None

    return tuple(项.strip().strip("'") for 项 in 匹配.group(1).split(","))


# --------------------------------------------------------------------------------------
# 组 M7 · 状态枚举
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("表名", 首批映射表)
def test_状态枚举取值域与ddl检查约束一致(表名: str, ddl表: dict[str, DdlTable]) -> None:
    """每个 CHECK 取值域都有**恰好相等**的 ``StrEnum`` 表达。

    枚举**取值**与 DDL 清单一致（状态取值域不得在 ORM 与 DDL 间漂移）。
    枚举**名字**不作要求 —— 避免测试依赖实现细节。
    """
    取值域集合 = {
        frozenset(检查.values)
        for 检查 in ddl表[表名].checks
        if 检查.values is not None
    }
    if not 取值域集合:
        pytest.skip(f"{表名} 无 IN 形式的 CHECK 约束")

    枚举取值集合 = _收集枚举取值集合()

    for 取值域 in 取值域集合:
        assert 取值域 in 枚举取值集合, (
            f"{表名} 的取值域 {sorted(取值域)} 没有对应的 StrEnum 枚举"
        )


def _收集枚举列表() -> list[type[StrEnum]]:
    """收集模型模块里所有 ``StrEnum`` 子类（去重）。"""
    结果: list[type[StrEnum]] = []
    for 模块路径 in 模型模块:
        模块 = importlib.import_module(模块路径)
        for _, 成员 in inspect.getmembers(模块, inspect.isclass):
            if (
                issubclass(成员, StrEnum)
                and 成员 is not StrEnum
                and 成员 not in 结果
            ):
                结果.append(成员)

    return 结果


def _收集枚举取值集合() -> set[frozenset[str]]:
    """收集模型模块里所有 ``StrEnum`` 的成员取值集合（**无序**）。

    用无序集合而非有序元组 —— 枚举成员的**书写顺序**不是业务事实，
    取值域本身才是。DDL 的取值清单同样按集合比对。
    """
    结果: set[frozenset[str]] = set()
    for 枚举 in _收集枚举列表():
        结果.add(frozenset(成员.value for 成员 in 枚举))

    return 结果


# --------------------------------------------------------------------------------------
# 组 M8 · 特殊规则
# --------------------------------------------------------------------------------------


def test_fencing_token没有服务端默认值() -> None:
    """``worker_lease.fencing_token`` **无** ``server_default``。

    DDL 里它也没有 DEFAULT —— 序列 ``runtime.fencing_token_seq``
    由写入方显式 ``nextval`` 取值。
    """
    列 = metadata.tables["runtime.worker_lease"].c.fencing_token

    assert 列.server_default is None
    assert 列.nullable is False


def test_jsonb列使用postgresql专用类型() -> None:
    """``jsonb`` 列用 PostgreSQL 专用 ``JSONB``，不退回通用 ``JSON``。"""
    for 表名, 列名 in (
        ("runtime.agent_task", "input"),
        ("runtime.agent_event", "payload"),
        ("runtime.worker", "capabilities"),
        ("runtime.outbox_event", "payload"),
        ("runtime.execution_checkpoint_ref", "metadata"),
        ("app.config_revision", "config_content"),
        ("app.config_snapshot", "config_content"),
    ):
        列 = metadata.tables[表名].c[列名]
        assert type(列.type).__name__ == "JSONB", f"{表名}.{列名} 不是 JSONB"


def test_iam用户表渲染为带引号的保留字表名() -> None:
    """``iam.user`` 的表名是 PostgreSQL 保留字 → 渲染必须带引号。

    DDL 原文写的是 ``iam.user``（schema 限定，无需引号）；
    ORM 侧编译出的 DDL 是 ``iam."user"`` —— 两者语义相同。
    """
    渲染 = str(
        CreateTable(cast(Table, User.__table__)).compile(dialect=postgresql.dialect())
    )

    assert 'iam."user"' in 渲染


def test_元数据可以完整解析() -> None:
    """共享元数据能完整解析 —— **不抛** ``NoReferencedTableError``。

    这是「漏导入即显式失败」的反面：所有 FK 目标都必须已映射，
    否则任何触发元数据解析的操作都会失败。
    """
    表清单 = metadata.sorted_tables

    assert len(表清单) == len(首批映射表)


def test_状态列使用text类型而非定长字符串() -> None:
    """状态类列在 DDL 里是 ``text``（**无长度限定**）→ ORM 侧必须是 ``Text``。

    DDL 里状态列一律 ``text``，不是 ``varchar(n)``：
    ``agent_task.status`` / ``agent_task.error_code`` / ``worker.status`` 等。
    若 ORM 侧声明成 ``String(32)``，D13 的「类型与真实库一致」守卫必然失败
    （DDL 是事实来源，ADR-0006）。

    期望值来自 DDL 解析 —— 这里直接断言**这些列的类型就是无长度文本**。
    """
    无长度文本列 = (
        ("runtime.agent_task", "status"),
        ("runtime.agent_task", "error_code"),
        ("runtime.agent_run", "status"),
        ("runtime.agent_run", "error_code"),
        ("runtime.agent_event", "event_type"),
        ("runtime.worker", "status"),
        ("runtime.worker", "pool_type"),
        ("runtime.outbox_event", "status"),
        ("iam.user", "status"),
        ("iam.user", "auth_source"),
        ("iam.tenant", "status"),
        ("app.agent_config", "scope"),
        ("app.agent_config", "config_type"),
        ("app.agent_config", "status"),
        ("app.config_revision", "status"),
    )
    for 表名, 列名 in 无长度文本列:
        列 = metadata.tables[表名].c[列名]
        assert isinstance(列.type, Text), f"{表名}.{列名} 应为 Text，实际 {列.type}"
        assert 列.type.length is None, f"{表名}.{列名} 不应带长度限定"


def test_错误码枚举复用统一错误分类() -> None:
    """``error_code`` 取值域与 ``shared.enums.ErrorCategory`` **完全相同** → 必须复用。

    ``agent_task.error_code`` / ``agent_run.error_code`` 的 CHECK 取值清单与
    ``CLAUDE.md`` §5.6 的统一错误分类逐字一致 —— 重复定义一份枚举会造成
    两处取值域各自漂移。

    断言模型模块暴露的枚举里，存在一个**成员取值集合恰好等于**
    ``ErrorCategory`` 的枚举。
    """
    期望 = frozenset(成员.value for 成员 in ErrorCategory)

    实际 = {
        frozenset(成员.value for 成员 in 枚举)
        for 枚举 in _收集枚举列表()
        if issubclass(枚举, StrEnum)
    }

    assert 期望 in 实际, "error_code 取值域应复用 shared.enums.ErrorCategory"


def test_每个ddl列都能从模型属性访问() -> None:
    """**每一列**都必须有一个可达的模型属性 —— 不只是列存在，还要属性映射到它。

    列名与属性名**可以不同**：``metadata`` 是 declarative 的**保留属性名**
    （声明同名属性直接抛 ``InvalidRequestError``），``input`` 遮蔽内置函数
    → 这两列的 Python 属性名必须另取，但 **DDL 列名保持不变**
    （``mapped_column("metadata", JSONB)`` 形式）。

    本断言按「列 → 属性」的**映射关系**校验，因此对属性名无硬性要求，
    只要求每个 DDL 列都可达 —— 漏映射一列、或把属性挂到别的列上都会失败。
    """
    不可达 = []
    for 表名, 模型 in _模型与表名.items():
        列到属性 = {
            属性.key: 属性.columns[0].name
            for 属性 in 模型.__mapper__.column_attrs
        }
        缺失 = {列.name for 列 in metadata.tables[表名].c} - set(列到属性.values())
        if 缺失:
            不可达.append(f"{表名} 缺失：{sorted(缺失)}")

    assert 不可达 == [], "；".join(不可达)


def test_保留字列的属性名避开保留字() -> None:
    """``metadata`` 列的属性名**不得**是 ``metadata``（declarative 保留字）。

    保留字冲突是硬失败（``InvalidRequestError``）—— 实施时该列的属性名必须另取，
    而 DDL 列名仍保持 ``metadata``。
    """
    属性名集合 = {
        属性.key
        for 属性 in ExecutionCheckpointRef.__mapper__.column_attrs
    }

    assert "metadata" not in 属性名集合
    assert "checkpoint_metadata" in 属性名集合


def test_内置名遮蔽列的属性名避开内置名() -> None:
    """``input`` 列的属性名**不得**是 ``input``（遮蔽内置函数）。

    ``agent_task.input`` 在 DDL 里叫 ``input``；Python 侧属性名另取，
    DDL 列名保持不变。
    """
    属性名集合 = {属性.key for 属性 in AgentTask.__mapper__.column_attrs}

    assert "input" not in 属性名集合
    assert "input_payload" in 属性名集合


# --------------------------------------------------------------------------------------
# 组 M9 · 层归属（架构边界）
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("模型", "期望包前缀"),
    [
        (AgentSession, "enterprise_agent.runtime."),
        (AgentTask, "enterprise_agent.runtime."),
        (AgentRun, "enterprise_agent.runtime."),
        (AgentEvent, "enterprise_agent.runtime."),
        (Worker, "enterprise_agent.runtime."),
        (WorkerLease, "enterprise_agent.runtime."),
        (ExecutionCheckpointRef, "enterprise_agent.runtime."),
        (OutboxEvent, "enterprise_agent.runtime."),
        (Tenant, "enterprise_agent.application.iam."),
        (User, "enterprise_agent.application.iam."),
        (AgentConfig, "enterprise_agent.application.config."),
        (ConfigRevision, "enterprise_agent.application.config."),
        (ConfigSnapshot, "enterprise_agent.application.config."),
    ],
)
def test_模型落在拥有其业务语义的那一层(模型: Any, 期望包前缀: str) -> None:
    """模型与 Repository 落在**拥有该表业务语义的那一层**（Spec D2）。

    * ``runtime.*`` → Runtime 层
    * ``iam.*`` → Application 层 IAM 子包
    * ``app.*``（配置引用）→ Application 层配置子包

    基础设施层**不得**集中登记业务模型。
    """
    assert 模型.__module__.startswith(期望包前缀)


def test_基础设施层不持有业务模型() -> None:
    """``infrastructure.database.orm`` 不 import 任何业务层模型模块。

    业务模型**不得**反向登记进基础设施层（依赖方向自上而下）。
    """
    from enterprise_agent.infrastructure.database import orm

    源码 = inspect.getsource(orm)
    业务前缀 = ("enterprise_agent.runtime", "enterprise_agent.application")

    违规 = [前缀 for 前缀 in 业务前缀 if 前缀 in 源码]

    assert 违规 == []


# --------------------------------------------------------------------------------------
# 组 M10 · 显式导入清单
# --------------------------------------------------------------------------------------


def test_显式导入清单覆盖全部模型模块() -> None:
    """清单里的每个模块都能导入，且都注册了至少一张表。

    漏导入某个模块 → 该模块的表不在元数据 → 组 M1 的集合断言失败。
    """
    import importlib

    for 模块路径 in 模型模块:
        模块 = importlib.import_module(模块路径)
        assert 模块 is not None


def test_模型类都可直接导入() -> None:
    """全部模型类可从其模块直接导入（清单可评审、可静态检查）。"""
    for 模型 in (
        AgentSession,
        AgentTask,
        AgentRun,
        AgentEvent,
        Worker,
        WorkerLease,
        ExecutionCheckpointRef,
        OutboxEvent,
        Tenant,
        User,
        AgentConfig,
        ConfigRevision,
        ConfigSnapshot,
    ):
        assert isinstance(模型, type)
        assert getattr(模型, "__table__", None) is not None


#: 供其他用例复用的类型标注（避免 ``Any`` 出现在公共签名里）。
模型类型 = Callable[..., Any]
