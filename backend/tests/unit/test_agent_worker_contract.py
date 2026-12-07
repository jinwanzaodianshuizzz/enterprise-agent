"""Agent Worker 的**契约测试**与**单元行为测试**。

（Phase 2.0b · 切片 B · EA-2B0-T07 · 规格 §9 / §15.2）

覆盖三块：

1. **源码级契约** —— ``apps/`` 下零 ``aio_pika`` import（架构守卫规则五
   覆盖组合层）、零 Checkpointer import（切片 B **不接** Checkpointer，
   规格 §15.2 A9）；
2. **消息处理的单元行为** —— 幂等建 Run、状态闸门、失权不写状态、
   毒消息明确失败；
3. **端口实现的单元行为** —— 确认与拒绝的时机（处理完成才确认）。
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest
from apps.agent_worker.consumer import TaskDispatchHandler, WorkerConsumer
from apps.agent_worker.executor import TaskExecutor
from apps.agent_worker.messaging import RabbitMQMessagePort
from apps.agent_worker.options import WorkerOptions
from pydantic import ValidationError

from enterprise_agent.runtime.errors import InvalidStateTransitionError, TaskNotFoundError
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.messaging.contracts import TaskDispatchMessage
from enterprise_agent.runtime.ports.messaging_port import ReceivedMessage
from enterprise_agent.runtime.run.manager import RunManager
from enterprise_agent.runtime.run.models import RunStatus
from enterprise_agent.runtime.scopes import SessionScope
from enterprise_agent.runtime.task.manager import TaskManager
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.task.repository import TaskRepository
from enterprise_agent.runtime.worker.lease_manager import LeaseManager

from .._support.worker_fakes import (
    FakeCheckpointCoordinator,
    FakeCheckpointReader,
    FakeEventPort,
    FakeExecutor,
    FakeLeaseManager,
    FakeMessageManager,
    FakeRunManager,
    FakeScope,
    FakeSessionRepository,
    FakeTaskManager,
    FakeTaskRepository,
    make_lease_grant,
    make_run_record,
    make_task_record,
)

pytestmark = pytest.mark.unit

#: 组合层源码目录。
组合层目录 = Path(__file__).resolve().parents[2] / "apps"


# --------------------------------------------------------------------------------------
# 源码级契约
# --------------------------------------------------------------------------------------


def _组合层源码() -> list[tuple[Path, ast.Module]]:
    """解析 ``apps/`` 下的全部 Python 文件。"""
    模块列表: list[tuple[Path, ast.Module]] = []
    for 路径 in sorted(组合层目录.rglob("*.py")):
        模块列表.append((路径, ast.parse(路径.read_text(encoding="utf-8"))))
    return 模块列表


def test_组合层零aio_pika导入() -> None:
    """``apps/`` 下**零** ``aio_pika`` import（架构守卫规则五）。

    SDK 的类型一旦越过 ``infrastructure/rabbitmq/``，边界当场失效 ——
    而组合层是最容易被「顺手 import 一下」破防的地方。
    """
    违例 = [
        f"{路径.relative_to(组合层目录)}"
        for 路径, 模块 in _组合层源码()
        for 节点 in ast.walk(模块)
        if isinstance(节点, ast.Import)
        for 名字 in 节点.names
        if 名字.name.split(".")[0] == "aio_pika"
    ]

    assert 违例 == [], f"组合层出现了 aio_pika 导入：{违例}"


def _导入的模块名(模块: ast.Module) -> list[str]:
    """取出模块里的**全部**导入目标（``import x`` 与 ``from x import y`` 都算）。

    **两种语法都要覆盖** —— 只查 ``ast.Import`` 会漏掉
    ``from langgraph.checkpoint.postgres import ...`` —— 那正是最该拦住的
    那种写法。
    """
    名字列表: list[str] = []
    for 节点 in ast.walk(模块):
        if isinstance(节点, ast.Import):
            名字列表.extend(别名.name for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom) and 节点.module:
            名字列表.append(节点.module)
    return 名字列表


#: **允许**在组合层 import 的 Checkpointer **实现**模块。
#:
#: **切片 C 起放宽**（ADR-0042 D13）—— 接 Checkpointer 是本切片的
#: 交付物之一，守卫的价值是「**约束接的方式**」，不是「禁止接」。
#: 唯一合法的实现归属是 ``infrastructure/database/checkpointer.py``
#: （SDK 归属表规则五同步收窄）。
_允许的Checkpointer实现 = ("enterprise_agent.infrastructure.database.checkpointer",)


def test_组合层只用受限路径的Checkpointer实现() -> None:
    """组合层 import Checkpointer **实现**时，只能走**登记过的归属路径**。

    **切片 C 起放宽**（ADR-0042 D13）—— 原文是「组合层零 Checkpointer
    实现导入」，那是**切片 B 期间**的临时约束；切片 C 就是要接它。

    **约束没有消失，只是换了形状** —— 仍然是「组合层不碰实现」：
    实现只在 ``infrastructure/database/`` 里（SDK 归属表规则五），
    组合层 import 的是**我们的适配器**，不是上游的包。
    """
    违例 = [
        f"{路径.relative_to(组合层目录)}: {名字}"
        for 路径, 模块 in _组合层源码()
        for 名字 in _导入的模块名(模块)
        if 名字.startswith("langgraph.checkpoint")
        or 名字.startswith("langgraph_checkpoint_postgres")
        or 名字.startswith("checkpointer")
    ]

    assert 违例 == [], f"组合层直接 import 了 Checkpointer 实现：{违例}"


#: **允许** ``apps/agent_worker/`` import 的 Checkpoint 相关模块。
#:
#: ① ``runtime.checkpoint.coordinator`` —— **受控入口**（登记引用）；
#: ② ``infrastructure.database.checkpointer`` —— **本工程的适配器**
#: （建池、建表），**不是**上游的实现包。
#:
#: **仍禁止**：``runtime.checkpoint.repository``（绕过受控入口）
#: 与任何上游实现包。
_允许的WorkerCheckpoint导入 = (
    "enterprise_agent.runtime.checkpoint.coordinator",
    "enterprise_agent.infrastructure.database.checkpointer",
)


def test_Worker包只经协调器碰Checkpoint() -> None:
    """``apps/agent_worker/`` 允许 import **协调器**，仍禁止**仓储**。

    **切片 C 起放宽**（ADR-0042 D13）—— Worker 要登记 Checkpoint 引用，
    入口是 ``runtime.checkpoint.coordinator``（受控入口）；
    **仍禁止** ``runtime.checkpoint.repository`` ——
    Worker 绕过协调器直接摸仓储就破坏了「受控入口」这条边界。
    """
    违例 = [
        f"{路径.relative_to(组合层目录)}: {名字}"
        for 路径, 模块 in _组合层源码()
        if 路径.is_relative_to(组合层目录 / "agent_worker")
        for 名字 in _导入的模块名(模块)
        if "checkpoint" in 名字.lower()
        and 名字 not in _允许的WorkerCheckpoint导入
    ]

    assert 违例 == [], f"Worker 包出现了越界的 Checkpoint 导入：{违例}"


# --------------------------------------------------------------------------------------
# 消息处理（单元层）
# --------------------------------------------------------------------------------------


def _消息(载荷: str) -> ReceivedMessage:
    """构造一条已收到的消息。"""
    return ReceivedMessage(
        body=载荷,
        routing_key="task.created",
        delivery_tag=1,
        redelivered=False,
    )


def _契约(任务id: uuid.UUID, **覆盖: Any) -> TaskDispatchMessage:
    """构造一条消息契约。"""
    参数: dict[str, Any] = {
        "event_id": uuid.uuid4(),
        "tenant_id": uuid.uuid4(),
        "task_id": 任务id,
        "session_id": uuid.uuid4(),
        "attempt": 1,
    }
    参数.update(覆盖)
    return TaskDispatchMessage(**参数)


def _装配(
    *,
    任务: Any,
    run: Any,
    任务存在: bool = True,
    租约有效: bool = True,
    执行异常: Exception | None = None,
    推进异常: Exception | None = None,
    消息异常: Exception | None = None,
    检查点读取: Any = None,
    引用协调器: Any = None,
) -> tuple[TaskDispatchHandler, dict[str, Any]]:
    """装配一个处理器与它依赖的替身。

    **替身用 ``cast`` 顶替具体类型** —— 单元层不连数据库，用的是**形状
    相同**的替身；真实类型的校验由集成层承担。
    """
    任务仓储 = FakeTaskRepository(tasks={任务.id: 任务} if 任务存在 else {})
    run编排器 = FakeRunManager(run=run, transition_error=推进异常)
    task编排器 = FakeTaskManager(transition_error=推进异常)
    租约编排器 = FakeLeaseManager(grant=make_lease_grant(), valid=租约有效)
    执行器 = FakeExecutor(error=执行异常)
    消息编排器 = FakeMessageManager(error=消息异常)
    事件出口 = FakeEventPort()
    会话仓储 = FakeSessionRepository()
    选项 = WorkerOptions(instance_id="test-worker")
    写作用域 = FakeScope()

    处理器 = TaskDispatchHandler(
        tasks=cast(TaskRepository, 任务仓储),
        task_manager=cast(TaskManager, task编排器),
        run_manager=cast(RunManager, run编排器),
        lease_manager=cast(LeaseManager, 租约编排器),
        executor=cast(TaskExecutor, 执行器),
        write_scope=cast(SessionScope, 写作用域),
        read_scope=cast(SessionScope, FakeScope()),
        options=选项,
        messages=cast(MessageManager, 消息编排器),
        events=cast(Any, 事件出口),
        sessions=cast(Any, 会话仓储),
        checkpointer=检查点读取,
        checkpoints=引用协调器,
    )
    替身 = {
        "run_manager": run编排器,
        "task_manager": task编排器,
        "lease_manager": 租约编排器,
        "executor": 执行器,
        "messages": 消息编排器,
        "events": 事件出口,
        "sessions": 会话仓储,
        "write_scope": 写作用域,
    }
    return 处理器, 替身


@pytest.mark.asyncio
async def test_消息驱动一次执行并回写终态() -> None:
    """一条消息 → 建 Run → 执行一次 → 回写终态。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run)

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert len(替身["executor"].calls) == 1
    上下文, 查询 = 替身["executor"].calls[0]
    assert 查询 == "查询付款记录"
    # **身份来自数据库行，不来自消息** —— 租户与用户取自 Task 行。
    assert 上下文.tenant_id == str(任务.tenant_id)
    assert 上下文.user_id == str(任务.user_id)
    assert 上下文.task_id == str(任务.id)
    assert 上下文.session_id == str(任务.session_id)
    # **Run 与 Task 都推进到终态**。
    assert 替身["run_manager"].transition_calls[-1]["to_status"] == RunStatus.SUCCEEDED
    assert 替身["task_manager"].transition_calls[-1]["to_status"] == "SUCCEEDED"


