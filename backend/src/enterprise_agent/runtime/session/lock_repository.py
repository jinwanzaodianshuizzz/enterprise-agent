"""``runtime.session_lock`` 的 Repository（Phase 2.0A · EA-2A0-T04 · 规格 §8）。

**锁语义**（规格 §8.1 ~ §8.4）：

* **获取** —— 只 ``INSERT``，靠**部分唯一索引**冲突判定「已有活动锁」；
* **过期锁可抢占** —— 撞索引后做一次**条件 UPDATE**（``expires_at < now()``），
  抢占时**换新的** ``fencing_token``（旧持有者令牌失效）；
* **释放** —— 条件更新置 ``released_at``，**校验持有者**；受影响行数为 0
  视为「已释放」，**幂等不报错**。

**明确不做「先查后写」** —— 「查不到活动锁 → 插入」存在检查与写入之间的竞态
窗口（规格 §8.2）。本模块的获取路径**只有 INSERT**，冲突由数据库唯一索引裁决。

**为什么需要 SAVEPOINT** —— PostgreSQL 里唯一索引冲突会让**整个事务**进入
failed 状态：后续语句一律报 ``current transaction is aborted``，除非回滚到
某个 SAVEPOINT。因此 ``INSERT`` 放在 ``session.begin_nested()`` 里，撞索引后
SAVEPOINT 自动回滚，**同一次调用**才能继续执行抢占用的条件 UPDATE。

SAVEPOINT **不改变事务边界** —— 提交 / 回滚仍由调用方决定
（ADR-0023 D3：Repository 接收外部传入的会话、自身不开事务、不提交）。

**``fencing_token`` 的取值** —— 一律走
:func:`enterprise_agent.runtime.worker.repository.next_fencing_token`
（``SELECT nextval('runtime.fencing_token_seq')``），**不自造序列**
（全局单调递增是旧持有者令牌失效的前提）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.repository import Repository, affected_rows
from enterprise_agent.runtime.errors import SessionLockedError
from enterprise_agent.runtime.session.models import SessionLock
from enterprise_agent.runtime.worker.repository import next_fencing_token

__all__ = ["SessionLockRecord", "SessionLockRepository"]


@dataclass(frozen=True)
class SessionLockRecord:
    """会话锁的领域值对象。"""

    id: uuid.UUID
    tenant_id: uuid.UUID
    session_id: uuid.UUID
    task_id: uuid.UUID | None
    run_id: uuid.UUID | None
    fencing_token: int | None
    acquired_at: datetime
    expires_at: datetime
    released_at: datetime | None


def _to_record(obj: SessionLock) -> SessionLockRecord:
    """ORM 对象 → 领域值对象。"""
    return SessionLockRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        session_id=obj.session_id,
        task_id=obj.task_id,
        run_id=obj.run_id,
        fencing_token=obj.fencing_token,
        acquired_at=obj.acquired_at,
        expires_at=obj.expires_at,
        released_at=obj.released_at,
    )


def _holder_conditions(
    *, run_id: uuid.UUID | None, task_id: uuid.UUID | None
) -> tuple[ColumnElement[bool], ...]:
    """构造持有者匹配条件（规格 §8.3）。

    **以 ``run_id`` 为主** —— ``run_id`` 可空时才用 ``task_id``：

    * 给了 ``run_id`` → 匹配 ``run_id``（Run 是更细的持有者粒度）；
    * 只给了 ``task_id`` → 匹配 ``task_id`` **且** 行上的 ``run_id IS NULL``
      （锁已归属某个 Run 时，Task 粒度的持有者**无权**释放它）。

    **必须提供至少一个持有者标识** —— 否则释放会退化成「按 session 乱释放」，
    正是「旧持有者误伤新持有者」要防的场景（规格 §8.3）。

    :param run_id: 持有者 Run 标识 —— 可空。
    :param task_id: 持有者 Task 标识 —— 可空。
    :return: 可直接喂给 ``where()`` 的条件元组。
    :raises ValueError: 两个标识都没给 —— 无法校验持有者。
    """
    if run_id is not None:
        return (SessionLock.run_id == run_id,)
    if task_id is not None:
        return (SessionLock.task_id == task_id, SessionLock.run_id.is_(None))
    raise ValueError("必须提供持有者标识（run_id 或 task_id）—— 否则无法校验持有者")


class SessionLockRepository(Repository[SessionLock, SessionLockRecord]):
    """会话锁仓储。"""

    model = SessionLock
    entity_name = "会话锁"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_record``）。"""
        super().__init__(_to_record)

    async def acquire(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        expires_at: datetime,
        task_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
    ) -> SessionLockRecord:
        """获取会话锁 —— **只 INSERT**，撞唯一索引才走抢占路径。

        流程（规格 §8.2 / §8.4）：

        1. ``INSERT`` 一行活动锁（``released_at IS NULL``）；
        2. 撞 ``uq_session_lock_session_id_where_released_is_null``
           → 说明该 Session 已有活动锁；
        3. 条件 ``UPDATE`` 抢占**已过期**的活动锁（同时换新
           ``fencing_token``）；
        4. 抢不到 → 抛 :class:`SessionLockedError`。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :param session_id: 会话标识 —— 锁的唯一键维度。
        :param expires_at: 过期时刻。
        :param task_id: 持有者 Task 标识 —— 可空。
        :param run_id: 持有者 Run 标识 —— 可空。
        :return: 活动锁的领域值对象。
        :raises SessionLockedError: 锁被他人持有且未过期，抢占失败。
        """
        try:
            # SAVEPOINT：撞唯一索引后 PostgreSQL 会把整个事务置为 failed，
            # 回滚到 SAVEPOINT 才能在同一事务里继续做抢占 UPDATE。
            async with session.begin_nested():
                obj = SessionLock(
                    tenant_id=tenant_id,
                    session_id=session_id,
                    task_id=task_id,
                    run_id=run_id,
                    fencing_token=await next_fencing_token(session),
                    expires_at=expires_at,
                )
                session.add(obj)
                await session.flush()
            return _to_record(obj)
        except IntegrityError:
            # 撞部分唯一索引 —— 该 Session 已有活动锁。
            # SAVEPOINT 已随 ``async with`` 退出自动回滚，事务恢复可用，
            # 下面才能继续执行抢占用的条件 UPDATE。
            pass

        return await self._preempt_expired_lock(
            session,
            tenant_id=tenant_id,
            session_id=session_id,
            expires_at=expires_at,
            task_id=task_id,
            run_id=run_id,
        )

    async def _preempt_expired_lock(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        expires_at: datetime,
        task_id: uuid.UUID | None,
        run_id: uuid.UUID | None,
    ) -> SessionLockRecord:
        """抢占**已过期**的活动锁（条件 UPDATE）。

        条件更新是**原子的** —— 「存在且已过期」与「改写持有者」在同一条
        SQL 里完成，不存在检查与写入之间的窗口（规格 §8.4）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :param session_id: 会话标识。
        :param expires_at: 新的过期时刻。
        :param task_id: 新的持有者 Task 标识 —— 可空。
        :param run_id: 新的持有者 Run 标识 —— 可空。
        :return: 被抢占后的活动锁的领域值对象。
        :raises SessionLockedError: 锁未过期（被他人持有），抢占失败。
        """
        result = await session.execute(
            update(SessionLock)
            .where(
                SessionLock.session_id == session_id,
                SessionLock.tenant_id == tenant_id,
                SessionLock.released_at.is_(None),
                SessionLock.expires_at < func.now(),
            )
            .values(
                task_id=task_id,
                run_id=run_id,
                fencing_token=await next_fencing_token(session),
                acquired_at=func.now(),
                expires_at=expires_at,
            )
            .execution_options(synchronize_session=False)
        )

        if affected_rows(result) != 1:
            raise SessionLockedError(
                session_id=str(session_id),
                holder=str(run_id or task_id) if (run_id or task_id) else None,
            )

        record = await self.find_active(session, session_id)
        if record is None:  # pragma: no cover —— 条件 UPDATE 命中即必然存在活动锁
            raise SessionLockedError(session_id=str(session_id))
        return record

    async def renew(
        self,
        session: AsyncSession,
        *,
        session_id: uuid.UUID,
        expires_at: datetime,
        run_id: uuid.UUID | None = None,
        task_id: uuid.UUID | None = None,
    ) -> bool:
        """续约 —— 条件更新延长 ``expires_at``（**校验持有者**）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话标识。
        :param expires_at: 新的过期时刻。
        :param run_id: 持有者 Run 标识 —— 可空。
        :param task_id: 持有者 Task 标识 —— 可空。
        :return: 受影响行数为 1 时为 ``True``（续约成功），否则 ``False``。
        :raises ValueError: 未提供持有者标识。
        """
        result = await session.execute(
            update(SessionLock)
            .where(
                SessionLock.session_id == session_id,
                SessionLock.released_at.is_(None),
                *_holder_conditions(run_id=run_id, task_id=task_id),
            )
            .values(expires_at=expires_at)
            .execution_options(synchronize_session=False)
        )
        return affected_rows(result) == 1

    async def release(
        self,
        session: AsyncSession,
        *,
        session_id: uuid.UUID,
        run_id: uuid.UUID | None = None,
        task_id: uuid.UUID | None = None,
    ) -> bool:
        """释放 —— 条件更新置 ``released_at``（**校验持有者**）。

        **幂等**：受影响行数为 0（锁不在活动态 / 持有者不匹配）时返回
        ``False``，**不报错**（规格 §8.3）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话标识。
        :param run_id: 持有者 Run 标识 —— 可空。
        :param task_id: 持有者 Task 标识 —— 可空。
        :return: 确实释放了锁时为 ``True``，否则 ``False``。
        :raises ValueError: 未提供持有者标识。
        """
        result = await session.execute(
            update(SessionLock)
            .where(
                SessionLock.session_id == session_id,
                SessionLock.released_at.is_(None),
                *_holder_conditions(run_id=run_id, task_id=task_id),
            )
            .values(released_at=func.now())
            .execution_options(synchronize_session=False)
        )
        return affected_rows(result) == 1

    async def find_active(
        self, session: AsyncSession, session_id: uuid.UUID
    ) -> SessionLockRecord | None:
        """查询当前**活动锁**（``released_at IS NULL``）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话标识。
        :return: 活动锁的领域值对象；不存在时返回 ``None``。
        """
        result = await session.execute(
            select(SessionLock)
            .where(SessionLock.session_id == session_id, SessionLock.released_at.is_(None))
            .execution_options(populate_existing=True)
        )
        obj = result.scalars().first()
        return None if obj is None else _to_record(obj)
