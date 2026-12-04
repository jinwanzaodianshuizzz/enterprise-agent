"""执行上下文契约的单元测试（Phase 1.0 · EA-1000-T04）。

覆盖：不可变性、默认值、metadata 透传与冻结、三个恒 ``None`` 的 ID、
以及「不承载 ORM / Session 类型」的静态断言。
"""

from __future__ import annotations

import dataclasses
import types
from typing import get_type_hints

import pytest

from enterprise_agent.shared.execution_context import ExecutionContext

pytestmark = pytest.mark.unit


def _构造(**覆盖: object) -> ExecutionContext:
    """构造一个带默认身份的上下文。"""
    基础: dict[str, object] = {"tenant_id": "t-1", "user_id": "u-1"}
    基础.update(覆盖)
    return ExecutionContext(**基础)  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# 字段集（规格 §9.1）
# --------------------------------------------------------------------------------------


def test_字段集恰为规格所列() -> None:
    """字段集**逐一对应**规格 §9.1 —— 多一个少一个都失败。

    多余字段 = 「将来也许用得上」的空位；缺失字段 = 与已确认的
    ``CLAUDE.md`` §5.9 字段集冲突。
    """
    assert [字段.name for 字段 in dataclasses.fields(ExecutionContext)] == [
        "tenant_id",
        "user_id",
        "roles",
        "permissions",
        "request_id",
        "conversation_metadata",
        "session_id",
        "task_id",
        "run_id",
    ]


def test_角色与权限为元组() -> None:
    """角色 / 权限用**元组**承载 —— 不可变，不跨层泄漏可变容器。"""
    提示 = get_type_hints(ExecutionContext)

    assert 提示["roles"] == tuple[str, ...]
    assert 提示["permissions"] == tuple[str, ...]


def test_不承载ORM与会话类型() -> None:
    """静态断言：注解里**不出现** ORM 实体 / 数据库 Session 类型。

    ``CLAUDE.md`` §5.9 明令「不传递 ORM 对象、数据库 Session 或完整用户实体」。
    """
    提示 = get_type_hints(ExecutionContext)
    文本 = " ".join(str(值) for 值 in 提示.values())

    for 禁止 in ("ORM", "Session", "AsyncSession", "DeclarativeBase", "User"):
        assert 禁止 not in 文本, f"执行上下文不得承载 {禁止} 类型"


def test_不承载配额与限流字段() -> None:
    """``CLAUDE.md`` §5.9 明令：配额 / 并发 / 速率限制**不得**放进本契约。"""
    字段名 = {字段.name for 字段 in dataclasses.fields(ExecutionContext)}

    for 禁止 in ("quota", "concurrency", "rate_limit", "max_concurrency"):
        assert not any(禁止 in 名 for 名 in 字段名)


# --------------------------------------------------------------------------------------
# 不可变性（场景 #18）
# --------------------------------------------------------------------------------------


def test_实例不可变() -> None:
    """**场景 #18**：改字段抛异常。"""
    上下文 = _构造()

    with pytest.raises(dataclasses.FrozenInstanceError):
        上下文.tenant_id = "t-2"  # type: ignore[misc]


def test_角色元组不可变() -> None:
    """角色元组不可追加 —— 身份不会在执行途中被扩权。"""
    上下文 = _构造(roles=("admin",))

    with pytest.raises(AttributeError):
        上下文.roles += ("superuser",)  # type: ignore[misc]


# --------------------------------------------------------------------------------------
# 默认值
# --------------------------------------------------------------------------------------


def test_默认值() -> None:
    """默认值：metadata 空、三个 ID 为 ``None``、角色与权限为空元组。"""
    上下文 = _构造()

    assert 上下文.roles == ()
    assert 上下文.permissions == ()
    assert 上下文.request_id == ""
    assert 上下文.conversation_metadata == {}
    assert 上下文.session_id is None
    assert 上下文.task_id is None
    assert 上下文.run_id is None


def test_身份字段必填() -> None:
    """租户与用户标识**必填** —— 身份不由客户端提供，但必须存在。"""
    with pytest.raises(TypeError):
        ExecutionContext(user_id="u-1")  # type: ignore[call-arg]


# --------------------------------------------------------------------------------------
# metadata 透传与冻结
# --------------------------------------------------------------------------------------


def test_metadata内容原样保留() -> None:
    """metadata **只透传** —— 内容不被改写、不被消费语义。"""
    上下文 = _构造(conversation_metadata={"source": "cli-smoke-test", "n": 3})

    assert dict(上下文.conversation_metadata) == {"source": "cli-smoke-test", "n": 3}


def test_metadata默认不可变() -> None:
    """默认值为**空且不可变**。"""
    上下文 = _构造()

    with pytest.raises(TypeError):
        上下文.conversation_metadata["x"] = 1  # type: ignore[index]


def test_metadata传入普通字典后被冻结() -> None:
    """传入普通 ``dict`` → 复制并冻结 —— 调用方事后改写原字典不影响上下文。"""
    原始 = {"source": "cli"}
    上下文 = _构造(conversation_metadata=原始)

    原始["source"] = "被改写"

    assert dict(上下文.conversation_metadata) == {"source": "cli"}
    with pytest.raises(TypeError):
        上下文.conversation_metadata["source"] = "x"  # type: ignore[index]


# --------------------------------------------------------------------------------------
# 三个恒 None 的 ID（规格 §9.2）
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("字段名", ["session_id", "task_id", "run_id"])
def test_三个ID恒为None(字段名: str) -> None:
    """构造时传入非 ``None`` → **被规整为 ``None``**。

    行为是**确定的**（规整而非拒绝）—— 见 ``__post_init__`` 的说明。
    本阶段这三个标识符没有生产者，恒为 ``None`` 是刻意的留白。
    """
    上下文 = _构造(**{字段名: "x-1"})

    assert getattr(上下文, 字段名) is None


def test_三个ID的注释说明存在() -> None:
    """契约文档里必须写明「本阶段无持久化来源，恒为 None」（规格 §9.2）。

    审查时需要盯住「顺手用 ``request_id`` 顶替」这类越界（规格 §18.3 #5）。
    """
    文档 = ExecutionContext.__doc__ or ""

    assert "恒为" in 文档
    assert "session_id" in 文档
    assert "task_id" in 文档
    assert "run_id" in 文档


def test_默认值映射不可被调用方改写() -> None:
    """默认 metadata 是**共享的不可变单例** —— 改不动，也不必每次新建。"""
    上下文 = _构造()

    assert isinstance(上下文.conversation_metadata, types.MappingProxyType)


def test_丢弃非空运行时ID时记warning(caplog: pytest.LogCaptureFixture) -> None:
    """**审计问题 #10**：丢弃**可见** —— 传入非 ``None`` 值时记一条 warning。

    静默丢弃会让 Phase 2 的实现者以为标识符已经带上去了。
    """
    with caplog.at_level("WARNING", logger="enterprise_agent.shared.execution_context"):
        上下文 = ExecutionContext(
            tenant_id="t-1",
            user_id="u-1",
            session_id="s-1",
            task_id="task-1",
            run_id="run-1",
        )

    assert 上下文.session_id is None
    assert 上下文.task_id is None
    assert 上下文.run_id is None
    assert "session_id" in caplog.text
