# ADR-0014：`docs/adr/` 目录命名

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：[ADR-0001](0001-baseline-claude-conflicts.md) 条目 13
- **裁决人**：项目负责人

## 问题

本仓库采用 `docs/adr/`（架构决策记录目录），正式架构基线 §十八 采用 `docs/decisions/`。

与 ADR-0002（`docs/` 子目录布局）属同一主题的两面，此处单列以便独立裁决命名。

## 决策

采用 **`docs/adr/`**，修改正式架构基线第 1838 行为 `adr/`。

命名依据：`CLAUDE.md` §5.8 与 `docs/agents/domain.md` 两处一致指向 `adr/`；Matt Pocock Skills 约定使用 `docs/adr/`；基线的 `decisions/` 为孤例。

## 落地动作

- 正式架构基线第 1834–1839 行的 `docs/` 子目录树中，`decisions/` 改为 `adr/`（与 ADR-0002 的修订同批执行）。
- `CLAUDE.md` §5.8 与 §7 无需修改。

## 影响

- 命名分歧消除。
- 与 `docs/adr/README.md` 中记录的编号约定（决策型 ADR 自 0002 起）一致。
