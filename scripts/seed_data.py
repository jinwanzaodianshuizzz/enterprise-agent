#!/usr/bin/env python3
"""种子数据脚本 —— 建默认租户、管理员用户与**默认配置快照**
（Phase 1.1 · ADR-0037 D11；Phase 2.0e · EA-2E0-T02 · 规格 §9.3）。

**用途**：本地开发与演示环境需要一个能登录的账号**和一份可用的配置版本**。
生产环境**不走这个脚本** —— 生产账号由管理流程创建。

**幂等** —— 已存在则跳过（按 ``iam.tenant.code`` / ``(tenant_id, username)``
判存在）。重复执行安全。

**口令从环境变量读** —— **不硬编码任何默认口令**。仓库里出现一个
「默认管理员口令」，它迟早会出现在某个演示环境里并被当成生产口令用。

**口令哈希由同一套实现生成** —— 调用
:func:`enterprise_agent.application.iam.password.hash_password`，
哈希格式只有一处定义（ADR-0037 D3）。

**配置三级链在这里发布**（Phase 2.0e）——

.. code-block:: text

    app.agent_config     (GLOBAL：tenant_id IS NULL，config_type='AGENT_RUNTIME')
        │ config_id
        ▼
    app.config_revision  (GLOBAL 的修订：revision_no=1，status='PUBLISHED')
        │ revision_id
        ▼
    app.config_snapshot  (每租户一条：config_version=1)

**为什么写路径只有这一条** —— ADR-0041 D2：「**生产代码一行不写配置表**」。
配置表保持「PostgreSQL 为事实来源、发布后不可变」的只读语义；
快照的语义是「**已发布的**不可变配置版本」，**不得**为每个 Task 现场造行。
因此 ``backend/src/`` 下的读路径**只有读方法**，
写路径**只在本脚本里**。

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
import hashlib
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

# —— 让脚本能 import 到后端包（``enterprise_agent.*``）——
#
# 脚本在仓库根 ``scripts/`` 下，而包在 ``backend/src/`` 下；不 bootstrap
# 就得靠调用方把 ``backend/src`` 放进 ``PYTHONPATH`` —— 那更啰嗦。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# **导入即登记** —— 全部业务表进共享 MetaData；跨 Schema 外键用字符串形式
# 声明，目标表不在元数据里时 flush 会抛 ``NoReferencedTableError``。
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

#: 全局默认配置的**名称**（``app.agent_config.name``）。
#:
#: **判存在的键的一部分** —— DDL 的部分唯一索引是
#: ``uq_agent_config_config_type_name_where_tenant_null
#: ON app.agent_config (config_type, name) WHERE tenant_id IS NULL``，
#: 判存在必须与它**逐字对齐**，否则会撞唯一约束。
DEFAULT_CONFIG_NAME = "默认 Agent 运行时配置"

#: 全局默认配置的**版本号** —— 首次发布即 1。
DEFAULT_CONFIG_VERSION = 1

#: 全局默认配置的**修订号** —— 首次发布即 1。
DEFAULT_REVISION_NO = 1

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
        admin_user = existing
    else:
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

        admin_user = await users.create(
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
            session, user_id=admin_user.id, role_id=role.id, tenant_id=tenant.id
        )
        print(f"已授予角色：{SYSTEM_ROLE_CODE}")

    # —— 配置三级链（Phase 2.0e · EA-2E0-T02）——
    #
    # **总是执行** —— 它有自己的幂等判存在，与用户分支无关。
    # （用户已存在时**不能提前返回**：配置链可能还没发布过。）
    await _seed_config_chain(
        session, settings, tenant_id=tenant.id, created_by=admin_user.id
    )


def _config_content(settings: Settings) -> dict[str, object]:
    """构造配置内容（``config_content`` 的 JSONB 值）。

    **不含凭据** —— ``EA_MODEL_API_KEY`` **绝不进入**这里
    （``CLAUDE.md`` §4 红线 11「凭据不落盘到明文」）。

    **不含 ``base_url``** —— 内网地址不属配置版本的身份信息，
    且可能随环境漂移（规格 §9.3）。

    :param settings: 进程配置。
    :return: 配置内容字典。
    """
    return {
        "model_name": settings.model_name,
        "max_iterations": settings.agent_max_iterations,
        "execution_timeout_seconds": settings.agent_execution_timeout_seconds,
    }


def _content_hash(content: dict[str, object]) -> str:
    """计算配置内容的 SHA-256 十六进制摘要（**64 字符**，与列宽一致）。

    :param content: 配置内容。
    :return: 十六进制摘要。
    """
    text = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _seed_config_chain(
    session: AsyncSession,
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    created_by: uuid.UUID,
) -> None:
    """发布配置三级链（GLOBAL 配置 + GLOBAL 修订 + 租户级快照）。

    **每一级各自判存在** —— 已存在则**跳过**（**不覆盖**既有行）。

    :param session: 当前事务的会话。
    :param settings: 进程配置。
    :param tenant_id: 目标租户标识。
    :param created_by: 创建者（管理员用户）标识。
    """
    content = _config_content(settings)
    digest = _content_hash(content)
    snapshots = ConfigSnapshotRepository()

    # —— ① GLOBAL ``agent_config`` ——
    #
    # 判存在键 = ``(tenant_id IS NULL, config_type, name)`` ——
    # **与 DDL 的部分唯一索引逐字对齐**（否则会撞唯一约束）。
    result = await session.execute(
        select(AgentConfig).where(
            AgentConfig.tenant_id.is_(None),
            AgentConfig.config_type == ConfigType.AGENT_RUNTIME.value,
            AgentConfig.name == DEFAULT_CONFIG_NAME,
        )
    )
    config_row = result.scalars().first()
    if config_row is None:
        config_row = AgentConfig(
            tenant_id=None,
            scope=ConfigScope.GLOBAL.value,
            config_type=ConfigType.AGENT_RUNTIME.value,
            name=DEFAULT_CONFIG_NAME,
            status=ConfigStatus.PUBLISHED.value,
            created_by=created_by,
        )
        session.add(config_row)
        await session.flush()
        print(f"已创建全局配置主体：{ConfigType.AGENT_RUNTIME.value}")
    else:
        print(f"全局配置主体已存在，跳过：{ConfigType.AGENT_RUNTIME.value}")

    # —— ② GLOBAL ``config_revision`` ——
    result = await session.execute(
        select(ConfigRevision).where(
            ConfigRevision.config_id == config_row.id,
            ConfigRevision.revision_no == DEFAULT_REVISION_NO,
        )
    )
    revision_row = result.scalars().first()
    if revision_row is None:
        revision_row = ConfigRevision(
            config_id=config_row.id,
            revision_no=DEFAULT_REVISION_NO,
            config_content=content,
            content_hash=digest,
            status=ConfigStatus.PUBLISHED.value,
            published_at=datetime.now(UTC),
            created_by=created_by,
        )
        session.add(revision_row)
        await session.flush()
        print(f"已创建全局配置修订：revision_no={DEFAULT_REVISION_NO}")
    else:
        print(f"全局配置修订已存在，跳过：revision_no={DEFAULT_REVISION_NO}")

    # **回填当前修订**（循环外键 ``current_revision_id``）——
    # 建表时它必然为空（修订还不存在），修订建好后补上。
    if config_row.current_revision_id != revision_row.id:
        config_row.current_revision_id = revision_row.id
        await session.flush()

    # —— ③ 租户级 ``config_snapshot`` ——
    #
    # **复用只读仓储判存在**（EA-2E0-T01）：它问的是
    # 「该租户是否**已发布**的快照」—— 有则跳过。
    existing_snapshot = await snapshots.find_published_for_tenant(session, tenant_id)
    if existing_snapshot is not None:
        print("租户级配置快照已存在，跳过")
        return

    session.add(
        ConfigSnapshot(
            tenant_id=tenant_id,
            config_id=config_row.id,
            revision_id=revision_row.id,
            config_version=DEFAULT_CONFIG_VERSION,
            config_content=content,
            content_hash=digest,
            published_at=datetime.now(UTC),
            created_by=created_by,
        )
    )
    await session.flush()
    print(f"已创建租户级配置快照：config_version={DEFAULT_CONFIG_VERSION}")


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
