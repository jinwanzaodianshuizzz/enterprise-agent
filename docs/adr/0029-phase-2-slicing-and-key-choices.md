# ADR-0029：Phase 2 切片规划与三项关键技术选型

- **状态**：Accepted
- **日期**：2026-12-05
- **来源**：Phase 2 实施规划（基线 §十九 Phase 2 的 14 项开发内容拆解）+ 项目负责人确认
- **关联**：[ADR-0022](0022-database-access-foundation.md)（数据库访问基础层与自建连接池）、
  [ADR-0015](0015-database-cross-cutting-conventions.md)（Checkpointer 归属：本仓库不建不改）、
  [ADR-0012](0012-maintenance-worker-app-entry.md)（`apps/maintenance_worker/` 在 Phase 2 创建）、
  [ADR-0024](0024-redis-client-foundation.md)（Redis 客户端归属体例，本阶段沿用其做法）、
  [ADR-0027](0027-phase-numbering-mapping-and-phase1-acceptance-trim.md)（子阶段口径）、
  [Phase 2 台账](../development/README.md)
- **裁决人**：项目负责人

## 问题

基线 §十九 Phase 2「Runtime 与异步执行」含 **14 项开发内容**：

> Session Manager · Task Manager · Run Manager · RabbitMQ · Agent Worker ·
> Scheduler · Outbox · Lease · Heartbeat · Fencing Token ·
> LangGraph Postgres Checkpointer · Event Manager · SSE Gateway ·
> 前端 SSE 流式接收与生成中断（ADR-0027 D2 后置项）

一次性交付有三重风险：

1. **周期过长、中途难纠偏** —— 三块新技术（RabbitMQ / Checkpointer / SSE）
   同时进场，问题叠在一起难以定位；
2. **风险叠加** —— 三块技术的失败模式**互相掩盖**时极难排查；
3. **与基线自身的原则相悖** —— 基线 §十九 前言写的是
   「采用**纵向闭环优先**的方式，不建议先把所有模块的空壳全部建立」，
   而 14 项一起做恰恰是「横向铺开」。

同时有三处**规格留白**必须先裁决，否则实现无从下手：

| # | 留白 | 现状 |
|---|---|---|
| 1 | Outbox 的**消息契约** | `payload` 是 `jsonb` 列，`append()` 收裸 `dict[str, Any]`；**有存储、无契约**。`event_type` 是自由 `Text`（无 CHECK、无枚举） |
| 2 | Checkpointer 的**连接池** | 需独立包 `langgraph-checkpoint-postgres`，其自带 `psycopg-pool` —— 会与仓库自建池（ADR-0022）**并存成三套池** |
| 3 | 切片**粒度** | 见上 |

## 决策

### D1 —— Phase 2 切成四个可独立验收的切片

| 切片 | 内容 | 外部依赖 | 对应基线验收 |
|---|---|---|---|
| **A 编排内核** | `runtime/ports/` 协议 + Session/Task/Run Manager + `session_lock` ORM 与 Repository + Checkpoint Coordinator + `apps/` 装配骨架 | **无**（纯 PostgreSQL） | Session、Task、Run 状态正确；重复消息不重复创建 Run；同一 Session 不并行活动 Run |
| **B 消息与执行** | RabbitMQ 客户端 + Outbox Publisher + Agent Worker 消费 + Lease / Heartbeat / Fencing Token | RabbitMQ | — |
| **E 接入层与配置发布** | Task 创建端点 + 幂等键读取点 + 默认配置快照发布路径 + Worker 回写 assistant 消息 + R3 生效 | RabbitMQ | 用户提交 → Task 落库 → Outbox → MQ → Worker 执行 → assistant 消息带 `task_id` |
| **C 流式与可观测** | Event Manager + SSE Gateway + Checkpointer 接入 + 前端 SSE 流式与生成中断 | RabbitMQ + Redis + Checkpointer | SSE 支持断线重连 |
| **D 故障恢复** | Scheduler + Maintenance Worker + 故障恢复扫描 | RabbitMQ | Worker 重启后可以恢复任务 |

**依赖有序**：A 无外部依赖 → B / C 依赖 RabbitMQ → D 依赖 B（恢复要处理在途 Run）。

