"""Maintenance Worker 的恢复请求处理（**行为级**）集成测试。

（Phase 2.0d · 切片 D · EA-2D0-T09 · ADR-0044 D5 / D13）

覆盖**源码断言覆盖不到**的那一段 —— 从「收到一条恢复请求消息」到
「Task 被推回队列**且**缺失的 Checkpoint 引用被补登记」：

1. **恢复动作真的发生** —— 消息处理完，Task 回到 ``QUEUED``；
2. **Checkpoint 引用真的补登记**（验收 A15 的前半句）——
   引用表里出现 ``(thread_id, checkpoint_id)``；
3. **登记用的是「旧 Run」** —— 新 attempt 的 Run 此刻**还不存在**
   （它由 Agent Worker 消费派发事件时创建），而 ``register_reference``
   会校验 Run **存在且属于该 Task** ⇒ 传新 Run 必然失败；
4. **thread_id 来自会话** —— 与 Checkpointer 的线程对齐。

**为什么用真实的 ``CheckpointCoordinator``** —— 补登记要过的校验
（Run 存在、属于该 Task、thread 与会话一致）**全在协调器里**；
用假件会绕开这些校验，测出来的是「调用发生了」而不是「登记真的成功」。

真实 PostgreSQL，**不 mock** 协调器与状态机。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from apps.maintenance_worker.consumer import RecoveryRequestHandler
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import enterprise_agent.application.orm_registry  # noqa: F401 —— 登记全部业务表
from enterprise_agent.infrastructure.database.checkpointer import CheckpointPointer
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.runtime.checkpoint.coordinator import CheckpointCoordinator
from enterprise_agent.runtime.messaging.contracts import TaskRecoveryRequestedMessage
from enterprise_agent.runtime.outbox.repository import OutboxRepository
from enterprise_agent.runtime.ports.messaging_port import ReceivedMessage
from enterprise_agent.runtime.recovery.orchestration import RecoveryOrchestrator
from enterprise_agent.runtime.run.models import AgentRun, RunStatus
from enterprise_agent.runtime.run.repository import RunRepository
from enterprise_agent.runtime.session.repository import SessionRepository
from enterprise_agent.runtime.task.models import AgentTask, TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository

from .repo_helpers import (
    seed_config_snapshot,
    seed_run,
    seed_session,
    seed_task,
    seed_tenant,
    seed_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 假 Checkpointer 读出的 checkpoint 标识。
_CHECKPOINT_ID = "cp-repair-1"

#: 假 Checkpointer 读出的命名空间。
_CHECKPOINT_NS = "ns-repair"


class _假读取口:
    """假的 Checkpoint 读取口 —— 只回一个指针。

    **为什么可以假** —— Checkpointer 的**真实读写**由
    ``tests/integration/database/test_checkpointer.py`` 承担；
    本套件要验的是「**指针被拿去登记了**」，不是「Checkpointer 怎么存」。
    """

    def __init__(self, 指针: CheckpointPointer | None) -> None:
        self._指针 = 指针

    async def read_latest(self, thread_id: str) -> CheckpointPointer | None:
        return self._指针


async def _造场景(
    工厂: async_sessionmaker[AsyncSession],
) -> dict[str, uuid.UUID]:
    """造「Task 在跑、Run 在跑」的场景并**提交**。

    **必须提交** —— 处理器的会话作用域会**另开**事务，
    看不到未提交的行。
    """
    async with 工厂() as 会话:
        租户 = await seed_tenant(会话)
        用户 = await seed_user(会话, 租户)
        快照 = await seed_config_snapshot(会话, 租户)
        会话记录 = await seed_session(会话, 租户, user=用户)
        任务 = await seed_task(
            会话, 租户, user=用户, agent_session=会话记录, snapshot=快照
        )
        run = await seed_run(会话, 租户, task=任务, attempt=1)
        await 会话.commit()

        结果 = {
            "tenant_id": 租户.id,
            "session_id": 会话记录.id,
            "thread_id": 会话记录.thread_id,
            "task_id": 任务.id,
            "run_id": run.id,
        }

    async with 工厂() as 会话:
        await 会话.execute(
            update(AgentTask)
            .where(AgentTask.id == 结果["task_id"])
            .values(status=TaskStatus.RUNNING.value)
        )
        await 会话.execute(
            update(AgentRun)
            .where(AgentRun.id == 结果["run_id"])
            .values(status=RunStatus.RUNNING.value)
        )
        await 会话.commit()
    return 结果


def _处理器(
    工厂: async_sessionmaker[AsyncSession],
    *,
    指针: CheckpointPointer | None,
) -> RecoveryRequestHandler:
    """装配处理器（**真实的**协调器 + 仓储）。"""

    def write_scope() -> Any:
        return transaction(工厂)

    def read_scope() -> Any:
        return read_session(工厂)

    return RecoveryRequestHandler(
        tasks=TaskRepository(),
        orchestrator=RecoveryOrchestrator(
            task_repo=TaskRepository(),
            run_repo=RunRepository(),
            outbox=OutboxRepository(),
        ),
        write_scope=write_scope,
        checkpoint_reader=_假读取口(指针),
        checkpoint_coordinator=CheckpointCoordinator(
            write_scope=write_scope,
            read_scope=read_scope,
        ),
        sessions=SessionRepository(),
    )


def _消息(场景: dict[str, uuid.UUID]) -> ReceivedMessage:
    """造一条恢复请求消息。"""
    契约 = TaskRecoveryRequestedMessage(
        event_id=uuid.uuid4(),
        tenant_id=场景["tenant_id"],
        task_id=场景["task_id"],
        session_id=场景["session_id"],
        attempt=1,
    )
    return ReceivedMessage(
        body=契约.model_dump_json(),
        routing_key="task.recovery",
        delivery_tag=1,
        redelivered=False,
    )


@pytest.mark.asyncio
async def test_消息处理后任务回到队列(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """收到恢复请求 ⇒ Task 回到 ``QUEUED``、旧 Run 标 ``LOST``。"""
    场景 = await _造场景(standalone_session_factory)
    处理器 = _处理器(standalone_session_factory, 指针=None)

    await 处理器(_消息(场景))

    async with standalone_session_factory() as 会话:
        任务 = await TaskRepository().find_by_id(会话, 场景["task_id"])
        assert 任务 is not None
        assert 任务.status == TaskStatus.QUEUED.value

        run = await RunRepository().find_by_id(会话, 场景["run_id"])
        assert run is not None
        assert run.status == RunStatus.LOST.value


@pytest.mark.asyncio
async def test_补登记用旧Run且登记成功(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """缺失的 Checkpoint 引用被补登记，且登记的是**旧 Run**（验收 A15）。"""
    场景 = await _造场景(standalone_session_factory)
    指针 = CheckpointPointer(checkpoint_id=_CHECKPOINT_ID, checkpoint_ns=_CHECKPOINT_NS)
    处理器 = _处理器(standalone_session_factory, 指针=指针)

    await 处理器(_消息(场景))

    协调器 = CheckpointCoordinator(
        write_scope=lambda: transaction(standalone_session_factory),
        read_scope=lambda: read_session(standalone_session_factory),
    )

    # **引用真的登记上了** ——
    命中 = await 协调器.find_by_checkpoint(
        thread_id=str(场景["thread_id"]), checkpoint_id=_CHECKPOINT_ID
    )
    assert 命中 is not None, "Checkpoint 引用没被补登记"
    assert 命中.task_id == str(场景["task_id"])

    # **登记的是旧 Run** —— 新 attempt 的 Run 此刻还不存在。
    列表 = await 协调器.list_by_run(run_id=str(场景["run_id"]))
    assert [项.checkpoint_id for 项 in 列表] == [_CHECKPOINT_ID]


@pytest.mark.asyncio
async def test_无Checkpoint时不登记也不报错(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """该 thread **没有** checkpoint ⇒ **不登记**，但恢复动作**照做**。

    **为什么这一步不能抛** —— 补登记是**修复动作**，不是恢复动作本身；
    它的失败不该让整条恢复请求重投（重投会重复执行恢复动作）。
    """
    场景 = await _造场景(standalone_session_factory)
    处理器 = _处理器(standalone_session_factory, 指针=None)

    await 处理器(_消息(场景))

    async with standalone_session_factory() as 会话:
        任务 = await TaskRepository().find_by_id(会话, 场景["task_id"])
        assert 任务 is not None
        assert 任务.status == TaskStatus.QUEUED.value

    协调器 = CheckpointCoordinator(
        write_scope=lambda: transaction(standalone_session_factory),
        read_scope=lambda: read_session(standalone_session_factory),
    )
    列表 = await 协调器.list_by_run(run_id=str(场景["run_id"]))
    assert 列表 == [], "没有 checkpoint 时不该登记出引用行"
