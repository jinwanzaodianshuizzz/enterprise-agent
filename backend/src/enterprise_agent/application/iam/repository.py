"""``iam.tenant`` / ``iam.user`` 的 Repository
（Phase 0.5C-01 · EA-05C01-T07 · Issue #23）。

**租户隔离**：所有**面向用户的**入口（查询与更新）都**强制带 ``tenant_id``** ——
租户作用域是**查询条件**，不是可选参数。跨租户读写在数据层就被挡住，
不依赖调用方自觉（CLAUDE.md §4.6 / §6.2）。

**唯一性**：``(tenant_id, username)`` / ``(tenant_id, email)`` /
``(tenant_id, auth_source, external_id)`` 全部**由数据库唯一约束保证** ——
本仓储**不做「先查后插」的预检**（那是读-改-写，并发下必然漏判）。

**契约**（Spec D6）：方法接收外部传入的 ``AsyncSession``、不开事务、
不吞异常、**不返回裸 ORM 对象**。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.application.iam.models import (
    Role,
    RoleStatus,
    Tenant,
    TenantStatus,
    User,
    UserRole,
    UserStatus,
)
from enterprise_agent.infrastructure.database.repository import Repository, affected_rows

__all__ = [
    "RoleRecord",
    "RoleRepository",
    "TenantRecord",
    "TenantRepository",
    "UserCredentialsRecord",
    "UserRecord",
    "UserRepository",
    "UserRoleRecord",
    "UserRoleRepository",
]


@dataclass(frozen=True)
class TenantRecord:
    """租户的领域值对象。"""

    id: uuid.UUID
    code: str
    name: str
    status: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class UserRecord:
    """用户的领域值对象。

    **刻意不含 ``password_hash``** —— 凭据不外泄到业务层
    （CLAUDE.md §4.11）。需要校验口令的流程走专门的认证 Service。
    """

    id: uuid.UUID
    tenant_id: uuid.UUID
    username: str
    display_name: str
    email: str | None
    auth_source: str
    external_id: str | None
    status: str
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime


def _to_tenant_record(obj: Tenant) -> TenantRecord:
    """ORM 对象 → 领域值对象。"""
    return TenantRecord(
        id=obj.id,
        code=obj.code,
        name=obj.name,
        status=obj.status,
        created_at=obj.created_at,
        updated_at=obj.updated_at,
    )


def _to_user_record(obj: User) -> UserRecord:
    """ORM 对象 → 领域值对象。"""
    return UserRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        username=obj.username,
        display_name=obj.display_name,
        email=obj.email,
        auth_source=obj.auth_source,
        external_id=obj.external_id,
        status=obj.status,
        last_login_at=obj.last_login_at,
        created_at=obj.created_at,
        updated_at=obj.updated_at,
    )


class TenantRepository(Repository[Tenant, TenantRecord]):
    """租户仓储。"""

    model = Tenant
    entity_name = "租户"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_tenant_record``）。"""
        super().__init__(_to_tenant_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        code: str,
        name: str,
        status: str = TenantStatus.ACTIVE.value,
    ) -> TenantRecord:
        """新建租户（**不提交**）。

        ``code`` 全局唯一由**数据库**保证 —— 不做预检。
        """
        obj = Tenant(code=code, name=name, status=status)
        session.add(obj)
        await session.flush()
        return _to_tenant_record(obj)

    async def find_by_code(self, session: AsyncSession, code: str) -> TenantRecord | None:
        """按 ``code`` 查找租户（该列全局唯一）。"""
        result = await session.execute(select(Tenant).where(Tenant.code == code))
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_tenant_record(obj)


@dataclass(frozen=True)
class UserCredentialsRecord:
    """**认证专用**的用户记录 —— 含口令哈希。

    **为什么单独一个类型** —— :class:`UserRecord` **刻意不含**
    ``password_hash``（凭据不外泄到业务层）；但登录流程**必须**校验口令。
    单独一个类型让「谁能看到口令哈希」在类型上就是显式的：
    只有认证流程会把它取出来。
    """

    id: uuid.UUID
    tenant_id: uuid.UUID
    username: str
    display_name: str
    password_hash: str | None
    status: str


