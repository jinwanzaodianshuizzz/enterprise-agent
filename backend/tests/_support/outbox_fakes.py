"""Outbox 仓储的**测试替身**（Phase 2.0b · 切片 B · EA-2B0-T11）。

**替的是什么** —— 只替**登记动作的记录**；唯一索引、部分索引、
事务边界由**真实 PostgreSQL** 承担
（``tests/integration/database/test_runtime_managers.py``）。

**为什么单独成文件** —— 假 Outbox 仓储被两个测试文件用到：

* ``tests/unit/test_task_outbox_producer.py`` —— 测生产者侧登记；
* ``tests/unit/test_task_idempotency.py`` —— 测幂等命中时**不发**第二条事件。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from enterprise_agent.runtime.outbox.repository import OutboxEventRecord

__all__ = ["FakeOutboxRepository"]


class FakeOutboxRepository:
    """``OutboxRepository`` 的最小替身 —— 记录每次 ``append``。"""

    def __init__(self) -> None:
        #: 已登记的事件（按登记顺序）。
        self.已登记: list[OutboxEventRecord] = []

    async def append(
        self,
        session: Any,
        *,
        tenant_id: uuid.UUID,
        aggregate_type: str,
        aggregate_id: uuid.UUID,
        event_type: str,
        routing_key: str,
        payload: dict[str, Any] | str,
        idempotency_key: str | None = None,
        message_version: int = 1,
        event_id: uuid.UUID | None = None,
    ) -> OutboxEventRecord:
        """记录一条待投递事件（**不提交** —— 替身没有事务概念）。"""
        记录 = OutboxEventRecord(
            id=event_id if event_id is not None else uuid.uuid4(),
            tenant_id=tenant_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            routing_key=routing_key,
            payload=payload,
            idempotency_key=idempotency_key,
            message_version=message_version,
            status="PENDING",
            publish_attempt=0,
            last_error=None,
            next_attempt_at=None,
            published_at=None,
            created_at=datetime.now(UTC),
        )
        self.已登记.append(记录)
        return 记录
