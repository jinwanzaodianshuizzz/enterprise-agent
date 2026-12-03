"""配置领域模型（``app.agent_config`` / ``app.config_revision`` / ``app.config_snapshot``）。

配置**以 PostgreSQL 为事实来源**（CLAUDE.md §5.4），三张表构成一条链路：

* ``agent_config`` —— 配置**主体**（有名字、有作用域、有类型）。
* ``config_revision`` —— 配置的**修订**（同一配置的第 N 版内容）。
* ``config_snapshot`` —— 发布时冻结的**不可变快照**，Task 创建时绑定。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql``）**逐字一致**：
约束名、列类型、可空性、服务端默认值、CHECK 取值清单都是事实来源。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from enterprise_agent.infrastructure.database.orm import (
    JSONB,
    Base,
    CommonColumnsMixin,
    CreatedAtMixin,
    CreatedByMixin,
    TimestampedMixin,
    check_constraint_name,
    enum_check_sqltext,
    enum_default_sqltext,
    foreign_key_name,
    primary_key_name,
    unique_constraint_name,
)

__all__ = [
    "AgentConfig",
    "ConfigRevision",
    "ConfigScope",
    "ConfigSnapshot",
    "ConfigStatus",
    "ConfigType",
]


class ConfigScope(StrEnum):
    """配置作用域（DDL：``agent_config_scope_check``）。

    ``GLOBAL`` 为全局配置，``tenant_id`` 可空；``TENANT`` 必属某租户。
    """

    GLOBAL = "GLOBAL"
    TENANT = "TENANT"


class ConfigType(StrEnum):
    """配置类型（DDL：``agent_config_config_type_check``）。

    与 ``app`` schema 下的 12 张配置表对应：每种类型有自己的明细表，
    ``agent_config`` 只负责登记与生命周期。
    """

    AGENT_RUNTIME = "AGENT_RUNTIME"
    MODEL = "MODEL"
    PROMPT = "PROMPT"
    TOOL = "TOOL"
    KNOWLEDGE = "KNOWLEDGE"
    CONTEXT_POLICY = "CONTEXT_POLICY"
    RISK_POLICY = "RISK_POLICY"
    CONCURRENCY_POLICY = "CONCURRENCY_POLICY"


class ConfigStatus(StrEnum):
    """配置状态（DDL：``agent_config_status_check`` / ``config_revision_status_check``）。

    两张表用**同一份**取值域 —— 修订与配置主体的生命周期一致。
    """

    DRAFT = "DRAFT"
    PUBLISHED = "PUBLISHED"
    ARCHIVED = "ARCHIVED"


class AgentConfig(Base, CommonColumnsMixin, TimestampedMixin, CreatedByMixin):
    """配置主体 —— 一份可命名、可版本化的配置。

    ``tenant_id`` 可空：全局配置不属于任何租户。

    ``current_revision_id`` 指向 ``app.config_revision.id`` —— 这是一处
    **循环外键**（``config_revision.config_id`` 指回 ``agent_config.id``），
    DDL 里用**延后回填**（``DO $$ ... ALTER TABLE ... ADD CONSTRAINT``）
    绕开建表期的循环依赖。ORM 侧用**字符串形式**声明，
    解析顺序由 ``MetaData`` 自行处理，**不产生循环 import**。
    """

    __tablename__ = "agent_config"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("agent_config")),
        CheckConstraint(
            enum_check_sqltext("scope", ConfigScope),
            name=check_constraint_name("agent_config", "scope"),
        ),
        CheckConstraint(
            enum_check_sqltext("config_type", ConfigType),
            name=check_constraint_name("agent_config", "config_type"),
        ),
        CheckConstraint(
            enum_check_sqltext("status", ConfigStatus),
            name=check_constraint_name("agent_config", "status"),
        ),
        {"schema": "app"},
    )

    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("agent_config", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    config_type: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    current_revision_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "app.config_revision.id",
            name="agent_config_current_revision_id_fkey",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text(enum_default_sqltext(ConfigStatus.DRAFT))
    )


class ConfigRevision(Base, CommonColumnsMixin, CreatedAtMixin, CreatedByMixin):
    """配置修订 —— 同一配置的第 N 版内容。

    ``revision_no`` 在配置内唯一；``config_content`` 是**完整**配置内容，
    不做增量差分 —— 快照直接引用它，保证「快照不可变」。
    """

    __tablename__ = "config_revision"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("config_revision")),
        UniqueConstraint(
            "config_id",
            "revision_no",
            name=unique_constraint_name("config_revision", "config_id", "revision_no"),
        ),
        CheckConstraint(
            enum_check_sqltext("status", ConfigStatus),
            name=check_constraint_name("config_revision", "status"),
        ),
        {"schema": "app"},
    )

    config_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "app.agent_config.id",
            name=foreign_key_name("config_revision", "config_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    config_content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text(enum_default_sqltext(ConfigStatus.DRAFT))
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ConfigSnapshot(Base, CommonColumnsMixin, CreatedAtMixin, CreatedByMixin):
    """配置快照 —— 发布时冻结的**不可变**配置版本。

    Task 创建时确定本次执行使用的快照，运行期间**不因后台配置修改而切换**
    （CLAUDE.md §5.4 / §6.3）。快照保留 ``content_hash`` 供一致性核对。
    """

    __tablename__ = "config_snapshot"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("config_snapshot")),
        UniqueConstraint(
            "config_id",
            "revision_id",
            "tenant_id",
            name=unique_constraint_name(
                "config_snapshot", "config_id", "revision_id", "tenant_id"
            ),
        ),
        {"schema": "app"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("config_snapshot", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    config_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "app.agent_config.id",
            name=foreign_key_name("config_snapshot", "config_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    revision_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "app.config_revision.id",
            name=foreign_key_name("config_snapshot", "revision_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    config_version: Mapped[int] = mapped_column(Integer, nullable=False)
    config_content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
