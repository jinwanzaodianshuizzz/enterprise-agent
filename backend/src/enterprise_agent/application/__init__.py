"""Application Layer —— 所有外部请求接入。

职责：Web 前端、Python SDK、外部业务系统统一经 Application Service 访问核心能力。

边界：不允许不同入口重复实现 Session、Task、权限规则；不允许在 API 层直接编写
Agent 业务逻辑（API 层只做校验、鉴权、编排调用与响应转换）。

包含模块：API Gateway、Authentication、Tenant Context、SSE Gateway、Admin API。
"""
