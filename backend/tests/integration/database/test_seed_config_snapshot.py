"""种子脚本发布**配置三级链**的集成测试（Phase 2.0e · EA-2E0-T02 · 规格 §9.3）。

**跑真实脚本** —— 子进程执行 ``scripts/seed_data.py``，
对着**用例级独立临时库**跑 —— 脚本的判存在、幂等与外键自洽
替身证明不了任何事。

覆盖：

1. **三级链齐备** —— GLOBAL ``agent_config`` + GLOBAL ``config_revision``
   + 租户级 ``config_snapshot``；
2. **幂等** —— 重复执行**行数不变**；
3. **不含凭据与 ``base_url``**；
4. **外键自洽** —— 快照指向真实存在的配置与修订；
5. **空库可跑** —— 不依赖 ``iam.*`` 之外的任何前置。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 导入即把业务表登记进共享 MetaData。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.application.config.models import (
    AgentConfig,
    ConfigRevision,
    ConfigSnapshot,
)

from .orm_fixtures import engine_url

pytestmark = [pytest.mark.integration, pytest.mark.database]

#: 仓库根目录。
仓库根 = Path(__file__).resolve().parents[4]
#: 种子脚本路径。
脚本路径 = 仓库根 / "scripts" / "seed_data.py"

#: 测试用管理员口令 —— **仅测试用**，不硬编码到生产脚本。
测试口令 = "测试口令-仅集成测试用-123456"


def _连接串(数据库url: str) -> str:
    """把测试库的 conninfo 转成 ``postgresql://`` 形态。

    ``Settings`` 只接受 URL 形态（``postgresql://``），
    而夹具给出的是 libpq conninfo —— 这里显式转换。
    """
    渲染 = engine_url(数据库url).render_as_string(hide_password=False)
    return 渲染.replace("postgresql+psycopg://", "postgresql://", 1)


def _跑种子(数据库url: str, **额外环境: str) -> subprocess.CompletedProcess[str]:
    """跑一次种子脚本。

    :param 数据库url: 目标库的 URL 形态连接串。
    :param 额外环境: 追加的环境变量。
    :return: 子进程的执行结果。
    """
    环境 = {
        **os.environ,
        "EA_DATABASE_URL": _连接串(数据库url),
        "EA_SEED_ADMIN_PASSWORD": 测试口令,
        "EA_ENVIRONMENT": "development",
        **额外环境,
    }
    # **清掉可能影响脚本的既有环境变量** —— 脚本读的是 ``EA_SEED_*``，
    # 外部若已设置会改变租户编码。
    环境.pop("EA_SEED_TENANT_CODE", None)
    环境.pop("EA_SEED_ADMIN_USERNAME", None)
    return subprocess.run(
        [sys.executable, str(脚本路径)],
        env=环境,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest_asyncio.fixture
async def 已播种(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    initialized_database: dict[str, str],
) -> dict[str, Any]:
    """跑一次种子脚本，返回数据库与会话工厂。"""
    结果 = _跑种子(initialized_database["url"])
    assert 结果.returncode == 0, f"种子脚本执行失败：\n{结果.stdout}\n{结果.stderr}"
    return {
        "factory": standalone_session_factory,
        "url": initialized_database["url"],
        "stdout": 结果.stdout,
    }


async def _统计(session: AsyncSession, 模型: Any) -> int:
    """统计某张表的行数。"""
    结果 = await session.execute(select(func.count()).select_from(模型))
    return int(结果.scalar_one())


@pytest.mark.asyncio
async def test_三级链齐备(已播种: dict[str, Any]) -> None:
    """seed 执行后 → GLOBAL 配置 + GLOBAL 修订 + 租户级快照齐备。"""
    async with 已播种["factory"]() as session:
        配置数 = await _统计(session, AgentConfig)
        修订数 = await _统计(session, ConfigRevision)
        快照数 = await _统计(session, ConfigSnapshot)

        assert 配置数 == 1
        assert 修订数 == 1
        assert 快照数 == 1

        配置 = (await session.execute(select(AgentConfig))).scalars().one()
        修订 = (await session.execute(select(ConfigRevision))).scalars().one()
        快照 = (await session.execute(select(ConfigSnapshot))).scalars().one()

        # —— ① GLOBAL 配置 ——
        assert 配置.tenant_id is None
        assert 配置.config_type == "AGENT_RUNTIME"
        assert 配置.scope == "GLOBAL"
        assert 配置.status == "PUBLISHED"

        # —— ② GLOBAL 修订 ——
        assert 修订.config_id == 配置.id
        assert 修订.revision_no == 1
        assert 修订.status == "PUBLISHED"
        assert 修订.config_content

        # —— ③ 租户级快照 ——
        assert 快照.tenant_id is not None
        assert 快照.config_id == 配置.id
        assert 快照.revision_id == 修订.id
        assert 快照.config_version == 1
        assert 快照.published_at is not None


@pytest.mark.asyncio
async def test_外键自洽(已播种: dict[str, Any]) -> None:
    """快照的 ``config_id`` / ``revision_id`` 指向**真实存在**的行。"""
    async with 已播种["factory"]() as session:
        快照 = (await session.execute(select(ConfigSnapshot))).scalars().one()
        配置 = await session.get(AgentConfig, 快照.config_id)
        修订 = await session.get(ConfigRevision, 快照.revision_id)

        assert 配置 is not None
        assert 修订 is not None
        assert 修订.config_id == 配置.id


@pytest.mark.asyncio
async def test_config_content不含凭据与base_url(已播种: dict[str, Any]) -> None:
    """``config_content`` **不含** API Key / ``base_url``。"""
    async with 已播种["factory"]() as session:
        修订 = (await session.execute(select(ConfigRevision))).scalars().one()
        快照 = (await session.execute(select(ConfigSnapshot))).scalars().one()

        for 内容 in (修订.config_content, 快照.config_content):
            assert set(内容) == {
                "model_name",
                "max_iterations",
                "execution_timeout_seconds",
            }
            文本 = repr(内容).lower()
            assert "api_key" not in 文本
            assert "base_url" not in 文本


@pytest.mark.asyncio
async def test_重复执行幂等(已播种: dict[str, Any]) -> None:
    """重复执行 → 三张表的**行数不变**（幂等）。"""
    async with 已播种["factory"]() as session:
        执行前 = (
            await _统计(session, AgentConfig),
            await _统计(session, ConfigRevision),
            await _统计(session, ConfigSnapshot),
        )

    第二次 = _跑种子(已播种["url"])
    assert 第二次.returncode == 0, f"第二次执行失败：\n{第二次.stdout}\n{第二次.stderr}"

    async with 已播种["factory"]() as session:
        执行后 = (
            await _统计(session, AgentConfig),
            await _统计(session, ConfigRevision),
            await _统计(session, ConfigSnapshot),
        )

    assert 执行后 == 执行前


@pytest.mark.asyncio
async def test_空库上跑得通(
    standalone_session_factory: async_sessionmaker[AsyncSession],
    initialized_database: dict[str, str],
) -> None:
    """在**空库**上跑得通 —— 不依赖 ``iam.*`` 之外的任何前置。

    本用例的临时库由 ``init_db.sql`` 初始化（**只有表结构、没有数据**），
    因此「seed 之前库里没有任何行」这一前提天然成立。
    """
    结果 = _跑种子(initialized_database["url"])
    assert 结果.returncode == 0, f"种子脚本执行失败：\n{结果.stdout}\n{结果.stderr}"

    async with standalone_session_factory() as session:
        assert await _统计(session, AgentConfig) == 1
        assert await _统计(session, ConfigSnapshot) == 1
