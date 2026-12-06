"""Task 状态机 —— 合法迁移表与迁移断言（Phase 2.0A · EA-2A0-T03 · 规格 §7.2）。

**为什么需要它** —— 既有的 ``TaskRepository.update_status`` 是**行级条件更新**
（``WHERE status = from_status`` + 受影响行数判定），它防的是**并发覆盖**，
**不防非法迁移**：调用方把 ``from_status`` 填成 ``SUCCEEDED``、
``to_status`` 填成 ``RUNNING``，SQL 照样执行成功。状态合法性属 Runtime 的
职责（基线 §2.5），**不是每个调用方的自觉** —— 本模块是该职责的**唯一收口点**。

**纯逻辑模块** —— 零 IO：不 import sqlalchemy、不持有 ``AsyncSession``、
不记日志、不返回布尔。判定逻辑单一出口（只抛异常），便于单测穷举。

**终态不可回** —— ``SUCCEEDED`` / ``FAILED`` / ``CANCELLED`` 的允许集合是
**空集**（键**不得省略** —— 省略会让「缺失」与「无出边」不可区分）。
即便随后发现执行出错，也只能**另建 Task**，不能把终态改回去：恢复走
**Run 维度**（基线 §9.6 第 6 步「无法恢复时创建新的 Run」）。

**``RETRYING → QUEUED`` 的往返是允许的** —— ``QUEUED`` 是入口状态，不是终态。

**依赖方向** —— 本模块只依赖同域的 ``models`` 与 ``runtime.errors``，
**零** ``harness`` import、零数据库驱动 import。
"""

from __future__ import annotations

from collections.abc import Mapping

from enterprise_agent.runtime.errors import InvalidStateTransitionError
from enterprise_agent.runtime.task.models import TaskStatus

__all__ = ["TASK_TRANSITIONS", "assert_task_transition"]

#: Task 合法迁移表 —— ``from → 允许的 to`` 集合。
#:
#: **内容逐条对齐规格 §7.2**（不得增删任何一条边）；终态的允许集合为
#: **空集**，且该键**必须存在**。
TASK_TRANSITIONS: Mapping[TaskStatus, frozenset[TaskStatus]] = {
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


def assert_task_transition(from_status: TaskStatus, to_status: TaskStatus) -> None:
    """断言一次 Task 状态迁移合法 —— 非法则抛 ``InvalidStateTransitionError``。

    **只抛异常** —— 不返回布尔、不记日志、不碰数据库。

    :param from_status: 迁移发起时的状态。
    :param to_status: 期望迁移到的目标状态。
    :raises InvalidStateTransitionError: 目标状态不在当前状态的允许迁移集合内。
    """
    if to_status not in TASK_TRANSITIONS[from_status]:
        raise InvalidStateTransitionError(
            from_status=from_status.value,
            to_status=to_status.value,
            entity_type="task",
        )
