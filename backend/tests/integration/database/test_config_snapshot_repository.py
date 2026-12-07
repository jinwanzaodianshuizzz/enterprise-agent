"""配置快照**只读**仓储的集成测试（Phase 2.0e · EA-2E0-T01 · 规格 §9.4）。

**真 PostgreSQL** —— 选取规则（版本最大 / 已发布 / 租户隔离）
替身证明不了任何事。

覆盖：

1. **选取规则** —— 同租户多条已发布快照 → 返回 ``config_version`` **最大**的；
2. **未发布不算** —— ``DRAFT`` / ``ARCHIVED`` 修订 → 返回 ``None``；
3. **零快照** → 返回 ``None``；
4. **返回值与库里那行逐字相等**；
5. **租户隔离** —— 别的租户的快照看不见。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

# 导入即把业务表登记进共享 MetaData —— 跨 Schema 外键的目标表
# 必须已登记，否则 flush 时抛 NoReferencedTableError。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.application.config.models import (
    AgentConfig,
    ConfigRevision,
    ConfigScope,
    ConfigSnapshot,
    ConfigStatus,
    ConfigType,
)
from enterprise_agent.application.config.repository import ConfigSnapshotRepository

from .repo_helpers import seed_tenant

pytestmark = [pytest.mark.integration, pytest.mark.database]


async def _造配置链(
    session: AsyncSession,
    *,
    租户id: uuid.UUID,
    修订状态: str = ConfigStatus.PUBLISHED.value,
    配置状态: str = ConfigStatus.PUBLISHED.value,
    已发布: bool = True,
    版本号: int = 1,
) -> ConfigSnapshot:
    """造出一条配置链（GLOBAL 配置 + 修订 + 租户级快照）。

    :param session: 数据库会话。
    :param 租户id: 快照所属租户。
    :param 修订状态: 修订的状态（``DRAFT`` / ``PUBLISHED`` / ``ARCHIVED``）。
    :param 配置状态: 配置主体的状态。
    :param 已发布: 快照是否**已发布**（``published_at`` 已设置）。
    :param 版本号: 快照的 ``config_version``。
    :return: 造出的快照行。
    """
    config = AgentConfig(
        tenant_id=None,
        scope=ConfigScope.GLOBAL.value,
        config_type=ConfigType.AGENT_RUNTIME.value,
        name=f"测试配置-{uuid.uuid4().hex[:8]}",
        status=配置状态,
    )
    session.add(config)
    await session.flush()

    revision = ConfigRevision(
        config_id=config.id,
        revision_no=1,
        config_content={"model": "test"},
        status=修订状态,
        published_at=datetime.now(UTC),
    )
    session.add(revision)
    await session.flush()

    snapshot = ConfigSnapshot(
        tenant_id=租户id,
        config_id=config.id,
        revision_id=revision.id,
        config_version=版本号,
        config_content={"model": "test"},
        content_hash="hash-" + uuid.uuid4().hex[:16],
        published_at=datetime.now(UTC) if 已发布 else None,
    )
    session.add(snapshot)
    await session.flush()
    return snapshot


@pytest.mark.asyncio
async def test_取config_version最大的已发布快照(db_session: AsyncSession) -> None:
    """同租户多条已发布快照 → 返回 ``config_version`` **最大**的那条。"""
    repo = ConfigSnapshotRepository()
    tenant = await seed_tenant(db_session)

    低版 = await _造配置链(db_session, 租户id=tenant.id, 版本号=1)
    高版 = await _造配置链(db_session, 租户id=tenant.id, 版本号=7)
    await db_session.commit()

    结果 = await repo.find_published_for_tenant(db_session, tenant.id)

    assert 结果 is not None
    assert 结果.id == 高版.id
    assert 结果.config_version == 7
    assert 结果.id != 低版.id


@pytest.mark.asyncio
async def test_未发布的修订不算已发布(db_session: AsyncSession) -> None:
    """修订处于 ``DRAFT`` / ``ARCHIVED`` → **不构成**已发布的配置版本。"""
    repo = ConfigSnapshotRepository()
    tenant = await seed_tenant(db_session)

    await _造配置链(db_session, 租户id=tenant.id, 修订状态=ConfigStatus.DRAFT.value)
    await db_session.commit()

    assert await repo.find_published_for_tenant(db_session, tenant.id) is None


@pytest.mark.asyncio
async def test_未发布时间的快照不算已发布(db_session: AsyncSession) -> None:
    """``published_at`` 未设置 → 不算已发布。"""
    repo = ConfigSnapshotRepository()
    tenant = await seed_tenant(db_session)

    await _造配置链(db_session, 租户id=tenant.id, 已发布=False)
    await db_session.commit()

    assert await repo.find_published_for_tenant(db_session, tenant.id) is None


@pytest.mark.asyncio
async def test_零快照返回None(db_session: AsyncSession) -> None:
    """该租户一条快照都没有 → 返回 ``None``。"""
    repo = ConfigSnapshotRepository()
    tenant = await seed_tenant(db_session)
    await db_session.commit()

    assert await repo.find_published_for_tenant(db_session, tenant.id) is None


@pytest.mark.asyncio
async def test_返回值与库里那行逐字相等(db_session: AsyncSession) -> None:
    """返回值的 ``id`` 与库里那行的 ``id`` **逐字相等**。"""
    repo = ConfigSnapshotRepository()
    tenant = await seed_tenant(db_session)

    快照 = await _造配置链(db_session, 租户id=tenant.id)
    await db_session.commit()

    结果 = await repo.find_published_for_tenant(db_session, tenant.id)

    assert 结果 is not None
    assert 结果.id == 快照.id
    assert 结果.tenant_id == 快照.tenant_id
    assert 结果.config_id == 快照.config_id
    assert 结果.revision_id == 快照.revision_id
    assert 结果.config_version == 快照.config_version
    assert 结果.content_hash == 快照.content_hash


@pytest.mark.asyncio
async def test_别的租户的快照看不见(db_session: AsyncSession) -> None:
    """租户隔离 —— 别的租户发布过快照也不影响本租户。"""
    repo = ConfigSnapshotRepository()
    本租户 = await seed_tenant(db_session)
    他租户 = await seed_tenant(db_session)

    await _造配置链(db_session, 租户id=他租户.id)
    await db_session.commit()

    assert await repo.find_published_for_tenant(db_session, 本租户.id) is None
