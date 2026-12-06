"""运行时执行上下文契约（``RuntimeExecutionContext``）。

（Phase 2.0A · EA-2A0-T05 · 规格 §12 · CLAUDE.md §5.9 · ADR-0032）

**定位**：一次 Runtime 执行尝试的**运行时标识** —— 任务、执行尝试、
第几次尝试、当前执行权令牌。

* 被 **Runtime 层生成与校验**（``fencing_token`` 由 Runtime 产生，
  过期 Worker 不得继续写入 Runtime 状态）；
* 被 **Harness 层携带并传递** —— Harness **不管理** Lease 与 Heartbeat，
  只把令牌原样带下去，由 Runtime 的受控接口校验。

**与 ``ExecutionContext`` 的分工** —— 两者**不得混用**：

* :class:`~enterprise_agent.shared.execution_context.ExecutionContext`
  承载**可信身份**（``tenant_id`` / ``user_id`` / ``roles`` / ``permissions``），
  由服务端注入；
* 本契约只承载**运行时标识**，**不承载身份**。

**为什么放在 ``shared/``**：``shared/`` 位于所有层**之下**，而本契约
**Harness 与 Runtime 双方都要用** —— 是真正跨层通用的基础类型
（``CLAUDE.md`` §5.9）。它**不是 Protocol**，因此不违反「``shared/``
不作为所有 Protocol 的默认存放位置」。协议通道仍归 ``runtime/ports/``。

**不可变**：``frozen=True`` 的数据类，与 ``ExecutionContext`` 同规 ——
执行权令牌一旦生成就不该在执行途中被改写。

**不承载 ORM 对象 / 数据库 Session / 凭据**（``CLAUDE.md`` §5.9）：
ID 一律用字符串表示，跨层不泄漏 ORM 类型。

**不承载配额、并发数、速率限制** —— 那些归 Runtime，``CLAUDE.md`` §5.9
明令禁止放进本契约。

**本切片只定义类型，不装配、不填充**（规格 §12.3）—— 四个字段在切片 A
全部没有生产者：``task_id`` / ``run_id`` 要等 Worker 执行时才有（切片 B），
``attempt`` / ``fencing_token`` 同理。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["RuntimeExecutionContext"]


@dataclass(frozen=True)
class RuntimeExecutionContext:
    """一次执行尝试的运行时标识（**不可变**）。

    **字段集恰为规格 §12.2** —— 多一个字段就多一份「将来也许用得上」的
    负担，少一个字段就与 ``CLAUDE.md`` §5.9 的已确认决策冲突。

    :param task_id: 任务标识。
    :param run_id: 执行尝试标识。
    :param attempt: 第几次尝试（**从 1 起**）。
    :param fencing_token: 当前执行权令牌 —— Runtime 生成与校验，
        Harness 只携带传递。
    """

    task_id: str
    run_id: str
    attempt: int
    fencing_token: int
