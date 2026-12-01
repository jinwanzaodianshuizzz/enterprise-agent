# ADR-0001：正式架构基线与 CLAUDE.md 的差异提案包

- **状态**：Accepted（13 个条目全部已裁决）
- **类型**：多议题提案包（非决策型 ADR）
- **日期**：2026-12-02
- **提出**：Phase 0.1 工程现状审查
- **裁决人**：项目负责人
- **裁决日期**：2026-12-02

## 背景

本仓库有两份权威性文档：

1. **正式架构基线** —— 仓库根目录 `Enterprise Agent V2.0 架构与实现设计文档.md`（2123 行）。`CLAUDE.md` §1 规定该文档**不得移动、删除或重命名**，且"二者冲突时以架构基线文档为准并显式提出"。
2. **工程规范** —— 仓库根目录 `CLAUDE.md`（387 行）。§5 前言说明其定位为"对架构基线文档的补充与细化"，细节未覆盖的部分标记为待后续设计。

Phase 0.1 审查对两份文档做了逐条比对，确认它们在绝大多数技术选型、模块归属、依赖方向、数据表名、接口契约上**高度一致**（五层架构依赖方向、Worker 定位、`runtime.execution_checkpoint_ref` 表名与职责、三类上下文对象字段、三层权限体系、Outbox 模式、Phase 1~7 名称顺序等均逐字或逐字段吻合）。

但比对同时发现 **6 项实质冲突**、**3 项基线留白而 CLAUDE.md 已单方面新增的约定**、**2 项基线自身的内部不一致**，以及本仓库相对基线的 **2 项目录偏离**。本文件逐条记录这些问题。

> **2026-12-02 裁决结果**：项目负责人已逐条裁决全部 13 个条目，**全部采纳本文件的建议方案**。每个条目对应的决策型 ADR 见下方「裁决结果索引」。
>
> 本文件**不构成已批准的架构决策**，各条目的正式决策记录在 ADR-0002 ~ ADR-0014 中。本文件转为**归档索引**，其「建议方案」字段即为最终结论的摘要。

---

## 一、正式架构基线与 CLAUDE.md 的实质冲突（6 条）

### 条目 1：`docs/` 子目录布局与命名不一致

- **问题描述**：两份文档对 `docs/` 子目录的规定不同。基线的推荐目录树包含 `architecture/`、`database/`、`api/`、`development/`、`decisions/`；CLAUDE.md 规定 `architecture/`、`adr/`、`development/`，并在 §7 目录树中额外列出 `agents/`。
- **正式基线位置**：第 1834–1839 行（`docs/` 子目录树），章节 §十八 推荐项目目录结构
- **CLAUDE.md 位置**：§5.8 第 211–216 行（文档管理原则表）、§7 第 325 行（目录树）、§8 第 333–340 行（领域文档）
- **当前状态**：Accepted —— 决策见 [ADR-0002](0002-*.md)（`docs/` 子目录布局与命名）
- **建议方案**：以 CLAUDE.md 为准 —— 采用 `adr/` 而非 `decisions/`，因 CLAUDE.md §5.8 与 `docs/agents/domain.md` 两处一致指向 `adr/`（Matt Pocock Skills 约定亦用 `adr/`），基线的 `decisions/` 属孤例。同时补建基线中的 `database/`、`api/` 两个子目录；`agents/` 为 CLAUDE.md 相对基线的新增，予以保留。**建议同步修改基线第 1834–1839 行**。
- **是否需要用户确认**：是

### 条目 2：Phase 1 是否交付最小聊天前端

- **问题描述**：CLAUDE.md 把"最小可用聊天前端（Vue 3 + TypeScript + Element Plus）"列为 Phase 1 的交付物，并列出 8 项功能。基线的 Phase 1 开发内容与验收项中**无任何 UI 条目**，前端在基线中首次出现于 §二十技术栈与 Phase 6 管理端。
- **正式基线位置**：第 1857–1880 行（Phase 1 开发内容 1863–1873、验收 1877–1880）
- **CLAUDE.md 位置**：§5.7 第 193–204 行、§10 第 367 行
- **当前状态**：Accepted —— 决策见 [ADR-0003](0003-*.md)（Phase 1 交付最小聊天前端）
- **建议方案**：保留 CLAUDE.md 口径 —— Phase 1 交付最小聊天前端。该决策使 Phase 1 能端到端验证核心执行闭环（登录 → 会话 → 提问 → SSE 流式响应），符合基线 §十九前言"纵向闭环优先"的推进原则。**建议在基线 Phase 1 段落显式补写该条目及验收标准**。
- **是否需要用户确认**：是

