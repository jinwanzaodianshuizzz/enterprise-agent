# 数据库设计文档

- **状态**：**字段级设计定稿** —— 43 张表字段级设计完成，全部裁决项已由 ADR-0015 ~ ADR-0019 与 ADR-0035 / ADR-0036 / ADR-0037 收敛；初始 DDL 覆盖 **42 张表**（`app.skill_definition` 延后至 Phase 4，见 §9）
- **日期**：2026-12-02
- **裁决依据**：ADR-0015 ~ ADR-0019 共 5 份决策型 ADR
  - [ADR-0015](</docs/adr/0015-database-cross-cutting-conventions.md>) 横切规范与核心 ID 策略
  - [ADR-0016](</docs/adr/0016-iam-schema-design.md>) `iam` Schema 与部门主数据归属
  - [ADR-0017](</docs/adr/0017-app-schema-design.md>) `app` Schema 与配置版本化模型
  - [ADR-0018](</docs/adr/0018-approval-knowledge-schema-design.md>) `approval` 与 `knowledge` Schema
  - [ADR-0019](</docs/adr/0019-runtime-schema-design.md>) `runtime` Schema 与逐表裁决项
- **适用范围**：PostgreSQL Schema 设计与 `scripts/init_db.sql` 编写准备
- **初始 DDL 范围**：本文档定义 **42 张表**；Phase 0.2B 初始 DDL 创建 **41 张表**，`app.skill_definition` 延后至 Phase 4（见 §9）
- **上游依据**：`Enterprise Agent V2.0 架构与实现设计文档.md`（正式架构基线）§13、`CLAUDE.md` §5 / §6.2、`docs/adr/` 现行 ADR

## 文档定位

本文档是 `docs/database/` 下的**数据库设计文档**（`CLAUDE.md` §8 目录分工表），承接基线 §十三的表清单，向下补齐表级与列级设计，作为 Phase 0.2B 编写 `scripts/init_db.sql` 的输入。

**本文档不是 SQL 脚本，也不包含 DDL 语句。** DDL 落地在 Phase 0.2B。

### 与基线的关系

基线 §13.2 ~ §13.6 给出了 42 张表的**表名与职责**，但未给出列、类型、主外键与索引。本文档在此基础上补齐实现期所需的字段级设计。

三者的关系与裁决顺序（`docs/adr/README.md`）：

1. 正式架构基线 —— 最高权威
2. `CLAUDE.md` —— 工程规范补充
3. `docs/architecture/` —— 边界补充
4. `docs/adr/` —— 决策记录
5. **本文档 —— 实现期设计产物**

本文档中**新增的设计决策**（基线未规定者）必须先以 ADR 提案记录、经项目负责人裁决后，再回写基线或 `CLAUDE.md`。本文档不单方面改变基线。

### 标注约定

本文档的每项设计标注其来源：

| 标注 | 含义 |
|---|---|
| **【基线】** | 基线或 `CLAUDE.md` 已有明确规定，直接回收，非新增 |
| **【已裁决】** | 已由基线 / `CLAUDE.md` / ADR 明确决策，本文档直接回收并标注来源 |
| **【推导】** | 由基线章节事实或其他已裁决项推导得出，**基线与 ADR 均未明文规定** —— 保留推导性质，不得视为正式决策 |
| **【待确认】** | 需项目负责人决策的开放问题 —— 须列出问题、可选方案与是否阻塞 DDL |

**当前状态**：ADR-0015 ~ ADR-0019 已覆盖全部结构性问题与裁决项，文档内**无遗留的【待裁决】项**。剩余少量目录类表的 `status` 取值属【推导】（见 §2.7 模式五），另有四项遗留开放事项（见 §9.4），均**不阻塞 DDL**。

---

## 第一部分 · 横切规范

本部分是全部 42 张表共用的约定。**未在本部分确定的约定，不得进入第二部分的逐表设计** —— 否则逐表设计需返工。

### 1. 主键与 ID 类型 【已裁决 · ADR-0015 一】

**裁决结论**：全部 42 张表主键使用 `uuid` 类型，值由**应用层生成 UUIDv7**。

**裁决理由**：多 Worker 并发写入区（`runtime.agent_event`、`outbox_event`、`tool_execution`、`worker_lease`）应用层生成避免序列单点争用；UUIDv7 前缀含毫秒时间序，主键 B-tree 插入接近顺序写，抵消 UUID 相对 BIGINT 的体积代价；`agent_event.seq`（Task 内单调）与业务 id 解耦，互不干扰。

**实现约束（0.2B 依赖清单需处理）**：项目 Python 版本为 **3.11**，标准库**无** `uuid.uuid7()`（3.14 才引入）；PostgreSQL 原生 `uuid7()` 需 **PG 18**。因此「应用层生成 UUIDv7」不能依赖任一现成标准库能力，须在依赖选型阶段处理 —— 引入第三方 UUIDv7 库，或由本仓库实现生成逻辑。

**此项属依赖选型，不属架构决策**：本轮（Phase 0.2B-01 一致性收敛）**不添加 Python 依赖、不修改 `pyproject.toml`**，待后续依赖清单与 UUID 生成实现阶段处理。DDL 层面不受影响 —— 主键列类型恒为 `uuid`，值的生成方式与 DDL 解耦。详见 §9.3。

**IAM 表主键例外 【已裁决 · ADR-0015 一】**：

| 表 | 主键 | 附加约束 | 理由 |
|---|---|---|---|
| `iam.permission` | `code` 直接作主键 | — | 权限码天然唯一且全局可读；跨 Schema 引用无需 JOIN |
| `iam.tenant` | `uuid` 代理键 | `code` 唯一 | `tenant.code` 需可读且唯一 |
| `iam.user` | `uuid` 代理键 | `username` 唯一 | 同上 |
| `iam.role` | `uuid` 代理键 | `(tenant_id, code)` 唯一 | 见 §2 的 `tenant_id` 归属 |

### 2. 公共列规范 【已裁决 · ADR-0015 默认采用项 1、2】

**裁决结论**：

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `tenant_id` | `uuid` | 视表 | — | 租户隔离列，逐表归属见下 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | 由应用层在变更时显式更新，**不使用数据库触发器** |
| `created_by` | `uuid` | 可空 | — | 引用 `iam.user.id`；系统写入时为 NULL |

**`tenant_id` 逐表归属 【已裁决 · ADR-0015 二、10】**：

| 范围 | Schema / 表 | 说明 |
|---|---|---|
| 必带 | `runtime` 12 张中的 11 张（除 `worker`） | Runtime 状态是租户业务数据 |
| 必带 | `runtime.worker` **不带** | Worker 是平台级资源，非租户业务数据 |
| 必带 | `approval` 全部 4 表 | 审批按租户隔离策略执行（基线 §6.4） |
| 必带 | `knowledge` 全部 7 表 | 检索过滤依据含 `tenant_id`（基线 §10.5） |
| 必带 | `app` 中 7 张：`agent_config` / `config_snapshot` / `model_config` / `prompt_template` / `tool_permission` / `knowledge_base` / `knowledge_permission` | 租户级配置 |
| 必带 | `iam.user` / `iam.role` / `iam.user_role` / `iam.role_permission` / `iam.user_department` | **IAM 角色体系租户化**；`iam.role` 唯一约束作用域为 `(tenant_id, code)` |
| 不带 | `iam.tenant` | 自身即租户 |
| 不带 | `iam.permission` | 全局权限码目录 |
| 不带 | `app.model_provider` | **全局共享目录**；租户通过 `app.model_config` 引用 |
| 不带 | `app.config_revision` / `app.tool_definition` / `app.tool_revision`（以及延期的 `app.skill_definition`） | 目录与版本化实体，租户归属由其宿主表（`agent_config` / `tool_definition`）承载 |

**IAM 角色租户化的代价**：`iam` 表结构复杂度上升，Phase 1 需配套租户管理能力才能完整用起该能力。

**删除语义 【已裁决 · ADR-0015 默认采用项 2】**：统一用状态位表达删除，**不引入** `deleted_at` 软删除标记（`knowledge.document` 已有 `DELETED` 状态，基线 §10.3 行 1188）。

### 3. 类型与枚举载体 【已裁决 · ADR-0015 默认采用项 3】

**基线现状**：四处状态清单均为字符串枚举，但类型载体未定：

| 枚举 | 取值数 | 基线位置 |
|---|---|---|
| Task 状态 | 8 | §9.1 行 958–966 |
| Run 状态 | 7 | §9.1 行 975–983 |
| 文档状态 | 9 | §10.3 行 1178–1188 |
| AgentEvent 类型 | 17 | §11.1 行 1295–1313 |

**候选方案**：

| 方案 | 优点 | 缺点 |
|---|---|---|
| **A（推荐）** `text` + `CHECK` 约束 | 扩展状态只需改约束（`ALTER TABLE ... DROP/ADD CONSTRAINT`，秒级）；值域自带文档性 | 需手写约束定义 |
| B PostgreSQL 原生 `ENUM` | 类型系统内置，`ORDER BY` 天然有序 | `ALTER TYPE ADD VALUE` 在旧版本有锁且不可回滚；删除枚举值几乎不可能 |
| C `varchar` 不加约束 | 最省事 | 拼写错误仅在运行期暴露 |

**裁决结论：A（`text` + `CHECK` 约束）**。

理由：

1. 基线明确把状态集合标注为「**建议**状态」（§9.1 行 958），`agent-runtime-development` SKILL 第 70 行进一步写明「『建议状态』属可演进集合；扩展状态需走 ADR」—— 既然承认可演进，就不应使用难以变更的 PG `ENUM` 锁死；
2. `CHECK` 约束的增删是纯 DDL 秒级操作，符合 ADR-0006 的版本化 SQL 脚本路径；
3. 与 ADR-0010 的九类错误分类枚举体系统一。

**其余类型约定 【已裁决 · ADR-0015 默认采用项 3】**：

| 场景 | 类型 | 依据 |
|---|---|---|
| 业务 id / 外键 | `uuid` | 本节决策 1 |
| 时间 | `timestamptz` | 基线统一使用 `created_at` 语义（§11.2、§12.2） |
| 结构化载荷 | `jsonb` | `agent_event.payload`（§11.2 行 1334）、`config_content`（§12.2 行 1406） |
| 长文本 | `text` | Prompt 模板正文（§13.3 行 1471） |
| 短代码 | `varchar(n)` | `permission.code`、`model_config.model_name` 等 |

### 4. `thread_id` 落表 【已裁决 · ADR-0015 默认采用项 4】

**裁决结论**：`runtime.agent_session.thread_id` 独立列，`UNIQUE NOT NULL`，与 `session_id` 一一对应。

排除项：`thread_id` 落 `runtime.agent_run` —— 与基线 §9.1 行 948–950「Session 对应一个 LangGraph thread_id」矛盾。

理由：

1. 基线 §9.1 行 948–950 明确 thread_id 是 Session 级属性，不是 Run 级；
2. ADR-0007 特意以 `thread_id` 命名该约束，说明基线将其视为**独立于 `session_id` 的概念**，否则约束名会写成 `session_id` 唯一；
3. 物理分离保留将来「一个 Session 多个 thread」或 thread 迁移的余地，代价仅一个 uuid 列。

**关联影响**：LangGraph Checkpointer 使用的 `thread_id` 值必须与本列一致。该列是 `runtime.execution_checkpoint_ref` 关联 Checkpointer 的桥梁（`CLAUDE.md` §5.3）。

### 5. 外键策略与级联语义 【已裁决 · ADR-0015 默认采用项 5、6、7】

**基线现状**：外键关系全部未落图。本节先定**策略**，具体关联列在第二部分逐表确定。

**裁决结论**：

| 项 | 裁决 | 理由 |
|---|---|---|
| 是否启用跨 Schema 外键 | **启用** | PostgreSQL 同库内跨 Schema FK 完全受支持。`approval` → `runtime`、`knowledge` → `app` 的引用是硬约束（§6.4 行 845、§10.5），靠应用层保证必然出现遗漏 |
| 级联删除语义 | **全部 `ON DELETE RESTRICT`**（即默认 `NO ACTION`） | 审计类数据（`tool_execution`、`agent_event`、`approval_record`、`outbox_event`）不应随主体删除而消失 |
| 级联删除的需求方 | 改由**应用层显式执行**（状态位 + 维护任务清理） | 符合基线 §9.6 行 1123 的 Maintenance Worker 职责 |
| FK 列索引 | **所有 FK 列建索引** | PostgreSQL **不会**自动为外键建索引，缺失会在父表删除/更新时导致子表全表扫描 |

**推导出的表间引用关系 【推导 · 已在第二部分逐表确认】**

以下关联最初由基线章节事实推导（基线未明文规定外键列名）。经 ADR-0015 ~ ADR-0019 裁决后，**外键策略、级联语义与索引规则已确定**，各表的具体关联列已在第二部分逐表落定并标注来源。下表为速查索引：

**策略前提（ADR-0015 默认项 5/6/7）**：跨 Schema 外键**启用**；级联删除语义**全部 `ON DELETE RESTRICT`**（默认 `NO ACTION`）；**所有 FK 列建索引**。

```
iam.user_role.user_id           → iam.user.id
iam.role_permission.role_id     → iam.role.id
iam.role_permission.permission_code → iam.permission.code      ← 非 uuid，注意
iam.user_department.user_id     → iam.user.id

runtime.agent_message.session_id      → runtime.agent_session.id
runtime.agent_task.session_id         → runtime.agent_session.id
runtime.agent_task_context.task_id    → runtime.agent_task.id
runtime.agent_run.task_id             → runtime.agent_task.id
runtime.agent_event.session_id        → runtime.agent_session.id
runtime.agent_event.task_id           → runtime.agent_task.id
runtime.agent_event.run_id            → runtime.agent_run.id
runtime.session_lock.session_id       → runtime.agent_session.id
runtime.worker_lease.worker_id        → runtime.worker.id
runtime.tool_execution.task_id        → runtime.agent_task.id
runtime.tool_execution.run_id         → runtime.agent_run.id
runtime.execution_checkpoint_ref.run_id → runtime.agent_run.id

approval.approval_request.task_id     → runtime.agent_task.id
approval.approval_request.run_id      → runtime.agent_run.id
approval.approval_request.tool_call_id → runtime.tool_execution.id
approval.approval_request.requested_by → iam.user.id
approval.approval_request.decided_by  → iam.user.id
approval.approval_record.approval_request_id → approval.approval_request.id
approval.approval_policy.tenant_id    → iam.tenant.id

knowledge.document.knowledge_base_id      → app.knowledge_base.id
knowledge.document_version.document_id    → knowledge.document.id
knowledge.document_chunk.document_version_id → knowledge.document_version.id
knowledge.document_access.document_id     → knowledge.document.id
```

> 本速查块只列出**业务关联**列。`created_by` → `iam.user.id`、`requested_by` → `iam.user.id`、
> `tenant_id` → `iam.tenant.id` 等公共列外键由 §2 的公共列规范统一推导，
> 各表的完整外键清单见第二部分逐表「**外键**」条目与对应的 `CREATE TABLE` 语句。

**原待确认项的裁决结果（均已由 ADR 落定）**：

| 原问题 | 裁决 | 来源 |
|---|---|---|
| `iam.role_permission` 引用 `iam.permission.code`（文本）还是 `iam.permission.id`（uuid） | 引用 **`iam.permission.code`**（文本主键） | ADR-0015 一（IAM 主键例外）、ADR-0016 二 |
| `runtime.agent_task_context` 与 `runtime.agent_task` 是 1:1 还是 1:N | **1:N** —— 同一 Task 可有多个不同 `context_type` 的上下文条目 | §2.2 R4 |
| `runtime.agent_message` 与 `runtime.agent_run` 的关系（消息是否归属到具体 Run） | `task_id` / `run_id` **均可空**；助手消息必须有 `task_id`，由应用层保证 —— **该义务已生效**（ADR-0019 R3 修订，见 [ADR-0039](../adr/0039-phase-1.2-session-persistence-and-message-persistence.md) D3）。切片 B（2026-12-07 已落地）**不拥有**消息落库路径 —— 义务已在 **Task 创建端点**落地后生效（见下句）。**归属与生效时点已裁决（2026-12-07，[ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) D4）**：端点归入 Phase 2 新增的「E 接入层与配置发布」切片；R3 的**适用范围收窄为「只约束经 Task 执行的助手消息」**（同步路径继续恒为 `NULL`），**生效时点 = 切片 E**；配置快照由**种子路径**与租户同批发布（不再依赖 Phase 6 配置中心）。**切片 E 已于 2026-12-07 落地（`EA-2E0-T01 ~ T07`）—— R3 自此生效**：经 Task 执行的 assistant 消息**必带** `task_id` / `run_id`（落点 `backend/apps/agent_worker/consumer.py`）；同步路径**继续恒为 `NULL`**；**两列仍为可空**（R3 是应用层义务，不是 DDL 约束） | §2.2 R3 |

### 6. `init_db.sql` 与版本化脚本的职责划分 【已裁决 · ADR-0015 默认采用项 8】

**基线现状**：ADR-0006 定下路径 ——「版本化 SQL 脚本（`scripts/sql/VNNNN__*.sql`）+ `scripts/init_db.sql` 入口」，但**未定义 `init_db.sql` 的具体职责**。`enterprise-backend-testing` SKILL 第 331 行把「测试环境 Schema 应用方式」列为待确认，与此同源。

