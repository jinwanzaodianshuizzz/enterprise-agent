"""Agent Worker 的**测试替身**（Phase 2.0b · 切片 B · EA-2B0-T07）。

**这个文件替的是什么** —— 只替**协作对象**（仓储 / Manager / 执行入口 /
会话作用域），**不替**业务语义：

* 「幂等建 Run」「条件更新决定胜负」「失权后不写状态」这些语义由
  **真实 PostgreSQL** 承担（``tests/integration/rabbitmq/test_agent_worker.py``
  与 ``tests/integration/database/`` 下的既有用例）；
* 本文件只保证单元用例能**驱动**处理流程，并在关键处**留下痕迹**
  （调用次数、参数），供断言使用。

**不 mock 数据库** —— 单元层用**替身**（纯内存对象），集成层用**真实
PostgreSQL**；两层都不引入 mock 框架（测试规范 §5.2）。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from enterprise_agent.runtime.run.models import RunStatus
from enterprise_agent.runtime.task.models import TaskStatus
from enterprise_agent.runtime.worker.lease_manager import LeaseGrant

__all__ = [
    "FakeCheckpointCoordinator",
    "FakeCheckpointReader",
    "FakeEventPort",
    "FakeExecutor",
    "FakeLeaseManager",
    "FakeMessageManager",
    "FakeRunManager",
    "FakeScope",
    "FakeSession",
    "FakeSessionRepository",
    "FakeTaskManager",
    "FakeTaskRepository",
    "make_lease_grant",
    "make_run_record",
    "make_task_record",
]


class FakeSavepoint:
    """假的 **SAVEPOINT** 上下文 —— 记录进入 / 提交 / 回滚。

    **为什么需要它** —— Worker 回写 assistant 消息时把它放进
    ``session.begin_nested()``（落库失败只回滚这一段，
    外层事务仍然可用）。单元层不连数据库，但**必须提供同形的形状**，
    否则「落库失败不改终态」那条路径根本走不到。
    """

    def __init__(self, session: FakeSession) -> None:
        self._session = session

    async def __aenter__(self) -> None:
        """进入保存点 —— 记录一次。"""
        self._session.savepoints.append("begin")
        return None

    async def __aexit__(self, exc_type: object, *exc_info: object) -> bool:
        """退出保存点 —— 异常时记回滚，**不吞异常**。"""
        self._session.savepoints.append("rollback" if exc_type else "commit")
        return False


class FakeSession:
    """假的 ``AsyncSession`` —— 只提供 Worker 写入路径用到的形状。"""

    def __init__(self) -> None:
        #: SAVEPOINT 的进出记录 —— 供断言「消息落在保存点里」。
        self.savepoints: list[str] = []

    def begin_nested(self) -> FakeSavepoint:
        """开启一个保存点（与 ``AsyncSession.begin_nested`` 同形）。"""
        return FakeSavepoint(self)


class FakeScope:
    """假的**会话作用域** —— 每次进入产出一个占位会话。

    **只提供形状** —— 单元用例不碰数据库；事务边界由集成层承担。
    """

    def __init__(self) -> None:
        self.entered = 0
        #: 本作用域产出的会话 —— 供断言 SAVEPOINT 的进出。
        self.sessions: list[FakeSession] = []

    def __call__(self) -> FakeScope:
        """作为作用域工厂使用（与 ``SessionScope`` 同形）。"""
        return self

    async def __aenter__(self) -> FakeSession:
        """进入作用域 —— 计数一次并产出会话。"""
        self.entered += 1
        会话 = FakeSession()
        self.sessions.append(会话)
        return 会话

    async def __aexit__(self, *exc_info: object) -> bool:
        """退出作用域 —— 不吞异常。"""
        return False


@dataclass
class FakeTaskRepository:
    """假的任务仓储 —— 按 ``task_id`` 返回预设的 Task 行。"""

    tasks: dict[uuid.UUID, Any] = field(default_factory=dict)

    async def find_by_id(self, session: object, task_id: uuid.UUID) -> Any:
        """返回预设的 Task 行；不存在返回 ``None``。"""
        return self.tasks.get(task_id)


class FakeSessionRepository:
    """假的会话仓储 —— 返回预设的会话行（带 ``thread_id``）。

    **为什么需要它** —— Worker 执行时反查 ``agent_session.thread_id``
    （Checkpointer 的线程）；单元层不连数据库，用同形替身即可。
    """

    def __init__(self, *, thread_id: uuid.UUID | None = None) -> None:
        self.thread_id = thread_id or uuid.uuid4()
        self.查找次数 = 0

    async def find_by_id(self, session: object, session_id: uuid.UUID) -> Any:
        """返回一条带 ``thread_id`` 的假会话记录。"""
        self.查找次数 += 1

        from enterprise_agent.runtime.session.repository import SessionRecord

        return SessionRecord(
            id=session_id,
            tenant_id=uuid.uuid4(),
            thread_id=self.thread_id,
            title=None,
            created_by=None,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )


class _假检查点元组:
    """假的 checkpoint 元组 —— 只带 ``config``（``RunnableConfig`` 形状）。"""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config


class FakeCheckpointReader:
    """假的 Checkpointer 读取口 —— 返回一个**可配的** checkpoint 元组。

    **为什么要有它** —— Worker 登记引用时读的是「**Checkpointer 里实际
    存在的**」checkpoint id（规格 §10.4）；替身要能返回**指定的** id，
    才能断言「登记的是读回来的那个」。
    """

    def __init__(self, *, checkpoint_id: str = "cp-1", namespace: str = "") -> None:
        self.checkpoint_id = checkpoint_id
        self.namespace = namespace
        self.读取次数 = 0
        self.读取的配置: list[Any] = []

    async def aget_tuple(self, config: Any) -> Any:
        """返回构造时指定的 checkpoint 元组。"""
        self.读取次数 += 1
        self.读取的配置.append(config)
        return _假检查点元组(
            {
                "configurable": {
                    "thread_id": "thread-1",
                    "checkpoint_ns": self.namespace,
                    "checkpoint_id": self.checkpoint_id,
                }
            }
        )


@dataclass
class FakeCheckpointCoordinator:
    """假的 Checkpoint 引用协调器 —— 记录登记调用。"""

    register_calls: list[dict[str, Any]] = field(default_factory=list)
    error: Exception | None = None

    async def register_reference(self, **kwargs: Any) -> Any:
        """记录一次登记；``error`` 非空时抛出它。"""
        self.register_calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return None


@dataclass
class FakeEventPort:
    """假的 ``EventPort`` —— 记录发布调用；可配置为「发布失败」。

    **事件是观测数据** —— 发布失败**不该**让执行失败；这个替身让
    「发布失败」那条路径可测。
    """

    error: Exception | None = None
    publish_calls: list[dict[str, Any]] = field(default_factory=list)

    async def publish(
        self,
        task_id: str,
        event_type: str,
        payload: dict[str, Any] | None,
        run_id: str | None = None,
    ) -> Any:
        """记录一次发布；``error`` 非空时抛出它。"""
        self.publish_calls.append(
            {
                "task_id": task_id,
                "event_type": event_type,
                "payload": payload,
                "run_id": run_id,
            }
        )
        if self.error is not None:
            raise self.error
        return None


@dataclass
class FakeRunManager:
    """假的 Run 编排器 —— 记录调用，返回预设的 Run 行。"""

    run: Any = None
    ensure_run_calls: list[dict[str, Any]] = field(default_factory=list)
    transition_calls: list[dict[str, Any]] = field(default_factory=list)
    #: 推进 Run 状态时抛出的异常（模拟「别人抢先」）。
    transition_error: Exception | None = None

    async def ensure_run(
        self,
        session: object,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        attempt: int,
        **kwargs: Any,
    ) -> Any:
        """记录一次幂等建 Run 的调用，返回预设的 Run 行。"""
        self.ensure_run_calls.append(
            {"tenant_id": tenant_id, "task_id": task_id, "attempt": attempt}
        )
        return self.run

    async def transition_run(self, session: object, **kwargs: Any) -> Any:
        """记录一次状态推进；``transition_error`` 非空时抛出它。"""
        if self.transition_error is not None:
            raise self.transition_error
        self.transition_calls.append(kwargs)
        return self.run


@dataclass
class FakeTaskManager:
    """假的 Task 编排器 —— 记录调用。"""

    transition_calls: list[dict[str, Any]] = field(default_factory=list)
    #: 推进 Task 状态时抛出的异常（模拟「别人抢先」）。
    transition_error: Exception | None = None

    async def transition_task(self, session: object, **kwargs: Any) -> Any:
        """记录一次状态推进；``transition_error`` 非空时抛出它。"""
        if self.transition_error is not None:
            raise self.transition_error
        self.transition_calls.append(kwargs)
        return None


@dataclass
class FakeLeaseManager:
    """假的租约编排器 —— 记录调用，返回预设的判定结果。"""

    grant: LeaseGrant | None = None
    valid: bool = True
    released: list[tuple[uuid.UUID, int]] = field(default_factory=list)

    async def acquire(self, session: object, **kwargs: Any) -> LeaseGrant:
        """返回预设的租约凭证。"""
        assert self.grant is not None, "测试替身未预设租约凭证"
        return self.grant

    async def renew(self, session: object, lease_id: uuid.UUID, **kwargs: Any) -> bool:
        """续租 —— 返回预设的判定结果。"""
        return self.valid

    async def release(
        self, session: object, lease_id: uuid.UUID, *, fencing_token: int
    ) -> bool:
        """释放 —— 记录一次释放。"""
        self.released.append((lease_id, fencing_token))
        return True

    async def is_valid(self, session: object, lease_id: uuid.UUID, **kwargs: Any) -> bool:
        """有效性判定 —— 返回预设的结果。"""
        return self.valid


@dataclass
class FakeExecutor:
    """假的执行入口 —— 记录调用，可指定抛错与**耗时**。

    **``delay_seconds`` 的用途** —— 验证「执行中取消」那条路径：
    执行必须**慢到**取消感知来得及生效，否则执行会先完成、
    取消就永远轮不到（单元层不跑真模型，这是唯一的可控手段）。
    """

    answer: str = "测试答复"
    error: Exception | None = None
    delay_seconds: float = 0.0
    calls: list[tuple[Any, str]] = field(default_factory=list)

    async def execute(self, context: Any, query: str) -> str:
        """记录一次执行；``error`` 非空时抛出它；``delay_seconds`` 让它变慢。"""
        self.calls.append((context, query))
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.error is not None:
            raise self.error
        return self.answer


@dataclass
class FakeMessageManager:
    """假的消息编排器 —— 记录追加调用，可指定抛错。

    **落库失败的可控性** —— ``error`` 非空时抛它，用来验证
    「消息落库失败**不改** Task 终态」那条口径（规格 D20）。
    """

    error: Exception | None = None
    append_calls: list[dict[str, Any]] = field(default_factory=list)

    async def append_message(self, session: Any, **kwargs: Any) -> Any:
        """记录一次追加；``error`` 非空时抛出它。"""
        self.append_calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return _假消息记录(id=uuid.uuid4(), kwargs=kwargs)


class _假消息记录:
    """假的消息记录 —— 只带标识符（Worker 只用它填事件载荷）。"""

    def __init__(self, *, id: uuid.UUID, kwargs: dict[str, Any]) -> None:
        self.id = id
        self.kwargs = kwargs


def make_lease_grant(
    *,
    lease_id: uuid.UUID | None = None,
    fencing_token: int = 1,
    worker_id: uuid.UUID | None = None,
) -> LeaseGrant:
    """构造一份租约凭证。

    :param lease_id: 租约标识；缺省随机生成。
    :param fencing_token: 执行权令牌。
    :param worker_id: 持有者 Worker 标识；缺省随机生成。
    :return: 租约凭证。
    """
    return LeaseGrant(
        lease_id=lease_id or uuid.uuid4(),
        fencing_token=fencing_token,
        worker_id=worker_id or uuid.uuid4(),
        expires_at=datetime.now(UTC),
    )


def make_task_record(
    *,
    tenant_id: uuid.UUID | None = None,
    session_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    query: str = "查询付款记录",
    status: str = TaskStatus.QUEUED.value,
) -> Any:
    """构造一份 Task 领域值对象。

    :param tenant_id: 租户标识。
    :param session_id: 会话标识。
    :param user_id: 用户标识。
    :param query: 用户输入文本（落进 ``input_payload``）。
    :param status: 任务状态。
    :return: Task 领域值对象。
    """
    from enterprise_agent.runtime.task.repository import TaskRecord

    return TaskRecord(
        id=uuid.uuid4(),
        tenant_id=tenant_id or uuid.uuid4(),
        session_id=session_id or uuid.uuid4(),
        user_id=user_id or uuid.uuid4(),
        status=status,
        input_payload={"query": query},
        config_snapshot_id=uuid.uuid4(),
        error_code=None,
        error_message=None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        completed_at=None,
        idempotency_key=None,
    )


def make_run_record(
    *,
    task_id: uuid.UUID | None = None,
    tenant_id: uuid.UUID | None = None,
    status: str = RunStatus.PENDING.value,
) -> Any:
    """构造一份 Run 领域值对象。

    :param task_id: 所属 Task 标识。
    :param tenant_id: 租户标识。
    :param status: 执行状态。
    :return: Run 领域值对象。
    """
    from enterprise_agent.runtime.run.repository import RunRecord

    return RunRecord(
        id=uuid.uuid4(),
        tenant_id=tenant_id or uuid.uuid4(),
        task_id=task_id or uuid.uuid4(),
        attempt=1,
        status=status,
        worker_id=None,
        config_revision_id=None,
        error_code=None,
        error_message=None,
        started_at=None,
        finished_at=None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
