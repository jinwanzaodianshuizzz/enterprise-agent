"""API 入口 —— Application Layer 的 HTTP 接入进程。

对外提供 FastAPI 应用：Web 前端、Python SDK 与外部业务系统的统一接入点，负责
认证、租户上下文、SSE 流式事件网关与 Admin API。

API 层只做校验、鉴权、编排调用与响应转换，不直接编写 Agent 业务逻辑。
"""
