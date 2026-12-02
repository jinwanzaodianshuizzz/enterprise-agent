"""FastAPI 依赖注入（本阶段最小集）。

只放**跨路由复用**的依赖。路由专属依赖直接写在路由函数签名里，
不为了「看起来完备」而逐个包装。

**边界**：依赖只负责「取到值」，不做鉴权判定 ——
鉴权属 Phase 1，且可信身份必须由服务端注入，不信任前端自报
（``CLAUDE.md`` §4 红线 6）。
"""

from __future__ import annotations

from fastapi import Request

from enterprise_agent.infrastructure.config.settings import Settings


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


__all__ = ["get_request_id", "get_settings"]
