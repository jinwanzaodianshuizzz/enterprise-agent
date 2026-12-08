"""资源集合构建入口（Infrastructure Layer）。

（Phase 0.6-01 · EA-0601-T01 / EA-0601-T03 · Issue #63 / #65）

**唯一入口原则**（规格 §6.1）：每一个基础设施客户端，在进程内只有
**一个创建点**、**一个持有者**、**一个释放点**。本模块是资源集合的
**唯一构建入口** —— 业务模块不得自行 ``DatabaseResource(settings)``。

**按进程角色划分**（规格 §5.2）：不同角色的资源集合**不得共享**。
Worker 类进程**不得**因为复用了 API 的构建函数而顺带建立 Redis 客户端 ——
那是一个自己根本不用的客户端（修正 P2）。

**为什么在基础设施层**：集合里装的都是基础设施层的资源
（数据库连接池、Redis 客户端），由基础设施层负责创建它们；
组合层与接入层只负责**按角色挑选**并持有。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import StrEnum

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.lifecycle import ManagedResource, find_resource
from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQResource
from enterprise_agent.infrastructure.redis.resource import RedisResource


class ProcessRole(StrEnum):
    """进程角色（规格 §5.2）。

    **用枚举而不是裸字符串**：角色是**领域概念**（决定一个进程持有哪些
    基础设施资源），不是任意文本。裸字符串会让「拼错角色名」与
    「角色不存在」在运行期难以区分，也让「哪些角色是合法的」这一事实
    散落在调用点而不是集中在一处。

    :class:`StrEnum` 的取值与字符串等价 —— ``ProcessRole.API == "api"``，
    因此按裸字符串调用 :func:`build_resources` 仍然可用（兼容既有调用方），
    但**推荐**直接用枚举成员，让类型检查能挡住拼写错误。
    """

    #: **API 进程**角色 —— 接入层进程，对外提供 HTTP 接口。
    API = "api"

    #: **Worker 类进程**角色 —— Agent Worker / Tool Worker / RAG Worker 等
    #: 后台进程（规格 §5.2）。
    #:
    #: 本阶段**只落地资源集合的划分**，进程入口属 Phase 2。
    WORKER = "worker"

    #: **Scheduler 进程**角色 —— 周期触发恢复判定（Phase 2.0d · ADR-0044 D19）。
    #:
    #: **资源集合 = Database only** —— Scheduler **不直连 MQ** ⇒
    #: MQ 抖动不停摆判定（ADR-0044 D19）。它只登记恢复请求事件，
    #: 投递由**投递器**负责，而投递器可多实例。
    SCHEDULER = "scheduler"

    #: **Maintenance Worker 进程**角色 —— 消费恢复请求并执行恢复动作
    #: （Phase 2.0d · ADR-0044 D19）。
    #:
    #: **资源集合 = Database + RabbitMQ** —— 它要**消费**恢复请求；
    #: **不需要 Redis**（事件通知不是它的职责）。
    MAINTENANCE = "maintenance"


def build_api_resources(settings: Settings) -> list[ManagedResource]:
    """构造 API 角色的资源集合 —— **恰为**数据库与 Redis 两项。

    登记顺序固定为 ``DatabaseResource → RedisResource``，
    释放时自动逆序。

    **Redis 是可选依赖**：未配置 ``EA_REDIS_URL`` 时该资源保持「未启用」，
    不建立客户端也不报错（基线 §13.4：Redis 不是事实来源，
    生产环境不强制配置）。

    :param settings: 进程配置。
    """
    return [DatabaseResource(settings), RedisResource(settings)]


def build_worker_resources(settings: Settings) -> list[ManagedResource]:
    """构造 Worker 类角色的资源集合 —— **数据库 + RabbitMQ + Redis**。

    **RabbitMQ 进来了**（Phase 2.0b · 切片 B · 裁决 D15 / J2）——
    Agent Worker 既**消费**消息，又**内嵌 Outbox 投递器**（规格 §13）：
    没有 MQ，Worker 起来了也不干活；而把投递器放在 API 进程会让 MQ 对
    API 变成**可选依赖**，忘配 MQ 时事件会**静默堆积**在表里。

    **Redis 也进来了**（Phase 2.0c · 切片 C · ADR-0042 D7）——
    切片 B 的 D9 把 Redis 排除在 Worker 之外，理由原文是
    「Redis 的用武之地是切片 C 的事件流」，即**为本切片预留的临时排除**。
    切片 C 落地后 Worker 需要 Redis 做两件事：发布**执行事件**通知
    （SSE Gateway 靠它实时推送）与订阅**取消请求**通知。

    **Redis 仍是可选依赖**（ADR-0042 D8）—— 未配置 ``EA_REDIS_URL`` 时
    该资源保持「未启用」，不建客户端、不报错、不阻断启动；
    **事件仍落 PG**，SSE 仍可经 ``Last-Event-ID`` 补发（只是失去实时性）。

    **登记顺序固定为「先数据库、后 RabbitMQ、再 Redis」** —— 释放时自动逆序
    （先关 Redis、再关 MQ、最后关数据库）：通知通道先关，数据库后关。

    :param settings: 进程配置。
    """
    return [
        DatabaseResource(settings),
        RabbitMQResource(settings),
        RedisResource(settings),
    ]


#: **角色 → 资源集合**的唯一映射（规格 §5.2）。
#:
#: 新增进程角色时**必须**先在此登记 —— 否则角色与资源集合的关系
#: 就散落到各个入口里，迟早出现「某个进程顺带建了用不到的资源」。
def build_scheduler_resources(settings: Settings) -> list[ManagedResource]:
    """构造 **Scheduler 角色**的资源集合 —— **Database only**。

    **为什么只有数据库**（Phase 2.0d · ADR-0044 D19）——
    Scheduler 只做「周期触发判定 + 登记恢复请求事件」，
    **不直连 RabbitMQ** ⇒ MQ 抖动不停摆判定。
    恢复请求事件的**投递**由投递器负责（可多实例）。

    :param settings: 进程配置。
    """
    return [DatabaseResource(settings)]


def build_maintenance_resources(settings: Settings) -> list[ManagedResource]:
    """构造 **Maintenance Worker 角色**的资源集合 —— **Database + RabbitMQ**。

    **为什么不需要 Redis** —— 它的职责是「消费恢复请求 → 执行恢复动作」，
    不负责事件通知；事件通知由 Agent Worker 承担。

    **登记顺序固定为「先数据库、后 RabbitMQ」** —— 释放时自动逆序
    （先关 MQ、最后关数据库）。

    :param settings: 进程配置。
    """
    return [
        DatabaseResource(settings),
        RabbitMQResource(settings),
    ]


ROLE_RESOURCE_BUILDERS: dict[ProcessRole, Callable[[Settings], list[ManagedResource]]] = {
    ProcessRole.API: build_api_resources,
    ProcessRole.WORKER: build_worker_resources,
    ProcessRole.SCHEDULER: build_scheduler_resources,
    ProcessRole.MAINTENANCE: build_maintenance_resources,
}


def build_resources(role: str | ProcessRole, settings: Settings) -> list[ManagedResource]:
    """按**进程角色**构造资源集合 —— 资源集合的**唯一构建入口**。

    :param role: 进程角色（见 :data:`ROLE_RESOURCE_BUILDERS` 的键）。
        接受 :class:`ProcessRole` 成员或与之等值的字符串。
    :param settings: 进程配置。
    :raises ValueError: 角色未登记 —— 装配异常，不猜。
    """
    try:
        resolved_role = ProcessRole(role)
    except ValueError:
        known = "、".join(sorted(item.value for item in ROLE_RESOURCE_BUILDERS))
        raise ValueError(
            f"未登记的进程角色：{role}（已知角色：{known}）"
        ) from None
    builder = ROLE_RESOURCE_BUILDERS[resolved_role]
    return builder(settings)


def find_database_resource(resources: Sequence[ManagedResource]) -> DatabaseResource:
    """从资源集合中取出数据库资源。

    :param resources: 资源集合（通常来自 :func:`build_resources`）。
    :raises RuntimeError: 集合中没有数据库资源 —— 装配异常。
    """
    resource = find_resource(resources, DatabaseResource)
    if resource is None:
        raise RuntimeError("资源集合中缺少数据库资源 —— build_resources 装配异常")
    return resource


def find_redis_resource(resources: Sequence[ManagedResource]) -> RedisResource:
    """从资源集合中取出 Redis 资源。

    与 :func:`find_database_resource` 同构。

    :param resources: 资源集合（通常来自 :func:`build_resources`）。
    :raises RuntimeError: 集合中没有 Redis 资源 —— 装配异常。
    """
    resource = find_resource(resources, RedisResource)
    if resource is None:
        raise RuntimeError("资源集合中缺少 Redis 资源 —— build_resources 装配异常")
    return resource


def find_rabbitmq_resource(resources: Sequence[ManagedResource]) -> RabbitMQResource:
    """从资源集合中取出 RabbitMQ 资源。

    与 :func:`find_database_resource` 同构。

    :param resources: 资源集合（通常来自 :func:`build_resources`）。
    :return: RabbitMQ 资源。
    :raises RuntimeError: 集合中没有 RabbitMQ 资源 —— 装配异常。
    """
    resource = find_resource(resources, RabbitMQResource)
    if resource is None:
        raise RuntimeError("资源集合中缺少 RabbitMQ 资源 —— build_resources 装配异常")
    return resource


__all__ = [
    "ROLE_RESOURCE_BUILDERS",
    "ProcessRole",
    "build_api_resources",
    "build_resources",
    "build_worker_resources",
    "find_database_resource",
    "find_rabbitmq_resource",
    "find_redis_resource",
]
