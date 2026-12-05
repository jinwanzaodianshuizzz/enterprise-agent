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

**消息与诊断分离** —— ``message`` 面向调用方，**不得**含数据库连接串、内部
路径或堆栈；诊断信息只走 ``details``（``EnterpriseAgentError`` 既有契约，
``details`` **只写日志、不返回给调用方**）。

**依赖方向** —— 本模块只依赖 ``shared/``，**零** ``harness`` import
（Runtime 不反向依赖 Harness，``CLAUDE.md`` §3 / §5.9）。
"""

from __future__ import annotations

from typing import Any, Literal

from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError

__all__ = ["CheckpointReferenceError", "InvalidStateTransitionError", "SessionLockedError"]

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


class CheckpointReferenceError(EnterpriseAgentError):
    """Checkpoint 引用登记被拒 —— 引用本身不合法或不指向本会话。

    **何时抛**（规格 §13.4 / §11.3.1）：

    * ``thread_id`` 与 ``agent_session.thread_id`` 不一致 —— 引用指向了
      另一个会话的 Checkpoint，恢复时会串；
    * ``run_id`` 不属于该 Task（或与其不同租户）—— 落库行的租户取自 Task，
      而 ``run_id`` 指向别的租户会让「租户归属钉死在数据本身」只钉了一半；
    * 入参标识符不是合法 UUID —— Ports 通道传的是字符串，转换失败要
      明确失败而不是落库一个坏引用。

    **诊断字段**：``reason`` —— 取值 ``"INVALID_IDENTIFIER"`` /
    ``"THREAD_MISMATCH"`` / ``"RUN_TASK_MISMATCH"``，供调用方分支判断；
    其余信息进 ``details``（**只写日志，不返回给调用方**）。

    **为什么 ``category`` 是 ``VALIDATION_ERROR``** —— 与同模块另两个异常
    同一口径（见模块 docstring）：细分语义由 ``code`` 与 ``reason`` 承载，
    不改共享的 9 值错误分类。
    """

    code = "CHECKPOINT_REFERENCE_INVALID"
    category = ErrorCategory.VALIDATION_ERROR

    def __init__(
        self,
        *,
        reason: str,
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