### 条目 3：审批待办 UI 的阶段归属

- **问题描述**：CLAUDE.md 规定 Phase 1 不开发审批 UI、Phase 4 实现最小审批待办页面、Phase 6 整合到管理后台。基线的 Phase 4 开发内容与验收项全为后端能力、无 UI 交付，审批管理界面归 Phase 6。
- **正式基线位置**：第 1934–1957 行（Phase 4 开发内容 1940–1949、验收 1953–1957）、第 1995 行与第 2002 行（Phase 6 引入 Vue 3 管理端与审批管理）
- **CLAUDE.md 位置**：§5.5 第 169–171 行、§10 第 367 行
- **当前状态**：Accepted —— 决策见 [ADR-0004](0004-*.md)（审批待办 UI 的阶段归属）
- **建议方案**：保留 CLAUDE.md 口径 —— Phase 4 交付最小审批待办页面。理由：审批在 Phase 4 才具备完整能力（Approval Manager + 中断恢复），待办页面依赖该能力，提前到 Phase 4 与能力就绪时点一致。**建议在基线 Phase 4 段落补写该条目**。
- **是否需要用户确认**：是

### 条目 4：`app` 配置表清单不完整

- **问题描述**：CLAUDE.md §5.4 措辞为穷举（"采用以下表"），列出 6 张表。基线 §13.3 的 `app` Schema 实际有 12 张表，另有 `model_provider`、`tool_revision`、`tool_permission`、`skill_definition`、`knowledge_base`、`knowledge_permission` 六张未被 CLAUDE.md 收录。由于该表被 CLAUDE.md §4 第 16 条提升为红线（"配置以 PostgreSQL 为事实来源"），清单不完整会直接影响实现范围。
- **正式基线位置**：第 1415–1428 行（§13.3 APP Schema）
- **CLAUDE.md 位置**：§5.4 第 150 行
- **当前状态**：Accepted —— 决策见 [ADR-0005](0005-*.md)（`app` 配置表清单）
- **建议方案**：以基线为准 —— 将 CLAUDE.md §5.4 的表清单补全为 12 张，并明确其与基线 §13.3 的对应关系。**建议先补 CLAUDE.md**（其为实现依据），基线已正确无需改动。
- **是否需要用户确认**：是

### 条目 5：Alembic 引入口径宽窄不一

- **问题描述**：基线 §13.8 明确"开发阶段不使用 Alembic 或其他迁移框架"，并给出 `scripts/init_db.sql` + 版本化 SQL 脚本的替代路径。CLAUDE.md §6.2 写作"不擅自引入 Alembic（如需引入须先确认）"，在生产阶段留了通道。方向一致，但宽窄不同，且"开发阶段"与"生产阶段"的时间边界在两份文档中未被统一界定。
- **正式基线位置**：第 1485 行（§13.8 数据库迁移策略）、第 1487–1491 行（手工维护路径）
- **CLAUDE.md 位置**：§6.2 第 285 行
- **当前状态**：Accepted —— 决策见 [ADR-0006](0006-*.md)（Alembic 引入口径）
- **建议方案**：统一表述 —— 采用基线口径"开发阶段不使用 Alembic 或其他迁移框架"，并明确"Alembic 的引入需单独决策，不作为默认路径"。**建议同步修改 CLAUDE.md §6.2 第 285 行**，使两份文档措辞一致。
- **是否需要用户确认**：否（方向已一致，仅统一措辞）

### 条目 6：`thread_id` 唯一约束遗漏

- **问题描述**：基线 §13.7 关键数据库约束列有 `thread_id 按设计建立唯一约束`，CLAUDE.md §6.2 的关键约束列举中无此项。该约束与"一个 Session 对应一个 thread_id"的 Session/Task/Run 粒度规则相关，属实现期必须知道的约束。
- **正式基线位置**：第 1476 行（§13.7 关键数据库约束）、第 915 行（Session 与 thread_id 的对应关系）
- **CLAUDE.md 位置**：§6.2 第 286 行
- **当前状态**：Accepted —— 决策见 [ADR-0007](0007-*.md)（`thread_id` 唯一约束）
- **建议方案**：补入 CLAUDE.md §6.2 的关键约束列举。属覆盖缺口而非矛盾，无冲突。**建议先补 CLAUDE.md**。
- **是否需要用户确认**：否（纯遗漏补齐）

---

## 二、CLAUDE.md 已新增但正式基线未明确的约定（3 条）

