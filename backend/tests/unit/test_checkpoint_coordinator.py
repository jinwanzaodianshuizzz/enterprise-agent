"""``CheckpointCoordinator`` 的单元测试
（Phase 2.0A · EA-2A0-T08 · 规格 §13 / §11）。

覆盖票据 §6 的单元测试要求：

1. **受控接口面** —— 三个方法与 :class:`CheckpointRefPort` 的签名一致，
   登记 / 列出 / 按 checkpoint 查找三条路径都可用；
2. **租户归属由 ``task_id`` 反查** —— 落库用的 ``tenant_id`` 来自 Task 行，
   **不接受调用方传入**（规格 §11.3.1）；
3. **``thread_id`` 一致性校验** —— 与 ``agent_session.thread_id`` 不一致时
   **拒绝登记**（规格 §13.4）；
4. **源码级契约** —— 零 Checkpointer 依赖、零 Graph State 字段、
   不开事务、入参无租户 / 会话标识。

**为什么用假仓储而不是真数据库** —— 本文件测的是**协调器自身的决策**
（反查、校验、转换），数据存取由集成测试覆盖。假仓储记录调用参数，
断言落在「仓储收到了什么」这个可观察面上，不触碰协调器内部实现。
"""

from __future__ import annotations

import ast
import inspect
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.exc import IntegrityError

from enterprise_agent.runtime.checkpoint.coordinator import CheckpointCoordinator
from enterprise_agent.runtime.checkpoint.repository import (
    CheckpointRefRecord,
    CheckpointRefRepository,
    CheckpointRunRefRecord,
    CheckpointRunRefRepository,
)
from enterprise_agent.runtime.ports.checkpoint_port import (
    CheckpointReferenceError,
    CheckpointRefInfo,
    CheckpointRefPort,
)
from enterprise_agent.runtime.run.repository import RunRecord, RunRepository
from enterprise_agent.runtime.session.repository import SessionRecord, SessionRepository
from enterprise_agent.runtime.task.repository import TaskRecord, TaskRepository
from enterprise_agent.shared.exceptions import ResourceNotFoundError

pytestmark = pytest.mark.unit

# --------------------------------------------------------------------------------------
# 测试替身
# --------------------------------------------------------------------------------------


def _作用域(会话: Any = None) -> Any:
    """造一个「进入即产出会话」的异步作用域（``async with`` 可用）。"""

    @asynccontextmanager
    async def _进入() -> Any:
        yield 会话

    return _进入


class 假会话:
    """写路径会话的最小替身 —— 只提供 ``begin_nested()``（SAVEPOINT）。

    **为什么需要它** —— 幂等登记必须在 **SAVEPOINT** 里插入：PostgreSQL
    撞唯一约束会把整个事务置为 failed，回滚到保存点才能在**同一事务**里
    读回既有行。协调器只用到 ``begin_nested()`` 这一个会话能力
    （外层事务由注入方划定）。
    """

    def __init__(self) -> None:
        self.保存点深度 = 0

    def begin_nested(self) -> Any:
        """开一个保存点（替身不做真实回滚 —— 单测只关心控制流）。"""

        @asynccontextmanager
        async def _进入() -> Any:
            self.保存点深度 += 1
            try:
                yield self
            finally:
                self.保存点深度 -= 1

        return _进入()


class 假Task仓储:
    """``TaskRepository`` 的最小替身 —— 只实现协调器用到的那一个方法。"""

    def __init__(self, 记录: TaskRecord | None) -> None:
        self.记录 = 记录
        self.查询: list[uuid.UUID] = []

    async def find_by_id(self, session: Any, entity_id: uuid.UUID) -> TaskRecord | None:
        self.查询.append(entity_id)
        return self.记录


class 假Session仓储:
    """``SessionRepository`` 的最小替身。"""

    def __init__(self, 记录: SessionRecord | None) -> None:
        self.记录 = 记录
        self.查询: list[uuid.UUID] = []

    async def find_by_id(self, session: Any, entity_id: uuid.UUID) -> SessionRecord | None:
        self.查询.append(entity_id)
        return self.记录


class _假诊断:
    """模拟 psycopg 的 ``diag`` —— 只带 ``constraint_name``。"""

    def __init__(self, constraint_name: str) -> None:
        self.constraint_name = constraint_name


class _假驱动异常(Exception):
    """模拟 psycopg 的驱动异常 —— 带 ``diag.constraint_name``。"""

    def __init__(self, constraint_name: str) -> None:
        super().__init__(constraint_name)
        self.diag = _假诊断(constraint_name)


class 假Run仓储:
    """``RunRepository`` 的最小替身。

    **支持多条 Run** —— 解耦之后「另一个 Run 登记同一个 checkpoint」
    是**正常路径**（ADR-0036 D2），用例需要同时存在两条 Run。
    """

    def __init__(self, 记录: RunRecord | None, *其它: RunRecord) -> None:
        self.记录们: list[RunRecord] = [记录] if 记录 is not None else []
        self.记录们.extend(其它)
        self.查询: list[uuid.UUID] = []

    async def find_by_id(self, session: Any, entity_id: uuid.UUID) -> RunRecord | None:
        self.查询.append(entity_id)
        for 记录 in self.记录们:
            if 记录.id == entity_id:
                return 记录
        return None


