"""应用生命周期的资源管理。

**核心原则：lifespan 不建立任何外部连接**（Phase 0.4A 已定结论）。

* 基础设施故障会被放大成接入层故障 —— 「PG 挂了 → API 也起不来」；
* 单元层用例会因此被迫依赖外部服务，失去独立可运行性；
* 本阶段连对应客户端依赖都还没引入。

外部资源一律**按需连接**：真正需要时才创建，用完即释放。

本模块提供的是**集中管理**机制（建立 → 使用 → 释放），Phase 1 接入
PostgreSQL 连接池时在这里登记资源即可，不需要改动生命周期骨架。
"""

from __future__ import annotations

import logging
from typing import Protocol, runtime_checkable

from enterprise_agent.infrastructure.config.settings import Settings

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

    当前阶段**不持有任何外部连接** —— 这是刻意的：启动期连接会把基础设施故障
    放大成接入层故障。Phase 1 接入 PostgreSQL 时，在这里持有连接池，
    由 :class:`ResourceManager` 负责建立与释放。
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

    Phase 1 接入 PostgreSQL 时，在这里追加连接池资源即可 ——
    生命周期骨架不需要改动。

    :param settings: 进程配置。
    """
    return [AppResources(settings)]


__all__ = ["AppResources", "ManagedResource", "ResourceManager", "build_resources"]