以下三项在基线中**完全留白**（经全文检索确认：`language`、`ToolResult`、`ToolError`、`VALIDATION_ERROR` 在基线中零命中；审批有效期在基线第 812 行仅写"审批请求有有效期"，无具体数值）。CLAUDE.md 已单方面给出明确约定。它们不构成冲突，但属基线未覆盖的接口契约，应回写以保持基线的完备性。

### 条目 7：审批默认有效期 24 小时

- **问题描述**：CLAUDE.md 规定审批默认有效期"暂定 24 小时，但必须可配置"。基线仅要求"审批请求有有效期"，未给出数值，也未要求可配置。
- **正式基线位置**：第 812 行（§6.4 审批约束，"审批请求有有效期"）、第 765–772 行（§6.2 风险等级四级表）
- **CLAUDE.md 位置**：§5.5 第 164 行
- **当前状态**：Accepted —— 决策见 [ADR-0008](0008-*.md)（审批默认有效期 24 小时）
- **建议方案**：采纳 CLAUDE.md 的数值，但**去掉"暂定"**并升格为明确决策 —— 24 小时作为默认值 + 强制可配置。理由：审批数据落在 `approval` Schema 且需持久化，超时扫描必须有确定值；"暂定"会让实现方在编码时自行取舍。**建议在基线 §6.4 回写该约定**。
- **是否需要用户确认**：是（具体数值与"是否可配置"）

### 条目 8：Prompt 模板的 `language` 字段与默认语言回退

- **问题描述**：CLAUDE.md 规定 Prompt 模板支持 `language` 字段与默认语言回退。基线对 `app.prompt_template` 只有表名级描述（"Prompt 模板"），无字段级规定，亦无任何多语言/i18n 约定（全文检索 `language` 零命中）。
- **正式基线位置**：第 1422 行（§13.3 表清单 `app.prompt_template`）、第 1338–1349 行（§12.1 配置范围，含 "Prompt Configuration"）
- **CLAUDE.md 位置**：§5.4 第 157 行
- **当前状态**：Accepted —— 决策见 [ADR-0009](0009-*.md)（Prompt `language` 字段与默认语言回退）
- **建议方案**：采纳 CLAUDE.md 的约定并在基线 §13.3 补充 `app.prompt_template` 的字段级说明（含 `language` 与默认语言回退规则）。理由：语言回退规则影响 Prompt 拼装与配置快照内容，属实现期契约而非实现细节。**建议在基线回写**。
- **是否需要用户确认**：是

### 条目 9：ToolResult / ToolError 契约与九类错误分类枚举

- **问题描述**：CLAUDE.md §5.6 定义了 `ToolResult`（含 `success`/`data`/`error`/`metadata`）、`ToolError`（含 `code`/`category`/`message`/`retryable`/`details`）以及九类错误分类枚举，并在 §4 第 16 条把"Tool 错误契约统一"提升为架构红线。基线对工具结果与错误码只作笼统要求（"结果标准化""错误码标准化"），无字段定义、无枚举（全文检索 `ToolResult`、`ToolError`、`VALIDATION_ERROR` 零命中）。由于这是红线级契约，实现方会直接依赖它，基线不收录会造成"红线无出处"。
- **正式基线位置**：第 690 行（§5.3 Tool Executor 流程中的结果标准化）、第 1608 行（§15.3 REST Adapter 的错误码标准化）、第 1274 行（AgentEvent 事件类型，与本项无关）
- **CLAUDE.md 位置**：§5.6 第 173–189 行、§4 第 16 条
- **当前状态**：Accepted —— 决策见 [ADR-0010](0010-*.md)（ToolResult/ToolError 契约与九类错误分类）
- **建议方案**：以 CLAUDE.md 为准并在基线 §5.6 或 §五 增补 ToolResult/ToolError 契约与九类枚举，使其成为有出处的红线。**建议在基线回写**（基线是裁决依据，红线必须能追溯到基线）。
- **是否需要用户确认**：是

---

## 三、正式架构基线自身的内部不一致（2 条）

以下两项是基线文档内部的问题，与 CLAUDE.md 无关。记录于此以便将来修订基线时一并处理。

### 条目 10：推荐目录树的 `runtime/` 子树未列出 `ports/`

