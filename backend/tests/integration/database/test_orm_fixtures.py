"""ORM 夹具自身的测试（Phase 0.5C-01 · EA-05C01-T03 · Issue #19）。

验证 Spec D12 的两条硬要求：

1. **savepoint 组合可用** —— SQLAlchemy ≥ 2.0 + ``create_savepoint`` +
   psycopg 异步，``session.commit()`` 只释放 savepoint，**不提交外层事务**；
2. **快路径零污染** —— 用例 A 写入 → 用例 B 查不到。

用例顺序**由文件内的定义顺序保证**（pytest 默认按定义顺序执行）；
「用例 A → 用例 B」通过模块级变量串联 —— 跨用例共享状态在这里**是被测行为
本身**（隔离失效时 B 能看到 A 的数据），不是用例间的隐式耦合。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from enterprise_agent.application.iam.models import Tenant
from enterprise_agent.runtime.session.models import AgentSession
from enterprise_agent.shared.utils.ids import new_uuid7

pytestmark = [pytest.mark.integration, pytest.mark.database]


#: 上一个用例写入的租户 ID（跨用例串联，用于「查不到」断言）。
_上一用例写入的租户ID: uuid.UUID | None = None


async def _写入租户(session: AsyncSession, code: str) -> Tenant:
    """在当前会话里写入一个租户并返回其 ORM 对象。"""
    tenant = Tenant(code=code, name=code)
    session.add(tenant)
    await session.flush()
    return tenant


@pytest.mark.asyncio
async def test_savepoint模式可用_提交不落库(
    db_engine: AsyncEngine, db_session: AsyncSession
) -> None:
    """``session.commit()`` 只释放 savepoint，外层事务**未提交**。

    验证方式：用**另一个连接**（``db_engine`` 上的新连接）查同一行 ——
    查不到即证明外层事务没有被提交。
    """
    code = f"savepoint-{uuid.uuid4().hex[:8]}"
    tenant = await _写入租户(db_session, code)
    await db_session.commit()

    assert tenant.id is not None

    async with db_engine.connect() as connection:
        found = await connection.execute(select(Tenant.id).where(Tenant.code == code))
        assert found.first() is None, "外层事务被提交了 —— savepoint 模式失效"


@pytest.mark.asyncio
async def test_用例A写入(db_session: AsyncSession) -> None:
    """用例 A 写入一行并提交（外层事务仍未提交）。"""
    global _上一用例写入的租户ID

    code = f"isolation-{uuid.uuid4().hex[:8]}"
    tenant = await _写入租户(db_session, code)
    await db_session.commit()

    # 本用例内可见
    found = await db_session.execute(select(Tenant).where(Tenant.id == tenant.id))
    assert found.first() is not None

    _上一用例写入的租户ID = tenant.id


@pytest.mark.asyncio
async def test_用例B查不到用例A的写入(db_session: AsyncSession) -> None:
    """上一个用例写入的数据在本用例**查不到** —— 用例之间零污染。"""
    assert _上一用例写入的租户ID is not None
    found = await db_session.execute(
        select(Tenant).where(Tenant.id == _上一用例写入的租户ID)
    )
    assert found.first() is None, "用例之间出现数据污染 —— 回滚隔离失效"


@pytest.mark.asyncio
async def test_跨表写入可读(db_session: AsyncSession) -> None:
    """快路径能正常写入 Runtime 侧表（不只是 IAM 表）。"""
    tenant = Tenant(code=f"rt-{uuid.uuid4().hex[:8]}", name="rt")
    db_session.add(tenant)
    await db_session.flush()

    session_row = AgentSession(
        tenant_id=tenant.id,
        thread_id=new_uuid7(),
        title="快路径",
    )
    db_session.add(session_row)
    await db_session.commit()

    found = await db_session.execute(
        select(AgentSession).where(AgentSession.id == session_row.id)
    )
    assert found.first() is not None
