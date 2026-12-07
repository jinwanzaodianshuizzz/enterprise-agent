"""执行事件**类型枚举**（Runtime Layer · 零依赖模块）。

（Phase 2.0c · 切片 C · EA-2C0-T02 / T03 · ADR-0042 D4）

**为什么单独一个模块** —— ``AgentEventType`` 是「事件类型」这一**领域概念**
的**唯一取值源**：

* 数据库层 ``runtime.agent_event_event_type_check`` 约束了 17 个合法取值；
* ORM 层 ``runtime/event/models.py::AgentEventType`` 与该约束一一对应；
* **Harness 层**（``generate`` 节点）发出的事件类型**也必须**取自同一份 ——
  否则枚举改名时，Harness 里的字面量会**静默**变成非法取值，
  事件被 Event Manager 在写库前挡掉（**模型调用事件就此消失**，
  而没有任何报错指向「字面量过期了」）。

**为什么不放在 ORM 模块里** —— ``runtime/event/models.py`` 同时导出
**ORM 映射**（依赖 SQLAlchemy）。Harness 若只为拿一个枚举就 import 它，
就把 SQLAlchemy 拖进了 Harness 层的依赖面。**纯枚举单独成模块**，
两侧都能零成本 import。

**依赖方向** —— 本模块**零** import（连 ``shared/`` 都不依赖），
可被任意层安全引用。
"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["AgentEventType"]


class AgentEventType(StrEnum):
    """事件类型（DDL：``agent_event_event_type_check``）。

    取值覆盖任务生命周期（创建/开始/完成/失败/取消）、
    模型调用、检索、工具调用、审批与消息流式增量。

    **成员顺序是契约** —— 一致性守卫逐字比对 DDL 的取值清单顺序，
    因此本枚举的声明顺序与 DDL 中的书写顺序必须一致。
    """

    TASK_CREATED = "TASK_CREATED"
    TASK_STARTED = "TASK_STARTED"
    TASK_COMPLETED = "TASK_COMPLETED"
    TASK_FAILED = "TASK_FAILED"
    TASK_CANCELLED = "TASK_CANCELLED"
    EXECUTION_PROGRESS = "EXECUTION_PROGRESS"
    LLM_STARTED = "LLM_STARTED"
    LLM_COMPLETED = "LLM_COMPLETED"
    RETRIEVAL_STARTED = "RETRIEVAL_STARTED"
    RETRIEVAL_COMPLETED = "RETRIEVAL_COMPLETED"
    TOOL_STARTED = "TOOL_STARTED"
    TOOL_COMPLETED = "TOOL_COMPLETED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    APPROVAL_COMPLETED = "APPROVAL_COMPLETED"
    MESSAGE_DELTA = "MESSAGE_DELTA"
    MESSAGE_COMPLETED = "MESSAGE_COMPLETED"
    ERROR = "ERROR"
