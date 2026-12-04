"""基础设施资源生命周期契约与编排器（Infrastructure Layer）。

（Phase 0.6-01 · EA-0601-T01 · Issue #63）

**为什么契约住在基础设施层**（规格 §3.1）：

* 契约的**定义方与实现方同层** —— 基础设施层的资源可以**显式** ``import``
  并实现协议，不再靠「方法签名碰巧一致」的鸭子类型契合。契约变更由
  mypy 与运行期检查共同守护。
* Application 层**向下依赖** Infrastructure 层是允许的方向
  （``CLAUDE.md`` §3 依赖方向自上而下）；反之则禁止。契约下沉
  **不产生**反向依赖。
* 契约不是「跨层通用基础类型」，因此**不放 ``shared/``**
  （``CLAUDE.md`` §5.9：``shared/`` 不作为所有 Protocol 的默认存放位置）。

**契约只统一「生命周期」，不统一「使用方式」**（规格 §4 章原则）：
PostgreSQL 是「连接池 + 会话工厂」，Redis 是「客户端 + 池」——
各自的使用抽象保持原生，本模块只要求它们都能被**建立**与**释放**。

**编排器语义**（规格 §3.2）：

* 按注册顺序 ``start``；
* 启动失败 → 逆序释放**已成功建立**的资源 → 抛出原始异常
  （失败资源自身不释放 —— 它没建立成功）；
* ``stop_all`` 逐个捕获释放异常，记日志、继续释放其余资源，
  **绝不**把异常抛给调用方（关闭阶段的异常不应阻止进程退出）；
* ``stop_all`` **幂等** —— 第二次调用不重复释放；
* 注册期**即刻校验** —— 不等到启动时才炸。
"""

from __future__ import annotations

import logging
from abc import abstractmethod
from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol, TypeVar, runtime_checkable

logger = logging.getLogger(__name__)


class ResourceState(StrEnum):
    """资源状态（规格 §3.3）。

    三态取代了此前「未配置 / 已释放」语义不一致的做法 ——
    释放后的资源必须能被明确区分于从未启用的资源，
    否则排障时会把「资源被停掉」误判成「没配」。

    * ``DISABLED`` —— 该资源在当前部署形态下**未启用**
      （如未配置 ``EA_REDIS_URL``）。
    * ``ACTIVE`` —— 资源已建立，可用。
    * ``RELEASED`` —— 资源曾建立但已被释放。

    **状态由资源自身维护** —— 编排器不推断、不缓存。
    """

    DISABLED = "disabled"
    ACTIVE = "active"
    RELEASED = "released"


@runtime_checkable
class ManagedResource(Protocol):
    """由生命周期统一管理的资源。

    **实现约定**（规格 §3.1）：

    * ``start()`` 建立资源所需的**进程内对象**，**不要求**建立远端连接
      （惰性连接原则，规格 §3.4）；失败时**不得**留下半初始化状态；
      重复调用**幂等**。
    * ``stop()`` 释放远端连接与本地句柄，**幂等**；释放失败**向上抛**
      （两层契约的里层，规格 §3.5）—— 由编排层统一兜底。
    * ``state`` 回答「现在是什么状态」；**查询状态不得触发任何远端 IO**
      （规格 §3.3）。

    **本协议由基础设施层定义** —— 资源实现方与定义方同层，
    实现方**显式继承**本协议（不再依赖结构化类型的鸭子契合）。

    **四个成员一律 ``@abstractmethod``** —— 显式继承本协议的资源
    **必须实现全部成员**，否则 mypy 与运行期都会拒绝实例化。
    只写 ``...`` 的协议体对「显式继承」是**没有约束力**的：
    漏实现的方法会静默继承成 ``None``（调用即 ``TypeError``），
    漏实现的属性会静默返回 ``None`` —— 契约形同虚设。
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """资源的**稳定标识**（用于诊断与就绪报告，如 ``database``）。"""
        ...

    @property
    @abstractmethod
    def state(self) -> ResourceState:
        """资源当前状态（内存态查询，不触发远端 IO）。"""
        ...

    @abstractmethod
    async def start(self) -> None:
        """建立资源。"""
        ...

    @abstractmethod
    async def stop(self) -> None:
        """释放资源。"""
        ...


_ResourceT = TypeVar("_ResourceT", bound=ManagedResource)


def find_resource(
    resources: Sequence[ManagedResource],
    resource_type: type[_ResourceT],
) -> _ResourceT | None:
    """按类型从资源集合中取出**第一个**匹配的资源。

    **为什么住在生命周期模块**：它只依赖 :class:`ManagedResource` 协议，
    与「角色 → 资源集合」无关 —— 放在构建模块里会让接入层为了一个
    通用查找而依赖整个资源构建模块。

    **找不到时返回 ``None`` 而不是抛错** —— 「集合里没有这种资源」
    在不同调用点有不同的处置方式（接入层依赖注入要区分「已释放」与
    「从未装配」，资源集合入口则直接视为装配异常），
    抛错的策略留给调用方决定。

    :param resources: 资源集合（通常来自资源构建入口）。
    :param resource_type: 目标资源类型。
    :return: 匹配的资源；没有则 ``None``。
    """
    for resource in resources:
        if isinstance(resource, resource_type):
            return resource
    return None


class ResourceManager:
    """按建立顺序登记资源，按相反顺序释放。

    * **启动失败即释放**：某个资源 ``start`` 失败时，已建立的资源会被
      **逆序释放**，然后异常继续向上抛出 —— 不留半启动的进程。
    * **释放有异常保护**：单个资源 ``stop`` 抛异常只记日志，
      不阻断其余资源释放。
    * **注册期校验**：只接受满足 :class:`ManagedResource` 协议的实例。
    """

    def __init__(self) -> None:
        """初始化资源管理器。"""
        self._resources: list[ManagedResource] = []
        self._started: list[ManagedResource] = []

    @property
    def started(self) -> tuple[ManagedResource, ...]:
        """已成功建立的资源。"""
        return tuple(self._started)

    @property
    def resources(self) -> tuple[ManagedResource, ...]:
        """已登记的全部资源（含尚未建立成功的）。

        编排器**不推断、不缓存**资源状态 —— 状态由资源自身提供
        （规格 §3.3）。本属性只用于「登记了哪些资源」的查询，
        例如关闭后仍需区分「资源已释放」与「应用未装配资源」。
        """
        return tuple(self._resources)

    def add(self, resource: ManagedResource) -> None:
        """登记一个资源。

        :param resource: 待管理的资源，必须满足 :class:`ManagedResource` 协议。
        :raises TypeError: 传入对象不满足协议 —— **注册时即刻失败**，
            不等到启动时才炸。
        """
        if not isinstance(resource, ManagedResource):
            raise TypeError(
                "资源必须实现 ManagedResource 协议："
                f"{type(resource).__name__} 不满足协议"
            )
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
                    "资源启动失败，开始释放已建立资源: %s", resource.name
                )
                await self.stop_all()
                raise
            self._started.append(resource)

    async def stop_all(self) -> None:
        """逆序释放全部已建立的资源（异常受保护）。

        **幂等** —— 第二次调用是空操作（已释放的资源从列表中摘除）。
        释放失败只记日志，**不外抛** —— 关闭阶段的异常不应阻止进程退出，
        也不应阻止其余资源被释放。
        """
        while self._started:
            resource = self._started.pop()
            try:
                await resource.stop()
            except Exception:
                logger.exception("资源释放失败（已忽略）: %s", resource.name)


__all__ = ["ManagedResource", "ResourceManager", "find_resource"]
