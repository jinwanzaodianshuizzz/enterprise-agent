"""数据库资源（Infrastructure Layer）。

**为什么单独一个资源类**：连接池的生命周期必须挂在进程的 lifespan 上 ——
进程启动时建引擎，进程退出时释放连接。放进业务模块里「谁用谁建」会造成
连接池泄漏或重复建池。

本类实现 Application Layer 的 ``ManagedResource`` 协议（``start`` / ``stop``），
但**不导入**该协议：Infrastructure 层不得反向依赖 Application 层
（``CLAUDE.md`` §3 的依赖方向）。Python 的 Protocol 是结构化类型，
只要方法签名一致即可被 ``ResourceManager`` 接受。
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.engine import create_engine, create_session_factory
from enterprise_agent.infrastructure.redaction import UNREDACTABLE

logger = logging.getLogger(__name__)


class DatabaseResource:
    """PostgreSQL 连接池资源。

    * ``start()`` —— 建立引擎与会话工厂。**不建立连接**：
      SQLAlchemy 的连接池是惰性的，首次执行语句时才真正连库
      （ADR-0022 D3：数据库故障不在启动阶段被放大成接入层故障）。
    * ``stop()`` —— 释放连接池（``dispose``）。必须幂等且不抛异常。
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None

    async def start(self) -> None:
        """建立引擎与会话工厂。

        未配置 ``EA_DATABASE_URL`` 时**保持未启用状态**（不建引擎、不报错）——
        开发与单元测试环境因此不需要数据库即可启动。
        生产环境缺少连接串由 ``Settings`` 在启动阶段直接拒绝（更早失败）。
        """
        if self._settings.database_url is None:
            return
        self._engine = create_engine(self._settings)
        self._session_factory = create_session_factory(self._engine)

    async def stop(self) -> None:
        """释放连接池。幂等 —— 重复调用不抛异常。"""
        engine = self._engine
        self._engine = None
        self._session_factory = None
        if engine is not None:
            await engine.dispose()

    @property
    def configured(self) -> bool:
        """是否已启用（配置了连接串且引擎已建立）。"""
        return self._session_factory is not None

    @property
    def engine(self) -> AsyncEngine:
        """异步引擎。未启用时抛错 —— 调用方应先看 :attr:`configured`。"""
        if self._engine is None:
            raise RuntimeError("数据库引擎不可用：未配置 EA_DATABASE_URL")
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """会话工厂。未启用时抛错 —— 调用方应先看 :attr:`configured`。"""
        if self._session_factory is None:
            raise RuntimeError("数据库会话工厂不可用：未配置 EA_DATABASE_URL")
        return self._session_factory

    def redacted_url(self) -> str:
        """返回**脱敏**后的连接串（口令以 ``***`` 代替）。

        只用于日志与诊断输出，绝不返回含明文口令的连接串
        （``CLAUDE.md`` §4 红线 11 / 14）。

        **实现委托 SQLAlchemy 的 ``hide_password=True``** —— 第三方库的
        权威能力，不自己再拼一遍连接串。输出形态（口令掩码为 ``***``）
        与统一脱敏契约一致。

        **兜底**：渲染失败时返回安全占位符，**不回显原文、不抛裸异常**
        —— 脱敏出口是诊断用的安全出口，不能因为自己出错把原文带出去
        （Phase 0.5F-01 · EA-05F01-T01）。
        """
        if self._engine is None:
            return ""
        try:
            return self._engine.url.render_as_string(hide_password=True)
        except Exception:
            logger.exception("数据库连接串脱敏渲染失败（已忽略，返回安全占位符）")
            return UNREDACTABLE


__all__ = ["DatabaseResource"]