**裁决结论**：入口与 DDL 分离 —— `init_db.sql` 负责建库检查 → 建 5 个 Schema → 按序 `\i` 版本化脚本；`scripts/sql/VNNNN__*.sql` 承载完整 DDL。

理由：

1. ADR-0006 已明确路径形态为「版本化脚本 + init 入口」，本裁决最贴近该表述；
2. `enterprise-backend-testing` SKILL 第 331 行暗示的答案即「按版本化脚本顺序执行」，与之一致；
3. 双轨（全量快照 + 增量脚本并存）在 0.2B 阶段是纯负担 —— 当前 42 张表一次成型，未来才产生增量需求。

**执行模式裁决**：

| 模式 | 行为 | 适用 |
|---|---|---|
| **幂等模式（默认）** | 全部 `IF NOT EXISTS`，已存在则跳过 | 生产首次部署；不处理结构漂移 |
| 重建模式 | 检测 Schema 存在则 `DROP SCHEMA ... CASCADE` 后重建 | 开发期反复重建；**破坏性** |

`init_db.sql` 默认走**幂等模式**（安全优先）；破坏性重置脚本单独放 `scripts/dev_reset_db.sql`，与初始化入口分离，避免误用。

### 7. LangGraph Checkpointer 的 Schema 归属 【已裁决 · ADR-0015 默认采用项 9】

**基线现状**：§13.1 行 1430–1432「LangGraph Checkpointer 使用**独立管理的 Schema 或独立数据库连接配置**」—— 二选一未决。红线是「不直接修改 Checkpointer 内部表结构」（§13.1 行 1432、§13.8 行 1546）。

**裁决结论**：

| 项 | 裁决 |
|---|---|
| 是否在 `init_db.sql` 中创建 Checkpointer 表 | **否** —— 明确排除 |
| Schema 归属 | 独立 Schema（如 `checkpointer`），**由 LangGraph 自行创建** |
| 是否计入 5 个业务 Schema | 否 —— 业务 Schema 仍为 `iam` / `app` / `runtime` / `approval` / `knowledge`（§13.1） |
| 脚本中的表达 | 在 `init_db.sql` 注释中显式声明「Checkpointer 表由 LangGraph Checkpointer 自行管理，本脚本不创建、不修改」 |

理由：§13.8 行 1546 明文禁止「直接修改 LangGraph Checkpointer 内部表」。Checkpointer 的表结构由 `langgraph-checkpoint-postgres` 版本决定 —— 由本仓库建表即等于修改其内部表结构，触碰红线。

**待确认项 【✅ 已确认 · 2026-12-07 切片 C 定案】**：`enterprise-backend-testing` SKILL 第 335 行指出「测试间如何隔离 Checkpointer 数据」此前尚未定义。**该项已由 [ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md) D11 / D13 收口**：

| 项 | 隔离方案 |
|---|---|
| 隔离机制 | **会话级独立临时库**（`backend/tests/settings.py` 既有机制）+ 逐用例事务回滚 |
| `checkpointer` Schema | 由版本化 SQL 脚本（`V0004`）建**空 Schema**；三张内部表由上游 `.setup()` 在**临时库内**创建 |
| 是否依赖修改 Checkpointer 内部表结构 | **否** —— 表由上游代码创建，本仓库 DDL 不碰 |
| 新增可执行守卫 | 架构守卫断言：`scripts/sql/` 下的版本化脚本**不得出现** `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` 三个表名 |

实施契约见
[`phase-2.0c-streaming-and-observability.md`](../development/phase-2.0c-streaming-and-observability.md)
§15.3 与同目录票据 `EA-2C0-T01` / `EA-2C0-T08`。

> **原文保留说明** —— 上文原为「待确认 · 非 DDL 阻塞」的挂账段落。
> 保留原文以记录该问题的提出与收口过程（ADR-0031 的修订留痕纪律）。

### 8. 枚举取值清单 【基线】

供第二部分直接落笔，来源精确到行号。

| 枚举 | 取值 | 基线位置 |
|---|---|---|
| Task 状态 | `QUEUED` / `RUNNING` / `WAITING_APPROVAL` / `RETRYING` / `SUCCEEDED` / `FAILED` / `CANCEL_REQUESTED` / `CANCELLED` | §9.1 行 958–966 |
| Run 状态 | `PENDING` / `RUNNING` / `WAITING_APPROVAL` / `SUCCEEDED` / `FAILED` / `CANCELLED` / `LOST` | §9.1 行 975–983 |
| 文档状态 | `UPLOADED` / `PARSING` / `PARSED` / `CHUNKING` / `EMBEDDING` / `INDEXING` / `PUBLISHED` / `FAILED` / `DELETED` | §10.3 行 1178–1188 |
| AgentEvent 类型 | `TASK_CREATED` / `TASK_STARTED` / `TASK_COMPLETED` / `TASK_FAILED` / `TASK_CANCELLED` / `EXECUTION_PROGRESS` / `LLM_STARTED` / `LLM_COMPLETED` / `RETRIEVAL_STARTED` / `RETRIEVAL_COMPLETED` / `TOOL_STARTED` / `TOOL_COMPLETED` / `APPROVAL_REQUIRED` / `APPROVAL_COMPLETED` / `MESSAGE_DELTA` / `MESSAGE_COMPLETED` / `ERROR` | §11.1 行 1295–1313 |
| Outbox 事件类型 | `TASK_CREATED` / `TASK_RECOVERY_REQUESTED` | ADR-0034 D5 · ADR-0044 |
| 风险等级 | `LOW` / `MEDIUM` / `HIGH` / `CRITICAL` | §6.2 行 802–807 |
| 工具错误分类 | `VALIDATION_ERROR` / `AUTHENTICATION_ERROR` / `PERMISSION_DENIED` / `APPROVAL_REQUIRED` / `RESOURCE_NOT_FOUND` / `RATE_LIMITED` / `TIMEOUT` / `UPSTREAM_ERROR` / `INTERNAL_ERROR` | ADR-0010 |
| Worker Pool 类型 | `agent` / `tool` / `rag` / `maintenance` | §9.3 行 999–1007 |
| 工具类型 | `BUILTIN` / `REST` / `MCP` / `KNOWLEDGE` / `ASYNC` | §5.5 行 730–736 |

### 9. Phase 0.2B 初始 DDL 范围与脚本目录约定

> **编号说明**：本节的 `9.x` 是**本文档内部**编号，与基线章节号无关。本文各处形如「基线 §9.1」「基线 §13.4」的引用均指**架构基线文档**的章节；形如「§2.7 模式二」「§9.1」的引用均指**本文档**的章节。

#### 9.1 表数量口径

| 项 | 数量 | 说明 |
|---|---|---|
| 本文档定义的表 | **43 张** | 与基线 §13.2 ~ §13.6 的表清单一致（见附录 B；Phase 2.0 前置新增 `runtime.execution_checkpoint_run_ref`） |
| 初始 DDL 创建的表 | **42 张** | `app.skill_definition` 有意缺省 |

**`app.skill_definition` 延后至 Phase 4**：【已裁决 · ADR-0017 六】基线 §13.3 行 1461 标注该表为「**后续**」，`CLAUDE.md` §7 明确第一阶段只定义接口、不实现全部功能 —— 故本轮**只定结构、不落 DDL**，待 Phase 4 业务 Tool 系统与 Skill 体系一并落地时，再通过**版本化 SQL 脚本增量**补建（不改 `init_db.sql`）。

**本表不从本文档删除** —— 表结构设计（§2.5.10）依然有效并保留在 42 张表清单中；`init_db.sql` 需**显式注释**说明该表是**有意缺省**，而非遗漏。

#### 9.2 SQL 文件目录约定

以 `CLAUDE.md` §7、ADR-0013、ADR-0015 默认项 8 为准，SQL 脚本位于**仓库根目录下的 `scripts/`**，**不是** `backend/scripts/`（ADR-0013 已将后端工程下沉至 `backend/`，脚本目录不在其后端工程内）。

```
enterprise-agent/
├── scripts/
│   ├── init_db.sql            # 初始化入口：建库检查 → 建 5 个 Schema → 按序 \i 版本化脚本
│   ├── dev_reset_db.sql       # 破坏性重置：DROP SCHEMA ... CASCADE 后重建（开发期专用）
│   └── sql/
│       └── V0001__initial_schema.sql
├── backend/
├── docs/
└── CLAUDE.md
```

**执行方式**：ADR-0015 默认项 8 定下「入口与 DDL 分离」—— `init_db.sql` 通过 psql 的 `\ir` 元命令引入 `scripts/sql/VNNNN__*.sql`，承载完整 DDL。因此脚本必须以 **psql** 执行：

```bash
psql -f scripts/init_db.sql
```

**不得**把 `init_db.sql` 当作普通 SQL 交给 SQLAlchemy 或其他 SQL 执行器 —— `\ir` 是 psql 客户端元命令，非 psql 客户端不识别，会静默跳过被引入的版本化脚本。

> `\ir` 的路径相对**脚本自身所在目录**解析（`\i` 才是相对当前工作目录），因此入口脚本从任意工作目录执行都能正确定位版本化脚本。

#### 9.3 UUIDv7 的实现事项（工程层面，非架构决策）

| 项 | 现状 | 处理阶段 |
|---|---|---|
| Python 版本 | 3.11（`CLAUDE.md` §2） | — |
| 标准库 `uuid.uuid7()` | **3.14 才引入**，3.11 不可用 | 依赖清单与 UUID 生成实现阶段 |
| PostgreSQL 原生 `uuid7()` | 需 **PG 18** | 依赖清单阶段（取决于目标 PG 版本） |
| 结论 | 「应用层生成 UUIDv7」需引入第三方库或由本仓库实现生成逻辑 | 本轮**不添加依赖、不修改 `pyproject.toml`** |

此项属**依赖选型**，不属架构决策（【已裁决】ADR-0015 一的实现约束）。DDL 层面不受影响 —— 主键列类型恒为 `uuid`，值的生成方式与 DDL 解耦。

#### 9.4 遗留开放事项（均不阻塞 DDL）

| 项 | 具体问题 | 涉及表 / 字段 | 可选方案 | 是否阻塞 DDL | 说明 |
|---|---|---|---|---|---|
| 目录类表 `status` 取值 | `app` 侧目录与配置类表的 `status` 取值集合 | `app.model_provider` / `model_config` / `prompt_template` / `tool_permission` / `knowledge_permission` / `knowledge_base` 的 `status` | ① `ACTIVE`/`DISABLED`（本设计按 §2.7 模式五 推导）；② 统一改用 `DRAFT`/`PUBLISHED`/`ARCHIVED`；③ 不加 `CHECK` 约束 | **否** | ADR-0015 ~ ADR-0019 未逐列规定；本设计按 ADR-0016 六 已裁决的 `iam` 侧同类状态位**推导**，属【推导】而非正式决策。DDL 的 `CHECK` 不改变其推导属性，若后续裁决另有取值，只需改 `CHECK` 约束 |
| `app.skill_definition.status` 取值 | 该表用了第三套取值 `DRAFT`/`ACTIVE`/`DISABLED`，与 §2.7 模式五的两套均不同 | `app.skill_definition.status` | ① 保留第三套；② 归入 `DRAFT`/`PUBLISHED`/`ARCHIVED`；③ 归入 `ACTIVE`/`DISABLED` | **否** | 该表**不落** Phase 0.2B DDL（ADR-0017 六），取值可延后至 Phase 4 随 Skill 体系一并确认 |
| `knowledge.knowledge_base` 切片参数默认值 | `chunk_size` / `chunk_overlap` 的默认值未定 | `app.knowledge_base.chunk_size` / `chunk_overlap` | ① 沿用 MinerU / 常用切分器默认值；② 由租户显式配置 | **否** | 基线 §10.4 只给检索参数；§2.6 A9 已定为**延后至 Phase 5**。两列可空，不影响建表 |
| Checkpointer 测试隔离方式 | 测试之间如何隔离 LangGraph Checkpointer 的数据 | 不涉及本 41 张表（Checkpointer 表由 LangGraph 自行管理） | ① 每测试独立 `thread_id` 命名空间；② 每测试独立 Schema / 数据库 | **否** | ✅ **已确认（2026-12-07 · 切片 C 定案）** —— 取**方案 ② 的变体**：**会话级独立临时库**（既有测试机制）+ `checkpointer` 空 Schema 由版本化脚本建、表由上游 `.setup()` 在临时库内建；**不依赖修改 Checkpointer 内部表结构**。裁决见 [ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md) D11 / D13 与 §7 |

上表**前三项**均不构成 DDL 阻塞：前两项只影响 `CHECK` 约束的字面取值（可事后改约束），第三项不涉及建表；**第四项已收口**（见 §7）。

---

## 第二部分 · 逐表设计

**状态**：**42 张表字段级设计完成**（`runtime` 12 / `iam` 7 / `app` 12 / `approval` 4 / `knowledge` 7），全部裁决项已由 ADR-0015 ~ ADR-0019 收敛。**Phase 0.2B 初始 DDL 覆盖 41 张表**（`app.skill_definition` 延后至 Phase 4，见 §9.1）。

顺序与理由：

| 优先级 | Schema | 表数 | 说明 |
|---|---|---|---|
| 1 | `runtime` | 12 | 核心链路（Task / Run / Event / Worker / Outbox） |
| 2 | `iam` | 7 | 结构最简单，先行确定可校准全局约定 |
| 3 | `app` | 12 | 注意 `config_snapshot` 不可变性与 12 张表的职责切分 |
| 4 | `approval` | 4 | 与 `runtime` 的三向关联 |
| 5 | `knowledge` | 7 | 字段可整体后置到 Phase 5，但表清单已定 |

每张表的输出格式：列清单（列名 / 类型 / 可空 / 默认 / 说明 / 来源标注）、主键、外键、唯一约束、索引、状态枚举取值。

### 2.1 `runtime` Schema

覆盖基线 §13.4 的 12 张表。贯穿本节的三条硬约束：

- 同一 Session 同一时刻只允许一个活动 Run（基线 §9.2 行 987）
- Task 重试时 Task ID 不变，创建新 Run，`attempt` 递增（基线 §9.1 行 973）
- 关键状态写入必须校验 `fencing_token`（基线 §9.5 行 1100）

---

#### 2.1.1 `runtime.agent_session`

**职责**：一段持续对话，对应一个 LangGraph `thread_id`（基线 §9.1 行 948–952、§13.4）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | 租户隔离 | 【已裁决】ADR-0015 二 |
| `thread_id` | `uuid` | NOT NULL | — | LangGraph thread_id | 【基线】§9.1 行 950；【已裁决】ADR-0015 默认项 4 |
| `title` | `text` | 可空 | — | 会话标题，供会话列表展示 | 【推导】Phase 1 前端有会话列表 |
| `created_by` | `uuid` | 可空 | — | 会话创建者 → `iam.user.id` | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |

- **主键**：`id`
- **外键**：`tenant_id` → `iam.tenant.id`；`created_by` → `iam.user.id`
- **唯一约束**：`thread_id` 唯一（基线 §13.7 行 1526，ADR-0007）
- **索引**：`(tenant_id, created_at DESC)` —— 会话列表按租户 + 时间倒序

**说明**：基线未给 Session 定义状态字段（§9.1 只定义了 Task 与 Run 状态），故本表不设 `status`。【已裁决 · §2.2 R14】亦**不新增**归档 / 软删除字段 —— 删除语义统一用状态位表达，会话清理走维护任务。

---

#### 2.1.2 `runtime.agent_message`

**职责**：消息历史（基线 §13.4）。PostgreSQL 是消息历史事实来源（`CLAUDE.md` §4 红线 5）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【已裁决】ADR-0015 二 |
| `session_id` | `uuid` | NOT NULL | — | → `runtime.agent_session.id` | 【推导】 |
| `task_id` | `uuid` | 可空 | — | → `runtime.agent_task.id`；助手消息归属 Task | 【已裁决】§2.2 R3 |
| `run_id` | `uuid` | 可空 | — | → `runtime.agent_run.id` | 【已裁决】§2.2 R3 |
| `seq` | `int` | NOT NULL | — | Session 内消息序号 | 【已裁决】§2.2 R2 |
| `role` | `text` | NOT NULL | — | `user` / `assistant` / `system` / `tool` | 【已裁决】§2.2 R1 |
| `content` | `text` | NOT NULL | — | 消息正文 | 【推导】 |
| `metadata` | `jsonb` | 可空 | — | 附件、引用、工具关联等 | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |

- **唯一约束**：`(session_id, seq)` —— 【已裁决】§2.2 R2（消息在会话内必须有序且可稳定补发）
- **索引**：`(session_id, seq)`（被唯一约束覆盖）、`(tenant_id, created_at DESC)`

**已裁决 · ADR-0019 六**：

1. `role` 取值 —— `user` / `assistant` / `system` / `tool`（面向业务语义）；应用层负责与 LangGraph 的 `human` / `ai` / `tool` / `system` 映射；
2. `seq` 作用域 —— **Session 内**单调递增（与 `agent_event` 的 Task 内 `seq` 不同层级，勿混淆）；
3. `task_id` / `run_id` 均为可空；助手消息必须有 `task_id`，由应用层保证。

---

#### 2.1.3 `runtime.agent_task`

