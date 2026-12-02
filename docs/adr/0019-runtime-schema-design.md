# ADR-0019：`runtime` Schema 表设计与逐表裁决项

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：Phase 0.2B-01 数据库设计核对、`docs/database/database-design.md` §2.1 ~ §2.2
- **裁决人**：项目负责人
- **前置**： [ADR-0015](0015-database-cross-cutting-conventions.md)（横切规范与核心 ID 策略）

## 问题

基线 §13.4（行 1480–1495）给出 `runtime` Schema 的 12 张表与职责，**无任何字段级定义**。`runtime` 是核心执行链路（Task / Run / Event / Worker / Outbox），字段级设计是 `scripts/init_db.sql` 的前提。

逐表梳理中暴露的主要问题：

1. `runtime.agent_event` 的唯一约束 `(task_id, seq)` 是 **Task 内**递增（基线 §11.2 行 1341），但 SSE 断线重连按 **Session 级**补发（基线 §11.3 行 1361–1363）—— 二者层级不一致，索引设计必须显式处理；
2. 「同一 Session 同一时刻只允许一个活动 Run」（基线 §9.2 行 987）若只靠应用层检查，在多 Worker 抢占下会失守；
3. 基线 §11.2 行 1337 的「唯一约束」与 §13.7 行 1525 的「建议」对同一约束给出两种规范强度。

## 决策

### 一、`thread_id` 与 Session 的绑定

`runtime.agent_session.thread_id` 独立列，`UNIQUE NOT NULL`，与 `session_id` 一一对应（承接 ADR-0015 默认项 4）。LangGraph Checkpointer 使用的 `thread_id` 值必须与该列一致。

### 二、`agent_event` 的 `seq` 层级与索引

`seq` 为 **Task 内**单调递增（基线 §11.2 行 1341），唯一约束 `(task_id, seq)`（基线 §11.2 行 1337 的硬性表述为准）。

SSE 补发是 Session 级（基线 §11.3 行 1361–1363），因此索引为 `(session_id, task_id, seq)` —— 保证按会话顺序扫描时 `seq` 有序。

### 三、`session_lock` 用部分唯一索引实现 Session 互斥

```sql
UNIQUE (session_id) WHERE released_at IS NULL
```

把「一个 Session 一个活动 Run」从应用层检查变成数据库约束，直接对应基线 §9.2 行 991–993「不能只依赖 Redis Lock 实现最终并发安全」。本表**不依赖 Redis**。

### 四、`worker_lease.fencing_token` 由全局序列分配

`bigint`，PostgreSQL 全局序列，全局单调递增（ADR-0015 三）。所有关键状态写入以 `WHERE fencing_token = :current` 原子条件更新，受影响行数为 0 即判定失效（基线 §9.5 行 1100–1102）。

### 五、`tool_execution` 的错误字段分层

| 列 | 内容 | 约束 |
|---|---|---|
| `error_code` | `ToolError.code` | 【基线】ADR-0010 |
| `error_category` | `ToolError.category`（九类枚举） | 【基线】ADR-0010 |
| `error_message` | **面向 Agent 的**安全错误信息 | 【基线】§5.7 行 776 |
| `error_details` | 内部诊断信息 | 写入前经脱敏器过滤；**不存完整堆栈** |

`error_details` 存储范围裁决：**存储**，但写入前必须经脱敏器过滤密钥、敏感请求头与内部堆栈 —— 基线要求的是「不返回给 LLM」，未要求不存储；同时要求不把明文密钥与完整堆栈写入库。

### 六、逐表裁决项（全部采纳推荐）

| # | 裁决项 | 结论 |
|---|---|---|
| R1 | `agent_message.role` 取值 | `user` / `assistant` / `system` / `tool` —— 面向业务语义命名，应用层负责与 LangGraph 的 `human`/`ai`/`tool`/`system` 映射 |
| R2 | `agent_message.seq` 作用域 | **Session 内**单调递增；唯一约束 `(session_id, seq)` |
| R3 | `agent_message.task_id` / `run_id` 可空性 | 均为可空；助手消息必须有 `task_id`，由应用层保证 |
| R4 | `agent_task_context` 与 `agent_task` 的关系 | **1:N** —— 同一 Task 可有多个不同 `context_type` 的上下文条目 |
| R6 | `agent_task` / `agent_run` 错误字段形态 | `error_code` 取统一错误分类枚举（含 `INTERNAL_ERROR`）；`error_message` 为面向用户的说明 |
| R7 | `worker.status` 取值 | `IDLE` / `BUSY` / `DRAINING` / `LOST` |
| R9 | `outbox_event.status` 是否保留 | **保留** —— `PENDING` / `PUBLISHED` / `FAILED`，用于区分永久失败与待重试 |
| R10 | `tool_execution.tool_revision_id` 是否需要 | **保留** —— 记录执行时实际使用的工具修订 |
| R11 | `tool_execution.status` 取值 | `PENDING` / `RUNNING` / `SUCCEEDED` / `FAILED` / `TIMEOUT` / `REJECTED`（审批拒绝） |
| R12 | `error_details` 存储范围 | 存储，经脱敏器过滤；**不存完整堆栈** |
| R13 | `(task_id, seq)` 规范强度 | 以基线 §11.2 行 1337 的硬性表述为准；**已回写基线 §13.7** 统一为正式约束 |
| R14 | `agent_session` 归档 / 软删除字段 | **不新增** —— 删除语义统一用状态位表达；会话清理走维护任务 |

### 七、`runtime.worker` 不携带 `tenant_id`

Worker 是平台级资源，非租户业务数据（ADR-0015 默认项 10）。

### 八、`execution_checkpoint_ref` 只存引用

不保存 Graph State，不直接修改 Checkpointer 内部表结构（`CLAUDE.md` §5.3、基线 §13.1 行 1432、§13.8 行 1546）。恢复时以 Checkpointer 中实际可用的状态为准。

## 落地动作

- `docs/database/database-design.md` §2.1 ~ §2.2 —— 逐表裁决项写入结论，`§2.2` 汇总表状态更新。
- 正式架构基线 §13.7 —— 已回写（`(task_id, seq)` 升为正式约束、落表明确、索引与 tenant_id 表述补齐）。

## 影响

- `runtime` Schema 的 12 张表设计定稿，42 张表的字段级设计全部完成。
- `agent_event` 索引按 `(session_id, task_id, seq)` 建立，SSE Session 级补发不会退化为全表扫描。
- `session_lock` 的部分唯一索引把 Session 互斥下沉到数据库，是基线 §9.2 硬性要求的直接落实。
- `error_details` 落库需配套脱敏器 —— 该脱敏逻辑与 Tool Executor 的敏感参数脱敏（基线 §5.6 行 753）应复用同一实现。
