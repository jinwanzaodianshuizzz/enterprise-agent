"""应用生命周期的资源管理。

**核心原则：lifespan 不建立任何外部连接**（Phase 0.4A 已定结论，Phase 0.5B 保留）。

* 基础设施故障会被放大成接入层故障 —— 「PG 挂了 → API 也起不来」；
* 单元层用例会因此被迫依赖外部服务，失去独立可运行性。

Phase 0.5B 起，数据库资源（连接池）在这里登记：
**登记的是连接池对象，不是已建立的连接** —— SQLAlchemy 的连接池是惰性的，
真正的 TCP 连接在第一次执行语句时才发生（ADR-0022 D3）。
因此「数据库此刻不可用」不会让进程起不来，但进程退出时连接池会被释放。

Phase 0.5D-01 起，Redis 资源同样在这里登记：登记的是**连接池与客户端对象**，
不是已建立的连接 —— redis-py 的连接池也是惰性的（Spec D3）。
两条资源共用同一套「建立 → 使用 → 释放」机制。

本模块提供的是**集中管理**机制（建立 → 使用 → 释放）：
接入新的基础设施客户端时在这里登记资源即可，不需要改动生命周期骨架。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.redis.resource import RedisResource

logger = logging.getLogger(__name__)


@runtime_checkable
class ManagedResource(Protocol):
    """由生命周期统一管理的资源。

    实现约定：``start`` 失败时**不应**留下半初始化的状态；
    ``stop`` 必须**幂等**且**不抛异常**（释放失败只记日志）。
    """

    async def start(self) -> None:
        """建立资源。"""
        ...

    async def stop(self) -> None:
        """释放资源。"""
        ...


class AppResources:
    """应用进程级资源容器。

    持有进程配置，**不持有任何外部连接** —— 这是刻意的：
    启动期建立连接会把基础设施故障放大成接入层故障。
    连接池由独立的 :class:`DatabaseResource` 承载。
    """

    def __init__(self, settings: Settings) -> None:
        """初始化资源容器。

        :param settings: 进程配置。
        """
        self.settings = settings
        self.started = False

    async def start(self) -> None:
        """启动资源（当前无外部资源，仅标记状态）。"""
        self.started = True

    async def stop(self) -> None:
        """释放资源（当前无外部资源，仅标记状态）。"""
        self.started = False


class ResourceManager:
    """按建立顺序登记资源，按相反顺序释放。

    * **启动失败即释放**：某个资源 ``start`` 失败时，已建立的资源会被
      **逆序释放**，然后异常继续向上抛出 —— 不留半启动的进程。
    * **释放有异常保护**：单个资源 ``stop`` 抛异常只记日志，不阻断其余资源释放。
    """

    def __init__(self) -> None:
        """初始化资源管理器。"""
        self._resources: list[ManagedResource] = []
        self._started: list[ManagedResource] = []

    @property
    def started(self) -> tuple[ManagedResource, ...]:
        """已成功建立的资源。"""
        return tuple(self._started)

    def add(self, resource: ManagedResource) -> None:
        """登记一个资源。

        :param resource: 待管理的资源。
        """
        self._resources.append(resource)

    async def start_all(self) -> None:
        """依次建立全部资源。

        任一资源建立失败 → 逆序释放已建立的资源 → 抛出原异常。
        """
        for resource in self._resources:
            try:
                await resource.start()
            except Exception:
                logger.exception(
                    "资源启动失败，开始释放已建立资源: %s", type(resource).__name__
                )
                await self.stop_all()
                raise
            self._started.append(resource)

    async def stop_all(self) -> None:
        """逆序释放全部已建立的资源（异常受保护）。"""
        while self._started:
            resource = self._started.pop()
            try:
                await resource.stop()
            except Exception:
                logger.exception("资源释放失败（已忽略）: %s", type(resource).__name__)


def build_resources(settings: Settings) -> list[ManagedResource]:
    """构造应用默认资源集合。

    Phase 0.5B 起包含数据库连接池资源（ADR-0022）。
    Phase 0.5D-01 起追加 Redis 资源（Issue #32 / Spec D4）——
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
    "ManagedResource",
    "ResourceManager",
    "build_resources",
    "find_database_resource",
    "find_redis_resource",
]
