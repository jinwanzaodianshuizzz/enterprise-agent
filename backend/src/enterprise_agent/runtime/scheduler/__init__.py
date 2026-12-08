"""``runtime.scheduler`` —— 定时编排在 Runtime 层（Phase 2.0d · ADR-0044 D19）。

**这个包解决什么** —— 「**何时**触发」。

本切片兑现 ``runtime/ports/__init__.py`` 规划清单里的 ``scheduler`` 子包
（切片 A 明确「本切片不建这三个子包；docstring 的规划清单**不动**」）。

**它只编排，不判定** —— 判定在 ``runtime/recovery/scan.py``；
状态推进在 ``runtime/recovery/orchestration.py``。
本包**不改状态**。

**为什么 Scheduler 不直连 RabbitMQ** —— MQ 抖动不该停摆判定
（ADR-0044 D19）。恢复请求事件的投递由**投递器**负责，
而投递器可多实例（含 Maintenance Worker 内嵌的那个）。
"""

from enterprise_agent.runtime.scheduler.scheduler import (
    RecoveryScheduler,
    ScanRoundResult,
)

__all__ = ["RecoveryScheduler", "ScanRoundResult"]
