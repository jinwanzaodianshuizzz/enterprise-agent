# Phase 2.0c · 切片 C：流式与可观测（规格）

> **章节索引**：§1 背景与目标 · §2 工程现状核对 · §3 用户故事 · §4 术语澄清与分层落位 · §5 模块职责与边界 · §6 核心组件与关系 · §7 事件模型与契约 · §8 Event Manager · §9 Harness 侧事件产生 · §10 Worker 侧事件产生与 Checkpointer 接入 · §11 SSE Gateway 契约 · §12 取消（生成中断）· §13 前端改造 · §14 依赖、配置项与装配 · §15 测试策略与验收标准 · §16 明确不在本阶段范围内的内容 · §17 交付物清单 · §18 实施记录 · §19 Further Notes。

> **状态**：**✅ 已实施**（2026-12-07；票据 `EA-2C0-T01 ~ T08` 全部落地；实施记录见 §18）。
> **依据**：[ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md) D1 ~ D14（切片 C 的架构决策）、
> [ADR-0029](../adr/0029-phase-2-slicing-and-key-choices.md) D1 ~ D4（切片划分与技术选型）、
> [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md) D1 / D4（Ports 通道契约与执行权校验点落位）、
> [ADR-0034](../adr/0034-runtime-messaging-contract-and-queue-topology.md)（消息契约与队列拓扑）、
> [ADR-0036](../adr/0036-checkpoint-reference-run-decoupling.md)（引用与 Run 解耦）、
> [ADR-0040](../adr/0040-phase-1.3-minimal-chat-frontend-stack-and-state.md) D2 / D5 / D7（前端栈、令牌存储、回源重拉）、
> [ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1 / D4（切片序列与 R3 适用范围）、
> [ADR-0015](../adr/0015-database-cross-cutting-conventions.md) 默认采用项 9（Checkpointer 归属）、
> [ADR-0025](../adr/0025-health-check-readiness-model.md) D4（Redis 不进 readiness）、
> [ADR-0031](../adr/0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与就地修订纪律）、
> `CLAUDE.md` §4 红线 5、§5.3、§5.9、§6.1（架构守卫九条）、§6.4（测试规范）、
> `Enterprise Agent V2.0 架构与实现设计文档.md` 第十一章（SSE Event Manager）、§14.3（任务取消）。
> **不引入**规格未定义的功能。

---

## 1. 背景与目标

### 1.1 问题陈述

切片 A（编排内核）、切片 B（消息与执行）、切片 E（接入层与配置发布）已先后落地。
到 2026-12-07，Phase 2 的**核心链路**已能跑通：

> 用户认证 → Session → Task → Outbox → RabbitMQ → Worker → Agent Engine → LangGraph

但这条链**止于 LangGraph**。基线 §十八列出的核心开发优先级还有**三段**没接上：

> …… → LangGraph → **Checkpoint → AgentEvent → SSE**

对应到切片 C 的四句交付物 —— **Event Manager、SSE Gateway、Checkpointer 接入、
前端 SSE 流式与生成中断** —— 开工前的实测状态是**协议有、表有、端点无、客户端无**：

| 交付物 | 现状 |
|---|---|
| Event Manager | `EventPort` **只有协议、零实现、零调用方**；`runtime/event/` 只有 `models.py` + `repository.py` |
| `AgentEvent.seq` 分配 | 读-改-写，靠唯一约束兜底 |
| SSE Gateway | 全仓**零** `text/event-stream` / `StreamingResponse` / `EventSource` |
| Checkpointer 接入 | `langgraph-checkpoint-postgres` **未安装**；`compile()` **不传 checkpointer**；`execution_checkpoint_ref` 是**空表** |
| 前端 SSE 与中断 | `frontend/src/` **零命中**；前端**完全没调**切片 E 刚交付的 `POST /sessions/{id}/tasks` |

更要紧的是**三处链路级缺口**：

1. **前端看不见流** —— 前端走的是**同步** `POST /sessions/{id}/messages`，
   一次请求内跑完 Agent 才有答案。**没有可流的内容**；
2. **没有可取消的 Run** —— Task 状态机**已支持** `CANCEL_REQUESTED → CANCELLED`，
   但**全仓无取消端点、无取消实现**，基线 §十四 14.3 的四类取消情形一条都没落地；
3. **执行过程不可观测** —— 一次执行内部发生了什么（模型调了几次、耗时多久、
   在哪个节点失败）**只存在于日志里**，用户看不到、运维查不到。

### 1.2 目标

| # | 目标 | 对应基线验收 |
|---|---|---|
| G1 | **有事件流** —— Event Manager 落地：事件落 PG、`seq` 单调、Redis 通知 | — |
| G2 | **有流式出口** —— SSE Gateway 落地：任务级订阅、事件实时推送、**`Last-Event-ID` 断线重连不丢不重** | **SSE 支持断线重连** |
| G3 | **有可观测的执行** —— 执行的关键节点以事件形式外露 | — |
| G4 | **有可取消的 Run** —— 生成中断落地：用户可取消正在执行的 Task | **聊天前端可观察到 SSE 流式输出与生成中断** |
| G5 | **有状态可恢复的底座** —— Checkpointer 接入，Graph State 落 PG，引用登记入表 | （Worker 重启后恢复任务 —— 属切片 D） |
| G6 | **前端真的用上** —— 前端改走异步 Task 端点，SSE 客户端落地 | 聊天前端可观察到 SSE 流式输出与生成中断（前端侧） |

> **G1 ~ G3 是同一条链的三段** —— 事件落库（D1/G1）→ 通知 → 推送 → 到达浏览器。
> 任一段缺失，SSE 都推不出东西。
> **G6 是 G2 的前提** —— 后端有 SSE 端点而前端不调，等于没做（这正是切片 E 遗留 R5 的困境）。

### 1.3 目标之外

- **不做 token 级流式** —— 事件级 vs token 级的裁决见
  [ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md) D1；
  `MESSAGE_DELTA` 在枚举与 DDL CHECK 中**保留**，但本切片**无产生者**；
- **不做 Resume** —— 「Worker 重启后恢复任务」属**切片 D**（ADR-0042 D11）；
- **不做恢复扫描** —— Scheduler、Maintenance Worker、失联 Worker 批量回收属**切片 D**；
- **不改同步路径** —— `POST /agent/execute` 与 `POST /sessions/{id}/messages`
  **完全不改**（其 assistant 消息 `task_id` / `run_id` 继续恒为 `NULL`，ADR-0041 D4）；
- **不改枚举与 DDL CHECK** —— `AgentEventType` 的 17 个取值与
  `agent_event_event_type_check` **一字不动**（含本切片不产生的 `MESSAGE_DELTA`、
  `RETRIEVAL_*`、`TOOL_*`、`APPROVAL_*`、`EXECUTION_PROGRESS`）；
- **不建 Checkpointer 内部表** —— 本仓库 DDL **只建空 Schema**（ADR-0042 D11 / D13）。

---

## 2. 工程现状核对

> 本章是**写规格当下的实测事实**，不是设计意图。行号以写规格时的仓库状态为准。

### 2.1 可直接复用的资产（不动）

| 资产 | 位置 | 说明 |
|---|---|---|
| `EventPort` 协议 | `backend/src/enterprise_agent/runtime/ports/event_port.py:75-97` | 方法集**恰为** `publish(task_id, event_type, payload, run_id)`；**不暴露 `seq`**（序号分配权收在实现方一处）；`EventInfo` 六字段 |
| `AgentEventType` 枚举 | `backend/src/enterprise_agent/runtime/event/models.py:44-67` | **17 个取值**，与 DDL CHECK 一一对应 |
| `AgentEvent` ORM | `backend/src/enterprise_agent/runtime/event/models.py:70-126` | 唯一约束 `(task_id, seq)`；`run_id` 可空；`payload` JSONB 可空 |
| `EventRepository` | `backend/src/enterprise_agent/runtime/event/repository.py` | `append` / `list_by_task` / `list_by_session` / `next_seq`（读-改-写） |
| `runtime.agent_event` DDL | `scripts/sql/V0001__initial_schema.sql:662-679` | 17 值 CHECK + `UNIQUE(task_id, seq)` + 4 个 FK（全 RESTRICT） |
| `idx_agent_event_session_id_task_id_seq` | 同上 `:940` | 补发查询走这条索引 |
| `CheckpointCoordinator` | `backend/src/enterprise_agent/runtime/checkpoint/coordinator.py:172` | `register_reference`（幂等）/ `list_by_run` / `find_by_checkpoint`；**零 Checkpointer 依赖**；`_assert_thread_matches` 已校验 `thread_id == agent_session.thread_id` |
| `execution_checkpoint_ref` / `_run_ref` ORM | `backend/src/enterprise_agent/runtime/checkpoint/models.py` | 引用行**无 `run_id`**（ADR-0036），Run 关系在关联表 |
| `RedisResource` | `backend/src/enterprise_agent/infrastructure/redis/resource.py:44` | 可选依赖语义（未配 URL 则 DISABLED、不报错）、脱敏 `__repr__`、健康探测 |
| `get_redis_client` DI | `backend/src/enterprise_agent/application/api/deps.py:197-222` | API 进程**已装配** Redis 客户端；未启用 → 503 `DEPENDENCY_UNAVAILABLE` |
| `ExecutionContext` | `backend/src/enterprise_agent/shared/execution_context.py` | 含 `task_id` / `run_id` / `session_id` / `tenant_id`（Worker 侧按行反查填充） |
| 节点读 runtime context | `backend/src/enterprise_agent/harness/graph/nodes.py:60-79` | `get_runtime()` → `context`，**已有** |
| 节点构造期注入 | 同上 `:124-208` | `chat_model` / `model_name` / `timeout_seconds` 均构造期注入 —— 加 `EventPort` 沿用同一模式 |
| `MessageManager.append_message` | `backend/src/enterprise_agent/runtime/message/manager.py:46-86` | 已支持 `task_id` / `run_id` |
| Worker 回写路径 | `backend/apps/agent_worker/consumer.py:322-420` | 「先落 assistant 消息、后转终态」（切片 E 规格 D19） |
| `LeaseManager` | `backend/src/enterprise_agent/runtime/worker/lease_manager.py` | `acquire` / `renew` / `release` / `is_valid` / `list_active` |
| `api/client.ts` | `frontend/src/api/client.ts` | 原生 `fetch` 封装（ADR-0040 D2）；**`RequestOptions` 无 `signal`**；`parseErrorEnvelope` 已就位 |

### 2.2 缺口清单

| # | 缺口 | 现状证据 | 归属 |
|---|---|---|---|
| 缺口 1 | **无 Event Manager 实现** | `EventPort` 全仓**零实现、零调用方**（仅 `ports/__init__.py` 导出） | T02 |
| 缺口 2 | **`seq` 分配非原子** | `EventRepository.next_seq` 读-改-写，docstring 自陈靠唯一约束兜底 | T02 |
| 缺口 3 | **无 Redis 通知** | `runtime/` 下**零** `publish` / `subscribe` / Pub/Sub；Redis 在生产**只被健康探测用** | T02 + T04 |
| 缺口 4 | **Harness 不发事件** | `harness/` 下 grep `EventPort\|EventInfo` **零命中** | T03 |
| 缺口 5 | **Worker 不发生命周期事件** | `consumer.py` 无任何事件发布 | T04 |
| 缺口 6 | **Checkpointer 未接入** | `pyproject.toml` / `uv.lock` **零命中** `langgraph-checkpoint-postgres`；`executor.py:80` 的 `compile()` **不传 checkpointer** | T01 + T04 |
| 缺口 7 | **引用表是空表** | `execution_checkpoint_ref` 生产**无写入方** | T04 |
| 缺口 8 | **无 SSE 端点** | `routers/v1/` 下**无** SSE 路由；全仓**零** `text/event-stream` | T05 |
| 缺口 9 | **无取消端点与取消实现** | 全仓无 `cancel` 端点；`TaskStatus.CANCEL_REQUESTED` 有枚举、有状态机，**无生产写入方** | T06 |
| 缺口 10 | **前端未接异步端点** | `frontend/src/api/` 下**无** tasks 相关文件；仍调同步 `POST /sessions/{id}/messages` | T07 |
| 缺口 11 | **前端无 SSE 客户端** | `frontend/src/` grep `EventSource\|ReadableStream\|AbortController` **零命中** | T07 |
| 缺口 12 | **`api/client.ts` 无 `signal`** | `RequestOptions` 只有 `method` / `body` / `token` | T07 |
| 缺口 13 | **守卫测试会拦下切片 C** | `test_组合层零Checkpointer实现导入`（`:108`）、`test_Worker包零Checkpoint引用导入`（`:133`） | T08 |
| 缺口 14 | **Worker 资源集合无 Redis** | `build_worker_resources` = 数据库 + RabbitMQ（切片 B D9） | T04 |

### 2.3 与既有文档的出入

- **切片 B 的 D9 失效** —— 「Redis 不进 Worker 资源集合」的原文理由是
  「Redis 的用武之地是切片 C 的事件流」，即它是**为本切片预留的临时排除**。
  本切片落地后按 ADR-0031 的**就地修订指针**纪律回填（见 §18.2）。
- **切片 B §10.3 的复核触发条件** —— 「登记语义从『登记一条引用』变成
  『登记一条**与 Checkpointer 实际状态对照**的引用』，届时复核该对照是否要求 Ports
  携带 Checkpointer 侧标识」—— 本切片**收口该复核**，结论见 §10.4 与 ADR-0042 D12。
- **`docs/database/database-design.md` §7 的未确认项** ——
  「测试间如何隔离 Checkpointer 数据尚未定义」，本切片**解除**（见 §15.3）。

---

## 3. 用户故事

| # | 故事 | 验收落点 |
|---|---|---|
| US-01 | 作为用户，我提交问题后**立刻看到「正在思考」的状态**，而不是盯着一个转圈直到答案出现 | 前端在 `TASK_STARTED` 到达后即渲染状态提示 |
| US-02 | 作为用户，我能看到模型调用开始与结束，从而知道系统没卡死 | `LLM_STARTED` / `LLM_COMPLETED` 事件到达并渲染 |
| US-03 | 作为用户，我在答案到达时**立刻看到完整答案** | `MESSAGE_COMPLETED` 的 payload 带完整文本，前端即时渲染 |
| US-04 | 作为用户，我的网络闪断后**不丢消息** | 浏览器自动带 `Last-Event-ID` 重连，Gateway 从 PG 按 `seq` 补发 |
| US-05 | 作为用户，我重连后**不看到重复内容** | `seq` 单调 + 补发条件为 `seq > N` |
| US-06 | 作为用户，我点「停止」能**真的停住**正在生成的回答 | 取消端点 → `CANCEL_REQUESTED` → Worker 中断 → `TASK_CANCELLED` |
| US-07 | 作为用户，我取消后**不会看到半截答案被当作完成** | 取消路径不发 `MESSAGE_COMPLETED`，前端不渲染未完成内容 |
| US-08 | 作为用户，我取消后再点一次**不会报错** | 取消端点幂等 |
| US-09 | 作为用户，我**无权访问**的会话/任务不能被订阅 | SSE 端点鉴权：不可见 → 404 |
| US-10 | 作为运维，我能在事件流水里看到一次执行的**完整轨迹** | `runtime.agent_event` 有该 Task 的完整事件序列 |
| US-11 | 作为运维，Redis 挂掉时**执行不受影响** | Worker 的 Redis 是可选依赖，事件仍落 PG |
| US-12 | 作为运维，SSE 长时间无事件时连接**不被中间代理掐断** | 保活注释帧 |
| US-13 | 作为开发者，Graph State **落到了 PG** | Checkpointer 接入后 `checkpoints` 表有行 |
| US-14 | 作为开发者，Checkpoint 引用**能查到** | `execution_checkpoint_ref` 有行，`CheckpointCoordinator.find_by_checkpoint` 查得到 |

---

## 4. 术语澄清与分层落位

| 术语 | 澄清 |
|---|---|
| **AgentEvent** | 一次执行过程中外露的一条**标准事件**。落在 `runtime.agent_event`，**只追加** |
| **Event Projector** | 把 LangGraph 原始执行过程**标准化**成 AgentEvent 的环节，**属 Harness** |
| **Event Manager** | 事件**持久化 / `seq` 分配 / Redis 通知**，**属 Runtime** |
| **Event Publisher Port** | Harness 发布标准化事件的**窄接口**（`EventPort`），**Runtime 定义、Harness 依赖** |
| **SSE Gateway** | 把事件以 `text/event-stream` 推给浏览器，**属 Application Layer** |
| **保活帧** | SSE 的**注释帧**（`:keepalive\n\n`）—— 规范内、浏览器自动忽略、不触发事件 |
| **`Last-Event-ID`** | 浏览器在重连时自动带回的**最后一个事件 id**。本切片约定其值 = 该事件的 `seq` |
| **事件级流式** | 以**执行节点 / 阶段**为单位的外露，**非** token 逐字外露 |
| **降级（Redis 缺失）** | Worker 无 Redis 时事件仍落 PG，SSE 仍可经 `Last-Event-ID` 补发，**只是失去实时性** |

**分层落位**

| 组件 | 层 | 路径 |
|---|---|---|
| Event Manager | **Runtime** | `backend/src/enterprise_agent/runtime/event/manager.py` |
| SSE Gateway | **Application** | `backend/src/enterprise_agent/application/api/routers/v1/events.py` + `application/services/event_stream_service.py` |
| 事件产生（`LLM_*`） | **Harness** | `backend/src/enterprise_agent/harness/graph/nodes.py` |
| 事件产生（`TASK_*`） | **Runtime 编排层**（组合层 Worker） | `backend/apps/agent_worker/consumer.py` |
| Checkpointer 装配 | **组合层** | `backend/src/enterprise_agent/application/agent_runtime.py` + `backend/apps/assembly.py` |
| SSE 客户端 | **前端** | `frontend/src/api/sse.ts`（新）+ `frontend/src/views/ChatView.vue` |

---

## 5. 模块职责与边界

### 5.1 Event Manager（Runtime）

| 职责 | 说明 |
|---|---|
| 分配 `seq` | Task 内单调递增；读-改-写 + 唯一约束兜底（ADR-0042 D6） |
| 落库 | 每条事件**独立事务**；`event_type` 用 `AgentEventType` 校验入参（挡在写库之前） |
| Redis 通知 | **提交之后**发；消息体 `{task_id, seq}` |

**边界** ——

- **不依赖 LangGraph**、不解析 LangGraph 内部事件结构（只见标准 AgentEvent）；
- **不写 `runtime.agent_event` 以外任何表**；
- 通知**失败不影响落库结果**（Redis 是加速器，见 §14.4）。

### 5.2 Harness 侧事件产生

- 事件由**图节点**经**注入的 `EventPort`** 发出（ADR-0042 D4）；
- 节点纪律不变：**不读环境变量 / 不读数据库 / 不读 Redis / 不原地改 state / 异常原样抛出**；
- `task_id` / `run_id` 从 `ExecutionContext` 取。

### 5.3 Worker 侧事件产生

- 生命周期事件由 Worker 发：`TASK_STARTED` / `MESSAGE_COMPLETED` /
  `TASK_COMPLETED` / `TASK_FAILED` / `TASK_CANCELLED` / `ERROR`；
- Worker 侧**不直接写 `runtime.agent_event`** —— 经 `EventPort`（Runtime 实现）。

### 5.4 SSE Gateway（Application）

| 职责 | 说明 |
|---|---|
| 订阅 | 按 Task 订阅 Redis channel `ea:events:task:{task_id}` |
| 补发 | 收到 `Last-Event-ID` → 先按 `seq > N` 从 PG 补发 → 再接实时通知 |
| 推送 | 以 `text/event-stream` 输出；`id:` = `seq`，`event:` = `event_type` |
| 保活 | 空闲超过间隔发注释帧 |
| 鉴权 | Bearer + 任务归属与可见性校验；不可见 → 404 |

**边界** —— API 层**不写 Agent 业务逻辑**：端点只做校验、鉴权、编排调用与响应转换。

---

## 6. 核心组件与关系

```text
                      ┌──────────────── Harness ────────────────┐
                      │  generate 节点                            │
                      │    └─ publish(LLM_STARTED / LLM_COMPLETED)│
                      └───────────────────┬──────────────────────┘
                                          │ EventPort（Runtime 定义）
                                          ▼
   ┌──────────────── Runtime ──────────────┼──────────────────────────┐
   │  EventManager（runtime/event/manager.py）                       │
   │    ├─ 分配 seq（读-改-写 + 唯一约束兜底）                      │
   │    ├─ 写 runtime.agent_event（独立事务）                        │
   │    └─ 提交后 → Redis PUBLISH ea:events:task:{task_id}          │
   └───────────────────┬───────────────────────────────────────────┘
                       │ PG（事实来源）
                       ▼
   ┌──────────────── Application ────────────────────────────────────┐
   │  SSE Gateway                                                    │
   │    GET /sessions/{sid}/tasks/{tid}/events                       │
   │      ├─ 鉴权（Bearer + 可见性）                                 │
   │      ├─ Last-Event-ID → PG 补发 seq > N                        │
   │      └─ 订阅 Redis channel → 拉 PG → 推 SSE 帧                 │
   └───────────────────┬───────────────────────────────────────────┘
                       │ text/event-stream
                       ▼
                    浏览器（fetch + ReadableStream 手写解析）
```

**取消链路**

```text
浏览器「停止」按钮
   → POST /sessions/{sid}/tasks/{tid}/cancel
   → Task 状态 = CANCEL_REQUESTED（落 PG，事实来源）
   → Redis PUBLISH 取消通知
   → Worker：收到通知立即查 PG 确认 + 周期性查 PG 兜底
   → 发现 CANCEL_REQUESTED → 中断执行 → Run=CANCELLED → Task=CANCELLED
   → 发 TASK_CANCELLED 事件
```

**Checkpointer 链路**

```text
Worker 执行
   → LangGraphExecutor（编译时传 AsyncPostgresSaver）
   → 图执行，Graph State 落 checkpointer Schema（上游 setup() 建的表）
   → 执行结束 aget_tuple(config) → 取 checkpoint_id
   → CheckpointCoordinator.register_reference(task_id, run_id, thread_id, checkpoint_id, ...)
   → runtime.execution_checkpoint_ref + execution_checkpoint_run_ref
```

---

## 7. 事件模型与契约

### 7.1 事件类型：只产生 8 种

`AgentEventType` 的 17 个取值**一字不改**，但本切片**只有 8 种有产生者**：

| 事件类型 | 产生者 | 时机 | payload |
|---|---|---|---|
| `TASK_STARTED` | Worker | Run 抢到 `RUNNING` 之后 | `{}`（或 `{"attempt": n}`） |
| `LLM_STARTED` | `generate` 节点 | 调 `ChatModel.generate` 之前 | `{"model": str}` |
| `LLM_COMPLETED` | `generate` 节点 | 模型调用返回之后 | `{"model": str, "usage": {...}?, "finish_reason": str?}` |
| `MESSAGE_COMPLETED` | Worker | **assistant 消息落库成功之后** | `{"message_id": str, "content": str}`（**含完整答案文本**） |
| `TASK_COMPLETED` | Worker | Run / Task 转 `SUCCEEDED` 之后 | `{}` |
| `TASK_FAILED` | Worker | Run / Task 转 `FAILED` 之后 | `{"error_code": str, "error_category": str}`（**脱敏**） |
| `TASK_CANCELLED` | Worker | Run / Task 转 `CANCELLED` 之后 | `{}` |
| `ERROR` | Worker | assistant 消息落库失败等**不影响终态**的异常 | `{"code": str, "category": str, "message": str}`（**脱敏**） |

**无产生者的 9 种** —— `MESSAGE_DELTA`（token 级不做，见 ADR-0042 D1）、
`EXECUTION_PROGRESS`（固定三节点图上无信息量）、`RETRIEVAL_STARTED` /
`RETRIEVAL_COMPLETED` / `TOOL_STARTED` / `TOOL_COMPLETED` /
`APPROVAL_REQUIRED` / `APPROVAL_COMPLETED`（属 Phase 4 / Phase 5 的能力）。
**枚举保留不动** —— 与「枚举即合法取值清单，不等于全部在用」的既有做法一致。

### 7.2 payload 纪律

- **不向用户暴露模型内部思维链**（基线 §11.1）—— `LLM_*` 的 payload **只有元信息**
  （模型名 / token 用量 / 停止原因），**没有**思考过程；
- **脱敏** —— 错误类 payload 只带 `code` / `category` / 脱敏后的 `message`，
  **不含**堆栈、密钥、请求头（`CLAUDE.md` §4 红线 14）；
- **`MESSAGE_COMPLETED.content` 是完整答案** —— 前端据此**即时渲染**，
  再回源重拉校准（§13.3）。

### 7.3 SSE 帧格式

```text
id: 7
event: MESSAGE_COMPLETED
data: {"task_id":"...","run_id":"...","seq":7,"event_type":"MESSAGE_COMPLETED","payload":{"message_id":"...","content":"..."},"created_at":"2026-12-07T10:00:00+00:00"}

```

| 字段 | 取值 | 用途 |
|---|---|---|
| `id:` | 该事件的 `seq` | 浏览器重连时作为 `Last-Event-ID` 回传 |
| `event:` | `event_type` | 前端可按事件名精确订阅，无需解析 data 再分发 |
| `data:` | 上表 JSON | 事件负载 |

**保活帧** —— 空闲超过间隔时发：

```text
:keepalive

```

（SSE 注释帧，浏览器自动忽略、不触发事件。）

---

## 8. Event Manager

### 8.1 接口

`EventPort` 协议**签名不变**（ADR-0034 / ADR-0033 的纪律：Ports 不因本切片扩宽）：

```python
async def publish(
    self,
    task_id: str,
    event_type: str,
    payload: dict[str, Any] | None,
    run_id: str | None = None,
) -> EventInfo: ...
```

实现类落 `runtime/event/manager.py`（**Runtime 层**），构造期注入 `session_factory`
与**可选的** Redis 客户端。

### 8.2 `publish()` 的内部时序

```text
1. 校验 event_type ∈ AgentEventType           → 不合法则抛（挡在写库之前）
2. 校验 tenant_id / session_id 归属            → 由 task_id 反查（调用方不能指定）
3. 开短事务：
     a. seq = next_seq(task_id)                → 读 max(seq)+1
     b. insert agent_event
     c. commit
4. 提交之后：Redis PUBLISH ea:events:task:{task_id}  {"task_id":..., "seq":seq}
   → Redis 不可用 / 未配置 → 静默跳过（记 debug 日志），**不影响 publish 结果**
5. 返回 EventInfo
```

### 8.3 `seq` 分配

- 沿用 `EventRepository.next_seq`（读-改-写）；
- `append` 撞 `(task_id, seq)` 唯一约束 → **重试**（重新取 `next_seq` 再插）；
- 重试次数上限建议 **5 次**，超限抛内部错误（不无限循环）。

**为什么不用行锁 / sequence** —— 见 ADR-0042 D6 的理由表。

### 8.4 事件读取（SSE 补发用）

`EventRepository` 已有 `list_by_task`（`ORDER BY seq`）——
**但它取全部**。补发需要「`seq > N` 的那一段」，且 SSE 连接可能长时间挂着，
不能每次把全量拉出来。新增一个仓储方法：

```python
async def list_by_task_after(
    self, session, *, task_id: uuid.UUID, after_seq: int, limit: int = 500
) -> list[EventRecord]:
    """取该 Task 中 `seq > after_seq` 的事件，按 `seq` 升序。"""
```

- 走 `idx_agent_event_session_id_task_id_seq` 或 `UNIQUE(task_id, seq)` 的索引；
- `limit` 是**单次拉取上限**（防止一次性拉爆内存），SSE 侧循环拉取。

---

## 9. Harness 侧事件产生

### 9.1 `EventPort` 的注入

`generate` 节点**构造期注入** `EventPort`：

```python
def build_generate(
    *,
    chat_model: ChatModel,
    model_name: str,
    timeout_seconds: float,
    event_port: EventPort | None = None,   # 新增
) -> NodeCallable:
```

- `event_port` **可空** —— 单元测试与不产事件的场景可不提供；
- **不为空时**，节点在模型调用前后各发一条事件。

### 9.2 节点内的读取与发送

```text
generate 节点：
  runtime = get_runtime()            （已有 _read_runtime_context）
  context = runtime.context          （ExecutionContext）
  task_id = context.task_id
  run_id  = context.run_id

  await event_port.publish(task_id, "LLM_STARTED", {"model": model_name}, run_id)
  response = await chat_model.generate(...)
  await event_port.publish(task_id, "LLM_COMPLETED", {...}, run_id)
```

### 9.3 纪律

- **节点不直接写 `runtime.agent_event`**（经 `EventPort`）；
- **事件发布失败** —— 节点纪律是「异常原样抛出」。
  但事件是**观测数据**，其失败不应让整个执行失败。
  **裁决**：节点内**捕获** `publish` 的异常 → 记 `warning` 日志 → **继续执行**。
  这是**唯一**允许节点内 try/except 的地方，且必须写明理由
  （与 `_read_runtime_context` 捕获 `RuntimeError` 同源：捕获的是「发布失败」
  这一**辅助路径的失败**，不是执行失败）。
  → 记为**实施决策 D1**（§16 的决策清单）。

### 9.4 节点纪律的其余部分不变

- 不读环境变量 / 不读数据库 / 不读 Redis；
- 不原地修改传入的 state；
- 不持有请求级可变状态；
- `EnterpriseAgentState` 字段集**仍为六个**。

---

## 10. Worker 侧事件产生与 Checkpointer 接入

### 10.1 事件时序（对齐 Worker 现有回写路径）

```text
consumer._execute_and_write_back：
  ├─ 抢到 RUNNING 后        → publish(TASK_STARTED)
  ├─ 执行（图内发 LLM_STARTED / LLM_COMPLETED）
  ├─ 成功：
  │    ├─ 落 assistant 消息（切片 E 已有）—— **成功之后**
  │    │    → publish(MESSAGE_COMPLETED, {"message_id":..., "content": answer})
  │    ├─ transition_run(SUCCEEDED)
  │    ├─ transition_task(SUCCEEDED)
  │    └─ publish(TASK_COMPLETED)
  ├─ 失败：
  │    ├─ transition_run(FAILED) / transition_task(FAILED)
  │    └─ publish(TASK_FAILED, {"error_code":..., "error_category":...})
  └─ 消息落库失败（切片 E D19：终态不受影响）：
       ├─ 终态照转
       └─ publish(ERROR, {...})   ← **不发 MESSAGE_COMPLETED**
```

**关键顺序** —— `MESSAGE_COMPLETED` **必须在 assistant 消息落库成功之后**发。
否则前端收到即回源重拉会拉到空（ADR-0040 D7）。→ 记为**实施决策 D2**。

### 10.2 Checkpointer 接入

**依赖** —— `langgraph-checkpoint-postgres==3.2.1`（生产依赖）。
它要求 `langgraph-checkpoint>=4.3.0,<5.0.0`（当前锁定 **4.3.2** ✅ 兼容），
并带入 `psycopg-pool>=3.2.0` 与 `orjson>=3.11.5`。

**上游硬约束**（必须遵守，否则 `.setup()` 不落库、行访问抛 `TypeError`）：

- `autocommit=True`；
- `row_factory=dict_row`；
- 用 `AsyncPostgresSaver.from_conn_string(conn_str)`（自带池，符合 ADR-0029 D3）。

**Schema** ——

- 本仓库的版本化 SQL 脚本（新增 `V0004`）**只建空 Schema**：
  `CREATE SCHEMA IF NOT EXISTS checkpointer;`
- Checkpointer 的三张内部表（`checkpoints` / `checkpoint_blobs` / `checkpoint_writes`）
  **由上游 `.setup()` 创建** —— 本仓库 DDL **一个字都不碰**
  （ADR-0015 默认采用项 9 + §15.3 的新增守卫断言）。

**装配** —— `.setup()` 在 **Worker 启动期**执行一次（幂等）；
**API 进程不装配 Checkpointer**（API 不跑图）。

### 10.3 `thread_id`

取 `agent_session.thread_id`（`runtime.agent_session.thread_id`，`UNIQUE NOT NULL`）。
Worker 侧执行时**按 Task 反查 Session** 取该值 ——
`ExecutionContext` 已含 `session_id`，反查路径与现有「按行反查填充 ID」同源。

### 10.4 引用登记与「实际状态对照」（切片 B §10.3 的复核收口）

```text
执行结束
  → await checkpointer.aget_tuple({"configurable": {"thread_id": thread_id}})
  → tuple.config["configurable"]["checkpoint_id"]     ← 最新 checkpoint id
  → CheckpointCoordinator.register_reference(
        task_id, run_id, thread_id, checkpoint_id, checkpoint_ns, metadata)
```

**复核结论（ADR-0042 D12）** —— **不需要 Ports 携带 Checkpointer 侧标识**：

| 项 | 结论 |
|---|---|
| `CheckpointRefPort` 签名 | **不变宽** |
| `EventPort` 签名 | **不变宽** |
| `CheckpointCoordinator` | **不感知 Checkpointer**（保持「租户由数据反查、不感知执行权」的纯粹性） |
| 执行权校验点 | 仍在 **Runtime 侧编排层**（Worker 登记前先校验租约有效性，ADR-0033 D4） |
| 该复核是否终局 | **是**（切片 B §10.3 的触发条件至此收口） |

**为什么「登记的是对照过的引用」** —— `aget_tuple` 返回的是
**Checkpointer 里实际存在的** checkpoint；登记的 id 因此**不是执行器自报的**，
而是**读回来的**。这正是基线 §5.3「恢复时以 Checkpointer 中实际可用的状态为准」
在登记路径上的体现。

---

## 11. SSE Gateway 契约

### 11.1 端点

```
GET /api/v1/sessions/{session_id}/tasks/{task_id}/events
```

| 项 | 值 |
|---|---|
| 鉴权 | `Authorization: Bearer <token>`（**必须**用 header —— 令牌在 `sessionStorage`，不能用 query 传） |
| 可见性 | Task 属于该 Session，且 Session 对当前身份的租户可见；**不可见 → 404**（不泄漏存在性） |
| 响应类型 | `text/event-stream`（`charset=utf-8`） |
| 响应头 | `Cache-Control: no-cache`、`Connection: keep-alive`、`X-Accel-Buffering: no`（关闭反向代理缓冲） |
| 请求头 | 可选 `Last-Event-ID`（浏览器重连时自动带） |

**为什么用 header 而非 `?token=`** —— `?token=` 会让令牌进 URL →
进 Nginx access log → 泄漏。**明确排除**（ADR-0042 D14）。

### 11.2 连接生命周期

```text
1. 鉴权 + 可见性校验         → 不通过：404（JSON 错误信封，非 SSE）
2. 订阅 Redis channel ea:events:task:{task_id}
3. 若带 Last-Event-ID = N：先从 PG 拉 seq > N 的事件，逐条推送
   （若不带，从 seq = 0 开始 —— 即补全该 Task 的全部历史事件）
4. 进入循环：等待 Redis 通知 → 按 seq > last_sent 从 PG 拉 → 推送
5. 空闲超过保活间隔 → 发注释帧
6. 客户端断开 / Task 终态 → 关闭连接
```

**「Task 终态即关闭」** —— `TASK_COMPLETED` / `TASK_FAILED` / `TASK_CANCELLED`
推送完毕后**关闭连接**。理由：Task 已终结，不会再有事件；
连接留着只是浪费一个 Redis 订阅。

**但这不影响历史回看** —— 重新连接时从 `seq = 0` 开始补发，
或用 `Last-Event-ID` 从指定位置续。**历史可读**。

### 11.3 `Last-Event-ID` 补发的语义

| 情形 | 行为 |
|---|---|
| 带 `Last-Event-ID: N` | 推 `seq > N` 的事件 |
| 不带 | 推该 Task 的**全部**事件（`seq > 0`） |
| `N` 大于实际最大 `seq` | 无事件可推 → 保持连接等待新事件 |
| `N` 不存在 / 非整数 | **按不带处理**（不报错） |

**不丢不重** —— `seq` 单调 + 补发条件恒为 `seq > N` + 推送时记录 `last_sent`。

### 11.4 Redis 通知的处理

- 通知消息体：`{"task_id": ..., "seq": N}`；
- Gateway 收到后**不直接用通知里的 seq 当事件** ——
  它只是「有新事件了」的信号，实际内容**从 PG 拉**（通知可能与 PG 提交存在极短时序差）；
- 拉取时以 Gateway **自己已推送到的 `last_sent`** 为准，**不是**通知里的 `seq` ——
  保证不丢。

### 11.5 多实例

基线 §17.3 的「SSE Gateway 多实例」在挂 API 进程（ADR-0042 D9）的形态下**天然成立**：
每个 API 实例独立订阅 Redis channel，各连接只收自己 Task 的事件。
**无需**额外的实例间协调。

---

## 12. 取消（生成中断）

### 12.1 端点

```
POST /api/v1/sessions/{session_id}/tasks/{task_id}/cancel
```

| 项 | 值 |
|---|---|
| 请求体 | **无** |
| 响应 | **202** + `{request_id, task_id, session_id, status}`；`status` = `CANCEL_REQUESTED` |
| 可见性 | 同 SSE 端点；不可见 → 404 |
| 幂等 | 已取消再取消 → **202 + 当前状态**，不报错 |

### 12.2 状态迁移

```text
Task:  QUEUED / RUNNING  →  CANCEL_REQUESTED  →  CANCELLED
Run:   PENDING / RUNNING →  CANCELLED
```

- `QUEUED`（尚未执行）→ 直接转 `CANCELLED`（基线 §14.3「尚未执行：直接取消」）；
- `RUNNING`（正在执行）→ 转 `CANCEL_REQUESTED`，由 Worker 收敛到 `CANCELLED`；
- **正在执行外部业务操作** → 基线 §14.3「查询外部业务状态，不盲目中断」。
  **本切片不实现业务操作**（Tool 系统属 Phase 4），故该分支**暂不存在**；
- **等待审批** → 同上，审批属 Phase 4。

### 12.3 传播

| 通道 | 角色 | 说明 |
|---|---|---|
| **PG 的 Task 状态** | **事实来源** | API 置 `CANCEL_REQUESTED`；Worker 查它 |
| Redis 取消通知 | **加速** | API 发通知，Worker 收到后**立即查 PG 确认** |

Worker 的双路感知：

```text
执行循环中：
  ├─ 收到 Redis 取消通知 → 立即查 PG 的 Task 状态确认
  └─ 周期性查 PG 的 Task 状态（兜底间隔建议 1 秒）
  → 见到 CANCEL_REQUESTED → 中断执行 → Run=CANCELLED → Task=CANCELLED → 发 TASK_CANCELLED
```

**为什么必须查 PG 确认** —— Redis 通知可能丢、可能与 PG 提交有时序差；
**只信 Redis** 则通知一丢就永远取消不掉（ADR-0042 D10）。

### 12.4 中断的执行语义

- 中断 = **取消整个 Task**（不是只取消当前 Run）；
- **正在执行的外部业务副作用不撤销**（基线 §14.3）—— 本切片无外部业务操作，
  但**语义要写进规格**，Phase 4 接 Tool 时不得推翻；
- 中断路径**不发 `MESSAGE_COMPLETED`** —— 半截答案不得被当作完成（US-07）；
- 中断后**不落 assistant 消息**。

---

## 13. 前端改造

### 13.1 消息发送路径

```text
旧：POST /sessions/{id}/messages  → 阻塞 → 直接拿到答案
新：POST /sessions/{id}/tasks     → 202 + {task_id}
                                → 立即建立 SSE 订阅
                                → 事件驱动渲染
                                → 收到 MESSAGE_COMPLETED → 回源重拉消息列表
```

**注意** —— 用户消息在 202 **之前**就已落库（切片 E：Task 与 user 消息**同事务**），
所以消息列表里用户消息**立即可见**；助手消息在 `MESSAGE_COMPLETED` 前后落库。

### 13.2 SSE 客户端（`frontend/src/api/sse.ts`，新）

- 基于**原生 `fetch` + `ReadableStream`**，**不引第三方库**
  （ADR-0040 D2「不引 axios」的取向一致；ADR-0042 D14）；
- 手写最小解析器：处理 `data:` / `event:` / `id:` 行与 `\n\n` 分帧，
  忽略 `:` 开头的注释帧（保活帧）；
- **必须支持 `AbortController`** —— 中断按钮与组件卸载都要用。
  `api/client.ts` 的 `RequestOptions` **新增 `signal?: AbortSignal`**。

### 13.3 渲染与回源

| 事件 | 前端行为 |
|---|---|
| `TASK_STARTED` | 显示「正在思考」状态 |
| `LLM_STARTED` / `LLM_COMPLETED` | 更新状态文案（如「模型生成中」→「整理回答中」） |
| `MESSAGE_COMPLETED` | **用 payload 的 `content` 即时渲染** → **回源重拉消息列表**校准 |
| `TASK_COMPLETED` | 结束流、清理状态 |
| `TASK_FAILED` / `ERROR` | 显示可读错误（带 `code` 与 `request_id`，沿用 Phase 1.3 验收项 10） |
| `TASK_CANCELLED` | 显示「已停止」、结束流 |

**回源重拉** —— ADR-0040 D7 的「消息列表以服务端事实为准」纪律不变，
只是触发时机从「同步返回」换成「`MESSAGE_COMPLETED` 到达」。

### 13.4 取消按钮

- 渲染在助手消息「生成中」态；
- 点击 → `POST /sessions/{sid}/tasks/{tid}/cancel` → **同时** `AbortController.abort()`
  断掉本地 SSE 连接（本地连接断了，Worker 那边靠 PG 状态收敛）；
- 取消后**不渲染**未完成的半截答案。

### 13.5 断线重连

- 浏览器原生 `EventSource` 的自动重连**不可用**（我们用 `fetch`）——
  **自己实现重连**：连接断开后**指数退避**重试（建议 1s → 2s → 4s → 上限 30s），
  重连时**手动带上 `Last-Event-ID`**（客户端记住最后收到的 `seq`）。

### 13.6 与既有前端资产的关系

| 资产 | 处理 |
|---|---|
| `api/client.ts` | **扩展**（加 `signal`）；不引 axios |
| `composables/useAuth.ts` | 令牌读取方式不变（`sessionStorage`） |
| `components/MessageBubble.vue` | Markdown 渲染不变（`markdown-it`, `html: false`） |
| `views/ChatView.vue` | **大改**：改异步路径、加流式状态、加取消按钮 |
| 依赖清单 | **零新增** |

---

## 14. 依赖、配置项与装配

### 14.1 新增生产依赖

| 包 | 版本 | 说明 |
|---|---|---|
| `langgraph-checkpoint-postgres` | `==3.2.1` | Checkpointer 实现；要求 `langgraph-checkpoint>=4.3.0,<5.0.0`（当前 4.3.2 ✅） |
| `psycopg-pool` | 随上游 | 上游自带池；ADR-0029 D3 已裁决「接受上游自带池」 |
| `orjson` | 随上游 | 上游序列化依赖 |

**SDK 归属表** —— 需登记 `langgraph_checkpoint_postgres`，
否则架构守卫规则五**不做越界判定**（与 `aio_pika` 落地的同款处理）。

### 14.2 新增配置项

| 配置项 | 默认 | 说明 |
|---|---|---|
| `EA_SSE_KEEPALIVE_SECONDS` | `15` | SSE 保活间隔（秒） |
| `EA_CHECKPOINTER_POOL_MIN_SIZE` | `1` | Checkpointer 连接池最小连接数 |
| `EA_CHECKPOINTER_POOL_MAX_SIZE` | `10` | Checkpointer 连接池最大连接数 |

**总数 57 → 60 项。** Redis 的 `EA_REDIS_URL` / `EA_REDIS_MAX_CONNECTIONS` 等
**既有配置项复用，不新增**。

> **实施期补充（2026-12-07）** —— `EA_CHECKPOINTER_POOL_*` 两项是**实施期新增**的：
> 本节原文只列了 `EA_SSE_KEEPALIVE_SECONDS`（总数 58），因为规格假定
> Checkpointer 走上游的 `from_conn_string`（**不建池**）。实施改用
> **池形态**（见 §18.4 第 3 条），池的尺寸参数便落入
> `CLAUDE.md` §6.1 **架构守卫规则八**「连接池参数不得硬编码」——
> 故必须进配置项，且**最大不得小于最小**（构造期拒绝启动）。

### 14.3 资源集合变更

`build_worker_resources`：`DatabaseResource → RabbitMQResource → **RedisResource**`
（**新增第三项**，登记顺序固定，释放时逆序）。

**Redis 仍是可选依赖** —— 未配 `EA_REDIS_URL` 时该资源保持 DISABLED，
不建客户端、不报错、不阻断启动（ADR-0042 D8）。

`build_api_resources` **不变**（`DatabaseResource → RedisResource`，API 侧已有）。

### 14.4 降级语义（必须写进运维文档）

| 缺失项 | 后果 | 是否阻断 |
|---|---|---|
| Redis 未配 / 不可用 | Worker 事件**仍落 PG**；SSE 仍可经 `Last-Event-ID` 补发；**失去实时性** | **不阻断** |
| Checkpointer 不可用 | 图执行失败 → Task `FAILED` | 阻断（但 Redis 缺失不影响它） |

**Redis 通知失败** —— `publish()` 里 Redis 异常**静默吞掉**（记 debug 日志），
**不影响事件落库结果**。理由：Redis 是加速器，不是事实来源。

### 14.5 对外端点变化

| 端点 | 状态 |
|---|---|
| `GET /api/v1/sessions/{session_id}/tasks/{task_id}/events` | **新增** |
| `POST /api/v1/sessions/{session_id}/tasks/{task_id}/cancel` | **新增** |

**总数 7 → 9 个。**

---

## 15. 测试策略与验收标准

### 15.1 必跑测试集（改动 → 必跑映射）

| 改动面 | 必跑 |
|---|---|
| Event Manager | `tests/unit/` 新增单测 + `tests/integration/database/` 的事件仓储 |
| Harness 节点发事件 | `tests/unit/` 的节点与 Engine 测试 |
| Worker 事件与 Checkpointer | `tests/unit/test_agent_worker_contract.py` + `tests/integration/` 的 Worker 链路 |
| SSE 端点 | `tests/integration/api/` |
| 前端 | `npm test`（vitest，纯逻辑） |
| 守卫测试 | `tests/unit/test_architecture_imports.py` + `tests/unit/test_agent_worker_contract.py` |

**按 `CLAUDE.md` §6.4 —— 只跑与本次改动直接相关的最小充分测试集；
不跑全量（除非跨模块大改或发布前，且先说明代价）。**

### 15.2 验收标准

| # | 验收项 | 判定方式 |
|---|---|---|
| A1 | 事件落 PG，`seq` 在 Task 内单调递增且唯一 | 集成测试：连发多条 → `seq` 严格递增、无重复 |
| A2 | `event_type` 非法值被挡在写库之前 | 单测：`publish` 传非法值 → 抛错、**表里无新行** |
| A3 | 事件独立事务：事件落库失败不影响执行结果 | 单测：注入落库失败 → 执行仍成功 |
| A4 | 先提交 PG、后发 Redis 通知 | 单测：断言 publish 顺序（mock 记录调用序） |
| A5 | 通知发出后可从 PG 查到该事件 | 集成测试 |
| A6 | **断线重连不丢不重** | 集成测试：连发 N 条 → 断开 → 带 `Last-Event-ID` 重连 → 补发的 `seq` 严格 > N 且无重复 |
| A7 | SSE 帧格式正确（`id:` = `seq`、`event:` = 类型） | 集成测试：解析响应体断言字段 |
| A8 | 保活帧存在且是注释帧 | 集成测试：空闲后收到 `:keepalive` |
| A9 | SSE 端点鉴权：不可见 → 404 | 集成测试：跨租户 / 跨会话访问 → 404 |
| A10 | **Harness 未直接写事件表** | 架构守卫断言：`harness/` 下无 `runtime.event` 的仓储 import |
| A11 | 节点状态集仍为六个 | 既有单测**继续通过**（不加字段） |
| A12 | Worker 发生命周期事件，顺序正确 | 集成测试：事件序列断言 |
| A13 | `MESSAGE_COMPLETED` 在 assistant 消息落库**之后** | 单测：断言调用序；消息落库失败时**不发**该事件 |
| A14 | Checkpointer 接入后 PG 有 checkpoint 行 | 集成测试：查 `checkpointer.checkpoints` 有行 |
| A15 | **引用登记的是对照过的 checkpoint** | 集成测试：登记后 `aget_tuple` 查得到同一个 id；`find_by_checkpoint` 查得到引用 |
| A16 | 引用登记走 `CheckpointCoordinator`（幂等） | 单测：重复登记同一 `(thread_id, checkpoint_id)` → 返回既有行、不报错 |
| A17 | `thread_id` 等于 `agent_session.thread_id` | 集成测试：断言 checkpoint 行与引用行的 thread_id 一致 |
| A18 | **取消链路端到端** | 集成测试：执行中调取消 → 观察 Task 转 `CANCELLED` + `TASK_CANCELLED` 事件 |
| A19 | 取消幂等 | 集成测试：连调两次 → 不报错、状态一致 |
| A20 | 取消后**不发** `MESSAGE_COMPLETED`、**不落** assistant 消息 | 集成测试 |
| A21 | Redis 缺失时事件**仍落 PG**、执行**不受影响** | 集成测试（不配 Redis） |
| A22 | **本仓库 DDL 不含 Checkpointer 内部表名** | 架构守卫新增断言 |
| A23 | 前端改走异步端点 | `npm test` + 手工：提交后立即见「正在思考」、答案到达后完整显示 |
| A24 | 前端断线重连不丢内容 | 手工：devtools 断网后恢复 |
| A25 | 前端取消按钮生效 | 手工：点「停止」→ 状态变「已停止」→ 无半截答案 |
| A26 | 前端**零新增依赖** | `package.json` 可查 |
| A27 | 配置项总数 **60** | `tests/unit/test_future_resource_contracts.py` 逐项比对 |
| A28 | SDK 归属表已登记 | 架构守卫规则五生效（越界 import 判失败） |

### 15.3 测试隔离

**Checkpointer** —— `docs/database/database-design.md` §7 的未确认项**在此解除**：

| 项 | 方案 |
|---|---|
| 隔离机制 | **会话级独立临时库**（`tests/settings.py` 既有机制）+ 逐用例事务回滚 |
| `checkpointer` Schema | 由版本化 SQL 脚本建**空 Schema**；表由上游 `.setup()` 在**临时库内**建 |
| 是否依赖修改 Checkpointer 内部表结构 | **否** —— 表由上游代码创建，本仓库不碰 |
| 新增守卫 | `scripts/sql/` 下**不得出现** `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` 三个表名 |

**Redis** —— 复用 `compose.test.yaml` 的 `redis-test` 实例（16379）；
**逐用例独立 key 前缀**（channel 名带 `task_id`，天然隔离），清理用 `SCAN` 迭代。

### 15.4 Mock 纪律

- **不打桩 HTTP 底层** —— LLM 用 `httpx.MockTransport`（既有做法）；
- **不打桩 Checkpointer** —— 用真实 PG（临时库），因为本切片的核心是「对照实际状态」；
- **Redis 用真实 `redis-test`** —— Pub/Sub 行为用 mock 测不出来。

---

## 16. 明确不在本阶段范围内的内容

| # | 内容 | 归属 |
|---|---|---|
| 1 | token 级流式 / `MESSAGE_DELTA` 产生 | 需重开 `ChatModel` / `GraphRunner` 协议（ADR-0042 D1） |
| 2 | Resume（从 checkpoint 续跑） | ~~切片 D（ADR-0042 D11）~~ —— **已裁决（2026-12-08）**：切片 D **明确不做** Resume，归 **Phase 3 候选**（「Worker 重启后可以恢复任务」≠「从 checkpoint 续跑」）。本期靠工具幂等键 + 外部业务状态查询兜底 | [ADR-0044](../adr/0044-fault-recovery-contract.md) D2 |
| 3 | 恢复扫描 / Scheduler / Maintenance Worker | 切片 D |
| 4 | 失联 Worker 的批量回收 | 切片 D |
| 5 | 外部业务操作的取消语义（查业务状态不盲目中断） | Phase 4（Tool 系统） |
| 6 | 审批等待态的取消 | Phase 4 |
| 7 | 检索 / 工具 / 审批类事件 | Phase 4 / Phase 5 |
| 8 | 同步路径（`POST /agent/execute`、`POST /sessions/{id}/messages`）的任何改动 | 永不适用（ADR-0041 D4） |
| 9 | 会话级 SSE 订阅 / 全局 `seq` 列 | 不采纳（ADR-0042 D3） |
| 10 | 事件历史清理 / 归档 | 切片 D（Maintenance Worker） |
| 11 | Langfuse 可观测 | Phase 7 |
| 12 | 生产部署的 Nginx 配置（`proxy_buffering off`） | 部署期（`deploy/` 当前只有 compose，无 nginx 目录） |

---

## 17. 交付物清单

| # | 交付物 | 路径 | 票 |
|---|---|---|---|
| 1 | Checkpointer 依赖 + 空 Schema 脚本 + SDK 归属登记 | `pyproject.toml` / `uv.lock` / `scripts/sql/V0004__*.sql` / `infrastructure/future_contracts.py` | T01 |
| 2 | Event Manager（EventPort 实现） | `runtime/event/manager.py` | T02 |
| 3 | 事件仓储补 `list_by_task_after` | `runtime/event/repository.py` | T02 |
| 4 | Redis 通知适配 | `runtime/event/`（或 `infrastructure/redis/` 的通知适配） | T02 |
| 5 | Harness 节点发事件 | `harness/graph/nodes.py` + `harness/graph/builder.py` | T03 |
| 6 | Worker 生命周期事件 + Checkpointer 装配 + 引用登记 | `apps/agent_worker/consumer.py` / `apps/assembly.py` / `application/agent_runtime.py` | T04 |
| 7 | Worker 资源集合加 Redis | `infrastructure/resource_sets.py` | T04 |
| 8 | SSE 端点与流服务 | `application/api/routers/v1/events.py` / `application/services/event_stream_service.py` | T05 |
| 9 | 取消端点与 Worker 取消感知 | `application/api/routers/v1/tasks.py` / `apps/agent_worker/consumer.py` | T06 |
| 10 | 前端 SSE 客户端 + 异步路径 + 取消按钮 | `frontend/src/api/sse.ts` / `frontend/src/api/client.ts` / `frontend/src/views/ChatView.vue` | T07 |
| 11 | 守卫测试改写 + 新增断言 + 文档回填 | `tests/unit/test_agent_worker_contract.py` / `tests/unit/test_architecture_imports.py` / 文档 | T08 |
| 12 | 新增配置项 | `infrastructure/config/settings.py` / `.env.example` | T01 |

---

## 18. 实施记录

> 实施期按轮次回填。格式参照切片 E 的 §17。

### 18.1 轮次一 —— 后端基础设施与执行链路（`EA-2C0-T01 ~ T04` · 2026-12-07）

| 票 | 落地内容 | 主要落点 |
|---|---|---|
| `EA-2C0-T01` | 生产依赖 `langgraph-checkpoint-postgres==3.2.1`（连带 `psycopg-pool`）；`V0004` 只建**空 Schema** `checkpointer`；SDK 归属登记 `langgraph.checkpoint.postgres`；新增 `EA_SSE_KEEPALIVE_SECONDS`（默认 15） | `backend/pyproject.toml` / `scripts/sql/V0004__checkpointer_schema.sql` / `infrastructure/future_contracts.py` / `infrastructure/config/settings.py` |
| `EA-2C0-T02` | `EventManager` —— `EventPort` 的 Runtime 实现：校验 `event_type` → 反查 Task 行取租户 / 会话 → 短事务分配 `seq` 并插入 → **提交后**发 Redis 通知（失败静默吞掉）；`seq` 撞唯一约束重试 5 次；`payload` 超 64 KB 截断；仓储新增 `list_by_task_after` | `runtime/event/manager.py` / `runtime/event/repository.py` |
| `EA-2C0-T03` | `generate` 节点**构造期注入** `EventPort`（可空），模型调用前后发 `LLM_STARTED` / `LLM_COMPLETED`；`publish` 异常**捕获并记 warning、继续执行**（规格 D1） | `harness/graph/nodes.py` / `harness/graph/builder.py` |
| `EA-2C0-T04` | Worker 资源集合加入 `RedisResource`（登记顺序：数据库 → RabbitMQ → Redis）；Worker 装配 `EventPort`，**且同一个实例注入引擎**（否则图节点发不出模型调用事件）；生命周期事件 `TASK_STARTED` / `MESSAGE_COMPLETED` / `TASK_COMPLETED` / `TASK_FAILED`（`MESSAGE_COMPLETED` 在 assistant 消息落库**之后**发）；Checkpointer 接入与引用登记（`aget_tuple` 读回 → `CheckpointCoordinator.register_reference`） | `infrastructure/resource_sets.py` / `apps/assembly.py` / `apps/agent_worker/consumer.py` / `apps/agent_worker/main.py` / `infrastructure/database/checkpointer.py` |

### 18.2 轮次二 —— SSE 与取消（`EA-2C0-T05` / `EA-2C0-T06` · 2026-12-07）

| 票 | 落地内容 | 主要落点 |
|---|---|---|
| `EA-2C0-T05` | SSE 端点 `GET /sessions/{sid}/tasks/{tid}/events`（`text/event-stream` + `Cache-Control: no-cache` / `Connection: keep-alive` / `X-Accel-Buffering: no`）；流服务：可见性校验 → 不可见 **404**（JSON 信封，**不是** SSE）→ 按 `seq > last_sent` 从 PG 补发 → Redis 通知唤醒 → 空闲发 `:keepalive` 注释帧 → 终态事件推完**关连接**；`Last-Event-ID` **只认整数**，非法按「不带」处理 | `application/api/routers/v1/events.py` / `application/services/event_stream_service.py` |
| `EA-2C0-T06` | 取消端点 `POST /sessions/{sid}/tasks/{tid}/cancel`（**202** + `{request_id, task_id, session_id, status}`）；`QUEUED` → **直接取消**（`CANCEL_REQUESTED → CANCELLED`，状态机无 `QUEUED → CANCELLED` 边）；`RUNNING` → `CANCEL_REQUESTED`；**幂等**；Worker **双路感知**（Redis 通知后**立即查 PG 确认** + 每 1 秒**周期性查 PG 兜底**）→ 中断执行 → Run / Task 转 `CANCELLED` → 发 `TASK_CANCELLED`；取消路径**不发** `MESSAGE_COMPLETED`、**不落** assistant 消息 | `application/api/routers/v1/tasks.py` / `application/services/task_cancel_service.py` / `apps/agent_worker/consumer.py` |

### 18.3 轮次三 —— 前端、守卫与回填（`EA-2C0-T07` / `EA-2C0-T08` · 2026-12-07）

| 票 | 落地内容 | 主要落点 |
|---|---|---|
| `EA-2C0-T07` | 前端改走 `POST /sessions/{id}/tasks`（**202**）→ 立即建立 SSE 订阅 → 事件驱动渲染（`TASK_STARTED` / `LLM_*` / `MESSAGE_COMPLETED` / `TASK_COMPLETED` / `TASK_FAILED` / `TASK_CANCELLED`）→ 收到 `MESSAGE_COMPLETED` 即时渲染并**回源重拉**；手写 SSE 解析器（`fetch` + `ReadableStream`，**零新增依赖**）；指数退避重连（1s → 2s → 4s → 上限 30s，重连**手动带** `Last-Event-ID`）；取消按钮（`POST …/cancel` + `AbortController.abort()`） | `frontend/src/api/sse.ts` / `frontend/src/api/client.ts` / `frontend/src/api/tasks.ts` / `frontend/src/views/ChatView.vue` |
| `EA-2C0-T08` | 守卫改写（**三条**改写 + **三条**新增：规则十 / 十一 / 十二）：`test_组合层零Checkpointer实现导入` → **允许** Checkpointer 实现（但只走登记过的归属路径）；`test_Worker包零Checkpoint引用导入` → **允许** `runtime.checkpoint.coordinator`（**仍禁止** `runtime.checkpoint.repository`）；**新增两条断言**：版本化脚本不得出现 Checkpointer 内部表名、Harness 不得 import 事件仓储；配置项断言 57 → **60**（含实施期增补的两项 `EA_CHECKPOINTER_POOL_*`，见 §14.2）；**新增守卫规则十二**（Runtime 不得 import Harness / langgraph）；文档回填（台账 / 根 README / `CLAUDE.md` §7.2 / 本规格 §18 / 票据状态列） | `backend/tests/unit/test_agent_worker_contract.py` / `backend/tests/unit/test_architecture_imports.py` / `backend/tests/unit/test_future_resource_contracts.py` |

### 18.4 实施期的**显式偏离**与补充（与规格不一致处，均已在代码注释与本文留痕）

| # | 事项 | 规格原文 | 实施口径 | 理由 |
|---|---|---|---|---|
| 1 | **发行名 vs import 名** | 「引入 `langgraph-checkpoint-postgres==3.2.1`」「SDK 归属表登记 `langgraph_checkpoint_postgres`」 | 依赖声明用**发行名**；SDK 归属表登记 **import 名** `langgraph.checkpoint.postgres` —— 上游把实现包装在 `langgraph.checkpoint.postgres` 下，`import langgraph_checkpoint_postgres` **不存在** | 归属表判定的对象是 **import 语句的模块路径**；登记发行名会让登记**永不触发** |
| 2 | **守卫规则五的匹配口径** | 「规则五对其做越界判定」 | 归属表**新增带点的 SDK 名**支持（**最长前缀优先**）；`psycopg_pool` 单独登记 | 原实现只按**顶层包名**匹配 —— `langgraph.checkpoint.postgres` 会被 `langgraph` 那条「通用库」条目吃掉，**登记的归属路径形同虚设** |
| 3 | **Checkpointer 的连接形态** | 「用 `AsyncPostgresSaver.from_conn_string(conn_str)`（自带池）」 | 改用上游**支持的池形态**：`AsyncPostgresSaver(conn=psycopg_pool)` | 上游 `from_conn_string` **只给一条连接**（不是池），且连接随 async context manager 退出即关闭 —— 无法作为进程级长生命周期资源持有；池形态同时满足 ADR-0029 D3「接受上游自带池」的**意图**（用的就是上游依赖的同一个池库） |
| 4 | **Schema 定位** | 「独立 Schema，由上游 `.setup()` 建表」 | 连接的 ``search_path`` 固定为 `checkpointer,public` | 上游的建表与查询语句**不带 Schema 前缀**，靠 `search_path` 定位 |
| 5 | **`ExecutionContext` 字段集** | 「字段集恰为规格 §9.1」 | **新增 `thread_id`**（第 10 个字段） | Checkpointer 接入后图执行**必须**带 `configurable.thread_id`；它的来源是 `agent_session.thread_id`。与 `session_id` / `task_id` / `run_id` **同源同理由**（先有字段、后有生产者）—— 属**显式提出的扩展**，非「将来也许用得上」的空位 |
| 6 | **Redis 适配的落点** | 「Redis 通知适配（`runtime/event/` 或 `infrastructure/redis/`）」 | 适配器落 `infrastructure/redis/pubsub.py`；Runtime 侧只拿**窄接口**（`EventNotifier` / `EventSubscription` Protocol） | `redis` SDK 的唯一合法归属是 `infrastructure/redis/`（守卫规则五）—— Runtime 直接 import 会越界 |
| 7 | **规则十的判定口径** | 「脚本不得出现三个表名」 | **剥掉行注释后**再判定 | 脚本的**注释里应该**出现这些表名（解释「它们由上游建」）；要禁止的是**真的去建** |
| 8 | **`payload` 限长的截断策略** | 「超限截断并记 warning」 | **优先砍最长的顶层字符串值**（逐轮砍半）；砍不动则整体替换为标记载荷 | 保住 payload 的**结构**；只砍顶层是因为嵌套深处的字符串「被砍了多少」不可预测 |
| 9 | **SSE 在 Redis 缺失时的降级** | 「SSE 仍可经 `Last-Event-ID` 补发；失去实时性」 | 通知通道不存在时，流退化为「按**保活间隔**轮询 PG」 | 「失去实时性」≠「收不到新事件」；轮询让降级路径**仍然可用**，代价只是延迟变大 |
| 10 | **配置项总数** | 「总数 57 → 58 项」 | **60 项** —— 增 `EA_CHECKPOINTER_POOL_MIN_SIZE` / `EA_CHECKPOINTER_POOL_MAX_SIZE` | 见 §14.2 的实施期补充 —— 连接池参数不得硬编码（守卫规则八） |
| 11 | **事件类型的取值源** | 「``LLM_STARTED`` / ``LLM_COMPLETED`` 由图节点产生」 | 枚举抽到**零依赖**的 `runtime/event/types.py`，Harness 取 `AgentEventType` 而非字面量 | 字面量与枚举构成**第二真相源**（ADR-0031 D2「副本即删除」）；枚举改名时字面量会**静默**变成非法取值，事件被 Event Manager 在写库前挡掉（模型调用事件就此消失，却没有任何报错指向「字面量过期」） |
| 12 | **通知窄接口的单一出处** | 未规定 | 四个调用方曾各写一份**形状相同**的 Pub/Sub Protocol → 收在 `runtime/channels.py` | 副本即删除（ADR-0031 D2） |
| 13 | **「请求取消」的状态推进落点** | 票面 T06 2.3 指定落 `runtime/task/manager.py` | **按票面落 Runtime**：新增 `TaskManager.request_cancel`，接入层只表达「请求取消」，不自己拼状态机 | 基线 §2.5「Task 状态推进是 Runtime 的职责」；接入层拼状态机会让同一套迁移规则**散落两处** |
| 14 | **守卫规则的条数** | 「架构守卫九条」（`CLAUDE.md` §6.1） | 实为**十二条** —— 本切片新增 ⑩（脚本不得出现 Checkpointer 内部表名）、⑪（Harness 不得 import 事件仓储）、⑫（Runtime 不得 import Harness / langgraph） | `CLAUDE.md` §6.1 的条数已就地修订 |

### 18.5 变异检验记录（T08 硬约束）

| 断言 | 故意写坏 | 结果 |
|---|---|---|
| 规则十（版本化脚本不含内部表名） | 在 `V0004` 里加一行 `CREATE TABLE checkpoints (id text);` | ✅ **判失败** → 改回 |
| 规则十一（Harness 不碰事件仓储） | 在 `harness/graph/nodes.py` 里加 `from enterprise_agent.runtime.event.repository import EventRepository` | ✅ **判失败** → 改回 |
| Worker 的 Checkpointer 导入边界 | 在 `apps/agent_worker/consumer.py` 里加 `from enterprise_agent.runtime.checkpoint.repository import CheckpointRefRepository` | ✅ **判失败** → 改回 |
| 守卫规则八（连接池参数不得硬编码） | 把 `create_checkpointer` 的 `min_size` / `max_size` 改回字面量 `1` / `10` | ✅ **判失败** → 改回（守卫关键词表同步补了 `min_size` / `max_size`） |
| 守卫规则十二（Runtime 不得依赖上层与图框架） | 在 `runtime/` 下 import `enterprise_agent.harness.graph.nodes` 或 `langgraph.graph` | ✅ **判失败** → 改回 |

> **一条真实缺陷（已修）** —— 规则十的脚本目录最初写成 `backend/scripts/sql`
> （**仓库根**少算一级），断言因此**恒真**（扫了个空目录）。
> 变异检验当场暴露了它 —— 这正是「新增的守卫断言必须真的能失败」的用处。

---

## 19. Further Notes

### 19.1 实施决策清单（规格已定，票据面可能再遇分叉 —— 预先裁决）

| # | 决策 | 裁决 |
|---|---|---|
| **D1** | **节点内 `publish` 失败怎么办？** | **捕获并记 warning，继续执行** —— 事件是观测数据，其失败不应让整个执行失败。这是**唯一**允许节点内 try/except 的地方，必须写明理由。**不选**「异常原样抛出」（观测数据失败导致业务失败是本末倒置），**不选**「不捕获」（一次 DB 抖动让整个任务失败） |
| **D2** | **`MESSAGE_COMPLETED` 与 assistant 消息落库的先后** | **落库成功之后发** —— 前端收到即回源重拉能拉到完整消息。若落库失败（切片 E D19：终态不受影响），**不发** `MESSAGE_COMPLETED`，改发 `ERROR` |
| **D3** | **保活帧用注释帧还是业务事件？** | **注释帧**（`:keepalive\n\n`）—— SSE 规范内、浏览器自动忽略。业务事件需要往 17 值枚举加第 18 个值，**要改 DDL CHECK**，明确排除 |
| **D4** | **Redis 通知失败影响 `publish` 结果吗？** | **不影响** —— 静默吞掉（记 debug 日志），事件照落 PG。Redis 是加速器不是事实来源 |
| **D5** | **`Last-Event-ID` 非法或不存在怎么办？** | **按「不带」处理** —— 从 `seq = 0` 起补发，不报错。客户端 bug 不该让服务端 500 |
| **D6** | **SSE 连接在 Task 终态后关不关？** | **关** —— 终态事件推完即关。历史可回看（重连时补发），不影响可观测性 |
| **D7** | **前端断线重连要不要自己实现？** | **自己实现**（指数退避 + 手动带 `Last-Event-ID`）—— 原生 `EventSource` 不能带 Authorization 头，用不了 |
| **D8** | **事件落库要不要限制 payload 大小？** | **要** —— `payload` 是 JSONB，建议单条上限 **64 KB**（`MESSAGE_COMPLETED.content` 是完整答案，通常远小于此）。超限**截断并记 warning**，不抛错 |
| **D9** | **Redis channel 名要不要进配置？** | **不进** —— 协议归代码、配置归部署（ADR-0042 D7） |
| **D10** | **`seq` 分配重试几次？** | **5 次** —— 超限抛内部错误，不无限循环 |

### 19.2 与既有文档的关系

- 本规格**不修改**任何 ADR —— ADR-0042 D1 ~ D14 已把切片 C 的决策面裁死；
  本规格填的是实施细节；
- 本规格落地后需回填（T08）：台账 §阶段表 + §阶段文档清单表、根 README 的 Phase 2.0c 行、
  `docs/development/README.md` 的切片规划表、`docs/database/database-design.md` §7 的
  未确认项解除、`CLAUDE.md` §7.2 的现状快照（配置项 58、端点 9）、
  ADR-0033 的复核结论就地指针、切片 B 规格与票据的 D9 就地修订指针；
- **回填一律加就地指针，不静默覆盖既有 ADR 正文**（ADR-0031 的修订留痕纪律）。

### 19.3 本规格的取舍来源

2026-12-07 `/grill-me` 的四轮决策访谈（共 33 项，逐项裁决，决策全部落 ADR-0042）：

- ① **流式粒度** —— 事件级而非 token 级：三个协议都被明文锁过，token 级要四处破例；
- ② **前端改异步** —— 不改前端就没有流式的消费方；
- ③ **Worker 引入 Redis** —— 切片 B 的 D9 本就是为此预留的临时排除；
- ④ **任务级订阅** —— `seq` 的语义域本就是 Task 内，不动 DDL；
- ⑤ **事件独立事务 + 先提交后通知** —— 观测数据不该有回滚业务语义的能力；
- ⑥ **PG 状态 + Redis 通知双路取消** —— 只信 Redis 则通知一丢就永远取消不掉；
- ⑦ **只写不 Resume** —— 恢复的另一半属切片 D；
- ⑧ **`aget_tuple` 取 checkpoint id** —— 天然满足「以 Checkpointer 实际状态为准」，
  并让切片 B §10.3 的复核收口为「Ports 不需扩宽」的终局结论；
- ⑨ **守卫精确放宽而非删除** —— 守卫的价值是约束边界，不是禁止功能；
- ⑩ **手写 SSE 解析** —— `EventSource` 不能带 header，query 传令牌是实质安全缺陷。


---

## 修订（就地修订 · Phase 2.0d 切片 D）

> **纪律** —— 按 [ADR-0031](../adr/0031-adr-granularity-ladder-and-retrofit.md) D3，
> **加指针、不静默覆盖**。

| # | 被修订处 | 修订内容 | 依据 |
|---|---|---|---|
| 1 | §16 排除项表（「Resume」一行） | Resume **归 Phase 3 候选** —— 切片 D 明确不做（「可以恢复任务」≠「从 checkpoint 续跑」） | [ADR-0044](../adr/0044-fault-recovery-contract.md) D2 |