@pytest.mark.asyncio
async def test_重复消息只建一条Run且只执行一次() -> None:
    """同一条消息处理两次 → Run 幂等、**执行只发生一次**。

    第二次到达时 Run 已不是 ``PENDING`` → 闸门直接放行（ACK），不重复执行。
    """
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run)
    载荷 = _契约(任务.id).model_dump_json()

    await 处理器(_消息(载荷))
    # **第二次**：Run 已被推进到 RUNNING（终态回写后为 SUCCEEDED）。
    替身["run_manager"].run = make_run_record(
        task_id=任务.id, tenant_id=任务.tenant_id, status=RunStatus.SUCCEEDED.value
    )
    await 处理器(_消息(载荷))

    assert len(替身["executor"].calls) == 1


@pytest.mark.asyncio
async def test_非PENDING的Run不执行() -> None:
    """Run 已在跑（``RUNNING``）→ **不重复执行**（规格 §9.4）。"""
    任务 = make_task_record()
    run = make_run_record(
        task_id=任务.id, tenant_id=任务.tenant_id, status=RunStatus.RUNNING.value
    )
    处理器, 替身 = _装配(任务=任务, run=run)

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 替身["executor"].calls == []
    assert 替身["run_manager"].transition_calls == []


@pytest.mark.asyncio
async def test_别人抢先时不执行() -> None:
    """推进到 ``RUNNING`` 失败（条件更新受影响行数为 0）→ **不执行**。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(
        任务=任务,
        run=run,
        推进异常=InvalidStateTransitionError(
            from_status="RUNNING", to_status="RUNNING", entity_type="run"
        ),
    )

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 替身["executor"].calls == []
    # **租约仍被释放** —— 抢不到执行权也不能占着租约。
    assert len(替身["lease_manager"].released) == 1


@pytest.mark.asyncio
async def test_失权后不写状态() -> None:
    """租约失效 → **不执行、也不写状态**（CLAUDE.md §5.9）。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run, 租约有效=False)

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 替身["executor"].calls == []
    # 状态推进只发生了「推进到 RUNNING」那一次；**终态回写没有发生**。
    assert len(替身["run_manager"].transition_calls) == 1
    assert 替身["run_manager"].transition_calls[0]["to_status"] == RunStatus.RUNNING


