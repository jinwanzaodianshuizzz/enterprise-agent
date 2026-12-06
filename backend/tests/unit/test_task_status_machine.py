"""Task 状态机的单元测试（Phase 2.0A · EA-2A0-T03 · 规格 §7.2）。

覆盖：迁移表与规格 §7.2 **逐条一致**（双向）、Task 三个终态出边为空、
``TaskStatus × TaskStatus`` 全部 **64 种**组合的参数化穷举、断言函数
成功时返回 ``None``，以及「零 sqlalchemy import、零 harness import」的
架构断言。

**为什么期望值要手抄规格而不是从迁移表导出**（裁决修正 26）——
若期望表由被测实现导出，那就是**同义反复**：测试永远绿，迁移表改错
一条边也测不出来。这里独立硬编码「规格抄本」（照规格 §7.2 表格逐条
手抄，**不 import 迁移表**），再与实现做**双向相等断言** —— 既查
「实现多了一条边」，也查「实现少了一条边」。

代价是「两份真相」确实存在 —— 但正确方向是「规格抄本 vs 实现」，
而不是「实现 vs 实现」。
"""

from __future__ import annotations

import ast
import itertools
from collections.abc import Callable
from pathlib import Path

import pytest

from enterprise_agent.runtime.errors import InvalidStateTransitionError
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.status_machine import (
    TASK_TRANSITIONS,
    assert_task_transition,
)

from .._support.imports import 收集导入

pytestmark = pytest.mark.unit

#: 状态机实现文件的路径 —— 用于静态断言「零数据库依赖」。
状态机模块路径 = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "enterprise_agent"
    / "runtime"
    / "task"
    / "status_machine.py"
)

#: **规格 §7.2 的抄本** —— 期望值的唯一真相源。
#:
#: 照规格表格**逐条手抄**（刻意与实现分开写，**不 import 迁移表**）：

#: - ``QUEUED`` → 被 Worker 抢占 / 排队期间被取消 / 直接失败；
#: - ``RUNNING`` → 进入审批等待 / 执行终态 / 取消请求 / 转入重试；
#: - ``WAITING_APPROVAL`` → 审批通过后继续执行 / 审批期间终态 / 取消请求；
#: - ``RETRYING`` → 重新排队 / 重试放弃 / 重试期间取消；
#: - ``CANCEL_REQUESTED`` → 取消完成 / 取消到达时已执行完 / 取消前置失败；
#: - ``SUCCEEDED`` / ``FAILED`` / ``CANCELLED`` → 终态，无出边。
规格抄本: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.QUEUED: frozenset(
        {
            TaskStatus.RUNNING,
            TaskStatus.CANCEL_REQUESTED,
            TaskStatus.FAILED,
        }
    ),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.WAITING_APPROVAL,
            TaskStatus.SUCCEEDED,
            TaskStatus.FAILED,
            TaskStatus.CANCEL_REQUESTED,
            TaskStatus.RETRYING,
        }
    ),
    TaskStatus.WAITING_APPROVAL: frozenset(
        {
            TaskStatus.RUNNING,
            TaskStatus.SUCCEEDED,
            TaskStatus.FAILED,
            TaskStatus.CANCEL_REQUESTED,
        }
    ),
    TaskStatus.RETRYING: frozenset(
        {
            TaskStatus.QUEUED,
            TaskStatus.FAILED,
            TaskStatus.CANCEL_REQUESTED,
        }
    ),
    TaskStatus.CANCEL_REQUESTED: frozenset(
        {
            TaskStatus.CANCELLED,
            TaskStatus.SUCCEEDED,
            TaskStatus.FAILED,
        }
    ),
    TaskStatus.SUCCEEDED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}

#: Task 的三个终态 —— 出边集合必须为空。
终态 = (TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED)

#: 全部 64 种组合 —— 用于参数化穷举。
全部组合 = tuple(itertools.product(TaskStatus, TaskStatus))

#: 以 ``object`` 为返回类型调用断言函数 —— 用于**运行期**观察「返回 None」。
#:
#: mypy strict 把「使用一个 ``-> None`` 函数的返回值」判为
#: ``func-returns-value``；这里用返回 ``object`` 的可调用别名绕开该检查，
#: **不用** ``type: ignore``（那会掩盖真实类型问题）。
断言返回值为None: Callable[[TaskStatus, TaskStatus], object] = assert_task_transition


def test_迁移表与规格抄本逐条一致() -> None:
    """实现迁移表与规格抄本**双向相等**。

    双向：既查「实现多了一条边 / 多了一个 from 键」，
    也查「实现少了一条边 / 少了一个 from 键」。
    """
    assert set(TASK_TRANSITIONS) == set(规格抄本), "from 键集合与规格不一致"

    for 起点, 允许 in 规格抄本.items():
        assert TASK_TRANSITIONS[起点] == 允许, (
            f"{起点} 的允许迁移与规格 §7.2 不一致："
            f"实现={sorted(TASK_TRANSITIONS[起点])} 规格={sorted(允许)}"
        )


def test_迁移表覆盖全部枚举值且值为不可变集合() -> None:
    """迁移表的 from 键覆盖 ``TaskStatus`` 全部 8 个值，值一律为 ``frozenset``。"""
    assert set(TASK_TRANSITIONS) == set(TaskStatus)
    assert len(TASK_TRANSITIONS) == 8

    for 起点, 允许 in TASK_TRANSITIONS.items():
        assert isinstance(允许, frozenset), f"{起点} 的允许集合必须是 frozenset"


@pytest.mark.parametrize("终态值", 终态)
def test_终态出边为空(终态值: TaskStatus) -> None:
    """Task 三个终态的允许集合必须是**空集**，且该键不得省略。"""
    assert 终态值 in TASK_TRANSITIONS, f"{终态值} 是终态，键不得省略"
    assert TASK_TRANSITIONS[终态值] == frozenset()


@pytest.mark.parametrize(("起点", "终点"), 全部组合)
def test_穷举全部组合(起点: TaskStatus, 终点: TaskStatus) -> None:
    """``TaskStatus × TaskStatus`` 全部 64 种组合逐一判定。"""
    合法 = 终点 in TASK_TRANSITIONS[起点]

    if 合法:
        assert 断言返回值为None(起点, 终点) is None
    else:
        with pytest.raises(InvalidStateTransitionError) as 异常信息:
            assert_task_transition(起点, 终点)

        异常 = 异常信息.value
        assert 异常.details["from_status"] == 起点.value
        assert 异常.details["to_status"] == 终点.value
        assert 异常.details["entity_type"] == "task"


def test_穷举覆盖全部64种组合() -> None:
    """组合总数恰为 8 × 8 = 64 —— 防止参数化列表被误删。"""
    assert len(全部组合) == 64


def test_断言函数成功时返回None() -> None:
    """断言函数**不返回布尔** —— 合法时返回 ``None``。"""
    assert 断言返回值为None(TaskStatus.QUEUED, TaskStatus.RUNNING) is None


def test_非法迁移抛异常且不带布尔返回() -> None:
    """非法迁移抛 ``InvalidStateTransitionError``，异常诊断字段齐全。"""
    with pytest.raises(InvalidStateTransitionError) as 异常信息:
        assert_task_transition(TaskStatus.SUCCEEDED, TaskStatus.RUNNING)

    异常 = 异常信息.value
    assert 异常.code == "INVALID_STATE_TRANSITION"
    assert 异常.details == {
        "from_status": "SUCCEEDED",
        "to_status": "RUNNING",
        "entity_type": "task",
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