class UserRepository(Repository[User, UserRecord]):
    """用户仓储。

    **所有查询都以 ``tenant_id`` 打头** —— 租户隔离在数据层强制执行。
    """

    model = User
    entity_name = "用户"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_user_record``）。"""
        super().__init__(_to_user_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        username: str,
        display_name: str,
        email: str | None = None,
        password_hash: str | None = None,
        auth_source: str | None = None,
        external_id: str | None = None,
        status: str = UserStatus.ACTIVE.value,
    ) -> UserRecord:
        """新建用户（**不提交**）。

        ``(tenant_id, username)`` 等复合唯一约束由**数据库**保证 ——
        不做「先查后插」的预检。
        """
        values: dict[str, object] = {
            "tenant_id": tenant_id,
            "username": username,
            "display_name": display_name,
            "email": email,
            "password_hash": password_hash,
            "external_id": external_id,
            "status": status,
        }
        if auth_source is not None:
            values["auth_source"] = auth_source
        obj = User(**values)
        session.add(obj)
        await session.flush()
        return _to_user_record(obj)

    async def find_by_username(
        self, session: AsyncSession, tenant_id: uuid.UUID, username: str
    ) -> UserRecord | None:
        """按 ``(tenant_id, username)`` 查找用户。"""
        result = await session.execute(
            select(User).where(User.tenant_id == tenant_id, User.username == username)
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_user_record(obj)

    async def find_credentials_by_username(
        self, session: AsyncSession, tenant_id: uuid.UUID, username: str
    ) -> UserCredentialsRecord | None:
        """按 ``(tenant_id, username)`` 取**认证专用**记录（含口令哈希）。

        **只有认证流程用这个入口** —— 其它业务路径一律用
        :meth:`find_by_username`（拿不到口令哈希）。
        """
        result = await session.execute(
            select(User).where(User.tenant_id == tenant_id, User.username == username)
        )
        obj = result.scalar_one_or_none()
        if obj is None:
            return None
        return UserCredentialsRecord(
            id=obj.id,
            tenant_id=obj.tenant_id,
            username=obj.username,
            display_name=obj.display_name,
            password_hash=obj.password_hash,
            status=obj.status,
        )

    async def find_by_email(
        self, session: AsyncSession, tenant_id: uuid.UUID, email: str
    ) -> UserRecord | None:
        """按 ``(tenant_id, email)`` 查找用户。"""
        result = await session.execute(
            select(User).where(User.tenant_id == tenant_id, User.email == email)
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_user_record(obj)

    async def find_by_external_id(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        auth_source: str,
        external_id: str,
    ) -> UserRecord | None:
        """按 ``(tenant_id, auth_source, external_id)`` 查找用户。

        接入企业统一身份认证（Identity Adapter）时的主查找入口
        （CLAUDE.md §5.1）。
        """
        result = await session.execute(
            select(User).where(
                User.tenant_id == tenant_id,
                User.auth_source == auth_source,
                User.external_id == external_id,
            )
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_user_record(obj)

    async def list_by_tenant(
        self, session: AsyncSession, tenant_id: uuid.UUID
    ) -> list[UserRecord]:
        """列出某租户下的全部用户（按 username 排序）。"""
        result = await session.execute(
            select(User).where(User.tenant_id == tenant_id).order_by(User.username)
        )
        return [_to_user_record(row) for row in result.scalars().all()]

    async def update_status(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        to_status: str,
    ) -> bool:
        """条件更新用户状态 —— 由**受影响行数**判定成败。

        ``tenant_id`` 是**查询条件**而非可选参数：跨租户改他人状态
        在数据层就被挡住，不依赖调用方自觉。
        """
        result = await session.execute(
            update(User)
            .where(User.id == user_id, User.tenant_id == tenant_id)
            .values(status=to_status)
        )
        return affected_rows(result) == 1

    async def record_login(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        at: datetime,
    ) -> bool:
        """记录最后登录时间 —— 由**受影响行数**判定成败。

        同样强制带 ``tenant_id`` —— 与其余用户入口保持一致的口径。
        """
        result = await session.execute(
            update(User)
            .where(User.id == user_id, User.tenant_id == tenant_id)
            .values(last_login_at=at)
        )
        return affected_rows(result) == 1


@dataclass(frozen=True)
class RoleRecord:
    """角色的领域值对象。"""

    id: uuid.UUID
    tenant_id: uuid.UUID
    code: str
    name: str
    description: str | None
    status: str
    is_system: bool
    created_at: datetime
    updated_at: datetime


def _to_role_record(obj: Role) -> RoleRecord:
    """ORM 对象 → 领域值对象。"""
    return RoleRecord(
        id=obj.id,
        tenant_id=obj.tenant_id,
        code=obj.code,
        name=obj.name,
        description=obj.description,
        status=obj.status,
        is_system=obj.is_system,
        created_at=obj.created_at,
        updated_at=obj.updated_at,
    )


class RoleRepository(Repository[Role, RoleRecord]):
    """角色仓储。

    **所有查询都以 ``tenant_id`` 打头** —— 与用户仓储同一口径。
    """

    model = Role
    entity_name = "角色"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_role_record``）。"""
        super().__init__(_to_role_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        code: str,
        name: str,
        description: str | None = None,
        status: str = RoleStatus.ACTIVE.value,
        is_system: bool = False,
    ) -> RoleRecord:
        """新建角色（**不提交**）。"""
        obj = Role(
            tenant_id=tenant_id,
            code=code,
            name=name,
            description=description,
            status=status,
            is_system=is_system,
        )
        session.add(obj)
        await session.flush()
        return _to_role_record(obj)

    async def find_by_code(
        self, session: AsyncSession, tenant_id: uuid.UUID, code: str
    ) -> RoleRecord | None:
        """按 ``(tenant_id, code)`` 查找角色。"""
        result = await session.execute(
            select(Role).where(Role.tenant_id == tenant_id, Role.code == code)
        )
        obj = result.scalar_one_or_none()
        return None if obj is None else _to_role_record(obj)