- **问题描述**：基线第 244 行正文明确要求"窄接口统一定义在 `src/enterprise_agent/runtime/ports/`"，但 §十八 推荐目录树的 `runtime/` 子树（session、task、run、worker、scheduler、lease、recovery、checkpoint、event）**未列出 `ports/`**。同一份文档内正文要求与目录树不一致。
- **正式基线位置**：第 244 行（§2.2 架构图说明）、第 1782–1791 行（§十八 目录树 runtime 子树）
- **CLAUDE.md 位置**：§5.9 第 223–225 行（Runtime Ports 统一定义在 `runtime/ports/`）、§7 第 317 行（目录树已将 `ports` 列进 runtime/）
- **当前状态**：Accepted —— 决策见 [ADR-0011](0011-*.md)（目录树补入 `runtime/ports/`）
- **建议方案**：以正文为准 —— 在基线 §十八 的 `runtime/` 子树中补入 `ports/`。CLAUDE.md §7 的目录树已正确收录 `ports`，无需改动。**建议修正基线目录树**。
- **是否需要用户确认**：是

### 条目 11：Maintenance Worker Pool 未出现在推荐目录树的 `apps/` 清单

- **问题描述**：基线 §9.3 定义了四类 Worker Pool，其中 Maintenance Worker Pool 负责任务恢复、超时检测、数据清理，架构图中有独立的 `maintenance.queue` 与 Maintenance Worker 节点。但 §十八 推荐目录树的 `apps/` 清单只有 api、agent_worker、tool_worker、rag_worker、scheduler，**无对应入口目录**；CLAUDE.md §7 的 `apps/` 清单同样未列。缺失导致该 Pool 在工程上无处落地。
- **正式基线位置**：第 971 行（§9.3 四类 Worker Pool 表）、第 990 行（`maintenance.queue`）、第 1750–1755 行（§十八 `apps/` 子目录树）
- **CLAUDE.md 位置**：§7 第 313–314 行（`apps/` 目录树）
- **当前状态**：Accepted —— 决策见 [ADR-0012](0012-*.md)（补入 `maintenance_worker` 应用入口）
- **建议方案**：在基线 §十八 的 `apps/` 清单中补入 `maintenance_worker`，CLAUDE.md §7 同步补入。本阶段（Phase 0.2A）**不创建该目录** —— 在基线明确前不自行发明目录名。**建议修正基线后，两份文档同步补入**。
- **是否需要用户确认**：是

---

## 四、本仓库相对正式基线的偏离（2 条）

以下两项是本仓库在实施中相对基线产生的偏离。**均已按已确认决策落地**，此处记录其存在与建议的基线回写方式，供负责人裁决。

### 条目 12：后端工程根目录下沉 `backend/` 层

- **问题描述**：基线 §十八 把 `src/`、`apps/`、`tests/` 三者直接置于仓库根级。Phase 0.2 采用方案 A，把三者统一下沉至 `backend/` 之下，形成 Monorepo 顶层结构：
  - `backend/src/enterprise_agent/`（替代基线根级 `src/enterprise_agent/`）
  - `backend/apps/`（替代基线根级 `apps/`）
  - `backend/tests/`（替代基线根级 `tests/`）
- **偏离性质**：增量偏离。该布局**不改变**导入路径（仍为 `enterprise_agent.*`）、**不改变**模块归属、**不改变**分层依赖方向，也不改变基线第 244 行要求的 `src/enterprise_agent/runtime/ports/` 的相对结构（仅整体下移一层）。
- **正式基线位置**：第 1745–1845 行（§十八 推荐项目目录结构），其中 `apps/` 1750–1755、`src/` 1757–1758、`tests/` 1823–1827
- **CLAUDE.md 位置**：§7 第 311–326 行（项目结构规划，与基线一致、无 `backend/`）
- **当前状态**：Accepted —— 决策见 [ADR-0013](0013-*.md)（后端工程下沉 `backend/` 层）。偏离已实施并获追认，待回写基线
- **建议方案**：批准该偏离，并**修改基线 §十八 的目录树**以反映 `backend/` 层；CLAUDE.md §7 同步更新。理由：仓库同时承载后端、前端、部署配置与文档资产，Python 工程边界应显式化；但由于基线未表述任何 Monorepo 顶层要求，此处仍需负责人明确认可后方可回写。
- **是否需要用户确认**：是

### 条目 13：`docs/adr/` 与基线 `docs/decisions/` 的命名差异

- **问题描述**：本仓库采用 `docs/adr/`，基线 §十八 采用 `docs/decisions/`。与条目 1（`docs/` 子目录布局）属同一主题的两面，此处单列以便独立裁决命名。
- **正式基线位置**：第 1838 行（§十八 `docs/` 子目录树中的 `decisions/`）
- **CLAUDE.md 位置**：§5.8 第 211–216 行、§7 第 325 行、§8 第 335–340 行
- **当前状态**：Accepted —— 决策见 [ADR-0014](0014-*.md)（`docs/adr/` 目录命名）。命名已落地并获追认，待回写基线
- **建议方案**：采用 `docs/adr/` —— CLAUDE.md §5.8 与 `docs/agents/domain.md` 两处一致指向 `adr/`，且 Matt Pocock Skills 约定使用 `docs/adr/`，基线的 `decisions/` 为孤例。**建议修改基线第 1838 行为 `adr/`**。
- **是否需要用户确认**：是

