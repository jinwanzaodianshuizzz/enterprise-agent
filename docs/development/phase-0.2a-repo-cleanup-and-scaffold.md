# Phase 0.2A — 仓库整理与工程目录初始化

- **状态**：已完成
- **日期**：2026-12-02
- **分支**：`feat/phase-0.2-engineering-init`
- **关联 ADR**：[ADR-0001](</docs/adr/0001-baseline-claude-conflicts.md>)、[ADR-0002](</docs/adr/0002-docs-directory-layout.md>) ~ [ADR-0014](</docs/adr/0014-docs-adr-naming.md>)

## Problem Statement

仓库当前只有文档资产，没有任何可运行的工程结构：22 个受版本控制的文件里，14 个是 Markdown/Skill 文档，其余是 PyCharm 的 IDE 配置残留（7 个 `.idea/` 文件被 Git 跟踪）和一个 `print_hi('PyCharm')` 模板 `main.py`。没有 `pyproject.toml`、没有 lock 文件、没有目录骨架、没有 CI。

后果有三：

1. **仓库首页无信息**。GitHub 仓库 `jinwanzaodianshuizzz/enterprise-agent` 是 public，README 只有 19 字节的 `# enterprise-Agent-`，任何人访问都得不到任何上下文。
2. **IDE 噪音污染协作**。`.idea/` 被跟踪，`workspace.xml` 之类的个人工作区状态随时会在 PR 里产生冲突。
3. **架构分歧无人裁决**。Phase 0.1 审查确认了 **6 项正式基线与 `CLAUDE.md` 的实质冲突**、**3 项 CLAUDE.md 单方面新增但基线未明确的契约**、**2 项基线自身的内部不一致**，全部只存在于对话记录里。按 `CLAUDE.md` §1 的规则"二者冲突时以架构基线文档为准并显式提出"，这些分歧必须以可追溯的形式落盘，才能在不擅自修改基线的前提下继续推进。

## Solution

在不修改正式架构基线、不安装任何依赖、不产生业务代码的前提下，完成第一批基础整理：清理 IDE 残留并停止跟踪、重建 README 使仓库具备自解释能力、建立文档目录结构、以 ADR 提案形式记录全部架构分歧、建立后端工程目录骨架与可安装包元信息。

所有架构分歧以 **Proposed** 状态记录，**不写成已批准决策** —— 裁决权保留给项目负责人。

> **后续变更**：2026-12-02，项目负责人逐条裁决全部 13 个条目并全部采纳建议方案。ADR-0001 转为归档索引，决策记录于 ADR-0002 ~ ADR-0014，`CLAUDE.md` 与正式架构基线已按裁决结果同步修订。

## User Stories

