# ADR-0017：`app` Schema 表设计与配置版本化模型

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：Phase 0.2B-01 数据库设计核对、`docs/database/database-design.md` §2.5
- **裁决人**：项目负责人
- **前置**： [ADR-0015](0015-database-cross-cutting-conventions.md)（横切规范与核心 ID 策略）、[ADR-0016](0016-iam-schema-design.md)（`iam` Schema）

## 问题

基线 §13.3（行 1448–1478）给出 `app` Schema 的 12 张表与职责，除 `app.prompt_template` 外（ADR-0009 已补字段级说明）**均无字段级定义**。逐表梳理中暴露三个结构性问题：

1. **基线 §12.2 的「配置记录」字段清单不是单表结构** —— 行 1400–1410 列出的 `config_id`、`tenant_id`、`config_type`、`config_version`、`config_content`、`status`、`created_by`、`created_at`、`published_at` 是跨表联合视图，需明确落位；
2. **NULL 语义与唯一约束冲突** —— `app.agent_config.tenant_id IS NULL` 表示全局配置、`app.prompt_template.language` 为空表示默认语言版本，而 PostgreSQL 唯一索引**允许多行 NULL**，直接建模会使唯一约束失效；
3. **主体授权的多态外键** —— `app.tool_permission` 与 `app.knowledge_permission` 的授权主体可能是用户、角色或部门，单一多态列无法建外键约束。

## 决策

### 一、配置版本化三件套

| 层 | 表 | 语义 | 可变性 |
|---|---|---|---|
| 定义 | `app.agent_config` | 「有一份名叫 X 的配置」 | 可改 `current_revision_id` |
| 修订 | `app.config_revision` | 「X 的第 N 版内容」 | 修订后不可改，仅改 `status` |
| 快照 | `app.config_snapshot` | 「某租户某次 Task 冻结用的内容」 | **完全不可变**，无 `updated_at` |

基线 §12.2 行 1400–1410 的「配置记录」字段清单落位如下：

| 基线字段 | 实际落位 |
|---|---|
| `config_id` | `config_revision.config_id` |
| `tenant_id` | `agent_config.tenant_id` |
| `config_type` | `agent_config.config_type` |
| `config_version` | `config_revision.revision_no` |
| `config_content` | `config_revision.config_content` |
| `status` / `created_by` / `created_at` / `published_at` | `config_revision` 同名列 |

引用方向：`runtime.agent_task.config_snapshot_id` → `app.config_snapshot`；`runtime.agent_run.config_revision_id` → `app.config_revision`。二者共同满足基线 §12.2 行 1394–1398 的重试策略要求。

### 二、NULL 语义模式：成对部分唯一索引

对「NULL 表示特殊值」的列，采用成对的部分唯一索引：

```sql
-- 全局作用域
UNIQUE (config_type, name) WHERE tenant_id IS NULL
-- 租户作用域
UNIQUE (tenant_id, config_type, name) WHERE tenant_id IS NOT NULL
```

适用：`app.agent_config`（`tenant_id IS NULL` = 全局配置）、`app.prompt_template`（`tenant_id IS NULL` = 全局模板）。

**不采用** `NULLS NOT DISTINCT`（需 PG 15+）或 `COALESCE` 表达式索引，以避免版本依赖与查询形态复杂化。

### 三、`app.prompt_template.language` 用空串表示默认语言

基线 §13.3 行 1470 写「`language` 为空表示该模板的**默认语言**版本」，而行 1473–1478 的四步回退规则要求「回退到同一 `template_key` 的**默认语言**模板（`language` 为空的那一条）」—— 该条必须唯一。

**裁决**：`language` 类型 `text NOT NULL DEFAULT ''`，**空串**表示默认语言版本；不使用 `NULL`。唯一索引直接生效，不依赖 PostgreSQL 15+ 的 `NULLS NOT DISTINCT`。

应用层回退查询使用 `language = '' OR language = :requested_language`。

