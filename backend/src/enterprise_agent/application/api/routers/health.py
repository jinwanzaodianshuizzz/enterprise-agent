"""健康探针路由。

三层健康模型（规格 §4.2）：

* **liveness（``/health/live``）** —— 只回答「进程是否还活着、还能不能
  正常响应 HTTP」。**恒定 200**、**零外部 IO**、**零依赖注入**。
  外部依赖故障**永远**不会让 liveness 变红 —— 编排系统据此重启进程，
  而一个只是数据库挂了的进程重启并不能解决问题，只会造成重启风暴。
* **readiness（``/health/ready``）** —— 回答「现在能不能接业务流量」。
  判定由基础设施层的 :class:`HealthService` 承担（**一个接缝**，
  规格 §10.1）；本模块**只做「服务结果 → HTTP JSON」的映射**，
  **不写判定逻辑**。
* **依赖探测** —— 不是第四个端点，结果随 readiness 响应分区返回。

**分区纪律**（规格 §8.3，ADR-0025 修订 ADR-0024 D7）：

* ``checks`` —— **只放影响判定的项**，每一项都参与 200 / 503 判定；
* ``optional`` —— **只放不影响判定的项**（可选依赖），与 ``checks``
  **物理隔离** —— 结构上杜绝「以为它在起作用」的误读。

**不暴露敏感信息**（规格 §8.4，硬约束）：响应只由**受控枚举与固定结构**
拼装 —— 失败原因一律取自归一化原因枚举，``latency_ms`` 是唯一来自
运行期的数值。**没有任何一处把异常对象 ``str()`` 之后放进响应**。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response, status

from enterprise_agent.application.api.deps import (
    get_current_phase,
    get_health_service,
    get_settings,
)
from enterprise_agent.infrastructure.health.contracts import ProbeStatus
from enterprise_agent.infrastructure.health.service import CheckItem, CheckKind

router = APIRouter(tags=["health"])

#: **弃用别名**：``/healthz`` / ``/readyz``。
#:
#: 规范路径是 ``/health/live`` / ``/health/ready``（ADR-0021 D1 修订 ADR-0020 D1）；
#: 这两个别名仅为兼容可能已存在的编排配置而保留，不出现在 OpenAPI 文档中。
#: 新增编排配置一律使用规范路径。
alias_router = APIRouter(tags=["health"], include_in_schema=False)


def _item_to_dict(item: CheckItem) -> dict[str, Any]:
    """把一个检查项映射成响应字典。

    **形状**（规格 §8.2 的示例）：

    * ``configuration`` 项 —— 只有 ``name`` / ``status``
      （它不是探测结果，没有探测耗时）；
    * 探测项 —— ``name`` / ``status`` / ``critical`` / ``latency_ms``，
      失败时附 ``reason``。

    **失败原因只取归一化枚举** —— 异常原文绝不进响应。
    """
    payload: dict[str, Any] = {"name": item.name, "status": item.status.value}
    if item.kind is CheckKind.CONFIGURATION:
        return payload
    payload["critical"] = item.critical
    payload["latency_ms"] = item.latency_ms
    if item.status is ProbeStatus.FAILED and item.reason is not None:
        payload["reason"] = item.reason.value
    return payload


@router.get("/live", summary="存活探针")
async def liveness(request: Request) -> dict[str, Any]:
    """存活探针 —— 只回答「进程是否正常」。

    刻意不注入配置、不访问任何外部依赖：liveness 必须恒定成功，
    除非进程本身已经无法处理请求。

    响应额外携带 ``phase``（规格 §4.3）—— 排障时能一眼区分
    「刚起来还没连上库」与「正在优雅停机」。
    """
    return {
        "status": "alive",
        "app": request.app.title,
        "version": request.app.version,
        "phase": get_current_phase(request).value,
    }


@router.get("/ready", summary="就绪探针")
async def readiness(request: Request, response: Response) -> dict[str, Any]:
    """就绪探针 —— 回答「是否可以接流量」。

    判定由 :class:`HealthService` 完成（阶段 + 关键依赖探测 + 关键资源状态，
    规格 §5.1）；本函数只负责把结果映射成 HTTP 响应。
    """
    settings = get_settings(request)
    report = await get_health_service(request).evaluate()
    if not report.ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ready" if report.ready else "not_ready",
        "environment": settings.environment.value,
        "phase": report.phase.value,
        "checks": [_item_to_dict(item) for item in report.checks],
        "optional": [_item_to_dict(item) for item in report.optional],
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
