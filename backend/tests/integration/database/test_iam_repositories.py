"""IAM Repository 的集成测试
（Phase 0.5C-01 · EA-05C01-T07 · Issue #23）。

覆盖工单要求：

1. 读写正确；
2. 两种方法形态：``find_by_id`` → ``None``；``get_by_id`` → 业务异常；
3. **租户隔离** —— 不同租户可以有**同名** 用户；同一租户内重复 ``username``
   由**数据库唯一约束**拒绝（不是「先查后插」的预检）；
4. 事务边界协作 —— 仓储不自行提交；
5. 不返回裸 ORM 对象。

真实 PostgreSQL，**不 mock** 约束行为。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 导入即把 13 张业务表登记进共享 MetaData —— 跨 Schema 外键的目标表
# 必须已登记，否则 flush 时抛 NoReferencedTableError。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.application.iam.models import User, UserStatus
from enterprise_agent.application.iam.repository import (
    RoleRepository,
    TenantRepository,
    UserRepository,
    UserRoleRepository,
)
from enterprise_agent.infrastructure.database.session import read_session, transaction
from enterprise_agent.shared.exceptions import ResourceNotFoundError

from .repo_helpers import seed_tenant

pytestmark = [pytest.mark.integration, pytest.mark.database]


# --------------------------------------------------------------------------------------
# Tenant Repository
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_租户仓储读写与按编码查找(db_session: AsyncSession) -> None:
    """新建租户后可按 ``code`` 找回，初始状态为 ``ACTIVE``。"""
    repo = TenantRepository()

    created = await repo.create(db_session, code="acme", name="Acme 集团")
    await db_session.commit()

    assert created.status == "ACTIVE"

    found = await repo.find_by_code(db_session, "acme")
    assert found is not None
    assert found.id == created.id
    assert found.name == "Acme 集团"

    assert await repo.find_by_code(db_session, "不存在") is None


@pytest.mark.asyncio
async def test_找不到时find返回None_get抛业务异常(db_session: AsyncSession) -> None:
    """两种方法形态：``find_by_id`` → ``None``；``get_by_id`` → 业务异常。"""
    repo = TenantRepository()
    missing = uuid.uuid4()

    assert await repo.find_by_id(db_session, missing) is None

    with pytest.raises(ResourceNotFoundError) as excinfo:
        await repo.get_by_id(db_session, missing)
    assert excinfo.value.category.value == "RESOURCE_NOT_FOUND"


# --------------------------------------------------------------------------------------
# User Repository
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_用户仓储读写与按用户名查找(db_session: AsyncSession) -> None:
    """新建用户后可按 ``(tenant_id, username)`` 找回。"""
    repo = UserRepository()
    tenant = await seed_tenant(db_session)

    created = await repo.create(
        db_session,
        tenant_id=tenant.id,
        username="alice",
        display_name="Alice",
        email="alice@example.com",
    )
    await db_session.commit()

    assert created.status == UserStatus.ACTIVE.value
    assert created.auth_source == "local"

    found = await repo.find_by_username(db_session, tenant.id, "alice")
    assert found is not None
    assert found.id == created.id
    assert found.display_name == "Alice"

    assert await repo.find_by_username(db_session, tenant.id, "bob") is None
    assert await repo.find_by_email(db_session, tenant.id, "alice@example.com") is not None
    assert await repo.find_by_email(db_session, tenant.id, "nobody@example.com") is None


@pytest.mark.asyncio
async def test_用户仓储返回的不是ORM对象(db_session: AsyncSession) -> None:
    """返回值是领域值对象，**不是**裸 ORM 对象。"""
    repo = UserRepository()
    tenant = await seed_tenant(db_session)

    created = await repo.create(
        db_session, tenant_id=tenant.id, username="alice", display_name="Alice"
    )

    assert not isinstance(created, User)
    assert type(created).__name__ == "UserRecord"


@pytest.mark.asyncio
async def test_用户记录不含口令散列(db_session: AsyncSession) -> None:
    """``UserRecord`` **不含** ``password_hash`` —— 凭据不外泄到业务层。"""
    from enterprise_agent.application.iam.repository import UserRecord

    assert "password_hash" not in UserRecord.__dataclass_fields__


@pytest.mark.asyncio
async def test_租户隔离_不同租户可存在同名用户(db_session: AsyncSession) -> None:
    """``username`` 的唯一范围是**租户内** —— 不同租户可以有同名用户。"""
    repo = UserRepository()
    tenant_a = await seed_tenant(db_session)
    tenant_b = await seed_tenant(db_session)

    await repo.create(
        db_session, tenant_id=tenant_a.id, username="alice", display_name="Alice A"
    )
    await repo.create(
        db_session, tenant_id=tenant_b.id, username="alice", display_name="Alice B"
    )
    await db_session.commit()

    found_a = await repo.find_by_username(db_session, tenant_a.id, "alice")
    found_b = await repo.find_by_username(db_session, tenant_b.id, "alice")
    assert found_a is not None
    assert found_b is not None
    assert found_a.id != found_b.id
    assert found_a.display_name == "Alice A"
    assert found_b.display_name == "Alice B"


@pytest.mark.asyncio
async def test_同租户内重复用户名由数据库唯一约束拒绝(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """同一租户内重复 ``username`` → **数据库唯一约束**违约。

    这正是「不做「先查后插」预检」的意义：唯一性由数据库在并发下保证。
    """
    repo = UserRepository()

    async with transaction(standalone_session_factory) as session:
        tenant = await seed_tenant(session)
        await repo.create(
            session, tenant_id=tenant.id, username="alice", display_name="Alice"
        )

        with pytest.raises(IntegrityError):
            await repo.create(
                session, tenant_id=tenant.id, username="alice", display_name="Alice 2"
            )


@pytest.mark.asyncio
async def test_按外部标识查找与租户隔离(db_session: AsyncSession) -> None:
    """企业统一身份认证的主查找入口 —— ``(tenant_id, auth_source, external_id)``。"""
    repo = UserRepository()
    tenant = await seed_tenant(db_session)
    other_tenant = await seed_tenant(db_session)

    await repo.create(
        db_session,
        tenant_id=tenant.id,
        username="alice",
        display_name="Alice",
        auth_source="oidc",
        external_id="ext-1",
    )
    await db_session.commit()

    found = await repo.find_by_external_id(db_session, tenant.id, "oidc", "ext-1")
    assert found is not None
    assert found.auth_source == "oidc"

    # 换租户查不到 —— 租户是查询条件，不是调用方的自觉
    assert await repo.find_by_external_id(db_session, other_tenant.id, "oidc", "ext-1") is None


@pytest.mark.asyncio
async def test_状态更新与登录时间记录按受影响行数判定(db_session: AsyncSession) -> None:
    """条件更新按**受影响行数**判定 —— 行不存在即失败。"""
    repo = UserRepository()
    tenant = await seed_tenant(db_session)
    user = await repo.create(
        db_session, tenant_id=tenant.id, username="alice", display_name="Alice"
    )
    await db_session.commit()

    now = datetime.now(UTC)
    assert await repo.update_status(db_session, tenant.id, user.id, to_status="LOCKED") is True
    assert (
        await repo.update_status(db_session, tenant.id, uuid.uuid4(), to_status="LOCKED")
        is False
    )
    assert await repo.record_login(db_session, tenant.id, user.id, at=now) is True
    assert await repo.record_login(db_session, tenant.id, uuid.uuid4(), at=now) is False

    # 换租户改不动 —— 租户是查询条件，不是调用方的自觉
    other_tenant = await seed_tenant(db_session)
    assert (
        await repo.update_status(db_session, other_tenant.id, user.id, to_status="ACTIVE")
        is False
    )

    found = await repo.find_by_username(db_session, tenant.id, "alice")
    assert found is not None
    assert found.status == "LOCKED"
    assert found.last_login_at is not None


@pytest.mark.asyncio
async def test_按租户列出用户(db_session: AsyncSession) -> None:
    """列出的用户**只包含**本租户的，按 ``username`` 排序。"""
    repo = UserRepository()
    tenant = await seed_tenant(db_session)
    other_tenant = await seed_tenant(db_session)

    await repo.create(
        db_session, tenant_id=tenant.id, username="bob", display_name="Bob"
    )
    await repo.create(
        db_session, tenant_id=tenant.id, username="alice", display_name="Alice"
    )
    await repo.create(
        db_session, tenant_id=other_tenant.id, username="carol", display_name="Carol"
    )
    await db_session.commit()

    listed = await repo.list_by_tenant(db_session, tenant.id)
    assert [item.username for item in listed] == ["alice", "bob"]


# --------------------------------------------------------------------------------------
# 事务边界协作（Spec D6 第 1 / 2 条）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_用户仓储不自行提交_读会话中的写入退出后不可见(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``read_session()`` 中的写入退出后**不可见** —— 仓储不越权提交。

    租户**先独立提交**，之后才有「租户存在、用户不存在」这一可判定的状态。
    """
    repo = UserRepository()

    async with transaction(standalone_session_factory) as session:
        tenant = await seed_tenant(session)
        tenant_id = tenant.id

    async with read_session(standalone_session_factory) as session:
        await repo.create(
            session, tenant_id=tenant_id, username="alice", display_name="不该可见"
        )

    async with read_session(standalone_session_factory) as session:
        assert await repo.list_by_tenant(session, tenant_id) == []
        assert await repo.find_by_username(session, tenant_id, "alice") is None