> **修订（2026-12-07 · [ADR-0041](0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1）** ——
> **切片序列由四个增为五个**，新增 **E 接入层与配置发布**，置于 **C 之前**：
> 依赖序为 **A → B → E → C → D**。
> **上文小节标题「切成四个可独立验收的切片」为初版口径** —— 现行切片序列为五个
> （A / B / E / C / D）。
> **E 必须在 C 之前的原因** —— C 的「前端 SSE 流式与生成中断」需要一个异步入口，
> 而当前唯一的消息入口 `POST /sessions/{id}/messages` 是同步执行、不落 Task、
> 不产出可流式的事件。
> **切片 A / B / C / D 的内容、依赖与验收全部不变。**

**为什么切片 A 排在最前**：它是唯一**无外部依赖**的切片，且 `runtime/` 已有
**17 个数据层原子原语**（`claim_queued` / `heartbeat` / `renew` / `release` /
`next_seq` / `mark_published` 等）可直接复用 ——
切片 A 是**在其上建编排层**，而不是从零写数据访问。

> **修订**：2026-12-05 —— 上文「**17 个**数据层原子原语」**与代码对不上**：
> 实测 8 个 Repository 的**自有 public async 方法共 28 个**（含 `create` / `list_*` /
> `append`），另有基类继承的 `find_by_id` / `get_by_id` 各 8 个、
> 模块级 `next_fencing_token` 1 个 —— 「17」对不上任何口径。
> **本 ADR 的切片划分决策不变**（结论「切片 A 是建编排层而非从零写数据访问」依然成立，
> 只是可复用面比原先记的大）。真实清单见
> [`phase-2.0a-runtime-orchestration.md`](../development/phase-2.0a-runtime-orchestration.md) §2.4。

**切片 A 的连带事项**：「重复消息不重复创建 Run」需要幂等键设计
（基线 §6.2 要求 `(task_id, attempt)` 唯一 + Outbox 事件唯一 ID），
而现有 `outbox_event` **只有主键保证、无业务幂等约束**。
该能力在切片 B 才真正用到，但**接口要在切片 A 留好** ——
否则切片 B 要回头改 A 的接口。

**替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 14 项一次做完 | 周期长、风险叠加；与基线「纵向闭环优先」相悖 |
| 先做最小可跑闭环（Task → Outbox → MQ → Worker） | 跑得最快，但基线 6 条验收只能完成 2 条；且 Session 并发约束、Checkpointer、SSE 全往后堆，Phase 2 周期反而更长 |

### D2 —— Outbox 消息契约用 **pydantic 模型**定义

每类消息定义 pydantic 模型（**事件类型枚举 + 版本字段**），序列化进 `payload`。

**理由**：

- 现状 `append()` 收**裸 `dict`** —— 字段拼错在运行时才暴露，
  且 `event_type` 作为自由 `Text` **无法加 CHECK 约束**，
  事件类型取值域**从未收敛**；
- 强类型 + 枚举 + 版本字段 → 可校验、可演进；
- 与 Phase 1.0 的做法一致（`ChatModel` / `AgentExecutionResult` 等均为 pydantic 模型）。

**替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 保持裸 `dict`，契约只写在文档里 | 改动最少，但字段拼错无信号、`event_type` 无法收敛为枚举；且文档不是**可执行的**契约 |

### D3 —— Checkpointer **接受上游自带池**

装独立包 `langgraph-checkpoint-postgres`，用其自带的 `psycopg-pool`。

**理由**：

- Checkpointer 的表**由它自己创建，本仓库不建不改**（ADR-0015 横切约定 9）——
  它内部用自己的池是自洽的；
- 自建适配层需**重写连接管理**，且偏离上游 API，
  上游升级时适配层易碎（与 Phase 1.0「不引入 `openai` 厂商类型渗进接口层」
  的立场同源 —— **不为了统一而偏离上游**）；
- 代价（**明示接受**）：仓库多一套池（`psycopg-pool` 与自建池并存），
  连接总数需在 Phase 7 压测时重新核算。

**替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 自建适配层复用仓库现有池 | 多写一层适配代码、偏离上游 API、升级需重新适配；收益仅是「池统一」 |

### D4 —— 本 ADR **不**裁决的事项（防止顺手扩大范围）

- **RabbitMQ 版本约束**、队列拓扑细节、死信策略 → 切片 B 规格；
- **`EA_RABBITMQ_*` 配置项的具体清单** → 切片 B 规格；
- **测试栈 RabbitMQ 实例的端口与口令** → 切片 B 规格；
- **Outbox 消息的具体类型清单** → 切片 B 规格（切片 A 只留接口与幂等键位置）；
- **前端脚手架是否提前** → 单独立项（见台账待办）。

## 影响

- **Phase 2 的实施路径被固定为四步递进**，每个切片单独出规格、单独验收。
- **Outbox 从「有存储无契约」变为「有契约」** —— D2 顺带解决
  `event_type` 无法收敛为枚举的问题。
- **连接池总数增加** —— D3 的代价已明示，Phase 7 压测需重新核算。
- **不引入任何运行时代码、配置项、表结构、生产依赖** —— 本 ADR 是规划与选型，
  实际落地在四个切片规格中分别进行。

> **就地修订（2026-12-07 · [ADR-0041](0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1）** ——
> 上文「**四步递进**」「**四个切片规格**」为初版口径 ——
> Phase 2 的实施路径现为**五步递进**（A → B → **E** → C → D），
> 实际落地在**五个**切片规格中分别进行。
> 新增的「E 接入层与配置发布」承接 Task 创建端点、幂等键读取点、
> 默认配置快照发布路径与 Worker 回写 assistant 消息。
> **本 ADR 的 D1 ~ D4 决策本身不变**（D1 的切片表已就地增 E 一行）。
- **`aio-pika` 的引入有明确前置条件**（切片 B）：
  ① SDK 归属表里 `aio_pika` 条目从「预留（已落地=False）」转为「已落地受限条目」，
  否则架构守卫规则五**不做越界判定**；
  ② **规则五覆盖组合层 `apps/`** —— Worker 消费代码**不得直接** `import aio_pika`，
  必须经 `runtime/ports/` 窄接口拿能力；
  ③ `tests/unit/test_future_resource_contracts.py` 的**生产依赖清单断言**
  与**配置项数量断言**须同步更新。

## 落地动作

1. 台账（`docs/development/README.md`）补 Phase 2 切片规划、三项决策与关键技术事实 —— ✅ 已完成。
2. 切片 A 单独出规格（`docs/development/phase-2.0a-runtime-orchestration.md`）与票据。
3. 切片 B ~ D 的规格在各自切片启动前产出。

## Further Notes

- **本 ADR 的三项决策均由项目负责人于 2026-12-05 逐条确认**：
  切片粒度（四切片递进）/ 消息契约（pydantic 模型）/ Checkpointer 池（接受上游自带）。
- **调研依据**：`aio-pika` 在 `uv.lock` 零命中（全新引入）；
  `langgraph` 1.2.25 不含 postgres checkpointer 实现；
  `infrastructure/future_contracts.py` 已把 `aio_pika` 的归属路径钉死为
  `infrastructure/rabbitmq`；`deploy/compose/compose.test.yaml` 无 RabbitMQ 实例。
- **待确认**：切片 A 的具体模块划分与状态机边界，随切片 A 规格裁决。

## 修订

- **2026-12-05 · 「17 个数据层原子原语」勘误** —— 本 ADR §D1 与
  `docs/development/README.md` 均称「`runtime/` 已有 **17 个**数据层原子原语
  （`claim_queued` / `heartbeat` / `renew` / `release` / `next_seq` / `mark_published` 等）」。
  **实测对不上**：8 个 Repository 的**自有 public async 方法共 28 个**
  （含 `create` / `list_*` / `append`），加基类继承的 `find_by_id` / `get_by_id` 各 8 个，
  加模块级 `next_fencing_token` 1 个 —— 「17」对不上任何口径（最接近的口径勉强凑到 17，
  但那样会漏掉 `next_seq`）。
  **本 ADR 的切片划分决策不受影响** —— 结论「切片 A 是建编排层而非从零写数据访问」
  依然成立，只是可复用面比原先记的大。
  真实清单见
  [`phase-2.0a-runtime-orchestration.md`](../development/phase-2.0a-runtime-orchestration.md) §2.4。
- **2026-12-05 · 「待确认：切片 A 的具体模块划分与状态机边界」已闭环** ——
  该留白由 [ADR-0032](0032-runtime-orchestration-state-and-concurrency-contract.md)
  D1 / D2（状态机收口与迁移表）、D3 ~ D5（Session 互斥语义）承担架构裁决，
  实现契约落
  [`phase-2.0a-runtime-orchestration.md`](../development/phase-2.0a-runtime-orchestration.md)
  §14 实施决策清单 D1 ~ D19。**本 ADR 的四项决策（D1 ~ D4）均未因此改变。**
- **2026-12-07 · 切片序列增为五个（新增「E 接入层与配置发布」）** ——
  [ADR-0041](0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1 裁决：
  Phase 2 由四个切片增为五个，**新增切片 E**（Task 创建端点 + 幂等键读取点 +
  默认配置快照发布路径 + Worker 回写 assistant 消息 + R3 生效），**置于 C 之前** ——
  依赖序 **A → B → E → C → D**。
  **本 ADR 的 D1 切片表已就地更新**（增 E 一行 + 就地修订块），
  **D2 ~ D4 与 D1 的其余内容不变**；A / B / C / D 四个切片的
  内容、依赖与验收**全部维持**。
