"""Agent Harness Layer —— 智能执行层。

职责：LangGraph Executor 图执行、上下文构建与压缩、模型调用与路由、工具发现与
执行、知识检索、审批控制、Middleware 横切治理。

边界：**不负责** HTTP 接入、登录认证、Session 持久化、Task 调度、Worker 生命周期、
RabbitMQ 消费管理。

包含模块：Agent Engine、LangGraph Executor、Context、Middleware、Tool Registry
与 Tool Executor、Knowledge、Approval。

依赖约束：本层只依赖 ``runtime.ports`` 暴露的窄接口，不依赖 Runtime 内部实现；
Runtime 内部模块之间、Runtime 与 Harness 之间的直接跨层 import 均不允许。
"""
