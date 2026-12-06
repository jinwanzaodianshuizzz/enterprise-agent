"""Run 状态机的单元测试（Phase 2.0A · EA-2A0-T03 · 规格 §7.3）。

覆盖：迁移表与规格 §7.3 **逐条一致**（双向）、Run 四个终态出边为空、
``RunStatus × RunStatus`` 全部 **49 种**组合的参数化穷举、断言函数
成功时返回 ``None``，以及「零 sqlalchemy import、零 harness import」的
架构断言。

**为什么期望值要手抄规格而不是从迁移表导出**（裁决修正 26）——
若期望表由被测实现导出，那就是**同义反复**：测试永远绿，迁移表改错
一条边也测不出来。这里独立硬编码「规格抄本」（照规格 §7.3 表格逐条
手抄，**不 import 迁移表**），再与实现做**双向相等断言**。
"""

from __future__ import annotations

import ast
import itertools
from collections.abc import Callable
from pathlib import Path

import pytest

from enterprise_agent.runtime.errors import InvalidStateTransitionError
from enterprise_agent.runtime.run.models import RunStatus
from enterprise_agent.runtime.run.status_machine import (
    RUN_TRANSITIONS,
    assert_run_transition,
)

from .._support.imports import 收集导入

pytestmark = pytest.mark.unit

#: 状态机实现文件的路径 —— 用于静态断言「零数据库依赖」。
状态机模块路径 = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "enterprise_agent"
    / "runtime"
    / "run"
    / "status_machine.py"
)

#: **规格 §7.3 的抄本** —— 期望值的唯一真相源。
#:
#: 照规格表格**逐条手抄**（刻意与实现分开写，**不 import 迁移表**）：

#: - ``PENDING`` → 开始执行 / 未开跑即失败 / 未开跑即取消 / **领了 Task
#:   但未转 RUNNING 就失联**（``PENDING → LOST`` 这条边不可省）；
#: - ``RUNNING`` → 进入审批等待 / 执行终态 / 取消 / 失联；
#: - ``WAITING_APPROVAL`` → 审批返回后继续或终态 / 失联；
#: - ``SUCCEEDED`` / ``FAILED`` / ``CANCELLED`` / ``LOST`` → 终态，无出边。
规格抄本: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset(
        {
            RunStatus.RUNNING,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.LOST,
        }
    ),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.WAITING_APPROVAL,
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.LOST,
        }
    ),
    RunStatus.WAITING_APPROVAL: frozenset(
        {
            RunStatus.RUNNING,
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.LOST,
        }
    ),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
    RunStatus.LOST: frozenset(),
}

#: Run 的四个终态 —— 出边集合必须为空。
终态 = (
    RunStatus.SUCCEEDED,
    RunStatus.FAILED,
    RunStatus.CANCELLED,
    RunStatus.LOST,
)

#: 全部 49 种组合 —— 用于参数化穷举。
全部组合 = tuple(itertools.product(RunStatus, RunStatus))

#: 以 ``object`` 为返回类型调用断言函数 —— 用于**运行期**观察「返回 None」。
#:
#: mypy strict 把「使用一个 ``-> None`` 函数的返回值」判为
#: ``func-returns-value``；这里用返回 ``object`` 的可调用别名绕开该检查，
#: **不用** ``type: ignore``（那会掩盖真实类型问题）。
断言返回值为None: Callable[[RunStatus, RunStatus], object] = assert_run_transition


def test_迁移表与规格抄本逐条一致() -> None:
    """实现迁移表与规格抄本**双向相等**。

    双向：既查「实现多了一条边 / 多了一个 from 键」，
    也查「实现少了一条边 / 少了一个 from 键」。
    """
    assert set(RUN_TRANSITIONS) == set(规格抄本), "from 键集合与规格不一致"

    for 起点, 允许 in 规格抄本.items():
        assert RUN_TRANSITIONS[起点] == 允许, (
            f"{起点} 的允许迁移与规格 §7.3 不一致："
            f"实现={sorted(RUN_TRANSITIONS[起点])} 规格={sorted(允许)}"
        )


