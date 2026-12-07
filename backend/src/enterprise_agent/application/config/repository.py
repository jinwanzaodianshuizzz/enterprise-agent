"""配置快照的**只读**仓储（Phase 2.0e · EA-2E0-T01 · 规格 §9.4）。

**这个模块只有读方法** —— 这是**形状约束**，不是风格偏好：

* **生产代码一行不写配置表**（ADR-0041 D2）——
  配置表保持「PostgreSQL 为事实来源、发布后不可变」的只读语义；
  快照的语义是「**已发布的**不可变配置版本」，
  **不得**为每个 Task 现场造行（那会把「版本」变成运行日志表）；
* 写路径**只在** ``scripts/seed_data.py``（运维脚本）里。

因此本仓储**刻意不继承**
:class:`~enterprise_agent.infrastructure.database.repository.Repository` 基座 ——
基座带来的通用方法会**扩大公开面**，而这里的公开面必须**只有一个读方法**
（验收项 A10 对此做**源码级断言**）。既有的四条 Repository 纪律
（外部传入会话、不开事务、不吞异常、不返回裸 ORM 对象）**逐条遵守**。

**「已发布」的口径** —— DDL 里 ``app.config_snapshot`` **没有** ``status`` 列
（快照是发布动作的产物，不是可流转状态的实体）；「已发布」由三件事共同表达：

1. ``config_snapshot.published_at`` **已设置**；
2. 它引用的 ``config_revision.status = 'PUBLISHED'``；
3. 它引用的 ``agent_config.status = 'PUBLISHED'``。

第 2、3 条靠**内连接**表达 —— 快照引用一个草稿修订或已归档配置时，
那条快照**不是**「当前生效的配置版本」，端点据此返回 503。

**选取规则** —— 该租户所有已发布快照中 ``config_version`` **最大**的那条。
**不按 ``published_at`` 排序** —— 同一事务批量发布时它可能相同，排序不稳定；
``config_version`` 是**发布时递增的版本号**，与「版本」一一对应（规格 D18）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.application.config.models import (
    AgentConfig,
    ConfigRevision,
    ConfigSnapshot,
    ConfigStatus,
)

__all__ = ["ConfigSnapshotRecord", "ConfigSnapshotRepository"]


@dataclass(frozen=True)
class ConfigSnapshotRecord:
    """配置快照的领域值对象 —— 与 ORM 对象**解耦**。

    冻结 dataclass：值语义，不随会话状态变化。

    :param id: 快照标识 —— Task 的 ``config_snapshot_id`` 取的就是它。
    :param tenant_id: 所属租户。
    :param config_id: 配置主体标识。
    :param revision_id: 配置修订标识。
    :param config_version: 配置版本号（发布时递增）。
    :param content_hash: 内容哈希（不可变快照的一致性凭据）。
    """

    id: uuid.UUID
    tenant_id: uuid.UUID
    config_id: uuid.UUID
    revision_id: uuid.UUID
    config_version: int
    content_hash: str


def _to_record(obj: ConfigSnapshot) -> ConfigSnapshotRecord:
    """ORM 对象 → 领域值对象。"""
    return ConfigSnapshotRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        config_id=obj.config_id,
        revision_id=obj.revision_id,
        config_version=obj.config_version,
        content_hash=obj.content_hash,
    )


class ConfigSnapshotRepository:
    """配置快照仓储 —— **只有读方法**。

    **不持有连接** —— 方法一律接收**外部传入**的 ``AsyncSession``，
    事务边界由调用方划定（与既有 Repository 纪律一致）。

    **不返回裸 ORM 对象** —— 返回 :class:`ConfigSnapshotRecord` 值对象。
    """

    async def find_published_for_tenant(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
    ) -> ConfigSnapshotRecord | None:
        """取该租户**已发布**的快照中 ``config_version`` **最大**的那条。

        **无则返回 ``None``** —— 调用方据此判定「本租户尚未开通配置」
        （接入层落 503 ``DEPENDENCY_UNAVAILABLE``）。

        **不开事务、不提交** —— 外部传入的会话。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param tenant_id: 租户标识。
        :return: 配置快照的领域值对象；本租户无已发布快照时返回 ``None``。
        """
        statement = (
            select(ConfigSnapshot)
            .join(ConfigRevision, ConfigRevision.id == ConfigSnapshot.revision_id)
            .join(AgentConfig, AgentConfig.id == ConfigSnapshot.config_id)
            .where(
                ConfigSnapshot.tenant_id == tenant_id,
                ConfigSnapshot.published_at.is_not(None),
                ConfigRevision.status == ConfigStatus.PUBLISHED.value,
                AgentConfig.status == ConfigStatus.PUBLISHED.value,
            )
            .order_by(ConfigSnapshot.config_version.desc())
            .limit(1)
        )
        result = await session.execute(statement)
        obj = result.scalars().first()
        if obj is None:
            return None
        return _to_record(obj)
