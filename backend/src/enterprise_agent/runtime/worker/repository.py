"""``runtime.worker`` / ``runtime.worker_lease`` 的 Repository
（Phase 0.5C-01 · EA-05C01-T06 · Issue #22）。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**。

**``fencing_token`` 的取值**：模型上**不设** ``server_default``
（DDL 事实）—— 序列 ``runtime.fencing_token_seq`` 由**写入方显式**
``nextval`` 取值。本模块提供 :func:`next_fencing_token` 作为唯一的
取值入口（保证全局单调递增、无读-改-写竞争），但**取值与写入分离**：
Repository 不代业务方决定何时取号。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository, affected_rows
from enterprise_agent.runtime.worker.models import Worker, WorkerLease, WorkerStatus

__all__ = [
    "WorkerLeaseRecord",
    "WorkerLeaseRepository",
    "WorkerRecord",
    "WorkerRepository",
    "next_fencing_token",
]

#: ``fencing_token`` 的序列名（DDL：``runtime.fencing_token_seq``）。
FENCING_TOKEN_SEQUENCE = "runtime.fencing_token_seq"


@dataclass(frozen=True)
class WorkerRecord:
    """Worker 实例的领域值对象。"""

    id: uuid.UUID
    pool_type: str
    instance_id: str
    hostname: str | None
    status: str
    max_concurrency: int | None
    capabilities: dict[str, Any] | None
    started_at: datetime
    last_heartbeat_at: datetime
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class WorkerLeaseRecord:
    """Worker 租约的领域值对象。"""

    id: uuid.UUID
    tenant_id: uuid.UUID
    worker_id: uuid.UUID
    task_id: uuid.UUID
    run_id: uuid.UUID | None
    fencing_token: int
    heartbeat_at: datetime
    expires_at: datetime
    acquired_at: datetime
    released_at: datetime | None
    created_at: datetime


def _to_worker_record(obj: Worker) -> WorkerRecord:
    """ORM 对象 → 领域值对象。"""
    return WorkerRecord(
        id=obj.id,
        pool_type=obj.pool_type,
        instance_id=obj.instance_id,
        hostname=obj.hostname,
        status=obj.status,
        max_concurrency=obj.max_concurrency,
        capabilities=obj.capabilities,
        started_at=obj.started_at,
        last_heartbeat_at=obj.last_heartbeat_at,
        created_at=obj.created_at,
        updated_at=obj.updated_at,
    )


def _to_lease_record(obj: WorkerLease) -> WorkerLeaseRecord:
    """ORM 对象 → 领域值对象。"""
    return WorkerLeaseRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        worker_id=obj.worker_id,
        task_id=obj.task_id,
        run_id=obj.run_id,
        fencing_token=obj.fencing_token,
        heartbeat_at=obj.heartbeat_at,
        expires_at=obj.expires_at,
        acquired_at=obj.acquired_at,
        released_at=obj.released_at,
        created_at=obj.created_at,
    )


class WorkerRepository(Repository[Worker, WorkerRecord]):
    """Worker 仓储。"""

    model = Worker
    entity_name = "Worker"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_worker_record``）。"""
        super().__init__(_to_worker_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        pool_type: str,
        instance_id: str,
        hostname: str | None = None,
        max_concurrency: int | None = None,
        capabilities: dict[str, Any] | None = None,
    ) -> WorkerRecord:
        """登记一个 Worker（**不提交**）。"""
        obj = Worker(
            pool_type=pool_type,
            instance_id=instance_id,
            hostname=hostname,
            max_concurrency=max_concurrency,
            capabilities=capabilities,
            status=WorkerStatus.IDLE.value,
        )
        session.add(obj)
        await session.flush()
        return _to_worker_record(obj)

    async def find_by_instance_id(
        self, session: AsyncSession, instance_id: str
    ) -> WorkerRecord | None:
        """按 ``instance_id`` 查找 Worker（该列唯一）。"""
        result = await session.execute(
            select(Worker).where(Worker.instance_id == instance_id)
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_worker_record(obj)

    async def heartbeat(
        self, session: AsyncSession, worker_id: uuid.UUID, *, at: datetime
    ) -> bool:
        """更新心跳时间 —— 由**受影响行数**判定成败。

        **不实现**心跳超时的失联判定（属 Lease / Heartbeat 业务逻辑，
        本阶段只提供数据访问）。
        """
        result = await session.execute(
            update(Worker).where(Worker.id == worker_id).values(last_heartbeat_at=at)
        )
        return affected_rows(result) == 1

    async def update_status(
        self, session: AsyncSession, worker_id: uuid.UUID, *, to_status: str
    ) -> bool:
        """条件更新 Worker 状态 —— 由**受影响行数**判定成败。"""
        result = await session.execute(
            update(Worker).where(Worker.id == worker_id).values(status=to_status)
        )
        return affected_rows(result) == 1

    async def list_by_heartbeat_before(
        self, session: AsyncSession, *, heartbeat_before: datetime, limit: int = 100
    ) -> list[WorkerRecord]:
        """列出**心跳超期**的 Worker（按心跳时间排序）。

        **失联回收的入口查询**（Phase 2.0d · ADR-0044 D16）——
        批量回收「别人」的失联 Worker 是切片 D 的事；切片 B 只做
        **进程内自判**（判自己失联）。

        **阈值由调用方给** —— 取**租约时长**（``EA_WORKER_LEASE_TTL_SECONDS``），
        与失联判定**同一口径**（不另立阈值）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param heartbeat_before: 失联判据 —— ``last_heartbeat_at`` 早于此刻。
        :param limit: 本批最多取多少条。
        :return: 心跳超期的 Worker（按心跳时间升序 —— 最失联的在前）。
        """
        result = await session.execute(
            select(Worker)
            .where(Worker.last_heartbeat_at < heartbeat_before)
            .order_by(Worker.last_heartbeat_at, Worker.id)
            .limit(limit)
        )
        return [_to_worker_record(row) for row in result.scalars().all()]

    async def mark_lost(
        self, session: AsyncSession, worker_id: uuid.UUID
    ) -> bool:
        """把 Worker 行标为 ``LOST``（**幂等**）。

        **幂等** —— 重复标记**不报错**，受影响行数照样是 1
        （``status`` 被写成同一个值）；「已标记过」不算失败。

        **条件更新** —— 只在「当前不是 ``LOST``」时改；
        已 ``LOST`` 的行**不动**（受影响行数 0 ⇒ 返回 ``False``）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param worker_id: 目标 Worker。
        :return: 本次**真的**改动了状态返回 ``True``；已是 ``LOST`` 返回 ``False``。
        """
        result = await session.execute(
            update(Worker)
            .where(Worker.id == worker_id, Worker.status != WorkerStatus.LOST.value)
            .values(status=WorkerStatus.LOST.value)
        )
        return affected_rows(result) == 1


class WorkerLeaseRepository(Repository[WorkerLease, WorkerLeaseRecord]):
    """Worker 租约仓储。"""

    model = WorkerLease
    entity_name = "Worker 租约"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_lease_record``）。"""
        super().__init__(_to_lease_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        worker_id: uuid.UUID,
        task_id: uuid.UUID,
        fencing_token: int,
        expires_at: datetime,
        run_id: uuid.UUID | None = None,
    ) -> WorkerLeaseRecord:
        """新建租约（**不提交**）。

        ``fencing_token`` 由调用方用 :func:`next_fencing_token` 取得后显式传入 ——
        模型上**没有**默认值，数据库也不兜底。
        """
        obj = WorkerLease(
            tenant_id=tenant_id,
            worker_id=worker_id,
            task_id=task_id,
            run_id=run_id,
            fencing_token=fencing_token,
            expires_at=expires_at,
        )
        session.add(obj)
        await session.flush()
        return _to_lease_record(obj)

    async def renew(
        self,
        session: AsyncSession,
        lease_id: uuid.UUID,
        *,
        fencing_token: int,
        expires_at: datetime,
        heartbeat_at: datetime,
    ) -> bool:
        """续租 —— **带 fencing_token 校验**的条件更新。

        **过期 Worker 不得续租**（CLAUDE.md §5.9）：``fencing_token``
        不匹配说明本 Worker 的租约代次已过期，受影响行数为 ``0``，
        调用方据此判定续租失败。

        **已过期的租约也不得续租** —— 条件里带
        ``expires_at > heartbeat_at``：续租就是「复活」，
        让一个已经失权的 Worker 重新拿到执行权，正是 fencing token
        要防的事。

        **过期判定写在 UPDATE 的 WHERE 里**（而不是先读后判）——
        条件更新是原子的，「先读后写」在两者之间留出竞态窗口：
        读的时候还没过期，写的时候已经过期了。
        """
        result = await session.execute(
            update(WorkerLease)
            .where(
                WorkerLease.id == lease_id,
                WorkerLease.fencing_token == fencing_token,
                WorkerLease.released_at.is_(None),
                WorkerLease.expires_at > heartbeat_at,
            )
            .values(expires_at=expires_at, heartbeat_at=heartbeat_at)
        )
        return affected_rows(result) == 1

    async def release(
        self, session: AsyncSession, lease_id: uuid.UUID, *, fencing_token: int
    ) -> bool:
        """释放租约 —— **带 fencing_token 校验**的条件更新。"""
        result = await session.execute(
            update(WorkerLease)
            .where(
                WorkerLease.id == lease_id,
                WorkerLease.fencing_token == fencing_token,
                WorkerLease.released_at.is_(None),
            )
            .values(released_at=datetime.now(UTC))
        )
        return affected_rows(result) == 1

    async def list_preemptable_by_task(
        self,
        session: AsyncSession,
        *,
        task_id: uuid.UUID,
        current_run_id: uuid.UUID | None,
    ) -> list[WorkerLeaseRecord]:
        """列出同一 Task 上**可被本次申请作废**的活跃租约。

        **判据 = 「是不是同一次执行的竞争者」** —— 同一个 Run 上的多条
        租约是**竞争**关系（谁执行由 Run 状态机的条件更新裁决，规格 §9.4），
        **不可作废**；属于**别的 Run**（或未绑定 Run）的租约是**前任 attempt
        的遗留**，新 attempt 接管该 Task 时必须作废（规格 §10.3）。

        **``current_run_id`` 为 ``None``** —— 调用方是**整个 Task 的接管**
        （尚未绑定具体 Run），该 Task 上的全部活跃租约都作废。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param task_id: 被占用的 Task。
        :param current_run_id: 本次占用的 Run；``None`` 表示 Task 级接管。
        :return: 租约记录列表。
        """
        conditions = [
            WorkerLease.task_id == task_id,
            WorkerLease.released_at.is_(None),
        ]
        if current_run_id is not None:
            # 同 Run 的租约**保留**（竞争关系，仲裁点是 Run 状态机）；
            # 其余（别的 Run / 未绑定 Run）**可作废**（接管语义）。
            conditions.append(
                or_(
                    WorkerLease.run_id.is_(None),
                    WorkerLease.run_id != current_run_id,
                )
            )
        result = await session.execute(select(WorkerLease).where(*conditions))
        return [_to_lease_record(obj) for obj in result.scalars().all()]

    async def list_active_by_worker(
        self, session: AsyncSession, worker_id: uuid.UUID
    ) -> list[WorkerLeaseRecord]:
        """列出 Worker 的**未释放**租约。"""
        result = await session.execute(
            select(WorkerLease)
            .where(WorkerLease.worker_id == worker_id, WorkerLease.released_at.is_(None))
            .order_by(WorkerLease.fencing_token)
        )
        return [_to_lease_record(row) for row in result.scalars().all()]

    async def has_valid_lease(
        self,
        session: AsyncSession,
        *,
        task_id: uuid.UUID,
        now: datetime | None = None,
    ) -> bool:
        """该 Task 上是否存在**有效租约**（= 当前还有没有人持有执行权）。

        **「有效」的定义**（Phase 2.0d · ADR-0044 D6）——
        存在 ``released_at IS NULL AND expires_at > <参考时刻>`` 的租约行。

        **不是「租约未过期」** —— 优雅停机时 Worker 在 ``finally`` 里
        **正常释放**了租约 ⇒ ``released_at`` **非空**但 ``expires_at``
        **仍在未来**。按「未过期」判 ⇒ **漏掉整整一类**。

        **参考时刻可注入** —— 判定方（恢复扫描器）把「停滞判定」与
        「租约有效性判定」放在**同一个参考时刻**上：两个判据用两个时钟
        ⇒ 边界上的 Task 会被**判出自相矛盾**的结果（按时刻 A 算它停滞
        超期，按时刻 B 算它还有有效租约）。``now`` 让调用方**注入**
        同一个时刻（测试可注入固定值）；``None`` 时取当前时刻。

        **时钟口径与租约写入侧一致** —— 租约的 ``expires_at`` 由
        ``LeaseManager`` 按**应用侧**时钟写入（``datetime.now(UTC)``），
        本方法也按应用侧时钟比较 ⇒ 写与读**同一个钟**（混用数据库
        ``now()`` 会引入两个节点的时钟偏差）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param task_id: 目标 Task。
        :param now: 参考时刻；``None`` 时取当前时刻。
        :return: 有有效租约返回 ``True``。
        """
        moment = now if now is not None else datetime.now(UTC)
        result = await session.execute(
            select(WorkerLease.id)
            .where(
                WorkerLease.task_id == task_id,
                WorkerLease.released_at.is_(None),
                WorkerLease.expires_at > moment,
            )
            .limit(1)
        )
        return result.scalar_one_or_none() is not None


async def next_fencing_token(session: AsyncSession) -> int:
    """从序列 ``runtime.fencing_token_seq`` 取下一个 fencing token。

    **必须由写入方显式调用**（模型与 DDL 都**没有**默认值）：
    序列保证全局单调递增且无读-改-写竞争 —— 若由应用层「查最大值 + 1」
    取号，并发下必然产生重复。

    :param session: 外部传入的会话。
    :return: 新的 fencing token。
    """
    result = await session.execute(
        text(f"SELECT nextval('{FENCING_TOKEN_SEQUENCE}')")
    )
    return int(result.scalar_one())