@pytest.mark.asyncio
async def test_任务不存在时明确失败() -> None:
    """消息指向的 Task 不存在 → **明确失败**（毒消息进死信）。"""
    任务 = make_task_record()
    run = make_run_record()
    # **仓储里没有这条 Task** —— 模拟 Task 已被删除。
    处理器, 替身 = _装配(任务=任务, run=run, 任务存在=False)

    with pytest.raises(TaskNotFoundError):
        await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 替身["executor"].calls == []


@pytest.mark.asyncio
async def test_载荷不合契约时明确失败() -> None:
    """载荷不是合法契约 → **明确失败**（不静默吞掉）。"""
    任务 = make_task_record()
    run = make_run_record()
    处理器, 替身 = _装配(任务=任务, run=run)

    with pytest.raises(ValidationError):
        await 处理器(_消息('{"不是": "契约"}'))

    assert 替身["executor"].calls == []


@pytest.mark.asyncio
async def test_执行失败时回写失败终态() -> None:
    """执行抛错 → Run / Task 推进到 **FAILED**，并带上错误分类。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run, 执行异常=RuntimeError("模型炸了"))

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 替身["run_manager"].transition_calls[-1]["to_status"] == RunStatus.FAILED
    assert 替身["task_manager"].transition_calls[-1]["to_status"] == "FAILED"
    assert 替身["run_manager"].transition_calls[-1]["error_code"] == "INTERNAL_ERROR"


# --------------------------------------------------------------------------------------
# assistant 消息回写（Phase 2.0e · EA-2E0-T05）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_执行成功后落带task_id的assistant消息() -> None:
    """执行成功 → 落一条 assistant 消息，**带 ``task_id`` 与 ``run_id``**（R3）。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run)

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert len(替身["messages"].append_calls) == 1
    追加 = 替身["messages"].append_calls[0]
    assert 追加["role"] == "assistant"
    assert 追加["content"] == "测试答复"
    assert 追加["task_id"] == 任务.id
    assert 追加["run_id"] == run.id
    assert 追加["session_id"] == 任务.session_id
    assert 追加["tenant_id"] == 任务.tenant_id
    # **不填** ``message_metadata`` —— 本切片不填（规格 §10.4）。
    assert "message_metadata" not in 追加


