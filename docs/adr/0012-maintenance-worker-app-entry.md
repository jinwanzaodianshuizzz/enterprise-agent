# ADR-0012：补入 `maintenance_worker` 应用入口

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：[ADR-0001](0001-baseline-claude-conflicts.md) 条目 11
- **裁决人**：项目负责人

## 问题

正式架构基线 §9.3 定义了四类 Worker Pool，其中 Maintenance Worker Pool 负责任务恢复、超时检测、数据清理（第 971 行），架构图中有独立的 `maintenance.queue` 与 Maintenance Worker 节点（第 990 行）。

但 §十八 推荐目录树的 `apps/` 清单（第 1750–1755 行）只有 api、agent_worker、tool_worker、rag_worker、scheduler，**无对应入口目录**；`CLAUDE.md` §7 同样未列。

缺失导致该 Pool 在工程上无处落地 —— 恢复与超时检测要么无处运行，要么被塞进 scheduler 造成职责混淆。

## 决策

在基线 §十八 的 `apps/` 清单中补入 **`maintenance_worker`**，`CLAUDE.md` §7 同步补入。

## 落地动作

- 正式架构基线第 1750–1755 行的 `apps/` 子目录树补入 `maintenance_worker`。
- `CLAUDE.md` §7 目录树的 `apps/` 行补入 `maintenance_worker`。
- Phase 0.2A **未创建**该目录（基线明确前不自行发明目录名）。目录创建推迟到 Phase 2（Runtime 与异步执行）。

## 影响

- Runtime 的恢复与超时检测有独立的落地位置。
- 与 `CLAUDE.md` §7 "skills/ 与 memory/ 第一阶段只定义接口" 的分期策略一致 —— 该入口属于 Phase 2 而非 Phase 1。