class 假引用仓储:
    """``CheckpointRefRepository`` 的最小替身 —— 记录落库参数。

    ``撞约束`` 非空时，``create`` 抛 ``IntegrityError``（模拟重复登记撞
    ``(thread_id, checkpoint_id)`` 唯一约束）。
    """

    def __init__(self) -> None:
        self.创建参数: list[dict[str, Any]] = []
        self.已创建: list[CheckpointRefRecord] = []
        self.按Checkpoint: CheckpointRefRecord | None = None
        self.撞约束: str | None = None
        #: **第一次** ``find_by_checkpoint`` 返回 ``None`` —— 模拟并发窗口：
        #: 先查未命中 → 插入 → 撞唯一约束 → 再查命中。
        self.先查未命中 = False
        self.已查过 = False
        #: 每次 ``create`` 发生时的**保存点深度** —— 用来断言 INSERT
        #: 确实发生在 SAVEPOINT **内**（深度 1）。
        self.保存点深度: list[int] = []

    async def create(
        self,
        session: Any,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        thread_id: uuid.UUID,
        checkpoint_id: str,
        checkpoint_ns: str | None = None,
        checkpoint_metadata: dict[str, Any] | None = None,
    ) -> CheckpointRefRecord:
        self.保存点深度.append(getattr(session, "保存点深度", 0))
        self.创建参数.append(
            {
                "tenant_id": tenant_id,
                "task_id": task_id,
                "thread_id": thread_id,
                "checkpoint_id": checkpoint_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_metadata": checkpoint_metadata,
            }
        )
        if self.撞约束 is not None:
            raise IntegrityError(
                "INSERT", {}, _假驱动异常(self.撞约束)
            )
        记录 = _造引用记录(
            tenant_id=tenant_id,
            task_id=task_id,
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            checkpoint_ns=checkpoint_ns,
            checkpoint_metadata=checkpoint_metadata,
        )
        self.已创建.append(记录)
        return 记录

    async def list_by_ids(
        self, session: Any, ref_ids: list[uuid.UUID]
    ) -> list[CheckpointRefRecord]:
        return [记录 for 记录 in self.已创建 if 记录.id in ref_ids]

    async def find_by_checkpoint(
        self, session: Any, thread_id: uuid.UUID, checkpoint_id: str
    ) -> CheckpointRefRecord | None:
        if self.先查未命中 and not self.已查过:
            self.已查过 = True
            return None
        记录 = self.按Checkpoint
        if 记录 is None:
            return None
        if 记录.thread_id != thread_id or 记录.checkpoint_id != checkpoint_id:
            return None
        return 记录


