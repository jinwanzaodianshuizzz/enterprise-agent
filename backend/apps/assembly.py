"""组合层的**装配辅助单元**（Phase 0.5C-01 · EA-05C01-T08 · Issue #24）。

**为什么在组合层**：Worker 是**跨层边界上的宿主进程**（CLAUDE.md §5.9）——
它承担 Runtime 职责，并在内部装配 Harness。装配**发生在组合层**，
Runtime 与 Harness 都不感知「连接池从哪来」。

**本单元解决什么**：把「装配 ``DatabaseResource`` → 取得会话工厂 →
进程退出时释放」抽成一个**可复用**的单元，供未来各 Worker 进程入口直接调用：

.. code-block:: python

    provider = DatabaseSessionProvider(settings)
    await provider.start()
    try:
        factory = provider.session_factory   # 构造注入给 Runtime 侧
        ...
    finally:
        await provider.stop()               # 幂等释放

**本阶段不提供调用它的进程入口** —— ``apps/agent_worker/`` 等入口属 Phase 1
「Agent Worker 是宿主进程」的落地范围，此处只提供可复用的装配能力。

**会话只作为方法参数在调用链上流动**：会话工厂经**构造注入**交给 Runtime 侧，
不进入 ``ExecutionContext`` / ``RuntimeExecutionContext`` 等跨层契约对象
（Spec D7 约束）。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.lifecycle import ManagedResource, ResourceManager
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_database_resource,
)

__all__ = ["DatabaseSessionProvider"]


class DatabaseSessionProvider:
    """进程级数据库会话提供者（组合层装配辅助）。

    **与 API 路径语义一致**：两条路径最终交出的都是
    :class:`~sqlalchemy.ext.asyncio.async_sessionmaker`，
    事务边界都由调用方用 ``transaction()`` / ``read_session()`` 划定
    （Spec D7 / D8）。
    """

    def __init__(self, settings: Settings) -> None:
        """构造提供者（**不建立连接** —— 引擎是惰性的）。

        **只请求数据库一个资源**（Worker 类角色，规格 §5.2）——
        Worker 进程不顺带建立自己用不到的 Redis 客户端。

        :param settings: 进程配置。
        """
        self._manager = ResourceManager()
        self._resources: list[ManagedResource] = build_resources(ProcessRole.WORKER, settings)
        for resource in self._resources:
            self._manager.add(resource)
        self._database = find_database_resource(self._resources)

    @property
    def configured(self) -> bool:
        """数据库资源是否已启用（配置了连接串）。"""
        return self._database.configured

    async def start(self) -> None:
        """装配资源。

        **启动期不建立连接** —— 连接池惰性建连（ADR-0022 D3）。
        未配置 ``EA_DATABASE_URL`` 时数据库资源保持「未启用」，不报错。
        """
        await self._manager.start_all()

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """会话工厂 —— 供 Runtime 侧**构造注入**。

        未配置连接串时取不到工厂（抛 ``RuntimeError``）——
        **不静默伪造**一个不可用的工厂。
        """
        return self._database.session_factory

    async def stop(self) -> None:
        """释放资源。**幂等** —— 重复调用不抛异常。"""
        await self._manager.stop_all()
