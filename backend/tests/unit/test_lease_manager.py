"""Lease Manager 的单元测试（Phase 2.0b · 切片 B · EA-2B0-T06）。

覆盖票面要求的行为：

1. **申请** —— 建 Worker 行（首次）+ 分配令牌 + 写租约；
2. **续租 / 释放** —— 委托仓储，token 条件生效；
3. **失权判定** —— token 不符 / 已释放 / **已过期** 三种情况都返回 ``False``；
4. **令牌来源** —— 取值入口可注入（生产默认走 **PG 序列**）。

**真实 PG 序列的单调性**由集成测试
（``tests/integration/database/test_worker_lease.py``）覆盖 ——
本文件用**假仓储**测编排逻辑，不碰数据库。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.runtime.worker.lease_manager import (
    LeaseManager,
    WorkerIdentity,
)
from enterprise_agent.runtime.worker.repository import (
    WorkerLeaseRecord,
    WorkerLeaseRepository,
    WorkerRepository,
)

pytestmark = [pytest.mark.unit]


def _租约记录(
    *,
    lease_id: uuid.UUID | None = None,
    worker_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    fencing_token: int = 1,
    expires_at: datetime | None = None,
    released_at: datetime | None = None,
) -> WorkerLeaseRecord:
    """造一条租约记录。"""
    return WorkerLeaseRecord(
        id=lease_id or uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        worker_id=worker_id or uuid.uuid4(),
        task_id=uuid.uuid4(),
        run_id=run_id,
        fencing_token=fencing_token,
        heartbeat_at=datetime.now(UTC),
        expires_at=expires_at or (datetime.now(UTC) + timedelta(minutes=1)),
        acquired_at=datetime.now(UTC),
        released_at=released_at,
        created_at=datetime.now(UTC),
    )


class 假租约仓储:
    """假租约仓储 —— 记录调用参数。"""

    def __init__(self, 记录: WorkerLeaseRecord | None = None) -> None:
        self.记录 = 记录
        self.创建参数: dict[str, object] | None = None
        self.续租结果 = True
        self.释放结果 = True
        #: 被抢占时**仍有效**的既有租约 —— 作废逻辑要动它们。
        self.既有活跃租约: list[WorkerLeaseRecord] = []
        #: 被作废的租约标识 —— 断言「抢占即作废」用。
        self.已作废: list[uuid.UUID] = []

    async def create(self, session: AsyncSession, **kwargs: object) -> WorkerLeaseRecord:
        """记录创建参数并返回一条租约。"""
        self.创建参数 = kwargs
        记录 = WorkerLeaseRecord(
            id=uuid.uuid4(),
            tenant_id=kwargs["tenant_id"],  # type: ignore[arg-type]
            worker_id=kwargs["worker_id"],  # type: ignore[arg-type]
            task_id=kwargs["task_id"],  # type: ignore[arg-type]
            run_id=kwargs.get("run_id"),  # type: ignore[arg-type]
            fencing_token=kwargs["fencing_token"],  # type: ignore[arg-type]
            heartbeat_at=datetime.now(UTC),
            expires_at=kwargs["expires_at"],  # type: ignore[arg-type]
            acquired_at=datetime.now(UTC),
            released_at=None,
            created_at=datetime.now(UTC),
        )
        self.记录 = 记录
        return 记录

    async def find_by_id(
        self, session: AsyncSession, lease_id: uuid.UUID
    ) -> WorkerLeaseRecord | None:
        """返回预置的租约记录。"""
        if self.记录 is not None and self.记录.id == lease_id:
            return self.记录
        return None

    async def renew(self, session: AsyncSession, lease_id: uuid.UUID, **kwargs: object) -> bool:
        """返回预置的续租结果。"""
        return self.续租结果

    async def release(self, session: AsyncSession, lease_id: uuid.UUID, **kwargs: object) -> bool:
        """返回预置的释放结果，并记录一次作废。"""
        self.已作废.append(lease_id)
        return self.释放结果

    async def list_active_by_worker(
        self, session: AsyncSession, worker_id: uuid.UUID
    ) -> list[WorkerLeaseRecord]:
        """返回空列表。"""
        return []

    async def list_preemptable_by_task(
        self,
        session: AsyncSession,
        *,
        task_id: uuid.UUID,
        current_run_id: uuid.UUID | None,
    ) -> list[WorkerLeaseRecord]:
        """返回**可被作废**的既有活跃租约 —— 按生产的同一口径筛选。

        **筛选口径与生产一致** —— ``current_run_id`` 给定时，**同 Run 的
        租约不在作废范围内**（竞争关系，由 Run 状态机仲裁）。
        """
        if current_run_id is None:
            return list(self.既有活跃租约)
        return [
            记录
            for 记录 in self.既有活跃租约
            if 记录.run_id is None or 记录.run_id != current_run_id
        ]


class _假诊断:
    """假 psycopg 诊断 —— 只带 ``constraint_name``。"""

    def __init__(self, constraint_name: str) -> None:
        self.constraint_name = constraint_name


class _假驱动异常(Exception):
    """模拟 psycopg 的驱动异常 —— 带 ``diag.constraint_name``。

    **为什么需要它** —— ``is_unique_violation`` 靠
    ``exc.orig.diag.constraint_name`` 判定「撞的正是哪条唯一约束」；
    没有它，幂等登记的分支就走不到。
    """

    def __init__(self, constraint_name: str) -> None:
        super().__init__(constraint_name)
        self.diag = _假诊断(constraint_name)


class 假worker仓储:
    """假 Worker 仓储 —— 按实例标识建 / 找。

    **``撞约束`` 模拟并发登记** —— 另一个请求刚建过同一 ``instance_id``，
    本次 INSERT 撞 ``worker_instance_id_key`` 唯一约束。
    """

    def __init__(self) -> None:
        self.已建: list[str] = []
        #: 撞唯一约束时抛出的约束名；``None`` 表示不撞。
        self.撞约束: str | None = None
        #: 撞约束后「再查一次」读回的 Worker 行。
        self.读回行: object | None = None
        #: **第一次** ``find_by_instance_id`` 返回 ``None`` —— 模拟并发窗口：
        #: 先查未命中 → 插入 → 撞唯一约束 → 再查命中。
        self.先查未命中 = False
        self.已查过 = False

    async def find_by_instance_id(
        self, session: AsyncSession, instance_id: str
    ) -> object | None:
        """已建过就返回同一个 Worker 行（``读回行`` 优先）。"""
        if self.先查未命中 and not self.已查过:
            self.已查过 = True
            return None
        if instance_id not in self.已建:
            return None
        if self.读回行 is not None:
            return self.读回行
        return 假Worker(id=uuid.uuid4())

    async def create(self, session: AsyncSession, **kwargs: object) -> object:
        """记录一次创建；``撞约束`` 非空时抛唯一约束冲突。"""
        if self.撞约束 is not None:
            raise IntegrityError(
                "INSERT", {}, _假驱动异常(self.撞约束)
            )
        self.已建.append(str(kwargs["instance_id"]))
        return 假Worker(id=uuid.uuid4())


@dataclass(frozen=True)
class 假Worker:
    """假 Worker 行 —— 只需要一个 ``id``。"""

    id: uuid.UUID


async def _假令牌(session: AsyncSession) -> int:
    """固定的假令牌。"""
    return 42


class _假保存点:
    """假 SAVEPOINT —— 记录进出，**不吞异常**。

    **为什么需要它** —— ``ensure_worker`` 的幂等登记把 INSERT 放进
    ``session.begin_nested()``（SAVEPOINT）—— 单元层不连数据库，
    但必须提供**同形的形状**，否则那条路径根本走不到。
    """

    def __init__(self, 会话: _假会话) -> None:
        self._会话 = 会话

    async def __aenter__(self) -> None:
        """进入保存点 —— 记录一次。"""
        self._会话.保存点深度 += 1

    async def __aexit__(self, exc_type: object, *exc_info: object) -> bool:
        """退出保存点 —— 异常时记回滚，**不吞异常**。"""
        self._会话.保存点深度 -= 1
        return False


class _假会话:
    """假会话 —— 只提供 SAVEPOINT 入口。"""

    def __init__(self) -> None:
        self.保存点深度 = 0

    def begin_nested(self) -> _假保存点:
        """开启一个保存点（与 ``AsyncSession.begin_nested`` 同形）。"""
        return _假保存点(self)


def _会话() -> AsyncSession:
    """假会话 —— 管理器**不开事务**，会话内容对编排逻辑无影响。"""
    return cast(AsyncSession, _假会话())


def _管理器(
    leases: 假租约仓储 | None = None,
    workers: 假worker仓储 | None = None,
    *,
    identity: WorkerIdentity | None = None,
) -> LeaseManager:
    """造一个租约管理器（仓储用 ``cast`` 表达「类型上按仓储对待」）。"""
    return LeaseManager(
        identity,
        leases=cast(WorkerLeaseRepository, leases or 假租约仓储()),
        workers=cast(WorkerRepository, workers or 假worker仓储()),
        token_source=_假令牌,
    )


# --------------------------------------------------------------------------------------
# 申请
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_申请创建租约并返回凭证() -> None:
    """申请 → 返回 ``lease_id`` 与 ``fencing_token``，租约行被写入。"""
    仓储 = 假租约仓储()
    管理器 = _管理器(仓储, 假worker仓储())

    凭证 = await 管理器.acquire(
        _会话(),
        tenant_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        ttl_seconds=60.0,
        worker_id=uuid.uuid4(),
    )

    assert 凭证.fencing_token == 42
    assert 仓储.创建参数 is not None
    assert 仓储.创建参数["fencing_token"] == 42


@pytest.mark.asyncio
async def test_申请时首次创建worker行() -> None:
    """没有 Worker 行时**建一行**（首次申请）。"""
    workers = 假worker仓储()
    管理器 = _管理器(
        假租约仓储(),
        workers,
        identity=WorkerIdentity(pool_type="agent", instance_id="worker-1"),
    )

    await 管理器.acquire(
        _会话(),
        tenant_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        ttl_seconds=60.0,
    )

    assert workers.已建 == ["worker-1"]


@pytest.mark.asyncio
async def test_再次申请复用已有worker行() -> None:
    """Worker 行已存在时**不重复建**。"""
    workers = 假worker仓储()
    管理器 = _管理器(
        假租约仓储(),
        workers,
        identity=WorkerIdentity(pool_type="agent", instance_id="worker-1"),
    )

    for _ in range(2):
        await 管理器.acquire(
            _会话(),
            tenant_id=uuid.uuid4(),
            task_id=uuid.uuid4(),
            ttl_seconds=60.0,
        )

    assert workers.已建 == ["worker-1"]


@pytest.mark.asyncio
async def test_既无身份也无worker行时报错() -> None:
    """既没配身份也没给 ``worker_id`` → 明确报错，不静默取个错的 Worker。"""
    管理器 = _管理器()

    with pytest.raises(RuntimeError) as 异常:
        await 管理器.acquire(
            _会话(),
            tenant_id=uuid.uuid4(),
            task_id=uuid.uuid4(),
            ttl_seconds=60.0,
        )

    assert "worker_id" in str(异常.value)


@pytest.mark.asyncio
async def test_申请租约不作废同一Run上的他人租约() -> None:
    """**同一 Run 上的租约不被作废** —— 那是竞争，由 Run 状态机仲裁。

    **为什么必须这样** —— 同一条消息被重复投递时，两个 Worker 会同时申请
    同一个 Run 的租约。若这里作废对方的租约，**败者会废掉胜者的租约** ——
    胜者随后「执行前租约已失效」而放弃回写，**双方都不写终态**，
    Task 永久卡在 RUNNING。
    """
    仓储 = 假租约仓储()
    同Run租约 = _租约记录(run_id=uuid.uuid4())
    仓储.既有活跃租约 = [同Run租约]
    管理器 = _管理器(仓储, 假worker仓储())

    await 管理器.acquire(
        _会话(),
        tenant_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        run_id=同Run租约.run_id,
        ttl_seconds=60.0,
        worker_id=uuid.uuid4(),
    )

    assert 仓储.已作废 == [], "同一 Run 上的租约不得被作废"


@pytest.mark.asyncio
async def test_申请租约作废别的Run上的遗留租约() -> None:
    """**别的 Run 上的遗留租约被作废** —— 那是接管，前任必须立即失权。

    **为什么必须这样** —— 新 attempt 接管该 Task 时，前任 attempt 的
    租约若仍然有效，它就**还能写状态** —— 「被抢占即失权」这条等价判据
    （规格 §10.3）当场断掉。
    """
    仓储 = 假租约仓储()
    本次Run = uuid.uuid4()
    遗留租约 = _租约记录(run_id=uuid.uuid4())
    仓储.既有活跃租约 = [遗留租约]
    管理器 = _管理器(仓储, 假worker仓储())

    await 管理器.acquire(
        _会话(),
        tenant_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        run_id=本次Run,
        ttl_seconds=60.0,
        worker_id=uuid.uuid4(),
    )

    assert 仓储.已作废 == [遗留租约.id], "别的 Run 上的遗留租约必须被作废"


@pytest.mark.asyncio
async def test_并发登记worker行读回既有行() -> None:
    """**并发登记 Worker 行撞唯一约束** → 读回既有行，不抛异常。

    **为什么必须这样** —— 同一进程可能并发申请租约（重复投递时两个消息
    同时到达），两个协程都会「查不到 → 建一行」。裸 ``IntegrityError``
    逃出去会让**整条消息被 reject 进死信队列** —— Task 就此丢失。
    """
    workers = 假worker仓储()
    workers.撞约束 = "worker_instance_id_key"
    workers.先查未命中 = True
    workers.已建 = ["worker-1"]
    既有行 = 假Worker(id=uuid.uuid4())
    workers.读回行 = 既有行
    管理器 = _管理器(
        假租约仓储(),
        workers,
        identity=WorkerIdentity(pool_type="agent", instance_id="worker-1"),
    )

    行标识 = await 管理器.ensure_worker(_会话())

    assert 行标识 == 既有行.id, "撞约束后必须读回既有 Worker 行"


# --------------------------------------------------------------------------------------
# 续租 / 释放
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_续租成功() -> None:
    """有效租约续租成功。"""
    记录 = _租约记录()
    仓储 = 假租约仓储(记录)
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.renew(
        _会话(),
        记录.id,
        fencing_token=记录.fencing_token,
        ttl_seconds=60.0,
    )

    assert 结果 is True


@pytest.mark.asyncio
async def test_令牌不符时续租失败() -> None:
    """token 不符 → 失权。"""
    记录 = _租约记录()
    仓储 = 假租约仓储(记录)
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.renew(
        _会话(),
        记录.id,
        fencing_token=记录.fencing_token + 1,
        ttl_seconds=60.0,
    )

    assert 结果 is False


@pytest.mark.asyncio
async def test_已释放时续租失败() -> None:
    """已释放 → 失权。"""
    记录 = _租约记录(released_at=datetime.now(UTC))
    仓储 = 假租约仓储(记录)
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.renew(
        _会话(),
        记录.id,
        fencing_token=记录.fencing_token,
        ttl_seconds=60.0,
    )

    assert 结果 is False


@pytest.mark.asyncio
async def test_已过期时续租失败() -> None:
    """**已过期** → 失权（续租就是复活，不允许）。"""
    记录 = _租约记录(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    仓储 = 假租约仓储(记录)
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.renew(
        _会话(),
        记录.id,
        fencing_token=记录.fencing_token,
        ttl_seconds=60.0,
    )

    assert 结果 is False


@pytest.mark.asyncio
async def test_租约不存在时续租失败() -> None:
    """租约行不存在 → 失权。"""
    仓储 = 假租约仓储()
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.renew(
        _会话(),
        uuid.uuid4(),
        fencing_token=1,
        ttl_seconds=60.0,
    )

    assert 结果 is False


@pytest.mark.asyncio
async def test_释放委托仓储() -> None:
    """释放 → 委托仓储的条件更新。"""
    记录 = _租约记录()
    仓储 = 假租约仓储(记录)
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.release(
        _会话(),
        记录.id,
        fencing_token=记录.fencing_token,
    )

    assert 结果 is True


# --------------------------------------------------------------------------------------
# 有效性
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_有效租约判定为有效() -> None:
    """未释放且未过期 → 有效。"""
    记录 = _租约记录()
    仓储 = 假租约仓储(记录)
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.is_valid(
        _会话(),
        记录.id,
        fencing_token=记录.fencing_token,
    )

    assert 结果 is True


@pytest.mark.asyncio
async def test_过期租约判定为无效() -> None:
    """已过期 → 无效。"""
    记录 = _租约记录(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    仓储 = 假租约仓储(记录)
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.is_valid(
        _会话(),
        记录.id,
        fencing_token=记录.fencing_token,
    )

    assert 结果 is False


@pytest.mark.asyncio
async def test_已释放租约判定为无效() -> None:
    """已释放 → 无效。"""
    记录 = _租约记录(released_at=datetime.now(UTC))
    仓储 = 假租约仓储(记录)
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.is_valid(
        _会话(),
        记录.id,
        fencing_token=记录.fencing_token,
    )

    assert 结果 is False


@pytest.mark.asyncio
async def test_令牌不符判定为无效() -> None:
    """token 不符 → 无效。"""
    记录 = _租约记录()
    仓储 = 假租约仓储(记录)
    管理器 = _管理器(仓储, 假worker仓储())

    结果 = await 管理器.is_valid(
        _会话(),
        记录.id,
        fencing_token=记录.fencing_token + 1,
    )

    assert 结果 is False


@pytest.mark.asyncio
async def test_申请租约会作废同一任务上的既有租约() -> None:
    """**抢占即作废** —— 新持有者进场，前任的租约**当场作废**。

    **为什么必须作废** —— 换一枚新的 ``fencing_token`` 并不能让前任失权：
    前任校验的是**自己那一条**租约（``is_valid`` / ``renew`` 都按
    ``lease_id + fencing_token`` 走）。不把那条租约作废，两个 Worker
    就能**同时**持有有效执行权（规格 §10.3）。
    """
    仓储 = 假租约仓储()
    前任 = WorkerLeaseRecord(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        worker_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        run_id=None,
        fencing_token=7,
        heartbeat_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(seconds=60),
        acquired_at=datetime.now(UTC),
        released_at=None,
        created_at=datetime.now(UTC),
    )
    仓储.既有活跃租约 = [前任]

    管理器 = _管理器(仓储, identity=WorkerIdentity(pool_type="agent", instance_id="worker-b"))
    租户 = uuid.uuid4()
    任务 = uuid.uuid4()

    凭证 = await 管理器.acquire(
        cast(AsyncSession, None),
        tenant_id=租户,
        task_id=任务,
        ttl_seconds=60,
        worker_id=uuid.uuid4(),
    )

    # **新租约的令牌是新的**（与前任那枚不同）。
    assert 凭证.fencing_token != 前任.fencing_token
    # **前任的租约被作废**。
    assert 仓储.已作废 == [前任.id]
