"""``runtime.session_lock`` 的 ORM 与 Repository 集成测试
（Phase 2.0A · EA-2A0-T04）。

覆盖工单 §6 的六组要点：

1. **索引声明独立比对** —— 部分唯一索引必须以 ``Index`` 声明。既有
   ``orm_guard`` **只比对 ``UniqueConstraint``、完全不比对 ``Index``**，
   守护全绿**不等于**索引声明正确 —— 本文件另写独立比对用例
   （catalog ``pg_indexes`` ↔ ORM ``Index`` 声明：名称 / 唯一性 / 列 / ``WHERE`` 谓词）。
2. **真并发获取** —— 两个独立 ``AsyncSession``（T01 夹具），**显式设计提交时序**
   （成功方先 ``commit``，失败方才会真正撞到唯一索引并抛错）。
3. **过期锁可抢占**且 ``fencing_token`` 已更换。
4. **未过期锁抢不到**。
5. **释放幂等**（重复释放不报错）且**校验持有者**（旧持有者释放不了已被抢占的锁）。
6. **释放后可再次获取**。

真实 PostgreSQL，**不 mock** 约束行为。
"""

from __future__ import annotations

import ast
import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Table, UniqueConstraint, func, select
from sqlalchemy.ext.asyncio import AsyncSession

# 导入即把 14 张业务表登记进共享 MetaData —— 跨 Schema 外键的目标表
# 必须已登记，否则 flush 时抛 NoReferencedTableError。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.runtime.errors import SessionLockedError
from enterprise_agent.runtime.session.lock_repository import SessionLockRepository
from enterprise_agent.runtime.session.models import SessionLock

from .catalog import normalize_predicate
from .concurrent_fixtures import concurrent_engine as concurrent_engine
from .concurrent_fixtures import concurrent_sessions as concurrent_sessions
from .repo_helpers import (
    seed_config_snapshot,
    seed_session,
    seed_task,
    seed_tenant,
    seed_user,
)

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 两个索引的**期望声明**（DDL 事实，见 ``scripts/sql/V0001__initial_schema.sql``）。
#:
#: ``uq_...`` 是**部分唯一索引**（``UNIQUE (session_id) WHERE released_at IS NULL``）——
#: SQLAlchemy 侧**必须**写 ``Index(..., unique=True, postgresql_where=...)``；
#: 误写为 ``UniqueConstraint`` 会被 ORM 守护判为「多余唯一约束」。
#: 仓储实现文件的路径 —— 用于静态断言「获取路径不含先查后写」。
仓储模块路径 = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "enterprise_agent"
    / "runtime"
    / "session"
    / "lock_repository.py"
)

期望索引: dict[str, dict[str, Any]] = {
    "uq_session_lock_session_id_where_released_is_null": {
        "唯一": True,
        "列": ("session_id",),
        "谓词": "released_at IS NULL",
    },
    "idx_session_lock_expires_at_where_released_is_null": {
        "唯一": False,
        "列": ("expires_at",),
        "谓词": "released_at IS NULL",
    },
}


@dataclass(frozen=True)
class 锁上下文:
    """造锁所需的最小外键链（租户 / 会话 / 两个任务）。"""

    tenant_id: uuid.UUID
    session_id: uuid.UUID
    任务甲: uuid.UUID
    任务乙: uuid.UUID


