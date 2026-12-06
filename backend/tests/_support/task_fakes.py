"""Task 仓储与写会话的**测试替身**（Phase 2.0b · 切片 B · EA-2B0-T11）。

**为什么抽到这里** —— 同一批替身被两个测试文件用到：

* ``tests/unit/test_task_idempotency.py`` —— 测 ``create_task`` 的
  **业务幂等**（先查 → 撞约束 → SAVEPOINT → 再查）；
* ``tests/unit/test_task_outbox_producer.py`` —— 测 ``create_task`` 的
  **生产者侧**（同事务登记 Outbox 事件）。

两份实现各写一遍就是两处会漂移的副本（第 2 轮审查已就「假端口重复定义」
提过一次同类问题）。

**替身替的是什么** —— 只替**仓储的存取行为**；唯一约束、事务边界、
SAVEPOINT 的真实语义由**真实 PostgreSQL** 承担
（``tests/integration/database/test_runtime_managers.py``）。
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError

from enterprise_agent.runtime.task.repository import TaskRecord

__all__ = [
    "FakeTaskRepository",
    "FakeWriteSession",
    "make_task_record",
]


class FakeDiagnostic:
    """模拟 psycopg 的 ``diag`` —— 只带 ``constraint_name``。"""

    def __init__(self, constraint_name: str) -> None:
        self.constraint_name = constraint_name


class FakeDriverError(Exception):
    """模拟 psycopg 的驱动异常 —— 带 ``diag.constraint_name``。"""

    def __init__(self, constraint_name: str) -> None:
        super().__init__(constraint_name)
        self.diag = FakeDiagnostic(constraint_name)


class FakeWriteSession:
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


def make_task_record(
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


class FakeTaskRepository:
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
            raise IntegrityError("INSERT", {}, FakeDriverError(self.撞约束))
        记录 = make_task_record(
            租户标识=tenant_id,
            会话标识=session_id,
            幂等键=idempotency_key,
        )
        self.已建.append(记录)
        if idempotency_key is not None:
            self.既有[(tenant_id, idempotency_key)] = 记录
        return 记录
