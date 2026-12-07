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

`runtime` 域的逐表裁决项（编号 R1 ~ R14）**全部采纳推荐方案**，逐条结论的
权威清单是 [`docs/database/database-design.md`](../database/database-design.md)
§2.2「`runtime` Schema 裁决项汇总」。

**本 ADR 不重复该表** —— `R` 编号由那张汇总表拥有
（ADR-0031 D3：编号空间按文档隔离）；本 ADR 保留的是上文 §一 ~ §五 的
**理由与上下文**，以及 §七 ~ §八 的补充约定。

> **修订（2026-12-06 · ADR-0039 D3）**：§2.2 汇总表的 **R3**
> （`agent_message.task_id` / `run_id` 可空性）中「**助手消息必须有 `task_id`**」
> 这一义务**推迟到 Phase 2 切片 B**（Task 真正产生时）生效。
> **Phase 1.2**（消息落库的第一阶段）产出的消息，其 `task_id` / `run_id`
> **一律为 NULL**。
> **理由**：`runtime.agent_task.config_snapshot_id` 是 `NOT NULL` 且外键指向
> `app.config_snapshot`，而 Phase 1.0 的模型配置来自环境变量，PG 里没有任何
> 配置数据 —— 建不出 Task 行。**这是显式推迟，不是默默违反**。
> 修订留痕见
> [ADR-0039](0039-phase-1.2-session-persistence-and-message-persistence.md) D3。
>
> **就地指针（2026-12-07）** —— 切片 B 已落地，但上句「推迟到 Phase 2 切片 B
> 生效」**未兑现**：该义务的生效时点随 **Task 创建端点**落地而定（见文末
> 「修订」段）。本块的**决策本身不变**。
>
> **就地指针（2026-12-07 · [ADR-0041](0041-task-creation-endpoint-and-config-snapshot-provenance.md) D4）** ——
> **R3 的适用范围已收窄、生效时点已定案**：
> ① **适用范围** —— 「助手消息必须有 `task_id`」**只约束「经 Task 执行的
> 助手消息」**；同步路径（`POST /sessions/{id}/messages`）产出的 assistant 消息，
> 其 `task_id` / `run_id` **继续恒为 `NULL`**；
> ② **生效时点** —— **随 Phase 2 切片 E 落地而生效**
> （切片 E 承接 Task 创建端点、幂等键读取点、默认配置快照发布路径，
> 并新增「Worker 执行后回写 assistant 消息并带上 `task_id` / `run_id`」的写入）。
> 详见 [ADR-0041](0041-task-creation-endpoint-and-config-snapshot-provenance.md) D4
> 与 [ADR-0039](0039-phase-1.2-session-persistence-and-message-persistence.md) D3
> 的就地指针。**本块的两列可空性裁决不变**（`task_id` / `run_id` 仍为可空）。
>
> **就地指针（2026-12-07 · Phase 2.0e 已落地）** —— 上句 ②「**随 Phase 2 切片 E
> 落地而生效**」**已兑现**：切片 E（`EA-2E0-T01 ~ T07`）已于 2026-12-07 实施完毕，
> **R3 自此生效** —— 经 Task 执行的 assistant 消息**必带** `task_id` / `run_id`
> （落点：`backend/apps/agent_worker/consumer.py` 的回写路径）；
> **同步路径**的 assistant 消息**继续恒为 `NULL`**（适用范围不变）。
> **两列仍为可空** —— R3 是**应用层义务**，不是 DDL 约束。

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

## 修订

* **2026-12-06** —— 初版裁决通过（§一 ~ §八 + §2.2 R1 ~ R14）。
* **2026-12-06** —— §2.2 **R3** 中「助手消息必须有 `task_id`」的义务经
  [ADR-0039](0039-phase-1.2-session-persistence-and-message-persistence.md) D3
  推迟到 **Phase 2 切片 B** 生效；Phase 1.2 产出的消息两列恒为 `NULL`。
* **2026-12-07** —— 上条推迟的**生效时点订正**：切片 B 已于 2026-12-07 落地，
  但该义务**仍未生效**（切片 B 不拥有消息落库路径；`config_snapshot_id` 的
  创建路径属 Phase 6 配置中心）—— 实际生效时点随 **Task 创建端点**
  （[ADR-0038](0038-task-idempotency-key-source.md) D6 ~ D7）落地而定。
  详见 ADR-0039 的「修订」段；本 ADR 的其余决策不变。
* **2026-12-07 · R3 的适用范围收窄与生效时点定案
  （[ADR-0041](0041-task-creation-endpoint-and-config-snapshot-provenance.md) D4）** ——
  ① **适用范围收窄** —— 「助手消息必须有 `task_id`」**只约束「经 Task 执行的
  助手消息」**；同步路径（`POST /sessions/{id}/messages`）产出的 assistant 消息，
  其 `task_id` / `run_id` **继续恒为 `NULL`**；
  ② **生效时点** —— **随 Phase 2 切片 E 落地而生效**
  （切片 E 承接 Task 创建端点、幂等键读取点、默认配置快照发布路径，
  并新增「Worker 执行后回写 assistant 消息并带上 `task_id` / `run_id`」的写入）。
  **本 ADR 的其余决策不变** —— `agent_message.task_id` / `run_id`
  **两列仍为可空**。
* **2026-12-07 · R3 已生效（Phase 2.0e 落地）** —— 切片 E
  （`EA-2E0-T01 ~ T07`）实施完毕，**R3 自此生效**：
  ① **适用范围不变** —— 只约束「经 Task 执行的助手消息」；
  ② **落点** —— `backend/apps/agent_worker/consumer.py` 的回写路径
  （先落 assistant 消息、再转 Run / Task 终态，同一事务）；
  ③ **同步路径不变** —— `POST /sessions/{id}/messages` 的 assistant 消息
  `task_id` / `run_id` **继续恒为 `NULL`**；
  ④ **两列仍为可空** —— R3 是应用层义务，不是 DDL 约束。