@pytest.mark.asyncio
async def test_assistant消息落在SAVEPOINT里() -> None:
    """消息落在 **SAVEPOINT** 内 —— 落库失败只回滚这一段。

    外层事务仍可用，终态照常推进（规格 D20）。
    """
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run)

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    保存点 = [会话.savepoints for 会话 in 替身["write_scope"].sessions]
    assert any("begin" in 记录 for 记录 in 保存点), f"没有开启保存点：{保存点}"
    assert any("commit" in 记录 for 记录 in 保存点), f"保存点没有提交：{保存点}"


@pytest.mark.asyncio
async def test_执行失败不落assistant消息() -> None:
    """执行**失败** → **不落** assistant 消息（只转 ``FAILED`` 终态）。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run, 执行异常=RuntimeError("模型炸了"))

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 替身["messages"].append_calls == []
    assert 替身["task_manager"].transition_calls[-1]["to_status"] == "FAILED"


@pytest.mark.asyncio
async def test_消息落库失败不改终态() -> None:
    """消息落库失败 → Task **仍标** ``SUCCEEDED``（规格 D20）。

    **执行成功是事实** —— 消息写不进去是**另一个**故障；
    标 ``FAILED`` 会让用户以为「这次没算出来」并触发重试，白烧一次模型调用。
    """
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(
        任务=任务, run=run, 消息异常=RuntimeError("消息表炸了")
    )

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 替身["task_manager"].transition_calls[-1]["to_status"] == "SUCCEEDED"
    assert 替身["run_manager"].transition_calls[-1]["to_status"] == RunStatus.SUCCEEDED


@pytest.mark.asyncio
async def test_失权后不落assistant消息() -> None:
    """失权 → **消息与状态都不写**（CLAUDE.md §5.9）。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run, 租约有效=False)

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 替身["messages"].append_calls == []
    # **终态没有推进** —— 只发生「推进到 RUNNING」那一次。
    assert [调用["to_status"] for 调用 in 替身["task_manager"].transition_calls] == ["RUNNING"]