@pytest.mark.asyncio
async def test_用户仓储写入在事务正常退出后可见(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """在 ``transaction()`` 中正常退出后，写入**可见**。"""
    repo = UserRepository()

    async with transaction(standalone_session_factory) as session:
        tenant = await seed_tenant(session)
        tenant_id = tenant.id
        await repo.create(
            session, tenant_id=tenant_id, username="alice", display_name="应当可见"
        )

    async with read_session(standalone_session_factory) as session:
        found = await repo.find_by_username(session, tenant_id, "alice")
        assert found is not None
        assert found.display_name == "应当可见"


# --------------------------------------------------------------------------------------
# Role / UserRole Repository（Phase 1.1 · ADR-0037 D12）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_角色仓储读写与按编码查找(db_session: AsyncSession) -> None:
    """新建角色后可按 ``(tenant_id, code)`` 找回。"""
    repo = RoleRepository()
    tenant = await seed_tenant(db_session)

    created = await repo.create(
        db_session, tenant_id=tenant.id, code="tenant_admin", name="租户管理员"
    )
    await db_session.commit()

    assert created.code == "tenant_admin"
    assert created.status == "ACTIVE"
    assert created.is_system is False

    found = await repo.find_by_code(db_session, tenant.id, "tenant_admin")
    assert found is not None
    assert found.id == created.id

    assert await repo.find_by_code(db_session, tenant.id, "不存在") is None


@pytest.mark.asyncio
async def test_同租户内重复角色编码由数据库唯一约束拒绝(
    standalone_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """``(tenant_id, code)`` 唯一由**数据库**保证 —— 仓储不做预检。"""
    async with standalone_session_factory() as session:
        tenant = await seed_tenant(session)
        repo = RoleRepository()
        await repo.create(
            session, tenant_id=tenant.id, code="tenant_admin", name="租户管理员"
        )
        await session.commit()

        with pytest.raises(IntegrityError):
            await repo.create(
                session, tenant_id=tenant.id, code="tenant_admin", name="重复"
            )
            await session.commit()


@pytest.mark.asyncio
async def test_用户角色关联与角色编码查询(db_session: AsyncSession) -> None:
    """关联行建好后，按用户查出其**角色编码**列表。"""
    roles = RoleRepository()
    user_roles = UserRoleRepository()
    users = UserRepository()
    tenant = await seed_tenant(db_session)
    user = await users.create(
        db_session, tenant_id=tenant.id, username="alice", display_name="Alice"
    )
    admin = await roles.create(
        db_session, tenant_id=tenant.id, code="tenant_admin", name="租户管理员"
    )
    reader = await roles.create(
        db_session, tenant_id=tenant.id, code="reader", name="只读"
    )
    await user_roles.create(
        db_session, user_id=user.id, role_id=admin.id, tenant_id=tenant.id
    )
    await user_roles.create(
        db_session, user_id=user.id, role_id=reader.id, tenant_id=tenant.id
    )
    await db_session.commit()

    编码们 = await user_roles.list_role_codes(db_session, tenant.id, user.id)
    assert 编码们 == ["reader", "tenant_admin"]


@pytest.mark.asyncio
async def test_角色编码查询按租户隔离(db_session: AsyncSession) -> None:
    """**冗余的** ``tenant_id`` 列在此生效 —— 别的租户查不到。"""
    roles = RoleRepository()
    user_roles = UserRoleRepository()
    users = UserRepository()
    tenant_a = await seed_tenant(db_session)
    tenant_b = await seed_tenant(db_session)
    user = await users.create(
        db_session, tenant_id=tenant_a.id, username="alice", display_name="Alice"
    )
    role = await roles.create(
        db_session, tenant_id=tenant_a.id, code="tenant_admin", name="租户管理员"
    )
    await user_roles.create(
        db_session, user_id=user.id, role_id=role.id, tenant_id=tenant_a.id
    )
    await db_session.commit()

    assert await user_roles.list_role_codes(db_session, tenant_a.id, user.id) == [
        "tenant_admin"
    ]
    assert await user_roles.list_role_codes(db_session, tenant_b.id, user.id) == []


@pytest.mark.asyncio
async def test_认证专用记录含口令散列且普通记录不含(db_session: AsyncSession) -> None:
    """**认证专用**入口带口令哈希；普通入口**不带**。

    这是「谁能看到口令哈希」在**类型上**的显式化（CLAUDE.md §4 红线 11）。
    """
    users = UserRepository()
    tenant = await seed_tenant(db_session)
    await users.create(
        db_session,
        tenant_id=tenant.id,
        username="alice",
        display_name="Alice",
        password_hash="pbkdf2_sha256$1$c2FsdA==$aGFzaA==",
    )
    await db_session.commit()

    认证记录 = await users.find_credentials_by_username(db_session, tenant.id, "alice")
    assert 认证记录 is not None
    assert 认证记录.password_hash is not None

    from enterprise_agent.application.iam.repository import UserRecord

    assert "password_hash" not in UserRecord.__dataclass_fields__
