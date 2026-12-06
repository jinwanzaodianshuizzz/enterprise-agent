#!/usr/bin/env python3
"""种子数据脚本 —— 建默认租户与管理员用户（Phase 1.1 · ADR-0037 D11）。

**用途**：本地开发与演示环境需要一个能登录的账号。生产环境**不走这个脚本**
—— 生产账号由管理流程创建。

**幂等** —— 已存在则跳过（按 ``iam.tenant.code`` / ``(tenant_id, username)``
判存在）。重复执行安全。

**口令从环境变量读** —— **不硬编码任何默认口令**。仓库里出现一个
「默认管理员口令」，它迟早会出现在某个演示环境里并被当成生产口令用。

**口令哈希由同一套实现生成** —— 调用
:func:`enterprise_agent.application.iam.password.hash_password`，
哈希格式只有一处定义（ADR-0037 D3）。

**为什么直接读环境变量** —— 本脚本是**运维工具**，不是应用进程：
``EA_SEED_*`` 是它自己的输入，不进 ``Settings``（那会把一次性运维输入
变成长期配置项）。架构守卫的「禁止直读环境变量」规则作用域是
``backend/src/`` 与 ``backend/apps/``（规则七），本脚本在仓库根 ``scripts/``
下，不在其内。

**标识符一律英文** —— 与 ``CLAUDE.md`` §6.1 规则九一致；
脚本虽不在守卫扫描范围内，仍按同一口径写。

执行方式：

.. code-block:: bash

    cd backend && uv run python ../scripts/seed_data.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# —— 让脚本能 import 到后端包（``enterprise_agent.*``）——
#
# 脚本在仓库根 ``scripts/`` 下，而包在 ``backend/src/`` 下；不 bootstrap
# 就得靠调用方把 ``backend/src`` 放进 ``PYTHONPATH`` —— 那更啰嗦。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.application.iam.models import UserStatus
from enterprise_agent.application.iam.password import hash_password
from enterprise_agent.application.iam.repository import (
    RoleRepository,
    TenantRepository,
    UserRepository,
    UserRoleRepository,
)
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.engine import (
    create_engine,
    create_session_factory,
)
from enterprise_agent.infrastructure.database.session import transaction

#: 环境变量名 —— 全部可选，除管理员口令外。
ENV_TENANT_CODE = "EA_SEED_TENANT_CODE"
ENV_TENANT_NAME = "EA_SEED_TENANT_NAME"
ENV_ADMIN_USERNAME = "EA_SEED_ADMIN_USERNAME"
ENV_ADMIN_DISPLAY_NAME = "EA_SEED_ADMIN_DISPLAY_NAME"
ENV_ADMIN_PASSWORD = "EA_SEED_ADMIN_PASSWORD"

#: 默认值 —— **不含任何口令**。
DEFAULT_TENANT_CODE = "default"
DEFAULT_TENANT_NAME = "默认租户"
DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_DISPLAY_NAME = "系统管理员"

#: 系统预置角色编码 —— 租户管理员（``iam.role.is_system = true``）。
SYSTEM_ROLE_CODE = "tenant_admin"

def _read_env(name: str, default: str) -> str:
    """读环境变量；未设置或留空 ⇒ 用默认值。"""
    value = os.environ.get(name, "")
    return value.strip() if value.strip() else default


async def _seed(session: AsyncSession, settings: Settings) -> None:
    """建（或补齐）默认租户、系统角色与管理员用户。"""
    tenants = TenantRepository()
    users = UserRepository()
    roles = RoleRepository()
    user_roles = UserRoleRepository()

    tenant_code = _read_env(ENV_TENANT_CODE, DEFAULT_TENANT_CODE)
    tenant_name = _read_env(ENV_TENANT_NAME, DEFAULT_TENANT_NAME)
    admin_username = _read_env(ENV_ADMIN_USERNAME, DEFAULT_ADMIN_USERNAME)
    admin_display_name = _read_env(ENV_ADMIN_DISPLAY_NAME, DEFAULT_ADMIN_DISPLAY_NAME)

    tenant = await tenants.find_by_code(session, tenant_code)
    if tenant is None:
        tenant = await tenants.create(session, code=tenant_code, name=tenant_name)
        print(f"已创建租户：{tenant_code}")
    else:
        print(f"租户已存在，跳过：{tenant_code}")

    role = await roles.find_by_code(session, tenant.id, SYSTEM_ROLE_CODE)
    if role is None:
        role = await roles.create(
            session,
            tenant_id=tenant.id,
            code=SYSTEM_ROLE_CODE,
            name="租户管理员",
            description="系统预置角色（不可删除）",
            is_system=True,
        )
        print(f"已创建系统角色：{SYSTEM_ROLE_CODE}")
    else:
        print(f"系统角色已存在，跳过：{SYSTEM_ROLE_CODE}")

    existing = await users.find_by_username(session, tenant.id, admin_username)
    if existing is not None:
        print(f"用户已存在，跳过（**不覆盖口令**）：{admin_username}")
        return

    password = os.environ.get(ENV_ADMIN_PASSWORD, "")
    if not password.strip():
        raise SystemExit(
            f"未设置 {ENV_ADMIN_PASSWORD} —— 拒绝执行。\n"
            "本脚本**不生成也不打印**默认口令：仓库里出现一个「默认管理员口令」，\n"
            "它迟早会出现在某个演示环境里并被当成生产口令用。"
        )
    if len(password.strip()) < settings.auth_password_min_length:
        raise SystemExit(
            f"{ENV_ADMIN_PASSWORD} 的长度不得少于 "
            f"{settings.auth_password_min_length} 个字符"
            "（EA_AUTH_PASSWORD_MIN_LENGTH）。"
        )

    user = await users.create(
        session,
        tenant_id=tenant.id,
        username=admin_username,
        display_name=admin_display_name,
        password_hash=hash_password(
            password.strip(), iterations=settings.auth_password_hash_iterations
        ),
        status=UserStatus.ACTIVE.value,
    )
    print(f"已创建用户：{admin_username}")

    await user_roles.create(
        session, user_id=user.id, role_id=role.id, tenant_id=tenant.id
    )
    print(f"已授予角色：{SYSTEM_ROLE_CODE}")


async def _main() -> None:
    """连接数据库 → 建种子数据 → 断开。"""
    # **配置走 ``Settings``** —— 它是进程级配置的唯一入口
    # （CLAUDE.md §6.1 规则七）；``EA_DATABASE_URL`` 由它读取。
    settings = Settings()
    if settings.database_url is None:
        raise SystemExit(
            "未设置 EA_DATABASE_URL —— 拒绝执行。\n"
            "先按 CLAUDE.md §11 初始化数据库并配置连接串。"
        )

    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with transaction(factory) as session:
            await _seed(session, settings)
    finally:
        await engine.dispose()


def main() -> None:
    """脚本入口。"""
    asyncio.run(_main())
    print("种子数据就绪。")


if __name__ == "__main__":
    main()
