"""Worker 租约编排（Phase 2.0b · 切片 B · EA-2B0-T06）。

**Manager 是什么** —— 把数据层原子原语（Repository 方法）编排成
**有语义的领域操作**：调用方说的是「申请租约」「续租」「释放」，
而不是「往 worker_lease 表插一行」「UPDATE expires_at」。

**这个模块补上的是一片空白**：``worker_lease.fencing_token`` 早已有列、
``WorkerLeaseRepository.renew / release`` 早已按 token 条件校验，
``next_fencing_token()`` 早已是全局单调的取值入口 —— 但**没有任何调用方**：
没有进程创建租约、没有心跳、没有失联判定。切片 A 把 Runtime 的**状态层**
做实了，切片 B 补上**执行权**这一层。

**执行权的语义**（CLAUDE.md §5.9）：

* **租约**（Lease）—— Worker 对某个 Task/Run 的占用凭证；
* **fencing token** —— 租约的**代次**。每次申请都从 **PG 序列**取新值，
  令牌单调递增。旧代次的写入会被 Runtime 拒绝 ——
  这就是「过期 Worker 不得继续产生有效副作用」的实现方式；
* **失权** —— 租约被释放、被他人抢占，或**已过期**。三种情况都表现为
  ``renew()`` 返回 ``False``：调用方据此判定自己已不再持有执行权。

**令牌由数据库序列分配，不是进程内计数** —— 进程内计数在多 Worker
场景下必然重复（两个进程各自从 1 开始）。序列保证全局单调且无
读-改-写竞争。

**与 Session 锁的令牌**各自独立** —— ``runtime.session_lock.fencing_token``
管的是「一个 Session 同时只能有一个活动 Run」，``worker_lease.fencing_token``
管的是「一个 Task 的执行权归谁」。两者**不得混用**：混用会让「换 Run」
与「换执行权」互相踩踏 —— 例如续租时 Session 锁已换代次，
却被同一条租约的旧令牌判成有效。

**不开事务** —— 接收**外部传入**的 ``AsyncSession``，事务边界由调用方划定
（与三个 Manager、Checkpoint Coordinator 同一纪律）。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.orm import unique_constraint_name
from enterprise_agent.infrastructure.database.repository import is_unique_violation
from enterprise_agent.runtime.worker.repository import (
    WorkerLeaseRecord,
    WorkerLeaseRepository,
    WorkerRepository,
    next_fencing_token,
)

__all__ = ["LeaseGrant", "LeaseManager", "WorkerIdentity"]

#: ``worker.instance_id`` 的唯一约束名 —— 撞它才算「同一个 Worker 行」。
#:
#: **由 ORM 的命名函数拼出**，不写死字符串 —— 约束名是 DDL 与 ORM 的共同
#: 事实，改名要两边一起改（ADR-0023 D6 的「约束名逐字对齐」）。
_WORKER_INSTANCE_UNIQUE = unique_constraint_name("worker", "instance_id")


@dataclass(frozen=True)
class WorkerIdentity:
    """Worker 进程的身份 —— 租约的持有者。

    **一个进程一个身份** —— ``instance_id`` 在 ``runtime.worker`` 上唯一，
    进程重启后用同一个 ``instance_id`` 就能找回自己的 Worker 行
    （不必每次启动都新建一行）。

    :param pool_type: Worker 池类型（``agent`` / ``tool`` / ``rag`` /
        ``maintenance``）。
    :param instance_id: 进程实例标识。
    :param hostname: 主机名；可空。
    :param max_concurrency: 单进程并发上限；可空。
    """

    pool_type: str
    instance_id: str
    hostname: str | None = None
    max_concurrency: int | None = None


@dataclass(frozen=True)
class LeaseGrant:
    """一次租约申请的**结果**。

    :param lease_id: 租约行标识。
    :param fencing_token: 租约代次令牌 —— 写入 Runtime 状态时必须携带。
    :param worker_id: 持有者 Worker 行标识。
    :param expires_at: 租约到期时刻。
    :param run_id: 本次占用的 Run；``None`` 表示**整个 Task 的接管**。
    """

    lease_id: uuid.UUID
    fencing_token: int
    worker_id: uuid.UUID
    expires_at: datetime
    run_id: uuid.UUID | None = None


class LeaseManager:
    """Worker 租约编排器 —— 申请、续租、释放、有效性判定。

    **依赖注入**：仓储可外部注入（默认自建）——
    组合层负责装配，生产代码不感知「仓储从哪来」。

    :param identity: Worker 进程身份；``None`` 时 ``acquire`` 必须显式
        传入 ``worker_id``。
    :param leases: 租约仓储；``None`` 时自建。
    :param workers: Worker 仓储；``None`` 时自建。
    :param token_source: 令牌取值入口；默认是 **PG 序列**
        ``runtime.fencing_token_seq``。**注入点只为单元测试** ——
        生产路径必须走序列（进程内计数在多 Worker 下必然重复）。
    """

    def __init__(
        self,
        identity: WorkerIdentity | None = None,
        *,
        leases: WorkerLeaseRepository | None = None,
        workers: WorkerRepository | None = None,
        token_source: Callable[[AsyncSession], Awaitable[int]] = next_fencing_token,
    ) -> None:
        """构造管理器（**不建立连接** —— 仓储本身无状态）。"""
        self._identity = identity
        self._leases = leases if leases is not None else WorkerLeaseRepository()
        self._workers = workers if workers is not None else WorkerRepository()
        self._token_source = token_source

    # -- 申请 --------------------------------------------------------------------

    async def acquire(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        task_id: uuid.UUID,
        ttl_seconds: float,
        run_id: uuid.UUID | None = None,
        worker_id: uuid.UUID | None = None,
    ) -> LeaseGrant:
        """申请租约（**不提交** —— 事务边界由调用方划定）。

        流程：

        1. **确定持有者** —— 给了 ``worker_id`` 就用它；否则按
           ``WorkerIdentity.instance_id`` 找 Worker 行，**没有就建一行**
           （首次申请时建，之后复用）；
        2. **取令牌** —— 从 PG 序列 ``runtime.fencing_token_seq`` 取
           ``nextval``（全局单调，无读-改-写竞争）；
        3. **写租约** —— ``expires_at = now + ttl``。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租约所属租户。
        :param task_id: 被占用的 Task。
        :param ttl_seconds: 租约时长（秒）。
        :param run_id: 被占用的 Run；可空。
        :param worker_id: 显式指定持有者 Worker；``None`` 时按身份查找 / 新建。
        :return: 租约凭证。
        :raises RuntimeError: 既没有给 ``worker_id``，也没有配置 Worker 身份。
        """
        holder_id = worker_id if worker_id is not None else await self.ensure_worker(session)
        token = await self._token_source(session)
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl_seconds)

        # **接管：作废「前任 attempt」的遗留租约** —— 同一 Task 上属于
        # **别的 Run**（或未绑定 Run）的租约是上一次尝试的遗留，新 attempt
        # 接管该 Task 时必须让它立即失权，否则前任仍能写状态（规格 §10.3）。
        #
        # **同一 Run 上的租约不作废** —— 那不是「接管」，是**竞争**：同一条
        # 消息被重复投递时，两个 Worker 会同时申请同一个 Run 的租约，谁拿到
        # 执行权由 **Run 状态机的条件更新**（``PENDING → RUNNING``）裁决
        # （规格 §9.4「闸门就是 Run 状态机本身」）。若在这里作废同 Run 的
        # 租约，**败者会废掉胜者的租约** —— 胜者随后「执行前租约已失效」
        # 而放弃回写，**双方都不写终态**，Task 永久卡在 RUNNING。
        await self._preempt_stale_leases(session, task_id=task_id, run_id=run_id)

        lease = await self._leases.create(
            session,
            tenant_id=tenant_id,
            worker_id=holder_id,
            task_id=task_id,
            run_id=run_id,
            fencing_token=token,
            expires_at=expires_at,
        )
        return LeaseGrant(
            lease_id=lease.id,
            fencing_token=lease.fencing_token,
            worker_id=lease.worker_id,
            expires_at=lease.expires_at,
            run_id=run_id,
        )

    async def _preempt_stale_leases(
        self,
        session: AsyncSession,
        *,
        task_id: uuid.UUID,
        run_id: uuid.UUID | None,
    ) -> None:
        """作废同一 Task 上**不属于本次 Run** 的既有活跃租约。

        **「接管」的执行权语义**（规格 §10.3）—— 新 attempt 接管该 Task 时，
        前任 attempt 的租约立即作废；前任的 ``renew`` / ``is_valid`` 随之失败，
        它**不得再写 Runtime 状态**。

        **为什么同 Run 的租约不在作废范围内** —— 同一个 Run 上的多条租约是
        **竞争**而非「接管」：谁执行由 Run 状态机的条件更新裁决（规格 §9.4），
        败者拿不到执行权，天然不会写状态。在申请阶段就作废同 Run 的租约，
        等于让**败者废掉胜者的租约** —— 胜者随后失权放弃回写，双方都不写终态。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param task_id: 被占用的 Task。
        :param run_id: 本次占用的 Run；``None`` 表示**整个 Task 的接管**，
            作废该 Task 上的全部活跃租约。
        """
        existing = await self._leases.list_preemptable_by_task(
            session, task_id=task_id, current_run_id=run_id
        )
        for record in existing:
            await self._leases.release(
                session, record.id, fencing_token=record.fencing_token
            )

    async def ensure_worker(self, session: AsyncSession) -> uuid.UUID:
        """按进程身份找到（或**幂等地**创建）Worker 行（**不提交**）。

        **进程启动时登记自己** —— 有了 Worker 行，心跳才有地方可写
        （规格 §10.4），运维看板也才看得到「这个 Worker 在跑」。

        **登记必须幂等** —— 同一进程可能**并发**申请租约（重复投递时两个
        消息同时到达），两个协程都会「查不到 → 建一行」，撞
        ``worker_instance_id_key`` 唯一约束。裸 ``IntegrityError`` 逃出去
        会让**整条消息被 reject 进死信队列** —— Task 就此丢失。因此这里
        照 ``RunManager.ensure_run`` 的口径（ADR-0033 D3）：

        1. 先查 → 命中直接返回；
        2. 未命中 → **SAVEPOINT 内**插入（撞唯一约束不会把整个事务置为
           failed，SAVEPOINT 回滚后事务仍可用）；
        3. 撞约束 → **再查一次**读回既有行（并发方刚建过的那一条）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :return: Worker 行标识。
        :raises RuntimeError: 管理器未配置 Worker 身份。
        """
        if self._identity is None:
            raise RuntimeError(
                "LeaseManager 未配置 Worker 身份 —— "
                "acquire 必须显式传入 worker_id，或在构造时给出 WorkerIdentity"
            )

        existing = await self._workers.find_by_instance_id(
            session, self._identity.instance_id
        )
        if existing is not None:
            return existing.id

        conflict: IntegrityError | None = None
        try:
            # SAVEPOINT：撞唯一索引后 PostgreSQL 会把整个事务置为 failed，
            # 回滚到 SAVEPOINT 才能在同一事务里继续执行「再查一次」。
            async with session.begin_nested():
                created = await self._workers.create(
                    session,
                    pool_type=self._identity.pool_type,
                    instance_id=self._identity.instance_id,
                    hostname=self._identity.hostname,
                    max_concurrency=self._identity.max_concurrency,
                )
                return created.id
        except IntegrityError as exc:
            if not is_unique_violation(exc, _WORKER_INSTANCE_UNIQUE):
                # 撞的是**别的**完整性故障（外键违规等）—— 原样抛出，
                # 翻译它们会掩盖真实故障（ADR-0035 D3 同一口径）。
                raise
            # **原始异常在 except 块结束时被 Python 删除** —— 需要留到块外
            # 抛出，故先存进变量。
            conflict = exc

        # 撞约束读回：唯一约束保证读到的就是**同一条** Worker 行。
        existing = await self._workers.find_by_instance_id(
            session, self._identity.instance_id
        )
        if existing is None:
            # 读不回来 —— 撞的**不是** ``instance_id`` 唯一约束（或并发方
            # 在冲突后回滚了）。**重新抛出原始异常** —— 把它伪装成
            # 「冲突但未找到」会掩盖真实故障类型（Repository 约定二）。
            assert conflict is not None
            raise conflict
        return existing.id

    # -- 续租 / 释放 --------------------------------------------------------------

    async def renew(
        self,
        session: AsyncSession,
        lease_id: uuid.UUID,
        *,
        fencing_token: int,
        ttl_seconds: float,
    ) -> bool:
        """续租 —— **返回 ``False`` 即已失权**。

        **失权的三种情况都表现为 ``False``**（CLAUDE.md §5.9）：

        * **token 不符** —— 租约已被别人以更新的代次抢走；
        * **已释放** —— 本 Worker 自己释放过；
        * **已过期** —— 两次心跳之间租约就过期了（心跳间隔必须小于
          租约时长的一半，见 ``EA_WORKER_HEARTBEAT_INTERVAL_SECONDS``）。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param lease_id: 租约标识。
        :param fencing_token: 本 Worker 持有的代次令牌。
        :param ttl_seconds: 续租后的时长（秒）。
        :return: 续租成功返回 ``True``；已失权返回 ``False``。
        """
        now = datetime.now(UTC)
        lease = await self._leases.find_by_id(session, lease_id)
        if lease is None:
            return False
        if lease.fencing_token != fencing_token:
            return False
        if lease.released_at is not None:
            return False
        if lease.expires_at <= now:
            # **已过期** —— 续租就是「复活」，那会让一个已经失权的 Worker
            # 重新获得执行权，正是 fencing token 要防的事。
            return False

        return await self._leases.renew(
            session,
            lease_id,
            fencing_token=fencing_token,
            expires_at=now + timedelta(seconds=ttl_seconds),
            heartbeat_at=now,
        )

    async def release(
        self,
        session: AsyncSession,
        lease_id: uuid.UUID,
        *,
        fencing_token: int,
    ) -> bool:
        """释放租约。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param lease_id: 租约标识。
        :param fencing_token: 本 Worker 持有的代次令牌。
        :return: 释放成功返回 ``True``；token 不符或已释放返回 ``False``。
        """
        return await self._leases.release(
            session, lease_id, fencing_token=fencing_token
        )

    # -- 有效性 ------------------------------------------------------------------

    async def is_valid(
        self,
        session: AsyncSession,
        lease_id: uuid.UUID,
        *,
        fencing_token: int,
    ) -> bool:
        """判定租约当前**是否仍然有效** —— **未释放且未过期**。

        **只读**：不续租、不释放 —— 判定与动作分开，
        调用方可以先问「我还持有执行权吗」再决定要不要续租。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param lease_id: 租约标识。
        :param fencing_token: 本 Worker 持有的代次令牌。
        :return: 仍然有效返回 ``True``。
        """
        lease = await self._leases.find_by_id(session, lease_id)
        if lease is None:
            return False
        if lease.fencing_token != fencing_token:
            return False
        if lease.released_at is not None:
            return False
        return lease.expires_at > datetime.now(UTC)

    # -- 查询 --------------------------------------------------------------------

    async def list_active(
        self, session: AsyncSession, worker_id: uuid.UUID
    ) -> list[WorkerLeaseRecord]:
        """列出某 Worker 的**未释放**租约。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param worker_id: Worker 行标识。
        :return: 租约记录列表。
        """
        return await self._leases.list_active_by_worker(session, worker_id)
