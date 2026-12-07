"""PostgreSQL 异步引擎与会话工厂（Infrastructure Layer）。

**职责边界**：本模块只负责「怎么连、怎么拿会话」，
**不含任何业务查询** —— 业务仓储（Repository）在接入对应模块时再建。

**为什么用 SQLAlchemy 的异步方言而不是裸 psycopg**：
本工程的 ORM 基线是 SQLAlchemy Async（``CLAUDE.md`` §2），
Runtime 的 Task / Run / Event 状态表需要 ORM 映射与事务边界。
引擎与会话工厂是这条链路的入口，先把它立稳，
后续每接一个模块只需要在它之上加映射与仓储，不需要重写连接管理。

**方言说明（容易踩坑）**：SQLAlchemy 的 ``postgresql://`` 默认方言指向
**psycopg2**（同步、本工程未安装）。psycopg 3 的异步驱动必须显式声明为
``postgresql+psycopg://``，否则运行期会报「找不到 psycopg2」。
因此本模块统一把连接串规范化到 psycopg 3 异步方言，
运维在环境变量里写标准的 ``postgresql://`` 即可。
"""

from __future__ import annotations

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from enterprise_agent.infrastructure.config.settings import Settings

#: 本工程统一使用的 PostgreSQL 异步方言（psycopg 3）。
PSYCOPG_DIALECT = "postgresql+psycopg"

#: 允许出现在 ``EA_DATABASE_URL`` 中的方言前缀。
#: ``postgres://`` 是历史写法，一并接受并规范化。
ACCEPTED_DIALECTS = frozenset({"postgresql", "postgres", PSYCOPG_DIALECT})


class DatabaseConfigurationError(ValueError):
    """数据库连接配置非法。

    属于**配置错误**（进程级），不是运行期错误 —— 连接串写错时
    应当在启动阶段就暴露，而不是等到第一次查询。
    """


def normalize_dsn(dsn: str) -> URL:
    """把连接串规范化为 psycopg 3 异步方言的 :class:`~sqlalchemy.engine.URL`。

    * ``postgresql://`` / ``postgres://`` → ``postgresql+psycopg://``；
    * 已经是 ``postgresql+psycopg://`` 的原样保留；
    * 其他方言直接拒绝 —— 本工程只支持 PostgreSQL。

    规范化**不修改** ``Settings`` 中保存的原始连接串（口令保持 ``SecretStr`` 掩码），
    只在建立引擎时使用。
    """
    try:
        url = make_url(dsn)
    except ArgumentError as exc:  # pragma: no cover - make_url 的错误类型随版本变化
        raise DatabaseConfigurationError(f"EA_DATABASE_URL 不是合法的连接串: {exc}") from exc

    if url.drivername not in ACCEPTED_DIALECTS:
        raise DatabaseConfigurationError(
            f"EA_DATABASE_URL 只支持 PostgreSQL 方言，收到: {url.drivername}"
        )

    if url.drivername != PSYCOPG_DIALECT:
        url = url.set(drivername=PSYCOPG_DIALECT)
    return url


def create_engine(settings: Settings) -> AsyncEngine:
    """按配置创建异步引擎。

    **不会立刻建立连接** —— SQLAlchemy 的连接池是惰性的，
    真正的 TCP 连接在第一次执行语句时才建立（ADR-0022 D3）。
    这样「数据库暂时不可用」不会在进程启动阶段被放大成「接入层起不来」。
    """
    raw = settings.database_url
    if raw is None:
        raise DatabaseConfigurationError("未配置 EA_DATABASE_URL，无法建立数据库引擎")

    url = normalize_dsn(raw.get_secret_value())

    return create_async_engine(
        url,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=settings.database_pool_timeout,
        pool_recycle=settings.database_pool_recycle,
        # 取连接前先 ping 一次：数据库重启 / 网络抖动留下的死连接
        # 在池里会被直接复用而报错，pre_ping 用一次往返把它们换掉。
        pool_pre_ping=True,
        connect_args={"connect_timeout": settings.database_connect_timeout},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """创建会话工厂。

    ``expire_on_commit=False``：提交后不自动过期对象属性 ——
    过期会在下次访问属性时触发**新的隐式查询**，在异步上下文里既慢又容易
    触发「对象已过期」的意外 IO。
    """
    return async_sessionmaker(engine, expire_on_commit=False)


def psycopg_dsn(dsn: str) -> str:
    """把连接串规范化为 **psycopg 直接可用**的形式。

    **为什么需要它** —— SQLAlchemy 的方言名带后缀（``postgresql+psycopg``），
    而 **psycopg 自己的连接串解析器不认这个后缀**（它只认
    ``postgresql://`` / ``postgres://``）。Checkpointer 走的是 psycopg
    原生连接（``psycopg_pool``），因此需要一份「去掉方言后缀」的串。

    **口令原样保留** —— 连接串本身必须带口令；**不得**把它写进日志
    （``CLAUDE.md`` §4 红线 11）。诊断请用 :func:`redact_connection_url`。

    :param dsn: 原始连接串。
    :return: psycopg 可直接使用的连接串。
    :raises DatabaseConfigurationError: 连接串不是合法的 PostgreSQL 方言。
    """
    url = normalize_dsn(dsn).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


__all__ = [
    "ACCEPTED_DIALECTS",
    "PSYCOPG_DIALECT",
    "DatabaseConfigurationError",
    "create_engine",
    "create_session_factory",
    "normalize_dsn",
    "psycopg_dsn",
]
