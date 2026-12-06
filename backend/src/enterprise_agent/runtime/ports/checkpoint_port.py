"""Checkpoint 引用维护与查询的跨层窄接口（``CheckpointRefPort``）。

（Phase 2.0A · EA-2A0-T07 · 规格 §11 · 边界文档 §3.4 · ADR-0032）

**定位**：Harness 向 Runtime **登记 Checkpoint 引用**并**查询引用**的唯一通道。

* 被 **Harness 依赖**（Agent Engine 在图执行后提交引用）；
* 由 **Runtime 提供实现**（``runtime.checkpoint.coordinator.CheckpointCoordinator``，
  属 EA-2A0-T08 —— 协议与实现分离，实现方反过来实现协议）。

**为什么用 ports 层自己的 DTO**（规格 §11.4）：既有 Repository 返回的是
Runtime 内部的 ``*Record`` 值对象（如 ``CheckpointRefRecord``）。若 Protocol
直接用 ``*Record``，Runtime 的内部形状就被钉死在 Harness 侧 —— Record 随仓储
实现演进时，Harness 会被迫跟着改。本模块另定义轻量 DTO，**Protocol 的签名
只用这些 DTO + 标量**。

**不用裸 dict 表达结构化返回值**：裸 dict 把字段名变成运行时才炸的字符串。
（本 DTO 的 ``metadata`` 字段本身**就是**业务载荷，属于例外。）

**不暴露 ORM 类型**：ID 一律用字符串表示（与 ``ExecutionContext`` /
``RuntimeExecutionContext`` 同规）—— 跨层不泄漏 ORM 类型。

**边界纪律**（边界文档 §3.3）：

* 本模块**零** ``harness`` import（无循环）；
* 本模块**不得** import Runtime 实现模块（``runtime.session`` / ``runtime.task``
  等）—— 协议与实现分离；
* 本模块**不依赖** ``shared/`` 的**数据契约** —— 跨层数据契约随协议通道
  一起放在 ``runtime/ports/`` 内，不落 ``shared/``（``CLAUDE.md`` §5.9）。
  （**例外**：本模块的**失败契约** —— :class:`CheckpointReferenceError` ——
  继承 ``shared/exceptions`` 的异常基类，因为它是**跨层传播**的领域异常，
  Harness 必须能按类型分支，见下。）

**失败契约随通道走** —— :class:`CheckpointReferenceError` 定义在**本模块**
而不是 ``runtime/errors.py``：它由 Ports 通道的实现体抛出、**穿过 Ports 边界
向上传播**，Harness 若要按 ``reason`` 分支就必须能 import 到它 ——
而 ``runtime/errors.py`` 是 Runtime **实现模块**，Harness import 它即违反
边界文档 §3.3「Harness 不得 import Runtime 实现模块」。
``runtime/errors.py`` 里那两类异常（状态迁移、锁冲突）只被 Worker
（Runtime 侧）消费、不跨层，留在那里。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError

__all__ = [
    "CheckpointRefInfo",
    "CheckpointRefPort",
    "CheckpointReferenceError",
    "CheckpointReferenceReason",
]

#: Checkpoint 引用被拒的**稳定原因** —— 供调用方分支判断。
#:
#: **枚举化而非裸字符串** —— 与 ``runtime/errors.py`` 里
#: ``InvalidStateTransitionError`` 的 ``entity_type`` 同一口径：
#: 跨层可分支字段必须取自**封闭集合**，否则拼错只有运行期才炸。
CheckpointReferenceReason = Literal[
    "INVALID_IDENTIFIER",
    "THREAD_MISMATCH",
    "RUN_TASK_MISMATCH",
    "DUPLICATE_REFERENCE",
]


@dataclass(frozen=True)
class CheckpointRefInfo:
    """Checkpoint 引用的跨层视图（**不可变**）。

    **字段集恰为规格 §11.4** —— 多一个字段就多一份「将来也许用得上」的负担，
    少一个字段就与已确认的架构决策冲突。

    **刻意不含任何 Graph State 字段** —— 引用表只记录引用与执行元数据，
    不重复保存 Graph State（``CLAUDE.md`` §5.3）。

    :param id: 引用记录标识。
    :param task_id: 任务标识。
    :param run_id: **本次登记关联到的**执行尝试标识（ADR-0036 D5）——
        引用行本身不再持有 ``run_id``。
    :param thread_id: 与 LangGraph Checkpointer 关联的线程标识。
    :param checkpoint_id: Checkpointer 侧的 checkpoint 标识。
    :param checkpoint_ns: Checkpointer 侧的命名空间（可为空）。
    :param metadata: **执行元数据**（不是状态快照）。
    """

    id: str
    task_id: str
    run_id: str
    thread_id: str
    checkpoint_id: str
    checkpoint_ns: str | None = None
    metadata: dict[str, Any] | None = None


class CheckpointRefPort(Protocol):
    """Checkpoint 引用维护与查询的窄接口。

    **方法集恰为规格 §11.3** —— 不增不减。

    方法为 ``async``：实现体最终落到 PostgreSQL 仓储，调用链全程异步。
    """

    async def register_reference(
        self,
        task_id: str,
        run_id: str,
        thread_id: str,
        checkpoint_id: str,
        checkpoint_ns: str | None,
        metadata: dict[str, Any] | None,
    ) -> CheckpointRefInfo:
        """登记一条 Run ↔ Checkpoint 引用，返回登记后的引用视图。

        **幂等** —— 同一 ``(thread_id, checkpoint_id)`` 重复登记**返回既有行**
        而不是报错（ADR-0033 D3 修订）。幂等键就是那条唯一约束，
        **不新增任何列**。

        **跨 Run 复用是允许的**（ADR-0036 D2）—— 引用行**不再持有**
        ``run_id``，「引用 ↔ Run」是**多对多**关系。因此用**另一个 Run**
        （同一个 Task）登记同一个 checkpoint id **不是冲突**，只是多一条
        关联行。这正是故障恢复的动作：新 Run 接着旧 Run 的进度继续。

        **仍然是冲突的** —— 同一个 ``(thread_id, checkpoint_id)`` 被登记到
        **另一个任务**（抛 ``DUPLICATE_REFERENCE``）：那不是重放，
        恢复流程按 Task 找引用时会拿到别的任务的进度。

        :param task_id: 任务标识。
        :param run_id: 执行尝试标识。
        :param thread_id: 与 LangGraph Checkpointer 关联的线程标识。
        :param checkpoint_id: Checkpointer 侧的 checkpoint 标识。
        :param checkpoint_ns: Checkpointer 侧的命名空间（可为空）。
        :param metadata: **执行元数据**（不是状态快照）。
        """
        ...

    async def list_by_run(self, run_id: str) -> Sequence[CheckpointRefInfo]:
        """列出某个 Run 的全部引用（按创建时间排序）。

        **实际可用的状态以 Checkpointer 为准**（``CLAUDE.md`` §5.3）。
        """
        ...

    async def find_by_checkpoint(
        self, thread_id: str, checkpoint_id: str
    ) -> CheckpointRefInfo | None:
        """按 ``(thread_id, checkpoint_id)`` 查找引用；不存在时返回 ``None``。"""
        ...


class CheckpointReferenceError(EnterpriseAgentError):
    """Checkpoint 引用登记被拒 —— 引用本身不合法或不指向本会话 / 本任务。

    **何时抛**：

    * ``thread_id`` 与 ``agent_session.thread_id`` 不一致 —— 引用指向了
      另一个会话的 Checkpoint，恢复时会串；
    * ``run_id`` 不属于该 Task（或与其不同租户）—— 落库行的租户取自 Task，
      ``run_id`` 却指向别的租户会让「租户归属钉死在数据本身」只钉了一半；
    * 同一 ``(thread_id, checkpoint_id)`` **已被登记到另一个任务** ——
      那不是幂等重放，而是**串了任务**：恢复流程按 Task 找引用时会拿到
      别的任务的进度
      （**普通的重复登记不抛这个异常**：登记是幂等的，重复调用返回既有行，
      见 :meth:`CheckpointRefPort.register_reference`）；
      —— 注意：**跨 Run 复用同一个 checkpoint id 不再是冲突**
      （ADR-0036 D2），引用与 Run 已解耦；
    * 入参标识符不是合法 UUID —— Ports 通道传的是字符串，转换失败要
      明确失败而不是落库一个坏引用。

    **诊断字段**：``reason`` —— 取值见 :data:`CheckpointReferenceReason`，
    供调用方分支判断；其余信息进 ``details``
    （**只写日志，不返回给调用方**）。

    **消息与诊断分离** —— ``message`` 面向调用方，**不得**含连接串、
    内部路径或堆栈（``CLAUDE.md`` §4 红线 14）。
    """

    code = "CHECKPOINT_REFERENCE_INVALID"
    category = ErrorCategory.VALIDATION_ERROR

    def __init__(
        self,
        *,
        reason: CheckpointReferenceReason,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造 Checkpoint 引用异常。

        :param reason: 稳定的拒绝原因（供分支判断）。
        :param message: 面向调用方的安全描述。
        :param details: 附加内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        merged_details: dict[str, Any] = dict(details or {})
        # 必填字段最后写入 —— 附加诊断信息不得覆盖它。
        merged_details.update({"reason": reason})
        super().__init__(message, details=merged_details)
