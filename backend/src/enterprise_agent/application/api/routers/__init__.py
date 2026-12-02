"""API 路由聚合。

本目录只放**路由**（HTTP 端点定义）；请求校验、鉴权、编排调用在路由内完成，
业务逻辑在 ``application/services/``（Phase 1 建立）。
"""

from enterprise_agent.application.api.routers import health, v1

__all__ = ["health", "v1"]
