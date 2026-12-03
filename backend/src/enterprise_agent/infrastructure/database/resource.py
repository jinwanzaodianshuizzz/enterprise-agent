"""数据库资源（Infrastructure Layer）。

**为什么单独一个资源类**：连接池的生命周期必须挂在进程的 lifespan 上 ——
进程启动时建引擎，进程退出时释放连接。放进业务模块里「谁用谁建」会造成
连接池泄漏或重复建池。

本类**显式实现**基础设施层的 ``ManagedResource`` 协议（``start`` / ``stop``）
（Phase 0.6-01 · EA-0601-T01 · Issue #63）。

**契约为什么下沉到基础设施层**：契约的**定义方与实现方同层** ——
实现方 ``import`` 并实现协议，不再靠「方法签名碰巧一致」的鸭子类型契合。
契约定义在 Application 层时，基础设施层**不得**导入它
（``CLAUDE.md`` §3 的依赖方向），协议在代码层面没有任何强制力；
下沉到基础设施层既不产生反向依赖，又让协议变更由 mypy 与运行期
检查共同守护（规格 §3.1）。
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.engine import create_engine, create_session_factory
from enterprise_agent.infrastructure.lifecycle import ManagedResource, ResourceState
from enterprise_agent.infrastructure.redaction import UNREDACTABLE

logger = logging.getLogger(__name__)


class DatabaseResource(ManagedResource):
    """PostgreSQL 连接池资源。

    * ``start()`` —— 建立引擎与会话工厂。**不建立连接**：
      SQLAlchemy 的连接池是惰性的，首次执行语句时才真正连库
      （ADR-0022 D3：数据库故障不在启动阶段被放大成接入层故障）。
      **幂等** —— 已建立引擎时直接返回，不重建引擎
      （Phase 0.6-01 · EA-0601-T02 · Issue #64）。
    * ``stop()`` —— 释放连接池（``dispose``）。**幂等**；释放失败
      **向上抛**（两层契约的里层，规格 §3.5）。
    * ``state`` —— 三态：未启用 / 已启用 / 已释放（规格 §3.3）。
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None
        self._state = ResourceState.DISABLED

    @property
    def name(self) -> str:
        """资源标识 —— 用于就绪报告与诊断。"""
        return "database"

    @property
    def state(self) -> ResourceState:
        """资源状态 —— **内存态查询，不触发任何远端 IO**（规格 §3.3）。"""
        return self._state

    async def start(self) -> None:
        """建立引擎与会话工厂。

        未配置 ``EA_DATABASE_URL`` 时**保持未启用状态**（不建引擎、不报错）——
        开发与单元测试环境因此不需要数据库即可启动。
        生产环境缺少连接串由 ``Settings`` 在启动阶段直接拒绝（更早失败）。

        **幂等**：已经建立引擎时**直接返回**，不重建 —— 否则旧的引擎与
        连接池被孤立，既不 ``dispose()`` 也不被任何人持有，池里已建立的
        连接就此泄漏。

        **失败不留半初始化状态**：引擎与会话工厂**都建立成功后**才写入
        内部引用；建立过程抛错时状态保持「未启用」，
        等价于「从未建立」。
        """
        if self._settings.database_url is None:
            return
        if self._engine is not None:
            return
        engine = create_engine(self._settings)
        session_factory = create_session_factory(engine)
        self._engine = engine
        self._session_factory = session_factory
        self._state = ResourceState.ACTIVE

    async def stop(self) -> None:
        """释放连接池。**幂等** —— 重复调用不抛异常。

        **先清引用再释放**：内部引用先置空，再 ``dispose()`` ——
        释放过程中即便抛错，也不会留下一个「以为还能用」的半开引擎。

        **释放失败向上抛**（规格 §3.5 的里层契约）——
        让真实失败原因可见；由编排器的异常保护兜住，绝不外泄到关闭流程之外。
        """
        engine = self._engine
        self._engine = None
        self._session_factory = None
        if engine is None:
            # 从未建立过 → 状态保持「未启用」，释放是空操作。
            return
        self._state = ResourceState.RELEASED
        await engine.dispose()

    @property
    def configured(self) -> bool:
        """是否已启用（配置了连接串且引擎已建立）。"""
        return self._session_factory is not None

    @property
    def engine(self) -> AsyncEngine:
        """异步引擎。不可用时抛错 —— 调用方应先看 :attr:`state`。"""
        if self._engine is None:
            raise RuntimeError(self._unavailable_reason("数据库引擎"))
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """会话工厂。不可用时抛错 —— 调用方应先看 :attr:`state`。"""
        if self._session_factory is None:
            raise RuntimeError(self._unavailable_reason("数据库会话工厂"))
        return self._session_factory

    def _unavailable_reason(self, subject: str) -> str:
        """返回不可用的**准确原因**。

        「未配置」与「已释放」是**不同的状态** —— 错误文案必须说清是哪一种，
        否则排障时会把「资源被停掉」误判成「没配数据库」
        （与 :class:`~enterprise_agent.infrastructure.redis.resource.RedisResource`
        同口径）。

        **不含凭据** —— 只说配置项名称，不回显连接串
        （``CLAUDE.md`` §4 红线 11 / 14）。
        """
        if self._state is ResourceState.RELEASED:
            return f"{subject}不可用：资源已释放（stop() 已调用）"
        return f"{subject}不可用：未配置 EA_DATABASE_URL"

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