def test_消息管理器docstring不再称恒为None() -> None:
    """``runtime/message/manager.py`` 的 docstring **不再**写「恒为 ``None``」。"""
    源码 = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "enterprise_agent"
        / "runtime"
        / "message"
        / "manager.py"
    ).read_text(encoding="utf-8")

    assert "恒为 ``None``" not in 源码, "消息管理器的 docstring 仍是旧口径"


# --------------------------------------------------------------------------------------
# 端口实现（单元层）
# --------------------------------------------------------------------------------------


class _假信封:
    """假的中立信封 —— 记录确认与拒绝。"""

    def __init__(self) -> None:
        self.acked = 0
        self.rejected = 0
        self.body = "{}"
        self.routing_key = "task.created"
        self.delivery_tag = 1
        self.redelivered = False

    async def acknowledge(self) -> None:
        """记录一次确认。"""
        self.acked += 1

    async def reject(self) -> None:
        """记录一次拒绝。"""
        self.rejected += 1


class _假通道:
    """假的 Channel 句柄 —— 只实现端口用到的两个方法。"""

    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []
        self.envelope: Any = None
        self.handler: Any = None
        self.cancelled: list[tuple[str, str]] = []

    async def publish(self, **kwargs: Any) -> None:
        """记录一次发布。"""
        self.published.append(kwargs)

    async def consume_envelopes(self, queue: str, *, handler: Any) -> str:
        """注册消费者 —— 立刻投递一条预设的信封。"""
        self.handler = handler
        if self.envelope is not None:
            await handler(self.envelope)
        return "consumer-tag"

    async def cancel_consumer(self, queue: str, consumer_tag: str) -> None:
        """记录一次取消消费。"""
        self.cancelled.append((queue, consumer_tag))


@pytest.mark.asyncio
async def test_发布走通道且带上交换机() -> None:
    """发布 → 经通道发出，带上**交换机名**与消息类型。"""
    通道 = _假通道()
    端口 = RabbitMQMessagePort(channel=通道, exchange="ea.events")  # type: ignore[arg-type]

    await 端口.publish("task.created", "{}", message_type="TASK_CREATED")

    assert 通道.published == [
        {
            "exchange": "ea.events",
            "routing_key": "task.created",
            "body": "{}",
            "message_type": "TASK_CREATED",
        }
    ]


async def _取一条(迭代器: AsyncIterator[ReceivedMessage]) -> ReceivedMessage:
    """从迭代器里取**一条**消息（包成协程，便于放进任务里）。"""
    return await 迭代器.__anext__()


@pytest.mark.asyncio
async def test_处理完成后才确认() -> None:
    """处理正常返回 → **确认**；处理抛错 → **拒绝**（不重新入队）。"""
    通道 = _假通道()
    信封 = _假信封()
    通道.envelope = 信封
    端口 = RabbitMQMessagePort(channel=通道, exchange="ea.events")  # type: ignore[arg-type]

    async def _正常(消息: ReceivedMessage) -> None:
        return None

    async def _抛错(消息: ReceivedMessage) -> None:
        raise RuntimeError("处理失败")

    # **正常路径** —— 消费在首次迭代时注册，假通道随即投递信封。
    迭代器 = 端口.consume("ea.agent.tasks", handler=_正常)
    消费任务: asyncio.Task[ReceivedMessage] = asyncio.create_task(_取一条(迭代器))
    await asyncio.sleep(0.05)
    消费任务.cancel()
    await asyncio.gather(消费任务, return_exceptions=True)

    assert 信封.acked == 1
    assert 信封.rejected == 0

    # **失败路径** —— 同一形状，换一个会抛错的处理函数。
    通道2 = _假通道()
    信封2 = _假信封()
    通道2.envelope = 信封2
    端口2 = RabbitMQMessagePort(channel=通道2, exchange="ea.events")  # type: ignore[arg-type]
    迭代器2 = 端口2.consume("ea.agent.tasks", handler=_抛错)
    消费任务2: asyncio.Task[ReceivedMessage] = asyncio.create_task(_取一条(迭代器2))
    await asyncio.sleep(0.05)
    消费任务2.cancel()
    await asyncio.gather(消费任务2, return_exceptions=True)

    assert 信封2.acked == 0
    assert 信封2.rejected == 1


