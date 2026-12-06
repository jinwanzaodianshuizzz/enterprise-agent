"""业务模型的**装配入口**（Phase 0.5C-01 · EA-05C01-T05）。

**为什么需要**：全部业务模型共享**同一份** ``MetaData``
（见 :mod:`enterprise_agent.infrastructure.database.orm`）。跨 Schema 外键用
**字符串形式**声明（``"iam.user.id"``）—— 模型模块之间**不产生 import**；
代价是**被引用的目标表必须已经登记在同一份元数据里**，否则 SQLAlchemy 在
flush 时抛 ``NoReferencedTableError``。

首批 13 张表 + 切片 A 增补的 ``runtime.session_lock``
+ Phase 2.0 前置增补的 ``runtime.execution_checkpoint_run_ref``
+ Phase 1.1 增补的 ``iam.role`` / ``iam.user_role``
+ Phase 1.2 增补的 ``runtime.agent_message``（共 **18 张**）构成一个
**闭合的外键引用集合**：

* ``runtime.*`` 表引用 ``iam.tenant`` / ``iam.user`` / ``app.config_*``；
* ``app.config_*`` 表引用 ``iam.tenant`` / ``iam.user``；
* ``iam.user`` 自引用 ``iam.user.created_by``。

因此「只导入要用的那一个模型模块」**不够** —— 必须把 18 张表**整体登记**。

**清单形态**：**显式 import 清单**（工单 #17 第 6 条的实施口径裁决）——
清单逐条写出、可评审；漏导入会因跨 Schema 外键字符串解析失败而**立刻失败**，
不会静默少登记一张表。**不采用** ``importlib`` 扫描式自动发现
（基础设施层不得感知业务模块，见 ADR-0023）。

**为什么放在 Application 层**：Application 层是业务表的**全集持有者**
（``iam.*`` / ``app.*`` 属本层，``runtime.*`` 属其下方的 Runtime 层）。
本模块向下引用 Runtime 层是**合规方向**（CLAUDE.md §3 依赖自上而下），
反之则不然。

**用法**：任何要 flush 业务表的使用方，在使用仓储**之前**导入本模块
（导入即登记）::

    import enterprise_agent.application.orm_registry  # noqa: F401

    # 之后 TaskRepository / UserRepository 等仓储即可正常使用。

本模块**不含任何业务逻辑**。
"""

from __future__ import annotations

# —— 显式导入清单（18 张表）——
from enterprise_agent.application.config.models import (
    AgentConfig,
    ConfigRevision,
    ConfigSnapshot,
)
from enterprise_agent.application.iam.models import (
    Role,
    Tenant,
    User,
    UserRole,
)
from enterprise_agent.runtime.checkpoint.models import (
    ExecutionCheckpointRef,
    ExecutionCheckpointRunRef,
)
from enterprise_agent.runtime.event.models import AgentEvent
from enterprise_agent.runtime.message.models import AgentMessage
from enterprise_agent.runtime.outbox.models import OutboxEvent
from enterprise_agent.runtime.run.models import AgentRun
from enterprise_agent.runtime.session.models import AgentSession, SessionLock
from enterprise_agent.runtime.task.models import AgentTask
from enterprise_agent.runtime.worker.models import Worker, WorkerLease

__all__ = [
    "AgentConfig",
    "AgentEvent",
    "AgentMessage",
    "AgentRun",
    "AgentSession",
    "AgentTask",
    "ConfigRevision",
    "ConfigSnapshot",
    "ExecutionCheckpointRef",
    "ExecutionCheckpointRunRef",
    "OutboxEvent",
    "Role",
    "SessionLock",
    "Tenant",
    "User",
    "UserRole",
    "Worker",
    "WorkerLease",
]
