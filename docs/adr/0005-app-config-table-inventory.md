# ADR-0005：补全 `app` 配置表清单

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：[ADR-0001](0001-baseline-claude-conflicts.md) 条目 4
- **裁决人**：项目负责人

## 问题

`CLAUDE.md` §5.4（第 150 行）措辞为穷举（"采用以下表"），列出 6 张表：

`app.agent_config`、`app.config_revision`、`app.config_snapshot`、`app.model_config`、`app.prompt_template`、`app.tool_definition`

正式架构基线 §13.3（第 1415–1428 行）的 `app` Schema 实际有 **12 张表**，另有 6 张未被收录：`app.model_provider`、`app.tool_revision`、`app.tool_permission`、`app.skill_definition`、`app.knowledge_base`、`app.knowledge_permission`。

该清单被 `CLAUDE.md` §4 第 16 条提升为架构红线（"配置以 PostgreSQL 为事实来源"），清单不完整会直接收窄实现范围。

## 决策

以正式架构基线为准 —— **将 `CLAUDE.md` §5.4 的表清单补全为 12 张**，并标注其与基线 §13.3 的对应关系。

基线的表清单正确且完整，无需修改。CLAUDE.md 是实现侧的依据，必须与基线一致。

## 落地动作

- `CLAUDE.md` §5.4 第 150 行替换为基线 §13.3 的完整 12 张表清单，并注明"与基线 §13.3 一致"。

## 影响

- 实现范围扩大至基线定义的完整配置表集合。
- `app.skill_definition` 在基线中标注为"Skill 定义，后续"，对应 `CLAUDE.md` §7 "第一阶段只定义接口，不实现全部功能"，无冲突。
