# ADR-0004：审批待办 UI 的阶段归属

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：[ADR-0001](0001-baseline-claude-conflicts.md) 条目 3
- **裁决人**：项目负责人

## 问题

`CLAUDE.md` §5.5 与 §10 规定：Phase 1 不开发审批 UI、**Phase 4 实现最小审批待办页面**、Phase 6 整合到管理后台。

正式架构基线 Phase 4（第 1934–1957 行）的开发内容与验收项全部为后端能力（Tool Definition / Registry / Executor / REST Adapter / MCP Adapter / Credential Resolver / Tool Permission / Tool Audit / Approval Manager / Tool Worker Pool），**无任何 UI 交付**；审批管理界面归 Phase 6（第 1995 行首次引入 Vue 3 管理端，第 2002 行列出审批管理）。

## 决策

保留 `CLAUDE.md` 口径 —— **Phase 4 交付最小审批待办页面，Phase 6 整合进管理后台**。

理由：审批能力在 Phase 4 才完整就绪（Approval Manager + LangGraph interrupt / resume 恢复机制）。待办页面是该能力的直接操作界面，与能力就绪时点一致；提前到 Phase 1/2 只能做成空壳。基线 Phase 6 的"审批管理"表述指管理后台中的审批模块，与 Phase 4 的最小待办页不冲突。

最小待办页面的范围：待办列表、审批/拒绝操作、参数查看。不含策略配置——策略配置归 Phase 6。

## 落地动作

- 正式架构基线 Phase 4 段落补写"最小审批待办页面"开发条目。
- `CLAUDE.md` §5.5 无需修改。

## 影响

- Phase 4 交付物从纯后端扩展为后端 + 最小待办页面。
- Phase 1 仍不开发审批 UI —— 与基线不冲突，基线本就无 UI 条目。