@dataclass(frozen=True)
class UserRoleRecord:
    """用户↔角色关联的领域值对象。

    **关联行没有独立的业务属性**（ADR-0016 五）—— 值对象只携带复合主键
    与冗余租户列。
    """

    user_id: uuid.UUID
    role_id: uuid.UUID
    tenant_id: uuid.UUID
    created_at: datetime


def _to_user_role_record(obj: UserRole) -> UserRoleRecord:
    """ORM 对象 → 领域值对象。"""
    return UserRoleRecord(
        user_id=obj.user_id,
        role_id=obj.role_id,
        tenant_id=obj.tenant_id,
        created_at=obj.created_at,
    )


class UserRoleRepository(Repository[UserRole, UserRoleRecord]):
    """用户↔角色关联仓储。"""

    model = UserRole
    entity_name = "用户角色关联"

    def __init__(self) -> None:
        """构造仓储（转换函数固定为模块内的 ``_to_user_role_record``）。"""
        super().__init__(_to_user_role_record)

    async def create(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        role_id: uuid.UUID,
        tenant_id: uuid.UUID,
    ) -> UserRoleRecord:
        """新建关联行（**不提交**）。

        ``(user_id, role_id)`` 复合主键由**数据库**保证 —— 不做预检。
        """
        obj = UserRole(user_id=user_id, role_id=role_id, tenant_id=tenant_id)
        session.add(obj)
        await session.flush()
        return _to_user_role_record(obj)

    async def list_role_codes(
        self, session: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID
    ) -> list[str]:
        """列出某用户在该租户下的**角色编码**（按编码排序）。

        **带 ``tenant_id`` 条件** —— 冗余租户列正是为此存在
        （设计文档 §2.3.5「授权查询高频按租户过滤」）。
        """
        result = await session.execute(
            select(Role.code)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.tenant_id == tenant_id, UserRole.user_id == user_id)
            .order_by(Role.code)
        )
        return [str(code) for code in result.scalars().all()]