class 假关联仓储:
    """``CheckpointRunRefRepository`` 的最小替身 —— 记录关联行。

    **为什么需要** —— 解耦之后「引用 ↔ Run」是**多对多**关系，
    关联行有自己的仓储（ADR-0036 D1 / D8）。
    """

    def __init__(self) -> None:
        self.已创建: list[CheckpointRunRefRecord] = []
        #: 预先置入的关联行（按 ``(checkpoint_ref_id, run_id)`` 索引）。
        self.关联: dict[tuple[uuid.UUID, uuid.UUID], CheckpointRunRefRecord] = {}
        self.撞约束: str | None = None
        self.保存点深度: list[int] = []

    async def create(
        self,
        session: Any,
        *,
        checkpoint_ref_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> CheckpointRunRefRecord:
        self.保存点深度.append(getattr(session, "保存点深度", 0))
        if self.撞约束 is not None:
            raise IntegrityError("INSERT", {}, _假驱动异常(self.撞约束))
        记录 = CheckpointRunRefRecord(
            id=uuid.uuid4(),
            checkpoint_ref_id=checkpoint_ref_id,
            run_id=run_id,
            created_at=datetime.now(UTC),
        )
        self.已创建.append(记录)
        self.关联[(checkpoint_ref_id, run_id)] = 记录
        return 记录

    async def find_by_ref_and_run(
        self, session: Any, checkpoint_ref_id: uuid.UUID, run_id: uuid.UUID
    ) -> CheckpointRunRefRecord | None:
        return self.关联.get((checkpoint_ref_id, run_id))

    async def list_by_ref(
        self, session: Any, checkpoint_ref_id: uuid.UUID
    ) -> list[CheckpointRunRefRecord]:
        return [
            记录
            for 记录 in self.已创建
            if 记录.checkpoint_ref_id == checkpoint_ref_id
        ]

    async def list_ref_ids_by_run(
        self, session: Any, run_id: uuid.UUID
    ) -> list[uuid.UUID]:
        return [记录.checkpoint_ref_id for 记录 in self.已创建 if 记录.run_id == run_id]


def _造Task记录(
    *,
    任务标识: uuid.UUID | None = None,
    租户标识: uuid.UUID | None = None,
    会话标识: uuid.UUID | None = None,
) -> TaskRecord:
    """造一条 Task 记录（只填协调器会读到的字段）。"""
    时刻 = datetime.now(UTC)
    return TaskRecord(
        id=任务标识 or uuid.uuid4(),
        tenant_id=租户标识 or uuid.uuid4(),
        session_id=会话标识 or uuid.uuid4(),
        user_id=uuid.uuid4(),
        status="QUEUED",
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        error_code=None,
        error_message=None,
        created_at=时刻,
        updated_at=时刻,
        completed_at=None,
        idempotency_key=None,
    )


def _造Session记录(*, 会话标识: uuid.UUID, 线程标识: uuid.UUID) -> SessionRecord:
    """造一条会话记录。"""
    时刻 = datetime.now(UTC)
    return SessionRecord(
        id=会话标识,
        tenant_id=uuid.uuid4(),
        thread_id=线程标识,
        title=None,
        created_by=None,
        created_at=时刻,
        updated_at=时刻,
    )


def _造Run记录(
    *,
    task: TaskRecord,
    run_id: uuid.UUID | None = None,
    租户标识: uuid.UUID | None = None,
) -> RunRecord:
    """造一条 Run 记录（默认**属于**给定的 Task 且同租户）。"""
    时刻 = datetime.now(UTC)
    return RunRecord(
        id=run_id or uuid.uuid4(),
        tenant_id=租户标识 or task.tenant_id,
        task_id=task.id,
        attempt=1,
        status="PENDING",
        worker_id=None,
        config_revision_id=None,
        error_code=None,
        error_message=None,
        started_at=None,
        finished_at=None,
        created_at=时刻,
        updated_at=时刻,
    )


def _造引用记录(
    *,
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    thread_id: uuid.UUID,
    checkpoint_id: str,
    checkpoint_ns: str | None = None,
    checkpoint_metadata: dict[str, Any] | None = None,
) -> CheckpointRefRecord:
    """造一条引用记录（**不含** ``run_id`` —— 解耦后引用行不带它）。"""
    return CheckpointRefRecord(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        task_id=task_id,
        thread_id=thread_id,
        checkpoint_id=checkpoint_id,
        checkpoint_ns=checkpoint_ns,
        checkpoint_metadata=checkpoint_metadata,
        created_at=datetime.now(UTC),
    )


def _造协调器(
    *,
    task: TaskRecord | None,
    会话: SessionRecord | None,
    run: RunRecord | None = None,
    引用仓储: 假引用仓储 | None = None,
    关联仓储: 假关联仓储 | None = None,
    其它runs: tuple[RunRecord, ...] = (),
) -> tuple[CheckpointCoordinator, 假引用仓储]:
    """装配一个协调器（注入替身仓储）。

    ``run`` 缺省时**按 task 造一条合法 Run**（同租户、同 task）——
    协调器会校验 Run 与 Task 的归属关系，默认给合法的那些，用例需要
    越界时显式传入自己的 Run。
    """
    引用 = 引用仓储 or 假引用仓储()
    if run is None and task is not None:
        run = _造Run记录(task=task)
    协调器 = CheckpointCoordinator(
        write_scope=_作用域(假会话()),
        read_scope=_作用域(假会话()),
        # 替身与真实仓储**鸭子类型兼容**（只用协调器真正调用的那几个方法），
        # 这里用 cast 表达「类型上按仓储对待」—— 生产代码的类型标注与三个
        # Manager 保持一致（收具体仓储类型，不为测试另开 Protocol）。
        refs=cast(CheckpointRefRepository, 引用),
        run_refs=cast(CheckpointRunRefRepository, 关联仓储 or 假关联仓储()),
        tasks=cast(TaskRepository, 假Task仓储(task)),
        agent_sessions=cast(SessionRepository, 假Session仓储(会话)),
        runs=cast(RunRepository, 假Run仓储(run, *其它runs)),
    )
    return 协调器, 引用


# --------------------------------------------------------------------------------------
# 组 1 · 受控接口面
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("方法名", ["register_reference", "list_by_run", "find_by_checkpoint"])
def test_实现Port的全部方法(方法名: str) -> None:
    """协调器实现 ``CheckpointRefPort`` 的**全部**方法（不多不少）。"""
    assert hasattr(CheckpointCoordinator, 方法名)
    assert callable(getattr(CheckpointCoordinator, 方法名))


@pytest.mark.parametrize("方法名", ["register_reference", "list_by_run", "find_by_checkpoint"])
def test_方法签名与Port一致(方法名: str) -> None:
    """协调器方法与协议方法的**参数名逐一相同** —— 实现方不得改签名。

    参数名是契约的一部分：Harness 按关键字调用时，改名即破坏跨层契约。
    """
    端口参数 = list(inspect.signature(getattr(CheckpointRefPort, 方法名)).parameters)
    实现参数 = [
        名
        for 名, 参数 in inspect.signature(getattr(CheckpointCoordinator, 方法名)).parameters.items()
        if 参数.kind
        not in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        )
    ]

    assert 实现参数 == 端口参数, (
        f"{方法名} 的参数与 CheckpointRefPort 不一致："
        f"实现 {实现参数}，协议 {端口参数}"
    )