---

## 汇总

| 条目 | 主题 | 类别 | 决策 ADR | 是否需要确认 |
|---|---|---|---|---|
| 1 | `docs/` 子目录布局与命名 | 基线 ↔ CLAUDE.md 冲突 | [ADR-0002](0002-docs-directory-layout.md) | 是 ✅ |
| 2 | Phase 1 是否交付最小聊天前端 | 基线 ↔ CLAUDE.md 冲突 | [ADR-0003](0003-phase-1-minimal-chat-frontend.md) | 是 ✅ |
| 3 | 审批待办 UI 阶段归属 | 基线 ↔ CLAUDE.md 冲突 | [ADR-0004](0004-approval-ui-phase-attribution.md) | 是 ✅ |
| 4 | `app` 配置表清单不完整 | 基线 ↔ CLAUDE.md 冲突 | [ADR-0005](0005-app-config-table-inventory.md) | 是 ✅ |
| 5 | Alembic 引入口径宽窄 | 基线 ↔ CLAUDE.md 冲突 | [ADR-0006](0006-alembic-migration-policy.md) | 否 |
| 6 | `thread_id` 唯一约束遗漏 | 基线 ↔ CLAUDE.md 冲突 | [ADR-0007](0007-thread-id-unique-constraint.md) | 否 |
| 7 | 审批默认有效期 24 小时 | 基线留白 · CLAUDE.md 新增 | [ADR-0008](0008-approval-validity-period.md) | 是 ✅ |
| 8 | Prompt `language` 字段与语言回退 | 基线留白 · CLAUDE.md 新增 | [ADR-0009](0009-prompt-template-language-fallback.md) | 是 ✅ |
| 9 | ToolResult/ToolError 与九类错误枚举 | 基线留白 · CLAUDE.md 新增 | [ADR-0010](0010-tool-result-error-contract.md) | 是 ✅ |
| 10 | 目录树 `runtime/` 未列 `ports/` | 基线内部不一致 | [ADR-0011](0011-runtime-ports-in-directory-tree.md) | 是 ✅ |
| 11 | Maintenance Worker 未列入 `apps/` | 基线内部不一致 | [ADR-0012](0012-maintenance-worker-app-entry.md) | 是 ✅ |
| 12 | 后端工程下沉 `backend/` 层 | 本仓库偏离基线 | [ADR-0013](0013-backend-engineering-root.md) | 是 ✅ |
| 13 | `docs/adr/` 命名 | 本仓库偏离基线 | [ADR-0014](0014-docs-adr-naming.md) | 是 ✅ |

共 13 条，**全部已裁决并采纳建议方案**（✅ = 原需负责人确认，现已确认）。决策型 ADR 编号自 0002 起。

## 后续动作

1. ~~负责人逐条裁决~~ ✅ 已于 2026-12-02 完成，13 条全部采纳建议方案。
2. ✅ 裁决结果已全部落地：
   - 涉及**修改正式架构基线**的条目（1、2、3、7、8、9、10、11、12、13）—— 经负责人授权后，已于 2026-12-02 回写基线（提交 `17392d2`）。
   - 仅涉及**修改 CLAUDE.md** 的条目（4、5、6）—— 已随本次裁决同步修订 CLAUDE.md（提交 `21ba95c`）。
3. ✅ 每条获批的决策已按顺序归档为 ADR-0002 ~ ADR-0014（提交 `3803ecd`）。
4. ✅ 正式架构基线修订已完成并提交。基线**位置、文件名与 21 个一级章节结构均未变动**，仅在既有章节内补充与修正内容（§5.7 为新增小节，位于第五章末节，后续章节编号未顺延）。

## 参考

- 正式架构基线：仓库根目录 `Enterprise Agent V2.0 架构与实现设计文档.md`
- 工程规范：仓库根目录 `CLAUDE.md`
- Harness/Runtime 边界补充：`docs/architecture/agent-harness-runtime-boundary.md`
- 行号说明：本文件所有行号引用基于 2026-12-02 的文件状态（基线 2123 行、CLAUDE.md 387 行）。若源文档被修订，行号可能漂移，请以章节标题定位。
