"""健康探针路由。

分级语义（Phase 0.4A 结论）：

* **liveness（``/health/live``）** —— 只判断「进程是否正常」。
  **不挂任何依赖注入**：数据库故障时 liveness 仍须成功，
  否则编排系统会误判为「进程死了」而反复重启一个其实能服务的进程。
* **readiness（``/health/ready``）** —— 判断「是否可以接流量」。
  只依据**已确认的必需依赖**；可选基础设施不作为就绪的硬条件。

**不暴露敏感信息**：响应只含状态与依赖名称，不含连接串、口令、Token。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response, status

from enterprise_agent.application.api.deps import get_settings
from enterprise_agent.infrastructure.config.settings import Settings

router = APIRouter(tags=["health"])

#: **弃用别名**：``/healthz`` / ``/readyz``。
#:
#: 规范路径是 ``/health/live`` / ``/health/ready``（ADR-0021 D1 修订 ADR-0020 D1）；
#: 这两个别名仅为兼容可能已存在的编排配置而保留，不出现在 OpenAPI 文档中。
#: 新增编排配置一律使用规范路径。
alias_router = APIRouter(tags=["health"], include_in_schema=False)


def _build_dependency_checks(settings: Settings | None) -> list[dict[str, str]]:
    """返回必需依赖的检查结果。

    当前阶段的必需依赖**只有配置本身** —— 外部服务一律按需连接，
    不作为启动硬依赖（Phase 0.4A 结论）。
    """
    return [
        {
            "name": "configuration",
            "status": "ok" if settings is not None else "failed",
        }
    ]


@router.get("/live", summary="存活探针")
async def liveness(request: Request) -> dict[str, Any]:
    """存活探针 —— 只回答「进程是否正常」。

    刻意不注入配置、不访问任何外部依赖：liveness 必须恒定成功，
    除非进程本身已经无法处理请求。
    """
    return {
        "status": "alive",
        "app": request.app.title,
        "version": request.app.version,
    }


@router.get("/ready", summary="就绪探针")
async def readiness(request: Request, response: Response) -> dict[str, Any]:
    """就绪探针 —— 回答「是否可以接流量」。

    仅检查**必需依赖**；可选基础设施不参与判定。
    """
    settings = get_settings(request)
    checks = _build_dependency_checks(settings)
    ready = all(item["status"] == "ok" for item in checks)
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ready" if ready else "not_ready",
        "environment": settings.environment.value,
        "checks": checks,
    }


# —— 兼容别名（ADR-0020 D1）——


@alias_router.get("/healthz", summary="存活探针（兼容别名）")
async def liveness_alias(request: Request) -> dict[str, Any]:
    """``/healthz`` 是 ``/health/live`` 的别名。"""
    return await liveness(request)


@alias_router.get("/readyz", summary="就绪探针（兼容别名）")
async def readiness_alias(request: Request, response: Response) -> dict[str, Any]:
    """``/readyz`` 是 ``/health/ready`` 的别名。"""
    return await readiness(request, response)


__all__ = ["alias_router", "router"]