@pytest.mark.asyncio
async def test_迭代结束即取消消费() -> None:
    """迭代器是**消费的生命周期句柄** —— 迭代结束即取消消费者。"""
    通道 = _假通道()
    端口 = RabbitMQMessagePort(channel=通道, exchange="ea.events")  # type: ignore[arg-type]

    async def _处理(消息: ReceivedMessage) -> None:
        return None

    迭代器 = 端口.consume("ea.agent.tasks", handler=_处理)
    # **先启动迭代**（消费在首次迭代时才注册），再取消它。
    消费任务: asyncio.Task[ReceivedMessage] = asyncio.create_task(_取一条(迭代器))
    await asyncio.sleep(0)
    消费任务.cancel()
    await asyncio.gather(消费任务, return_exceptions=True)

    assert 通道.cancelled == [("ea.agent.tasks", "consumer-tag")]


# --------------------------------------------------------------------------------------
# 运行参数
# --------------------------------------------------------------------------------------


def test_心跳间隔必须小于租约时长的一半() -> None:
    """心跳间隔 ≥ 租约时长 / 2 → **构造期就拒绝**（规格 §12）。"""
    with pytest.raises(ValueError, match="heartbeat_interval_seconds"):
        WorkerOptions(instance_id="w-1", lease_ttl_seconds=60.0, heartbeat_interval_seconds=30.0)


def test_并发上限必须至少为1() -> None:
    """并发上限 < 1 → 构造期拒绝。"""
    with pytest.raises(ValueError, match="max_concurrency"):
        WorkerOptions(instance_id="w-1", max_concurrency=0)


# --------------------------------------------------------------------------------------
# 消费循环
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_消费循环收到停机信号即退出() -> None:
    """停机信号置位 → 消费循环**退出**（优雅停机的第一步）。"""

    class _假端口:
        def consume(self, queue: str, *, handler: Any) -> Any:
            async def _生成器() -> Any:
                await asyncio.sleep(3600)
                yield None  # pragma: no cover —— 不会走到

            return _生成器()

    循环 = WorkerConsumer(
        port=_假端口(),  # type: ignore[arg-type]
        queue="ea.agent.tasks",
        handler=None,  # type: ignore[arg-type]
    )
    停机 = asyncio.Event()
    停机.set()

    await asyncio.wait_for(循环.run(stop=停机), timeout=5)


# --------------------------------------------------------------------------------------
# 生命周期事件与取消（Phase 2.0c · 切片 C · EA-2C0-T04 / T06）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_执行成功后按序发布生命周期事件() -> None:
    """执行成功 → ``TASK_STARTED`` → ``MESSAGE_COMPLETED`` → ``TASK_COMPLETED``。

    **``MESSAGE_COMPLETED`` 在 assistant 消息落库之后**（裁决 D2）——
    前端收到即回源重拉能拉到完整消息。
    """
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run)

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    事件序列 = [调用["event_type"] for 调用 in 替身["events"].publish_calls]
    assert 事件序列 == ["TASK_STARTED", "MESSAGE_COMPLETED", "TASK_COMPLETED"]
    # **载荷带完整答案** —— 前端据此即时渲染。
    完成 = 替身["events"].publish_calls[1]
    assert 完成["payload"]["content"] == "测试答复"


@pytest.mark.asyncio
async def test_消息落库失败时发ERROR而不是MESSAGE_COMPLETED() -> None:
    """assistant 消息落库失败 → **不发** ``MESSAGE_COMPLETED``，改发 ``ERROR``。

    半截答案不得被当作完成（裁决 D2 / 规格 D20）。
    """
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(
        任务=任务, run=run, 消息异常=RuntimeError("消息表炸了")
    )

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    事件序列 = [调用["event_type"] for 调用 in 替身["events"].publish_calls]
    assert "MESSAGE_COMPLETED" not in 事件序列
    assert "ERROR" in 事件序列
    assert "TASK_COMPLETED" in 事件序列