1. As a 仓库访问者, I want 在 GitHub 仓库首页看到项目定位、技术栈方向与文档索引, so that 我能判断这个项目是什么以及从哪读起
2. As a 仓库访问者, I want README 明确说明这是固定单 Agent 而非多 Agent 平台, so that 我不会按多 Agent 平台的预期去理解代码结构
3. As a 仓库访问者, I want README 给出正式架构基线与 CLAUDE.md 的优先级关系, so that 我知道冲突时听谁的
4. As a 贡献者, I want README 指向开发约定与文档索引, so that 我能快速找到 Skills 使用规范、ADR 与开发计划
5. As a 贡献者, I want `.idea/` 不再被 Git 跟踪, so that 我的个人 IDE 工作区状态不会污染提交历史
6. As a 贡献者, I want `.idea/` 被加入 `.gitignore`, so that 它今后不会被重新添加
7. As a 贡献者, I want 本地 `.idea/` 文件仍保留在磁盘上, so that 我的 PyCharm 配置不因这次整理而丢失
8. As a 贡献者, I want PyCharm 模板 `main.py` 被删除, so that 根目录不再有一个误导性的"示例入口"
9. As a 贡献者, I want 后续改动落在特性分支上而非 `main`, so that 主干始终可用
10. As a 贡献者, I want 每批改动是独立可回退的提交, so that 我能用一次 `git reset` 撤销其中一批
11. As a 项目负责人, I want 全部架构分歧被记录成可评审的 ADR 提案, so that 裁决有据可依
12. As a 项目负责人, I want 每条 ADR 条目标注基线与 CLAUDE.md 的确切行号, so that 我能立即定位原文核实
13. As a 项目负责人, I want 每条 ADR 条目标注是否需要我确认, so that 我能快速筛出必须由我裁决的条目
14. As a 项目负责人, I want 所有 ADR 条目状态为 Proposed 而非 Accepted, so that 未经我裁决的建议不会被误当作既定决策
15. As a 项目负责人, I want ADR 记录基线自身的内部不一致, so that 未来的基线修订能一并修正
16. As a 项目负责人, I want ADR 记录本仓库相对基线的目录偏离, so that 该偏离是可追溯的而非隐形的
17. As a 项目负责人, I want ADR 记录 `docs/adr/` 与基线 `docs/decisions/` 的命名差异, so that 命名收敛有据
18. As a 后续开发者, I want `docs/adr/` 下有编号约定说明, so that 我知道下一个 ADR 该填几号
19. As a 后续开发者, I want `docs/development/` 目录已存在, so that 开发计划有固定归属
20. As a 后续开发者, I want 后端六大分层包目录已按基线建好, so that 新代码有明确归属而不是随手新建目录
21. As a 后续开发者, I want `runtime/ports/` 目录已存在, so that 我知道 Harness 依赖 Runtime 的窄接口该放哪
22. As a 后续开发者, I want 每个分层包有简短的职责说明, so that 我不用打开基线就知道该层放什么
23. As a 后续开发者, I want 五个应用入口目录已建好, so that 我知道 Agent Worker、Tool Worker、RAG Worker、Scheduler 各归何处
24. As a 后续开发者, I want 测试目录按 unit/integration/e2e/load 四层建好, so that 后续测试有统一归类
25. As a 后续开发者, I want `backend/pyproject.toml` 已存在且标明 Python 版本约束, so that 包结构可被工具识别
26. As a 后续开发者, I want `pyproject.toml` 中不含任何依赖声明, so that 依赖版本在真正安装前不被提前固化
27. As a 后续开发者, I want 包根目录采用 src 布局, so that 导入路径是 `enterprise_agent.*` 而非被环境路径污染
28. As a CI 负责人, I want 骨架结构可被一条结构断言验证, so that 目录被误删或误建能被发现
29. As a 项目负责人, I want 本阶段不触碰正式架构基线, so that 基线的权威性不被静默削弱
30. As a 项目负责人, I want 本阶段不触碰五个自定义 Skill, so that 已固化的开发规范保持稳定
31. As a 项目负责人, I want 本阶段不安装任何依赖、不推送远端、不改分支保护, so that 未经审阅的变更不进入共享环境

## Implementation Decisions

### 工程根布局

后端工程位于 `backend/`，采用 src 布局：包根为 `backend/src/enterprise_agent/`。该布局相对正式架构基线（基线把包根直接放在仓库根级 `src/`）是一处**增量偏离** —— 根级 `src/`、`apps/`、`tests/` 三者统一下沉至 `backend/` 之下。偏离不改变导入路径（仍是 `enterprise_agent.*`）、不改变模块归属、不改变分层依赖方向。该偏离在 ADR-0013 中显式记录，已获追认并回写基线。

后端工程使用独立的 `pyproject.toml`（位于 `backend/`），而非仓库根级单包配置。理由：仓库同时包含前端工程与文档资产，Python 打包范围应限定在后端。

### 包结构

`enterprise_agent` 包下按基线的分层划分建立六个子包：application、harness、runtime、integration、infrastructure、shared。每个子包只包含包初始化文件，文件内以一段中文 docstring 说明该层职责与边界约束（依赖方向、禁止事项）。不引入任何业务类、接口实现、数据库模型或具体函数。

`runtime` 子包下额外建立 `ports` 子包，对应基线关于"Runtime Ports 是 Harness 与 Runtime 之间唯一依赖通道、窄接口统一定义在 `runtime/ports/`"的要求。该子包同样只含包初始化文件与职责说明。

`shared` 子包按基线定位为"只放真正跨层通用的基础类型"，其 docstring 需显式标注这一约束，避免它演变为 Protocol 的默认堆放处。

