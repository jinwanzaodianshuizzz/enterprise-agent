"""消息仓储与消息编排器的集成测试（Phase 1.2 · EA-1120-T02 / T03）。

覆盖：

1. **追加与读取** —— 消息落库后能按会话列出（按 ``seq`` 升序）；
2. **``seq`` 分配** —— 会话内单调递增（``max(seq) + 1``）；
3. **唯一约束** —— 同一会话内重复 ``seq`` ⇒ 事务失败（**不产生错序数据**）；
4. **可见性过滤** —— 跨租户 / 跨用户的会话**不可见**；
5. **``touch``** —— 刷新 ``updated_at`` 且按**受影响行数**判定成败。

真实 PostgreSQL，**不 mock** 约束行为。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 导入即把业务表登记进共享 MetaData —— 跨 Schema 外键的目标表
# 必须已登记，否则 flush 时抛 NoReferencedTableError。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.infrastructure.database.session import transaction
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.message.models import MessageRole
from enterprise_agent.runtime.message.repository import MessageRepository
from enterprise_agent.runtime.session.models import AgentSession
from enterprise_agent.runtime.session.repository import SessionRepository

from .repo_helpers import seed_session, seed_tenant, seed_user

pytestmark = [pytest.mark.integration, pytest.mark.database]


# --------------------------------------------------------------------------------------
# Message Repository
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_消息仓储追加后按会话读出(db_session: AsyncSession) -> None:
    """追加两条消息后能按 ``seq`` 升序读出，字段一致。"""
    repo = MessageRepository()
    tenant = await seed_tenant(db_session)
    会话 = await seed_session(db_session, tenant)

    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.USER.value,
        content="你好",
        seq=1,
    )
    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.ASSISTANT.value,
        content="你好，有什么可以帮你？",
        seq=2,
    )
    await db_session.commit()

    消息们 = await repo.list_by_session(db_session, 会话.id)

    assert [消息.seq for 消息 in 消息们] == [1, 2]
    assert [消息.role for 消息 in 消息们] == ["user", "assistant"]
    assert 消息们[1].content == "你好，有什么可以帮你？"


@pytest.mark.asyncio
async def test_消息仓储统计条数(db_session: AsyncSession) -> None:
    """条数只统计**该会话**的消息。"""
    repo = MessageRepository()
    tenant = await seed_tenant(db_session)
    会话 = await seed_session(db_session, tenant)
    另一个会话 = await seed_session(db_session, tenant)

    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.USER.value,
        content="你好",
        seq=1,
    )
    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=另一个会话.id,
        role=MessageRole.USER.value,
        content="另一段",
        seq=1,
    )
    await db_session.commit()

    assert await repo.count_by_session(db_session, 会话.id) == 1
    assert await repo.count_by_session(db_session, 另一个会话.id) == 1


@pytest.mark.asyncio
async def test_下一个序号是最大值加一(db_session: AsyncSession) -> None:
    """空会话从 **1** 开始；已有消息时是 ``max + 1``。"""
    repo = MessageRepository()
    tenant = await seed_tenant(db_session)
    会话 = await seed_session(db_session, tenant)

    assert await repo.next_seq(db_session, 会话.id) == 1

    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.USER.value,
        content="你好",
        seq=1,
    )
    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.ASSISTANT.value,
        content="你好",
        seq=2,
    )
    await db_session.commit()

    assert await repo.next_seq(db_session, 会话.id) == 3


@pytest.mark.asyncio
async def test_同一会话内重复序号撞唯一约束(db_session: AsyncSession) -> None:
    """重复 ``(session_id, seq)`` ⇒ **事务失败**（数据库层兜底，不产生错序数据）。"""
    repo = MessageRepository()
    tenant = await seed_tenant(db_session)
    会话 = await seed_session(db_session, tenant)

    await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.USER.value,
        content="第一条",
        seq=1,
    )
    await db_session.commit()

    with pytest.raises(IntegrityError):
        await repo.append(
            db_session,
            tenant_id=tenant.id,
            session_id=会话.id,
            role=MessageRole.USER.value,
            content="重复序号",
            seq=1,
        )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_消息的task_id与run_id本阶段恒为空(db_session: AsyncSession) -> None:
    """``task_id`` / ``run_id`` 本阶段**恒为 NULL**（ADR-0039 D3）。"""
    repo = MessageRepository()
    tenant = await seed_tenant(db_session)
    会话 = await seed_session(db_session, tenant)

    消息 = await repo.append(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.ASSISTANT.value,
        content="你好",
        seq=1,
    )
    await db_session.commit()

    assert 消息.task_id is None
    assert 消息.run_id is None


@pytest.mark.asyncio
async def test_消息角色取值受CHECK约束(db_session: AsyncSession) -> None:
    """``role`` 的取值域由 **CHECK 约束**守住 —— 非法值撞约束。"""
    repo = MessageRepository()
    tenant = await seed_tenant(db_session)
    会话 = await seed_session(db_session, tenant)

    with pytest.raises(IntegrityError):
        await repo.append(
            db_session,
            tenant_id=tenant.id,
            session_id=会话.id,
            role="human",  # 不是合法取值
            content="你好",
            seq=1,
        )
    await db_session.rollback()


# --------------------------------------------------------------------------------------
# Message Manager
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_消息编排器自动分配序号(db_session: AsyncSession) -> None:
    """编排器**自动分配** ``seq`` —— 调用方不传。"""
    manager = MessageManager()
    tenant = await seed_tenant(db_session)
    会话 = await seed_session(db_session, tenant)

    第一条 = await manager.append_message(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.USER.value,
        content="你好",
    )
    第二条 = await manager.append_message(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.ASSISTANT.value,
        content="你好",
    )
    await db_session.commit()

    assert 第一条.seq == 1
    assert 第二条.seq == 2


@pytest.mark.asyncio
async def test_消息编排器读回历史(db_session: AsyncSession) -> None:
    """读回历史按 ``seq`` 升序。"""
    manager = MessageManager()
    tenant = await seed_tenant(db_session)
    会话 = await seed_session(db_session, tenant)

    await manager.append_message(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.USER.value,
        content="第一条",
    )
    await manager.append_message(
        db_session,
        tenant_id=tenant.id,
        session_id=会话.id,
        role=MessageRole.ASSISTANT.value,
        content="第二条",
    )
    await db_session.commit()

    消息们 = await manager.list_messages(db_session, 会话.id)

    assert [消息.content for 消息 in 消息们] == ["第一条", "第二条"]
    assert await manager.count_messages(db_session, 会话.id) == 2


# --------------------------------------------------------------------------------------
# Session Repository —— Phase 1.2 增补的归属过滤与列表
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_会话列表只返回当前身份可见的会话(db_session: AsyncSession) -> None:
    """跨租户 / 跨用户的会话**不可见**。"""
    repo = SessionRepository()
    tenant = await seed_tenant(db_session)
    用户 = await seed_user(db_session, tenant)
    另一个用户 = await seed_user(db_session, tenant, username="u-2")
    另一个租户 = await seed_tenant(db_session, code="t-2")

    本人的 = await seed_session(db_session, tenant, user=用户)
    他人的 = await seed_session(db_session, tenant, user=另一个用户)
    跨租户的 = await seed_session(db_session, 另一个租户)
    await db_session.commit()

    会话们 = await repo.list_by_tenant(
        db_session,
        tenant_id=tenant.id,
        user_id=用户.id,
        limit=50,
        offset=0,
    )

    会话ID们 = {会话.id for 会话 in 会话们}
    assert 本人的.id in 会话ID们
    assert 他人的.id not in 会话ID们
    assert 跨租户的.id not in 会话ID们


@pytest.mark.asyncio
async def test_创建者为空的会话对同租户可见(db_session: AsyncSession) -> None:
    """``created_by`` 可空是 DDL 事实 —— NULL 行对同租户可见。"""
    repo = SessionRepository()
    tenant = await seed_tenant(db_session)
    用户 = await seed_user(db_session, tenant)

    无主 = await seed_session(db_session, tenant)
    await db_session.commit()

    会话们 = await repo.list_by_tenant(
        db_session,
        tenant_id=tenant.id,
        user_id=用户.id,
        limit=50,
        offset=0,
    )

    assert 无主.id in {会话.id for 会话 in 会话们}


@pytest.mark.asyncio
async def test_按主键查找会话校验归属(db_session: AsyncSession) -> None:
    """``find_by_id_for_owner`` —— 不存在或不可见都返回 ``None``。"""
    repo = SessionRepository()
    tenant = await seed_tenant(db_session)
    用户 = await seed_user(db_session, tenant)
    另一个用户 = await seed_user(db_session, tenant, username="u-2")

    会话 = await seed_session(db_session, tenant, user=用户)
    await db_session.commit()

    可见 = await repo.find_by_id_for_owner(
        db_session,
        session_id=会话.id,
        tenant_id=tenant.id,
        user_id=用户.id,
    )
    不可见 = await repo.find_by_id_for_owner(
        db_session,
        session_id=会话.id,
        tenant_id=tenant.id,
        user_id=另一个用户.id,
    )
    不存在 = await repo.find_by_id_for_owner(
        db_session,
        session_id=uuid.uuid4(),
        tenant_id=tenant.id,
        user_id=用户.id,
    )

    assert 可见 is not None
    assert 可见.id == 会话.id
    assert 不可见 is None
    assert 不存在 is None


@pytest.mark.asyncio
async def test_会话列表按更新时间倒序(db_session: AsyncSession) -> None:
    """排序按 ``updated_at`` **倒序** —— 最近活跃在前。"""
    repo = SessionRepository()
    tenant = await seed_tenant(db_session)
    用户 = await seed_user(db_session, tenant)

    旧的 = await seed_session(db_session, tenant, user=用户)
    新的 = await seed_session(db_session, tenant, user=用户)
    await db_session.commit()

    # 显式拉开 ``updated_at`` —— 避免同毫秒写入导致排序不确定。
    await db_session.execute(
        update(AgentSession)
        .where(AgentSession.id == 旧的.id)
        .values(updated_at="2020-01-01T00:00:00Z")
    )
    await db_session.commit()

    会话们 = await repo.list_by_tenant(
        db_session,
        tenant_id=tenant.id,
        user_id=用户.id,
        limit=50,
        offset=0,
    )

    assert 会话们[0].id == 新的.id
    assert 会话们[-1].id == 旧的.id


@pytest.mark.asyncio
async def test_刷新会话更新时间(
    db_session: AsyncSession,
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``touch`` 刷新 ``updated_at`` —— 按**受影响行数**判定成败。

    **用独立库路径** —— ``db_session`` 的外层事务永不提交，
    ``touch`` 的写入在读路径上**不可见**；这里验证的是「确实刷新了
    且不存在时返回 ``False``」，走能真正提交的独立库。
    """
    repo = SessionRepository()

    # **在独立库里建会话** —— ``db_session`` 的外层事务永不提交，
    # 那边建的行在独立库里**不存在**。
    async with transaction(standalone_session_factory) as session:
        tenant = await seed_tenant(session)
        会话 = await seed_session(session, tenant)
        会话ID = 会话.id

    async with transaction(standalone_session_factory) as session:
        assert await repo.touch(session, 会话ID) is True
        assert await repo.touch(session, uuid.uuid4()) is False
