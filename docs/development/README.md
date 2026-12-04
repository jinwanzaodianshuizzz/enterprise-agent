# 开发阶段索引与实施进度台账

本目录存放**阶段规格、票据拆分与验收审计**文档。

> **本文档的定位（见 [ADR-0027](../adr/0027-phase-numbering-mapping-and-phase1-acceptance-trim.md) D1）**：
> 本文档是**唯一的实施进度台账**，维护「基线 Phase ↔ 实施子阶段」的映射关系。
> - **基线 Phase 1 ~ 7** 是**架构级里程碑**，定义在
>   [`Enterprise Agent V2.0 架构与实现设计文档.md`](../../Enterprise%20Agent%20V2.0%20架构与实现设计文档.md)
>   §十九，**不随实施进度增删**；
> - **实施子阶段**（Phase 0.2A、Phase 1.0 等）是某一基线 Phase 的**切片**，
>   只有「实现」或「前移」两种关系；
> - **进度的唯一事实来源**是各阶段文档 / ADR 的**状态字段**与 Git 记录；
>   本文档与根目录 `README.md` 的阶段表**从这些来源派生**，不独立演化。

---

## 一、基线 Phase ↔ 实施子阶段映射

| 基线 Phase | 实施子阶段 | 关系 | 状态 |
|---|---|---|---|
| — （工程前置） | Phase 0.2A | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.2B | 工程前置 | ✅ 已完成（07A 分析文档状态为「待人工确认」，结论已由后续 ADR 落地） |
| — （工程前置） | Phase 0.3 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.4A / 0.4B | 工程前置 | ✅ 已完成（0.4A 已定案并由 0.4B 实施） |
| — （工程前置） | Phase 0.5A / 0.5B | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.5C-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.5D-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.5E-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.5F-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.6-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.7-01 | 工程前置 | ✅ 已完成 |
| **Phase 1** 工程基础与核心 Agent | **Phase 1.0** | 实现（Agent 核心执行运行时） | ✅ 已落地 |
| **Phase 1** | **Phase 1.1** | 实现（IAM 登录与令牌） | ⬜ 待实施 |
| **Phase 1** | **Phase 1.2** | 实现（Session 最小持久化） | ⬜ 待实施 |
| **Phase 1** | **Phase 1.3** | 实现（最小聊天前端 6 项） | ⬜ 待实施 |
| **Phase 2** Runtime 与异步执行 | — | 未启动 | ⬜ 待实施 |
| **Phase 3** Agent Harness 完善 | — | 未启动 | ⬜ 待实施 |
| **Phase 4** 企业 Tool 系统 | — | 未启动 | ⬜ 待实施 |
| **Phase 5** 企业知识库与 RAG | — | 未启动 | ⬜ 待实施 |
| **Phase 6** 管理端与配置中心 | — | 未启动 | ⬜ 待实施 |
| **Phase 7** 生产化和性能优化 | — | 未启动 | ⬜ 待实施 |

**当前基线 Phase 1 完成度**：4 个子阶段中 **1.0 已落地**，1.1 / 1.2 / 1.3 待实施。
**基线 Phase 1 完成 = 1.1 + 1.2 + 1.3 全部落地，且 Phase 2 落地后前端补齐
SSE 流式与生成中断两项**（ADR-0027 D2）。

---

## 二、阶段文档清单

| 阶段文档 | 类型 | 状态 | 配套票据 | 关联 ADR |
|---|---|---|---|---|
| `phase-0.2a-repo-cleanup-and-scaffold.md` | 规格 | 已完成 | — | ADR-0001 / 0002 / 0014 |
| `phase-0.2b-07a-python-dependency-analysis.md` | 只读分析（非正式规格） | 待人工确认（结论已落地） | — | ADR-0015 ~ 0019 |
| `phase-0.4a-fastapi-application-skeleton.md` | 规格 | 已定案，由 0.4B 实施 | — | ADR-0020 |
| `phase-0.5b-database-access-foundation.md` | 规格 | 已完成 | — | ADR-0022 |
| `phase-0.5c-01-orm-mapping-and-repository.md` | 规格 | 已实施 | `phase-0.5c-01-tickets.md` | ADR-0023 |
| `phase-0.5d-01-redis-client.md` | 规格 | 已实施 | `phase-0.5d-01-tickets.md` | ADR-0024 |
| `phase-0.5e-01-request-context-and-middleware.md` | 规格 | 已实现 | `phase-0.5e-01-tickets.md` | — |
| `phase-0.5f-01-configuration-management.md` | 规格 | 已实施并关票 | `phase-0.5f-01-tickets.md` | — |
| `phase-0.6-01-infrastructure-lifecycle.md` | 规格 | 已实施 | `phase-0.6-01-tickets.md` | — |
| `phase-0.7-01-health-check-and-readiness.md` | 规格 | 已实施 | `phase-0.7-01-tickets.md` | ADR-0025 |
| `phase-1.0-agent-runtime-core.md` | 规格 | 已实施 | `phase-1.0-agent-runtime-core-tickets.md` | ADR-0026 |
| `phase-1.0-agent-runtime-core-audit.md` | 验收审计 | PASS WITH ISSUES（20 项已修复） | — | — |