### 应用入口

`backend/apps/` 下建立五个入口包：api、agent_worker、tool_worker、rag_worker、scheduler，对应基线第一阶段部署的进程清单。每个入口包只含包初始化文件与一句职责说明。

**不建** `maintenance_worker` 入口目录：基线在 Worker Pool 章节提及 Maintenance Worker Pool 与 `maintenance.queue`，但其推荐目录树与 `CLAUDE.md` 的 `apps/` 清单均未列出对应目录。该缺口记入 ADR-0012，基线明确后于 Phase 2 补建。

### 应用入口目录的包化

五个入口目录各自包含包初始化文件，使其在需要时可被导入（如后续用于共享启动逻辑）；`apps/` 本身不作为包（不含包初始化文件），仅作为入口集合的容器。

### 依赖元信息

`backend/pyproject.toml` 只声明项目元信息：项目名、版本、Python 版本约束（`>=3.11,<3.12`，与基线"Python 3.11+"及 Phase 0.1 决策一致）、构建后端配置，以及 pytest、ruff、mypy 的基础配置段。

**不声明任何 dependencies**。依赖清单与版本固化属于 Phase 0.2B，届时结合实际安装结果确定。构建后端选用 hatchling，配合 src 布局声明包目录。

### 文档目录

`docs/adr/` 建立并放入编号约定说明文件，其中写明：0001 为多议题冲突提案包，不占用决策型 ADR 编号；此后真正的决策型 ADR 自 0002 起编号；每条提案获批后另行编号归档。

`docs/development/` 建立并以占位文件保留空目录，不预写内容（本文档为后续补充）。

### ADR-0001 的条目结构与状态

ADR-0001 是多议题提案包，包含 13 个条目，分四类：

- **正式基线与 CLAUDE.md 的实质冲突（6 条）** —— docs 子目录布局与命名差异、Phase 1 是否交付最小聊天前端、审批待办 UI 的阶段归属、app 配置表清单不完整、Alembic 引入口径宽窄、thread_id 唯一约束遗漏。
- **CLAUDE.md 已新增但基线未明确的约定（3 条）** —— 审批默认有效期 24 小时、Prompt 模板的 language 字段与默认语言回退、ToolResult/ToolError 契约与九类错误分类枚举。
- **正式基线自身的内部不一致（2 条）** —— 推荐目录树的 runtime 子树未列出 ports 子目录、Maintenance Worker Pool 与维护队列未出现在推荐目录树的 apps 清单中。
- **本仓库相对基线的偏离（2 条）** —— 后端工程根目录的 backend 层下沉（含 src/apps/tests 三者）、docs 目录命名 adr 与基线 decisions 的差异。

每个条目统一包含六个字段：问题描述、正式基线位置（行号）、CLAUDE.md 位置（行号，仅前两类适用）、当前状态、建议方案、是否需要用户确认。**所有条目当前状态均为 Proposed**；建议方案一律表述为"建议采纳 X，待确认"，不得写成已批准决策。

### README 重写

根目录 README.md 完全重写为中文，采用以下结构：项目定位（含"固定单 Agent、非多 Agent 开发平台"的明确说明）、架构文档（链接正式基线与架构补充文档）、技术栈方向（单行表格形式）、开发约定（指向 CLAUDE.md，说明"基线优先、CLAUDE.md 为补充细化"的裁决顺序）、目录结构简图（反映 backend 层布局）、当前阶段与路线、文档索引。

README 不重复 CLAUDE.md 与基线中的细节内容，只做定位与导航。

### Git 操作

在特性分支 `feat/phase-0.2-engineering-init` 上完成全部改动，拆分为语义独立的本地提交：

1. 移除 `.idea/` 的 Git 跟踪并加入 `.gitignore`，删除 PyCharm 模板 `main.py`
2. 重写根目录 README.md
3. 新增 ADR-0001 与 ADR 编号约定说明
4. 建立 docs 目录结构占位
5. 建立后端包骨架、应用入口包与测试目录
6. 新增后端 pyproject.toml
7. 归档 13 份决策型 ADR
8. 按裁决修订 CLAUDE.md
9. 按裁决回写正式架构基线