**职责**：用户提交的一次业务任务（基线 §9.1 行 954–956、§13.4）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【已裁决】ADR-0015 二 |
| `session_id` | `uuid` | NOT NULL | — | → `runtime.agent_session.id` | 【推导】 |
| `user_id` | `uuid` | NOT NULL | — | 提交者 → `iam.user.id` | 【推导】 |
| `status` | `text` | NOT NULL | `'QUEUED'` | 取值见 §1.8（8 种） | 【基线】§9.1 行 958–966 |
| `input` | `jsonb` | NOT NULL | — | 用户提交的原始内容与附件 | 【推导】 |
| `config_snapshot_id` | `uuid` | NOT NULL | — | → `app.config_snapshot.id`；Task 创建时确定本次执行所用配置版本 | 【基线】§12.2 行 1388 |
| `error_code` | `text` | 可空 | — | 终态失败原因码（统一错误分类枚举） | 【已裁决】§2.2 R6 |
| `error_message` | `text` | 可空 | — | 面向用户的失败说明 | 【已裁决】§2.2 R6 |
| `idempotency_key` | `text` | 可空 | — | Task 业务幂等键；`NULL` 表示不参与去重 | 【已裁决】ADR-0035 D1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |
| `completed_at` | `timestamptz` | 可空 | — | 终态时刻 | 【推导】 |

- **唯一约束**：`(tenant_id, idempotency_key)` —— Task 业务幂等键（【已裁决】ADR-0035 D5）
- **索引**：
  - `(status, updated_at)` —— Scheduler 扫描超时的 RUNNING Task（基线 §9.6 行 1107）
  - `(tenant_id, created_at DESC)` —— 任务列表
  - `(session_id, created_at)` —— 会话内任务顺序
  - `(tenant_id, idempotency_key)` —— 幂等查询（先查命中即返回）

**说明**：Task **不含** `attempt` 列 —— `attempt` 属 Run 级（基线 §9.1 行 973、`CLAUDE.md` §5.2）。

**幂等键列可空** —— PostgreSQL 的唯一约束**视多个 `NULL` 互不相同**，
因此「没有幂等键的 Task」（系统内部创建、种子数据）**不参与去重**，
且多个这样的 Task 可以共存（【已裁决】ADR-0035 D1）。

---

#### 2.1.4 `runtime.agent_run`

**职责**：Task 的一次实际执行尝试（基线 §9.1 行 969–973、§13.4）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【已裁决】ADR-0015 二 |
| `task_id` | `uuid` | NOT NULL | — | → `runtime.agent_task.id` | 【推导】 |
| `attempt` | `int` | NOT NULL | `1` | 执行尝试序号，递增 | 【基线】§9.1 行 973 |
| `status` | `text` | NOT NULL | `'PENDING'` | 取值见 §1.8（7 种） | 【基线】§9.1 行 975–983 |
| `worker_id` | `uuid` | 可空 | — | → `runtime.worker.id`；执行该 Run 的 Worker | 【推导】 |
| `config_revision_id` | `uuid` | 可空 | — | → `app.config_revision.id`；本次 Run 实际使用的配置修订 | 【基线】§12.2 行 1398 |
| `error_code` | `text` | 可空 | — | 统一错误分类枚举 | 【已裁决】§2.2 R6 |
| `error_message` | `text` | 可空 | — | 面向用户的失败说明 | 【已裁决】§2.2 R6 |
| `started_at` | `timestamptz` | 可空 | — | | 【推导】 |
| `finished_at` | `timestamptz` | 可空 | — | | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |

- **唯一约束**：`(task_id, attempt)` —— 基线 §13.7 行 1524 明确要求
- **索引**：`(status, updated_at)` —— 恢复扫描（§9.6 行 1110–1111）；`(worker_id)`；`(task_id, attempt DESC)`

**说明**：Run 状态**不含** `CANCEL_REQUESTED`（基线 §9.1 行 975–983），该状态仅属 Task。

---

#### 2.1.5 `runtime.agent_task_context`

**职责**：持久化的**任务级结构化上下文**（基线 §13.4）。与基线 §四 的 Harness 内存态上下文**分离**（ADR-0015 四）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【已裁决】ADR-0015 二 |
| `task_id` | `uuid` | NOT NULL | — | → `runtime.agent_task.id`；**1:N** 关系 | 【已裁决】§2.2 R4 |
| `context_type` | `text` | NOT NULL | — | `slot` / `tool_result` / `citation` | 【已裁决】ADR-0015 四 |
| `content` | `jsonb` | NOT NULL | — | 结构化内容 | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

**已裁决的边界**（ADR-0015 四）：

- 基线 §四 的 Context Builder / Token Estimator / Compressor / Pruner 属 **Harness 内存态**，**不落此表**；
- 本表存储**跨 Run 可复用、需持久化的任务级结构化数据**，用于 Run 恢复时重建任务上下文；
- 排除「运行时装载上下文的持久化快照」定位 —— 该定位与 LangGraph Checkpointer 的 Graph State 存在内容重叠，逼近 `CLAUDE.md` §5.3「不重复保存 Graph State」的相邻红线。

**索引**：`(task_id, context_type)`

**关系裁决【已裁决 · §2.2 R4】**：本表与 `runtime.agent_task` 是 **1:N** —— 同一 Task 可有多个不同 `context_type` 的上下文条目。因此 `task_id` 上**不建**唯一约束；「同一 Task 内同一 `context_type` 是否唯一」未由 ADR 规定，本设计**不附加**该约束。

---

#### 2.1.6 `runtime.agent_event`

**职责**：统一 AgentEvent，PostgreSQL 是事件事实来源（基线 §11.2 行 1317–1341、§13.4）。

本表是 42 张表中**唯一有基线字段级定义**的表，直接回收。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【基线】§11.2 行 1327 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【基线】§11.2 行 1328 |
| `session_id` | `uuid` | NOT NULL | — | → `runtime.agent_session.id` | 【基线】§11.2 行 1329 |
| `task_id` | `uuid` | NOT NULL | — | → `runtime.agent_task.id` | 【基线】§11.2 行 1330 |
| `run_id` | `uuid` | 可空 | — | → `runtime.agent_run.id`；Task 级事件无 Run | 【基线】§11.2 行 1331 + 【推导】可空 |
| `seq` | `int` | NOT NULL | — | Task 内单调递增 | 【基线】§11.2 行 1332、1341 |
| `event_type` | `text` | NOT NULL | — | 取值见 §1.8（17 种） | 【基线】§11.2 行 1333 |
| `payload` | `jsonb` | 可空 | — | 事件载荷 | 【基线】§11.2 行 1334 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【基线】§11.2 行 1335 |

- **唯一约束**：`(task_id, seq)` —— 基线 §11.2 行 1337–1339（此处为**硬性**表述；§13.7 行 1525 用「建议」，规范强度不一致，见 §2.1.12 备注）
- **索引**：
  - `(session_id, task_id, seq)` —— SSE 断线重连按 `seq` 补发缺失事件（基线 §11.3 行 1361–1363）
  - `(run_id, seq)` —— 按 Run 查询事件

**规范强度备注【已裁决 · §2.2 R13】**：基线 §11.2 行 1337 写「唯一约束：`(task_id, seq)`」为硬性要求；§13.7 行 1525 原写「建议：`(task_id, seq)` 唯一」。裁决以 §11.2 为准，**基线 §13.7 已回写**为正式约束 —— 两处规范强度现已一致。

---

#### 2.1.7 `runtime.worker`

**职责**：Worker 注册与状态（基线 §13.4）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `pool_type` | `text` | NOT NULL | — | `agent` / `tool` / `rag` / `maintenance` | 【基线】§9.3 行 999–1007 |
| `instance_id` | `text` | NOT NULL | — | 实例唯一标识（容器名 + 进程） | 【推导】 |
| `hostname` | `text` | 可空 | — | | 【推导】 |
| `status` | `text` | NOT NULL | `'IDLE'` | `IDLE` / `BUSY` / `DRAINING` / `LOST` | 【已裁决】§2.2 R7 |
| `max_concurrency` | `int` | 可空 | — | 最大并发数 | 【基线】§9.3 行 1032 |
| `capabilities` | `jsonb` | 可空 | — | 能力声明（支持的模型、工具等） | 【推导】 |
| `started_at` | `timestamptz` | NOT NULL | `now()` | 进程启动时刻 | 【推导】 |
| `last_heartbeat_at` | `timestamptz` | NOT NULL | `now()` | 最近心跳 | 【基线】§9.3 行 1093、§9.6 行 1108 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |

- **唯一约束**：`instance_id`
- **索引**：`(last_heartbeat_at)` —— 判定 Worker Heartbeat 过期（基线 §9.6 行 1108）；`(pool_type, status)`

**已裁决 · §2.2 R7**：`status` 取值 `IDLE` / `BUSY` / `DRAINING`（优雅下线）/ `LOST`。基线只给了 Pool 类型，未给 Worker 自身状态 —— 本裁决补齐。

**说明**：本表**不设** `tenant_id` —— Worker 是平台级资源，非租户业务数据。

---

#### 2.1.8 `runtime.worker_lease`

**职责**：Worker Lease，标识 Worker 在一段时间内持有执行权（基线 §9.5 行 1090–1102、§13.4）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【已裁决】ADR-0015 二 |
| `worker_id` | `uuid` | NOT NULL | — | → `runtime.worker.id` | 【推导】 |
| `task_id` | `uuid` | NOT NULL | — | → `runtime.agent_task.id` | 【推导】 |
| `run_id` | `uuid` | 可空 | — | → `runtime.agent_run.id` | 【推导】 |
| `fencing_token` | `bigint` | NOT NULL | — | 递增令牌，防止失效 Worker 写入 | 【基线】§9.5 行 1096–1100 |
| `heartbeat_at` | `timestamptz` | NOT NULL | `now()` | 最近续约时刻 | 【基线】§9.5 行 1094 |
| `expires_at` | `timestamptz` | NOT NULL | — | Lease 到期时刻 | 【基线】§9.5 行 1093 |
| `acquired_at` | `timestamptz` | NOT NULL | `now()` | 获取时刻 | 【推导】 |
| `released_at` | `timestamptz` | 可空 | — | 释放时刻；为空表示仍持有 | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |

- **唯一约束**：`(worker_id, fencing_token)`
- **索引**：
  - `(task_id) WHERE released_at IS NULL` —— 查当前有效 Lease
  - `(expires_at) WHERE released_at IS NULL` —— Lease 失效扫描（基线 §9.6 行 1109）
- **写入约束**：所有关键状态写入必须以 `WHERE fencing_token = :current` 原子条件更新，受影响行数为 0 即判定失效（基线 §9.5 行 1100–1102；`agent-runtime-development` SKILL 行 169）

**`fencing_token` 分配机制 【已裁决 · ADR-0015 三，承接 ADR-0019 四】**：由 **PostgreSQL 全局序列**分配，`bigint`，全局单调递增。

理由：全局序列使任意两个 token 可直接比较新旧 —— 失效 Worker 与新 Worker 的写入裁决依赖此比较（`CLAUDE.md` §5.9）；per-worker 自增方案下跨 Worker 的 token 不可比，需额外列补足。分配不产生读-改-写竞争，无事务锁，满足 `agent-runtime-development` SKILL 行 174「token 递增需数据库序列或等价机制，不得靠读-改-写」。

---

#### 2.1.9 `runtime.session_lock`

**职责**：Session 执行锁，保证同一 Session 同一时刻只有一个活动 Run（基线 §9.2 行 985–993、§13.4）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【已裁决】ADR-0015 二 |
| `session_id` | `uuid` | NOT NULL | — | → `runtime.agent_session.id` | 【推导】 |
| `task_id` | `uuid` | 可空 | — | → `runtime.agent_task.id` | 【推导】 |
| `run_id` | `uuid` | 可空 | — | → `runtime.agent_run.id` | 【推导】 |
| `fencing_token` | `bigint` | 可空 | — | 锁的持有令牌 | 【推导】 |
| `acquired_at` | `timestamptz` | NOT NULL | `now()` | | 【推导】 |
| `expires_at` | `timestamptz` | NOT NULL | — | 锁的过期时刻 | 【推导】 |
| `released_at` | `timestamptz` | 可空 | — | 释放时刻 | 【推导】 |

- **唯一约束**：**部分唯一索引** `UNIQUE (session_id) WHERE released_at IS NULL` —— 以数据库约束直接实现「一个 Session 一个活动 Run」，不依赖应用层检查（【已裁决】ADR-0019 三）
- **索引**：`(expires_at) WHERE released_at IS NULL` —— 过期锁清理

**说明**：基线 §9.2 行 991–993 明确「不能只依赖 Redis Lock 实现最终并发安全」，本表即 PostgreSQL 侧的最终约束。**不依赖 Redis。**

---

#### 2.1.10 `runtime.outbox_event`

**职责**：事务发件箱（基线 §14.1 行 1555–1584、§13.4）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键；**唯一事件 ID** | 【基线】§13.7 行 1531 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【已裁决】ADR-0015 二 |
| `aggregate_type` | `text` | NOT NULL | — | 聚合根类型（`task` / `run` / …） | 【推导】 |
| `aggregate_id` | `uuid` | NOT NULL | — | 聚合根 ID | 【推导】 |
| `event_type` | `text` | NOT NULL | — | 事件类型（取值见 §8「Outbox 事件类型」） | 【已裁决】ADR-0034 D5 |
| `routing_key` | `text` | NOT NULL | — | 目标 RabbitMQ 队列（`agent.queue` / `tool.queue` / `rag.queue` / `maintenance.queue`） | 【基线】§9.3 行 1010–1027 |
| `payload` | `jsonb` | NOT NULL | — | 消息载荷（**契约的序列化结果**，非裸 dict） | 【已裁决】ADR-0029 D2 |
| `idempotency_key` | `text` | 可空 | — | 业务幂等键；非空时受部分唯一索引约束 | 【已裁决】ADR-0034 D5 |
| `message_version` | `smallint` | NOT NULL | `1` | 消息契约版本号 | 【已裁决】ADR-0034 D5 |
| `status` | `text` | NOT NULL | `'PENDING'` | `PENDING` / `PUBLISHED` / `FAILED` / `RETRYING` | 【已裁决】§2.2 R9 · ADR-0045 |
| `publish_attempt` | `int` | NOT NULL | `0` | 发布尝试次数（**累计投递次数**，含成功那次） | 【已裁决】ADR-0045 |
| `next_attempt_at` | `timestamptz` | 可空 | — | 下次可领取时刻（退避调度依据）；空 = 不参与退避调度 | 【已裁决】ADR-0045 |
| `last_error` | `text` | 可空 | — | 最近一次发布失败原因 | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |
| `published_at` | `timestamptz` | 可空 | — | 发布成功时刻 | 【基线】§14.1 行 1579 |

- **唯一约束**：**部分唯一索引** `UNIQUE (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL` —— 同一租户下同一业务键只登记一条 Outbox 事件（【已裁决】ADR-0034 D5）；谓词把「不提供业务键」的行排除在外
- **索引**：**(部分)** `WHERE published_at IS NULL` ON `(created_at)` —— Outbox Publisher 的扫描路径（基线 §14.1 行 1573–1579）
- **写入约束**：Outbox 插入必须与业务状态更新在同一事务内（基线 §14.1 行 1563–1571）

**已裁决 · §2.2 R9**：**保留** `status`。显式状态便于区分「永久失败」与「待重试」，`published_at` 仅表示是否已成功发布。

**已裁决 · ADR-0034 D5**：`event_type` 由**自由 Text** 收敛为 **CHECK 枚举**（取值清单与 `runtime.messaging.contracts.OutboxEventType` **逐字、含顺序**一致，枚举是唯一来源）；新增 `idempotency_key` + `message_version` 两列，落库脚本 `scripts/sql/V0003__outbox_event_idempotency_and_contract.sql`。

---

#### 2.1.11 `runtime.tool_execution`

**职责**：工具执行记录与审计（基线 §5.6 行 742–755、§13.4）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键；同时作为审批请求关联的 Tool Call 标识 | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【已裁决】ADR-0015 二 |
| `task_id` | `uuid` | NOT NULL | — | → `runtime.agent_task.id` | 【基线】§6.4 行 845 |
| `run_id` | `uuid` | NOT NULL | — | → `runtime.agent_run.id` | 【基线】§6.4 行 845 |
| `tool_name` | `text` | NOT NULL | — | 工具标识 | 【推导】 |
| `tool_revision_id` | `uuid` | 可空 | — | → `app.tool_revision.id`；执行时实际使用的工具修订 | 【已裁决】§2.2 R10 |
| `idempotency_key` | `text` | NOT NULL | — | **业务幂等键** | 【基线】§13.7 行 1530、§5.6 行 746 |
| `arguments` | `jsonb` | 可空 | — | 调用参数；**敏感参数须脱敏后存储** | 【基线】§5.6 行 753 |
| `status` | `text` | NOT NULL | — | `PENDING` / `RUNNING` / `SUCCEEDED` / `FAILED` / `TIMEOUT` / `REJECTED` | 【已裁决】§2.2 R11 |
| `result` | `jsonb` | 可空 | — | 标准化后的执行结果（`ToolResult.data`） | 【基线】§5.7 行 761–768 |
| `error_code` | `text` | 可空 | — | `ToolError.code` | 【基线】ADR-0010 |
| `error_category` | `text` | 可空 | — | `ToolError.category`（九类枚举） | 【基线】ADR-0010 |
| `error_message` | `text` | 可空 | — | **面向 Agent 的**安全错误信息 | 【基线】§5.7 行 776 |
| `error_details` | `jsonb` | 可空 | — | 内部诊断信息，**不得返回给 LLM**；写入前经脱敏器过滤，**不存完整堆栈** | 【基线】§5.7 行 778 + ADR-0019 五 |
| `duration_ms` | `int` | 可空 | — | 执行耗时 | 【基线】§5.7 行 768 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |
| `completed_at` | `timestamptz` | 可空 | — | 完成时刻 | 【推导】 |