**没有独立阶段文档的子阶段**（以产出物作为阶段产物，追溯链不断裂）：

| 子阶段 | 阶段产物 |
|---|---|
| Phase 0.4B（FastAPI 骨架实施） | [ADR-0021](../adr/0021-fastapi-skeleton-supplementary-decisions.md) |
| Phase 0.5A（公共基础能力现状分析） | [ADR-0022](../adr/0022-database-access-foundation.md) |
| Phase 0.3（本地基础设施栈） | `deploy/compose/` |
| CI 门禁流水线 | [ADR-0028](../adr/0028-ci-gate-and-doc-consistency-guard.md) + `.github/workflows/ci.yml` |

---

## 三、票据承载方式

仓库内存在**两代**票据承载方式并存：

| 世代 | 阶段 | 承载方式 |
|---|---|---|
| 第一代 | Phase 0.5C-01 ~ Phase 0.6-01 | 阶段文档内的 `-tickets.md` **+** GitHub Issue 双轨 |
| 第二代 | Phase 0.7-01 / Phase 1.0 | 票据**只在** `-tickets.md` 文档内，**不另开** GitHub Issue |

第二代替代第一代的原因：票据文档已承载全部验收标准，再开 Issue 会造成同一份内容
两处维护。**新阶段沿用第二代方式**（票据只在文档内；需要外部跟踪时再单开 Issue）。

---

## 四、命名约定

| 约定 | 规则 | 例 |
|---|---|---|
| 阶段文档 | `phase-<阶段号>[-<子阶段号>]-<英文短横线标题>.md` | `phase-0.7-01-health-check-and-readiness.md` |
| 票据文档 | `<阶段文档名>-tickets.md` | `phase-0.7-01-tickets.md` |
| 审计报告 | `<阶段文档名>-audit.md` | `phase-1.0-agent-runtime-core-audit.md` |
| 子阶段号 | `-NN` 后缀表示**分片序号**；`-NNN` 三段式（如 `0.2b-07a`）表示**工单子序号**，二者语义不同 | — |
| 编号回收 | 子阶段号与 ADR 号**一律不复用、不回收** | — |

---

## 五、已知待办（不在当前阶段范围）

以下问题已识别但**尚未裁决**，各自需单独立项：

| 议题 | 性质 | 出处 |
|---|---|---|
| `CLAUDE.md` §7 随阶段线性膨胀（当前 9 个「已落地」段落） | 需先定「CLAUDE.md 承载什么」的职责边界 | ADR-0027 D4 |
| ADR 粒度漂移（架构分叉 → 逐表裁决 → 阶段实施期副本） | ADR 机制自身的尺度问题 | ADR-0027 D4 |
| ~~缺 CI~~ | ✅ 已由 [ADR-0028](../adr/0028-ci-gate-and-doc-consistency-guard.md) 落地 | ADR-0028 |
| Phase 2 无规格文档 | 下一步主战场 | 整体计划复核 |
| ORM 只覆盖 13 / 41 张表（`runtime.session_lock` 等关键表未映射） | Phase 2 前需补 | 整体计划复核 |
| CI **尚未在 GitHub Actions 上真实运行过** | ✅ 已由 PR #77 触发：③ 段首次失败于 psql 版本断言（runner 预装 18.7，非 16，已修），**第二次运行全绿**（③ 段真实跑出 1199 passed / 0 跳过） | ADR-0028 Further Notes |
| 覆盖率无基线、无阈值 | Skill §12.2：需先建立基线再防下降 | ADR-0028 D5 |
| **④ e2e 段未起 compose** | 现在能过是因为 e2e **零用例**；用例就位后必须补「起 compose + 健康确认 + 显式 `EA_TEST_*` 地址」三步 | ADR-0028 Further Notes |
