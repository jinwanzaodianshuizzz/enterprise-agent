"""资源集合构建入口（Infrastructure Layer）。

（Phase 0.6-01 · EA-0601-T01 · Issue #63）

**唯一入口原则**（规格 §6.1）：每一个基础设施客户端，在进程内只有
**一个创建点**、**一个持有者**、**一个释放点**。本模块是资源集合的
**唯一构建入口** —— 业务模块不得自行 ``DatabaseResource(settings)``。

**为什么在基础设施层**：集合里装的都是基础设施层的资源
（数据库连接池、Redis 客户端），由基础设施层负责创建它们；
组合层与接入层只负责**按角色挑选**并持有。
"""

from __future__ import annotations

from collections.abc import Sequence

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.lifecycle import ManagedResource, ResourceState
from enterprise_agent.infrastructure.redis.resource import RedisResource


class AppResources:
    """应用进程级资源容器。

    持有进程配置，**不持有任何外部连接** —— 这是刻意的：
    启动期建立连接会把基础设施故障放大成接入层故障。
    连接池由独立的 :class:`DatabaseResource` 承载。

    .. note::

       本类是一个**占位资源**，将在 Phase 0.6-01 · EA-0601-T03
       （Issue #65）随「角色化资源集合」一并退场。
    """

    def __init__(self, settings: Settings) -> None:
        """初始化资源容器。

        :param settings: 进程配置。
        """
        self.settings = settings
        self.started = False
        self._state = ResourceState.DISABLED

    @property
    def name(self) -> str:
        """资源标识 —— 用于就绪报告与诊断。"""
        return "app"

    @property
    def state(self) -> ResourceState:
        """资源状态 —— **内存态查询，不触发任何远端 IO**（规格 §3.3）。"""
        return self._state

    async def start(self) -> None:
        """启动资源（当前无外部资源，仅标记状态）。"""
        self.started = True
        self._state = ResourceState.ACTIVE

    async def stop(self) -> None:
        """释放资源（当前无外部资源，仅标记状态）。"""
        self.started = False
        self._state = ResourceState.RELEASED


def build_resources(settings: Settings) -> list[ManagedResource]:
    """构造应用默认资源集合。

    登记顺序固定为 ``AppResources → DatabaseResource → RedisResource``，
    释放时自动逆序。

    未配置 ``EA_DATABASE_URL`` 时，数据库资源保持「未启用」状态，
    不建立引擎也不报错；未配置 ``EA_REDIS_URL`` 时 Redis 资源同样
    「未启用」—— 开发与单元测试环境无需数据库 / Redis 即可启动。

    :param settings: 进程配置。
    """
    return [AppResources(settings), DatabaseResource(settings), RedisResource(settings)]


def find_database_resource(resources: Sequence[ManagedResource]) -> DatabaseResource:
    """从资源集合中取出数据库资源。

    :param resources: 资源集合（通常来自 :func:`build_resources`）。
    :raises RuntimeError: 集合中没有数据库资源 —— 装配异常。
    """
    for resource in resources:
        if isinstance(resource, DatabaseResource):
            return resource
    raise RuntimeError("资源集合中缺少数据库资源 —— build_resources 装配异常")


def find_redis_resource(resources: Sequence[ManagedResource]) -> RedisResource:
    """从资源集合中取出 Redis 资源。

    与 :func:`find_database_resource` 同构。

    :param resources: 资源集合（通常来自 :func:`build_resources`）。
    :raises RuntimeError: 集合中没有 Redis 资源 —— 装配异常。
    """
    for resource in resources:
        if isinstance(resource, RedisResource):
            return resource
    raise RuntimeError("资源集合中缺少 Redis 资源 —— build_resources 装配异常")


__all__ = [
    "AppResources",
    "build_resources",
    "find_database_resource",
    "find_redis_resource",
]
