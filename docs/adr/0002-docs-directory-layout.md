# ADR-0002：`docs/` 子目录布局与命名

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：[ADR-0001](0001-baseline-claude-conflicts.md) 条目 1
- **裁决人**：项目负责人

## 问题

正式架构基线 §十八 规定的 `docs/` 子目录为 `architecture/`、`database/`、`api/`、`development/`、`decisions/`；`CLAUDE.md` §5.8 与 §7 规定为 `architecture/`、`adr/`、`development/`，并在 §7 额外列出 `agents/`。

差异有三处：架构决策记录目录名 `decisions`（基线）vs `adr`（CLAUDE.md）；基线有 `database/`、`api/` 而 CLAUDE.md 无；CLAUDE.md 多 `agents/`。

基线 §十八 章节标题为"**推荐**项目目录结构"，属推荐性质，可由负责人收敛。

## 决策

以 `CLAUDE.md` 为准，目录布局定为：

| 目录 | 职责 | 相对基线 |
|---|---|---|
| `docs/architecture` | 整体架构及模块设计 | 不变 |
| `docs/adr` | 架构决策记录 | **更名**（基线为 `decisions`） |
| `docs/development` | 开发计划和验收标准 | 不变 |
| `docs/database` | 数据库设计文档 | **补建** |
| `docs/api` | 对外 API 契约文档 | **补建** |
| `docs/agents` | Skills 工作流配置 | **保留**（CLAUDE.md 新增） |

命名依据：`CLAUDE.md` §5.8 与 `docs/agents/domain.md` 两处一致指向 `adr/`，基线的 `decisions/` 为孤例。

## 落地动作

- 正式架构基线第 1834–1839 行的目录树同步更新为上述六项，并将 `decisions/` 改为 `adr/`。
- `CLAUDE.md` §5.8 的文档分工表补入 `docs/database`、`docs/api`、`docs/agents` 三行。
- `docs/database/`、`docs/api/` 目录在有实际内容时创建（与 `docs/development/` 一致采用惰性创建）。

## 影响

- 命名分歧消除，基线与 `CLAUDE.md` 在文档布局上收敛为同一套。
- `docs/database`、`docs/api` 两个目录当前尚未创建，不创建占位文件；出现首篇文档时再建。