- **唯一约束**：`(tenant_id, idempotency_key)` —— 业务幂等的数据库兜底
- **索引**：`(task_id, run_id)`、`(tool_name, created_at DESC)`

**已裁决 · ADR-0019 六**：

1. `tool_revision_id` **保留** —— 记录执行时实际使用的工具修订（`app.tool_revision.id` 主键已定为 `uuid`，跨 Schema 引用无障碍）；
2. `status` 取值 —— `PENDING` / `RUNNING` / `SUCCEEDED` / `FAILED` / `TIMEOUT` / `REJECTED`（`REJECTED` = 审批拒绝）；
3. `error_details` **存储**，写入前须经脱敏器过滤密钥、敏感请求头与内部堆栈，**不存完整堆栈** —— 基线要求的是「不返回给 LLM」，未要求不存储。

---

#### 2.1.12 `runtime.execution_checkpoint_ref`

**职责**：记录 Run 与 Checkpoint 的关联信息及执行元数据（`CLAUDE.md` §5.3、基线 §13.4）。

**红线**：本表**不保存 Graph State**，**不直接修改 LangGraph Checkpointer 内部表结构**（`CLAUDE.md` §5.3）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | | 【已裁决】ADR-0015 二 |
| `task_id` | `uuid` | NOT NULL | — | → `runtime.agent_task.id` | 【推导】 |
| `thread_id` | `uuid` | NOT NULL | — | 与 `agent_session.thread_id` 一致；Checkpointer 的关联键 | 【基线】§5.3 |
| `checkpoint_id` | `text` | NOT NULL | — | LangGraph Checkpointer 的 checkpoint 标识 | 【推导】 |
| `checkpoint_ns` | `text` | 可空 | — | Checkpointer 的 namespace | 【推导】 |
| `metadata` | `jsonb` | 可空 | — | 执行元数据（**非** Graph State） | 【基线】§5.3 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 二 |

- **唯一约束**：`(thread_id, checkpoint_id)`
- **索引**：`(task_id, created_at DESC)` —— 恢复时按 Task 定位最近 Checkpoint（【已裁决】ADR-0036 D1）

**引用与 Run 已解耦**（【已裁决】ADR-0036 D1）—— 本表**不含** `run_id`：
引用行只表达「某个 thread 上的某个 checkpoint 的一次登记」，
「哪个 Run 用了哪个 checkpoint」由 §2.1.13 的关联表承担。

**为什么** —— 故障恢复要为同一个 Task **新建 Run** 并接着旧 Run 的进度继续，
那需要**新 Run 引用旧 Run 写下的 checkpoint**；把 ``run_id`` 写死在引用行上
表达不了「一个 checkpoint 被多个 Run 引用」。

**禁止事项（红线，写入 DDL 注释）**：

- 不得新增存储 Graph State 的列；
- 不得存储凭据、密钥、敏感请求头（`CLAUDE.md` §4 红线 11）；
- Checkpointer 侧的表由 LangGraph 自行管理，本仓库不建不改（基线 §13.1 行 1432、§13.8 行 1546）。

**恢复语义（`CLAUDE.md` §5.3）**：Checkpointer 已写入但引用缺失 → 恢复流程修复引用；引用存在但 Checkpointer 实际状态不存在 → 恢复流程识别并处理；恢复时以 Checkpointer 中实际可用的状态为准。

---

#### 2.1.13 `runtime.execution_checkpoint_run_ref`

**职责**：Checkpoint 引用与 Run 的**关联**（【已裁决】ADR-0036 D1）。

**为什么需要独立表** —— §2.1.12 的引用行只记「某个 thread 上的某个
checkpoint」；「哪个 Run 用了哪个 checkpoint」是**多对多**关系
（一个 checkpoint 可被多个 Run 引用 —— 重试与恢复；一个 Run 可引用多个
checkpoint —— 一次执行的多个节点写入），必须有独立的载体。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键 | 【已裁决】ADR-0015 一 |
| `checkpoint_ref_id` | `uuid` | NOT NULL | — | → `runtime.execution_checkpoint_ref.id` | 【已裁决】ADR-0036 D1 |
| `run_id` | `uuid` | NOT NULL | — | → `runtime.agent_run.id` | 【已裁决】ADR-0036 D1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | 关联关系成立的时刻 | 【已裁决】ADR-0036 D1 |

- **唯一约束**：`(checkpoint_ref_id, run_id)` —— 同一对关系不重复登记
- **索引**：`(run_id)` —— 按 Run 反查引用（恢复协调的主查询路径）；`(checkpoint_ref_id)`

**不冗余 `tenant_id`** —— 租户归属经引用行可达；冗余一列只会带来
「两份租户不一致」的新可能（【已裁决】ADR-0036 D3）。

---

### 2.2 `runtime` Schema 裁决项汇总

**全部 16 项已裁决** —— R1 ~ R14 见 ADR-0019，R15 / R16 见 ADR-0035 / ADR-0036。

| # | 裁决项 | 涉及表 | 结论 | 状态 |
|---|---|---|---|---|
| R1 | `agent_message.role` 取值集合 | `agent_message` | `user` / `assistant` / `system` / `tool`；应用层映射 LangGraph 的 `human`/`ai`/`tool`/`system` | 已裁决 |
| R2 | `agent_message.seq` 作用域 | `agent_message` | **Session 内**单调递增；唯一约束 `(session_id, seq)` | 已裁决 |
| R3 | `agent_message.task_id` / `run_id` 可空性 | `agent_message` | 均可空；助手消息必须有 `task_id`，由应用层保证 —— **该义务已生效**（ADR-0019 R3 修订；见 ADR-0039 D3）：切片 B 已落地但**不拥有**消息落库路径。**2026-12-07 已裁决**（[ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) D4）：**适用范围收窄为「只约束经 Task 执行的助手消息」**（同步路径继续恒为 `NULL`），**生效时点 = Phase 2 切片 E**（端点归属同批裁决；配置快照改由种子路径发布）。**切片 E 已于 2026-12-07 落地（`EA-2E0-T01 ~ T07`）—— R3 自此生效**（经 Task 执行的 assistant 消息**必带** `task_id` / `run_id`；同步路径不变；两列仍为可空） | 已裁决（Phase 1.2 修订；2026-12-07 补记切片 B 落地后的实际状态；2026-12-07 ADR-0041 D4 收窄范围并定案生效时点；2026-12-07 切片 E 落地后标注已生效） |
| R4 | `agent_task_context` 与 `agent_task` 的关系 | `agent_task_context` | **1:N** —— 同一 Task 可有多个不同 `context_type` 条目 | 已裁决 |
| R5 | `agent_task_context` 定位与 `context_type` | `agent_task_context` | 持久化任务级上下文；与基线 §四 Harness 内存态分离 | 已裁决 · ADR-0015 四 |
| R6 | `agent_task` / `agent_run` 错误字段形态 | 2 张表 | `error_code` 取统一错误分类枚举（含 `INTERNAL_ERROR`）；`error_message` 面向用户 | 已裁决 |
| R7 | `worker.status` 取值集合 | `worker` | `IDLE` / `BUSY` / `DRAINING` / `LOST` | 已裁决 |
| R8 | `fencing_token` 分配机制 | `worker_lease` | PostgreSQL 全局序列 | 已裁决 · ADR-0015 三 |
| R9 | `outbox_event.status` 是否保留 | `outbox_event` | **保留**（`PENDING`/`PUBLISHED`/`FAILED`/`RETRYING`）—— **2026-12-08 修订**（[ADR-0045](../adr/0045-outbox-delivery-reliability.md)）：`FAILED` 语义**收窄**为「投递失败**且已达上限、放弃**」；可重试的失败落 `RETRYING` + `next_attempt_at`，到期重投 | 已裁决 · 2026-12-08 ADR-0045 修订 |
| R10 | `tool_execution.tool_revision_id` 是否需要 | `tool_execution` | **保留** | 已裁决 |
| R11 | `tool_execution.status` 取值集合 | `tool_execution` | `PENDING`/`RUNNING`/`SUCCEEDED`/`FAILED`/`TIMEOUT`/`REJECTED` | 已裁决 |
| R12 | `error_details` 存储范围 | `tool_execution` | **存储**，经脱敏器过滤；**不存完整堆栈** | 已裁决 · ADR-0019 五 |
| R13 | `(task_id, seq)` 规范强度 | `agent_event` | 以基线 §11.2 为准；**已回写基线 §13.7** | 已裁决 · 已回写 |
| R14 | `agent_session` 归档 / 软删除字段 | `agent_session` | **不新增** —— 删除语义统一用状态位；清理走维护任务 | 已裁决 |
| R15 | Task 业务幂等键 | `agent_task` | **新增** `idempotency_key`（可空）+ 唯一约束 `(tenant_id, idempotency_key)`；命中返回既有 Task，跨会话复用报冲突 | 已裁决 · ADR-0035 |
| R16 | Checkpoint 引用与 Run 的绑定方式 | `execution_checkpoint_ref` | **解耦** —— 引用行去 `run_id`，Run 关系移到新表 `execution_checkpoint_run_ref`；跨 Run 复用**允许**，跨 Task 复用仍是冲突 | 已裁决 · ADR-0036 |

### 2.3 `iam` Schema

覆盖基线 §13.2 的 7 张表，职责是轻量内置身份体系（`CLAUDE.md` §5.1）。

**贯穿本节的三条约定**：

1. **角色租户化**（ADR-0015 二）：`iam.role` 唯一约束作用域为 `(tenant_id, code)`；`iam.permission` 是**全局权限码目录**，不带 `tenant_id`；
2. **外部身份走 Adapter**（基线 §13.2 行 1446、`CLAUDE.md` §5.1）：「如果企业已有统一身份认证和权限系统，优先通过 Adapter 接入，不重复建设完整 IAM」—— 故 `iam.user` 同时承载本地登录用户与外部 IdP 用户；
3. **不重复建设**：租户级配置归 `app.agent_config`（基线 §12.1 行 1373–1374「Tenant Configuration」），组织架构主数据见 §2.3.7 的裁决项。

---

#### 2.3.1 `iam.tenant`

**职责**：租户信息（基线 §13.2 行 1438）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `code` | `varchar(64)` | NOT NULL | — | 租户编码，租户唯一标识 | 【已裁决】§2.4 I10 |
| `name` | `varchar(128)` | NOT NULL | — | 租户名称 | 【推导】 |
| `status` | `text` | NOT NULL | `'ACTIVE'` | `ACTIVE` / `DISABLED` | 【已裁决】ADR-0016 六 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`code` 唯一 —— 租户编码需全局可读且唯一
- **索引**：无额外需求（表小）

**说明**：本表**不设** `settings` / `config` 列 —— 租户级配置归 `app.agent_config`（基线 §12.1），避免配置双写。

---

#### 2.3.2 `iam.permission`

**职责**：权限定义（基线 §13.2 行 1440）。对应基线 §5.4 行 702–707 的 **Application Permission** 层（能力开通 / 工具类别 / 知识库访问）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `code` | `varchar(64)` | NOT NULL | — | **主键**；权限码，全局唯一 | 【已裁决】ADR-0015 一（IAM 例外） |
| `name` | `varchar(128)` | NOT NULL | — | 权限名称 | 【推导】 |
| `category` | `text` | NOT NULL | — | `agent` / `knowledge` / `tool` / `admin` | 【已裁决】ADR-0016 二 |
| `description` | `text` | 可空 | — | | 【推导】 |
| `is_system` | `boolean` | NOT NULL | `true` | 系统预置权限，不允许删除 | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`code` 为主键
- **外键**：无 —— 本表是权限码的**定义源头**，被 `iam.role_permission` 引用
- **索引**：`(category)`

**说明**：本表**不带 `tenant_id`** —— 权限码是全局共享目录，租户差异通过 `app.tool_permission` / `app.knowledge_permission` 表达。

**`category` 取值依据**（基线 §5.4 行 702–707 的 Application Permission 四项能力）：

| 取值 | 对应基线能力 |
|---|---|
| `agent` | 用户是否允许使用 Enterprise Agent |
| `knowledge` | 是否允许访问指定知识库 |
| `tool` | 是否允许使用指定工具类别 |
| `admin` | 管理端能力（基线 §19 Phase 6 管理后台） |

---

#### 2.3.3 `iam.role`

**职责**：角色（基线 §13.2 行 1439）。**租户内自定义**（ADR-0015 二）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `code` | `varchar(64)` | NOT NULL | — | 角色编码，**租户内**唯一 | 【已裁决】ADR-0015 二 |
| `name` | `varchar(128)` | NOT NULL | — | 角色名称 | 【推导】 |
| `description` | `text` | 可空 | — | | 【推导】 |
| `status` | `text` | NOT NULL | `'ACTIVE'` | `ACTIVE` / `DISABLED` | 【已裁决】ADR-0016 六 |
| `is_system` | `boolean` | NOT NULL | `false` | 系统预置角色（如租户管理员），不可删除 | 【已裁决】ADR-0016 三 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`(tenant_id, code)` —— 租户内角色编码唯一
- **外键**：`tenant_id` → `iam.tenant.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, status)`

**跨租户一致性约束【已裁决 · ADR-0016 五】**：`role.code` 在不同租户间允许重复，但角色被授予用户时必须同租户 —— 由**应用层写入校验**保证，**不引入数据库触发器**。

---

#### 2.3.4 `iam.user`

**职责**：用户信息（基线 §13.2 行 1439）。承载本地登录用户与外部 IdP 用户（`CLAUDE.md` §5.1 的 IdentityProvider / AuthProvider 适配）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `username` | `varchar(64)` | NOT NULL | — | 登录名，**租户内**唯一 | 【已裁决】ADR-0016 四 |
| `display_name` | `varchar(128)` | NOT NULL | — | 显示名 | 【推导】 |
| `email` | `varchar(255)` | 可空 | — | 邮箱，**租户内**唯一 | 【已裁决】ADR-0016 四 |
| `password_hash` | `text` | 可空 | — | 本地认证口令哈希（argon2 / bcrypt 自带盐） | 【已裁决】ADR-0016 四 |
| `auth_source` | `text` | NOT NULL | `'local'` | `local` / `oidc` / `ldap` | 【已裁决】ADR-0016 四 |
| `external_id` | `varchar(255)` | 可空 | — | 外部 IdP 的 subject 标识 | 【推导】 |
| `status` | `text` | NOT NULL | `'ACTIVE'` | `ACTIVE` / `DISABLED` / `LOCKED` | 【已裁决】ADR-0016 四 |
| `last_login_at` | `timestamptz` | 可空 | — | 最近登录时刻 | 【推导】 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：
  - `(tenant_id, username)`
  - `(tenant_id, email)` —— PostgreSQL 唯一索引允许多个 NULL，`email` 可空不冲突
  - `(tenant_id, auth_source, external_id)` —— 外部 IdP 用户在来源系统内的唯一性
- **外键**：`tenant_id` → `iam.tenant.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, status)`

**`password_hash` 说明**：本列存**不可逆哈希**，非明文。`CLAUDE.md` §4 红线 11 的「凭据不落盘明文」针对的是外部系统凭据（需经 Credential Resolver 解析），本地登录的口令哈希属必要存储，两者不冲突。哈希算法与参数由 `password_hash` 字符串自携带（本期为 `pbkdf2_sha256$<iterations>$<salt>$<hash>`，见 [ADR-0037](../adr/0037-local-authentication-and-token-contract.md) D3）。

**已裁决 · ADR-0016 四**：

1. `auth_source` 取值 —— `local` / `oidc` / `ldap`；
2. `status` 取值 —— `ACTIVE` / `DISABLED` / `LOCKED`；
3. **不设 `is_superuser` 字段** —— 避免与「角色 + 权限码」形成两套并行授权机制（授权应单一来源，见 `CLAUDE.md` §4 红线 6、7）。平台运维身份用系统预置角色（`is_system = true`）表达。

---

#### 2.3.5 `iam.user_role`

