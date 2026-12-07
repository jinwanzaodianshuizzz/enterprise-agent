"""配置快照仓储的单元测试（Phase 2.0e · EA-2E0-T01 · 规格 §9.4）。

**测什么** —— 两类断言：

1. **源码级只读断言**（验收项 **A10**）——
   ``application/config/`` 下**不存在任何写方法**、**不出现写操作调用**；
   这是 ADR-0041 D2「生产代码一行不写配置表」的**形状级**守护；
2. **选取规则的查询形状** —— 用「捕获语句」的假会话断言
   WHERE / JOIN / ORDER BY / LIMIT 的构成。

**真正的选取语义由真库承担** —— 见
``tests/integration/database/test_config_snapshot_repository.py``
（项目纪律：数据库行为不 mock）。
"""

from __future__ import annotations

import ast
import dataclasses
import uuid
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.application.config.repository import (
    ConfigSnapshotRecord,
    ConfigSnapshotRepository,
)

pytestmark = pytest.mark.unit

#: 配置子包的源码目录。
配置目录 = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "enterprise_agent"
    / "application"
    / "config"
)

#: **写方法**的名字前缀 —— 出现即违规（A10）。
#:
#: **按前缀匹配而不是子串匹配** —— 子串匹配会把读方法
#: ``find_published_for_tenant`` 里的 ``publish`` 误判成写方法。
写方法前缀 = (
    "create",
    "insert",
    "update",
    "delete",
    "publish",
    "upsert",
    "save",
    "remove",
    "drop",
    "add",
    "set_",
)

#: **写操作调用**的名字片段 —— 出现即违规（A10）。
写调用片段 = (
    "session.add",
    "session.delete",
    "session.merge",
    "session.execute(update",
    "session.execute(delete",
    "session.execute(insert",
    "session.commit",
    "session.flush",
    "session.bulk_save",
)


def _源码文件() -> list[Path]:
    """列出配置子包下的全部 Python 文件。"""
    return sorted(配置目录.rglob("*.py"))


# --------------------------------------------------------------------------------------
# A10：只读性（源码级）
# --------------------------------------------------------------------------------------


def test_配置子包无写方法() -> None:
    """配置子包下**不存在任何写方法**（验收项 A10）。

    **遍历模块成员断言** —— 只看方法名，不看实现；
    实现里出现一个 ``create_snapshot()`` 就会在这里变红。
    """
    违例: list[str] = []
    for 路径 in _源码文件():
        树 = ast.parse(路径.read_text(encoding="utf-8"))
        for 节点 in ast.walk(树):
            if isinstance(节点, (ast.FunctionDef, ast.AsyncFunctionDef)):
                名称 = 节点.name.lower()
                if 名称.startswith(写方法前缀):
                    违例.append(f"{路径.name}:{节点.name}")
    assert 违例 == [], f"配置子包出现了写方法：{违例}"


def test_配置子包无写操作调用() -> None:
    """配置子包下**不出现** ``session.add`` / ``session.execute(update`` 等写操作。"""
    违例: list[str] = []
    for 路径 in _源码文件():
        源码 = 路径.read_text(encoding="utf-8")
        for 片段 in 写调用片段:
            if 片段 in 源码:
                违例.append(f"{路径.name}: {片段}")
    assert 违例 == [], f"配置子包出现了写操作调用：{违例}"


def test_仓储只有一个公开读方法() -> None:
    """仓储类的**公开方法只有一个** —— ``find_published_for_tenant``。"""
    公开方法 = [
        名称
        for 名称 in dir(ConfigSnapshotRepository)
        if not 名称.startswith("_")
    ]
    assert 公开方法 == ["find_published_for_tenant"], f"公开方法集合变了：{公开方法}"


def test_仓储不继承通用基座() -> None:
    """仓储**刻意不继承** ``Repository`` 基座 —— 公开面必须最小。

    基座带来的通用方法会扩大公开面；本仓储的形状约束是
    「只有一个读方法」（验收项 A10）。
    """
    from enterprise_agent.infrastructure.database.repository import Repository

    assert not issubclass(ConfigSnapshotRepository, Repository)


# --------------------------------------------------------------------------------------
# 选取规则的查询形状
# --------------------------------------------------------------------------------------


class 假结果:
    """假的查询结果 —— 只提供 ``scalars().first()``。"""

    def __init__(self, 行: Any) -> None:
        self._行 = 行

    def scalars(self) -> 假结果:
        return self

    def first(self) -> Any:
        return self._行


class 假会话:
    """假的会话 —— **捕获**语句并返回预设结果。"""

    def __init__(self, 行: Any = None) -> None:
        self.行 = 行
        self.语句: Any = None

    async def execute(self, statement: Any) -> 假结果:
        """记录语句并返回预设结果。"""
        self.语句 = statement
        return 假结果(self.行)


def _编译(语句: Any) -> str:
    """把语句编译成可断言的 SQL 文本。"""
    return str(语句.compile(compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_查询按租户与发布态过滤并取最大版本() -> None:
    """选取规则 = 「本租户 + 已发布 + ``config_version`` 最大」。"""
    会话 = 假会话(行=None)
    仓储 = ConfigSnapshotRepository()

    结果 = await 仓储.find_published_for_tenant(cast(AsyncSession, 会话), uuid.uuid4())

    assert 结果 is None
    sql = _编译(会话.语句)
    assert "config_snapshot.tenant_id" in sql
    assert "config_snapshot.published_at IS NOT NULL" in sql
    assert "config_revision.status" in sql
    assert "agent_config.status" in sql
    assert "ORDER BY app.config_snapshot.config_version DESC" in sql
    assert "LIMIT" in sql


@pytest.mark.asyncio
async def test_无已发布快照返回None() -> None:
    """库里没有已发布快照 → 返回 ``None``。"""
    会话 = 假会话(行=None)
    仓储 = ConfigSnapshotRepository()

    assert await 仓储.find_published_for_tenant(cast(AsyncSession, 会话), uuid.uuid4()) is None


def test_值对象字段齐备() -> None:
    """领域值对象至少含 ``id`` / ``tenant_id`` / ``config_id`` / ``revision_id``
    / ``config_version`` / ``content_hash``。"""
    字段 = set(ConfigSnapshotRecord.__dataclass_fields__)
    assert 字段 == {
        "id",
        "tenant_id",
        "config_id",
        "revision_id",
        "config_version",
        "content_hash",
    }


def test_值对象是冻结的() -> None:
    """值对象是 **frozen dataclass** —— 值语义，不随会话状态变化。"""
    记录 = ConfigSnapshotRecord(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        config_id=uuid.uuid4(),
        revision_id=uuid.uuid4(),
        config_version=1,
        content_hash="a" * 64,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        记录.config_version = 2  # type: ignore[misc]
