"""``runtime.recovery`` —— 故障恢复（Phase 2.0d · 切片 D · ADR-0044）。

**这个包解决什么** —— 有一个环节的进程死掉，链路就断在一个**没人回收**的地方。
本包负责把那些失联的 Task **找出来**并**推回可执行队列**。

**判定与执行分离**（ADR-0044 D4）：

* :mod:`~enterprise_agent.runtime.recovery.scan` —— **判定**（只读）：
  「谁现在没人管了？」不写状态、不发消息；
* :mod:`~enterprise_agent.runtime.recovery.orchestration` —— **执行**：
  标 ``LOST`` → 重排队 → 登记派发事件，**三件事同事务**。

**分层** —— 本包属 Runtime 层（状态语义是 Runtime 的职责）。
读 Checkpointer 实际状态**不在本包**（守卫规则十二：
``runtime/`` 不得 import ``langgraph``）⇒ 那是组合层
（``apps/maintenance_worker/``）的事。
"""

from enterprise_agent.runtime.recovery.scan import (
    RECOVERY_ROUTING_KEY,
    TASK_CREATED_ROUTING_KEY,
    RecoveryCandidate,
    RecoveryReason,
    RecoveryScanner,
)

__all__ = [
    "RECOVERY_ROUTING_KEY",
    "TASK_CREATED_ROUTING_KEY",
    "RecoveryCandidate",
    "RecoveryReason",
    "RecoveryScanner",
]
