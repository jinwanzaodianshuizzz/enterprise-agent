"""并发夹具自身的测试（Phase 2.0A · EA-2A0-T01）。

本文件是**夹具的证伪测试** —— 它要证明的**不是**「跑通」，而是：

1. 两个 session **确实是两个连接**（DBAPI 连接对象不同 + PostgreSQL 后端
   进程号不同）；
2. 两个 session **确实是并发**（``asyncio.Barrier`` 同步起跑 + ``gather``，
   而不是顺序 await —— 顺序 await 证伪不了任何竞态）；
3. **未提交的写入互不可见**（MVCC 真实行为，不是「顺序执行」的假象）；
4. **先提交后另一方才看得见**（PostgreSQL 唯一索引冲突是「阻塞等待」而非
   「立即报错」，可见性断言必须先 ``commit`` 再观察）。

同时证明**提交是真的提交**：用一个**第三个独立连接**观察已提交的行 ——
若提交只是释放了外层事务的 savepoint，外部连接就看不到它。

标记：``integration`` + ``database``。
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from enterprise_agent.application.iam.models import Tenant

from . import concurrent_engine as concurrent_engine
from . import concurrent_sessions as concurrent_sessions

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 并发用例的等待上限 —— 把「挂死」转成「失败」而不是让整场测试卡住。
并发超时秒数 = 30

#: 等待「后到者确实被阻塞」的轮询上限（秒）。
阻塞检测超时秒数 = 10


def _唯一码(前缀: str) -> str:
    """生成用例内唯一的租户编码。"""
    return f"{前缀}-{uuid.uuid4().hex[:8]}"


async def _按编码查租户ID(session: AsyncSession, code: str) -> list[object]:
    """按 ``code`` 查租户 ID 列表（只取主键列，绕开 ORM 身份映射缓存）。"""
    结果 = await session.execute(select(Tenant.id).where(Tenant.code == code))
    return list(结果.scalars().all())


@pytest.mark.asyncio
async def test_两个会话各自持有独立连接(
    concurrent_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """两个 session 必须是**两个独立连接**，而不是同一连接上的两个会话。

    两层证据：

    * DBAPI 层：``AsyncConnection`` 对象与底层 DBAPI 连接对象均不相同；
    * 服务端层：``pg_backend_pid()`` 返回的**后端进程号**不同 ——
      这才是「真的两条独立连接」的证据。
    """
    会话一, 会话二 = concurrent_sessions

    连接一 = await 会话一.connection()
    连接二 = await 会话二.connection()
    assert 连接一 is not 连接二, "两个 session 拿到了同一个 AsyncConnection"
    # ``AsyncConnection.connection`` 在异步方言下不可用（可能重连），
    # 取底层 DBAPI 连接要走 ``get_raw_connection().driver_connection``。
    原始一 = (await 连接一.get_raw_connection()).driver_connection
    原始二 = (await 连接二.get_raw_connection()).driver_connection
    assert 原始一 is not 原始二, "两个 session 共用了同一个 DBAPI 连接"

    进程号一 = await 会话一.scalar(text("SELECT pg_backend_pid()"))
    进程号二 = await 会话二.scalar(text("SELECT pg_backend_pid()"))
    assert 进程号一 is not None and 进程号二 is not None
    assert 进程号一 != 进程号二, (
        f"两个 session 落在同一个 PostgreSQL 后端进程（pid={进程号一}）—— 不是独立连接"
    )


@pytest.mark.asyncio
async def test_并发下未提交写入互不可见且提交后可见(
    concurrent_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """真并发下的可见性：**未提交互不可见**，**提交后才可见**。

    用 ``asyncio.Barrier`` 让两个协程**同时在飞**：
    双方都把 INSERT 发出（``flush``，未提交）且**各自持有打开的事务**之后
    才互相观察 —— 若两个 session 共享了同一事务，屏障一放行就能看见对方的行，
    断言立刻失败。顺序 await 观察不到这一点（这正是本票存在的理由）。

    提交时序是显式的：可见性断言放在 ``commit`` **之后**。
    """
    会话一, 会话二 = concurrent_sessions
    编码一 = _唯一码("conc-a")
    编码二 = _唯一码("conc-b")

    起跑屏障 = asyncio.Barrier(2)
    观察屏障 = asyncio.Barrier(2)

    async def 写入并观察(
        session: AsyncSession, 自身编码: str, 对方编码: str
    ) -> None:
        session.add(Tenant(code=自身编码, name=自身编码))
        # INSERT 已发往服务端，但**未提交** —— 对方此刻不该看得见。
        await session.flush()
        # 双方都已在飞：这一句之后，两个事务同时处于打开状态。
        await 起跑屏障.wait()
        assert session.in_transaction(), "本 session 的事务没有保持打开 —— 并发断言失去意义"
        assert await _按编码查租户ID(session, 对方编码) == [], (
            "看到了对方**未提交**的写入 —— 可见性被破坏，或两个 session 共享了事务"
        )
        # 双方都完成了「未提交不可见」的观察，再进入提交阶段。
        await 观察屏障.wait()
        await session.commit()

    await asyncio.wait_for(
        asyncio.gather(
            写入并观察(会话一, 编码一, 编码二),
            写入并观察(会话二, 编码二, 编码一),
        ),
        timeout=并发超时秒数,
    )

    # 提交之后才观察 —— 对方已提交，应看得见。
    assert await _按编码查租户ID(会话一, 编码二) != [], "对方已提交，本方却看不到"
    assert await _按编码查租户ID(会话二, 编码一) != [], "对方已提交，本方却看不到"


@pytest.mark.asyncio
async def test_提交对第三个独立连接真实可见(
    concurrent_engine: AsyncEngine,
    concurrent_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """``commit`` 是**真提交**，不是「释放外层事务的 savepoint」。

    对照快路径夹具 ``db_session``：那里的 ``session.commit()`` 只释放 savepoint，
    外层事务永不提交，其他连接永远看不到写入。
    并发夹具**没有**外层事务，因此提交必须对**第三个独立连接**可见 ——
    这是「两个 session 不共享外层事务」最直接的证据。
    """
    会话一, _ = concurrent_sessions
    编码 = _唯一码("conc-real")

    会话一.add(Tenant(code=编码, name=编码))
    await 会话一.commit()

    async with concurrent_engine.connect() as 连接:
        结果 = await 连接.execute(
            text("SELECT id FROM iam.tenant WHERE code = :code"), {"code": 编码}
        )
        行 = 结果.all()
    assert len(行) == 1, (
        "第三个独立连接看不到已提交的行 —— 说明 commit 只释放了 savepoint，"
        "并发夹具错误地共享了外层事务"
    )


@pytest.mark.asyncio
async def test_唯一索引冲突时后到者阻塞等待先到者提交(
    concurrent_engine: AsyncEngine,
    concurrent_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """PostgreSQL 的唯一索引冲突是**阻塞等待**而非「立即报错」。

    这是 §六「并发时序纪律」第 19 条的直接验证：
    后到的 ``INSERT`` 会**等**前一个事务提交 / 回滚才拿到结果。
    因此：

    * 后到者必须被观察到**真的处于锁等待**（``pg_stat_activity`` 里
      ``wait_event_type = 'Lock'``）—— 顺序执行不会产生锁等待；
    * 断言「只成功一个」必须**让成功方先提交**，否则失败方会一直阻塞，
      用例挂死到超时（表现为「测试很慢」而非「测试失败」）。

    本用例显式设计提交时序：**先提交方先 commit**，后提交方随后撞约束报错。
    """
    会话一, 会话二 = concurrent_sessions
    编码 = _唯一码("conc-dup")

    会话一.add(Tenant(code=编码, name="先到"))
    await 会话一.flush()

    # 后到者：插入同一唯一键的租户 —— 会被 PostgreSQL 挂在唯一索引上。
    async def 后到者插入() -> None:
        会话二.add(Tenant(code=编码, name="后到"))
        await 会话二.flush()

    后到任务 = asyncio.create_task(后到者插入())
    try:
        # 用服务端视图证明「后到者确实被阻塞」，而不是靠 sleep 猜。
        assert await _等待锁等待(concurrent_engine), (
            "没有观察到任何处于锁等待的后端 —— 两个 session 很可能不是真并发"
        )
        # 成功方先提交 —— 后到者此刻才会拿到唯一约束冲突的结果。
        await 会话一.commit()
        with pytest.raises(IntegrityError):
            await asyncio.wait_for(后到任务, timeout=并发超时秒数)
    finally:
        if not 后到任务.done():
            后到任务.cancel()
            # 等取消真正完成，避免遗留「任务已销毁但仍在飞」的告警。
            await asyncio.gather(后到任务, return_exceptions=True)
        # 冲突后事务处于中止状态，必须回滚才能释放连接上的锁。
        await 会话二.rollback()


async def _等待锁等待(engine: AsyncEngine) -> bool:
    """轮询 ``pg_stat_activity``，直到观察到处于**锁等待**的后端。

    这是「真并发」的**服务端**证据：只有当两个事务在同一张表的同一唯一键上
    真正撞上时，PostgreSQL 才会把后到者挂在 ``Lock`` 上等待。

    :return: 是否观察到锁等待。
    """
    async with engine.connect() as 连接:
        循环 = asyncio.get_running_loop()
        截止 = 循环.time() + 阻塞检测超时秒数
        while 循环.time() < 截止:
            结果 = await 连接.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() "
                    "AND wait_event_type = 'Lock' "
                    "AND pid <> pg_backend_pid()"
                )
            )
            if 结果.scalar_one() > 0:
                return True
            await asyncio.sleep(0.05)
    return False
