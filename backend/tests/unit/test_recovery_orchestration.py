"""恢复编排的单元测试（Phase 2.0d · 切片 D · EA-2D0-T05）。

覆盖**不依赖数据库**的那部分纪律：

1. **构造期护栏** —— 恢复上限非法 ⇒ **构造期**即拒绝；
2. **三件事同事务的纪律** —— 编排器**不调** ``begin`` / ``commit`` /
   ``rollback``（AST 断言）—— 事务边界由调用方划定，
   否则「同事务」这条保证就不成立；
3. **状态写入只经 Manager** —— 编排器**不直接**写 Task / Run 表
   （状态推进收口到域 Manager，ADR-0032 D1）；
4. **事件复用既有契约** —— 派发事件用 ``TASK_CREATED``，**不新增**事件类型。

**恢复动作的实际行为**（三件事同事务、幂等、上限、终态容忍）由
``tests/integration/database/test_recovery_orchestration.py`` 在
**真实 PostgreSQL** 上承担。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from enterprise_agent.runtime.recovery.orchestration import RecoveryOrchestrator

pytestmark = [pytest.mark.unit]

#: 被测模块的源码路径。
模块路径 = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "enterprise_agent"
    / "runtime"
    / "recovery"
    / "orchestration.py"
)


def _源码() -> str:
    """返回被测模块的源码。"""
    return 模块路径.read_text(encoding="utf-8")


# --------------------------------------------------------------------------------------
# 构造期护栏
# --------------------------------------------------------------------------------------


def test_恢复上限必须为正() -> None:
    """上限非法 ⇒ **构造期**即拒绝。"""
    with pytest.raises(ValueError):
        RecoveryOrchestrator(max_attempts=0)
    with pytest.raises(ValueError):
        RecoveryOrchestrator(max_attempts=-1)


# --------------------------------------------------------------------------------------
# 事务边界
# --------------------------------------------------------------------------------------


def test_实现体零事务控制调用() -> None:
    """编排器**不调** ``begin`` / ``commit`` / ``rollback``。

    **为什么** —— 「三件事同事务」这条保证，依赖**调用方**划定的事务边界；
    若编排器自己开事务，调用方就没法把三件事放进同一个事务，
    保证直接失效（与三个 Manager、投递器同一纪律）。
    """
    树 = ast.parse(_源码())
    禁止 = {"begin", "commit", "rollback"}
    违规: list[str] = []

    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Call):
            函数 = 节点.func
            名 = (
                函数.attr
                if isinstance(函数, ast.Attribute)
                else getattr(函数, "id", "")
            )
            if 名 in 禁止:
                违规.append(f"{名}()")

    assert 违规 == [], f"编排器里出现了事务控制调用：{违规}"


# --------------------------------------------------------------------------------------
# 状态写入收口
# --------------------------------------------------------------------------------------


def test_编排器不直接写Task与Run表() -> None:
    """状态推进**只经 Manager** —— 编排器不直接 UPDATE Task / Run 表。

    **状态机一旦散落**（Worker 直接写 status、恢复编排直接写 status），
    状态推进就有多个来源（ADR-0032 D2 关心的事）。
    """
    树 = ast.parse(_源码())
    违规: list[str] = []

    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Call):
            函数 = 节点.func
            名 = (
                函数.attr
                if isinstance(函数, ast.Attribute)
                else getattr(函数, "id", "")
            )
            if 名 in {"update", "insert", "delete"}:
                违规.append(名)

    assert 违规 == [], f"编排器直接写了数据库：{违规}"


# --------------------------------------------------------------------------------------
# 事件契约复用
# --------------------------------------------------------------------------------------


def test_派发事件复用既有事件类型() -> None:
    """派发事件用**既有的** ``TASK_CREATED`` —— **不新增**事件类型。

    新增一个「恢复执行」事件类型，会要求 Worker 侧为它开一条**不同的分支**
    （不同的 Run 建立方式、不同的状态推进顺序）。复用 ``TASK_CREATED``
    让恢复的执行路径与正常执行路径**完全同一条**。
    """
    文本 = _源码()

    assert "OutboxEventType.TASK_CREATED.value" in 文本
    assert "TASK_RECOVERY" not in 文本


def test_派发幂等键与原始派发区分() -> None:
    """幂等键 = ``retry:{task_id}:{attempt}`` —— 与原始的 ``str(task.id)`` 区分。"""
    文本 = _源码()

    assert 'f"retry:{task_id}:{attempt}"' in 文本
