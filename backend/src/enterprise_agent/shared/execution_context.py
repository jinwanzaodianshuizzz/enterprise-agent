"""执行上下文契约（``ExecutionContext``）。

（Phase 1.0 · EA-1000-T04 · 规格 §9.1~§9.5 · ADR-0026 D2）

**定位**：一次 Agent 执行的**可信身份**与**请求关联信息**的跨层数据契约。

* 被 **Application 层写**（服务层从身份提供方取身份后组装）；
* 被 **Harness 层读**（图节点通过 LangGraph 的运行时上下文通道读取）；
* 将来被 **Runtime 层写**（Phase 2 填充 ``session_id`` / ``task_id`` / ``run_id``）。

**为什么放在 ``shared/``**：它与既有的 :mod:`enterprise_agent.shared.request_context`
属于同一类件 —— **跨层数据契约、不依赖任何具体层**。靠 ``shared/`` 位于
所有层**之下**才成立（架构守卫规则六）。它**不是 Protocol**，因此不违反
``CLAUDE.md`` §5.9「``shared/`` 不作为所有 Protocol 的默认存放位置」。

**唯一的行为**：丢弃三个「本阶段无来源」的 ID 时记一条 **warning**
（见下方「三个恒 ``None`` 的字段」）。这是**唯一一处**跨层可见的信号 ——
刻意放在**丢弃发生的那一处**：Phase 2 起由 Runtime 填充这些 ID，届时若仍在
丢弃，**无论调用方是谁**都能在这里看到。

**不可变**：``frozen=True`` 的数据类。身份一旦组装就不该在执行途中被改写 ——
可变上下文等于「谁在什么时候改的」无从追溯（``CLAUDE.md`` §4 红线 6）。

**不承载 ORM 对象 / 数据库 Session / 完整用户实体**（``CLAUDE.md`` §5.9）：
ID 一律用字符串表示，跨层不泄漏 ORM 类型。

**不承载配额、并发数、速率限制** —— 那些归 Runtime（``CLAUDE.md`` §5.9 明令
禁止放进 ``ExecutionContext``）。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

logger = logging.getLogger(__name__)

#: **空的不可变映射** —— ``conversation_metadata`` 的默认值。
#:
#: **不可变是刻意的**：metadata 由调用方透传而来，若引用可改写的 ``dict``，
#: 调用方就能在执行途中改掉它 —— 而那正是「上下文不可变」要防的事。
#: 共享单例（而非每次新建）避免每个实例都分配一次。
_EMPTY_METADATA: Mapping[str, Any] = MappingProxyType({})

#: **三个「本阶段恒为 ``None``」的运行时 ID 字段**。
#:
#: 规格 §9.2 / §18.3 #5：Phase 1.0 没有 Session / Task / Run 的持久化
#: 来源，这三个标识符**没有生产者**。保留字段是为了不与
#: ``CLAUDE.md`` §5.9 的已确认字段集冲突。
_RUNTIME_ID_FIELDS: tuple[str, str, str] = ("session_id", "task_id", "run_id")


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
    :param session_id: 会话标识。
        **本阶段恒为 ``None``** —— 见下方「三个恒 ``None`` 的字段」。
    :param task_id: 任务标识。**本阶段恒为 ``None``**。
    :param run_id: 执行尝试标识。**本阶段恒为 ``None``**。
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

    def __post_init__(self) -> None:
        """规整两个「不变式」—— 让契约**不依赖调用方的自觉**。

        1. **三个 ID 恒为 ``None``**（见下方说明）；
        2. **metadata 恒为不可变映射** —— 传入普通 ``dict`` 时复制并冻结，
           调用方事后改写原字典不会影响本上下文。
        """
        # **三个 ID 恒为 None**（规格 §9.2 / §18.3 #5）——
        # 本阶段没有 Session / Task / Run 的持久化来源，这三个标识符
        # **没有生产者**。保留字段是为了不与 ``CLAUDE.md`` §5.9 的
        # 已确认字段集冲突；恒为 ``None`` 是为了不让任何代码误以为
        # 「已经有 Session 了」。
        #
        # **规整（而非拒绝）**：静默拒绝会让调用方拿到一个「构造失败」
        # 的异常，却说不出「为什么」；规整为 ``None`` 则把不变式写在
        # **类型之外的唯一一处** —— 读代码的人不必逐处检查。
        #
        # **但丢弃必须可见**：调用方**主动传了**非 ``None`` 值却被
        # 静默丢弃，是「传了没生效」—— 与审计问题 #1（死参数）
        # **同一类缺陷**。因此这里**记一条 warning**：Phase 2 的实现者
        # 看到它就知道该类需要改造，而不是以为标识符已经带上去了。
        for name in _RUNTIME_ID_FIELDS:
            if getattr(self, name) is not None:
                logger.warning(
                    "ExecutionContext.%s 本阶段尚无持久化来源，已丢弃传入值", name
                )
                object.__setattr__(self, name, None)

        # **metadata 冻结为不可变映射** —— 防止调用方事后改写。
        if not isinstance(self.conversation_metadata, MappingProxyType):
            object.__setattr__(
                self,
                "conversation_metadata",
                MappingProxyType(dict(self.conversation_metadata)),
            )


__all__ = ["ExecutionContext"]
