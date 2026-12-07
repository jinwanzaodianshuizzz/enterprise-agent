"""Agent Worker 的**集成测试**（真实 RabbitMQ + 真实 PostgreSQL）。

（Phase 2.0b · 切片 B · EA-2B0-T07 · 规格 §15.2 A3 / A6）

覆盖两条验收：

* **A3** —— 投递器把 ``PENDING`` 事件投出去并标记 ``PUBLISHED``；
* **A6** —— 同一消息**重复消费** → 只创建**一条** Run，且只**执行一次**。

**真链路**：``create_task`` → 同事务登记 Outbox 事件 → 投递器发布到
RabbitMQ → Worker 消费 → 建 Run → 取执行权 → 执行 → 回写终态 → ACK。

**不接真实模型** —— 执行入口是**可注入的**（US-07）：本文件注入一个
记录调用的假执行器，把「消息 → 执行 → 状态」的编排与「模型推理」分开。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

import pytest
import pytest_asyncio
from apps.agent_worker.options import WorkerOptions
from apps.agent_worker.topology import declare_topology
from apps.assembly import assemble_worker_components
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQResource
from enterprise_agent.runtime.outbox.models import OutboxEvent
from enterprise_agent.runtime.run.models import AgentRun, RunStatus
from enterprise_agent.runtime.task.models import AgentTask, TaskStatus

from ..._support.worker_fakes import FakeExecutor
from ..database.repo_helpers import (
    seed_config_snapshot,
    seed_session,
    seed_tenant,
    seed_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.database, pytest.mark.contract]


async def _等待(条件: Callable[[], bool], *, 超时: float = 20.0) -> None:
    """轮询等待条件成立 —— 超时即**失败**（不静默挂死）。

    :param 条件: 判定条件。
    :param 超时: 超时秒数。
    :raises AssertionError: 超时仍未成立。
    """
    截止 = asyncio.get_running_loop().time() + 超时
    while asyncio.get_running_loop().time() < 截止:
        if 条件():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("等待条件超时")


async def _读终态(
    session_factory: async_sessionmaker[AsyncSession],
    task_id: uuid.UUID,
) -> tuple[str | None, str | None]:
    """读 Task 与 Run 的当前状态。

    :param session_factory: 会话工厂。
    :param task_id: Task 标识。
    :return: ``(run 状态, task 状态)``；Run 不存在时第一项为 ``None``。
    """
    async with session_factory() as session:
        run行 = (
            await session.execute(select(AgentRun).where(AgentRun.task_id == task_id))
        ).scalar_one_or_none()
        task行 = (
            await session.execute(select(AgentTask).where(AgentTask.id == task_id))
        ).scalar_one_or_none()
    return (
        None if run行 is None else run行.status,
        None if task行 is None else task行.status,
    )


async def _等待终态(
    session_factory: async_sessionmaker[AsyncSession],
    task_id: uuid.UUID,
    *,
    超时: float = 20.0,
) -> tuple[str | None, str | None]:
    """等到 Task 与 Run **都到终态**为止。

    **为什么等「状态」而不是等「执行被调用」** —— 执行被调用只说明
    Agent 跑起来了；状态回写发生在**执行之后**（规格 §9.2），
    拿「执行被调用」当完成信号会读到**中间态**（竞态）。

    :param session_factory: 会话工厂。
    :param task_id: Task 标识。
    :param 超时: 超时秒数。
    :return: ``(run 状态, task 状态)``。
    :raises AssertionError: 超时仍未到终态。
    """
    截止 = asyncio.get_running_loop().time() + 超时
    while asyncio.get_running_loop().time() < 截止:
        run状态, task状态 = await _读终态(session_factory, task_id)
        if run状态 == RunStatus.SUCCEEDED.value and task状态 == TaskStatus.SUCCEEDED.value:
            return run状态, task状态
        await asyncio.sleep(0.05)
    raise AssertionError("等待终态超时")


@pytest_asyncio.fixture
async def 任务上下文(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, uuid.UUID]:
    """造出满足 Task 外键前提的行（**已提交**）。"""
    async with standalone_session_factory() as session:
        tenant = await seed_tenant(session)
        user = await seed_user(session, tenant)
        snapshot = await seed_config_snapshot(session, tenant)
        agent_session = await seed_session(session, tenant, user=user)
        await session.commit()
        return {
            "tenant_id": tenant.id,
            "user_id": user.id,
            "session_id": agent_session.id,
            "config_snapshot_id": snapshot.id,
        }


@pytest.mark.asyncio
async def test_一条消息跑完一个Run并推进到终态(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Any,
    任务上下文: dict[str, uuid.UUID],
    清理拓扑: None,
    拓扑: Any,
) -> None:
    """``create_task`` → Outbox → 投递 → 消费 → 执行 → 终态。"""
    executor = FakeExecutor()
    options = WorkerOptions(instance_id="test-worker", max_concurrency=2)
    components = await assemble_worker_components(
        settings=worker_settings,
        session_factory=standalone_session_factory,
        rabbitmq=rabbitmq_resource,
        executor=executor,
        options=options,
    )
    await declare_topology(components.consume_channel, worker_settings)

    # **建 Task** —— 同事务登记 Outbox 事件（切片 B 第 3 轮已落地）。
    async with standalone_session_factory() as session:
        task = await components.runtime.task_manager.create_task(
            session,
            tenant_id=任务上下文["tenant_id"],
            session_id=任务上下文["session_id"],
            user_id=任务上下文["user_id"],
            input_payload={"query": "查询付款记录"},
            config_snapshot_id=任务上下文["config_snapshot_id"],
        )
        await session.commit()
        task_id = task.id

    stop = asyncio.Event()
    消费 = asyncio.create_task(components.consumer.run(stop=stop))
    try:
        # **投递** —— Outbox 事件进 RabbitMQ。
        结果 = await components.publisher.publish_batch()
        assert 结果.published == 1

        # **等状态到终态** —— 执行被调用 ≠ 状态已回写（竞态）。
        run状态, task状态 = await _等待终态(standalone_session_factory, task_id)
    finally:
        stop.set()
        await asyncio.gather(消费, return_exceptions=True)

    # **执行了一次** —— 且用的是 Task 行里的输入。
    assert len(executor.calls) == 1
    上下文, 查询 = executor.calls[0]
    assert 查询 == "查询付款记录"
    assert 上下文.tenant_id == str(任务上下文["tenant_id"])

    # **Run 与 Task 都到终态**。
    assert run状态 == RunStatus.SUCCEEDED.value
    assert task状态 == TaskStatus.SUCCEEDED.value

    # **消息被确认了** —— 队列里没有残留，**死信队列也是空的**
    # （进了死信 = 被拒绝了 = 处理失败）。
    assert await components.consume_channel.queue_message_count(拓扑.queue) == 0
    assert (
        await components.consume_channel.queue_message_count(拓扑.dead_letter_queue) == 0
    )


@pytest.mark.asyncio
async def test_重复投递只建一条Run且只执行一次(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Any,
    任务上下文: dict[str, uuid.UUID],
    清理拓扑: None,
) -> None:
    """同一条消息**投递两次** → 只建一条 Run、只执行一次（验收 A6）。"""
    executor = FakeExecutor()
    options = WorkerOptions(instance_id="test-worker", max_concurrency=2)
    components = await assemble_worker_components(
        settings=worker_settings,
        session_factory=standalone_session_factory,
        rabbitmq=rabbitmq_resource,
        executor=executor,
        options=options,
    )
    await declare_topology(components.consume_channel, worker_settings)

    async with standalone_session_factory() as session:
        task = await components.runtime.task_manager.create_task(
            session,
            tenant_id=任务上下文["tenant_id"],
            session_id=任务上下文["session_id"],
            user_id=任务上下文["user_id"],
            input_payload={"query": "查询付款记录"},
            config_snapshot_id=任务上下文["config_snapshot_id"],
        )
        await session.commit()
        task_id = task.id

    stop = asyncio.Event()
    消费 = asyncio.create_task(components.consumer.run(stop=stop))
    try:
        结果 = await components.publisher.publish_batch()
        assert 结果.published == 1

        # **把同一条消息再投一次** —— 模拟重复投递（Outbox 的「至少一次」
        # 语义：发成功但事务回滚 → 同一条消息被投递两次）。
        async with standalone_session_factory() as session:
            # **本用例只登记了一条事件** —— 取出来就是要重投的那一条。
            事件 = (await session.execute(select(OutboxEvent))).scalar_one()
            载荷 = 事件.payload
        assert isinstance(载荷, str)
        await components.publish_port.publish(
            "task.created", 载荷, message_type="TASK_CREATED"
        )

        # **等终态** —— 第一条消息处理完。
        await _等待终态(standalone_session_factory, task_id)
        # **多等一会儿** —— 让第二条消息也被消费掉。
        await asyncio.sleep(1.0)
    finally:
        stop.set()
        await asyncio.gather(消费, return_exceptions=True)

    # **只执行了一次**。
    assert len(executor.calls) == 1

    # **只建了一条 Run**。
    async with standalone_session_factory() as session:
        run数 = (
            await session.execute(
                select(func.count()).select_from(AgentRun).where(AgentRun.task_id == task_id)
            )
        ).scalar_one()
        task行 = (
            await session.execute(select(AgentTask).where(AgentTask.id == task_id))
        ).scalar_one()

    assert run数 == 1
    assert task行.status == TaskStatus.SUCCEEDED.value


@pytest.mark.asyncio
async def test_执行中取消收敛到CANCELLED且不发完成事件(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    rabbitmq_resource: RabbitMQResource,
    worker_settings: Any,
    任务上下文: dict[str, uuid.UUID],
    清理拓扑: None,
    拓扑: Any,
) -> None:
    """执行中取消 → Task / Run 转 ``CANCELLED``，**不发** ``MESSAGE_COMPLETED``。

    **验收 A18 / A20** —— 取消路径**不落** assistant 消息、
    **不发** ``MESSAGE_COMPLETED``（半截答案不得被当作完成）。

    **真链路** —— 走的是「消息 → Worker → 执行 → 取消感知 → 收敛」，
    取消感知走的是 **Worker 的周期性查 PG 兜底**（Redis 未装配）。
    """
    from enterprise_agent.runtime.event.manager import EventManager
    from enterprise_agent.runtime.event.models import AgentEvent
    from enterprise_agent.runtime.message.models import AgentMessage

    # **慢执行** —— 制造「执行中」这个窗口（取消必须发生在执行**期间**）。
    executor = FakeExecutor(delay_seconds=30.0)
    options = WorkerOptions(instance_id="test-worker", max_concurrency=2)
    事件出口 = EventManager(session_factory=standalone_session_factory)
    components = await assemble_worker_components(
        settings=worker_settings,
        session_factory=standalone_session_factory,
        rabbitmq=rabbitmq_resource,
        executor=executor,
        options=options,
        events=事件出口,
    )
    await declare_topology(components.consume_channel, worker_settings)

    async with standalone_session_factory() as session:
        task = await components.runtime.task_manager.create_task(
            session,
            tenant_id=任务上下文["tenant_id"],
            session_id=任务上下文["session_id"],
            user_id=任务上下文["user_id"],
            input_payload={"query": "查询付款记录"},
            config_snapshot_id=任务上下文["config_snapshot_id"],
        )
        await session.commit()
        task_id = task.id

    stop = asyncio.Event()
    消费 = asyncio.create_task(components.consumer.run(stop=stop))
    try:
        结果 = await components.publisher.publish_batch()
        assert 结果.published == 1

        # —— 等执行真的开始（Task 进入 RUNNING）——
        await _等待状态(
            standalone_session_factory, task_id, TaskStatus.RUNNING.value
        )

        # —— 请求取消（PG 状态为准）——
        async with standalone_session_factory() as session:
            await components.runtime.task_manager.request_cancel(
                session,
                tenant_id=任务上下文["tenant_id"],
                task_id=task_id,
            )
            await session.commit()

        # —— 等收敛到 CANCELLED ——
        await _等待状态(
            standalone_session_factory, task_id, TaskStatus.CANCELLED.value
        )
    finally:
        stop.set()
        await asyncio.gather(消费, return_exceptions=True)

    run状态, task状态 = await _读终态(standalone_session_factory, task_id)
    assert task状态 == TaskStatus.CANCELLED.value
    assert run状态 == "CANCELLED"

    # —— **不落 assistant 消息** ——
    async with standalone_session_factory() as session:
        助手消息数 = (
            await session.execute(
                select(func.count())
                .select_from(AgentMessage)
                .where(AgentMessage.task_id == task_id)
            )
        ).scalar_one()
    assert 助手消息数 == 0, "取消后不得落 assistant 消息"

    # —— **事件序列**：有 ``TASK_CANCELLED``，**没有** ``MESSAGE_COMPLETED`` ——
    async with standalone_session_factory() as session:
        事件行 = (
            await session.execute(
                select(AgentEvent).where(AgentEvent.task_id == task_id).order_by(AgentEvent.seq)
            )
        ).scalars().all()
    事件类型 = [行.event_type for 行 in 事件行]

    assert "TASK_STARTED" in 事件类型
    assert "TASK_CANCELLED" in 事件类型
    assert "MESSAGE_COMPLETED" not in 事件类型
    assert "TASK_COMPLETED" not in 事件类型


async def _等待状态(
    session_factory: async_sessionmaker[AsyncSession],
    task_id: uuid.UUID,
    期望: str,
    *,
    超时: float = 20.0,
) -> None:
    """轮询等待 Task 到达**期望状态** —— 超时即失败。

    **与** :func:`_等待` **不同** —— 后者的条件是**同步**的（读一个已取好的
    值）；这里要**每轮读一次数据库**，因此单独一个助手。

    :param session_factory: 会话工厂。
    :param task_id: Task 标识。
    :param 期望: 期望的状态值。
    :param 超时: 超时秒数。
    :raises AssertionError: 超时仍未到达期望状态。
    """
    截止 = asyncio.get_running_loop().time() + 超时
    while asyncio.get_running_loop().time() < 截止:
        _run, task状态 = await _读终态(session_factory, task_id)
        if task状态 == 期望:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"等待 Task 状态 {期望} 超时")
