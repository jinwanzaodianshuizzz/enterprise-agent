"""FastAPI 依赖注入（本阶段最小集）。

只放**跨路由复用**的依赖。路由专属依赖直接写在路由函数签名里，
不为了「看起来完备」而逐个包装。

**边界**：依赖只负责「取到值」，不做鉴权判定 ——
鉴权属 Phase 1，且可信身份必须由服务端注入，不信任前端自报
（``CLAUDE.md`` §4 红线 6）。

**会话边界**：依赖**只交出会话工厂**，**不开启会话、不开启事务** ——
事务边界由业务路由在**服务层**用 ``transaction()`` / ``read_session()``
划定（Spec D7 / D8）。依赖里开事务会让「这段代码会不会写库」变得不可读，
也会把写路径与读路径混成一条。
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.resource import DatabaseResource


def get_settings(request: Request) -> Settings:
    """取出当前应用实例的进程配置。

    :param request: 当前请求。
    """
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is None:  # pragma: no cover - 应用未正确装配时的兜底
        raise RuntimeError("应用未装配 Settings —— create_app() 装配流程异常")
    return settings


def get_request_id(request: Request) -> str:
    """取出当前请求的追踪 ID。

    :param request: 当前请求。
    """
    state = request.scope.get("state")
    if isinstance(state, dict):
        value = state.get("request_id")
        if isinstance(value, str):
            return value
    return ""


def get_database_resource(request: Request) -> DatabaseResource:
    """取出当前应用实例的数据库资源（连接池持有者）。

    资源由 lifespan 登记在 ``app.state.database`` 上。

    :param request: 当前请求。
    :raises RuntimeError: 应用未装配数据库资源 —— 装配流程异常。
    """
    resource: DatabaseResource | None = getattr(request.app.state, "database", None)
    if resource is None:  # pragma: no cover - 应用未正确装配时的兜底
        raise RuntimeError("应用未装配数据库资源 —— create_app() 装配流程异常")
    return resource


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    """取出数据库会话工厂。

    **只交出会话工厂，不开启会话** —— 会话与事务由业务路由在服务层用
    ``transaction()`` / ``read_session()`` 划定（Spec D7 / D8）。

    **未配置 ``EA_DATABASE_URL`` 时的行为不变**：数据库资源保持「未启用」，
    取 ``session_factory`` 会抛 ``RuntimeError``（与 Phase 0.5B 一致）——
    **不静默伪造一个不可用的工厂**。

    :param request: 当前请求。
    """
    return get_database_resource(request).session_factory


__all__ = [
    "get_database_resource",
    "get_request_id",
    "get_session_factory",
    "get_settings",
]
