"""业务 API v1 路由（挂载点）。

本阶段只有**版本前缀生效性**的一条信息路由 —— 用于验证版本前缀与路由注册机制
是否正确。真正的业务路由（会话 / 任务 / SSE / 审批等）属 Phase 1 及之后阶段，
不在此提前铺设。

**边界**：路由只做校验、鉴权、编排调用与响应转换，
不在 API 层编写 Agent 业务逻辑（``CLAUDE.md`` §6.1）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from enterprise_agent.application.api.deps import get_settings

router = APIRouter(tags=["v1"])


@router.get("", summary="API 版本信息")
async def version_info(request: Request) -> dict[str, Any]:
    """返回 API 版本与应用标识。

    不含任何敏感信息。
    """
    settings = get_settings(request)
    return {
        "api_version": "v1",
        "app": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment.value,
    }


__all__ = ["router"]
