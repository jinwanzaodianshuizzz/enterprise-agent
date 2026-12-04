"""健康探针路由。

分级语义（Phase 0.4A 结论）：

* **liveness（``/health/live``）** —— 只判断「进程是否正常」。
  **不挂任何依赖注入**：数据库故障时 liveness 仍须成功，
  否则编排系统会误判为「进程死了」而反复重启一个其实能服务的进程。
* **readiness（``/health/ready``）** —— 判断「是否可以接流量」。
  判定依据是**配置可用**且**已启用资源均处于已启用状态**；
  判定**零远端 IO** —— 只看内存态资源状态，不做连通性检查
  （Phase 0.6-01 · EA-0601-T05 · Issue #67）。
  **「未启用」（``DISABLED``）被豁免只对可选依赖成立** —— 本阶段唯一可选依赖是
  Redis（基线 §13.4：Redis 不是事实来源，生产环境不强制配置）。
  **必需依赖（PostgreSQL）未启用由启动期的配置校验兑现**
  （``Settings`` 构造时校验 ``EA_DATABASE_URL``，生产环境缺配置直接拒绝启动），
  不由探针兜底 —— 探针不承担「判定某依赖是否必需」的职责。

**不暴露敏感信息**：响应只含状态与依赖名称，不含连接串、口令、Token。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response, status

from enterprise_agent.application.api.deps import get_settings
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.lifecycle import ManagedResource, ResourceState

router = APIRouter(tags=["health"])

#: **弃用别名**：``/healthz`` / ``/readyz``。
#:
#: 规范路径是 ``/health/live`` / ``/health/ready``（ADR-0021 D1 修订 ADR-0020 D1）；
#: 这两个别名仅为兼容可能已存在的编排配置而保留，不出现在 OpenAPI 文档中。
#: 新增编排配置一律使用规范路径。
alias_router = APIRouter(tags=["health"], include_in_schema=False)


def _collect_resources(request: Request) -> tuple[ManagedResource, ...]:
    """取出当前应用实例登记的全部资源。

    **编排器登记在应用关闭后仍然保留**（规格 §5.3）—— 正因如此，
    关闭后的就绪判定仍能看出「资源曾建立、现已释放」。

    应用**从未进入 lifespan**（例如单元测试直接构造应用）时，
    状态上没有任何资源 —— 返回空元组，判定退化为「只看配置」。
    """
    manager = getattr(request.app.state, "resources", None)
    if manager is None:
        return ()
    return tuple(manager.resources)


def _build_dependency_checks(
    settings: Settings | None,
    resources: tuple[ManagedResource, ...],
) -> list[dict[str, str]]:
    """返回必需依赖的检查结果。

    **判定依据**：配置可用**且**已启用资源均处于「已启用」状态。

    * **「未启用」**（``DISABLED``）—— 部署形态未配置该资源，
      **不算不就绪**：**可选**依赖不是就绪的硬条件。
      必需依赖的「未启用」由启动期的配置校验挡住，不会走到探针这里。
    * **「已启用」**（``ACTIVE``）—— 正常，不出现在失败项里。
    * **「已释放」**（``RELEASED``）—— 资源曾建立却已被释放，
      进程**已经不能提供**依赖该资源的能力 → 报告不就绪。

    **零远端 IO**：只看内存态资源状态，绝不发起连接或执行命令
    （规格 §6.2）—— 否则每次健康检查都会把外部依赖的延迟
    引入进来（ADR-0024 D7 的立场未被推翻：连通性**不**纳入判定）。

    **响应形状不变**：仍是「名称 + 状态」的检查项列表；
    只有**失败**的资源会额外出现在其中。
    """
    checks = [
        {
            "name": "configuration",
            "status": "ok" if settings is not None else "failed",
        }
    ]
    for resource in resources:
        if resource.state is not ResourceState.RELEASED:
            continue
        checks.append({"name": resource.name, "status": "failed"})
    return checks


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

    判定依据**配置可用**且**已启用资源均处于已启用状态**；
    判定**零远端 IO**（只看内存态资源状态）。
    """
    settings = get_settings(request)
    checks = _build_dependency_checks(settings, _collect_resources(request))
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