@pytest.mark.asyncio
async def test_登记引用返回引用视图() -> None:
    """登记成功后返回**不可变**的引用视图，**逐字段**与落库内容一致。"""
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    协调器, 引用 = _造协调器(task=任务, 会话=会话, run=run)

    视图 = await 协调器.register_reference(
        task_id=str(任务.id),
        run_id=str(run.id),
        thread_id=str(会话.thread_id),
        checkpoint_id="cp-1",
        checkpoint_ns="ns",
        metadata={"attempt": 1},
    )

    assert isinstance(视图, CheckpointRefInfo)
    # 逐字段断言（DTO ↔ Record 转换字段无遗漏）—— 含 ``id``。
    assert len(引用.已创建) == 1
    assert 视图.id == str(引用.已创建[0].id)
    assert 视图.task_id == str(任务.id)
    assert 视图.run_id == str(run.id)
    assert 视图.thread_id == str(会话.thread_id)
    assert 视图.checkpoint_id == "cp-1"
    assert 视图.checkpoint_ns == "ns"
    assert 视图.metadata == {"attempt": 1}
    # 落库内容与视图一致 —— 视图不是「另一份真相」。
    assert len(引用.创建参数) == 1
    assert 引用.创建参数[0]["checkpoint_id"] == "cp-1"
    assert 引用.创建参数[0]["checkpoint_ns"] == "ns"
    assert 引用.创建参数[0]["checkpoint_metadata"] == {"attempt": 1}
    assert 引用.创建参数[0]["thread_id"] == 会话.thread_id


@pytest.mark.asyncio
async def test_按Run列出引用() -> None:
    """按 ``run_id`` 列出引用，返回 ports 层视图（逐字段）。

    **实现改走关联表**（ADR-0036 D6）—— 引用行不再持有 ``run_id``，
    「某个 Run 的引用」= 关联表里该 Run 的关联行所指的那些引用行。
    """
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    关联仓储 = 假关联仓储()
    协调器, 引用 = _造协调器(task=任务, 会话=会话, run=run, 关联仓储=关联仓储)
    记录 = _造引用记录(
        tenant_id=任务.tenant_id,
        task_id=任务.id,
        thread_id=会话.thread_id,
        checkpoint_id="cp-1",
        checkpoint_ns="ns",
        checkpoint_metadata={"attempt": 1},
    )
    引用.已创建.append(记录)
    await 关联仓储.create(
        假会话(), checkpoint_ref_id=记录.id, run_id=run.id
    )

    视图们 = await 协调器.list_by_run(run_id=str(run.id))

    assert len(视图们) == 1
    视图 = 视图们[0]
    assert 视图.id == str(记录.id)
    assert 视图.task_id == str(记录.task_id)
    assert 视图.run_id == str(run.id)
    assert 视图.thread_id == str(记录.thread_id)
    assert 视图.checkpoint_id == "cp-1"
    assert 视图.checkpoint_ns == "ns"
    assert 视图.metadata == {"attempt": 1}


@pytest.mark.asyncio
async def test_按Checkpoint查找引用命中与未命中() -> None:
    """按 ``(thread_id, checkpoint_id)`` 查找 —— 命中返回视图（逐字段），未命中返回 ``None``。"""
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    记录 = _造引用记录(
        tenant_id=任务.tenant_id,
        task_id=任务.id,
        thread_id=会话.thread_id,
        checkpoint_id="cp-1",
    )
    引用 = 假引用仓储()
    引用.按Checkpoint = 记录
    关联仓储 = 假关联仓储()
    await 关联仓储.create(
        假会话(), checkpoint_ref_id=记录.id, run_id=run.id
    )
    协调器, 引用 = _造协调器(
        task=任务, 会话=会话, run=run, 引用仓储=引用, 关联仓储=关联仓储
    )

    命中 = await 协调器.find_by_checkpoint(
        thread_id=str(会话.thread_id), checkpoint_id="cp-1"
    )
    未命中 = await 协调器.find_by_checkpoint(
        thread_id=str(会话.thread_id), checkpoint_id="cp-不存在"
    )

    assert 命中 is not None
    assert 命中.id == str(记录.id)
    assert 命中.task_id == str(记录.task_id)
    assert 命中.run_id == str(run.id)
    assert 命中.thread_id == str(记录.thread_id)
    assert 命中.checkpoint_id == "cp-1"
    assert 命中.checkpoint_ns == 记录.checkpoint_ns
    assert 命中.metadata == 记录.checkpoint_metadata
    assert 未命中 is None


