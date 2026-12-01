"""Integration Layer —— 屏蔽外部协议和 SDK 差异。

职责：为上层提供与供应商无关的访问能力，禁止在业务 Node 中直接创建不同供应商的
SDK 客户端。

包含模块：LLM、Embedding、REST、MCP、Milvus、Storage、Credential。

统一契约：REST / MCP / 内置工具一律返回 ``ToolResult`` / ``ToolError``，不得各工具
自定错误格式。凭据解析由 Credential Resolver 负责，明文不落盘到 Prompt、
Checkpoint、AgentEvent 与 Trace。
"""
