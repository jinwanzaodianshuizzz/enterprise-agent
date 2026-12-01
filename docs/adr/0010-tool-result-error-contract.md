# ADR-0010：ToolResult / ToolError 契约与九类错误分类

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：[ADR-0001](0001-baseline-claude-conflicts.md) 条目 9
- **裁决人**：项目负责人

## 问题

`CLAUDE.md` §5.6（第 173–189 行）定义了：

- `ToolResult` 至少包含 `success`、`data`、`error`、`metadata`
- `ToolError` 至少包含 `code`、`category`、`message`、`retryable`、`details`
- 九类统一错误分类：`VALIDATION_ERROR` / `AUTHENTICATION_ERROR` / `PERMISSION_DENIED` / `APPROVAL_REQUIRED` / `RESOURCE_NOT_FOUND` / `RATE_LIMITED` / `TIMEOUT` / `UPSTREAM_ERROR` / `INTERNAL_ERROR`

且 `CLAUDE.md` §4 第 16 条把"Tool 错误契约统一"提升为**架构红线**。

正式架构基线对工具结果与错误码只有笼统要求（§5.3 第 690 行"结果标准化"、§15.3 第 1608 行"错误码标准化"），无字段定义、无枚举。经全文检索确认基线中 `ToolResult`、`ToolError`、`VALIDATION_ERROR` 零命中。

问题实质：**一条红线在正式基线中找不到出处**，将来以基线为唯一依据校验时该红线悬空。

## 决策

以 `CLAUDE.md` 为准，**回写正式架构基线**，使该红线有基线出处。

回写内容包含：`ToolResult` 与 `ToolError` 的字段契约、九类错误分类枚举、以及三条约束 —— 区分面向 Agent 的安全错误信息与内部诊断信息；不得将密钥、敏感请求头和内部堆栈直接返回给 LLM；重试策略必须考虑工具的幂等性。

## 落地动作

- 正式架构基线 §五 增补 ToolResult / ToolError 契约小节（放在 §5.6 工具安全与幂等之前或之后），或新增 §5.7 错误契约小节并顺延后续小节编号。
- `CLAUDE.md` §5.6 无需修改。

## 影响

- 架构红线与基线一致，红线可追溯。
- REST / MCP / 内置工具三类实现有统一契约可依。
