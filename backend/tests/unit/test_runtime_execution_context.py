"""运行时执行上下文契约的单元测试（Phase 2.0A · EA-2A0-T05）。

覆盖：字段集恰为四个、不可变性、类型注解与规格 §12.2 一致、
以及「不承载 ORM / Session / 凭据 / 配额」的静态断言。
"""

from __future__ import annotations

import dataclasses
from typing import get_type_hints

import pytest

from enterprise_agent.shared.runtime_execution_context import RuntimeExecutionContext

pytestmark = pytest.mark.unit


def _构造(**覆盖: object) -> RuntimeExecutionContext:
    """构造一个运行时执行上下文。"""
    基础: dict[str, object] = {
        "task_id": "task-1",
        "run_id": "run-1",
        "attempt": 1,
        "fencing_token": 7,
    }
    基础.update(覆盖)
    return RuntimeExecutionContext(**基础)  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# 字段集（规格 §12.2）
# --------------------------------------------------------------------------------------


def test_字段集恰为规格所列() -> None:
    """字段集**恰为四个** —— 多一个少一个都失败。

    多余字段 = 与 ``CLAUDE.md`` §5.9 已确认字段集冲突；缺失字段 =
    后续 Runtime 无法表达执行尝试与执行权。
    """
    assert {字段.name for 字段 in dataclasses.fields(RuntimeExecutionContext)} == {
        "task_id",
        "run_id",
        "attempt",
        "fencing_token",
    }


def test_字段顺序与规格一致() -> None:
    """字段顺序与规格 §12.2 的表格顺序一致（可读性契约）。"""
    assert [字段.name for 字段 in dataclasses.fields(RuntimeExecutionContext)] == [
        "task_id",
        "run_id",
        "attempt",
        "fencing_token",
    ]


def test_类型注解与规格一致() -> None:
    """ID 为 ``str``、次数与令牌为 ``int`` —— 与 ``ExecutionContext`` 同表达方式。"""
    提示 = get_type_hints(RuntimeExecutionContext)

    assert 提示["task_id"] is str
    assert 提示["run_id"] is str
    assert 提示["attempt"] is int
    assert 提示["fencing_token"] is int


def test_不承载身份字段() -> None:
    """身份属 ``ExecutionContext`` —— 本契约**不得**出现身份字段。"""
    字段名 = {字段.name for 字段 in dataclasses.fields(RuntimeExecutionContext)}

    for 禁止 in ("tenant_id", "user_id", "roles", "permissions"):
        assert 禁止 not in 字段名


def test_不承载ORM与会话与凭据类型() -> None:
    """静态断言：注解里**不出现** ORM 实体 / 数据库 Session / 凭据类型。"""
    提示 = get_type_hints(RuntimeExecutionContext)
    文本 = " ".join(str(值) for 值 in 提示.values())

    for 禁止 in ("ORM", "Session", "AsyncSession", "DeclarativeBase", "Credential"):
        assert 禁止 not in 文本, f"运行时执行上下文不得承载 {禁止} 类型"


def test_不承载配额与限流字段() -> None:
    """``CLAUDE.md`` §5.9 明令：配额 / 并发 / 速率限制**不得**放进本契约。"""
    字段名 = {字段.name for 字段 in dataclasses.fields(RuntimeExecutionContext)}

    for 禁止 in ("quota", "concurrency", "rate_limit", "max_concurrency"):
        assert not any(禁止 in 名 for 名 in 字段名)


# --------------------------------------------------------------------------------------
# 不可变性
# --------------------------------------------------------------------------------------


def test_实例不可变() -> None:
    """**frozen=True** —— 改字段抛 ``FrozenInstanceError``。"""
    上下文 = _构造()

    with pytest.raises(dataclasses.FrozenInstanceError):
        上下文.task_id = "task-2"  # type: ignore[misc]


def test_执行权令牌不可变() -> None:
    """``fencing_token`` 同样不可改 —— 换令牌必须由 Runtime 重新生成上下文。"""
    上下文 = _构造()

    with pytest.raises(dataclasses.FrozenInstanceError):
        上下文.fencing_token = 8  # type: ignore[misc]


# --------------------------------------------------------------------------------------
# 取值
# --------------------------------------------------------------------------------------


def test_字段取值原样保留() -> None:
    """四个字段的值原样保留 —— 本契约只承载，不加工。"""
    上下文 = _构造()

    assert 上下文.task_id == "task-1"
    assert 上下文.run_id == "run-1"
    assert 上下文.attempt == 1
    assert 上下文.fencing_token == 7


def test_四个字段均为必填() -> None:
    """四个字段**必填** —— 缺失即构造失败（不留「默认值填 0」的空位）。"""
    with pytest.raises(TypeError):
        RuntimeExecutionContext(task_id="task-1")  # type: ignore[call-arg]