**职责**：用户角色关联（基线 §13.2 行 1441）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `user_id` | `uuid` | NOT NULL | — | 复合主键之一 → `iam.user.id` | 【已裁决】ADR-0016 五 |
| `role_id` | `uuid` | NOT NULL | — | 复合主键之一 → `iam.role.id` | 【已裁决】ADR-0016 五 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id`；冗余列，用于按租户授权查询 | 【已裁决】ADR-0015 二 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **主键**：`(user_id, role_id)` —— 复合主键，天然防重复授权
- **外键**：`user_id` → `iam.user.id`；`role_id` → `iam.role.id`；`tenant_id` → `iam.tenant.id`；`created_by` → `iam.user.id`
- **索引**：`(role_id)`、`(tenant_id, user_id)`

**已裁决 · ADR-0016 五**：主键用**复合键**（无独立 `id`）—— 本表是纯关联表，无独立业务属性，代理键无收益。

**冗余 `tenant_id` 说明（已裁决 · ADR-0016 五）**：理论上可由 `user_id` → `user.tenant_id` 推出。保留冗余列的理由：授权查询高频按租户过滤；未来 PostgreSQL RLS 强化（基线 §13.8 行 1549）需要行级租户标识。代价是写入时须保证与 `user` / `role` 的租户一致 —— 由应用层写入校验保证，不引入触发器。

---

#### 2.3.6 `iam.role_permission`

**职责**：角色权限关联（基线 §13.2 行 1442）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `role_id` | `uuid` | NOT NULL | — | 复合主键之一 → `iam.role.id` | 【已裁决】ADR-0016 五 |
| `permission_code` | `varchar(64)` | NOT NULL | — | 复合主键之一 → `iam.permission.code` | 【已裁决】ADR-0016 五 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id`；冗余列 | 【已裁决】ADR-0015 二 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **主键**：`(role_id, permission_code)`
- **外键**：`role_id` → `iam.role.id`；`permission_code` → `iam.permission.code`；`tenant_id` → `iam.tenant.id`；`created_by` → `iam.user.id`
- **索引**：`(permission_code)`、`(tenant_id, role_id)`

**说明**：本表是唯一以外键引用**文本主键**的表（`iam.permission.code`）—— ADR-0015 一裁定 `iam.permission` 以 `code` 作主键。好处是权限码在授权记录中直接可读，无需 JOIN。

---

#### 2.3.7 `iam.user_department`

**职责**：用户部门范围（基线 §13.2 行 1444）。服务于基线 §5.4 行 722–723 的「部门和组织范围」以及 §10.5 行 1264 的检索过滤依据。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `user_id` | `uuid` | NOT NULL | — | 复合主键之一 → `iam.user.id` | 【已裁决】ADR-0016 五 |
| `department_id` | `varchar(128)` | NOT NULL | — | 复合主键之一；**外部组织架构的部门编码** | 【已裁决】ADR-0016 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id`；冗余列 | 【已裁决】ADR-0015 二 |
| `department_name` | `varchar(128)` | 可空 | — | 部门名称冗余，供展示 | 【已裁决】ADR-0016 七 |
| `is_primary` | `boolean` | NOT NULL | `false` | 是否主部门 | 【已裁决】ADR-0016 七 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **主键**：`(user_id, department_id)`
- **外键**：`user_id` → `iam.user.id`；`tenant_id` → `iam.tenant.id`
- **索引**：`(department_id)`、`(tenant_id, department_id)` —— 按部门反查成员是数据范围过滤的常见路径

---

#### 裁决项 I1 · 部门主数据无对应表 【已裁决 · ADR-0016 一】

**事实**：基线 §13.2（行 1434–1446）列出 7 张 `iam` 表，其中 `iam.user_department` 的职责是「用户部门范围」，但**没有 `iam.department` 表**。`CLAUDE.md` §5.1（行 133）的 IAM 表清单同样不含部门表。而部门维度在基线中被多处依赖：

| 依赖点 | 位置 |
|---|---|
| Target Business System Permission 含「部门和组织范围」 | §5.4 行 722–723 |
| 知识库检索过滤依据含 `department` | §10.5 行 1264 |
| `ExecutionContext` 含 `departments` 字段 | `CLAUDE.md` §5.9 |
| IAM Schema 划分含 `user_department` | §13.2 行 1444 |

**裁决**：**不新增 `iam.department` 表**。`department_id` 使用 `varchar(128)`，存储**外部组织架构（HR / OA / ERP）的部门编码**；`department_name` 作为冗余展示列。

**基线表清单维持 42 张不变**，不修订基线 §13.2。

理由：

1. 基线 §13.2 行 1446 明确「如果企业已有统一身份认证和权限系统，优先通过 Adapter 接入，**不重复建设**完整 IAM」—— 组织架构同理；
2. `ExecutionContext.departments`（`CLAUDE.md` §5.9）是服务端注入的**可信身份信息**，其值本就来自企业既有权限体系，非平台自建；
3. 本地再建一份部门主数据必然与源系统不一致；部门树、跨租户合并、组织调整的同步成本不可控。

**后果**：部门筛选依赖外部部门编码的稳定性。若某租户确无外部组织架构，其部门编码需由该租户的接入方提供 —— 这是 Phase 1 交付的一个前置约定。

### 2.4 `iam` Schema 裁决项汇总

**全部 10 项已裁决 · ADR-0016**。

| # | 裁决项 | 涉及表 | 结论 | 状态 |
|---|---|---|---|---|
| **I1** | 部门主数据无对应表 —— 是否新增 `iam.department` | `iam.user_department` | **不新增**；`department_id` 存外部组织架构编码（`varchar`）；基线表清单维持 42 张 | **已裁决** |
| I2 | `user.auth_source` 取值集合 | `iam.user` | `local` / `oidc` / `ldap` | 已裁决 |
| I3 | `status` 取值集合 | `user` / `role` / `tenant` | `ACTIVE` / `DISABLED`；用户另加 `LOCKED` | 已裁决 |
| I4 | 是否设 `is_superuser` | `iam.user` | **不设** —— 避免两套并行授权机制；运维身份用系统预置角色表达 | 已裁决 |
| I5 | 关联表主键形态 | `user_role` / `role_permission` / `user_department` | 复合主键 | 已裁决 |
| I6 | 关联表冗余 `tenant_id` | 同上 3 张 | **保留**；租户一致性由应用层校验保证，不引入触发器 | 已裁决 |
| I7 | `permission.category` 取值集合 | `iam.permission` | `agent` / `knowledge` / `tool` / `admin` | 已裁决 |
| I8 | `department_name` 冗余列与 `is_primary` | `iam.user_department` | 均保留 | 已裁决 |
| I9 | 跨租户角色授权的数据库级保障 | `iam.user_role` | 应用层校验，**不引入触发器** | 已裁决 |
| I10 | `tenant.code` / `user.username` 唯一作用域 | `iam.tenant` / `iam.user` | 租户内唯一（`tenant.code` 全局唯一） | 已裁决 |

### 2.5 `app` Schema

覆盖基线 §13.3 的 12 张表。`app` 是**配置的事实来源**（`CLAUDE.md` §4 红线 16、§5.4）—— 配置发布后生成不可变快照，运行中的 Task 不因后台配置修改而切换。

**贯穿本节的三条约定**：

1. **凭据只存安全引用**（基线 §12.2 行 1412、`CLAUDE.md` §4 红线 11）：所有 `credential_ref` 列存引用字符串，由 Credential Resolver 解析，**不存明文 API Key**；
2. **配置快照不可变**（`CLAUDE.md` §6.3）：`app.config_snapshot` 无 `updated_at`，内容一经写入不再修改；
3. **主体授权模式**：`tool_permission` 与 `knowledge_permission` 使用同一套「主体三元组 + CHECK」结构，见 §2.7。

---

#### 2.5.1 `app.agent_config`

**职责**：Agent 配置 —— 可版本化配置的**定义主体**（基线 §13.3 行 1452、§12.1 行 1371–1384）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | 可空 | — | → `iam.tenant.id`；**NULL 表示全局配置** | 【推导】§12.1「Global Configuration」 |
| `scope` | `text` | NOT NULL | — | `GLOBAL` / `TENANT` | 【已裁决】§2.6 A6 |
| `config_type` | `text` | NOT NULL | — | 配置类型，见下方枚举 | 【推导】§12.1 行 1373–1384 |
| `name` | `varchar(128)` | NOT NULL | — | 配置名称 | 【推导】 |
| `current_revision_id` | `uuid` | 可空 | — | → `app.config_revision.id`；当前生效修订 | 【推导】§12.2 行 1390 |
| `status` | `text` | NOT NULL | `'DRAFT'` | `DRAFT` / `PUBLISHED` / `ARCHIVED` | 【已裁决】ADR-0017 七 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：**成对部分唯一索引**（见 §2.7 模式一；【已裁决】ADR-0017 二）
  - `UNIQUE (config_type, name) WHERE tenant_id IS NULL`
  - `UNIQUE (tenant_id, config_type, name) WHERE tenant_id IS NOT NULL`
- **外键**：`tenant_id` → `iam.tenant.id`；`current_revision_id` → `app.config_revision.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, config_type)`、`(status)`

**`config_type` 取值**（对应基线 §12.1 行 1373–1384 的十类配置范围中的**后 8 类**；基线的 Global Configuration / Tenant Configuration 两类由 `scope` 列表达，见上表 `scope` 行 ——【已裁决】§2.6 A6）：

| 取值 | 基线对应 |
|---|---|
| `AGENT_RUNTIME` | Agent Runtime Configuration |
| `MODEL` | Model Configuration |
| `PROMPT` | Prompt Configuration |
| `TOOL` | Tool Configuration |
| `KNOWLEDGE` | Knowledge Configuration |
| `CONTEXT_POLICY` | Context Policy |
| `RISK_POLICY` | Risk Policy |
| `CONCURRENCY_POLICY` | Concurrency Policy |

---

#### 2.5.2 `app.config_revision`

**职责**：配置修订 —— 某配置的某个版本（基线 §13.3 行 1453、§12.2 行 1394–1398）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `config_id` | `uuid` | NOT NULL | — | → `app.agent_config.id` | 【推导】 |
| `revision_no` | `int` | NOT NULL | — | 修订号，递增 | 【推导】 |
| `config_content` | `jsonb` | NOT NULL | — | 配置内容 | 【基线】§12.2 行 1406 |
| `content_hash` | `varchar(64)` | 可空 | — | 内容摘要，用于快照一致性校验 | 【已裁决】§2.6 A10 |
| `status` | `text` | NOT NULL | `'DRAFT'` | `DRAFT` / `PUBLISHED` / `ARCHIVED` | 【已裁决】ADR-0017 七 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【基线】§12.2 行 1408 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【基线】§12.2 行 1409 |
| `published_at` | `timestamptz` | 可空 | — | 发布时刻 | 【基线】§12.2 行 1410 |

- **唯一约束**：`(config_id, revision_no)`
- **外键**：`config_id` → `app.agent_config.id`；`created_by` → `iam.user.id`
- **索引**：`(config_id, revision_no DESC)` —— 取最新修订

**与基线 §12.2「配置记录」字段清单的映射**：基线行 1400–1410 列出 `config_id`、`tenant_id`、`config_type`、`config_version`、`config_content`、`status`、`created_by`、`created_at`、`published_at`。该清单是**跨表的联合视图**，不是单表结构：

| 基线字段 | 实际落位 |
|---|---|
| `config_id` | `config_revision.config_id` |
| `tenant_id` | `agent_config.tenant_id` |
| `config_type` | `agent_config.config_type` |
| `config_version` | `config_revision.revision_no` |
| `config_content` | `config_revision.config_content` |
| `status` / `created_by` / `created_at` / `published_at` | `config_revision` 同名列 |

---

#### 2.5.3 `app.config_snapshot`

**职责**：不可变配置快照（基线 §13.3 行 1454、§12.2 行 1388–1390）。**Task 创建时确定本次执行所使用的配置版本**。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id`；快照总是绑定租户 | 【推导】Task 绑定租户 |
| `config_id` | `uuid` | NOT NULL | — | → `app.agent_config.id` | 【推导】 |
| `revision_id` | `uuid` | NOT NULL | — | → `app.config_revision.id`；快照来源修订 | 【推导】 |
| `config_version` | `int` | NOT NULL | — | 快照对应的配置版本号 | 【基线】§12.2 行 1405 |
| `config_content` | `jsonb` | NOT NULL | — | 冻结的配置内容 | 【基线】§12.2 行 1406 |
| `content_hash` | `varchar(64)` | NOT NULL | — | 内容摘要 | 【推导】 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【基线】§12.2 行 1408 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【基线】§12.2 行 1409 |
| `published_at` | `timestamptz` | 可空 | — | | 【基线】§12.2 行 1410 |

- **唯一约束**：`(config_id, revision_id, tenant_id)`
- **外键**：`tenant_id` → `iam.tenant.id`；`config_id` → `app.agent_config.id`；`revision_id` → `app.config_revision.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, created_at DESC)` —— 按租户查最近快照
- **无 `updated_at`** —— 快照不可变（`CLAUDE.md` §6.3「配置快照不可变」）

**引用方**：`runtime.agent_task.config_snapshot_id` → 本表；`runtime.agent_run.config_revision_id` → `app.config_revision`。

---

#### 2.5.4 `app.model_provider`

**职责**：模型供应商（基线 §13.3 行 1455）。**全局共享目录，不携带 `tenant_id`**（ADR-0015 二）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `code` | `varchar(64)` | NOT NULL | — | 供应商编码，唯一 | 【推导】 |
| `name` | `varchar(128)` | NOT NULL | — | 供应商名称 | 【推导】 |
| `provider_type` | `text` | NOT NULL | — | `OPENAI` / `ANTHROPIC` / `OLLAMA` / `QWEN` / `AZURE` / `OTHER` | 【推导】§15.1 |
| `api_style` | `text` | NOT NULL | — | 协议形态：`OPENAI_COMPATIBLE` / `ANTHROPIC` / `OLLAMA` | 【推导】§15.1 |
| `base_url` | `varchar(512)` | 可空 | — | 服务地址 | 【推导】 |
| `credential_ref` | `varchar(255)` | 可空 | — | **安全引用**，由 Credential Resolver 解析 | 【基线】§12.2 行 1412 |
| `is_embedding_provider` | `boolean` | NOT NULL | `false` | 是否可作为 Embedding 供应商（基线 §10.1 用 Ollama + Qwen3-Embedding） | 【基线】§10.1 行 1137 |
| `status` | `text` | NOT NULL | `'ACTIVE'` | `ACTIVE` / `DISABLED` | 【推导】见 §2.7 模式五 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`code`
- **索引**：`(provider_type)`

---

#### 2.5.5 `app.model_config`

**职责**：模型配置（基线 §13.3 行 1456）。租户级。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `provider_id` | `uuid` | NOT NULL | — | → `app.model_provider.id` | 【推导】 |
| `model_name` | `varchar(128)` | NOT NULL | — | 模型标识（部署名） | 【推导】 |
| `display_name` | `varchar(128)` | 可空 | — | 展示名 | 【推导】 |
| `context_window` | `int` | 可空 | — | 上下文窗口上限（供 Token Estimator 用） | 【基线】§4.2 |
| `max_output_tokens` | `int` | 可空 | — | 单次输出上限 | 【基线】§6.3 上限约束 |
| `credential_ref` | `varchar(255)` | 可空 | — | 租户自持凭据的安全引用 | 【基线】§12.2 行 1412 |
| `is_default` | `boolean` | NOT NULL | `false` | 租户默认模型；每租户至多一个 | 【已裁决】§2.6 A7 |
| `status` | `text` | NOT NULL | `'ACTIVE'` | `ACTIVE` / `DISABLED` | 【推导】见 §2.7 模式五 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：
  - `(tenant_id, provider_id, model_name)`
  - **部分唯一索引** `UNIQUE (tenant_id) WHERE is_default` —— 每租户至多一个默认模型（【已裁决】§2.6 A7）
- **外键**：`tenant_id` → `iam.tenant.id`；`provider_id` → `app.model_provider.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, is_default)`

---

#### 2.5.6 `app.prompt_template`

**职责**：Prompt 模板（基线 §13.3 行 1457、ADR-0009）。**本表是 42 张表中除 `runtime.agent_event` 外唯一有基线字段级定义的表。**

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | 可空 | — | → `iam.tenant.id`；NULL 表示全局模板 | 【推导】 |
| `template_key` | `varchar(128)` | NOT NULL | — | Prompt 模板标识，同一模板的各语言版本共享 | 【基线】§13.3 行 1469 |
| `language` | `text` | NOT NULL | `''` | 语言标识；**空串表示默认语言版本** | 【已裁决】ADR-0017 三 |
| `content` | `text` | NOT NULL | — | Prompt 模板正文 | 【基线】§13.3 行 1471 |
| `description` | `text` | 可空 | — | | 【推导】 |
| `status` | `text` | NOT NULL | `'ACTIVE'` | `ACTIVE` / `DISABLED` | 【推导】见 §2.7 模式五 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：**成对部分唯一索引**（见 §2.7 模式一；【已裁决】ADR-0017 二）
  - `UNIQUE (template_key, language) WHERE tenant_id IS NULL`
  - `UNIQUE (tenant_id, template_key, language) WHERE tenant_id IS NOT NULL`
- **外键**：`tenant_id` → `iam.tenant.id`；`created_by` → `iam.user.id`
- **索引**：`(template_key, language)`

**`language` 取值载体 【已裁决 · ADR-0017 三】**：基线 §13.3 行 1470 写「`language` 为空表示该模板的**默认语言**版本」。PostgreSQL 的唯一索引**允许多行 NULL**，若直接用 `NULL` 表示默认语言，`UNIQUE (template_key, language)` 挡不住多条默认语言记录，直接违反基线行 1473–1478 的四步回退规则（回退到「`language` 为空的那一条」—— 该条必须唯一）。

两个解法：

