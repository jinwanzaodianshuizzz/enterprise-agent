"""应用工厂 —— 可测试的纯函数。

**为什么是工厂**：进程装配（读取配置、初始化日志、启动服务）由
``backend/apps/api/main.py``（组合层）负责；本模块只负责**构建应用对象**，
可以被测试直接调用、可以用不同配置多次实例化。

**lifespan 登记并释放资源，但不建立任何外部连接** —— 详见
:mod:`enterprise_agent.infrastructure.lifecycle`（契约与编排器）
与 :mod:`enterprise_agent.infrastructure.resource_sets`（资源集合构建入口）。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# **导入即登记** —— 全部 18 张业务表进共享 MetaData。
#
# **为什么这里必须导入** —— 跨 Schema 外键用**字符串形式**声明，
# 代价是「被引用的目标表必须已经登记在同一份元数据里」，
# 否则 flush 时抛 ``NoReferencedTableError``。
# ``runtime.agent_message`` 的外键指向 ``runtime.agent_task`` /
# ``runtime.agent_run`` / ``runtime.agent_session`` / ``iam.tenant`` ——
# 这四张表分属不同模块，**只有本模块**把它们整体登记进来。
# 任何要 flush 业务表的使用方，在使用仓储**之前**都要经过这里。
import enterprise_agent.application.orm_registry  # noqa: F401
from enterprise_agent.application.agent_runtime import (
    assemble_agent_runtime,
)
from enterprise_agent.application.api.errors import (
    UnhandledExceptionMiddleware,
    register_exception_handlers,
)
from enterprise_agent.application.api.middleware import (
    AccessLogMiddleware,
    RequestContextMiddleware,
)
from enterprise_agent.application.api.routers import health as health_routers
from enterprise_agent.application.api.routers import v1 as v1_routers
from enterprise_agent.application.config.repository import ConfigSnapshotRepository
from enterprise_agent.application.runtime_components import assemble_runtime_components
from enterprise_agent.application.services.agent_service import AgentService
from enterprise_agent.application.services.event_stream_service import EventStreamService
from enterprise_agent.application.services.session_service import SessionService
from enterprise_agent.application.services.task_cancel_service import TaskCancelService
from enterprise_agent.application.services.task_service import TaskService
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.health import DatabaseProbe
from enterprise_agent.infrastructure.health.service import HealthService
from enterprise_agent.infrastructure.lifecycle import (
    ProcessPhase,
    ProcessPhaseTracker,
    ResourceManager,
    ResourceState,
)
from enterprise_agent.infrastructure.logging.setup import configure_logging
from enterprise_agent.infrastructure.redis.health import RedisProbe
from enterprise_agent.infrastructure.redis.pubsub import RedisEventBus
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_database_resource,
    find_redis_resource,
)
from enterprise_agent.runtime.event.repository import EventRepository
from enterprise_agent.runtime.message.manager import MessageManager
from enterprise_agent.runtime.task.repository import TaskRepository

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """构造 FastAPI 应用实例。

    :param settings: 进程配置覆盖；``None`` 时从环境变量读取。
        测试可显式传入配置，避免依赖进程级环境变量（ADR-0020 D10）。
    :return: 配置完毕、尚未启动生命周期的应用实例。
    """
    resolved = settings if settings is not None else Settings()

    # **进程阶段持有者**（规格 §7.1）—— 在 ``create_app()`` 里创建，
    # 初始阶段为 ``INITIALIZING``。应用对象一旦存在，阶段就可见 ——
    # 「还没进入 lifespan」这件事本身就是要被看见的状态（验收 A5）。
    phase_tracker = ProcessPhaseTracker()

    # **健康服务**（规格 §13.5）—— 判定内核在基础设施层，装配在接入层。
    # 这里只注入「阶段提供器 + 缓存 TTL」，**不注入任何具体探测**：
    # 探测实现依赖资源对象，而资源在 lifespan 里才建立。
    #
    # **超时边界分两层**（规格 §6.1 / §6.3，票面 T05 / T06 §5）：
    # 每个探测实现**自带**超时边界 —— 装配时把配置值注入探测实现，
    # 由探测实现用 ``asyncio.timeout()`` 包裹整次探测；
    # 判定内核另有**更宽**的兜底超时（由这里注入的探测超时推算）。
    health_service = HealthService(
        phase_provider=lambda: phase_tracker.phase,
        cache_ttl_seconds=resolved.health_probe_cache_ttl_seconds,
        probe_timeout_seconds=resolved.health_probe_timeout_seconds,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """应用生命周期：启动期准备资源，关闭期释放资源。"""
        configure_logging(resolved)

        # **启动期输出一份脱敏配置摘要** —— 排障时要能看见「实际生效的
        # 配置」，而不是去猜环境变量设了什么。机密项由 ``redacted()``
        # 保证不含明文（``CLAUDE.md`` §4 红线 11 / 14）。
        #
        # **放在 lifespan 而不是组合层** —— 容器部署（``uvicorn ...:app``）
        # 与本地调试（``python -m apps.api.main``）两条路径共用本 lifespan，
        # 放在这里两条路径都覆盖，且每进程只打一次。
        logger.info(
            "进程配置已加载（机密项已脱敏）",
            extra={"config": resolved.redacted()},
        )

        manager = ResourceManager()
        resources = build_resources(ProcessRole.API, resolved)
        for resource in resources:
            manager.add(resource)

        # **先建立、后挂状态**（规格 §7.4）——
        # 启动失败时 start_all 内部已逆序释放已建立资源并抛出原异常，
        # 而 app.state 上**不会**留下半初始化引用
        # （失败路径上赋值发生在 start_all **之后**）。
        try:
            await manager.start_all()
        except Exception:
            # 启动失败 → 阶段 ``FAILED``（规格 §7.1 / §7.4）。
            # 异常继续上抛 —— 进程退出由 uvicorn 负责。
            phase_tracker.mark_failed()
            raise

        # **装配健康服务**（规格 §13.5）—— 探测实现复用**已有资源对象**，
        # 不新建客户端、不新建连接池。装配在资源建立**之后**：
        # 判定内核只对**已建立**的资源发起探测。
        #
        # **超时边界注入到探测实现**（规格 §6.1 / §6.3，票面 T05 / T06 §5）——
        # 探测实现自己用 ``asyncio.timeout()`` 包裹整次探测；
        # 判定内核另有**更宽**的兜底超时（探测实现违反契约时兜住）。
        health_service.bind(
            probes=[
                DatabaseProbe(
                    find_database_resource(resources),
                    timeout_seconds=resolved.health_probe_timeout_seconds,
                ),
                RedisProbe(
                    find_redis_resource(resources),
                    timeout_seconds=resolved.health_probe_timeout_seconds,
                ),
            ],
            resources=resources,
        )

        app.state.resources = manager
        # 数据库资源挂在应用状态上，供后续依赖注入取会话工厂
        # （Phase 1 接入业务路由时使用）。
        app.state.database = find_database_resource(resources)
        # Redis 资源同理（Phase 0.5D-01）—— 供依赖注入取 Redis 客户端。
        app.state.redis = find_redis_resource(resources)

        # —— Agent 运行时装配（Phase 1.0 · ADR-0026 D5）——
        #
        # **构图与编译在启动期**（规格 §7.3）：构图写错是代码缺陷，
        # 应当在启动时暴露，而不是让第一个用户请求吃一发 500。
        # 失败 → 阶段 ``FAILED``（终态）→ 就绪探针不通过 → 编排系统
        # 不把流量打进来。
        #
        # **失败时释放已建立的资源** —— 不留半启动的进程。
        # **会话工厂** —— 令牌身份要回查用户，必须能开数据库会话。
        # 数据库未启用时是 ``None``（令牌身份随之不装配）。
        # **两种 RuntimeError 必须分开**：
        # * 「资源集合里**没有**数据库资源」→ **装配异常**（500）——
        #   `build_resources` 按角色装配，API 角色**一定**带数据库资源；
        #   缺了就是装配代码坏了，静默降级会把真实缺陷藏起来；
        # * 「数据库资源**未启用**」（没配 ``EA_DATABASE_URL``）→ 正常
        #   状态 —— 开发 / 单元测试环境可以不配数据库（规格 §五）。
        #   此时令牌身份**无法装配**（校验令牌要回查用户）。
        session_factory: async_sessionmaker[AsyncSession] | None = None
        db_resource = find_database_resource(resources)
        if db_resource.state is ResourceState.ACTIVE:
            session_factory = db_resource.session_factory

        try:
            agent_runtime = await assemble_agent_runtime(
                resolved, session_factory=session_factory
            )
        except Exception:
            logger.exception("Agent 运行时装配失败，开始释放已建立资源")
            phase_tracker.mark_failed()
            await manager.stop_all()
            raise

        app.state.agent_engine = agent_runtime.engine
        app.state.identity_provider = agent_runtime.identity_provider
        # 登录服务挂在状态上 —— 登录端点据此取用（未启用令牌身份时为 None
        # ⇒ 依赖注入返回 503「登录服务未装配」）。
        app.state.auth_service = agent_runtime.auth_service
        # 模型实现挂在状态上 —— 关闭期要释放它的 HTTP 客户端。
        app.state.chat_model = agent_runtime.chat_model

        # —— 会话服务（Phase 1.2）——
        #
        # **需要数据库**：会话与消息要落库。数据库**未启用**时
        # ``session_factory`` 是 ``None`` ⇒ 会话服务**不装配**
        # （依赖注入返回 503「会话服务未装配」）。
        #
        # **需要身份提供方**：会话必须归属到可信身份。无身份来源时
        # 同样**不装配** —— 装配一个必然失败的对象不如不装配。
        if session_factory is not None and agent_runtime.identity_provider is not None:
            app.state.session_service = SessionService(
                session_factory=session_factory,
                identity_provider=agent_runtime.identity_provider,
                agent_service=AgentService(
                    engine=agent_runtime.engine,
                    identity_provider=agent_runtime.identity_provider,
                ),
            )
        else:
            app.state.session_service = None

        # —— Runtime 组件与 Task 服务（Phase 2.0e · EA-2E0-T04）——
        #
        # **Task 创建端点需要 Runtime 组件**（会话 / Task 编排器）
        # 与**配置快照只读仓储**。
        #
        # **API 进程仍然不连 RabbitMQ** —— Outbox 事件由
        # ``TaskManager.create_task`` 在**同事务**内登记到 ``outbox_event``，
        # 由 **Agent Worker 进程内嵌的投递器**送出（切片 B D15）。
        #
        # **数据库未启用时** ``session_factory`` 是 ``None``
        # ⇒ Runtime 组件与 Task 服务**不装配**（依赖注入返回 503）。
        app.state.runtime_components = None
        app.state.task_service = None
        app.state.event_stream_service = None
        app.state.task_cancel_service = None
        if session_factory is not None:
            runtime_components = assemble_runtime_components(session_factory)
            app.state.runtime_components = runtime_components
            # **需要身份提供方**：Task 必须归属到可信身份。
            # 无身份来源时同样**不装配** —— 装配一个必然失败的对象不如不装配。
            if agent_runtime.identity_provider is not None:
                app.state.task_service = TaskService(
                    session_factory=session_factory,
                    identity_provider=agent_runtime.identity_provider,
                    tasks=runtime_components.task_manager,
                    messages=MessageManager(),
                    sessions=runtime_components.session_manager,
                    configs=ConfigSnapshotRepository(),
                )

                # —— **SSE 事件流服务**（Phase 2.0c · 切片 C · ADR-0042 D9）——
                #
                # **Redis 是可选的** —— 未配置 ``EA_REDIS_URL`` 时
                # 事件总线不存在，事件流退化为「按保活间隔轮询 PG」：
                # **失去实时性，但不失正确性**（ADR-0042 D8）。
                redis_resource = find_redis_resource(resources)
                event_bus = (
                    RedisEventBus(redis_resource.client)
                    if redis_resource.state is ResourceState.ACTIVE
                    else None
                )
                app.state.event_stream_service = EventStreamService(
                    session_factory=session_factory,
                    identity_provider=agent_runtime.identity_provider,
                    sessions=runtime_components.session_manager,
                    tasks=TaskRepository(),
                    events=EventRepository(),
                    bus=event_bus,
                    keepalive_seconds=float(resolved.sse_keepalive_seconds),
                )
                # —— **Task 取消服务**（Phase 2.0c · 切片 C · ADR-0042 D10）——
                app.state.task_cancel_service = TaskCancelService(
                    session_factory=session_factory,
                    identity_provider=agent_runtime.identity_provider,
                    sessions=runtime_components.session_manager,
                    tasks=runtime_components.task_manager,
                    task_repository=TaskRepository(),
                    notifier=event_bus,
                )

        phase_tracker.advance(ProcessPhase.SERVING)

        try:
            yield
        finally:
            # **关闭期**（规格 §7.1）：先摘流量，再释放资源。
            phase_tracker.advance(ProcessPhase.DRAINING)
            # **释放模型 HTTP 客户端**（规格 §12.3）—— 放在 ``DRAINING``
            # 之后：先停接新请求，再释放连接。
            #
            # **释放失败不外抛** —— 关闭阶段的异常不应阻止进程退出，
            # 也不应阻止其余资源被释放（与 ``stop_all`` 的既有语义一致）。
            try:
                await agent_runtime.chat_model.aclose()
            except Exception:
                logger.exception("模型客户端释放失败（已忽略）")
            # 资源释放后**不再执行任何探测** —— 由**阶段判定短路**保证
            # （规格 §13.5），不对已释放的连接池发起探测。
            await manager.stop_all()
            # 关闭后**清空**状态上的资源引用 —— 避免「释放之后仍然取得到
            # 一个半开客户端」（规格 §5.3）。
            #
            # **编排器登记保留**（``app.state.resources``）：依赖注入据此
            # 区分「资源已释放」（503，规格 §6.3）与「应用未装配资源」
            # （500，装配异常）—— 两者都是拒绝，但诊断含义完全不同。
            app.state.database = None
            app.state.redis = None
            app.state.agent_engine = None
            app.state.identity_provider = None
            app.state.auth_service = None
            app.state.chat_model = None
            app.state.session_service = None
            app.state.runtime_components = None
            app.state.task_service = None
            app.state.event_stream_service = None
            app.state.task_cancel_service = None
            phase_tracker.advance(ProcessPhase.STOPPED)

    docs_enabled = resolved.openapi_docs_enabled
    app = FastAPI(
        title=resolved.app_name,
        version=resolved.app_version,
        description="Enterprise Agent V2.0 —— 企业内部员工及外部企业客户的统一智能助手接入层。",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    # 进程配置挂在应用状态上，供依赖注入与路由读取。
    app.state.settings = resolved
    # 阶段持有者与健康服务挂在应用状态上 —— **在 lifespan 之前**就挂，
    # 这样「应用已创建但尚未进入 lifespan」这一状态可被探针如实表达
    # （阶段 ``INITIALIZING`` → 就绪 503，验收 A5）。
    app.state.phase_tracker = phase_tracker
    app.state.health_service = health_service

    # 中间件顺序：starlette 的 add_middleware 是后进先出（越晚添加越外层）。
    # 目标顺序（外 → 内）：RequestContext → AccessLog → CORS → 错误边界 → 路由。
    #
    # 错误边界必须**最先**添加（因此位于 CORS 内侧）：它自己产出 500 错误信封，
    # 响应向外回传时才会被 CORS 与 RequestContext 补上 CORS 头与 X-Request-ID
    # （若交给 FastAPI 的 Exception 处理器，响应在最外层产出，会丢掉这两个头）。
    app.add_middleware(UnhandledExceptionMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved.cors_origins),
        allow_credentials=resolved.cors_allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[resolved.request_id_header],
    )
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(RequestContextMiddleware, settings=resolved)

    register_exception_handlers(app)

    # 探针不在版本前缀之下；业务 API 统一挂在版本前缀之下（ADR-0020 D1）。
    app.include_router(health_routers.router, prefix=resolved.health_prefix)
    app.include_router(health_routers.alias_router)
    app.include_router(v1_routers.router, prefix=resolved.api_prefix)

    return app


__all__ = ["create_app"]
