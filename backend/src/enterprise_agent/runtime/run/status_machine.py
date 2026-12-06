"""Run 状态机 —— 合法迁移表与迁移断言（Phase 2.0A · EA-2A0-T03 · 规格 §7.3）。

**为什么需要它** —— 既有的 ``RunRepository.update_status`` 是**行级条件更新**
（``WHERE status = from_status`` + 受影响行数判定），它防的是**并发覆盖**，
**不防非法迁移**。本模块是该域合法性的**唯一收口点**。

**纯逻辑模块** —— 零 IO：不 import sqlalchemy、不持有 ``AsyncSession``、
不记日志、不返回布尔。

**``PENDING → LOST`` 这条边不可省** —— Worker 领到 Task、创建了 Run，
但还没把它推进到 ``RUNNING`` 就失联，这个窗口**必须有出路**；否则 Run
永远卡在 ``PENDING``，恢复扫描（切片 D）认不出它是「需要恢复」还是
「还在跑」。

**``LOST`` 是终态** —— 恢复走「Task ID 不变、``attempt`` 递增、另建新
Run」（基线 §9.1 / §9.6），**不回退**旧 Run 的状态。

**依赖方向** —— 本模块只依赖同域的 ``models`` 与 ``runtime.errors``，
**零** ``harness`` import、零数据库驱动 import。
"""

from __future__ import annotations

from collections.abc import Mapping

from enterprise_agent.runtime.errors import InvalidStateTransitionError
from enterprise_agent.runtime.run.models import RunStatus

__all__ = ["RUN_TRANSITIONS", "assert_run_transition"]

#: Run 合法迁移表 —— ``from → 允许的 to`` 集合。
#:
#: **内容逐条对齐规格 §7.3**（不得增删任何一条边）；四个终态的允许集合为
#: **空集**，且该键**必须存在**。
RUN_TRANSITIONS: Mapping[RunStatus, frozenset[RunStatus]] = {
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


def assert_run_transition(from_status: RunStatus, to_status: RunStatus) -> None:
    """断言一次 Run 状态迁移合法 —— 非法则抛 ``InvalidStateTransitionError``。

    **只抛异常** —— 不返回布尔、不记日志、不碰数据库。

    :param from_status: 迁移发起时的状态。
    :param to_status: 期望迁移到的目标状态。
    :raises InvalidStateTransitionError: 目标状态不在当前状态的允许迁移集合内。
    """
    if to_status not in RUN_TRANSITIONS[from_status]:
        raise InvalidStateTransitionError(
            from_status=from_status.value,
            to_status=to_status.value,
            entity_type="run",
        )
