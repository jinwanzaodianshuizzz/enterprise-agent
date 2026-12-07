"""业务 API v1 路由（挂载点）。

本阶段有两条路由：

* ``GET  {prefix}`` —— **版本前缀生效性**的信息路由；
* ``POST {prefix}/agent/execute`` —— **Agent 核心执行运行时**的同步执行端点
  （Phase 1.0）；
* ``POST {prefix}/auth/login`` —— **本地登录并签发令牌**（Phase 1.1）；
* ``POST {prefix}/sessions`` 等 —— **会话与消息**（Phase 1.2）；
* ``POST {prefix}/sessions/{session_id}/tasks`` —— **创建任务**（Phase 2.0e）；
* ``GET  {prefix}/sessions/{session_id}/tasks/{task_id}/events`` —— **SSE 事件流**
  （Phase 2.0c 切片 C）；
* ``POST {prefix}/sessions/{session_id}/tasks/{task_id}/cancel`` —— **取消任务**
  （Phase 2.0c 切片 C）。

**边界**：路由只做校验、鉴权、编排调用与响应转换，
不在 API 层编写 Agent 业务逻辑（``CLAUDE.md`` §6.1）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from enterprise_agent.application.api.deps import get_settings
from enterprise_agent.application.api.routers.v1 import agent as agent_routers
from enterprise_agent.application.api.routers.v1 import auth as auth_routers
from enterprise_agent.application.api.routers.v1 import events as event_routers
from enterprise_agent.application.api.routers.v1 import sessions as session_routers
from enterprise_agent.application.api.routers.v1 import tasks as task_routers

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


#: Agent 执行端点 —— 挂在同一版本前缀之下。
router.include_router(agent_routers.router)

#: 登录端点 —— 与 Agent 端点同一版本前缀（Phase 1.1）。
router.include_router(auth_routers.router)

#: 会话与消息端点 —— 同一版本前缀（Phase 1.2）。
router.include_router(session_routers.router)

#: Task 创建与取消端点 —— 同一版本前缀（Phase 2.0e / 2.0c）。
router.include_router(task_routers.router)

#: SSE 事件流端点 —— 同一版本前缀（Phase 2.0c · 切片 C）。
router.include_router(event_routers.router)


__all__ = ["router"]
