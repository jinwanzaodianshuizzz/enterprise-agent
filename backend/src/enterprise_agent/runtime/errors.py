"""Runtime 层的领域异常。

（Phase 2.0A · EA-2A0-T02 · 规格 §9.5）

给「非法状态迁移」与「锁被他人持有」两件事各一个**稳定、可分支判断**的异常
类型 —— 调用方按 ``code`` 判断，**不解析错误消息文本**。

**为什么 ``category`` 都是 ``VALIDATION_ERROR``** —— ``CLAUDE.md`` §5.6 的
``ErrorCategory`` 是**统一错误分类**（9 个值，无 ``CONFLICT``）；**增枚举值
要改共享契约**，代价大于收益。细分语义由 ``code`` 承载
（``EnterpriseAgentError`` 的 docstring 明写「``code``：稳定的错误码 ——
供调用方做分支判断，不要依赖 ``message`` 文本」）。

**为什么放 ``runtime/`` 而不是 ``shared/``** —— ``ResourceNotFoundError``
进 ``shared/`` 的理由是它被 Runtime 与 Application 的 IAM 仓储**共同使用**；
状态迁移异常与锁异常**只有 Runtime 产生**，不跨层。

**跨层传播的领域异常不在本模块** —— 走 Runtime Ports 通道的失败契约
（如 Checkpoint 引用登记被拒）定义在**该通道自己的模块**
（``runtime/ports/checkpoint_port.py``）：它会**穿过 Ports 边界**向上传播，
Harness 必须能 import 到它并按类型分支，而本模块是 Runtime **实现模块**，
Harness import 它即违反边界文档 §3.3（ADR-0033 D2）。

**消息与诊断分离** —— ``message`` 面向调用方，**不得**含数据库连接串、内部
路径或堆栈；诊断信息只走 ``details``（``EnterpriseAgentError`` 既有契约，
``details`` **只写日志、不返回给调用方**）。

**依赖方向** —— 本模块只依赖 ``shared/``，**零** ``harness`` import
（Runtime 不反向依赖 Harness，``CLAUDE.md`` §3 / §5.9）。
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError

__all__ = [
    "EventIdentifierError",
    "EventTypeError",
    "InvalidStateTransitionError",
    "SessionLockedError",
    "TaskIdempotencyConflictError",
    "TaskMessageContractMismatchError",
    "TaskNotFoundError",
]

#: 受状态机管辖的实体类型。
#:
#: Task 与 Run 各有独立的状态枚举（``runtime/task/models.py`` 与
#: ``runtime/run/models.py``），迁移表互不通用 —— 诊断时必须能区分
#: 是哪一个实体的迁移被拒。
#:
#: **模块私有**：规格 §9.5 只规定 ``entity_type`` 的**取值**（``"task"`` / ``"run"``），
#: 未定义这个别名类型 —— 它是本模块的内部表达方式，不进公开 API 表面。
_EntityType = Literal["task", "run"]


class InvalidStateTransitionError(EnterpriseAgentError):
    """状态迁移非法 —— 从当前状态到目标状态不在合法迁移表内。

    **何时抛**（规格 §9.5）：状态迁移非法；或条件更新受影响行数为 0
    （并发导致状态已被他人改变）。

    **诊断字段**：``from_status`` / ``to_status`` / ``entity_type``
    （``"task"`` / ``"run"``）—— 全部进 ``details``，供日志与排障使用。
    """

    code = "INVALID_STATE_TRANSITION"
    category = ErrorCategory.VALIDATION_ERROR

    def __init__(
        self,
        *,
        from_status: str,
        to_status: str,
        entity_type: _EntityType,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造非法状态迁移异常。

        :param from_status: 迁移发起时的状态值。
        :param to_status: 期望迁移到的目标状态值。
        :param entity_type: 实体类型 —— ``"task"`` 或 ``"run"``。
        :param message: 覆盖默认的面向调用方安全描述。
        :param details: 附加内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        merged_details: dict[str, Any] = dict(details or {})
        # 必填字段最后写入 —— 附加诊断信息不得覆盖它们。
        merged_details.update(
            {
                "from_status": from_status,
                "to_status": to_status,
                "entity_type": entity_type,
            }
        )
        super().__init__(
            message
            if message is not None
            else f"{entity_type} 状态迁移非法：{from_status} → {to_status}",
            details=merged_details,
        )


class TaskIdempotencyConflictError(EnterpriseAgentError):
    """Task 业务幂等键冲突 —— 幂等登记未能落到既有 Task 上。

    **两种情形**（``reason`` 区分）：

    * ``SESSION_MISMATCH``（ADR-0035 D4）—— 按 ``(tenant_id,
      idempotency_key)`` 命中**既有** Task，但既有 Task 的 ``session_id``
      与本次请求的 ``session_id`` **不同**；
    * ``REFERENCE_UNREADABLE``（ADR-0035 D3）—— 撞了**正是**那条唯一约束，
      却读不回既有行（并发方在冲突后回滚）。此时**不得**让裸
      ``IntegrityError`` 穿出 Runtime 层。

    **为什么第一种不是幂等命中** —— 幂等重放的语义是「**同一次**提交被重复
    送达」；同一个键横跨两个会话，要么是键的生成策略有问题（键里没带
    会话维度），要么是客户端状态串了。**静默放行**会让第二次提交的消息
    **落到第一个会话的 Task 里** —— 用户在自己的会话里看不到那条消息，
    比直接报错难查得多。

    **诊断字段**：``reason`` / ``idempotency_key`` —— 全部进 ``details``。
    """

    code = "TASK_IDEMPOTENCY_CONFLICT"
    category = ErrorCategory.VALIDATION_ERROR

    def __init__(
        self,
        *,
        reason: Literal["SESSION_MISMATCH", "REFERENCE_UNREADABLE"],
        idempotency_key: str,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造幂等键冲突异常。

        :param reason: 稳定的冲突原因（供分支判断）。
        :param idempotency_key: 冲突的业务幂等键。
        :param message: 覆盖默认的面向调用方安全描述。
        :param details: 附加内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        merged_details: dict[str, Any] = dict(details or {})
        # 必填字段最后写入 —— 附加诊断信息不得覆盖它们。
        merged_details.update(
            {
                "reason": reason,
                "idempotency_key": idempotency_key,
            }
        )
        super().__init__(
            message
            if message is not None
            else "Task 业务幂等键冲突",
            details=merged_details,
        )


class TaskMessageContractMismatchError(EnterpriseAgentError):
    """调用方传入的消息契约与本次调用上下文**不一致** —— 调用方 bug。

    **何时抛**（Phase 2.0b · EA-2B0-T11）：``create_task`` 收到显式的
    消息契约，但契约里的 ``tenant_id`` / ``session_id`` 与本次调用的
    入参**不是同一个**。

    **为什么必须报错而不是「以入参为准静默覆盖」** —— 静默覆盖会让调用方
    的错误**无声消失**：调用方以为自己发的是 A 会话的事件，实际发出去的是
    B 会话的。消息被 Worker 消费时才会暴露出「事件指向的会话不对」，
    而那时已经跨了进程、跨了队列，排查成本高一个量级。
    **失败要发生在写入之前** —— 报错发生在 Task 落库之前，事务干净。

    **``task_id`` 不在此列** —— Task 的 ID 是**入库后**才有的（UUIDv7
    由 ORM 的 ``default`` 在 flush 时生成），调用方**不可能**提前知道，
    因此契约里的 ``task_id`` 一律以实际建出的 Task 为准。

    **诊断字段**：``field``（不一致的字段名）/ ``given`` / ``expected``
    —— 全部进 ``details``。
    """

    code = "TASK_MESSAGE_CONTRACT_MISMATCH"
    category = ErrorCategory.VALIDATION_ERROR

    def __init__(
        self,
        *,
        field: Literal["tenant_id", "session_id"],
        given: str,
        expected: str,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造消息契约不一致异常。

        :param field: 不一致的字段名 —— ``"tenant_id"`` 或 ``"session_id"``。
        :param given: 调用方传入的值。
        :param expected: 本次调用期望的值。
        :param message: 覆盖默认的面向调用方安全描述。
        :param details: 附加内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        merged_details: dict[str, Any] = dict(details or {})
        # 必填字段最后写入 —— 附加诊断信息不得覆盖它们。
        merged_details.update(
            {
                "field": field,
                "given": given,
                "expected": expected,
            }
        )
        super().__init__(
            message
            if message is not None
            else "消息契约与本次调用上下文不一致",
            details=merged_details,
        )


class TaskNotFoundError(EnterpriseAgentError):
    """Task 不存在 —— 消息指向了一个**不存在的** Task。

    **何时抛**（Phase 2.0b · 切片 B · EA-2B0-T07）：Worker 消费到一条
    「Task 被创建了」的消息，但按 ``task_id`` **读不到**对应的 Task 行。

    **为什么必须是异常而不是「记条日志就完事」** —— 这类消息是**毒消息**：
    Task 不存在，再投一次也读不到。必须**明确失败**，让它进死信队列，
    而不是无声消失（无声消失 = 队列里少了一条消息，却没人知道为什么）。

    **分类是 ``RESOURCE_NOT_FOUND``** —— 语义上就是「要找的资源不存在」，
    与「校验不过」「内部故障」都不同。

    **诊断字段**：``task_id`` —— 进 ``details``。
    """

    code = "TASK_NOT_FOUND"
    category = ErrorCategory.RESOURCE_NOT_FOUND

    def __init__(
        self,
        *,
        task_id: uuid.UUID,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造 Task 不存在异常。

        :param task_id: 找不到的 Task 标识。
        :param message: 覆盖默认的面向调用方安全描述。
        :param details: 附加内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        merged_details: dict[str, Any] = dict(details or {})
        # 必填字段最后写入 —— 附加诊断信息不得覆盖它们。
        merged_details.update({"task_id": str(task_id)})
        super().__init__(
            message if message is not None else "Task 不存在",
            details=merged_details,
        )


class SessionLockedError(EnterpriseAgentError):
    """会话已被他人加锁且锁未过期 —— 抢占失败。

    **何时抛**（规格 §9.5）：同一 Session 的锁被他人持有且未过期，
    当前请求抢占失败。这对应基线 §9.2「同一 Session 同一时刻只允许一个
    活动 Run」的并发约束。

    **诊断字段**：``session_id`` / ``holder``（当前持有者标识，可空 ——
    锁存在但持有者不可知时仍能构造）—— 全部进 ``details``。
    """

    code = "SESSION_LOCKED"
    category = ErrorCategory.VALIDATION_ERROR

    def __init__(
        self,
        *,
        session_id: str,
        holder: str | None = None,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造会话被锁异常。

        :param session_id: 被锁的会话标识。
        :param holder: 当前持有者标识 —— 可空。
        :param message: 覆盖默认的面向调用方安全描述。
        :param details: 附加内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        merged_details: dict[str, Any] = dict(details or {})
        merged_details.update(
            {
                "session_id": session_id,
                "holder": holder,
            }
        )
        super().__init__(
            message if message is not None else "会话已被占用，存在未释放的运行锁",
            details=merged_details,
        )


class EventTypeError(EnterpriseAgentError):
    """事件类型不在合法取值域内 —— **挡在写库之前**。

    **何时抛**（Phase 2.0c · 切片 C · EA-2C0-T02）：``EventPort`` 的
    ``event_type`` 是 ``str``（取值域由别处保证，见 ports 层 docstring），
    实现方必须在**写库之前**用 ``AgentEventType`` 校验入参。

    **为什么不等数据库 CHECK 约束来挡** —— CHECK 约束会在**写库时**才报错，
    那时事务已经被判失败；「表里不留痕」是本切片的验收项（A2）。

    **分类是 ``VALIDATION_ERROR``** —— 调用方给了非法入参。

    **诊断字段**：``event_type`` —— 进 ``details``。
    """

    code = "INVALID_EVENT_TYPE"
    category = ErrorCategory.VALIDATION_ERROR

    def __init__(
        self,
        *,
        event_type: str,
        field: str = "event_type",
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造事件类型非法异常。

        :param event_type: 收到的非法取值。
        :param field: 出错的字段名 —— ``event_type`` 或标识符字段。
        :param message: 覆盖默认的面向调用方安全描述。
        :param details: 附加内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        merged_details: dict[str, Any] = dict(details or {})
        merged_details.update({"field": field, "value": str(event_type)})
        super().__init__(
            message if message is not None else "事件类型不在合法取值域内",
            details=merged_details,
        )


class EventIdentifierError(EnterpriseAgentError):
    """事件关联的标识符不是合法 UUID。

    **何时抛**（Phase 2.0c · 切片 C · EA-2C0-T02）：``publish`` 收到的
    ``task_id`` / ``run_id`` 不是合法 UUID —— 调用方 bug。

    **分类是 ``VALIDATION_ERROR``**。

    **诊断字段**：``field`` / ``value`` —— 进 ``details``。
    """

    code = "INVALID_EVENT_IDENTIFIER"
    category = ErrorCategory.VALIDATION_ERROR

    def __init__(
        self,
        *,
        field: str,
        value: str,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造标识符非法异常。

        :param field: 出错的字段名。
        :param value: 收到的非法取值。
        :param message: 覆盖默认的面向调用方安全描述。
        :param details: 附加内部诊断信息 —— **只写日志，不返回给调用方**。
        """
        merged_details: dict[str, Any] = dict(details or {})
        merged_details.update({"field": field, "value": str(value)})
        super().__init__(
            message if message is not None else "事件关联的标识符不是合法标识符",
            details=merged_details,
        )