@pytest.mark.asyncio
async def test_执行失败时发TASK_FAILED() -> None:
    """执行失败 → 发 ``TASK_FAILED``，载荷带**脱敏后**的错误分类。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(
        任务=任务, run=run, 执行异常=RuntimeError("模型炸了")
    )

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    事件序列 = [调用["event_type"] for 调用 in 替身["events"].publish_calls]
    assert 事件序列 == ["TASK_STARTED", "TASK_FAILED"]
    失败 = 替身["events"].publish_calls[-1]
    assert 失败["payload"]["error_code"] == "INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_发布事件失败不影响执行结果() -> None:
    """事件发布失败 → **执行照常成功**（事件是观测数据，规格 D1）。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run)
    替身["events"].error = RuntimeError("事件表炸了")

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 替身["task_manager"].transition_calls[-1]["to_status"] == "SUCCEEDED"


@pytest.mark.asyncio
async def test_取消后不落assistant消息也不发MESSAGE_COMPLETED() -> None:
    """执行中取消 → Task 转 ``CANCELLED`` + 发 ``TASK_CANCELLED``。

    **不发** ``MESSAGE_COMPLETED``、**不落** assistant 消息（规格 §12.4）。
    """
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    处理器, 替身 = _装配(任务=任务, run=run)
    # **执行要慢到取消感知来得及生效** —— 单元层不跑真模型，
    # 只能靠这个延迟把「执行中」这个窗口造出来。
    替身["executor"].delay_seconds = 5.0
    # **同一个 Task 行**（标识符不变）—— 状态改成「已请求取消」。
    任务仓储 = cast(FakeTaskRepository, 处理器._tasks)
    任务仓储.tasks[任务.id] = dataclasses.replace(
        任务, status=TaskStatus.CANCEL_REQUESTED.value
    )
    替身["task_manager"].transition_calls.clear()

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    # **轮询兜底**：Worker 周期查 PG 发现 ``CANCEL_REQUESTED``。
    for _ in range(30):
        await asyncio.sleep(0.05)
        if any(
            调用["to_status"] == "CANCELLED"
            for 调用 in 替身["task_manager"].transition_calls
        ):
            break

    状态序列 = [调用["to_status"] for 调用 in 替身["task_manager"].transition_calls]
    assert "CANCELLED" in 状态序列
    assert 替身["messages"].append_calls == [], "取消后不得落 assistant 消息"
    事件序列 = [调用["event_type"] for 调用 in 替身["events"].publish_calls]
    assert "MESSAGE_COMPLETED" not in 事件序列
    assert "TASK_CANCELLED" in 事件序列


@pytest.mark.asyncio
async def test_登记的引用用的是会话的线程标识() -> None:
    """登记的 ``thread_id`` **等于** ``agent_session.thread_id``（验收 A17）。

    **为什么关键** —— ``thread_id`` 是 Checkpointer 的**寻址键**；
    登记的线程与实际存 checkpoint 的线程不一致，恢复时就会**读不到**
    （基线 §5.3「恢复时以 Checkpointer 中实际可用的状态为准」）。
    """
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    读取口 = FakeCheckpointReader(checkpoint_id="cp-42")
    协调器 = FakeCheckpointCoordinator()
    处理器, 替身 = _装配(
        任务=任务, run=run, 检查点读取=读取口, 引用协调器=协调器
    )

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert len(协调器.register_calls) == 1, "应登记一条引用"
    登记 = 协调器.register_calls[0]
    # —— 线程标识取自**会话行**，不是 Task ID、也不是 Run ID ——
    assert 登记["thread_id"] == str(替身["sessions"].thread_id)
    # —— **登记的是「读回来的那个」checkpoint id** ——
    assert 登记["checkpoint_id"] == "cp-42"
    assert 登记["task_id"] == str(任务.id)
    assert 登记["run_id"] == str(run.id)


@pytest.mark.asyncio
async def test_失权后不登记Checkpoint引用() -> None:
    """失权 → **不登记**引用（过期 Worker 不得产生有效副作用；CLAUDE.md §5.9）。"""
    任务 = make_task_record()
    run = make_run_record(task_id=任务.id, tenant_id=任务.tenant_id)
    协调器 = FakeCheckpointCoordinator()
    处理器, _替身 = _装配(
        任务=任务,
        run=run,
        租约有效=False,
        检查点读取=FakeCheckpointReader(),
        引用协调器=协调器,
    )

    await 处理器(_消息(_契约(任务.id).model_dump_json()))

    assert 协调器.register_calls == []
