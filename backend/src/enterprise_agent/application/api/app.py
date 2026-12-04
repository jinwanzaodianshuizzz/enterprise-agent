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
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.lifecycle import ResourceManager
from enterprise_agent.infrastructure.logging.setup import configure_logging
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_database_resource,
    find_redis_resource,
)

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """构造 FastAPI 应用实例。

    :param settings: 进程配置覆盖；``None`` 时从环境变量读取。
        测试可显式传入配置，避免依赖进程级环境变量（ADR-0020 D10）。
    :return: 配置完毕、尚未启动生命周期的应用实例。
    """
    resolved = settings if settings is not None else Settings()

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
        await manager.start_all()
        app.state.resources = manager
        # 数据库资源挂在应用状态上，供后续依赖注入取会话工厂
        # （Phase 1 接入业务路由时使用）。
        app.state.database = find_database_resource(resources)
        # Redis 资源同理（Phase 0.5D-01）—— 供依赖注入取 Redis 客户端。
        app.state.redis = find_redis_resource(resources)

        try:
            yield
        finally:
            await manager.stop_all()
            # 关闭后**清空**状态上的资源引用 —— 避免「释放之后仍然取得到
            # 一个半开客户端」（规格 §5.3）。
            #
            # **编排器登记保留**（``app.state.resources``）：依赖注入据此
            # 区分「资源已释放」（503，规格 §6.3）与「应用未装配资源」
            # （500，装配异常）—— 两者都是拒绝，但诊断含义完全不同。
            app.state.database = None
            app.state.redis = None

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
