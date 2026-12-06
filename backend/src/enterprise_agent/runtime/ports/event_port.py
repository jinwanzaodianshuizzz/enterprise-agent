"""AgentEvent 发布的跨层窄接口（``EventPort``）。

（Phase 2.0A · EA-2A0-T07 · 规格 §11 · 边界文档 §3.4 · ADR-0032）

**定位**：Harness 向 Runtime **发布执行事件**的唯一通道 —— 事件流水是
SSE 流式输出的数据来源。

* 被 **Harness 依赖**（Agent Engine 上报执行进度、模型调用、工具调用等）；
* 由 **Runtime 提供实现**（Event Manager 属 **切片 C**，ADR-0029 §D1）。

**本切片只定义协议，不实现**（规格 §11.2）：Event Manager 被 ADR-0029 划在
切片 C，提前实现会与切片 C 撞车；这里只留协议，切片 C 直接实现它。

**``publish`` 不暴露 ``seq`` 参数**（规格 §11.3）—— 序号分配权必须收在
实现方一处。既有 ``EventRepository.next_seq`` 是**读-改-写**语义，并发下靠
``(task_id, seq)`` 唯一约束兜底失败；若 ``seq`` 由调用方传入，两个调用方
各自算序号会直接撞唯一约束。``seq`` 是实现方的内部职责。

**为什么用 ports 层自己的 DTO**（规格 §11.4）：既有 Repository 返回的是
Runtime 内部的 ``EventRecord`` 值对象。Protocol 直接用 ``*Record`` 会把
Runtime 的内部形状钉死在 Harness 侧。

**不暴露 ORM 类型**：ID 一律用字符串表示 —— 跨层不泄漏 ORM 类型。

**``event_type`` 为什么仍是 ``str``** —— 取值域由**别处**保证，**不在 ports 里
复制一份枚举**：

- 数据库层 ``runtime.agent_event_event_type_check`` 约束了 17 个合法取值；
- ORM 层 ``runtime/event/models.py::AgentEventType`` 与该约束一一对应；
- ports 若再定义一份 17 值枚举，就有了**第二个真相源** —— 两份清单必然漂移
  （ADR-0031 D2 的「副本即删除」原则）。

**代价与处置** —— 调用方拿到 ``str`` 时没有编译期校验；非法取值会在**落库时**
被 CHECK 约束拒绝。Event Manager（切片 C）落地时，``publish`` 的实现方须以
``AgentEventType`` 校验入参，把错误挡在写库之前 —— 那是**切片 C** 的验收项，
不是本切片（只定义协议）的职责。

**边界纪律**（边界文档 §3.3）：本模块**零** ``harness`` import、
**不得** import Runtime 实现模块、**不依赖** ``shared/``。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

__all__ = ["EventInfo", "EventPort"]


@dataclass(frozen=True)
class EventInfo:
    """执行事件的跨层视图（**不可变**）。

    **字段集恰为规格 §11.4** —— 多一个字段就多一份「将来也许用得上」的负担，
    少一个字段就与已确认的架构决策冲突。

    :param id: 事件标识。
    :param task_id: 任务标识。
    :param run_id: 执行尝试标识（可为空 —— 事件可只挂在 Task 上）。
    :param seq: Task 内的事件序号 —— **由实现方分配**。
    :param event_type: 事件类型 —— 取值域由 ``agent_event_event_type_check``
        约束（见模块 docstring「``event_type`` 为什么仍是 ``str``」）。
    :param created_at: 创建时间。
    """

    id: str
    task_id: str
    run_id: str | None
    seq: int
    event_type: str
    created_at: datetime


class EventPort(Protocol):
    """执行事件发布的窄接口。

    **方法集恰为规格 §11.3** —— 不增不减。

    方法为 ``async``：实现体最终落到 PostgreSQL 仓储，调用链全程异步。
    """

    async def publish(
        self,
        task_id: str,
        event_type: str,
        payload: dict[str, Any] | None,
        run_id: str | None = None,
    ) -> EventInfo:
        """发布一条执行事件，返回发布后的事件视图。

        :param task_id: 任务标识。
        :param event_type: 事件类型。
        :param payload: 事件载荷（业务载荷，可为空）。
        :param run_id: 执行尝试标识（可为空）。
        """
        ...
