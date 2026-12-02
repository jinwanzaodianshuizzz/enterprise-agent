"""Application Layer 的 HTTP 接入实现。

职责：所有外部请求的接入点 —— 路由注册、请求校验、鉴权编排、响应转换、
统一错误信封、请求上下文与访问日志。

**边界**：API 层只做校验、鉴权、编排调用与响应转换，
不直接编写 Agent 业务逻辑（``CLAUDE.md`` §6.1）。
"""

from enterprise_agent.application.api.app import create_app

__all__ = ["create_app"]