| 方案 | 说明 |
|---|---|
| **A（已采纳）** | `language` 用**空串** `''` 表示默认语言（`NOT NULL DEFAULT ''`），唯一索引直接生效；查询用 `language = '' OR language = :lang` |
| B | 保留 `NULL`，唯一索引用 `NULLS NOT DISTINCT`（需 PG 15+），或改用表达式唯一索引 `COALESCE(language, '')` |

**裁决采纳空串方案**：不依赖特定 PG 版本，语义显式，应用层无需特殊处理 NULL。不采用 `NULLS NOT DISTINCT`（需 PG 15+）或 `COALESCE` 表达式索引。

**默认语言回退规则**（基线 §13.3 行 1473–1478，顺序不可调换）由应用层实现：
1. 请求指定语言存在匹配模板 → 直接使用；
2. 无匹配 → 回退到同一 `template_key` 的默认语言模板（`language` 为空的那一条）；
3. 默认语言模板缺失 → 使用租户级默认语言的模板；
4. 仍无匹配 → 按**配置缺失**处理并记录错误，**不得静默使用任意模板**。

---

#### 2.5.7 `app.tool_definition`

**职责**：工具定义 —— Tool Registry 的注册元数据（基线 §13.3 行 1458；`CLAUDE.md` §6.3「工具必须通过统一 Tool Registry 注册（元数据、JSON Schema、启用状态、风险等级、授权范围）」）。**全局目录，不携带 `tenant_id`**。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `code` | `varchar(64)` | NOT NULL | — | 工具标识，唯一；`runtime.tool_execution.tool_name` 对应此列 | 【推导】 |
| `name` | `varchar(128)` | NOT NULL | — | 工具名称 | 【推导】 |
| `tool_type` | `text` | NOT NULL | — | `BUILTIN` / `REST` / `MCP` / `KNOWLEDGE` / `ASYNC` | 【基线】§5.5 行 730–736 |
| `description` | `text` | 可空 | — | 面向 LLM 的描述（**属不可信外部数据**，MCP 场景需边界隔离） | 【基线】§4 红线 9 |
| `risk_level` | `text` | NOT NULL | — | `LOW` / `MEDIUM` / `HIGH` / `CRITICAL` | 【基线】§6.2 行 802–807 |
| `requires_approval` | `boolean` | NOT NULL | `false` | 是否默认需要审批 | 【基线】§6.4 |
| `enabled` | `boolean` | NOT NULL | `true` | **平台级**注册开关（是否进入 Tool Registry） | 【已裁决】§2.6 A5 |
| `current_revision_id` | `uuid` | 可空 | — | → `app.tool_revision.id`；当前生效修订 | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`code`
- **外键**：`current_revision_id` → `app.tool_revision.id`
- **索引**：`(tool_type)`、`(risk_level)`

**两级启用开关的区分**（避免概念混淆）：

| 开关 | 层级 | 位置 |
|---|---|---|
| `tool_definition.enabled` | 平台级 —— 该工具是否注册进 Tool Registry | 本表 |
| `tool_permission.enabled` | 租户 / 主体级 —— 该租户或该用户是否被允许使用 | `app.tool_permission` |

基线 §5.4 行 709–715 的 Tool Executor Permission 层「工具是否启用 / 用户是否具有工具使用资格 / 是否符合租户工具策略」三问分别落在这两处。

---

#### 2.5.8 `app.tool_revision`

**职责**：工具修订（基线 §13.3 行 1459）。工具定义的可版本化内容。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tool_definition_id` | `uuid` | NOT NULL | — | → `app.tool_definition.id` | 【推导】 |
| `revision_no` | `int` | NOT NULL | — | 修订号，递增 | 【推导】 |
| `description` | `text` | 可空 | — | 工具描述 | 【推导】 |
| `json_schema` | `jsonb` | NOT NULL | — | 参数 JSON Schema（Tool Executor 据此做参数校验） | 【基线】§5.3 行 676 |
| `endpoint_config` | `jsonb` | 可空 | — | REST endpoint / MCP server 坐标 / Built-in 名 | 【推导】§5.5 |
| `credential_ref` | `varchar(255)` | 可空 | — | 安全引用 | 【基线】§12.2 行 1412 |
| `risk_level` | `text` | NOT NULL | — | 本修订的风险等级（可覆盖定义的默认值） | 【基线】§6.2 |
| `requires_approval` | `boolean` | NOT NULL | `false` | | 【基线】§6.4 |
| `timeout_seconds` | `int` | 可空 | — | 单次调用超时 | 【基线】§6.3 |
| `retry_policy` | `jsonb` | 可空 | — | 重试策略；**必须考虑工具幂等性** | 【基线】§5.6 行 755 |
| `status` | `text` | NOT NULL | `'DRAFT'` | `DRAFT` / `PUBLISHED` / `ARCHIVED` | 【已裁决】ADR-0017 七 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `published_at` | `timestamptz` | 可空 | — | | 【推导】 |

- **唯一约束**：`(tool_definition_id, revision_no)`
- **外键**：`tool_definition_id` → `app.tool_definition.id`；`created_by` → `iam.user.id`
- **索引**：`(tool_definition_id, revision_no DESC)`

---

#### 2.5.9 `app.tool_permission`

**职责**：工具授权（基线 §13.3 行 1460）。表达「谁可以以什么权限使用哪个工具」。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `tool_definition_id` | `uuid` | NOT NULL | — | → `app.tool_definition.id` | 【推导】 |
| `user_id` | `uuid` | 可空 | — | → `iam.user.id` | 【推导】§5.4 |
| `role_id` | `uuid` | 可空 | — | → `iam.role.id` | 【推导】§5.4 |
| `department_id` | `varchar(128)` | 可空 | — | 外部组织架构部门编码（ADR-0016 一） | 【推导】§5.4 |
| `permission_level` | `text` | NOT NULL | — | `USE` / `APPROVE` / `ADMIN` | 【已裁决】ADR-0017 七 |
| `enabled` | `boolean` | NOT NULL | `true` | **租户 / 主体级**启用开关 | 【已裁决】§2.6 A5 |
| `conditions` | `jsonb` | 可空 | — | 条件化授权（如参数阈值） | 【推导】§6.2 |
| `status` | `text` | NOT NULL | `'ACTIVE'` | `ACTIVE` / `DISABLED` | 【推导】见 §2.7 模式五 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **约束**：`CHECK` —— `user_id` / `role_id` / `department_id` **三选一且恰有一项非空**（见 §2.7 模式二）
- **唯一约束**：**部分唯一索引**（见 §2.7 模式二）
- **外键**：`tenant_id` → `iam.tenant.id`；`tool_definition_id` → `app.tool_definition.id`；`user_id` → `iam.user.id`；`role_id` → `iam.role.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, tool_definition_id)`、`(user_id)`、`(role_id)`、`(department_id)`

---

#### 2.5.10 `app.skill_definition`

**职责**：Skill 定义（基线 §13.3 行 1461，标注「**后续**」）。

**实现边界**：基线 §7（Skills 扩展体系）与 `CLAUDE.md` §7 均明确第一阶段只定义接口、不实现全部功能；§7.3 给出第一阶段实现边界。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `code` | `varchar(64)` | NOT NULL | — | Skill 标识 | 【推导】 |
| `name` | `varchar(128)` | NOT NULL | — | Skill 名称 | 【推导】 |
| `description` | `text` | 可空 | — | Progressive Disclosure 的分层加载描述（基线 §7.2 行 864–892） | 【基线】§7.2 |
| `definition` | `jsonb` | 可空 | — | 工作流定义（步骤、工具绑定） | 【推导】§7 |
| `status` | `text` | NOT NULL | `'DRAFT'` | `DRAFT` / `ACTIVE` / `DISABLED` | 【推导】取值延后至 Phase 4 确认（不落 Phase 0.2B DDL） |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`(tenant_id, code)`
- **外键**：`tenant_id` → `iam.tenant.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, status)`

**已裁决 · ADR-0017 六**：本表**本轮只定结构，不落 DDL** —— Phase 0.2B 的 `init_db.sql` 不创建该表，待 **Phase 4** 业务 Tool 系统与 Skill 体系一并落地时，再通过版本化 SQL 脚本增量补建（不改 `init_db.sql`）。

**后果**：表结构定义 **42 张**，Phase 0.2B 初始 DDL 落库 **41 张**。`init_db.sql` 需显式注释说明该表是**有意缺省**，而非遗漏（见 §9.1）。

**红线提醒**：Skill **不拥有独立权限**（`CLAUDE.md` §6.3「不允许 Skill 拥有独立权限」）—— 本表无任何权限列，Skill 的工具使用仍走 `app.tool_permission`。

---

#### 2.5.11 `app.knowledge_base`

**职责**：知识库（基线 §13.3 行 1462）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `code` | `varchar(64)` | NOT NULL | — | 知识库编码，租户内唯一 | 【推导】 |
| `name` | `varchar(128)` | NOT NULL | — | 知识库名称 | 【推导】 |
| `description` | `text` | 可空 | — | | 【推导】 |
| `embedding_model_config_id` | `uuid` | 可空 | — | → `app.model_config.id`；Embedding 模型（基线 §10.1 用 Ollama + Qwen3-Embedding） | 【基线】§10.1 行 1137 |
| `chunk_size` | `int` | 可空 | — | 切片大小；**默认值待 RAG 阶段评估确定** | 【推导】§10.2（延后至 Phase 5，见 A9） |
| `chunk_overlap` | `int` | 可空 | — | 切片重叠 | 【推导】§10.2（延后至 Phase 5，见 A9） |
| `status` | `text` | NOT NULL | `'ACTIVE'` | `ACTIVE` / `DISABLED` | 【推导】见 §2.7 模式五 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`(tenant_id, code)`
- **外键**：`tenant_id` → `iam.tenant.id`；`embedding_model_config_id` → `app.model_config.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, status)`

---

#### 2.5.12 `app.knowledge_permission`

**职责**：知识库授权（基线 §13.3 行 1463）。对应基线 §5.4 行 706「是否允许访问指定知识库」与 §10.5 行 1257–1269 的检索过滤依据。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `knowledge_base_id` | `uuid` | NOT NULL | — | → `app.knowledge_base.id` | 【推导】 |
| `user_id` | `uuid` | 可空 | — | → `iam.user.id` | 【推导】§10.5 |
| `role_id` | `uuid` | 可空 | — | → `iam.role.id` | 【推导】§10.5 |
| `department_id` | `varchar(128)` | 可空 | — | 外部组织架构部门编码（ADR-0016 一） | 【推导】§10.5 |
| `access_level` | `text` | NOT NULL | — | `READ` / `WRITE` / `ADMIN` | 【已裁决】ADR-0017 七 |
| `enabled` | `boolean` | NOT NULL | `true` | | 【推导】 |
| `conditions` | `jsonb` | 可空 | — | 条件化访问策略 | 【推导】 |
| `status` | `text` | NOT NULL | `'ACTIVE'` | `ACTIVE` / `DISABLED` | 【推导】见 §2.7 模式五 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **约束**：`CHECK` —— `user_id` / `role_id` / `department_id` 三选一且恰有一项非空（见 §2.7 模式二）
- **唯一约束**：**部分唯一索引**（见 §2.7 模式二）
- **外键**：`tenant_id` → `iam.tenant.id`；`knowledge_base_id` → `app.knowledge_base.id`；`user_id` → `iam.user.id`；`role_id` → `iam.role.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, knowledge_base_id)`、`(user_id)`、`(role_id)`、`(department_id)`

**说明**：基线 §10.5 行 1268 的过滤依据还含 `document_access_policy` —— 那是 `knowledge.document_access` 表（`knowledge` Schema）的职责，与本表的**知识库级**授权是两个层级。**文档级**权限复核在检索完成后执行（基线 §10.5 行 1272「检索完成后仍然需要执行权限复核」）。

---

### 2.6 `app` Schema 裁决项汇总

**全部 10 项已裁决 · ADR-0017**。

| # | 裁决项 | 涉及表 | 结论 | 状态 |
|---|---|---|---|---|
| **A1** | `skill_definition` 是否在 0.2B 落 DDL | `app.skill_definition` | **不落 DDL** —— 基线标注「后续」、`CLAUDE.md` §7 只定义接口；结构已定，Phase 4 补建 | **已裁决** |
| **A2** | `prompt_template.language` 的 NULL 载体 | `app.prompt_template` | **空串 `''`**（`NOT NULL DEFAULT ''`），不用 `NULL`；不依赖 PG 15+ | **已裁决** |
| A3 | `status` 取值（版本化类表） | `agent_config` / `config_revision` / `tool_revision` | `DRAFT` / `PUBLISHED` / `ARCHIVED` | 已裁决 |
| A4 | 授权级别取值 | `tool_permission` / `knowledge_permission` | `USE`/`APPROVE`/`ADMIN` 与 `READ`/`WRITE`/`ADMIN` | 已裁决 |
| A5 | 两级启用开关划分 | `tool_definition` / `tool_permission` | 平台级（Registry 注册）vs 租户 / 主体级（授权） | 已裁决 |
| A6 | `agent_config.scope` 与 `tenant_id IS NULL` 是否冗余 | `app.agent_config` | 保留 —— 显式表达作用域，避免依赖「NULL 即全局」的隐式约定 | 已裁决 |
| A7 | `model_config.is_default` 唯一性 | `app.model_config` | 每租户一个默认模型 → 部分唯一索引 `WHERE is_default` | 已裁决 |
| A8 | `provider_type` / `api_style` 取值 | `app.model_provider` | 见 §2.6 上表；需与 §15.1 LLM Adapter 适配矩阵对齐 | 已裁决 |
| A9 | `knowledge_base` 切片参数默认值 | `app.knowledge_base` | 基线 §10.4 只给检索参数，未给切片参数 | **延后至 Phase 5** |
| A10 | `content_hash` 是否需要 | `config_revision` / `tool_revision` | **保留** —— 用于快照一致性校验 | 已裁决 |

**表外说明**：目录类表（`model_provider` / `model_config` / `prompt_template` / `tool_permission` / `knowledge_permission` / `knowledge_base`）的 `status` 取值，ADR-0015 ~ ADR-0019 **未逐列规定**，本设计按 §2.7 模式五 **推导**（非 ADR 决策），并列入 §9.4 遗留开放事项。

### 2.7 跨表设计模式

以下 5 个模式在多张表重复出现，统一约定，避免逐表重复设计。

#### 模式一 · NULL 语义与部分唯一索引

**适用**：`app.agent_config`（`tenant_id IS NULL` = 全局配置）、`app.prompt_template`（`tenant_id IS NULL` = 全局模板）

**问题**：PostgreSQL 唯一索引**允许多行 NULL**（NULL 互不相等）。若用 `tenant_id IS NULL` 表示「全局」，则 `UNIQUE (tenant_id, config_type, name)` 挡不住多条全局配置。

**约定**：对「NULL 表示特殊值」的列，采用**成对的部分唯一索引**：

```
-- 全局作用域
UNIQUE (config_type, name) WHERE tenant_id IS NULL
-- 租户作用域
UNIQUE (tenant_id, config_type, name) WHERE tenant_id IS NOT NULL
```

不采用 `NULLS NOT DISTINCT`（需 PG 15+）或 `COALESCE` 表达式索引，以避免版本依赖与查询形态复杂化。

#### 模式二 · 主体授权三列式

**适用**：`app.tool_permission`、`app.knowledge_permission`

**问题**：授权主体可能是用户、角色、部门三者之一。单一多态列（`subject_type` + `subject_id`）无法建外键约束。

**约定**：三个可空外键列并存 + `CHECK` 保证恰有一项非空：

| 列 | 类型 | 引用 |
|---|---|---|
| `user_id` | `uuid` | `iam.user.id` |
| `role_id` | `uuid` | `iam.role.id` |
| `department_id` | `varchar(128)` | 外部组织架构编码（ADR-0016 一） |

**约束**：`CHECK (num_nonnulls(user_id, role_id, department_id) = 1)` —— PostgreSQL 内置函数，无需扩展。

**唯一约束**：按主体类型分别建部分唯一索引，例如：

```
UNIQUE (tenant_id, tool_definition_id, user_id) WHERE user_id IS NOT NULL
UNIQUE (tenant_id, tool_definition_id, role_id) WHERE role_id IS NOT NULL
UNIQUE (tenant_id, tool_definition_id, department_id) WHERE department_id IS NOT NULL
```

#### 模式三 · 版本化配置三件套

**适用**：`app.agent_config` → `app.config_revision` → `app.config_snapshot`

| 层 | 表 | 语义 | 可变性 |
|---|---|---|---|
| 定义 | `agent_config` | 「有一份名叫 X 的配置」 | 可改 `current_revision_id` |
| 修订 | `config_revision` | 「X 的第 N 版内容」 | 修订后不可改，仅改 `status` |
| 快照 | `config_snapshot` | 「某租户某次 Task 冻结用的内容」 | **完全不可变**，无 `updated_at` |

引用方向：`runtime.agent_task.config_snapshot_id` → 快照；`runtime.agent_run.config_revision_id` → 修订。二者共同满足基线 §12.2 行 1394–1398 的重试策略要求（默认沿用原 Task 快照、Run 记录实际使用的配置修订）。

#### 模式四 · 凭据安全引用

**适用**：`app.model_provider.credential_ref`、`app.model_config.credential_ref`、`app.tool_revision.credential_ref`

约定：三列统一命名为 `credential_ref`，类型 `varchar(255)`，存**引用字符串**而非凭据本身，由 Credential Resolver（基线 §15.6）解析。**禁止**写入明文 API Key（基线 §12.2 行 1412、`CLAUDE.md` §4 红线 11）。

#### 模式五 · 状态位取值一致性

**适用**：`app.model_provider` / `app.model_config` / `app.prompt_template` / `app.tool_permission` / `app.knowledge_permission` / `app.knowledge_base` 的 `status`。

**约定**：

| 类别 | 表 | `status` 取值 |
|---|---|---|
| 目录 / 授权类 | 上述 6 张表 | `ACTIVE` / `DISABLED` |
| 版本化 / 工作流类 | `app.agent_config` / `app.config_revision` / `app.tool_revision` | `DRAFT` / `PUBLISHED` / `ARCHIVED`（【已裁决】ADR-0017 七） |

**依据说明**：ADR-0015 ~ ADR-0019 **未逐列规定** `app` 侧目录类表的 `status` 取值。本模式按 ADR-0016 六 已裁决的 `iam` 侧同类状态位约定**推导**得出，属【推导】而非正式 ADR 决策 —— DDL 中据此写 `CHECK` 约束**不改变**该推导属性。

**例外**：`app.skill_definition.status` 取 `DRAFT` / `ACTIVE` / `DISABLED`，与上述两套均不同；该表不落 Phase 0.2B DDL，取值**延后至 Phase 4** 确认（见 §9.4）。

### 2.8 `approval` Schema

覆盖基线 §13.5 的 4 张表。审批必须**独立于 Redis 和单次 Graph 内存状态**，持久化到 PostgreSQL（基线 §6.1 行 798）。

**贯穿本节的三条约定**：

1. **审批请求必须关联 Task、Run、Tool Call**（基线 §6.4 行 845）—— 三者均为 NOT NULL 外键，无例外路径；
2. **审批人身份由服务端认证**（基线 §6.4 行 846）—— `decided_by` 取自认证上下文，不信任前端或 LLM 提供的身份；
3. **有效期默认 24 小时且必须可配置**（ADR-0008）—— 落在 `approval_request.expires_at`，默认值由 `approval_policy.validity_hours` 决定。

---

#### 2.8.1 `approval.approval_request`

**职责**：审批请求（基线 §13.5 行 1501、§6.3 行 809–841）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `task_id` | `uuid` | NOT NULL | — | → `runtime.agent_task.id` | 【基线】§6.4 行 845 |
| `run_id` | `uuid` | NOT NULL | — | → `runtime.agent_run.id` | 【基线】§6.4 行 845 |
| `tool_call_id` | `uuid` | NOT NULL | — | → `runtime.tool_execution.id` | 【基线】§6.4 行 845 |
| `tool_definition_id` | `uuid` | 可空 | — | → `app.tool_definition.id`；被审批的工具 | 【推导】 |
| `risk_level` | `text` | NOT NULL | — | `LOW` / `MEDIUM` / `HIGH` / `CRITICAL` | 【基线】§6.2 行 802–807 |
| `request_content` | `jsonb` | NOT NULL | — | 待审批的调用参数快照 | 【推导】§5.3 |
| `parameter_hash` | `varchar(64)` | NOT NULL | — | **参数指纹**；参数变更后必须重新审批（基线 §6.4 行 848）；计算范围 = **规范化后的调用参数**，不含凭据与超时等非业务字段 | 【基线】§6.4 行 848 + 【已裁决】§2.9 P7 |
| `status` | `text` | NOT NULL | `'PENDING'` | `PENDING` / `APPROVED` / `REJECTED` / `TIMEOUT` / `CANCELLED` | 【基线】§6.4 行 851 |
| `requested_by` | `uuid` | 可空 | — | 发起者 → `iam.user.id`；系统发起时为空 | 【推导】 |
| `decided_by` | `uuid` | 可空 | — | 审批人 → `iam.user.id`；服务端认证注入 | 【基线】§6.4 行 846 |
| `decided_at` | `timestamptz` | 可空 | — | 决策时刻 | 【推导】 |
| `decision_comment` | `text` | 可空 | — | 审批意见 | 【推导】 |
| `expires_at` | `timestamptz` | NOT NULL | — | 有效期到期时刻；默认 24 小时且可配置（ADR-0008） | 【基线】§6.4 行 847 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：**无** —— 同一 Tool Call 在参数变更后须**重新审批**（基线 §6.4 行 848），故 `(tool_call_id)` 不能唯一
- **外键**：`tenant_id` → `iam.tenant.id`；`task_id` → `runtime.agent_task.id`；`run_id` → `runtime.agent_run.id`；`tool_call_id` → `runtime.tool_execution.id`；`tool_definition_id` → `app.tool_definition.id`；`requested_by` → `iam.user.id`；`decided_by` → `iam.user.id`
- **索引**：
  - `(status, expires_at)` —— 有效期超时扫描（基线 §6.4 行 847）
  - `(task_id)`、`(run_id)`、`(tool_call_id)` —— 按执行上下文回查
  - `(decided_by, status)` —— 审批人待办列表（Phase 4 最小审批待办页面）

**审批通过后仍须重新校验**：审批通过**不代表**业务系统一定允许执行（基线 §6.4 行 850、`CLAUDE.md` §4 红线 8）—— 身份、权限、参数三者均需在恢复执行时重新校验，`parameter_hash` 即该校验的比对基准。

---

#### 2.8.2 `approval.approval_record`

**职责**：审批记录（基线 §13.5 行 1502）。审批动作的不可变留痕。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `approval_request_id` | `uuid` | NOT NULL | — | → `approval.approval_request.id` | 【推导】 |
| `action` | `text` | NOT NULL | — | `SUBMIT` / `APPROVE` / `REJECT` / `CANCEL` / `TIMEOUT` / `REASSIGN` | 【基线】§6.4 行 851 |
| `actor_type` | `text` | NOT NULL | — | `USER` / `SYSTEM` | 【推导】 |
| `actor_id` | `uuid` | 可空 | — | 操作人 → `iam.user.id`；系统超时时为空 | 【基线】§6.4 行 846 |
| `comment` | `text` | 可空 | — | 意见 / 拒绝原因 | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **外键**：`approval_request_id` → `approval.approval_request.id`；`actor_id` → `iam.user.id`
- **索引**：`(approval_request_id, created_at)` —— 审批轨迹按时序读取
- **无 `updated_at`** —— 记录只追加，不修改

**说明**：拒绝、超时、取消均需持久化（基线 §6.4 行 851）—— 三者各写一条 `approval_record`，同时更新 `approval_request.status`。

---

#### 2.8.3 `approval.approval_policy`

**职责**：审批策略（基线 §13.5 行 1503）。基线 §5.5 行 166–169 明确策略支持：租户维度、风险等级、审批角色、指定审批用户、审批超时时间。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id`；策略按租户维度 | 【基线】§5.5 行 166 |
| `name` | `varchar(128)` | NOT NULL | — | 策略名称，租户内唯一 | 【推导】 |
| `risk_level` | `text` | 可空 | — | 适用风险等级；空 = 全部适用 | 【基线】§5.5 行 167 |
| `tool_definition_id` | `uuid` | 可空 | — | → `app.tool_definition.id`；空 = 全部工具 | 【推导】 |
| `tool_type` | `text` | 可空 | — | 适用工具类别 | 【推导】§5.5 |
| `approval_role_id` | `uuid` | 可空 | — | → `iam.role.id`；审批角色 | 【基线】§5.5 行 168 |
| `approval_user_id` | `uuid` | 可空 | — | → `iam.user.id`；指定审批用户 | 【基线】§5.5 行 168 |
| `approver_count` | `int` | NOT NULL | `1` | 需通过的审批人数；第一阶段**不做多级会签** | 【已裁决】§2.9 P2 |
| `validity_hours` | `int` | NOT NULL | `24` | **审批有效期（小时）** —— 默认 24 且可配置（ADR-0008） | 【基线】§5.5 行 169 |
| `timeout_action` | `text` | NOT NULL | `'REJECT'` | 超时动作：`REJECT` / `CANCEL`（**不含 `AUTO_APPROVE`**） | 【已裁决】§2.9 P4 |
| `priority` | `int` | NOT NULL | `0` | 多策略匹配时的优先级，数值大者优先 | 【已裁决】§2.9 P3 |
| `enabled` | `boolean` | NOT NULL | `true` | | 【推导】 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`(tenant_id, name)`
- **外键**：`tenant_id` → `iam.tenant.id`；`approval_role_id` → `iam.role.id`；`approval_user_id` → `iam.user.id`；`tool_definition_id` → `app.tool_definition.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, enabled, risk_level)` —— 策略匹配是审批判定的热路径