`.idea/` 的移除采用仅取消索引跟踪的方式，本地文件保留在磁盘上。README.md 采用完全重写 —— 原文件仅 19 字节占位，无内容损失。

**本阶段不执行**：不推送远端、不创建或修改分支保护、不安装 Python 或 Node 依赖、不执行数据库迁移、不生成任何 SQL、不创建 Docker Compose 或 Dockerfile、不创建前端工程、不启动任何容器、不修改五个自定义 Skill、不预先创建 GLOSSARY.md。

## Testing Decisions

**什么算好测试**：只断言外部可观察的行为，不测实现细节。Phase 0.2A 的产出几乎全是结构与文档，因此"外部行为"具体化为：**从仓库外部观察，目录结构、Git 跟踪状态、文档内容符合规格**。

**接缝选择**：本阶段唯一的自动化接缝是**项目骨架结构断言**，置于最高可用层 —— 直接从仓库根观察文件系统与 Git 索引状态，而非测试某个模块的内部函数。

**被测模块**：项目骨架本身。具体覆盖：后端六大分层包目录存在且含包初始化文件；`runtime/ports/` 存在；五个应用入口包目录存在且含包初始化文件；四层测试子目录存在；根目录模板 `main.py` 已不存在；`.idea/` 不再出现在 Git 跟踪文件列表中；`.gitignore` 包含 `.idea/` 规则。

**骨架断言文件的落地时机**：由于本阶段不安装依赖、pytest 不可用，断言文件在 Phase 0.2B 与测试基础设施一并落地并实际执行。本阶段不把未执行的断言写成"通过"。

**降级为人工核对的部分**：ADR-0001 的 13 个条目字段完整性与状态统一性，以人工逐条核对并给出核对结果，不自动化。理由：ADR 是文档产物，其"完整性"是评审性判断，脚本化只会制造虚假精度。

**既有先例**：仓库当前无任何测试代码，故本阶段无既有先例可循。测试组织方式遵循项目已确认的测试规范（pytest 分层、标记体系、mock 纪律），具体设施在 Phase 0.2B 落地。

## Out of Scope

- 正式架构基线文档的任何修改（尽管 ADR 记录了 13 条建议，均需负责人裁决后方可回写）
- 五个自定义 Skill 的任何修改
- 任何数据库 SQL、Schema 或表结构
- Docker Compose、Dockerfile、镜像与容器启动
- 前端工程（Vue 3 / TypeScript / Element Plus / Vite / npm lock）
- 任何 Python 或 Node 依赖的安装，依赖清单的编写
- pytest / ruff / mypy 实际执行
- 远端推送、分支保护配置、GitHub Issue 或 PR
- 业务代码、接口实现、数据库模型、Agent Harness 与 Runtime 的任何实现
- `GLOSSARY.md` 与决策型 ADR（编号 0002 及以后）
- `maintenance_worker` 入口目录
- Phase 0.2B 及之后阶段的任务（SQL 脚本、Compose、前端脚手架、pytest 设施、完整依赖清单）

## Further Notes

### 与 ADR-0001 的关系

本规格描述"做什么"，ADR-0001 记录"架构上有哪些待裁决的分歧"。两者不重叠 —— 规格中的所有建议性内容均已锁定并可直接执行；ADR 中的 13 条均未裁决，需负责人逐条决策。

### ADR 条目与已锁定决策的关系

ADR-0001 记录的 6 项冲突与 2 项偏离中，目录布局类条目（backend 层下沉、docs/adr 命名）本阶段已按已锁定决策落地。ADR 记录的是"该偏离存在且已实施，但尚未回写基线"这一事实状态，其"建议方案"是建议负责人批准该偏离并回写基线，而非建议是否实施。

### 实际落地结果

2026-12-02 执行完毕，产出 9 个提交、46 个文件、+1129 / −343 行。ADR-0001 的 13 个条目全部获裁决并采纳建议方案，决策记录于 ADR-0002 ~ ADR-0014。`CLAUDE.md` 与正式架构基线已按裁决结果同步修订（基线 2123 → 2188 行，21 个一级章节结构、文件名与位置均未变动）。
