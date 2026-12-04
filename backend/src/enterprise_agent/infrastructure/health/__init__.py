"""健康检查契约与判定内核（Infrastructure Layer）。

（Phase 0.7-01 · EA-0701-T04）

**本包只放与 SDK 无关的契约与编排** —— 探测实现分散在各自的基础设施
子包（``infrastructure/database/health.py`` / ``infrastructure/redis/health.py``），
由装配层注入。理由见规格 §13.1「关键分层纪律」。
"""

from enterprise_agent.infrastructure.health.contracts import (
    DependencyProbe,
    ProbeReason,
    ProbeResult,
    ProbeStatus,
    classify_reason,
)
from enterprise_agent.infrastructure.health.execution import (
    execute_probe,
    skipped_result_if_unavailable,
)
from enterprise_agent.infrastructure.health.service import (
    CONFIGURATION_CHECK_NAME,
    KERNEL_FALLBACK_TIMEOUT_FACTOR,
    CheckItem,
    CheckKind,
    HealthReport,
    HealthService,
)

__all__ = [
    "CONFIGURATION_CHECK_NAME",
    "KERNEL_FALLBACK_TIMEOUT_FACTOR",
    "CheckItem",
    "CheckKind",
    "DependencyProbe",
    "HealthReport",
    "HealthService",
    "ProbeReason",
    "ProbeResult",
    "ProbeStatus",
    "classify_reason",
    "execute_probe",
    "skipped_result_if_unavailable",
]
