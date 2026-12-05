# ADR-0018：`approval` 与 `knowledge` Schema 表设计

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：Phase 0.2B-01 数据库设计核对、`docs/database/database-design.md` §2.8 ~ §2.11
- **裁决人**：项目负责人
- **前置**： [ADR-0015](0015-database-cross-cutting-conventions.md)、[ADR-0016](0016-iam-schema-design.md)、[ADR-0017](0017-app-schema-design.md)

## 问题

基线 §13.5（行 1497–1504）给出 `approval` Schema 4 张表、§13.6（行 1506–1518）给出 `knowledge` Schema 7 张表，均只有表名与一行职责，**无字段级定义**。

逐表梳理中暴露两个结构性问题：

1. **`approval_request` 与 `tool_call_id` 的唯一性冲突** —— 基线 §6.4 行 848 要求「参数变更后必须重新审批」，若对 `(tool_call_id)` 建唯一约束，同一 Tool Call 的第二次审批请求将无法落库；
2. **PG 与 Milvus 的连接点未定义** —— 基线 §13.6 行 1518 明确「向量本身存放在 Milvus，不将大规模向量直接存入 PostgreSQL」，但未说明切片记录如何关联向量。

## 决策

### 一、审批域

**`approval.approval_request`** —— 三向关联全部 NOT NULL：`task_id` / `run_id` / `tool_call_id`（基线 §6.4 行 845）；`parameter_hash` 用于检测参数变更并触发重新审批；`expires_at` 为有效期截止时刻，默认 24 小时且可配置（ADR-0008）；`decided_by` 取自服务端认证上下文。

**不设 `(tool_call_id)` 唯一约束** —— 参数变更后必须重新审批，同一 Tool Call 可有多条审批请求。

**`approval.approval_record`** —— 审批动作只追加留痕，无 `updated_at`。拒绝、超时、取消各写一条记录（基线 §6.4 行 851）。

**`approval.approval_policy`** —— 覆盖基线 §5.5 行 166–169 的全部策略维度：租户维度、风险等级、审批角色、指定审批用户、审批超时时间。`validity_hours` 默认 `24`（ADR-0008）。多策略命中时按 `priority` 降序取第一条。

`timeout_action` 取值 `REJECT` / `CANCEL`，**不含 `AUTO_APPROVE`** —— 超时自动通过等于绕过审批，与基线 §6.2 行 807「CRITICAL：强制审批及业务系统最终授权」冲突。

**`approval.approval_event`** —— 与 `runtime.agent_event` **保持分离**：前者是审批域内的事件流水，后者是 Agent 执行的统一事件流（基线 §11.1，已含 `APPROVAL_REQUIRED` / `APPROVAL_COMPLETED` 两个类型）。基线 §13.4 / §13.5 将两者分列，本设计维持该分列。

### 二、知识库域

**`knowledge.document`** —— 承载基线 §10.3 行 1178–1188 的 9 种文档状态。

**`knowledge.document_version`** —— `(document_id, version_no)` 唯一；记录 `parser_version`（MinerU 版本，基线 §10.1）。

**`knowledge.document_chunk`** —— **不存向量列**。`vector_id`（`varchar(255)`）是 PostgreSQL 与 Milvus 之间唯一的连接点，用于删除文档时清理 Milvus 记录。切片正文 `content` 存库，供引用溯源与原文回显。

**`knowledge.index_task`** —— 覆盖基线 §10.3 行 1195「索引失败重试」，`attempt` 递增。

**`knowledge.knowledge_pipeline_run`** —— 覆盖基线 §10.3 行 1196「增量索引」，`run_type` = `FULL` / `INCREMENTAL`。

**`knowledge.document_access`** —— 文档级权限，与 `app.knowledge_permission`（库级授权）构成两个层级；在**检索后复核**阶段生效（基线 §10.5 行 1272）。采用 §2.7 模式二的主体三元组结构。

### 三、`document_version.parsed_content` 不落库

解析后的正文可能达数十 MB 量级。建议**不在 PostgreSQL 存解析正文**，改为 `parsed_object_key` 指向对象存储中的解析产物，Pipeline 在切片阶段流式读取。

切片正文 `content` 则**存库** —— 单切片体量可控，且引用溯源与原文回显需要它。

## 裁决记录

2026-12-02，项目负责人裁决「都取推荐」，本 ADR 全部 13 项裁决项
（`approval` 域 P1–P7、`knowledge` 域 K1–K6）均按推荐方案采纳。

**这 13 项的逐条结论不在本 ADR 重复列出** —— 权威清单是
[`docs/database/database-design.md`](../database/database-design.md) 的
§2.9「`approval` Schema 裁决项汇总」与 §2.11「`knowledge` Schema 裁决项汇总」；
`P` / `K` 两套编号由那两张汇总表拥有（ADR-0031 D3：编号空间按文档隔离）。
本 ADR 保留的是**这些裁决的理由与上下文**（上文 §一 ~ §三）。

## 影响

- `approval` 与 `knowledge` 两个 Schema 的 11 张表设计定稿，42 张表的字段级设计全部完成，Phase 0.2B-01 的 B1 阻塞项解除。
- `init_db.sql` 具备编写条件，但需先收敛本文档与 `docs/database/database-design.md` 中的裁决项，并完成基线回写。
- 审批域与执行域的事件流分离 —— SSE 侧需分别消费 `runtime.agent_event` 与 `approval.approval_event` 两条流。
- Milvus 记录的清理依赖 `document_chunk.vector_id`，删除文档时必须成对清理。