def test_迁移表覆盖全部枚举值且值为不可变集合() -> None:
    """迁移表的 from 键覆盖 ``RunStatus`` 全部 7 个值，值一律为 ``frozenset``。"""
    assert set(RUN_TRANSITIONS) == set(RunStatus)
    assert len(RUN_TRANSITIONS) == 7

    for 起点, 允许 in RUN_TRANSITIONS.items():
        assert isinstance(允许, frozenset), f"{起点} 的允许集合必须是 frozenset"


@pytest.mark.parametrize("终态值", 终态)
def test_终态出边为空(终态值: RunStatus) -> None:
    """Run 四个终态的允许集合必须是**空集**，且该键不得省略。"""
    assert 终态值 in RUN_TRANSITIONS, f"{终态值} 是终态，键不得省略"
    assert RUN_TRANSITIONS[终态值] == frozenset()


def test_待运行到失联的迁移边不可省() -> None:
    """``PENDING → LOST`` 不可省 —— Worker 领了 Task 未转 RUNNING 就失联。"""
    assert RunStatus.LOST in RUN_TRANSITIONS[RunStatus.PENDING]


@pytest.mark.parametrize(("起点", "终点"), 全部组合)
def test_穷举全部组合(起点: RunStatus, 终点: RunStatus) -> None:
    """``RunStatus × RunStatus`` 全部 49 种组合逐一判定。"""
    合法 = 终点 in RUN_TRANSITIONS[起点]

    if 合法:
        assert 断言返回值为None(起点, 终点) is None
    else:
        with pytest.raises(InvalidStateTransitionError) as 异常信息:
            assert_run_transition(起点, 终点)

        异常 = 异常信息.value
        assert 异常.details["from_status"] == 起点.value
        assert 异常.details["to_status"] == 终点.value
        assert 异常.details["entity_type"] == "run"


def test_穷举覆盖全部49种组合() -> None:
    """组合总数恰为 7 × 7 = 49 —— 防止参数化列表被误删。"""
    assert len(全部组合) == 49


def test_断言函数成功时返回None() -> None:
    """断言函数**不返回布尔** —— 合法时返回 ``None``。"""
    assert 断言返回值为None(RunStatus.PENDING, RunStatus.RUNNING) is None


def test_非法迁移抛异常且不带布尔返回() -> None:
    """非法迁移抛 ``InvalidStateTransitionError``，异常诊断字段齐全。"""
    with pytest.raises(InvalidStateTransitionError) as 异常信息:
        assert_run_transition(RunStatus.LOST, RunStatus.RUNNING)

    异常 = 异常信息.value
    assert 异常.code == "INVALID_STATE_TRANSITION"
    assert 异常.details == {
        "from_status": "LOST",
        "to_status": "RUNNING",
        "entity_type": "run",
    }


def test_状态机模块零数据库依赖零harness依赖() -> None:
    """状态机是**纯逻辑模块** —— 零 sqlalchemy、零数据库驱动、零 harness。"""
    源码 = 状态机模块路径.read_text(encoding="utf-8")
    模块名 = {记录.模块名 for 记录 in 收集导入(源码)}

    assert not any(名称.startswith("sqlalchemy") for 名称 in 模块名)
    assert not any(名称.startswith("psycopg") for 名称 in 模块名)
    assert not any(名称.startswith("asyncpg") for 名称 in 模块名)
    assert not any(名称.startswith("enterprise_agent.harness") for 名称 in 模块名)


def test_状态机模块不持有AsyncSession() -> None:
    """状态机模块**不得**出现 ``AsyncSession`` —— 无 IO、无仓储依赖。"""
    源码 = 状态机模块路径.read_text(encoding="utf-8")
    树 = ast.parse(源码)

    出现 = [
        节点.id
        for 节点 in ast.walk(树)
        if isinstance(节点, ast.Name) and 节点.id == "AsyncSession"
    ]
    assert 出现 == []