### 四、主体授权三列式

`app.tool_permission` 与 `app.knowledge_permission` 统一采用三个可空外键列并存：

| 列 | 类型 | 引用 |
|---|---|---|
| `user_id` | `uuid` | `iam.user.id` |
| `role_id` | `uuid` | `iam.role.id` |
| `department_id` | `varchar(128)` | 外部组织架构编码（ADR-0016 一） |

**约束**：`CHECK (num_nonnulls(user_id, role_id, department_id) = 1)` —— PostgreSQL 内置函数，无需扩展。唯一约束按主体类型分别建部分唯一索引。

### 五、工具与知识库的全局目录 / 租户授权分层

| 表 | 层级 | `tenant_id` |
|---|---|---|
| `app.model_provider` | 全局供应商目录 | 不带 |
| `app.tool_definition` | 全局工具目录（Tool Registry 注册元数据） | 不带 |
| `app.model_config` | 租户级模型配置 | 带 |
| `app.tool_permission` / `app.knowledge_permission` | 租户 / 主体级授权 | 带 |

**两级启用开关**：`app.tool_definition.enabled` 是**平台级**注册开关（是否进入 Tool Registry）；`app.tool_permission.enabled` 是**租户 / 主体级**授权。基线 §5.4 行 709–715 的「工具是否启用 / 用户是否具有工具使用资格 / 是否符合租户工具策略」三问分别落在这两处。

### 六、`app.skill_definition` 本轮只定结构，**不落 DDL**

基线 §13.3 行 1461 将该表标注为「Skill 定义，**后续**」；`CLAUDE.md` §7 明确「`skills/` 与 `memory/` 第一阶段只定义接口，不实现全部功能」。

**裁决**：`app.skill_definition` 的字段结构在本轮确定，但 **Phase 0.2B 的 `init_db.sql` 不创建该表** —— 待 Phase 4 业务 Tool 系统与 Skill 体系一并落地时再创建。

**后果**：表结构定义 42 张，落库表 41 张。`init_db.sql` 需显式注释说明该表的有意缺省。

### 七、其余取值集合

| 项 | 取值 |
|---|---|
| `config_type` | `AGENT_RUNTIME` / `MODEL` / `PROMPT` / `TOOL` / `KNOWLEDGE` / `CONTEXT_POLICY` / `RISK_POLICY` / `CONCURRENCY_POLICY`（对应基线 §12.1 行 1373–1384） |
| `config_revision.status` / `tool_revision.status` / `agent_config.status` | `DRAFT` / `PUBLISHED` / `ARCHIVED` |
| `tool_permission.permission_level` | `USE` / `APPROVE` / `ADMIN` |
| `knowledge_permission.access_level` | `READ` / `WRITE` / `ADMIN` |
| `provider_type` | `OPENAI` / `ANTHROPIC` / `OLLAMA` / `QWEN` / `AZURE` / `OTHER` |
| `api_style` | `OPENAI_COMPATIBLE` / `ANTHROPIC` / `OLLAMA` |

## 落地动作

- `docs/database/database-design.md` §2.5 ~ §2.7 —— 写入本 ADR 结论，新增 §2.7「跨表设计模式」（四个模式）。
- 正式架构基线**本次不修改** —— 全部结论落在基线留白范围内，未新增表、未新增字段类别。

## 影响

- `app` Schema 的 12 张表设计定稿，字段级阻塞项在 `app` 范围解除。
- `app.agent_config` 与 `app.prompt_template` 的全局作用域靠部分唯一索引保证，不再依赖应用层去重。
- `app.skill_definition` 不落 DDL —— Phase 0.2B 脚本需注释说明；Phase 4 需补建该表（届时走版本化 SQL 脚本增量，不改 `init_db.sql`）。
- 凭据全部以 `credential_ref` 安全引用存储，三处统一命名（`model_provider` / `model_config` / `tool_revision`），由 Credential Resolver 解析。
