# ADR-0011：目录树补入 `runtime/ports/`

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：[ADR-0001](0001-baseline-claude-conflicts.md) 条目 10
- **裁决人**：项目负责人

## 问题

正式架构基线存在内部不一致：

- 第 244 行正文明确要求"窄接口统一定义在 `src/enterprise_agent/runtime/ports/`"
- 第 1782–1791 行 §十八 推荐目录树的 `runtime/` 子树列出 session、task、run、worker、scheduler、lease、recovery、checkpoint、event，**未列出 `ports/`**

同一份文档内正文要求与目录树不一致。

`CLAUDE.md` §7 目录树已将 `ports` 列入 `runtime/`，方向正确。

## 决策

以正文为准 —— **在基线 §十八 的 `runtime/` 子树中补入 `ports/`**。

该目录是架构约束的直接体现（"Runtime Ports 是 Harness 与 Runtime 之间的唯一依赖通道"），在目录树中缺失会让实现者误以为 Runtime 内部实现可被 Harness 直接依赖。

## 落地动作

- 正式架构基线第 1782–1791 行的 `runtime/` 子树补入 `ports/`。
- `CLAUDE.md` §7 无需修改。

## 影响

- 基线内部一致性恢复。
- 与 ADR-0012（`maintenance_worker` 入口）同属基线目录树的补全，建议在同一批次修订。
