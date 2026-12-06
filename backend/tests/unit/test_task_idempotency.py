"""``TaskManager.create_task`` 的**业务幂等**单元测试
（Phase 2.0 前置 · ADR-0035 · 票据 EA-2P0-T04）。

覆盖 ADR-0035 D1 ~ D4 的全部语义：

1. **无幂等键** → 不启用去重，每次新建；
2. **命中既有 Task** → **返回既有 Task**，不新建、不报错；
3. **命中但属于另一个会话** → 抛 ``TaskIdempotencyConflictError``；
4. **并发窗口**（先查未命中 → 插入撞唯一约束 → 再查命中）→ 返回既有 Task，
   且 INSERT 发生在 **SAVEPOINT** 内；
5. **撞约束却读不回** → 领域异常（不是裸 ``IntegrityError``）；
6. **撞别的完整性故障** → 原样抛出（不掩盖真实故障）。

**为什么用假仓储而不是真数据库** —— 本文件测的是**协调逻辑**
（两级保护、会话校验、异常翻译）；数据层的唯一约束由集成测试覆盖。
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.errors import TaskIdempotencyConflictError
from enterprise_agent.runtime.task.manager import TaskManager
from enterprise_agent.runtime.task.repository import TaskRecord

pytestmark = pytest.mark.unit

#: ``(tenant_id, idempotency_key)`` 的唯一约束名 —— 与 ORM / DDL 逐字一致。
唯一约束名 = "agent_task_tenant_id_idempotency_key_key"


class 假诊断:
    """模拟 psycopg 的 ``diag`` —— 只带 ``constraint_name``。"""

    def __init__(self, constraint_name: str) -> None:
        self.constraint_name = constraint_name


class 假驱动异常(Exception):
    """模拟 psycopg 的驱动异常 —— 带 ``diag.constraint_name``。"""

    def __init__(self, constraint_name: str) -> None:
        super().__init__(constraint_name)
        self.diag = 假诊断(constraint_name)


class 假会话:
    """写路径会话的最小替身 —— 只提供 ``begin_nested()``（SAVEPOINT）。"""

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


def _造Task记录(
    *,
    任务标识: uuid.UUID | None = None,
    租户标识: uuid.UUID | None = None,
    会话标识: uuid.UUID | None = None,
    幂等键: str | None = None,
) -> TaskRecord:
    """造一条 Task 记录（只填 Manager 会读到的字段）。"""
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
        idempotency_key=幂等键,
    )


class 假Task仓储:
    """``TaskRepository`` 的最小替身 —— 只实现 Manager 用到的那两个方法。

    **状态是有意的** —— 「先查未命中 → 插入撞约束 → 再查命中」这条并发
    路径必须**真的**跑到，否则用例会因「先查抢先命中」而**假绿**。
    """

    def __init__(self) -> None:
        self.已建: list[TaskRecord] = []
        #: 按 ``(tenant_id, idempotency_key)`` 索引的既有 Task。
        self.既有: dict[tuple[uuid.UUID, str], TaskRecord] = {}
        #: **第一次** ``find_by_idempotency_key`` 返回 ``None``（模拟并发窗口）。
        self.先查未命中 = False
        self.已查过 = False
        #: 非空时 ``create`` 抛 ``IntegrityError``（模拟撞唯一约束）。
        self.撞约束: str | None = None
        #: 每次 ``create`` 发生时的**保存点深度** —— 断言 INSERT 在 SAVEPOINT 内。
        self.保存点深度: list[int] = []

    async def find_by_idempotency_key(
        self, session: Any, tenant_id: uuid.UUID, idempotency_key: str
    ) -> TaskRecord | None:
        if self.先查未命中 and not self.已查过:
            self.已查过 = True
            return None
        return self.既有.get((tenant_id, idempotency_key))

    async def create(
        self,
        session: Any,
        *,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        user_id: uuid.UUID,
        input_payload: dict[str, Any],
        config_snapshot_id: uuid.UUID,
        idempotency_key: str | None = None,
    ) -> TaskRecord:
        self.保存点深度.append(getattr(session, "保存点深度", 0))
        if self.撞约束 is not None:
            raise IntegrityError("INSERT", {}, 假驱动异常(self.撞约束))
        记录 = _造Task记录(
            租户标识=tenant_id,
            会话标识=session_id,
            幂等键=idempotency_key,
        )
        self.已建.append(记录)
        if idempotency_key is not None:
            self.既有[(tenant_id, idempotency_key)] = 记录
        return 记录


def _造管理器(仓储: 假Task仓储) -> TaskManager:
    """装配一个 TaskManager（注入替身仓储）。"""
    return TaskManager(tasks=仓储)  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# 组 1 · 无幂等键
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_无幂等键时不去重() -> None:
    """``idempotency_key=None`` ⇒ **不启用**去重，每次都新建。"""
    仓储 = 假Task仓储()
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, 假会话())

    第一次 = await 管理器.create_task(
        会话,
        tenant_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
    )
    第二次 = await 管理器.create_task(
        会话,
        tenant_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
    )

    assert 第一次.id != 第二次.id
    assert len(仓储.已建) == 2


# --------------------------------------------------------------------------------------
# 组 2 · 幂等命中
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_命中既有Task时返回既有行且不新建() -> None:
    """同一 ``(tenant_id, key)`` 再次登记 ⇒ **返回既有 Task**，不新建。"""
    仓储 = 假Task仓储()
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, 假会话())
    租户 = uuid.uuid4()
    业务会话 = uuid.uuid4()
    键 = "submit-1"

    第一次 = await 管理器.create_task(
        会话,
        tenant_id=租户,
        session_id=业务会话,
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )
    第二次 = await 管理器.create_task(
        会话,
        tenant_id=租户,
        session_id=业务会话,
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )

    assert 第二次.id == 第一次.id
    assert len(仓储.已建) == 1, "幂等命中不得新建 Task"


@pytest.mark.asyncio
async def test_不同租户同一键互不影响() -> None:
    """幂等键作用域**含** ``tenant_id`` —— 不同租户用同一个键互不相干。"""
    仓储 = 假Task仓储()
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, 假会话())
    键 = "submit-1"

    甲 = await 管理器.create_task(
        会话,
        tenant_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )
    乙 = await 管理器.create_task(
        会话,
        tenant_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )

    assert 甲.id != 乙.id
    assert len(仓储.已建) == 2


@pytest.mark.asyncio
async def test_命中但属于另一个会话时抛冲突异常() -> None:
    """同一键但 ``session_id`` 不同 ⇒ 抛 ``TaskIdempotencyConflictError``。

    **静默放行不可接受** —— 那会让第二次提交的消息落到第一个会话的 Task 里，
    用户在自己的会话里看不到那条消息（ADR-0035 D4）。
    """
    仓储 = 假Task仓储()
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, 假会话())
    租户 = uuid.uuid4()
    键 = "submit-1"

    await 管理器.create_task(
        会话,
        tenant_id=租户,
        session_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key=键,
    )

    with pytest.raises(TaskIdempotencyConflictError) as 异常信息:
        await 管理器.create_task(
            会话,
            tenant_id=租户,
            session_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            input_payload={},
            config_snapshot_id=uuid.uuid4(),
            idempotency_key=键,
        )

    assert 异常信息.value.code == "TASK_IDEMPOTENCY_CONFLICT"
    assert 异常信息.value.details["reason"] == "SESSION_MISMATCH"
    assert 异常信息.value.details["idempotency_key"] == 键


# --------------------------------------------------------------------------------------
# 组 3 · 并发窗口与异常翻译
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_撞唯一约束后读回既有Task() -> None:
    """并发窗口：插入撞唯一约束 → 回滚到 SAVEPOINT → 同事务内读回既有行。

    撞约束**不是错误**，是「已经有人建过了」的正常结果（ADR-0035 D3）。
    """
    仓储 = 假Task仓储()
    仓储.先查未命中 = True
    仓储.撞约束 = 唯一约束名
    既有 = _造Task记录(租户标识=uuid.uuid4(), 幂等键="submit-1")
    # **预置**既有行 —— 模拟「并发窗口里另一个请求刚建过」。
    仓储.既有[(既有.tenant_id, "submit-1")] = 既有
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, 假会话())
    租户 = 既有.tenant_id

    视图 = await 管理器.create_task(
        会话,
        tenant_id=租户,
        session_id=既有.session_id,
        user_id=uuid.uuid4(),
        input_payload={},
        config_snapshot_id=uuid.uuid4(),
        idempotency_key="submit-1",
    )

    assert 视图.id == 既有.id, "撞约束后必须读回既有行，而不是报错"
    assert 仓储.保存点深度 == [1], (
        f"INSERT 必须发生在 SAVEPOINT 内（深度应为 1）：{仓储.保存点深度}"
    )


@pytest.mark.asyncio
async def test_撞约束却读不回时抛领域异常() -> None:
    """撞唯一约束却**读不回**既有行 ⇒ 领域异常（不是裸 ``IntegrityError``）。

    裸 ``IntegrityError`` 穿出 Runtime 层 = 上层拿到基础设施层的异常类型。
    """
    仓储 = 假Task仓储()
    仓储.撞约束 = 唯一约束名
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, 假会话())

    with pytest.raises(TaskIdempotencyConflictError) as 异常信息:
        await 管理器.create_task(
            会话,
            tenant_id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            input_payload={},
            config_snapshot_id=uuid.uuid4(),
            idempotency_key="submit-1",
        )

    assert 异常信息.value.details["reason"] == "REFERENCE_UNREADABLE"
    assert isinstance(异常信息.value.__cause__, IntegrityError), (
        "原始 IntegrityError 必须以 __cause__ 保留（诊断链不得丢）"
    )


@pytest.mark.asyncio
async def test_撞其它完整性故障时原样抛出() -> None:
    """撞**别的**完整性故障（外键违规等）⇒ 原样抛 ``IntegrityError``。

    把所有完整性故障一律翻译成「重复登记」会**掩盖真实故障**（ADR-0035 D3）。
    """
    仓储 = 假Task仓储()
    仓储.撞约束 = "agent_task_session_id_fkey"
    管理器 = _造管理器(仓储)
    会话 = cast(AsyncSession, 假会话())

    with pytest.raises(IntegrityError):
        await 管理器.create_task(
            会话,
            tenant_id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            input_payload={},
            config_snapshot_id=uuid.uuid4(),
            idempotency_key="submit-1",
        )