# --------------------------------------------------------------------------------------
# 组 2 · 租户归属与 thread_id 一致性（规格 §11.3.1 / §13.4）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_租户归属由task_id反查() -> None:
    """落库用的 ``tenant_id`` 来自 Task 行 —— 调用方无从干预。"""
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    协调器, 引用 = _造协调器(task=任务, 会话=会话, run=run)

    await 协调器.register_reference(
        task_id=str(任务.id),
        run_id=str(run.id),
        thread_id=str(会话.thread_id),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    assert 引用.创建参数[0]["tenant_id"] == 任务.tenant_id


def test_登记入参不含租户与会话标识() -> None:
    """``register_reference`` 的入参**没有** ``tenant_id`` / ``session_id``。

    规格 §11.3.1：Ports 不传租户身份 —— 租户归属由实现方从 ``task_id`` 反查。
    入参一旦出现 ``tenant_id``，跨租户写入就重新变成「调用方可以填的字段」。
    """
    参数 = inspect.signature(CheckpointCoordinator.register_reference).parameters

    assert "tenant_id" not in 参数
    assert "session_id" not in 参数
    assert "fencing_token" not in 参数


@pytest.mark.asyncio
async def test_thread_id与会话不一致时拒绝登记() -> None:
    """``thread_id`` 与 ``agent_session.thread_id`` 不一致 → 拒绝登记且不落库。"""
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    协调器, 引用 = _造协调器(task=任务, 会话=会话, run=run)

    with pytest.raises(CheckpointReferenceError) as 异常信息:
        await 协调器.register_reference(
            task_id=str(任务.id),
            run_id=str(run.id),
            thread_id=str(uuid.uuid4()),  # 另一个会话的线程
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    assert 异常信息.value.code == "CHECKPOINT_REFERENCE_INVALID"
    assert 异常信息.value.details["reason"] == "THREAD_MISMATCH"
    assert 引用.创建参数 == [], "校验失败时不得落库"


@pytest.mark.asyncio
async def test_run不属于该任务时拒绝登记() -> None:
    """``run_id`` 属于**别的任务** → 拒绝登记且不落库。

    外键只保证「run 存在」，不保证「run 属于这个 task」—— 不校验的话，
    落库行的租户取自 task、``run_id`` 却指向别的租户，「租户归属钉死在
    数据本身」的承诺就只钉了一半（规格 §11.3.1）。
    """
    任务 = _造Task记录()
    别的任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=别的任务)  # 属于别的任务
    协调器, 引用 = _造协调器(task=任务, 会话=会话, run=run)

    with pytest.raises(CheckpointReferenceError) as 异常信息:
        await 协调器.register_reference(
            task_id=str(任务.id),
            run_id=str(run.id),
            thread_id=str(会话.thread_id),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    assert 异常信息.value.details["reason"] == "RUN_TASK_MISMATCH"
    assert 引用.创建参数 == [], "校验失败时不得落库"


@pytest.mark.asyncio
async def test_run不属于该租户时拒绝登记() -> None:
    """``run_id`` 与 Task **不同租户** → 拒绝登记（跨租户关联被挡）。"""
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务, 租户标识=uuid.uuid4())  # 另一个租户
    协调器, 引用 = _造协调器(task=任务, 会话=会话, run=run)

    with pytest.raises(CheckpointReferenceError):
        await 协调器.register_reference(
            task_id=str(任务.id),
            run_id=str(run.id),
            thread_id=str(会话.thread_id),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    assert 引用.创建参数 == []


@pytest.mark.asyncio
async def test_重复登记先查命中返回既有行() -> None:
    """重复登记（同 Task 同 Run）→ **返回既有行**，不报错、不再插入。

    幂等登记的第一级保护：**先查** ``(thread_id, checkpoint_id)``，
    命中即返回既有行（覆盖绝大多数重试，无异常开销）。
    """
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    引用仓储 = 假引用仓储()
    既有 = _造引用记录(
        tenant_id=任务.tenant_id,
        task_id=任务.id,
        thread_id=会话.thread_id,
        checkpoint_id="cp-1",
    )
    引用仓储.按Checkpoint = 既有
    协调器, _ = _造协调器(task=任务, 会话=会话, run=run, 引用仓储=引用仓储)

    视图 = await 协调器.register_reference(
        task_id=str(任务.id),
        run_id=str(run.id),
        thread_id=str(会话.thread_id),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    assert 视图.id == str(既有.id)
    assert 引用仓储.创建参数 == [], "先查命中时不得再插入"


@pytest.mark.asyncio
async def test_撞唯一约束后读回既有行() -> None:
    """并发窗口：插入撞唯一约束 → 回滚到 SAVEPOINT → 同事务内读回既有行。

    幂等登记的第二级保护：**撞约束读回**（规格 §10.2 同一手法）——
    撞约束**不是错误**，是「已经有人建过了」的正常结果。

    **替身必须是有状态的** —— 先查**未命中**（模拟并发窗口里另一个请求
    刚建过），插入才真的发生、才真的撞约束、再查才命中；
    否则「先查」会抢先命中，这条路径**一次都没跑到**（假绿）。
    """
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    引用仓储 = 假引用仓储()
    引用仓储.先查未命中 = True
    引用仓储.撞约束 = "execution_checkpoint_ref_thread_id_checkpoint_id_key"
    既有 = _造引用记录(
        tenant_id=任务.tenant_id,
        task_id=任务.id,
        thread_id=会话.thread_id,
        checkpoint_id="cp-1",
    )
    引用仓储.按Checkpoint = 既有
    协调器, _ = _造协调器(task=任务, 会话=会话, run=run, 引用仓储=引用仓储)

    视图 = await 协调器.register_reference(
        task_id=str(任务.id),
        run_id=str(run.id),
        thread_id=str(会话.thread_id),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    assert 视图.id == str(既有.id), "撞约束后必须读回既有行，而不是报错"
    assert len(引用仓储.创建参数) == 1, "先查未命中时必须真的插入一次"
    assert 引用仓储.保存点深度 == [1], (
        f"INSERT 必须发生在 SAVEPOINT 内（深度应为 1）：{引用仓储.保存点深度}"
    )


@pytest.mark.asyncio
async def test_跨Run复用同一个checkpoint不再冲突() -> None:
    """同一 ``(thread_id, checkpoint_id)`` 被**另一个 Run** 登记 → **允许**。

    **引用与 Run 已解耦**（ADR-0036 D2）—— 引用行不再持有 ``run_id``，
    跨 Run 复用只**补一条关联行**，**不是冲突**。

    这正是**故障恢复**的动作：新 Run 接着旧 Run 的进度继续。
    旧口径（按 Run 冲突）是切片 A 的挂账项，本用例是它的**反向**断言。
    """
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    别的run = _造Run记录(task=任务)
    引用仓储 = 假引用仓储()
    既有 = _造引用记录(
        tenant_id=任务.tenant_id,
        task_id=任务.id,
        thread_id=会话.thread_id,
        checkpoint_id="cp-1",
    )
    引用仓储.按Checkpoint = 既有
    关联仓储 = 假关联仓储()
    协调器, _ = _造协调器(
        task=任务,
        会话=会话,
        run=run,
        引用仓储=引用仓储,
        关联仓储=关联仓储,
        其它runs=(别的run,),
    )

    视图 = await 协调器.register_reference(
        task_id=str(任务.id),
        run_id=str(别的run.id),
        thread_id=str(会话.thread_id),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    assert 视图.id == str(既有.id), "跨 Run 复用必须复用同一个引用行"
    assert 引用仓储.创建参数 == [], "跨 Run 复用不得新建引用行"
    assert len(关联仓储.已创建) == 1, "跨 Run 复用必须补一条关联行"
    assert 关联仓储.已创建[0].checkpoint_ref_id == 既有.id
    assert 关联仓储.已创建[0].run_id == 别的run.id


@pytest.mark.asyncio
async def test_跨Run复用重复登记同一Run是幂等的() -> None:
    """同一个 Run 重复登记同一个 checkpoint → 关联行**不重复**插入。"""
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    引用仓储 = 假引用仓储()
    既有 = _造引用记录(
        tenant_id=任务.tenant_id,
        task_id=任务.id,
        thread_id=会话.thread_id,
        checkpoint_id="cp-1",
    )
    引用仓储.按Checkpoint = 既有
    关联仓储 = 假关联仓储()
    协调器, _ = _造协调器(
        task=任务, 会话=会话, run=run, 引用仓储=引用仓储, 关联仓储=关联仓储
    )

    await 协调器.register_reference(
        task_id=str(任务.id),
        run_id=str(run.id),
        thread_id=str(会话.thread_id),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    assert len(关联仓储.已创建) == 1
    # 再登记一次 —— 关联行已存在，不得重复插入。
    await 协调器.register_reference(
        task_id=str(任务.id),
        run_id=str(run.id),
        thread_id=str(会话.thread_id),
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )
    assert len(关联仓储.已创建) == 1, "同一 (引用, Run) 关联不得重复插入"


@pytest.mark.asyncio
async def test_撞约束但读不回既有行时抛领域异常() -> None:
    """撞唯一约束却**读不回**既有行 → 领域异常（不是裸 ``IntegrityError``）。

    裸 ``IntegrityError`` 穿出 Ports 边界 = Harness 拿到基础设施层的异常
    类型（ADR-0033 D3）—— 原始异常以 ``from`` 链保留在日志里。
    """
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    引用仓储 = 假引用仓储()
    引用仓储.撞约束 = "execution_checkpoint_ref_thread_id_checkpoint_id_key"
    协调器, _ = _造协调器(task=任务, 会话=会话, run=run, 引用仓储=引用仓储)

    with pytest.raises(CheckpointReferenceError) as 异常信息:
        await 协调器.register_reference(
            task_id=str(任务.id),
            run_id=str(run.id),
            thread_id=str(会话.thread_id),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    assert 异常信息.value.details["reason"] == "DUPLICATE_REFERENCE"
    assert isinstance(异常信息.value.__cause__, IntegrityError), (
        "原始 IntegrityError 必须以 __cause__ 保留（诊断链不得丢）"
    )


@pytest.mark.asyncio
async def test_读回的行指向另一个任务时抛领域异常() -> None:
    """**读回路径**上的跨任务冲突 → 领域异常（不是幂等命中）。

    与「先查命中」路径的冲突判定是**两处**调用点 —— 读回路径同样要挡住
    「同一幂等键指向另一个任务」。

    **跨任务才是冲突** —— 恢复流程按 Task 找引用；拿到别的任务的进度，
    比跨 Run 复用严重得多（ADR-0036 D2）。
    """
    任务 = _造Task记录()
    别的任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    引用仓储 = 假引用仓储()
    引用仓储.先查未命中 = True
    引用仓储.撞约束 = "execution_checkpoint_ref_thread_id_checkpoint_id_key"
    引用仓储.按Checkpoint = _造引用记录(
        tenant_id=别的任务.tenant_id,
        task_id=别的任务.id,
        thread_id=会话.thread_id,
        checkpoint_id="cp-1",
    )
    协调器, _ = _造协调器(task=任务, 会话=会话, run=run, 引用仓储=引用仓储)

    with pytest.raises(CheckpointReferenceError) as 异常信息:
        await 协调器.register_reference(
            task_id=str(任务.id),
            run_id=str(run.id),
            thread_id=str(会话.thread_id),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    assert 异常信息.value.details["reason"] == "DUPLICATE_REFERENCE"


@pytest.mark.asyncio
async def test_先查命中但属于另一个任务时抛领域异常() -> None:
    """「先查命中」路径上的跨任务冲突 → 领域异常。

    与 :func:`test_读回的行指向另一个任务时抛领域异常` 是**两处**调用点。
    """
    任务 = _造Task记录()
    别的任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    引用仓储 = 假引用仓储()
    引用仓储.按Checkpoint = _造引用记录(
        tenant_id=别的任务.tenant_id,
        task_id=别的任务.id,
        thread_id=会话.thread_id,
        checkpoint_id="cp-1",
    )
    协调器, _ = _造协调器(task=任务, 会话=会话, run=run, 引用仓储=引用仓储)

    with pytest.raises(CheckpointReferenceError) as 异常信息:
        await 协调器.register_reference(
            task_id=str(任务.id),
            run_id=str(run.id),
            thread_id=str(会话.thread_id),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    assert 异常信息.value.details["reason"] == "DUPLICATE_REFERENCE"


@pytest.mark.asyncio
async def test_撞其它完整性约束时原样抛出() -> None:
    """撞**别的**完整性故障（外键违规等）→ 原样抛 ``IntegrityError``。

    把所有完整性故障一律翻译成「重复登记」会**掩盖真实故障**。
    """
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    引用仓储 = 假引用仓储()
    引用仓储.撞约束 = "execution_checkpoint_ref_task_id_fkey"
    协调器, _ = _造协调器(task=任务, 会话=会话, run=run, 引用仓储=引用仓储)

    with pytest.raises(IntegrityError):
        await 协调器.register_reference(
            task_id=str(任务.id),
            run_id=str(run.id),
            thread_id=str(会话.thread_id),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )


@pytest.mark.asyncio
async def test_run不存在时抛资源不存在() -> None:
    """``run_id`` 查不到 → ``ResourceNotFoundError``。"""
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    run = _造Run记录(task=任务)
    协调器, 引用 = _造协调器(task=任务, 会话=会话, run=run)

    with pytest.raises(ResourceNotFoundError):
        await 协调器.register_reference(
            task_id=str(任务.id),
            run_id=str(uuid.uuid4()),  # 不存在的 Run
            thread_id=str(会话.thread_id),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    assert 引用.创建参数 == []


@pytest.mark.asyncio
async def test_任务不存在时抛资源不存在() -> None:
    """``task_id`` 查不到 → ``ResourceNotFoundError``（可与数据库故障区分）。"""
    会话 = _造Session记录(会话标识=uuid.uuid4(), 线程标识=uuid.uuid4())
    协调器, 引用 = _造协调器(task=None, 会话=会话)

    with pytest.raises(ResourceNotFoundError):
        await 协调器.register_reference(
            task_id=str(uuid.uuid4()),
            run_id=str(uuid.uuid4()),
            thread_id=str(会话.thread_id),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )

    assert 引用.创建参数 == []


@pytest.mark.asyncio
async def test_非法标识符抛领域异常() -> None:
    """入参不是合法 UUID → 领域异常（不是裸 ``ValueError``）。"""
    任务 = _造Task记录()
    会话 = _造Session记录(会话标识=任务.session_id, 线程标识=uuid.uuid4())
    协调器, _ = _造协调器(task=任务, 会话=会话)

    with pytest.raises(CheckpointReferenceError):
        await 协调器.register_reference(
            task_id="不是-UUID",
            run_id=str(uuid.uuid4()),
            thread_id=str(会话.thread_id),
            checkpoint_id="cp-1",
            checkpoint_ns=None,
            metadata=None,
        )


# --------------------------------------------------------------------------------------
# 组 3 · 源码级契约
# --------------------------------------------------------------------------------------

#: 协调器源码路径。
协调器源码 = Path(inspect.getfile(CheckpointCoordinator))


def _导入的模块(源码: str) -> list[str]:
    """取出源码里的全部导入模块名（``ast`` 判定，不扫文本）。"""
    模块们: list[str] = []
    for 节点 in ast.walk(ast.parse(源码)):
        if isinstance(节点, ast.Import):
            模块们.extend(别名.name for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom) and 节点.level == 0 and 节点.module:
            模块们.append(节点.module)
    return 模块们


def test_零Checkpointer依赖() -> None:
    """协调器源码**零** Checkpointer / LangGraph 相关导入。

    规格 §13.1：Checkpointer 是切片 C 才引入的依赖；本切片**不引入**
    ``langgraph-checkpoint-postgres``，也不校验 Checkpointer 侧是否真有该
    checkpoint —— 那需要读 Checkpointer 的实际状态。
    """
    违规 = [
        模块
        for 模块 in _导入的模块(协调器源码.read_text(encoding="utf-8"))
        if "langgraph" in 模块 or "checkpointer" in 模块 or "checkpoint_postgres" in 模块
    ]

    assert 违规 == [], f"协调器不得依赖 Checkpointer 相关模块：{sorted(set(违规))}"


def test_不含GraphState字段() -> None:
    """引用视图**不含任何 Graph State 字段**（CLAUDE.md §5.3）。

    字段集是**精确比对**而不是「不含某些名字」—— 将来多出一个叫
    ``state`` 的字段同样会破坏「只存引用与执行元数据」的边界。
    """
    assert set(CheckpointRefInfo.__dataclass_fields__) == {
        "id",
        "task_id",
        "run_id",
        "thread_id",
        "checkpoint_id",
        "checkpoint_ns",
        "metadata",
    }


def test_读作用域必填且不回退到写作用域() -> None:
    """``read_scope`` **必填** —— 读路径不得回退到写作用域。

    回退会让读路径跑在写事务里，**结构上就有了提交能力**
    （ADR-0022 D4：读路径走 ``read_session``，绝不隐式提交）。
    """
    参数 = inspect.signature(CheckpointCoordinator.__init__).parameters

    assert "read_scope" in 参数
    assert 参数["read_scope"].default is inspect.Parameter.empty, (
        "read_scope 必须必填 —— 回退到 write_scope 会让读路径具备提交能力"
    )


def test_不调用事务控制方法() -> None:
    """协调器源码**不得**出现 ``begin()`` / ``commit()`` / ``rollback()``。

    事务边界由**注入的会话作用域**决定（组合层用基础设施层的
    ``transaction`` / ``read_session`` 构造），协调器自身不划事务。

    **``begin_nested()`` 不在此列** —— 它开的是**保存点**（SAVEPOINT），
    不是事务边界：外层事务仍由注入方划定。幂等登记**必须**用它 ——
    见 :func:`test_幂等登记在保存点内插入`。
    """
    命中 = [
        节点.func.attr
        for 节点 in ast.walk(ast.parse(协调器源码.read_text(encoding="utf-8")))
        if isinstance(节点, ast.Call)
        and isinstance(节点.func, ast.Attribute)
        and 节点.func.attr in {"begin", "commit", "rollback"}
    ]

    assert 命中 == [], f"协调器不得调用事务控制方法：{sorted(set(命中))}"


def test_幂等登记在保存点内插入() -> None:
    """幂等登记必须在 **SAVEPOINT** 里插入 —— 否则读不回既有行。

    PostgreSQL 撞唯一约束会把整个事务置为 failed；不回滚到保存点就
    无法在**同一事务**里继续「再查一次」（规格 §10.2）。
    """
    命中 = [
        节点.func.attr
        for 节点 in ast.walk(ast.parse(协调器源码.read_text(encoding="utf-8")))
        if isinstance(节点, ast.Call)
        and isinstance(节点.func, ast.Attribute)
        and 节点.func.attr == "begin_nested"
    ]

    assert 命中, "协调器必须在保存点内插入 —— 没有保存点就没有「撞约束读回」"


def test_不依赖harness与application() -> None:
    """``runtime/`` **零** ``import harness``，也不反向依赖 ``application``。"""
    违规 = [
        模块
        for 模块 in _导入的模块(协调器源码.read_text(encoding="utf-8"))
        if 模块.split(".", 1)[0] in {"harness", "application"}
    ]

    assert 违规 == [], f"协调器不得依赖 {sorted(set(违规))}"
