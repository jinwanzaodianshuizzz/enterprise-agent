"""执行上下文契约（``ExecutionContext``）。

（Phase 1.0 · EA-1000-T04 · 规格 §9.1~§9.5 · ADR-0026 D2）

**定位**：一次 Agent 执行的**可信身份**与**请求关联信息**的跨层数据契约。

* 被 **Application 层写**（服务层从身份提供方取身份后组装）；
* 被 **Harness 层读**（图节点通过 LangGraph 的运行时上下文通道读取）；
* 被 **Runtime 层写**（Phase 2.0b 起 Worker 按行反查后填充
  ``session_id`` / ``task_id`` / ``run_id``）。

**为什么放在 ``shared/``**：它与既有的 :mod:`enterprise_agent.shared.request_context`
属于同一类件 —— **跨层数据契约、不依赖任何具体层**。靠 ``shared/`` 位于
所有层**之下**才成立（架构守卫规则六）。它**不是 Protocol**，因此不违反
``CLAUDE.md`` §5.9「``shared/`` 不作为所有 Protocol 的默认存放位置」。

**唯一的行为**：把 ``conversation_metadata`` 规整成**不可变映射**。

**三个运行时 ID 已有生产者**（Phase 2.0b · EA-2B0-T07）—— Session / Task /
Run 的持久化来源在 Phase 2 落地，Worker 执行时**按行反查**后填入
（``session_id`` / ``task_id`` / ``run_id``）。Phase 1.0 期间这三个字段因
「没有来源」被丢弃并记 warning；那条纪律**随生产者的出现而失效** ——
继续丢弃会让 Worker 明明知道标识符却传不过去。

**``thread_id`` 同理**（Phase 2.0c · 切片 C · EA-2C0-T04）—— Checkpointer
接入后，图执行必须带上 ``configurable.thread_id``（LangGraph 的硬要求），
而它的来源是 ``runtime.agent_session.thread_id``（会话级、``UNIQUE NOT NULL``）。
它是**第四个运行时 ID**：同样「先有字段、后有生产者」——
字段集因此比 Phase 1.0 的规格 §9.1 **多一个**，属**显式提出的扩展**
（与上面三个字段同源同理由）。

**不可变**：``frozen=True`` 的数据类。身份一旦组装就不该在执行途中被改写 ——
可变上下文等于「谁在什么时候改的」无从追溯（``CLAUDE.md`` §4 红线 6）。

**不承载 ORM 对象 / 数据库 Session / 完整用户实体**（``CLAUDE.md`` §5.9）：
ID 一律用字符串表示，跨层不泄漏 ORM 类型。

**不承载配额、并发数、速率限制** —— 那些归 Runtime（``CLAUDE.md`` §5.9 明令
禁止放进 ``ExecutionContext``）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

#: **空的不可变映射** —— ``conversation_metadata`` 的默认值。
#:
#: **不可变是刻意的**：metadata 由调用方透传而来，若引用可改写的 ``dict``，
#: 调用方就能在执行途中改掉它 —— 而那正是「上下文不可变」要防的事。
#: 共享单例（而非每次新建）避免每个实例都分配一次。
_EMPTY_METADATA: Mapping[str, Any] = MappingProxyType({})


@dataclass(frozen=True)
class ExecutionContext:
    """一次执行的可信身份与请求关联信息（**不可变**）。

    **字段集恰为规格 §9.1** —— 多一个字段就多一份「将来也许用得上」的
    负担，少一个字段就与已确认的架构决策冲突（``CLAUDE.md`` §5.9）。

    :param tenant_id: 租户标识 —— **绝不由客户端提供**。
    :param user_id: 用户标识 —— **绝不由客户端提供**。
    :param roles: 角色集合（**事实**，不是授权结论）。
    :param permissions: 权限集合（**事实**，不是授权结论）。
    :param request_id: 请求追踪 ID —— 与日志、错误信封同源。
    :param conversation_metadata: 调用方自带的轻量上下文。
        **只透传、不消费语义**；默认空且**不可变**。
    :param session_id: 会话标识；无来源时为 ``None``。
    :param task_id: 任务标识；无来源时为 ``None``。
    :param run_id: 执行尝试标识；无来源时为 ``None``。
    :param thread_id: **Checkpointer 的线程标识**（会话级）；无来源时为 ``None``。
    """

    tenant_id: str
    user_id: str
    roles: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    request_id: str = ""
    conversation_metadata: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_METADATA)
    session_id: str | None = None
    task_id: str | None = None
    run_id: str | None = None
    thread_id: str | None = None

    def __post_init__(self) -> None:
        """规整「不变式」—— 让契约**不依赖调用方的自觉**。

        **metadata 恒为不可变映射** —— 传入普通 ``dict`` 时复制并冻结，
        调用方事后改写原字典不会影响本上下文。
        """
        # **metadata 冻结为不可变映射** —— 防止调用方事后改写。
        if not isinstance(self.conversation_metadata, MappingProxyType):
            object.__setattr__(
                self,
                "conversation_metadata",
                MappingProxyType(dict(self.conversation_metadata)),
            )


__all__ = ["ExecutionContext"]
