"""``CheckpointCoordinator`` 的数据库集成测试
（Phase 2.0A · EA-2A0-T08 · 规格 §13）。

覆盖票据 §6 的集成测试要求：

1. 登记引用后可按 ``run_id`` 列出、按 ``(thread_id, checkpoint_id)`` 查到；
2. ``thread_id`` 与 ``agent_session.thread_id`` 不一致时**拒绝登记**；
3. **租户归属由 ``task_id`` 反查** —— 落库行的 ``tenant_id`` 等于该 Task
   的租户。

**为什么走独立库路径（``standalone_session_factory``）** —— 协调器
**自己取会话**（Ports 通道不传数据库 Session），它开的会话与用例的
``db_session`` 不是同一个连接、也不在同一事务里：``db_session`` 的
外层事务永不提交，协调器开的会话**看不到**未提交的行。因此这里用
**用例级独立库 + 真实提交**，让「协调器的会话能读到种子数据」成立
（``tests/integration/database/orm_fixtures.py`` 的模块 docstring 有说明）。

**为什么有一处直接查表** —— 「落库行的 ``tenant_id``」**无法**经 Ports
视图观察（``CheckpointRefInfo`` 刻意不含租户字段 —— 租户由实现方反查，
不外泄给调用方）。这条断言的唯一可观察面就是表里的那一列。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 导入即把全部映射模型登记进共享 MetaData —— 跨 Schema 外键的目标表
# 必须已登记，否则 flush 时抛 NoReferencedTableError。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.application.config.models import ConfigSnapshot
from enterprise_agent.application.iam.models import Tenant, User
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.runtime.checkpoint.coordinator import CheckpointCoordinator
from enterprise_agent.runtime.checkpoint.models import (
    ExecutionCheckpointRef,
    ExecutionCheckpointRunRef,
)
from enterprise_agent.runtime.checkpoint.repository import (
    CheckpointRefRecord,
    CheckpointRefRepository,
)
from enterprise_agent.runtime.ports.checkpoint_port import CheckpointReferenceError
from enterprise_agent.runtime.session.models import AgentSession
from enterprise_agent.runtime.task.models import AgentTask
from enterprise_agent.shared.exceptions import ResourceNotFoundError

from .repo_helpers import (
    seed_config_snapshot,
    seed_run,
    seed_session,
    seed_task,
    seed_tenant,
    seed_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.database]


@pytest_asyncio.fixture
async def 上下文(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, uuid.UUID]:
    """造出满足外键前提的行并**提交**（协调器自开的会话要能看见）。"""
    async with standalone_session_factory() as 会话:
        tenant = await seed_tenant(会话)
        user = await seed_user(会话, tenant)
        snapshot = await seed_config_snapshot(会话, tenant)
        agent_session = await seed_session(会话, tenant, user=user)
        task = await seed_task(
            会话, tenant, user=user, agent_session=agent_session, snapshot=snapshot
        )
        run = await seed_run(会话, tenant, task=task)
        await 会话.commit()

    return {
        "tenant_id": tenant.id,
        "user_id": user.id,
        "session_id": agent_session.id,
        "thread_id": agent_session.thread_id,
        "task_id": task.id,
        "run_id": run.id,
    }


@pytest_asyncio.fixture
async def 协调器(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> CheckpointCoordinator:
    """装配协调器 —— 读写两个作用域分别用 ``transaction`` / ``read_session``。"""
    return CheckpointCoordinator(
        write_scope=lambda: transaction(standalone_session_factory),
        read_scope=lambda: read_session(standalone_session_factory),
    )


# --------------------------------------------------------------------------------------
# 组 1 · 引用登记与查询
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_登记后可按Run列出并按Checkpoint查到(
    协调器: CheckpointCoordinator, 上下文: dict[str, uuid.UUID]
) -> None:
    """登记成功 → 按 ``run_id`` 列出、按 ``(thread_id, checkpoint_id)`` 查到。"""
    视图 = await 协调器.register_reference(
        task_id=str(上下文["task_id"]),
        run_id=str(上下文["run_id"]),
        thread_id=str(上下文["thread_id"]),
        checkpoint_id="cp-1",
        checkpoint_ns="ns",
        metadata={"attempt": 1},
    )

    列表 = await 协调器.list_by_run(run_id=str(上下文["run_id"]))
    命中 = await 协调器.find_by_checkpoint(
        thread_id=str(上下文["thread_id"]), checkpoint_id="cp-1"
    )

    assert 视图.checkpoint_id == "cp-1"
    assert [项.checkpoint_id for 项 in 列表] == ["cp-1"]
    assert 命中 is not None
    assert 命中.checkpoint_id == "cp-1"
    assert 命中.metadata == {"attempt": 1}


@pytest.mark.asyncio
async def test_按Run列出未命中时为空(
    协调器: CheckpointCoordinator, 上下文: dict[str, uuid.UUID]
) -> None:
    """没有任何登记时，按 ``run_id`` 列出得到空序列。"""
    列表 = await 协调器.list_by_run(run_id=str(上下文["run_id"]))

    assert list(列表) == []


@pytest.mark.asyncio
async def test_重复登记返回既有行(
    协调器: CheckpointCoordinator,
    上下文: dict[str, uuid.UUID],
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """重复登记同一 ``(thread_id, checkpoint_id)`` → 返回**同一条**引用，不报错。

    **登记是幂等的**（ADR-0033 D3 修订）：幂等键就是那条唯一约束，
    **不新增列**。重复调用**不是错误**，是「已经登记过了」的正常结果。
    """
    第一次 = await 协调器.register_reference(
        task_id=str(上下文["task_id"]),
        run_id=str(上下文["run_id"]),
        thread_id=str(上下文["thread_id"]),
        checkpoint_id="cp-1",
        checkpoint_ns="ns-首次",
        metadata={"attempt": 1},
    )
    # 第二次**故意传不同的 ns / metadata** —— 用来区分「首次写入优先」
    # 与「后写覆盖」：幂等命中时**不得**覆盖已落库的内容。
    第二次 = await 协调器.register_reference(
        task_id=str(上下文["task_id"]),
        run_id=str(上下文["run_id"]),
        thread_id=str(上下文["thread_id"]),
        checkpoint_id="cp-1",
        checkpoint_ns="ns-第二次",
        metadata={"attempt": 999},
    )

    assert 第一次.id == 第二次.id, "重复登记必须返回既有引用（幂等）"
    assert 第二次.checkpoint_ns == "ns-首次", "幂等命中不得覆盖已落库的 checkpoint_ns"
    assert 第二次.metadata == {"attempt": 1}, "幂等命中不得覆盖已落库的 metadata"

    async with read_session(standalone_session_factory) as 会话:
        行们 = (
            await 会话.execute(select(ExecutionCheckpointRef))
        ).scalars().all()

    assert len(行们) == 1, f"重复登记不得落第二行：{[行.id for 行 in 行们]}"
    assert 行们[0].checkpoint_ns == "ns-首次"


@pytest.mark.asyncio
async def test_跨Run复用同一个checkpoint允许并补关联行(
    协调器: CheckpointCoordinator,
    上下文: dict[str, uuid.UUID],
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """同一 ``(thread_id, checkpoint_id)`` 登记到**另一个 Run** → **允许**。

    **引用与 Run 已解耦**（ADR-0036 D1 / D2）—— 引用行不再持有 ``run_id``；
    跨 Run 复用只**补一条关联行**，**不是冲突**。

    这正是**故障恢复**的动作：新 Run 接着旧 Run 的进度继续。
    """
    await 协调器.register_reference(
        task_id=str(上下文["task_id"]),
        run_id=str(上下文["run_id"]),
        thread_id=str(上下文["thread_id"]),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    # 同一个 Task 的**另一个** Run（attempt=2）。
    async with standalone_session_factory() as 会话:
        tenant = await 会话.get(Tenant, 上下文["tenant_id"])
        task = await 会话.get(AgentTask, 上下文["task_id"])
        assert tenant is not None and task is not None
        另一个run = await seed_run(会话, tenant, task=task, attempt=2)
        await 会话.commit()
        另一个run_id = 另一个run.id

    视图 = await 协调器.register_reference(
        task_id=str(上下文["task_id"]),
        run_id=str(另一个run_id),
        thread_id=str(上下文["thread_id"]),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    assert 视图.run_id == str(另一个run_id)

    async with read_session(standalone_session_factory) as 会话:
        引用行们 = (await 会话.execute(select(ExecutionCheckpointRef))).scalars().all()
        关联行们 = (
            await 会话.execute(select(ExecutionCheckpointRunRef))
        ).scalars().all()

    assert len(引用行们) == 1, "跨 Run 复用不得新建引用行"
    assert len(关联行们) == 2, "跨 Run 复用必须补一条关联行"
    assert {行.run_id for 行 in 关联行们} == {上下文["run_id"], 另一个run_id}


@pytest.mark.asyncio
async def test_跨Task复用同一个checkpoint抛领域异常(
    协调器: CheckpointCoordinator,
    上下文: dict[str, uuid.UUID],
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """同一 ``(thread_id, checkpoint_id)`` 登记到**另一个 Task** → 领域异常。

    **跨 Task 才是冲突** —— 恢复流程按 Task 找引用；拿到别的任务的进度，
    比跨 Run 复用严重得多（ADR-0036 D2）。
    """
    await 协调器.register_reference(
        task_id=str(上下文["task_id"]),
        run_id=str(上下文["run_id"]),
        thread_id=str(上下文["thread_id"]),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    # 另一个 Task（同一会话与线程）。
    async with standalone_session_factory() as 会话:
        tenant = await 会话.get(Tenant, 上下文["tenant_id"])
        agent_session = await 会话.get(AgentSession, 上下文["session_id"])
        user = await 会话.get(User, 上下文["user_id"])
        原task = await 会话.get(AgentTask, 上下文["task_id"])
        assert tenant is not None and agent_session is not None and user is not None
        assert 原task is not None
        # **复用**既有配置快照 —— 同租户下再建一份会撞 ``agent_config``
        # 的部分唯一索引（租户内 ``(config_type, name)`` 唯一）。
        snapshot = await 会话.get(ConfigSnapshot, 原task.config_snapshot_id)
        assert snapshot is not None
        另一个task = await seed_task(
            会话, tenant, user=user, agent_session=agent_session, snapshot=snapshot
        )
        await 会话.commit()
        另一个task_id = 另一个task.id
        另一个run = await seed_run(会话, tenant, task=另一个task)
        await 会话.commit()
        另一个run_id = 另一个run.id

    with pytest.raises(CheckpointReferenceError) as 异常信息:
        await 协调器.register_reference(
            task_id=str(另一个task_id),
            run_id=str(另一个run_id),
            thread_id=str(上下文["thread_id"]),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    assert 异常信息.value.details["reason"] == "DUPLICATE_REFERENCE"


# --------------------------------------------------------------------------------------
# 组 2 · 租户归属由 task_id 反查
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_落库租户等于任务租户(
    协调器: CheckpointCoordinator,
    上下文: dict[str, uuid.UUID],
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """落库行的 ``tenant_id`` 等于该 Task 的租户 —— 调用方无从干预。"""
    await 协调器.register_reference(
        task_id=str(上下文["task_id"]),
        run_id=str(上下文["run_id"]),
        thread_id=str(上下文["thread_id"]),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    async with read_session(standalone_session_factory) as 会话:
        行们 = (
            await 会话.execute(select(ExecutionCheckpointRef))
        ).scalars().all()

    assert len(行们) == 1
    assert 行们[0].tenant_id == 上下文["tenant_id"]
    assert 行们[0].task_id == 上下文["task_id"]


# --------------------------------------------------------------------------------------
# 组 3 · thread_id 一致性校验
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_线程不一致时拒绝登记且不落库(
    协调器: CheckpointCoordinator,
    上下文: dict[str, uuid.UUID],
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``thread_id`` 与会话不一致 → 抛异常，且**没有任何引用行落库**。"""
    with pytest.raises(CheckpointReferenceError):
        await 协调器.register_reference(
            task_id=str(上下文["task_id"]),
            run_id=str(上下文["run_id"]),
            thread_id=str(uuid.uuid4()),  # 另一个会话的线程
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    async with read_session(standalone_session_factory) as 会话:
        行们 = (
            await 会话.execute(select(ExecutionCheckpointRef))
        ).scalars().all()

    assert 行们 == []


@pytest.mark.asyncio
async def test_任务不存在时抛资源不存在(协调器: CheckpointCoordinator) -> None:
    """``task_id`` 查不到 → ``ResourceNotFoundError``。"""
    with pytest.raises(ResourceNotFoundError):
        await 协调器.register_reference(
            task_id=str(uuid.uuid4()),
            run_id=str(uuid.uuid4()),
            thread_id=str(uuid.uuid4()),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )


@pytest.mark.asyncio
async def test_run不属于该任务时拒绝登记(
    协调器: CheckpointCoordinator,
    上下文: dict[str, uuid.UUID],
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``run_id`` 属于**别的任务** → 拒绝登记且不落库。

    外键只保证「run 存在」，不保证「run 属于这个 task」——
    不校验的话，落库行的租户取自 task、``run_id`` 指向别的租户，
    「租户归属钉死在数据本身」就只钉了一半（规格 §11.3.1）。
    """
    async with standalone_session_factory() as 会话:
        tenant = await seed_tenant(会话)
        user = await seed_user(会话, tenant)
        snapshot = await seed_config_snapshot(会话, tenant)
        另一个会话 = await seed_session(会话, tenant, user=user)
        另一个任务 = await seed_task(
            会话, tenant, user=user, agent_session=另一个会话, snapshot=snapshot
        )
        另一个run = await seed_run(会话, tenant, task=另一个任务)
        await 会话.commit()

    with pytest.raises(CheckpointReferenceError):
        await 协调器.register_reference(
            task_id=str(上下文["task_id"]),
            run_id=str(另一个run.id),
            thread_id=str(上下文["thread_id"]),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    async with read_session(standalone_session_factory) as 会话:
        行们 = (
            await 会话.execute(select(ExecutionCheckpointRef))
        ).scalars().all()

    assert 行们 == []


# --------------------------------------------------------------------------------------
# 组 4 · 幂等登记的真并发窗口
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_并发登记同一幂等键只产生一行(
    上下文: dict[str, uuid.UUID],
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """**真并发**下登记同一 ``(thread_id, checkpoint_id)`` → 只落一行，两次都成功。

    **为什么要设同步点** —— 不设时两个协程常常是「甲先查→甲插入→甲提交→
    乙再查（已命中）」的**顺序**时序，**后到者的 INSERT 根本没发生**，
    于是「撞约束读回」这条路径一次都没跑到，把 SAVEPOINT 去掉测试照样全绿
    —— 那正是要防的「假并发」（与 ``test_runtime_managers`` 的并发用例
    同一手法）。

    **提交时序** —— 唯一索引冲突是「阻塞等待」：成功方**先提交**，
    失败方才真正撞到约束并走「撞约束读回」；不设计时序，失败方会一直
    阻塞、用例挂死到超时。

    **两次调用各自开自己的会话** —— 协调器**自己取会话**（写作用域 = 
    ``transaction``），两个并发调用因此天然是两个独立连接与两个独立事务。
    """
    起跑 = asyncio.Barrier(2)

    class _同步插入仓储(CheckpointRefRepository):
        """在真正 INSERT 之前等双方到齐的仓储。"""

        async def create(self, session: AsyncSession, **kwargs: Any) -> CheckpointRefRecord:
            await 起跑.wait()
            return await super().create(session, **kwargs)

    协调器 = CheckpointCoordinator(
        write_scope=lambda: transaction(standalone_session_factory),
        read_scope=lambda: read_session(standalone_session_factory),
        refs=_同步插入仓储(),
    )

    async def _登记() -> str:
        视图 = await 协调器.register_reference(
            task_id=str(上下文["task_id"]),
            run_id=str(上下文["run_id"]),
            thread_id=str(上下文["thread_id"]),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )
        return 视图.id

    结果甲, 结果乙 = await asyncio.wait_for(
        asyncio.gather(_登记(), _登记()),
        timeout=30,  # 挂死兜底 —— 唯一索引冲突是「阻塞等待」，时序不当会一直等
    )

    assert 结果甲 == 结果乙, (
        f"两个并发登记必须拿到同一条引用：甲={结果甲} 乙={结果乙}"
    )

    async with read_session(standalone_session_factory) as 会话:
        行们 = (
            await 会话.execute(select(ExecutionCheckpointRef))
        ).scalars().all()

    assert len(行们) == 1, f"并发登记只应落一行：{[行.id for 行 in 行们]}"
