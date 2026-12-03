"""IAM 领域模型（``iam.tenant`` / ``iam.user``）。

IAM 身份是系统的**可信身份来源**（CLAUDE.md §4.6）——
``tenant_id`` / ``user_id`` 由服务端认证流程注入，前端与 LLM 都不可自证。

本模块只做**数据映射**：不含登录认证、Token 签发、权限判定 ——
那些属 Application 层 Service，不属数据层。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql``）**逐字一致**：
约束名、列类型、可空性、服务端默认值、CHECK 取值清单都是事实来源，
本模块不得自行发挥（ADR-0006）。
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
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from enterprise_agent.infrastructure.database.orm import (
    Base,
    CommonColumnsMixin,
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
    "Tenant",
    "TenantStatus",
    "User",
    "UserAuthSource",
    "UserStatus",
]


class TenantStatus(StrEnum):
    """租户状态（DDL：``tenant_status_check``）。"""

    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"


class UserAuthSource(StrEnum):
    """用户认证来源（DDL：``user_auth_source_check``）。

    第一阶段只落地 ``local``（内置 IAM 本地登录）；
    ``oidc`` / ``ldap`` 为后续企业统一身份认证接入预留（CLAUDE.md §5.1）。
    """

    LOCAL = "local"
    OIDC = "oidc"
    LDAP = "ldap"


class UserStatus(StrEnum):
    """用户状态（DDL：``user_status_check``）。"""

    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"
    LOCKED = "LOCKED"


class Tenant(Base, CommonColumnsMixin, TimestampedMixin):
    """租户 —— 多租户隔离的根实体。

    所有业务数据都挂在某个租户之下；``code`` 是租户的**全局业务标识**
    （登录名、配置作用域都按它引用）。
    """

    __tablename__ = "tenant"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("tenant")),
        UniqueConstraint("code", name=unique_constraint_name("tenant", "code")),
        CheckConstraint(
            enum_check_sqltext("status", TenantStatus),
            name=check_constraint_name("tenant", "status"),
        ),
        {"schema": "iam"},
    )

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text(enum_default_sqltext(TenantStatus.ACTIVE))
    )


class User(Base, CommonColumnsMixin, TimestampedMixin, CreatedByMixin):
    """用户 —— 租户内的身份主体。

    认证来源与外部身份标识分离：``auth_source`` 区分身份来自哪个体系，
    ``external_id`` 保存该体系里的用户标识 —— 接入企业统一身份认证时
    只需补齐这两列，不必改造其他表（CLAUDE.md §5.1）。

    ``created_by`` 可空：系统内置账号与种子数据没有创建者。
    """

    __tablename__ = "user"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("user")),
        UniqueConstraint(
            "tenant_id",
            "username",
            name=unique_constraint_name("user", "tenant_id", "username"),
        ),
        UniqueConstraint(
            "tenant_id",
            "email",
            name=unique_constraint_name("user", "tenant_id", "email"),
        ),
        UniqueConstraint(
            "tenant_id",
            "auth_source",
            "external_id",
            name=unique_constraint_name(
                "user", "tenant_id", "auth_source", "external_id"
            ),
        ),
        CheckConstraint(
            enum_check_sqltext("auth_source", UserAuthSource),
            name=check_constraint_name("user", "auth_source"),
        ),
        CheckConstraint(
            enum_check_sqltext("status", UserStatus),
            name=check_constraint_name("user", "status"),
        ),
        {"schema": "iam"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("user", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    auth_source: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text(enum_default_sqltext(UserAuthSource.LOCAL))
    )
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text(enum_default_sqltext(UserStatus.ACTIVE))
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
