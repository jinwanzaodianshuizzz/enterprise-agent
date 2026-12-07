"""Runtime 层组件的**装配入口**（Application 层 · 两个进程共用）。

（Phase 2.0e · EA-2E0-T04 · 规格 §11.1）

**为什么从组合层挪到 Application 层** —— 装配入口原本住在
``apps/assembly.py``（组合层）。但 **API 进程也需要它** ——
Task 创建端点要拿到 ``SessionManager`` / ``TaskManager``；
而组合层在分层图上**高于** Application，接入层反向 import 组合层
会形成**向上的依赖**（``CLAUDE.md`` §3「依赖方向自上而下」）。

因此装配入口**下沉到 Application 层**，组合层 ``apps/assembly.py``
**转出**它 —— 对外表面（名字与签名）保持不变，既有调用方零改动。

**与** :mod:`enterprise_agent.application.agent_runtime` **同构** ——
那一份装配的是 **Agent 引擎**（Harness 侧），这一份装配的是
**Runtime 状态组件**（Session / Task / Run / Checkpoint）。

**Manager 不持有会话** —— 三个 Manager 一律**接收外部传入**的
``AsyncSession``（不开事务）。因此本产物是**无状态**的：
会话由调用方在每次调用时传入，装配层**不**替调用方决定事务边界。

**``CheckpointCoordinator`` 持有的是「会话作用域」而不是会话** ——
Ports 通道**不传数据库 Session**，Harness 手里也没有会话，
因此协调器自己取会话：用基础设施层的 ``transaction()`` / ``read_session()``
构造两个作用域注入进去，**事务边界由基础设施层决定**。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.runtime.checkpoint.coordinator import CheckpointCoordinator
from enterprise_agent.runtime.run.manager import RunManager
from enterprise_agent.runtime.session.manager import SessionManager
from enterprise_agent.runtime.task.manager import TaskManager

__all__ = ["RuntimeComponents", "assemble_runtime_components"]


@dataclass(frozen=True)
class RuntimeComponents:
    """Runtime 层组件的**装配产物**。

    **只有 Manager、没有会话** —— 三个 Manager 一律接收**外部传入**的
    ``AsyncSession``，自身不开事务。因此本产物是**无状态**的：
    会话由调用方在每次调用时传入。

    **``CheckpointCoordinator`` 例外** —— 它经 Ports 通道被 Harness 调用，
    而 Harness 手里没有会话，因此它持有的是**会话作用域**
    （作用域在**调用时**才产出会话），不是会话本身。

    :param session_manager: 会话编排器。
    :param task_manager: 任务编排器。
    :param run_manager: 执行尝试编排器。
    :param checkpoint_coordinator: Checkpoint 引用协调器。
    """

    session_manager: SessionManager
    task_manager: TaskManager
    run_manager: RunManager
    checkpoint_coordinator: CheckpointCoordinator


def assemble_runtime_components(
    session_factory: async_sessionmaker[AsyncSession],
) -> RuntimeComponents:
    """装配 Runtime 层的四个组件（Application 层入口）。

    **不建立连接** —— Manager 及其仓储都是**无状态**的；
    仓储默认自建，调用方也可注入自定义仓储以便替换实现。
    ``CheckpointCoordinator`` 注入的是**会话作用域**，作用域在**调用时**
    才产出会话 —— 装配本身不建连。

    :param session_factory: 会话工厂 —— 供 ``CheckpointCoordinator``
        构造读写两个会话作用域。
    :return: Runtime 组件的装配产物。
    """
    return RuntimeComponents(
        session_manager=SessionManager(),
        task_manager=TaskManager(),
        run_manager=RunManager(),
        checkpoint_coordinator=CheckpointCoordinator(
            write_scope=lambda: transaction(session_factory),
            read_scope=lambda: read_session(session_factory),
        ),
    )