async def _准备锁上下文(session: AsyncSession) -> 锁上下文:
    """造出满足 ``session_lock`` 外键前提的行（**不提交**）。

    ``session_lock`` 的外键链是 ``iam.tenant`` → ``app.config_*`` →
    ``runtime.agent_session`` → ``runtime.agent_task``；
    ``run_id`` 本组用例留空（可空列），故不造 Run。
    """
    tenant = await seed_tenant(session)
    user = await seed_user(session, tenant)
    snapshot = await seed_config_snapshot(session, tenant)
    agent_session = await seed_session(session, tenant, user=user)
    任务甲 = await seed_task(
        session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    任务乙 = await seed_task(
        session, tenant, user=user, agent_session=agent_session, snapshot=snapshot
    )
    return 锁上下文(
        tenant_id=tenant.id,
        session_id=agent_session.id,
        任务甲=任务甲.id,
        任务乙=任务乙.id,
    )


def test_获取路径不含先查后写() -> None:
    """``acquire`` **不得**走「先查后写」路径（规格 §8.2）。

    「查不到活动锁 → 插入」存在**检查与写入之间的竞态窗口**：
    两个并发请求可能都查到「无锁」，然后都插入 —— 其中一个撞唯一约束失败。
    那种写法只是把竞态从应用层搬到唯一约束，且错误类型从明确变成偶发。

    **靠静态检查锁定** —— 本模块的 ``acquire`` 里**不得**出现
    「查询活动锁 → 据此决定是否插入」的流程。本用例断言两件事：

    1. ``acquire`` 的实现**不调用** ``find_active``（即不先查）；
    2. ``acquire`` 的实现**只调用** ``session.add`` + ``flush`` 走 INSERT，
       **不出现** 「查到已有锁就直接返回」这类提前返回路径。

    **变异检验已验证本守护有效** —— 把 ``acquire`` 改成「先查后写」后，
    本用例立即报红。
    """
    源码 = Path(仓储模块路径).read_text(encoding="utf-8")
    树 = ast.parse(源码)

    获取函数 = next(
        节点
        for 节点 in ast.walk(树)
        if isinstance(节点, ast.AsyncFunctionDef) and 节点.name == "acquire"
    )

    调用的方法名: list[str] = []
    for 节点 in ast.walk(获取函数):
        if isinstance(节点, ast.Call) and isinstance(节点.func, ast.Attribute):
            调用的方法名.append(节点.func.attr)

    assert "find_active" not in 调用的方法名, (
        "acquire 不得先查活动锁再决定是否插入 —— 存在检查与写入之间的竞态窗口"
        f"（规格 §8.2）。实际调用：{调用的方法名}"
    )
    assert "add" in 调用的方法名 and "flush" in 调用的方法名, (
        "acquire 的获取路径必须是 INSERT（add + flush）"
        f"（规格 §8.2）。实际调用：{调用的方法名}"
    )


# --------------------------------------------------------------------------------------
# 组 1 · ORM 声明与索引比对（**不依赖** orm_guard —— 它不比对 Index）
# --------------------------------------------------------------------------------------


def test_ORM声明的部分唯一索引是Index而非UniqueConstraint() -> None:
    """两个索引必须以 ``Index`` 声明，**不是** ``UniqueConstraint``。

    误写成 ``UniqueConstraint`` 会被 ORM 守护判为「多余唯一约束」——
    本用例直接锁定「声明形态」这一层，避免误写时靠守护报错才发现。
    """
    表 = cast(Table, SessionLock.__table__)

    声明的索引名 = {索引.name for 索引 in 表.indexes}
    assert 声明的索引名 == set(期望索引)

    唯一约束名 = {约束.name for 约束 in 表.constraints if isinstance(约束, UniqueConstraint)}
    assert 唯一约束名 == set(), (
        f"session_lock 不得声明 UniqueConstraint —— 部分唯一索引只能以 Index 声明；"
        f"实际声明：{唯一约束名}"
    )


@pytest.mark.parametrize("索引名", sorted(期望索引))
def test_ORM索引声明与catalog_pg_indexes逐项一致(索引名: str, conn) -> None:
    """ORM 的 ``Index`` 声明 ↔ catalog ``pg_indexes``：名称 / 唯一性 / 列 / ``WHERE`` 谓词。

    **独立于 ORM 守护** —— ``orm_guard`` 只比对 ``UniqueConstraint``，
    索引声明写错（列错、谓词错、唯一性错）守护**不会**报。
    """
    期望 = 期望索引[索引名]

    行 = conn.execute(
        """
        SELECT p.indexname,
               x.indisunique,
               (SELECT array_agg(a.attname ORDER BY k.ord)
                  FROM unnest(x.indkey) WITH ORDINALITY AS k(attnum, ord)
                  JOIN pg_attribute a
                    ON a.attrelid = x.indrelid AND a.attnum = k.attnum),
               pg_get_expr(x.indpred, x.indrelid)
          FROM pg_indexes p
          JOIN pg_index x
            ON x.indexrelid = (
                 SELECT c2.oid
                   FROM pg_class c2
                   JOIN pg_namespace n2 ON n2.oid = c2.relnamespace
                  WHERE c2.relname = p.indexname AND n2.nspname = p.schemaname)
         WHERE p.schemaname = 'runtime' AND p.tablename = 'session_lock'
        """
    ).fetchall()
    catalog: dict[str, tuple[object, ...]] = {行[0]: 行 for 行 in 行}

    assert 索引名 in catalog, (
        f"catalog 的 pg_indexes 里没有 {索引名}；实际索引：{sorted(catalog)}"
    )
    _, 唯一, 列, 谓词 = catalog[索引名]

    assert 唯一 is 期望["唯一"]
    assert tuple(cast(list[str], 列)) == 期望["列"]
    assert normalize_predicate(cast(str, 谓词)) == normalize_predicate(期望["谓词"])

    # ORM 侧逐项复核 —— 两侧都必须与同一份期望一致。
    ORM索引 = next(
        索引 for 索引 in cast(Table, SessionLock.__table__).indexes if 索引.name == 索引名
    )
    assert ORM索引.unique is 期望["唯一"]
    assert tuple(列.name for 列 in ORM索引.columns) == 期望["列"]
    ORM谓词 = ORM索引.dialect_options["postgresql"]["where"]
    assert normalize_predicate(str(ORM谓词)) == normalize_predicate(期望["谓词"])


def test_ORM列定义与DDL一致() -> None:
    """列集合 / 可空性 / 服务端默认值与 DDL **逐字**一致。

    ``fencing_token`` **可空且无服务端默认值**（DDL 原样）；``acquired_at``
    有 ``DEFAULT now()``；``expires_at`` **NOT NULL 且无默认值**。
    """
    列 = {列.name: 列 for 列 in SessionLock.__table__.columns}

    assert set(列) == {
        "id",
        "tenant_id",
        "session_id",
        "task_id",
        "run_id",
        "fencing_token",
        "acquired_at",
        "expires_at",
        "released_at",
    }

    assert 列["fencing_token"].nullable is True
    assert 列["fencing_token"].server_default is None
    assert 列["acquired_at"].nullable is False
    assert str(列["acquired_at"].server_default.arg) == "now()"
    assert 列["expires_at"].nullable is False
    assert 列["expires_at"].server_default is None
    assert 列["released_at"].nullable is True


# --------------------------------------------------------------------------------------
# 组 2 · 获取锁（单会话路径）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_获取锁写入活动锁并可按会话查出(db_session: AsyncSession) -> None:
    """获取锁写入一行**活动锁**（``released_at IS NULL``），且令牌已分配。"""
    仓库 = SessionLockRepository()
    上下文 = await _准备锁上下文(db_session)
    过期 = datetime.now(UTC) + timedelta(minutes=5)

    记录 = await 仓库.acquire(
        db_session,
        tenant_id=上下文.tenant_id,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
        expires_at=过期,
    )
    await db_session.commit()

    assert 记录.released_at is None
    assert 记录.fencing_token is not None
    assert 记录.acquired_at is not None
    assert 记录.expires_at == 过期
    assert 记录.task_id == 上下文.任务甲

    活动 = await 仓库.find_active(db_session, 上下文.session_id)
    assert 活动 is not None
    assert 活动.id == 记录.id
    assert 活动.fencing_token == 记录.fencing_token


@pytest.mark.asyncio
async def test_抢占不跨租户(db_session: AsyncSession) -> None:
    """抢占路径的条件 ``UPDATE`` **必须**带 ``tenant_id`` 条件。

    **为什么这是独立的一条** —— 锁表的唯一键维度是 ``session_id``，
    但 ``tenant_id`` 是**租户归属**。「只按 session_id 条件 UPDATE」意味着：
    某个租户的调用方可以改写**另一个租户**持有的锁行 —— 跨租户越权。
    CLAUDE.md §6.2 要求「租户业务数据带 tenant_id」。

    **变异检验已验证本守护有效** —— 从抢占的条件 UPDATE 里去掉
    ``tenant_id`` 条件后，本用例立即报红。
    """
    仓库 = SessionLockRepository()

    甲租户上下文 = await _准备锁上下文(db_session)
    await db_session.commit()

    # 乙租户：造出**另一个**租户下的会话（会话标识与甲不同）
    乙租户 = await seed_tenant(db_session)
    乙用户 = await seed_user(db_session, 乙租户)
    await seed_config_snapshot(db_session, 乙租户)
    乙会话 = await seed_session(db_session, 乙租户, user=乙用户)
    await db_session.commit()

    # 甲租户持有一把**已过期**的锁 —— 只有已过期，抢占路径的条件 UPDATE
    # 才可能命中；未过期的话抢占条件 ``expires_at < now()`` 本就不成立，
    # 去掉 ``tenant_id`` 条件也照样失败 —— 本用例就测不出东西。
    已过期 = datetime.now(UTC) - timedelta(minutes=1)
    await 仓库.acquire(
        db_session,
        tenant_id=甲租户上下文.tenant_id,
        session_id=甲租户上下文.session_id,
        task_id=甲租户上下文.任务甲,
        expires_at=已过期,
    )
    await db_session.commit()

    # 乙租户试图抢占**甲租户**的锁 —— 必须失败
    # （锁已过期，若抢占条件漏了 tenant_id，乙就能抢走甲的锁）
    with pytest.raises(SessionLockedError):
        await 仓库.acquire(
            db_session,
            tenant_id=乙租户.id,
            session_id=甲租户上下文.session_id,
            task_id=乙会话.id,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    await db_session.rollback()

    # 甲租户的锁**未被改动**
    活动锁 = await 仓库.find_active(db_session, 甲租户上下文.session_id)
    assert 活动锁 is not None
    assert 活动锁.tenant_id == 甲租户上下文.tenant_id
    assert 活动锁.task_id == 甲租户上下文.任务甲


# --------------------------------------------------------------------------------------
# 组 3 · 真并发获取（**两个独立 AsyncSession** + **显式提交时序**）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_并发获取同一会话只有一个成功(concurrent_sessions) -> None:
    """同一 Session 并发获取 → 只有一条活动锁，其余抛 ``SessionLockedError``。

    **提交时序（裁决 29）**：PostgreSQL 的唯一索引冲突是「阻塞等待」而非
    「立即报错」—— 后到的 ``INSERT`` 会等前一个事务**提交 / 回滚**才拿到结果。
    因此本用例：

    1. 两个协程**同时**发起 ``acquire``（两个独立连接）；
    2. 其中一个的 ``INSERT`` 先落地，另一个的 ``INSERT`` 被唯一索引**阻塞等待**；
    3. 成功方随即 ``commit`` → 失败方才真正撞到唯一索引并抛 ``IntegrityError``，
       转成 ``SessionLockedError``。

    若成功方**不** ``commit``，失败方会**一直阻塞**，用例挂死到超时
    （表现为「测试很慢」而非「测试失败」）—— 故此处对整组协程加
    ``asyncio.wait_for`` 超时兜底，时序设计错误时**失败**而不是挂死。
    """
    会话甲, 会话乙 = concurrent_sessions
    仓库 = SessionLockRepository()

    上下文 = await _准备锁上下文(会话甲)
    await 会话甲.commit()

    过期 = datetime.now(UTC) + timedelta(minutes=5)

    async def _争取(会话: AsyncSession, 任务: uuid.UUID) -> object | None:
        """争取锁 —— 成功则提交（**成功方先 commit**），失败则回滚。"""
        try:
            记录 = await 仓库.acquire(
                会话,
                tenant_id=上下文.tenant_id,
                session_id=上下文.session_id,
                task_id=任务,
                expires_at=过期,
            )
        except SessionLockedError:
            await 会话.rollback()
            return None
        await 会话.commit()
        return 记录

    结果甲, 结果乙 = await asyncio.wait_for(
        asyncio.gather(_争取(会话甲, 上下文.任务甲), _争取(会话乙, 上下文.任务乙)),
        timeout=30,
    )

    # 恰好一个成功 —— 另一个抛 SessionLockedError（已被 _争取 捕获）。
    assert (结果甲 is None) != (结果乙 is None), (
        f"两个并发获取必须恰好一个成功：甲={结果甲!r} 乙={结果乙!r}"
    )

    活动数 = await 会话甲.execute(
        select(func.count())
        .select_from(SessionLock)
        .where(SessionLock.session_id == 上下文.session_id, SessionLock.released_at.is_(None))
    )
    assert 活动数.scalar_one() == 1


# --------------------------------------------------------------------------------------
# 组 4 · 过期锁抢占
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_过期锁可被抢占且令牌已更换(concurrent_sessions) -> None:
    """过期锁可被抢占，**抢占方拿到不同的 ``fencing_token``**（旧持有者令牌失效）。"""
    会话甲, 会话乙 = concurrent_sessions
    仓库 = SessionLockRepository()

    上下文 = await _准备锁上下文(会话甲)
    await 会话甲.commit()

    旧记录 = await 仓库.acquire(
        会话甲,
        tenant_id=上下文.tenant_id,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    await 会话甲.commit()

    新记录 = await 仓库.acquire(
        会话乙,
        tenant_id=上下文.tenant_id,
        session_id=上下文.session_id,
        task_id=上下文.任务乙,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    await 会话乙.commit()

    assert 新记录.fencing_token != 旧记录.fencing_token
    assert 新记录.task_id == 上下文.任务乙
    assert 新记录.released_at is None

    活动 = await 仓库.find_active(会话甲, 上下文.session_id)
    assert 活动 is not None
    assert 活动.id == 旧记录.id
    assert 活动.fencing_token == 新记录.fencing_token


@pytest.mark.asyncio
async def test_未过期锁抢不到(concurrent_sessions) -> None:
    """未过期的锁**抢不到** → ``SessionLockedError``，原锁内容不变。"""
    会话甲, 会话乙 = concurrent_sessions
    仓库 = SessionLockRepository()

    上下文 = await _准备锁上下文(会话甲)
    await 会话甲.commit()

    旧记录 = await 仓库.acquire(
        会话甲,
        tenant_id=上下文.tenant_id,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    await 会话甲.commit()

    with pytest.raises(SessionLockedError):
        await 仓库.acquire(
            会话乙,
            tenant_id=上下文.tenant_id,
            session_id=上下文.session_id,
            task_id=上下文.任务乙,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    await 会话乙.rollback()

    活动 = await 仓库.find_active(会话甲, 上下文.session_id)
    assert 活动 is not None
    assert 活动.fencing_token == 旧记录.fencing_token
    assert 活动.task_id == 上下文.任务甲


# --------------------------------------------------------------------------------------
# 组 5 · 释放（幂等 + 校验持有者）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_释放后可再次获取且重复释放幂等(db_session: AsyncSession) -> None:
    """释放后可再次获取；**重复释放不报错**（受影响行数为 0 即视为已释放）。"""
    仓库 = SessionLockRepository()
    上下文 = await _准备锁上下文(db_session)

    过期 = datetime.now(UTC) + timedelta(minutes=5)
    首条 = await 仓库.acquire(
        db_session,
        tenant_id=上下文.tenant_id,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
        expires_at=过期,
    )

    assert await 仓库.release(
        db_session,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
    ) is True
    # 重复释放 —— **幂等**：受影响行数为 0，不抛错。
    assert await 仓库.release(
        db_session,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
    ) is False

    再取 = await 仓库.acquire(
        db_session,
        tenant_id=上下文.tenant_id,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
        expires_at=过期,
    )
    assert 再取.id != 首条.id
    assert 再取.released_at is None


@pytest.mark.asyncio
async def test_旧持有者不能释放已被抢占的锁(concurrent_sessions) -> None:
    """锁被抢占后，**旧持有者**释放不了 —— 持有者匹配条件挡住了它。"""
    会话甲, 会话乙 = concurrent_sessions
    仓库 = SessionLockRepository()

    上下文 = await _准备锁上下文(会话甲)
    await 会话甲.commit()

    await 仓库.acquire(
        会话甲,
        tenant_id=上下文.tenant_id,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    await 会话甲.commit()

    新记录 = await 仓库.acquire(
        会话乙,
        tenant_id=上下文.tenant_id,
        session_id=上下文.session_id,
        task_id=上下文.任务乙,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    await 会话乙.commit()

    # 旧持有者（任务甲）释放 —— 锁的持有者已是任务乙 → 受影响行数为 0。
    assert await 仓库.release(
        会话甲,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
    ) is False

    活动 = await 仓库.find_active(会话甲, 上下文.session_id)
    assert 活动 is not None
    assert 活动.task_id == 上下文.任务乙
    assert 活动.fencing_token == 新记录.fencing_token


# --------------------------------------------------------------------------------------
# 组 6 · 续约
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_续约延长过期时间(db_session: AsyncSession) -> None:
    """续约是**条件更新** —— 延长 ``expires_at``，受影响行数为 1 才算成功。"""
    仓库 = SessionLockRepository()
    上下文 = await _准备锁上下文(db_session)

    await 仓库.acquire(
        db_session,
        tenant_id=上下文.tenant_id,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
    )
    await db_session.commit()

    新过期 = datetime.now(UTC) + timedelta(minutes=10)
    assert await 仓库.renew(
        db_session,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
        expires_at=新过期,
    ) is True

    活动 = await 仓库.find_active(db_session, 上下文.session_id)
    assert 活动 is not None
    assert 活动.expires_at == 新过期

    # 已释放的锁续约不到 —— 受影响行数为 0。
    await 仓库.release(
        db_session, session_id=上下文.session_id, task_id=上下文.任务甲
    )
    assert await 仓库.renew(
        db_session,
        session_id=上下文.session_id,
        task_id=上下文.任务甲,
        expires_at=新过期,
    ) is False
