"""``runtime.agent_session`` 与 ``runtime.session_lock`` 的 Manager
（Phase 2.0A · EA-2A0-T06 · 规格 §9.1 / §9.2）。

**Manager 是什么** —— 把数据层原子原语（Repository 方法）编排成
**有语义的领域操作**：调用方说的是「建会话」「拿会话锁」「释放锁」，
而不是「往 agent_session 表插一行」「UPDATE session_lock」。

**管锁不管状态** —— ``runtime.agent_session`` **没有 status 列**
（基线 §9.1 未定义，裁决 R14 明确不新增），因此本 Manager **没有状态机**：
会话的「活跃 / 已关闭」语义留白，等有真实需求时再走 ADR（规格 §9.2）。

**不开事务** —— 三个 Manager 一律接收**外部传入**的 ``AsyncSession``，
事务边界由调用方划定（规格 §9.3 / 裁决 D6）。理由是基线 §14.1：
**Outbox 写入与业务状态更新必须在同一事务内** —— 若 Manager 自己
``begin`` / ``commit``，调用方就无法把 Outbox 写纳入同一事务，
Outbox Pattern 的原子性直接失效。本模块源码中**不出现**这三个调用。

**锁语义全部由 :class:`SessionLockRepository` 承担**（规格 §8）：
靠**部分唯一索引冲突**获取（不做「先查后写」）、过期锁可抢占且换新的
``fencing_token``、释放幂等且校验持有者。本 Manager 只做**领域编排**，
不重复实现这些规则 —— 规则一旦有两份实现，就会漂移。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.session.lock_repository import (
    SessionLockRecord,
    SessionLockRepository,
)
from enterprise_agent.runtime.session.repository import SessionRecord, SessionRepository

__all__ = ["SessionManager"]


class SessionManager:
    """会话编排器 —— 建会话、查会话、管**会话互斥锁**。

    **依赖注入**：两个仓储均可外部注入（默认自建）——
    组合层负责装配，生产代码不感知「仓储从哪来」。

    :param sessions: 会话仓储；``None`` 时自建一个。
    :param locks: 会话锁仓储；``None`` 时自建一个。
    """

    def __init__(
        self,
        sessions: SessionRepository | None = None,
        locks: SessionLockRepository | None = None,
    ) -> None:
        """构造管理器（**不建立连接** —— 仓储本身无状态）。"""
        self._sessions = sessions if sessions is not None else SessionRepository()
        self._locks = locks if locks is not None else SessionLockRepository()

    async def create_session(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        thread_id: uuid.UUID,
        title: str | None = None,
        created_by: uuid.UUID | None = None,
    ) -> SessionRecord:
        """新建会话（**不提交** —— 事务边界由调用方划定）。

        ``thread_id`` 是 LangGraph Checkpointer 的会话标识（全局唯一），
        与 Checkpoint 的 ``thread_id`` 对应。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :param thread_id: Checkpointer 会话标识。
        :param title: 会话标题 —— 可空。
        :param created_by: 创建者用户标识 —— 可空。
        :return: 会话的领域值对象。
        """
        return await self._sessions.create(
            session,
            tenant_id=tenant_id,
            thread_id=thread_id,
            title=title,
            created_by=created_by,
        )

    async def find_by_thread_id(
        self,
        session: AsyncSession,
        thread_id: uuid.UUID,
    ) -> SessionRecord | None:
        """按 ``thread_id`` 查找会话。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param thread_id: Checkpointer 会话标识。
        :return: 会话的领域值对象；不存在时返回 ``None``。
        """
        return await self._sessions.find_by_thread_id(session, thread_id)

    async def find_visible(
        self,
        session: AsyncSession,
        *,
        session_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
    ) -> SessionRecord | None:
        """按主键查找**当前身份可见**的会话（Phase 1.2 · EA-1120-T04）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话主键。
        :param tenant_id: 当前身份的租户标识。
        :param user_id: 当前身份的用户标识 —— 可空。
        :return: 会话的领域值对象；不存在或不可见时返回 ``None``。
        """
        return await self._sessions.find_by_id_for_owner(
            session,
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
        )

    async def list_visible(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> list[SessionRecord]:
        """列出当前身份可见的会话（按 ``updated_at`` 倒序）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 当前身份的租户标识。
        :param user_id: 当前身份的用户标识 —— 可空。
        :param limit: 返回条数上限。
        :param offset: 跳过条数。
        :return: 会话的领域值对象列表。
        """
        return await self._sessions.list_by_tenant(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            limit=limit,
            offset=offset,
        )

    async def count_visible(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
    ) -> int:
        """统计当前身份可见的会话总数。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 当前身份的租户标识。
        :param user_id: 当前身份的用户标识 —— 可空。
        :return: 会话总数。
        """
        return await self._sessions.count_by_tenant(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
        )

    async def touch(
        self,
        session: AsyncSession,
        session_id: uuid.UUID,
    ) -> bool:
        """刷新会话的 ``updated_at``（追加消息后调用）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话主键。
        :return: 确实刷新了时为 ``True``。
        """
        return await self._sessions.touch(session, session_id)

    async def acquire_session_lock(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        session_id: uuid.UUID,
        expires_at: datetime,
        task_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
    ) -> SessionLockRecord:
        """获取会话锁 —— 已有活动锁时按**过期锁可抢占**规则处理（规格 §8.2 / §8.4）。

        **不重复实现获取规则** —— 靠**部分唯一索引冲突**判定「已有活动锁」，
        过期锁由一条条件 ``UPDATE`` 抢占并**换新的 ``fencing_token``**；
        未过期则抛 :class:`SessionLockedError`
        （对应基线 §9.2「同一 Session 同一时刻只允许一个活动 Run」）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :param session_id: 会话标识 —— 锁的唯一键维度。
        :param expires_at: 过期时刻。
        :param task_id: 持有者 Task 标识 —— 可空。
        :param run_id: 持有者 Run 标识 —— 可空。
        :return: 活动锁的领域值对象。
        :raises SessionLockedError: 锁被他人持有且未过期，抢占失败。
        """
        return await self._locks.acquire(
            session,
            tenant_id=tenant_id,
            session_id=session_id,
            expires_at=expires_at,
            task_id=task_id,
            run_id=run_id,
        )

    async def renew_session_lock(
        self,
        session: AsyncSession,
        *,
        session_id: uuid.UUID,
        expires_at: datetime,
        run_id: uuid.UUID | None = None,
        task_id: uuid.UUID | None = None,
    ) -> bool:
        """续约会话锁 —— 延长 ``expires_at``（**校验持有者**）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话标识。
        :param expires_at: 新的过期时刻。
        :param run_id: 持有者 Run 标识 —— 可空。
        :param task_id: 持有者 Task 标识 —— 可空。
        :return: 确实续约成功（受影响行数为 1）时为 ``True``。
        :raises ValueError: 未提供持有者标识 —— 无法校验持有者。
        """
        return await self._locks.renew(
            session,
            session_id=session_id,
            expires_at=expires_at,
            run_id=run_id,
            task_id=task_id,
        )

    async def release_session_lock(
        self,
        session: AsyncSession,
        *,
        session_id: uuid.UUID,
        run_id: uuid.UUID | None = None,
        task_id: uuid.UUID | None = None,
    ) -> bool:
        """释放会话锁 —— **幂等**且**校验持有者**（规格 §8.3）。

        受影响行数为 0（锁不在活动态 / 持有者不匹配）时返回 ``False``，
        **不报错** —— 重复释放是正常路径；旧持有者释放不了已被抢占的锁
        同样返回 ``False``（不是错误，是「没释放成」）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param session_id: 会话标识。
        :param run_id: 持有者 Run 标识 —— 可空。
        :param task_id: 持有者 Task 标识 —— 可空。
        :return: 确实释放了锁时为 ``True``，否则为 ``False``。
        :raises ValueError: 未提供持有者标识 —— 无法校验持有者。
        """
        return await self._locks.release(
            session,
            session_id=session_id,
            run_id=run_id,
            task_id=task_id,
        )
