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

**Redis 入口同理**：``get_redis_client`` 交出的是**原生**客户端，
不封装 Key-Value 读写、不建缓存抽象（Spec D5）。
Redis **不是事实来源**（基线 §13.4），未配置时明确报错而非静默降级。

**统一错误契约**（Phase 0.6-01 · EA-0601-T04 · Issue #66，规格 §6.3）：

* 资源处于「未启用」或「已释放」→ ``DependencyUnavailableError`` →
  **HTTP 503**（``DEPENDENCY_UNAVAILABLE`` / ``UPSTREAM_ERROR``）。
  两种状态的**诊断理由不同** —— 503 相同，理由不同。
* **装配异常**（应用状态上根本没有资源）→ 500。
  那是**应用缺陷**，不是依赖不可用，两者不可混同。
"""

from __future__ import annotations

from typing import TypeVar

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.api.exceptions import DependencyUnavailableError
from enterprise_agent.application.iam.auth_service import AuthService
from enterprise_agent.application.iam.identity import IdentityProvider
from enterprise_agent.application.services.event_stream_service import EventStreamService
from enterprise_agent.application.services.session_service import SessionService
from enterprise_agent.application.services.task_cancel_service import TaskCancelService
from enterprise_agent.application.services.task_service import TaskService
from enterprise_agent.harness.engine.agent_engine import AgentEngine
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.health.service import HealthService
from enterprise_agent.infrastructure.lifecycle import (
    ManagedResource,
    ProcessPhase,
    ProcessPhaseTracker,
    ResourceState,
    find_resource,
)
from enterprise_agent.infrastructure.redis.client import Redis
from enterprise_agent.infrastructure.redis.resource import RedisResource

_resource_type = TypeVar("_resource_type", bound=ManagedResource)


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


def get_phase_tracker(request: Request) -> ProcessPhaseTracker:
    """取出当前应用实例的进程阶段持有者。

    :param request: 当前请求。
    :raises RuntimeError: 应用未装配阶段持有者 —— 装配流程异常（500）。
    """
    tracker: ProcessPhaseTracker | None = getattr(request.app.state, "phase_tracker", None)
    if tracker is None:  # pragma: no cover - 应用未正确装配时的兜底
        raise RuntimeError("应用未装配进程阶段持有者 —— create_app() 装配流程异常")
    return tracker


def get_current_phase(request: Request) -> ProcessPhase:
    """取出当前应用实例的进程阶段。

    :param request: 当前请求。
    """
    return get_phase_tracker(request).phase


def get_health_service(request: Request) -> HealthService:
    """取出当前应用实例的健康服务（就绪判定内核）。

    **取不到就是装配异常** → 落到统一错误边界（**500**），**不返回 503**
    —— 503 表示「依赖不可用」，500 表示「应用缺陷」，两者不可混同
    （规格 §13.6）。

    :param request: 当前请求。
    :raises RuntimeError: 应用未装配健康服务 —— 装配流程异常（500）。
    """
    service: HealthService | None = getattr(
        request.app.state, "health_service", None
    )
    if service is None:  # pragma: no cover - 应用未正确装配时的兜底
        raise RuntimeError("应用未装配健康服务 —— create_app() 装配流程异常")
    return service


def _resolve_resource(
    request: Request,
    attribute: str,
    resource_type: type[_resource_type],
    label: str,
) -> _resource_type:
    """从应用状态上取出资源本体。

    **关闭后的回退**：应用关闭时状态上的资源引用会被**清空**
    （规格 §5.3），但编排器的登记表**保留** —— 据此可以区分两种拒绝：

    * 资源**已释放** → 503（依赖此刻不可用，规格 §6.3）；
    * 应用**从未装配**该资源 → 500（装配流程异常，是应用缺陷）。

    :raises RuntimeError: 应用未装配该资源 —— 装配流程异常（500）。
    """
    resource: _resource_type | None = getattr(request.app.state, attribute, None)
    if resource is not None:
        return resource

    manager = getattr(request.app.state, "resources", None)
    if manager is not None:
        candidate = find_resource(manager.resources, resource_type)
        if candidate is not None:
            return candidate

    raise RuntimeError(f"应用未装配 {label} —— create_app() 装配流程异常")


def get_database_resource(request: Request) -> DatabaseResource:
    """取出当前应用实例的数据库资源（连接池持有者）。

    资源由 lifespan 登记在 ``app.state.database`` 上。

    :param request: 当前请求。
    :raises RuntimeError: 应用未装配数据库资源 —— 装配流程异常（500）。
    """
    return _resolve_resource(request, "database", DatabaseResource, "数据库资源")


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    """取出数据库会话工厂。

    **只交出会话工厂，不开启会话** —— 会话与事务由业务路由在服务层用
    ``transaction()`` / ``read_session()`` 划定（Spec D7 / D8）。

    **未配置 ``EA_DATABASE_URL`` 时的行为**：数据库资源保持「未启用」，
    取 ``session_factory`` 会抛 :class:`DependencyUnavailableError`（**503**）
    —— **不静默伪造一个不可用的工厂**。

    **为什么也是 503 而不是 500**（规格 §6.3）：「未配置」与「已释放」
    都是**部署形态或生命周期阶段**，不是代码缺陷；落成 500 会把运维
    引向「查堆栈」，而实际只需要看一眼 ``EA_DATABASE_URL`` 或
    应用是否已经关闭。**装配异常**（状态上根本没有资源）才落 500。

    :param request: 当前请求。
    :raises DependencyUnavailableError: 数据库未启用或已释放（503）。
    """
    resource = get_database_resource(request)
    try:
        return resource.session_factory
    except RuntimeError as exc:
        # 基础设施层用裸 RuntimeError 表达「不可用」——
        # 基础设施层不该认识 HTTP 语义，转换在接入层做。
        raise _translate_unavailable("数据库", resource, exc) from exc


def get_redis_resource(request: Request) -> RedisResource:
    """取出当前应用实例的 Redis 资源（连接池与客户端的持有者）。

    资源由 lifespan 登记在 ``app.state.redis`` 上。

    :param request: 当前请求。
    :raises RuntimeError: 应用未装配 Redis 资源 —— 装配流程异常（500）。
    """
    return _resolve_resource(request, "redis", RedisResource, "Redis 资源")


def get_redis_client(request: Request) -> Redis:
    """取出原生异步 Redis 客户端。

    **本工程里 Redis 客户端的唯一取用入口**（Spec D4）。

    **未配置 ``EA_REDIS_URL`` 时的行为**：Redis 资源保持「未启用」，
    取 ``client`` 会抛 :class:`DependencyUnavailableError` ——
    **不静默伪造一个不可用的客户端**，也不引入「可选客户端 / 惰性降级」
    返回类型：静默降级会让「Redis 不可用」变成运行期的怪异行为，
    而不是明确的失败。

    **为什么是 503 而不是 500**：Redis 在基线 §13.4 的定位是
    缓存 / Pub/Sub / 限流 / 协调，**生产环境不强制配置** ——
    「未配置 Redis」是**部署形态**，不是代码缺陷。落成 500 会让运维
    从「查堆栈」开始，而实际只需要看一眼 ``EA_REDIS_URL``；
    503 的语义是「服务正常，依赖此刻不可用」，调用方重试有意义。

    :param request: 当前请求。
    :raises RuntimeError: 应用未装配 Redis 资源 —— 装配流程异常（500）。
    :raises DependencyUnavailableError: Redis 未启用或已释放（503）。
    """
    resource = get_redis_resource(request)
    try:
        return resource.client
    except RuntimeError as exc:
        raise _translate_unavailable("Redis", resource, exc) from exc


def _translate_unavailable(
    resource_label: str,
    resource: ManagedResource,
    reason: Exception,
) -> DependencyUnavailableError:
    """把资源的「不可用」翻译成统一错误契约（规格 §6.3）。

    **两种状态同一个状态码，不同诊断理由**：

    * 「未启用」→ 部署形态问题，看配置项；
    * 「已释放」→ 生命周期阶段问题，看应用是否已关闭。

    **错误信息不含堆栈、连接串、口令**
    （``CLAUDE.md`` §4 红线 14；ADR-0021 D2）——
    ``details`` 只承载基础设施层给出的**安全**reason文本。
    """
    if resource.state is ResourceState.RELEASED:
        message = f"{resource_label}资源已释放，相关能力当前不可用"
    else:
        message = f"{resource_label}未启用，相关能力当前不可用"
    return DependencyUnavailableError(message, details={"reason": str(reason)})


def get_agent_engine(request: Request) -> AgentEngine:
    """取出当前应用实例的 Agent 执行引擎。

    **取不到就是装配异常 → 500**（不是 503）—— 503 表示「依赖不可用」，
    500 表示「应用缺陷」，两者不可混同（规格 §13.6）。引擎由 lifespan
    在启动期装配并挂在 ``app.state.agent_engine`` 上。

    :param request: 当前请求。
    :raises RuntimeError: 应用未装配 Agent 引擎 —— 装配流程异常（500）。
    """
    engine: AgentEngine | None = getattr(request.app.state, "agent_engine", None)
    if engine is None:  # pragma: no cover - 应用未正确装配时的兜底
        raise RuntimeError("应用未装配 Agent 引擎 —— create_app() 装配流程异常")
    return engine


def get_bearer_token(request: Request) -> str | None:
    """取出请求携带的 **Bearer 令牌**；没带（或格式不对）返回 ``None``。

    **只认 ``Bearer <token>`` 一种形态** —— 大小写不敏感地匹配 scheme，
    令牌本身原样返回。

    **为什么放在依赖里** —— 令牌是「本次请求是谁」的输入，接入层取它、
    交给身份提供方；业务层不碰 ``Authorization`` 头。

    :param request: 当前请求。
    """
    header_value = request.headers.get("authorization")
    if not header_value:
        return None
    scheme, _, token = header_value.partition(" ")
    if scheme.lower() != "bearer":
        return None
    token = token.strip()
    return token or None


def get_auth_service(request: Request) -> AuthService:
    """取出当前应用实例的登录服务。

    **取不到 → 503** —— 令牌身份未启用（``EA_AUTH_TOKEN_SECRET`` 未配置
    或数据库不可用）是**部署形态**，不是代码缺陷。

    :param request: 当前请求。
    :raises DependencyUnavailableError: 登录服务未装配（503）。
    """
    service: AuthService | None = getattr(request.app.state, "auth_service", None)
    if service is None:
        raise DependencyUnavailableError(
            "登录服务未装配，相关能力当前不可用",
            details={"reason": "auth_service_not_assembled"},
        )
    return service


def get_identity_provider(request: Request) -> IdentityProvider:
    """取出当前应用实例的身份提供方。

    **取不到 → 503**（``DependencyUnavailableError``）——
    身份源缺失是**部署形态**（生产环境不装配开发态身份），
    不是代码缺陷。落成 500 会让运维从「查日志里的堆栈」开始，
    而实际只需要看一眼 ``EA_DEV_IDENTITY_*``（规格 §13.6）。

    **理由文本可区分** —— 「身份提供方未装配」与「身份已装配但未配置」
    是两种不同的部署形态。

    :param request: 当前请求。
    :raises DependencyUnavailableError: 身份提供方未装配（503）。
    """
    provider: IdentityProvider | None = getattr(
        request.app.state, "identity_provider", None
    )
    if provider is None:
        raise DependencyUnavailableError(
            "身份提供方未装配，相关能力当前不可用",
            details={"reason": "identity_provider_not_assembled"},
        )
    return provider


def get_session_service(request: Request) -> SessionService:
    """取出当前应用实例的会话服务。

    **取不到 → 503** —— 会话服务依赖数据库（会话工厂）与身份提供方，
    两者任一不可用都会让它无法工作（部署形态，不是代码缺陷）。

    :param request: 当前请求。
    :raises DependencyUnavailableError: 会话服务未装配（503）。
    """
    service: SessionService | None = getattr(request.app.state, "session_service", None)
    if service is None:
        raise DependencyUnavailableError(
            "会话服务未装配，相关能力当前不可用",
            details={"reason": "session_service_not_assembled"},
        )
    return service


def get_task_service(request: Request) -> TaskService:
    """取出当前应用实例的 Task 服务。

    **取不到 → 503** —— 与 :func:`get_session_service` 同一形态：
    Task 服务依赖数据库（会话工厂）与身份提供方，
    两者任一不可用都会让它无法工作（部署形态，不是代码缺陷）。

    :param request: 当前请求。
    :raises DependencyUnavailableError: Task 服务未装配（503）。
    """
    service: TaskService | None = getattr(request.app.state, "task_service", None)
    if service is None:
        raise DependencyUnavailableError(
            "Task 服务未装配，相关能力当前不可用",
            details={"reason": "task_service_not_assembled"},
        )
    return service


def get_event_stream_service(request: Request) -> EventStreamService:
    """取出当前应用实例的 SSE 事件流服务。

    **取不到 → 503** —— 事件流服务依赖数据库（会话工厂）与身份提供方，
    两者任一不可用都会让它无法工作（部署形态，不是代码缺陷）。

    :param request: 当前请求。
    :raises DependencyUnavailableError: 事件流服务未装配（503）。
    """
    service: EventStreamService | None = getattr(
        request.app.state, "event_stream_service", None
    )
    if service is None:
        raise DependencyUnavailableError(
            "事件流服务未装配，相关能力当前不可用",
            details={"reason": "event_stream_service_not_assembled"},
        )
    return service


def get_task_cancel_service(request: Request) -> TaskCancelService:
    """取出当前应用实例的 Task 取消服务。

    **取不到 → 503** —— 与 :func:`get_task_service` 同一形态。

    :param request: 当前请求。
    :raises DependencyUnavailableError: 取消服务未装配（503）。
    """
    service: TaskCancelService | None = getattr(
        request.app.state, "task_cancel_service", None
    )
    if service is None:
        raise DependencyUnavailableError(
            "Task 取消服务未装配，相关能力当前不可用",
            details={"reason": "task_cancel_service_not_assembled"},
        )
    return service


__all__ = [
    "get_agent_engine",
    "get_auth_service",
    "get_bearer_token",
    "get_current_phase",
    "get_database_resource",
    "get_event_stream_service",
    "get_health_service",
    "get_identity_provider",
    "get_phase_tracker",
    "get_redis_client",
    "get_redis_resource",
    "get_request_id",
    "get_session_factory",
    "get_session_service",
    "get_settings",
    "get_task_cancel_service",
    "get_task_service",
]
