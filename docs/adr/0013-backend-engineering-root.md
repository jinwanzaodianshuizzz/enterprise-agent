# ADR-0013：后端工程下沉 `backend/` 层

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：[ADR-0001](0001-baseline-claude-conflicts.md) 条目 12
- **裁决人**：项目负责人

## 问题

正式架构基线 §十八 把 `src/`、`apps/`、`tests/` 三者直接置于仓库根级（第 1750–1755、1757–1758、1823–1827 行）。

Phase 0.2 采用方案 A，把三者统一下沉至 `backend/` 之下，形成 Monorepo 顶层结构：

- `backend/src/enterprise_agent/`（替代基线根级 `src/enterprise_agent/`）
- `backend/apps/`（替代基线根级 `apps/`）
- `backend/tests/`（替代基线根级 `tests/`）

## 决策

**追认该偏离，并修改正式架构基线 §十八 的目录树以反映 `backend/` 层。**

偏离性质为增量，**不改变**：

- 导入路径 —— 仍为 `enterprise_agent.*`
- 模块归属 —— 六大分层不变
- 分层依赖方向 —— 五层架构依赖方向不变
- 基线第 244 行要求的 `runtime/ports/` 相对结构 —— 仅整体下移一层

理由：仓库同时承载后端工程、前端工程、部署配置与文档资产，Python 打包边界应显式化。基线 §十八 章节标题本身为"推荐项目目录结构"，属推荐性质。

## 落地动作

- 正式架构基线 §十八 目录树更新为 `backend/` 层结构。
- `CLAUDE.md` §7 目录树同步更新。

## 影响

- 根级同时存在 `backend/`、`frontend/`、`deploy/`、`scripts/`、`docs/`，Monorepo 结构显式。
- 后端 Python 工程拥有独立的 `backend/pyproject.toml`，打包范围不外溢。
