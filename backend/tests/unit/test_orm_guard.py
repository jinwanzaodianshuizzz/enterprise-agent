"""ORM 一致性守卫的归一化规则单元测试（Phase 0.5C-01 · EA-05C01-T04 · Issue #20）。

**为什么归一化函数要单独测**：守卫的正确性不能由守卫自己证明 ——
归一化函数若是错的，守卫会「一致地报错」或「一致地放过」，
两种失灵都不可见。因此归一化规则在这里用**固定的期望值**独立锁定。
"""

from __future__ import annotations

import pytest
from sqlalchemy import BigInteger, Boolean, DateTime, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from ..integration.database.orm_guard import (
    extract_check_values,
    normalize_default,
    normalize_orm_type,
    normalize_pg_type,
)

pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------------------
# 类型归一化
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pg_text", "期望"),
    [
        ("uuid", "uuid"),
        ("character varying(64)", "varchar(64)"),
        ("character varying", "varchar"),
        ("timestamp with time zone", "timestamptz"),
        ("timestamp without time zone", "timestamp"),
        ("jsonb", "jsonb"),
        ("text", "text"),
        ("integer", "integer"),
        ("bigint", "bigint"),
        ("boolean", "boolean"),
        ("numeric", "numeric"),
    ],
)
def test_PG类型归一化(pg_text: str, 期望: str) -> None:
    """PostgreSQL 侧类型文本归一化。"""
    assert normalize_pg_type(pg_text) == 期望


@pytest.mark.parametrize(
    ("orm_type", "期望"),
    [
        (UUID(), "uuid"),
        (String(64), "varchar(64)"),
        (String(), "varchar"),
        (DateTime(timezone=True), "timestamptz"),
        (DateTime(), "timestamp"),
        (JSONB(), "jsonb"),
        (Text(), "text"),
        (Integer(), "integer"),
        (BigInteger(), "bigint"),
        (Boolean(), "boolean"),
        (Numeric(), "numeric"),
    ],
)
def test_ORM类型归一化(orm_type: object, 期望: str) -> None:
    """ORM 侧列类型归一化。

    **注意** ``Text`` 与 ``BigInteger`` 分别是 ``String`` / ``Integer``
    的子类 —— 归一化必须先判子类，否则会被判成父类。
    """
    assert normalize_orm_type(orm_type) == 期望


@pytest.mark.parametrize(
    ("orm_type", "pg_text"),
    [
        (UUID(), "uuid"),
        (String(64), "character varying(64)"),
        (DateTime(timezone=True), "timestamp with time zone"),
        (JSONB(), "jsonb"),
        (Text(), "text"),
        (Integer(), "integer"),
        (BigInteger(), "bigint"),
        (Boolean(), "boolean"),
    ],
)
def test_两侧类型归一化后相等(orm_type: object, pg_text: str) -> None:
    """两侧归一化后必须得到同一标识 —— 这是类型比对能成立的前提。"""
    assert normalize_orm_type(orm_type) == normalize_pg_type(pg_text)


# --------------------------------------------------------------------------------------
# 默认值归一化
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("原值", "期望"),
    [
        (None, None),
        ("now()", "now()"),
        ("'QUEUED'::text", "'QUEUED'"),
        ("'QUEUED'", "'QUEUED'"),
        ("'ACTIVE'::text", "'ACTIVE'"),
        ("0", "0"),
        ("1", "1"),
        ("false", "false"),
    ],
)
def test_默认值归一化(原值: str | None, 期望: str | None) -> None:
    """默认值归一化只去掉尾部 ``::类型`` 标注。

    **引号必须保留** —— ``'ACTIVE'``（字符串字面量）与 ``ACTIVE``（标识符）
    语义完全不同。
    """
    assert normalize_default(原值) == 期望


def test_默认值归一化不去除引号() -> None:
    """回归：字符串字面量与标识符不得被混同。"""
    assert normalize_default("'ACTIVE'::text") != normalize_default("ACTIVE")


# --------------------------------------------------------------------------------------
# CHECK 取值域提取
# --------------------------------------------------------------------------------------


def test_提取ORM侧的IN形态() -> None:
    """ORM 侧声明的 ``列 IN (...)`` 形态。"""
    assert extract_check_values("status IN ('QUEUED', 'RUNNING')") == (
        "status",
        ("QUEUED", "RUNNING"),
    )


def test_提取PG侧的ANY形态() -> None:
    """PostgreSQL 反射出的 ``列 = ANY (ARRAY[...])`` 形态。"""
    assert extract_check_values(
        "CHECK ((status = ANY (ARRAY['QUEUED'::text, 'RUNNING'::text])))"
    ) == ("status", ("QUEUED", "RUNNING"))


def test_提取PG侧裸ANY形态() -> None:
    """不带 ``CHECK (...)`` 外壳的 ANY 形态也要能提取。"""
    assert extract_check_values("status = ANY (ARRAY['A'::text])") == ("status", ("A",))


def test_提取两侧形态得到同值() -> None:
    """同一约束在两侧的形态不同，取值域必须相同。"""
    orm侧 = extract_check_values("status IN ('QUEUED', 'RUNNING')")
    pg侧 = extract_check_values(
        "CHECK ((status = ANY (ARRAY['QUEUED'::text, 'RUNNING'::text])))"
    )
    assert orm侧[0] == pg侧[0]
    assert set(orm侧[1]) == set(pg侧[1])


def test_无法解析时返回空() -> None:
    """非枚举型 CHECK（形如 ``num_nonnulls(...) = 1``）无法提取取值域。"""
    列名, 取值 = extract_check_values("CHECK ((num_nonnulls(user_id, role_id) = 1))")
    assert 列名 == ""
    assert 取值 == ()