**策略匹配规则【已裁决 · §2.9 P3】**：多条策略命中时按 `priority` 降序取第一条。（该规则基线未定义，由 §2.9 P3 裁决。）

**`timeout_action` 取值**：**不含 `AUTO_APPROVE`** —— 超时自动通过等于绕过审批，与基线 §6.2 行 807「CRITICAL：强制审批及业务系统最终授权」冲突。

---

#### 2.8.4 `approval.approval_event`

**职责**：审批事件（基线 §13.5 行 1504）。供 SSE 推送审批状态变化。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `approval_request_id` | `uuid` | NOT NULL | — | → `approval.approval_request.id` | 【推导】 |
| `task_id` | `uuid` | NOT NULL | — | → `runtime.agent_task.id`；便于 SSE 按 Task 过滤 | 【推导】§11.3 |
| `run_id` | `uuid` | 可空 | — | → `runtime.agent_run.id` | 【推导】 |
| `seq` | `int` | NOT NULL | — | **审批请求内**单调递增 | 【已裁决】§2.9 P5 |
| `event_type` | `text` | NOT NULL | — | `APPROVAL_REQUESTED` / `APPROVAL_APPROVED` / `APPROVAL_REJECTED` / `APPROVAL_TIMEOUT` / `APPROVAL_CANCELLED` | 【推导】 |
| `payload` | `jsonb` | 可空 | — | 事件载荷 | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`(approval_request_id, seq)`
- **外键**：`approval_request_id` → `approval.approval_request.id`；`task_id` → `runtime.agent_task.id`；`run_id` → `runtime.agent_run.id`
- **索引**：`(task_id, created_at)`、`(approval_request_id, seq)`

**与 `runtime.agent_event` 的关系**：两者是**独立的事件流**。`runtime.agent_event` 是 Agent 执行的统一事件流（基线 §11.1，含 `APPROVAL_REQUIRED` / `APPROVAL_COMPLETED` 两个类型）；`approval.approval_event` 是审批域内的事件流水。基线 §13.5 两者分列，本设计保持分离。

---

### 2.9 `approval` Schema 裁决项汇总

**全部 7 项已裁决 · ADR-0018**。

| # | 裁决项 | 涉及表 | 结论 | 状态 |
|---|---|---|---|---|
| P1 | `approval_request` 是否设 `(tool_call_id)` 唯一约束 | `approval.approval_request` | **不设** —— 参数变更后必须重新审批，同一 Tool Call 可有多条请求 | 已裁决 |
| P2 | `approver_count` 取值与语义 | `approval.approval_policy` | 默认 `1`；第一阶段不做多级会签 | 已裁决 |
| P3 | 多条策略命中时的选取规则 | `approval.approval_policy` | 按 `priority` 降序取第一条 | 已裁决 |
| P4 | `timeout_action` 取值集合 | `approval.approval_policy` | `REJECT` / `CANCEL`，**不含 `AUTO_APPROVE`** | 已裁决 |
| P5 | `approval_event.seq` 作用域 | `approval.approval_event` | 审批请求内单调递增 | 已裁决 |
| P6 | `approval_event` 与 `runtime.agent_event` 是否合并 | 2 张表 | **保持分离** —— 基线 §13.4 / §13.5 分列 | 已裁决 |
| P7 | `parameter_hash` 计算范围 | `approval.approval_request` | 规范化后的调用参数，不含凭据与超时等非业务字段 | 已裁决 |

### 2.10 `knowledge` Schema

覆盖基线 §13.6 的 7 张表。**向量本身存放在 Milvus，不将大规模向量直接存入 PostgreSQL**（基线 §13.6 行 1518）。

**贯穿本节的三条约定**：

1. **PG 存元数据与内容，Milvus 存向量** —— `document_chunk` 通过 `vector_id` 关联 Milvus 的向量记录，不存向量列；
2. **文档状态机**（基线 §10.3 行 1178–1188）：`UPLOADED` → `PARSING` → `PARSED` → `CHUNKING` → `EMBEDDING` → `INDEXING` → `PUBLISHED`，异常走 `FAILED`，终态 `DELETED`；
3. **权限过滤字段固定**（基线 §10.5 行 1261–1268）：`tenant_id` / `user_id` / `role` / `department` / `knowledge_base_id` / `document_access_policy`，全部由**服务端**构建，不允许 LLM 决定。

---

#### 2.10.1 `knowledge.document`

**职责**：文档（基线 §13.6 行 1510、§10.3 行 1176–1198）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `knowledge_base_id` | `uuid` | NOT NULL | — | → `app.knowledge_base.id` | 【基线】§10.5 行 1267 |
| `title` | `text` | NOT NULL | — | 文档标题 | 【推导】 |
| `description` | `text` | 可空 | — | | 【推导】 |
| `status` | `text` | NOT NULL | `'UPLOADED'` | 9 种文档状态（基线 §10.3） | 【基线】§10.3 行 1178–1188 |
| `current_version_id` | `uuid` | 可空 | — | → `knowledge.document_version.id`；当前生效版本 | 【基线】§10.3 行 1192 |
| `object_key` | `varchar(512)` | 可空 | — | MinIO / S3 对象键（基线 §10.1 行 1135） | 【基线】§10.1 |
| `mime_type` | `varchar(128)` | 可空 | — | | 【推导】 |
| `file_size` | `bigint` | 可空 | — | 字节数 | 【推导】 |
| `source_uri` | `text` | 可空 | — | 外部来源地址 | 【推导】 |
| `uploaded_by` | `uuid` | 可空 | — | → `iam.user.id` | 【推导】 |
| `published_at` | `timestamptz` | 可空 | — | 发布时刻 | 【推导】§10.3 行 1198 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **外键**：`tenant_id` → `iam.tenant.id`；`knowledge_base_id` → `app.knowledge_base.id`；`uploaded_by` → `iam.user.id`
- **索引**：
  - `(tenant_id, knowledge_base_id, status)` —— 库内按状态检索
  - `(status, updated_at)` —— Pipeline 扫描待处理文档

---

#### 2.10.2 `knowledge.document_version`

**职责**：文档版本（基线 §13.6 行 1511、§10.3 行 1192「文档版本管理」）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `document_id` | `uuid` | NOT NULL | — | → `knowledge.document.id` | 【推导】 |
| `version_no` | `int` | NOT NULL | — | 版本号，递增 | 【推导】 |
| `object_key` | `varchar(512)` | NOT NULL | — | 该版本文件的对象键 | 【推导】§10.1 |
| `mime_type` | `varchar(128)` | 可空 | — | | 【推导】 |
| `file_size` | `bigint` | 可空 | — | | 【推导】 |
| `parser_version` | `varchar(64)` | 可空 | — | MinerU 版本（基线 §10.1 行 1134） | 【基线】§10.1 |
| `parsed_object_key` | `varchar(512)` | 可空 | — | 解析产物在对象存储中的键；**PostgreSQL 不存解析正文** | 【已裁决】§2.11 K1 |
| `chunk_count` | `int` | 可空 | — | 切片数 | 【推导】 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`(document_id, version_no)`
- **外键**：`tenant_id` → `iam.tenant.id`；`document_id` → `knowledge.document.id`；`created_by` → `iam.user.id`
- **索引**：`(document_id, version_no DESC)`

**已裁决 · §2.11 K1**：解析后的正文**不落 PostgreSQL**（可能达数十 MB 量级），改由 `parsed_object_key` 指向对象存储中的解析产物，Pipeline 在切片阶段**流式读取**。本表**无** `parsed_content` 列。

**对比**：切片正文 `knowledge.document_chunk.content` **存库**（【已裁决】§2.11 K5）—— 单切片体量可控，且引用溯源与原文回显需要它。

---

#### 2.10.3 `knowledge.document_chunk`

**职责**：文档切片（基线 §13.6 行 1512、§10.3 行 1194「Chunk 版本追踪」）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `document_id` | `uuid` | NOT NULL | — | → `knowledge.document.id` | 【推导】 |
| `document_version_id` | `uuid` | NOT NULL | — | → `knowledge.document_version.id` | 【推导】 |
| `chunk_index` | `int` | NOT NULL | — | 版本内切片序号 | 【推导】 |
| `content` | `text` | NOT NULL | — | 切片正文（**不进向量库**，供引用溯源与原文回显） | 【已裁决】§2.11 K5 |
| `token_count` | `int` | 可空 | — | Token 数，供 Token Estimator 使用 | 【基线】§4.2 |
| `metadata` | `jsonb` | 可空 | — | 页码、标题层级等元数据 | 【推导】 |
| `vector_id` | `varchar(255)` | NOT NULL | — | **Milvus 中的向量主键** —— 向量本体不在 PG；由本平台生成并作为 Milvus 主键写入 | 【基线】§13.6 行 1518 + 【已裁决】§2.11 K6 |
| `embedding_model` | `varchar(128)` | 可空 | — | Embedding 模型标识（基线 §10.1 用 Ollama + Qwen3-Embedding） | 【基线】§10.1 行 1137 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`(document_version_id, chunk_index)`
- **外键**：`tenant_id` → `iam.tenant.id`；`document_id` → `knowledge.document.id`；`document_version_id` → `knowledge.document_version.id`
- **索引**：`(document_id)`、`(document_version_id)`、`(vector_id)`

**说明**：**不存向量列**（基线 §13.6 行 1518）。`vector_id` 是 PG 与 Milvus 之间的唯一连接点 —— 删除文档时据此清理 Milvus 记录。

---

#### 2.10.4 `knowledge.index_task`

**职责**：索引任务（基线 §13.6 行 1513、§10.3 行 1195「索引失败重试」）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `document_id` | `uuid` | NOT NULL | — | → `knowledge.document.id` | 【推导】 |
| `document_version_id` | `uuid` | NOT NULL | — | → `knowledge.document_version.id` | 【推导】 |
| `task_type` | `text` | NOT NULL | — | `PARSE` / `CHUNK` / `EMBED` / `INDEX` / `DELETE` | 【已裁决】§2.11 K3 |
| `status` | `text` | NOT NULL | `'QUEUED'` | `QUEUED` / `RUNNING` / `SUCCEEDED` / `FAILED` | 【已裁决】§2.11 K2 |
| `attempt` | `int` | NOT NULL | `1` | 重试次数，递增 | 【基线】§10.3 行 1195 |
| `error_message` | `text` | 可空 | — | 失败原因 | 【推导】 |
| `started_at` | `timestamptz` | 可空 | — | | 【推导】 |
| `finished_at` | `timestamptz` | 可空 | — | | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **外键**：`tenant_id` → `iam.tenant.id`；`document_id` → `knowledge.document.id`；`document_version_id` → `knowledge.document_version.id`
- **索引**：`(status, created_at)` —— 任务领取与重试扫描

---

#### 2.10.5 `knowledge.knowledge_pipeline_run`

**职责**：Pipeline 执行记录（基线 §13.6 行 1514）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `knowledge_base_id` | `uuid` | NOT NULL | — | → `app.knowledge_base.id` | 【推导】 |
| `run_type` | `text` | NOT NULL | — | `FULL` / `INCREMENTAL` | 【基线】§10.3 行 1196「增量索引」 |
| `status` | `text` | NOT NULL | — | `QUEUED` / `RUNNING` / `SUCCEEDED` / `FAILED` / `CANCELLED` | 【已裁决】§2.11 K2（`index_task` 四态，Pipeline 另加 `CANCELLED`） |
| `stats` | `jsonb` | 可空 | — | 文档数、切片数、Embedding 数、耗时 | 【推导】 |
| `error_message` | `text` | 可空 | — | | 【推导】 |
| `started_at` | `timestamptz` | NOT NULL | `now()` | | 【推导】 |
| `finished_at` | `timestamptz` | 可空 | — | | 【推导】 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **外键**：`tenant_id` → `iam.tenant.id`；`knowledge_base_id` → `app.knowledge_base.id`；`created_by` → `iam.user.id`
- **索引**：`(knowledge_base_id, created_at DESC)` —— 库内 Pipeline 历史

---

#### 2.10.6 `knowledge.document_tag`

**职责**：文档标签（基线 §13.6 行 1515）。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `document_id` | `uuid` | NOT NULL | — | → `knowledge.document.id` | 【推导】 |
| `tag` | `varchar(64)` | NOT NULL | — | 标签文本 | 【推导】 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **唯一约束**：`(document_id, tag)`
- **外键**：`tenant_id` → `iam.tenant.id`；`document_id` → `knowledge.document.id`
- **索引**：`(tenant_id, tag)` —— 按标签反查文档

---

#### 2.10.7 `knowledge.document_access`

**职责**：文档访问权限（基线 §13.6 行 1516）。对应基线 §10.5 行 1268 的 `document_access_policy` 过滤依据。

| 列 | 类型 | 可空 | 默认 | 说明 | 来源 |
|---|---|---|---|---|---|
| `id` | `uuid` | NOT NULL | — | 主键（UUIDv7） | 【已裁决】ADR-0015 一 |
| `tenant_id` | `uuid` | NOT NULL | — | → `iam.tenant.id` | 【已裁决】ADR-0015 二 |
| `document_id` | `uuid` | NOT NULL | — | → `knowledge.document.id` | 【推导】 |
| `user_id` | `uuid` | 可空 | — | → `iam.user.id` | 【推导】§10.5 行 1263 |
| `role_id` | `uuid` | 可空 | — | → `iam.role.id` | 【推导】§10.5 行 1264 |
| `department_id` | `varchar(128)` | 可空 | — | 外部组织架构部门编码（ADR-0016 一） | 【推导】§10.5 行 1265 |
| `access_level` | `text` | NOT NULL | — | `READ` / `WRITE` / `ADMIN`，与 `app.knowledge_permission` 对齐 | 【已裁决】§2.11 K4 |
| `enabled` | `boolean` | NOT NULL | `true` | | 【推导】 |
| `created_by` | `uuid` | 可空 | — | → `iam.user.id` | 【已裁决】ADR-0015 默认项 1 |
| `created_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |
| `updated_at` | `timestamptz` | NOT NULL | `now()` | | 【已裁决】ADR-0015 默认项 1 |

- **约束**：`CHECK` —— `user_id` / `role_id` / `department_id` 三选一且恰有一项非空（§2.7 模式二）
- **唯一约束**：部分唯一索引，按主体类型分别建立
- **外键**：`tenant_id` → `iam.tenant.id`；`document_id` → `knowledge.document.id`；`user_id` → `iam.user.id`；`role_id` → `iam.role.id`；`created_by` → `iam.user.id`
- **索引**：`(tenant_id, document_id)`、`(user_id)`、`(role_id)`、`(department_id)`

**权限复核时机**：基线 §10.5 行 1272 明确「检索完成后仍然需要执行权限复核」—— 本表在**检索后复核**阶段生效，与 `app.knowledge_permission`（库级授权）构成两个层级。

---

### 2.11 `knowledge` Schema 裁决项汇总

**全部 6 项已裁决 · ADR-0018**。

| # | 裁决项 | 涉及表 | 结论 | 状态 |
|---|---|---|---|---|
| K1 | `document_version.parsed_content` 是否存库 | `knowledge.document_version` | **不落库** —— 改为 `parsed_object_key` 指向对象存储，Pipeline 切片时流式读取 | 已裁决 |
| K2 | 状态取值 | `index_task` / `knowledge_pipeline_run` | `QUEUED`/`RUNNING`/`SUCCEEDED`/`FAILED`；Pipeline 另加 `CANCELLED` | 已裁决 |
| K3 | `index_task.task_type` 取值 | `knowledge.index_task` | `PARSE`/`CHUNK`/`EMBED`/`INDEX`/`DELETE` | 已裁决 |
| K4 | `document_access.access_level` 取值 | `knowledge.document_access` | `READ`/`WRITE`/`ADMIN`，与 `app.knowledge_permission` 对齐 | 已裁决 |
| K5 | `document_chunk.content` 是否存库 | `knowledge.document_chunk` | **存库** —— 引用溯源与原文回显需要 | 已裁决 |
| K6 | `vector_id` 类型与生成方 | `knowledge.document_chunk` | `varchar(255)`，由本平台生成并作为 Milvus 主键写入 | 已裁决 |

## 附录 A · 阻塞项与解除条件

来自 Phase 0.2B-01 只读审查。**B1–B8 未解除前，不编写 `scripts/init_db.sql`。**

| 编号 | 阻塞项 | 本文档对应章节 | 解除条件 | 状态 |
|---|---|---|---|---|
| B1 | 39 张表字段级设计缺失 | 第二部分 | 第二部分完成 | **已解除** · 42 张表逐表设计完成 |
| B2 | 主键与 ID 策略未定义 | §1 | 决策 1 裁决 | **已解除** · ADR-0015 一 |
| B3 | `thread_id` 唯一约束无落表 | §4 | 决策 4 裁决 | **已解除** · ADR-0015 默认项 4 |
| B4 | 外键关联列名与跨 Schema FK 策略 | §5 | 决策 5 裁决 + 第二部分逐表确定 | **策略已解除**（ADR-0015 默认项 5/6/7），余逐表列名 |
| B5 | `tenant_id` 逐表覆盖范围 | §2 | 决策 2 裁决 | **已解除** · ADR-0015 二、10 |
| B6 | 枚举字段类型载体与取值 | §3、§8 | 决策 3 裁决 | **已解除** · ADR-0015 默认项 3 |
| B7 | Checkpointer Schema 是否纳入 `init_db.sql` | §7 | 决策 7 裁决 | **已解除** · ADR-0015 默认项 9 |
| B8 | `init_db.sql` 与版本化脚本职责划分 | §6 | 决策 6 裁决 | **已解除** · ADR-0015 默认项 8 |

**全部 8 项阻塞项（B1–B8）已解除。** 逐表设计于 ADR-0015 ~ ADR-0019 完成，共 5 份 ADR。

**可延后项**（不阻塞 SQL 初始化）：

| 项 | 目标阶段 | 依据 |
|---|---|---|
| 完整状态机迁移表（合法 / 非法迁移） | Phase 2 | `agent-runtime-development` SKILL 第 352 行 |
| 性能调优索引 | Phase 7 | 基线 §十九 行 2081 |
| PostgreSQL RLS 多租户强化 | 基线「后续」 | 基线 §13.8 行 1549；`CLAUDE.md` §6.2 |
| `knowledge` Schema 字段细化 | Phase 5 | 基线 §十九 行 2026 |
| 审批相关字段深化 | Phase 4 / 6 | `CLAUDE.md` §5.5 |
| `app.skill_definition` 落 DDL | **Phase 4** | 【已裁决】ADR-0017 六；基线 §13.3 行 1461 标注「后续」；`CLAUDE.md` §7 |
| Checkpointer 测试隔离方式 | Phase 0.2B | `enterprise-backend-testing` SKILL 第 335 行 |

## 附录 B · 表清单核对

基线 §13.2 ~ §13.6 共 42 张表，与 `CLAUDE.md` §5.4 的 `app` 12 张表清单一致（ADR-0005 已裁决），表清单本身无冲突。
**Phase 2.0 前置新增 1 张** `runtime.execution_checkpoint_run_ref`（ADR-0036 D1）——
它承载「Checkpoint 引用 ↔ Run」的多对多关系，是**解耦**所必需的载体。

| Schema | 表数 | 表 |
|---|---|---|
| `iam` | 7 | `tenant`、`user`、`role`、`permission`、`user_role`、`role_permission`、`user_department` |
| `app` | 12 | `agent_config`、`config_revision`、`config_snapshot`、`model_provider`、`model_config`、`prompt_template`、`tool_definition`、`tool_revision`、`tool_permission`、`skill_definition`、`knowledge_base`、`knowledge_permission` |
| `runtime` | 13 | `agent_session`、`agent_message`、`agent_task`、`agent_run`、`agent_task_context`、`agent_event`、`worker`、`worker_lease`、`session_lock`、`outbox_event`、`tool_execution`、`execution_checkpoint_ref`、`execution_checkpoint_run_ref` |
| `approval` | 4 | `approval_request`、`approval_record`、`approval_policy`、`approval_event` |
| `knowledge` | 7 | `document`、`document_version`、`document_chunk`、`index_task`、`knowledge_pipeline_run`、`document_tag`、`document_access` |
| **合计** | **43** | |

**初始 DDL 覆盖**：`init_db.sql` 创建上述 43 张表中的 **42 张**；`app.skill_definition` 按 ADR-0017 六 延后至 **Phase 4**，届时通过版本化 SQL 脚本增量补建（见 §9.1）。

**新增表落在哪个脚本** —— `runtime.execution_checkpoint_run_ref` 由
**`scripts/sql/V0002__runtime_data_layer.sql`** 增量补建（ADR-0036 D7）；
`V0002` 同时承担 §2.1.3 的 `idempotency_key` 列与唯一约束（ADR-0035 D6）。

---

## 附录 C · ORM 模型 ≠ DDL

Phase 0.5C-01 落地了首批 13 张表的 ORM 映射（ADR-0023），
Phase 2 切片 A 补入 `runtime.session_lock`，
Phase 2.0 前置补入 `runtime.execution_checkpoint_run_ref`，
Phase 1.1 补入 `iam.role` / `iam.user_role`，
Phase 1.2 补入 `runtime.agent_message`（共 **18 张**）。这一节说明
**ORM 模型与本文档描述的 DDL 是什么关系** —— 避免后续开发者误以为
「改映射等于改表结构」。

### 两者的关系

| | DDL（本文档 + `scripts/sql/V*.sql`） | ORM 模型（`backend/src/enterprise_agent/**/models.py`） |
|---|---|---|
| **角色** | **事实来源** | DDL 的**代码化镜像** |
| **权威性** | 表结构的唯一权威 | 必须与 DDL 一致，一致性由守卫保证 |
| **变更方式** | **版本化 SQL 脚本**（`scripts/sql/V*.sql`） | 修改映射代码 |
| **生效顺序** | 先改 DDL（脚本），再改映射 | 顺序不可颠倒 |

**改表结构的唯一路径是版本化 SQL 脚本** —— ORM 侧**不引入 Alembic**
（ADR-0006）、**不使用 `create_all` / `drop_all`**（CLAUDE.md §6.2）。
`create_all` 在生产环境会静默改表；本工程的架构守卫
（`tests/unit/test_architecture_imports.py`）已把这两者列为**失败项**。

### 一致性由守卫保证

`tests/integration/database/test_orm_consistency.py` 逐表逐列比对
**ORM `MetaData`** 与**真实数据库 catalog**，采用「**约束名逐字 +
取值域 / 类型语义归一化**」的混合口径（ADR-0023 D6）：

- ORM 声明了 DDL 中**不存在**的表 / 列 / 约束 → **失败**；
- 「DDL 有而 ORM 未映射」的表 → **不失败**（分批映射的中间状态是合法的），
  仅在守卫输出中列出未映射表清单供人工对照。

### 已映射的 18 张表

`runtime` 11 张（`agent_session` / `agent_message` / `agent_task` /
`agent_run` / `agent_event` /
`worker` / `worker_lease` / `session_lock` / `outbox_event` /
`execution_checkpoint_ref` / `execution_checkpoint_run_ref`）、
`iam` 4 张（`tenant` / `user` / `role` / `user_role`）、
`app` 3 张（`agent_config` / `config_revision` / `config_snapshot`）。

**其余 25 张表（`iam` 3 张、`app` 9 张、`runtime` 1 张、`approval` 4 张、
`knowledge` 7 张）尚未映射** —— 随对应业务模块落地逐张补
（ADR-0022 D6、ADR-0023 D1）。

> **口径说明**：这里的 **25** 是相对**文档定义的 43 张表**而言
> （43 − 18 = 25）；**初始 DDL 实际落库 42 张**
> （`app.skill_definition` 按 ADR-0017 六 延后至 Phase 4），
> 因此**已落库但未映射**的是 **24** 张。
> 两者相差的正是 `app.skill_definition` —— 它**既未落库、也未映射**，
> 不属于「待映射」清单里可立即开工的部分。
>
> `runtime.session_lock`（Session 互斥的关键表）随 **Phase 2 切片 A**
> 补齐映射；`runtime.execution_checkpoint_run_ref` 随 **Phase 2.0 前置**
> 补齐；`iam.role` / `iam.user_role` 随 **Phase 1.1** 补齐；
> `runtime.agent_message` 随 **Phase 1.2** 补齐 —— 见
> [`phase-2.0a-runtime-orchestration.md`](../development/phase-2.0a-runtime-orchestration.md)、
> [`phase-2.0-prep-deferred-items.md`](../development/phase-2.0-prep-deferred-items.md)、
> [`phase-1.1-iam-login-and-tokens.md`](../development/phase-1.1-iam-login-and-tokens.md)、
> [`phase-1.2-session-persistence.md`](../development/phase-1.2-session-persistence.md)。

### 几条容易踩的约束

1. **约束名逐字对齐 DDL**：ORM 侧对所有约束**显式给出 `name=`**，
   不依赖 `MetaData.naming_convention` 自动生成 —— 单列唯一与复合唯一
   无法用同一个模板表达（ADR-0023 D2）。
2. **全部业务表共享同一份 `MetaData`**：跨 Schema 外键用字符串形式声明
   （`"iam.user.id"`），因此**每个外键目标表都必须已登记**在同一份
   `MetaData` 中，否则 `flush` 抛 `NoReferencedTableError`。
   装配入口是 `application/orm_registry.py` 的**显式导入清单**。
3. **`execution_checkpoint_ref` 不承载 Graph State**：按 CLAUDE.md §5.3，
   该表只存 Run 与 Checkpoint 的关联及执行元数据。**引用与 Run 已解耦**
   （ADR-0036 D1）—— 该表**不含 `run_id`**，「哪个 Run 用了哪个
   checkpoint」由 `runtime.execution_checkpoint_run_ref` 承担。
4. **`fencing_token` 无服务端默认值**：由 `SELECT nextval('runtime.fencing_token_seq')`
   显式取得（ADR-0015 的 ID 策略）。
