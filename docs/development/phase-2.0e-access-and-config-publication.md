# Phase 2.0e · 切片 E：接入层与配置发布（规格）

> **章节索引**：§1 背景与目标 · §2 工程现状核对 · §3 用户故事 · §4 术语澄清与分层落位 · §5 模块职责与边界 · §6 核心组件与关系 · §7 Task 创建端点契约 · §8 幂等键读取点 · §9 默认配置快照发布路径 · §10 Worker 回写 assistant 消息 · §11 装配与进程入口 · §12 配置项清单 · §13 实施决策清单 · §14 测试策略与验收标准 · §15 明确不在本阶段范围内的内容 · §16 交付物清单 · §17 实施记录 · §18 Further Notes。

> **状态**：**✅ 已实施**（2026-12-07；票据 `EA-2E0-T01 ~ T07` **全部**落地；
> 实施记录见 §17）。
> **依据**：[ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1 ~ D6（切片归属与前置条件）、
> [ADR-0038](../adr/0038-task-idempotency-key-source.md) D1 ~ D7（幂等键来源契约）、
> [ADR-0035](../adr/0035-task-level-idempotency-key.md) D1 ~ D8（服务端幂等键）、
> [ADR-0039](../adr/0039-phase-1.2-session-persistence-and-message-persistence.md) D1 ~ D7（消息持久化）、
> [ADR-0029](../adr/0029-phase-2-slicing-and-key-choices.md) D1 ~ D4（切片划分与技术选型）、
> [ADR-0032](../adr/0032-runtime-orchestration-state-and-concurrency-contract.md) D1 ~ D6（状态与并发契约）、
> [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md) D1 ~ D4（Ports 通道契约）、
> [ADR-0020](../adr/0020-fastapi-application-skeleton.md) D1 ~ D11（错误信封与骨架契约）。
> **不引入**规格未定义的功能。

---

## 1. 背景与目标

### 1.1 问题陈述

切片 A 把 Runtime 的**状态层**做实了（Session / Task / Run 三个 Manager、状态机、
`session_lock` 互斥、Checkpoint Coordinator、Ports 通道）；切片 B 把**消息链路**做实了
（pydantic 消息契约、Outbox Publisher、Agent Worker 消费循环、Lease / Heartbeat / Fencing Token）。
两者合起来，「消息能可靠地从库里投到队列、再被 Worker 领走执行」这条链路**首次闭合**。

但链路的**起点是空的**。切片 B 收官时的实测结论写得很直白：

> 切片 B 让「消息能可靠地从库里投到队列、再被 Worker 领走执行」这条链路**首次闭合**，
> 但**对外**还没有「Task 创建端点」与「流式输出」。

于是 Phase 2 至今有三个具体困境：

1. **没有入口** —— 全仓**不存在** `POST .../tasks` 端点，`TaskManager.create_task`
   **至今没有任何生产调用方**（只有测试）。用户在 HTTP 层能表达的，只有
   `POST /agent/execute` 与 `POST /sessions/{id}/messages` 这两条**同步**路径 ——
   它们在一次请求内跑完 Agent，**不落 Task、不落 Run、不登记 Outbox、不进队列**。
   换句话说，**切片 A 与 B 建起来的整套 Runtime 编排，在生产链路上没有被触发过一次**。
2. **就算今天把端点写出来，也建不出 Task 行** —— 这不是推测，是**硬阻塞**：
   `TaskManager.create_task` 的 `config_snapshot_id` 是**无默认值的必填关键字参数**，
   `runtime.agent_task.config_snapshot_id` 是 `NOT NULL` + 外键 `ON DELETE RESTRICT`；
   而 `app.config_snapshot` 在生产环境**一行都产不出来** ——
   `application/config/` 下**只有 ORM 模型**（无 repository / service / API），
   `scripts/seed_data.py` **完全不涉及** `app.*` 表，`scripts/sql/` 下的
   `INSERT INTO` 只有一处且属 `runtime` 表。**唯一写入方是测试夹具。**
3. **R3 这条义务被拆开挂账，至今未生效** —— ADR-0019 §2.2 的裁决项 R3
   「助手消息必须有 `task_id`，由应用层保证」被 ADR-0039 D3 推迟到「切片 B 起生效」，
   而切片 B **并不拥有消息落库路径**（它的 `_write_back` 只转 Run / Task 状态，
   **一条消息都不落**）。于是这条义务**两轮都没落地**，且没有一处文档说明它现在归谁。

这三个困境是同一条链上的三段断口，**必须一起补** —— 补一段仍然是断的。
[ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) 因此
把「Task 创建端点 + 幂等键读取点 + 默认配置快照发布路径 + Worker 回写 assistant 消息 + R3 生效」
并成**一个切片**（切片 E），置于切片 C（流式与可观测）**之前**。

### 1.2 目标

| # | 目标 | 对应基线验收 |
|---|---|---|
| G1 | **有入口** —— Task 创建端点落地：用户提交 → Task 落库 → Outbox → MQ → Worker 执行 | 用户提交 → Task 落库 → Outbox → MQ → Worker 执行 → assistant 消息带 `task_id`（前半） |
| G2 | **有幂等** —— `Idempotency-Key` 请求头的读取点落地，重复提交**不重复创建 Task**、不重复执行 | 重复消息不会重复创建 Run（接入侧前置） |
| G3 | **有配置来源** —— 默认配置快照由运维/种子路径发布，端点**可解析出**一个不可变配置版本 | — |
| G4 | **有回写** —— Worker 执行完成后落 assistant 消息，**带 `task_id` / `run_id`** | assistant 消息带 `task_id`（后半） |
| G5 | **R3 生效** —— 「经 Task 执行的助手消息必须有 `task_id`」在本切片落地后**实际生效** | — |

> **G1 ~ G5 是同一条验收链的五段** —— 切片 E 的基线验收口径是
> 「用户提交 → Task 落库 → Outbox → MQ → Worker 执行 → assistant 消息带 `task_id`」，
> 任一段缺失，整条链不成立。

### 1.3 目标之外

- **不做流式** —— Event Manager 实现、`AgentEvent` 的 `seq` 分配改造、SSE Gateway、
  前端 SSE 流式接收与生成中断，全部属**切片 C**；
- **不做恢复扫描** —— Scheduler、Maintenance Worker、失联 Worker 的批量回收、
  投递失败的退避重试属**切片 D**；
- **不接 Checkpointer** —— 属切片 C；
- **不动既有同步路径** —— `POST /agent/execute` 与 `POST /sessions/{id}/messages`
  **完全不改**（它们的 assistant 消息 `task_id` / `run_id` **继续恒为 `NULL`**，
  见 ADR-0041 D4）；
- **不建生产配置写入路径** —— 配置管理属 Phase 6（见 ADR-0041 D2）；
- **不碰前端** —— `frontend/` 目录本切片**零改动**（见 §15.1）。

---

## 2. 工程现状核对

> 本章是**写规格当下的实测事实**，不是设计意图。行号以写规格时的仓库状态为准。

### 2.1 可直接复用的资产（不动）

| 资产 | 位置 | 说明 |
|---|---|---|
| `TaskManager.create_task` | `backend/src/enterprise_agent/runtime/task/manager.py` | 已实现幂等两级保护（先查 → 撞约束 → SAVEPOINT 回滚 → 再查）、**同事务**登记 Outbox 事件、**不开事务**（外部传入 session） |
| `TaskDispatchMessage` 契约 | `backend/src/enterprise_agent/runtime/messaging/contracts.py` | `pydantic`、`extra="forbid"`、带 `message_version`；`outbox_event.event_type` 的 CHECK 枚举**当前只有 `TASK_CREATED`** |
| `MessageManager.append_message` | `backend/src/enterprise_agent/runtime/message/manager.py:46` | **已支持** `task_id` / `run_id` 两个参数（当前恒传 `None`）；`seq` 由 Repository 的 `next_seq` 统一分配 |
| `runtime.agent_message` 的 `task_id` / `run_id` 列 | `scripts/sql/V0001__initial_schema.sql` | **两列已存在且可空** —— R3 是**应用层义务**，不是 DDL 约束 |
| `SessionManager.find_visible` | `backend/src/enterprise_agent/runtime/session/manager.py` | 按租户 + 用户可见性过滤会话 |
| `session_lock` 互斥 | `backend/src/enterprise_agent/runtime/session/lock_repository.py` | 「同一 Session 同一时刻只有一个活动 Run」已由**唯一索引**保证 |
| 三张配置表的 DDL | `scripts/sql/V0001__initial_schema.sql:173` / `:192` / `:317` | `agent_config.tenant_id` **可空**（NULL = GLOBAL，配成对部分唯一索引）；`config_snapshot.tenant_id` **NOT NULL**，唯一约束 `(config_id, revision_id, tenant_id)` |
| 配置表的 ORM | `backend/src/enterprise_agent/application/config/models.py` | `AgentConfig` / `ConfigRevision` / `ConfigSnapshot` + `ConfigScope` / `ConfigType` / `ConfigStatus` 枚举 |
| 统一错误信封 | `backend/src/enterprise_agent/application/api/errors.py` + `exceptions.py` | 错误分类 → 状态码映射（`VALIDATION_ERROR` → 400、`RESOURCE_NOT_FOUND` → 404、`DEPENDENCY_UNAVAILABLE` → 503） |
| Worker 执行链路 | `backend/apps/agent_worker/consumer.py` | 消费 → 反序列化 → 建 Run → 状态闸门 → 领 Lease → 条件 UPDATE 抢 `RUNNING` → 执行 → 回写 → 释放 Lease |

### 2.2 缺口清单

| # | 缺口 | 现状证据 | 归属 |
|---|---|---|---|
| 缺口 1 | **没有 Task 创建端点** | `application/api/routers/v1/` 下只有 `agent.py` / `auth.py` / `sessions.py`；全仓无 `POST .../tasks` | T04 |
| 缺口 2 | **没有幂等键解析件** | 全仓（`backend/src/` / `backend/apps/` / `frontend/src/`）**零命中** `Idempotency-Key`；`create_task` 的 `idempotency_key` 参数**无任何生产调用方** | T03 |
| 缺口 3 | **配置快照无生产来源** | `application/config/` **只有 `models.py`**；`scripts/seed_data.py` 只种 `iam.*`；`scripts/sql/` 的 `INSERT` 只有一处且属 `runtime` 表 | T01 + T02 |
| 缺口 4 | **Worker 不落 assistant 消息** | `apps/agent_worker/consumer.py` 的 `_write_back` 只调 `transition_run` + `transition_task`；该模块**不 import** `MessageManager` | T05 |
| 缺口 5 | **API 进程未装配 Runtime 组件** | `application/api/app.py` 的 lifespan 只挂 `agent_engine` / `identity_provider` / `auth_service` / `chat_model` / `session_service`；**无 `task_manager` / `session_manager`** | T04 |
| 缺口 6 | **R3 未生效** | `runtime.agent_message` 的 `task_id` / `run_id` 两列在应用层**恒传 `None`** | T05 |

### 2.3 与既有文档的出入

- **`MessageManager.append_message` 的 docstring 与本切片冲突** ——
  它写着「`task_id`: 归属的 Task —— **本阶段恒为 `None`**（ADR-0039 D3）」。
  本切片落地后该口径**失效**，docstring 须改（T05）。
- **`TaskManager.create_task` 的 `message_contract` 参数**已被切片 B 填充
  （`EA-2B0-T11`），本切片**不需要**新增消息类型 ——
  `outbox_event.event_type` 的 CHECK 枚举**只有 `TASK_CREATED` 一个值**，本切片继续用它。

---

## 3. 用户故事

| # | 故事 | 验收 |
|---|---|---|
| US-01 | 作为登录用户，我在一个会话里提交一句话，后端**立刻**返回一个 `task_id`，稍后消息历史里出现助手的回答 | G1 / G4 |
| US-02 | 作为客户端，我在网络抖动时**重发同一条提交**，后端**不会**产生两个 Task、也不会让模型跑两遍 | G2 |
| US-03 | 作为运维，我在一个**没有发布过配置快照**的租户上调用该端点，得到一个**说得清原因**的 503，而不是一个看不懂的 500 | G3 |
| US-04 | 作为前端开发者，我按切片 E 写定的**端点契约**（路径 / 请求体 / 响应 / 错误码）写接入代码，不需要读实现代码 | G1 |
| US-05 | 作为审计者，我查一条助手消息，能顺着 `task_id` 找到它所属的 Task 与 Run | G5 |

> **US-01 ~ US-05 在本切片落地后**才有真实调用方（前端）——
> 切片 E 交付的是**契约与后端能力**，前端的改接属切片 C（§15.1）。

---

## 4. 术语澄清与分层落位

### 4.1 「切片 E」这个名字

「接入层与配置发布」里的两个词各指一件事：

- **接入层** —— 指**Application Layer** 的 HTTP 接入面（路由、鉴权、校验、编排调用、
  响应转换）。**不是**指「Agent Harness 的接入层」，也不是指「模型接入层」。
- **配置发布** —— 指「**把一个不可变的配置版本发布出来**」这件事，
  **不是**指「配置管理界面」（那是 Phase 6），也**不是**指「运行时改配置」。

### 4.2 「默认配置快照」的含义

- **默认** —— 指**运维/种子路径发布的、面向全体租户的基线配置**，不是「兜底值」。
  端点**不制造**快照；它**解析**已发布的快照。
- **快照** —— 指 `app.config_snapshot` 的一行：**一个已发布的、不可变的配置版本**。
  它**不是**运行日志，也**不是**「每个 Task 现造一行」（ADR-0041 D2 明确否决了惰性兜底）。

### 4.3 「R3」的含义

本规格中的 **R3** 专指 [ADR-0019](../adr/0019-runtime-schema-design.md) §2.2 / 
[`docs/database/database-design.md`](../database/database-design.md) §2.2 的**逐表裁决项 R3**
（`agent_message.task_id` / `run_id` 可空性）。

> ⚠️ **不要与基线 Phase 2 的「第 3 条验收」混淆** —— 基线 §十九 Phase 2 验收的第三条是
> 「**SSE 支持断线重连**」，那条属**切片 C**，与本切片无关。

### 4.4 分层落位

| 关注点 | 落位 | 层 |
|---|---|---|
| HTTP 路由、请求体校验、响应转换 | `application/api/routers/v1/tasks.py` | Application |
| HTTP 头解析（幂等键） | `application/api/idempotency.py` | Application |
| 端点编排（消息 + Task + 快照解析） | `application/services/task_service.py` | Application |
| 配置表**只读**访问 | `application/config/repository.py` | Application（配置域） |
| 配置表**写入** | `scripts/seed_data.py` | 运维脚本（**不在 `backend/src/`**） |
| Task / Run 状态与幂等 | `runtime/task/` · `runtime/run/` | Runtime |
| 消息落库 | `runtime/message/` | Runtime |
| Worker 回写 assistant 消息 | `apps/agent_worker/consumer.py` | 组合层（跨层宿主进程） |

> **`app.*` 是配置域的表，不是 Runtime 域的表** —— Runtime 的职责是任务生命周期，
> 让它去读 `app.config_snapshot` 会把「配置归属」与「运行时状态」揉在一起。
> 反过来，接入层**不直接**写 ORM —— 一律经 Manager / Repository。

---

## 5. 模块职责与边界

### 5.1 本阶段新增 / 变更的模块清单

| 层 | 新增 | 变更 |
|---|---|---|
| Application · API | `application/api/idempotency.py`、`application/api/routers/v1/tasks.py` | `application/api/routers/v1/__init__.py`（挂载新路由） |
| Application · Service | `application/services/task_service.py` | — |
| Application · 配置 | `application/config/repository.py` | `application/config/models.py`（**只读**，不加写方法） |
| Runtime | — | `runtime/message/manager.py`（**docstring 口径**：`task_id` 不再恒为 `None`） |
| 组合层 | — | `apps/agent_worker/consumer.py`（落 assistant 消息）、`apps/assembly.py`（Worker 侧注入 `MessageManager`） |
| 接入层装配 | — | `application/api/app.py`（装配 Runtime 组件 + Task 服务）、`application/api/deps.py`（新增依赖） |
| 运维脚本 | — | `scripts/seed_data.py`（配置三级链） |
| 测试 | `tests/unit/test_idempotency_key.py`、`tests/unit/test_task_service.py`、`tests/integration/api/test_task_endpoint.py`、`tests/integration/rabbitmq/test_task_dispatch_flow.py` | — |

### 5.2 接入层做什么、不做什么

**做**：

- 解析身份（`Authorization: Bearer` → `IdentityProvider.current_identity`），
  **租户与用户一律来自服务端解析的身份**；
- 解析并校验 `Idempotency-Key` 请求头；
- 校验请求体（`query` 非空、长度上限）；
- 校验目标会话对当前身份**可见**；
- 解析本租户**已发布**的配置快照；
- 在**同一事务**里编排「落 user 消息 → 建 Task → 登记 Outbox 事件」；
- 把 Runtime 领域的异常翻译成**统一错误信封**。

**不做**：

- **不写 Agent 业务逻辑**（CLAUDE.md §6.1）—— 路由只做校验、鉴权、编排调用与响应转换；
- **不在 API 进程里跑 Agent** —— 本端点只**创建 Task**，执行在 Worker 侧；
- **不碰 MQ** —— Outbox 事件由 `TaskManager.create_task` 在**同事务**内登记，
  API 进程**不连 RabbitMQ**（MQ 对 API 是可选依赖，忘配 MQ 会静默堆积）；
- **不改 Schema** —— `V0001 ~ V0003` **全部不动**；
- **不新增配置项**（仍 57 项）。

### 5.3 配置域：生产代码不写、脚本写

这是本切片**最容易被实现者顺手破坏**的一条纪律，因此单列：

| 路径 | 对 `app.*` 的权限 | 依据 |
|---|---|---|
| `backend/src/enterprise_agent/**`（生产代码） | **只读** —— 只允许 `SELECT` | ADR-0041 D2「生产代码一行不写配置表」 |
| `scripts/seed_data.py`（运维脚本） | **写** —— 发布三级链 | ADR-0041 D2 |

**为什么这条纪律值得单列一节** —— `application/config/repository.py` 是本切片**新增**的
配置域数据访问路径。实现者在这个文件里顺手加一个 `create_snapshot()` 是极自然的事，
而那会**当场推翻 ADR-0041 D2 的核心裁决**（把「已发布的不可变配置版本」变成运行日志表）。
因此本规格的 T01 票**只允许**只读方法，验收项 **A10** 对此做**源码级断言**。

### 5.4 Worker 回写的边界

Worker 回写 assistant 消息属于**执行侧的落库**，不是「消息系统」的一部分：

- **回写方** —— `apps/agent_worker/consumer.py`（组合层宿主进程），**不是** Runtime Manager；
- **落库能力** —— 复用 `runtime/message/manager.py` 的 `MessageManager.append_message`
  （Runtime 提供能力，Worker 决定何时调用）；
- **不新增消息类型** —— assistant 消息的 `role` 是既有取值域内的 `assistant`；
- **不做消息重发/补发** —— 落库失败的处理口径见 §10.3，**补齐属切片 D**。

---

## 6. 核心组件与关系

### 6.1 组件关系图

```text
                        ┌──────────────────────── Application ────────────────────────┐
   HTTP POST /sessions/{session_id}/tasks
                        │
                        ▼
        ┌───────────────────────────────────┐
        │  routers/v1/tasks.py              │  路由：校验、鉴权、响应转换
        │  ├─ parse_idempotency_key(headers) │  ← application/api/idempotency.py
        │  ├─ get_session_service / deps     │
        │  └─ get_task_service / deps        │
        └───────────────┬───────────────────┘
                        ▼
        ┌───────────────────────────────────┐
        │  services/task_service.py         │  编排（**开事务**）
        │  ① 校验会话可见（SessionManager）  │
        │  ② 解析配置快照（ConfigSnapshotRepo）│ ← application/config/repository.py（只读）
        │  ③ 同事务：                        │
        │     MessageManager.append_message  │  ← runtime/message/
        │     TaskManager.create_task        │  ← runtime/task/ （同事务登记 Outbox）
        └───────────────┬───────────────────┘
                        ▼
                  runtime.agent_task
                  runtime.agent_message
                  runtime.outbox_event        ──► Outbox Publisher ──► RabbitMQ
                                                                （切片 B 已闭合）
                                                                        │
                                                                        ▼
                                              Agent Worker 消费（切片 B 已闭合）
                                                                        │
                                                          ┌─────────────┴─────────────┐
                                                          ▼                           ▼
                                          ┌────────────────────────┐   ┌────────────────────────┐
                                          │ MessageManager         │   │ TaskManager / RunManager│
                                          │ .append_message(...)   │   │ .transition_*           │
                                          │ ← assistant + task_id  │   │ ← 终态                  │
                                          └────────────────────────┘   └────────────────────────┘
```

### 6.2 组件职责一句话表

| 组件 | 一句话职责 | 明确不负责 |
|---|---|---|
| `routers/v1/tasks.py` | 把 HTTP 请求翻译成一次 `TaskService` 调用 | 业务编排、事务边界 |
| `api/idempotency.py` | 从请求头解出**一个**幂等键或 `None` | 幂等的**语义**（那是 Runtime 的） |
| `services/task_service.py` | 在**一个事务**里编排「消息 + Task + 快照」 | Agent 执行、HTTP 细节 |
| `application/config/repository.py` | **只读**地取本租户已发布的配置快照 | **任何写入** |
| `runtime/task/manager.py` | 建 Task、保证幂等、同事务登记 Outbox | HTTP、事务边界 |
| `runtime/message/manager.py` | 分配 `seq` 并落消息 | 何时落、落什么角色 |
| `apps/agent_worker/consumer.py` | 执行后**回写** assistant 消息与终态 | 消息的业务语义、失败补发 |

### 6.3 为什么端点的编排要单独一个 Service

`routers/v1/sessions.py` 现有的 `send_message` 把编排写在路由里（Phase 1.2 的形态）。
本切片**不沿用**那个形态，理由：

- 本端点要开**一个事务**并在其中跨三个 Manager（消息 / Task / 配置）——
  事务边界写在路由里会让「路由层不许写业务逻辑」这条纪律失守；
- 本端点的编排逻辑（幂等命中 ⇒ 不重复落消息）**必须幂等**，
  放在路由里就没有地方放单元测试。

---

## 7. Task 创建端点契约（对外契约 —— 本切片定案）

> **本节是本切片对外承诺的权威定义**（ADR-0041「影响」段：
> 「端点的对外契约在切片 E 规格中定案」）。切片 C 与前端都以本节为准。

### 7.1 路径与 HTTP 方法

```http
POST /api/v1/sessions/{session_id}/tasks
```

- 前缀 `EA_API_PREFIX`（默认 `/api/v1`）沿用既有约定；
- `{session_id}` 是**路径参数**（UUID）—— 会话是路径上的资源，
  与既有 `GET/POST /sessions/{session_id}/messages` 的形状一致；
- **返回 `202 Accepted`** —— 请求体已被**接受并持久化**，但**尚未执行**。

### 7.2 身份与鉴权

- **请求头**：`Authorization: Bearer <token>`；
- 身份由 `IdentityProvider.current_identity` **从令牌解析**，
  产出 `tenant_id` / `user_id` / `roles` / `permissions`；
- **请求体与路径都不承载任何身份字段** —— 与既有端点同一纪律
  （CLAUDE.md §7.2「会话相关端点一律不含身份字段」）；
- 缺令牌 → 401 `AUTHENTICATION_ERROR`（既有 `get_bearer_token` 行为）。

### 7.3 请求体

```json
{
  "query": "帮我查一下上季度华东区的付款记录",
  "metadata": { "source": "web" }
}
```

| 字段 | 类型 | 必填 | 约束 |
|---|---|---|---|
| `query` | `string` | ✅ | 非空、非纯空白；长度 ≤ `EA_AGENT_MAX_QUERY_LENGTH` |
| `metadata` | `object` | ⬜ | 可空；原样进 `input_payload` |

- **与 `POST /agent/execute` 同构** —— Phase 1 已有的请求形态直接平移，
  两端点面对同一批用户，长度上限与语义口径**必须一致**；
- **未知字段忽略**（沿用既有端点 `extra="ignore"` 的处置）。

### 7.4 幂等键（`Idempotency-Key` 请求头）

契约来自 [ADR-0038](../adr/0038-task-idempotency-key-source.md) D1 ~ D7（**决策本身不变**，
仅「落点属哪一轮」改判为切片 E，见 ADR-0041 D3）：

| 规则 | 内容 |
|---|---|
| 载体 | HTTP 请求头 `Idempotency-Key`（**不是**请求体字段） |
| 来源 | **客户端生成**；服务端**不做内容派生** |
| 格式 | **合法 UUID**；非法 → **400 `VALIDATION_ERROR`** |
| 限长 | ≤ **64** 字符 |
| 缺失 / 空串 | `idempotency_key = None` → **不去重**（每次提交都建新 Task） |
| 作用域 | `(tenant_id, idempotency_key)` —— 租户来自服务端注入的身份 |
| 载体边界 | **不进** `ExecutionContext`，**不进** `RequestContext`；走端点**显式参数** |

### 7.5 响应形态

**成功（含幂等命中）** —— **202**：

```json
{
  "request_id": "0195...",
  "task_id": "0195...",
  "session_id": "0195...",
  "status": "QUEUED"
}
```

| 字段 | 说明 |
|---|---|
| `request_id` | 沿用既有端点的 `request_id` 回传（`RequestContext`） |
| `task_id` | 本次创建（或幂等命中）的 Task 标识 |
| `session_id` | 目标会话标识 |
| `status` | Task 当前状态；新建时为 `QUEUED` |

**幂等命中** —— 返回与首次**完全同形**的响应（**202** + **同一个** `task_id`）：

> HTTP 语义上，「同一逻辑请求的重复提交」返回与首次**相同的状态码和资源标识**才叫幂等。
> 返回 409 会让客户端无法区分「重复提交」与「真冲突」—— 而真正的冲突
> （幂等键命中了**另一个 session** 的 Task）由 `TASK_IDEMPOTENCY_CONFLICT` 单独表达。

### 7.6 错误契约

> 全部走[统一错误信封](../../docs/api/http-error-envelope.md)：
> `{error: {code, category, message, request_id, details?}}`。

| 情形 | HTTP | `code` | `category` | `details` |
|---|---|---|---|---|
| 缺令牌 / 令牌无效 | 401 | `AUTHENTICATION_ERROR` | `AUTHENTICATION_ERROR` | — |
| `query` 缺失、为空、纯空白 | **400** | `VALIDATION_ERROR` | `VALIDATION_ERROR` | `reason: "query_required"` |
| `query` 超长 | **400** | `VALIDATION_ERROR` | `VALIDATION_ERROR` | `reason: "query_too_long"`, `limit` |
| `Idempotency-Key` 非法（格式 / 超长） | **400** | `VALIDATION_ERROR` | `VALIDATION_ERROR` | `reason: "invalid_idempotency_key"` |
| 幂等键命中**另一个 session** 的 Task | **400** | `TASK_IDEMPOTENCY_CONFLICT` | `VALIDATION_ERROR` | — |
| 目标会话对当前身份**不可见** | **404** | `RESOURCE_NOT_FOUND` | `RESOURCE_NOT_FOUND` | — |
| 本租户**无已发布的配置快照** | **503** | `DEPENDENCY_UNAVAILABLE` | `UPSTREAM_ERROR` | `reason: "config_snapshot_not_published"` |
| 数据库不可用 | 503 | `DEPENDENCY_UNAVAILABLE` | `UPSTREAM_ERROR` | — |

**为什么「会话不可见」是 404 而不是 403** —— 会话是否存在属于**不向无权者披露**的信息；
403 等于确认了它存在。

**为什么「无配置快照」是 503 而不是 400 / 404** —— 这不是调用方请求写错了（不是 400），
资源也不是「不存在」（不是 404），而是**服务端侧缺一项开通动作**。
现有 `DependencyUnavailableError` 已有 503 的既有用法（`deps.py` 的 `_translate_unavailable`）。

**为什么长度/语义校验是 400 而不是 422** —— `422` 保留给**请求参数结构**校验失败
（pydantic 层面），语义校验失败走 400（见 `docs/api/http-error-envelope.md` 的映射表）。

### 7.7 事务边界

**一个事务**（接入层开，Runtime **不开**）：

```text
BEGIN
  ├─ INSERT runtime.agent_message   (role=user, task_id=<新建 Task 的 id>, run_id=NULL)
  ├─ INSERT runtime.agent_task      (status=QUEUED, config_snapshot_id=<解析出的快照>)
  └─ INSERT runtime.outbox_event    (event_type=TASK_CREATED, ...)
COMMIT
```

- **user 消息与 Task 必须同生共死** —— 否则会留下「消息写了但 Task 没建成」的孤儿消息：
  Task 没建成就永远没有 Worker 来回写答案，消息历史里出现一条**没有回答的提问**，
  且无任何机制能发现它；
- **Outbox 事件由 `TaskManager.create_task` 在同事务内登记**（切片 B `EA-2B0-T11` 已实现），
  接入层**不重复登记**；
- **幂等命中时** —— 既有 Task **不新建**，**不落第二条 user 消息**，
  **不登记第二条 Outbox 事件**（切片 B `EA-2B0-T11` 裁决 J3 已实现「幂等命中不发事件」）。

### 7.8 与既有同步端点的并存关系

| 端点 | 执行方式 | 落 Task | assistant 消息的 `task_id` / `run_id` | 本切片是否改动 |
|---|---|---|---|---|
| `POST /agent/execute` | **同步**（请求内跑完） | ❌ | 不适用（不落库） | **不动** |
| `POST /sessions/{id}/messages` | **同步**（请求内跑完） | ❌ | **恒为 `NULL`**（ADR-0041 D4） | **不动** |
| `POST /sessions/{id}/tasks`（**新增**） | **异步**（Worker 执行） | ✅ | **非 `NULL`**（R3 生效） | 本切片新增 |

> **这是本切片最容易被误读的一点** —— 仓库里从此存在**两条**消息链路，
> 产出的 assistant 消息**形态不同**（一条带 `task_id`，一条不带）。
> R3 的适用范围因此**收窄**为「**只约束经 Task 执行的助手消息**」
> （ADR-0041 D4）。本规格与后续文档都按此口径书写。

### 7.9 同一会话的并发待执行 Task

端点**不限制**同一会话的并发 `QUEUED` Task：

- CLAUDE.md §5.2 的「同一 Session 同一时刻只允许一个活动 Run」由 **`session_lock`**
  （唯一索引 + fencing token）保证 —— 那是**执行期**的约束，不是**排队期**的约束；
- 拒绝第二个提交会让用户「发了消息但没提交成功」，且是**静默丢弃用户意图**；
- **代价（已知限制）**：同一会话内多个排队 Task 的**执行顺序不确定**
  （取决于 MQ 投递顺序与 Worker 抢占时机）。顺序的呈现属切片 C 的事件流职责。

---

## 8. 幂等键读取点

### 8.1 契约来源与本切片的义务

ADR-0038 D6 ~ D7 已把契约裁死（D6 = 落点属 Task 创建端点；D7 = 只裁决不实现解析件）。
**ADR-0041 D3 把落点改判为切片 E**，并明确：

> ADR-0038 D7「只裁决、不实现无人调用的解析件」的**前提在切片 E 落地时失效**，
> 届时**解析件必须实现**。

### 8.2 解析件落位

**新增** `backend/src/enterprise_agent/application/api/idempotency.py`：

```python
def parse_idempotency_key(raw: str | None) -> uuid.UUID | None:
    """从 ``Idempotency-Key`` 请求头解析幂等键。"""
```

- **不在** `deps.py` 里做成 FastAPI 依赖 —— 依赖注入会把值「注入进路由函数签名」，
  形式上仍是显式参数，但**一旦将来有第二个需要幂等键的端点**，
  就容易被人顺手塞进 `ExecutionContext`，纪律容易破；
- **不在** `runtime/task/` 里 —— HTTP 头解析属接入层，Runtime 不该认识 HTTP。

### 8.3 解析规则

| 输入 | 结果 |
|---|---|
| `None` / 空串 / 纯空白 | `None`（不去重） |
| 合法 UUID（≤64 字符） | `uuid.UUID` |
| 非法格式 | 抛 `ValidationError`（→ 400 `VALIDATION_ERROR`） |
| 长度 > 64 | 抛 `ValidationError`（→ 400 `VALIDATION_ERROR`） |

> **服务端不做内容派生**（ADR-0038 D1）—— 幂等键是客户端给的 UUID，
> 服务端**不**拿 `query` 的哈希当键（那会让「同一句话的两次合法提交」被误判为重复）。

### 8.4 与 TaskManager 的对接

解析结果作为**显式参数**沿调用链下传：

```text
parse_idempotency_key(headers)          # application/api/idempotency.py
  → TaskService.create_task(..., idempotency_key: uuid.UUID | None)
    → TaskManager.create_task(..., idempotency_key=str | None)
```

**幂等的语义全部在 Runtime 侧**（ADR-0035 D1 ~ D5，**已实施**）：

- 作用域 `(tenant_id, idempotency_key)`；
- 命中 → **返回既有 Task**，不新建、不发第二条事件；
- 命中但**属另一个 session** → 抛 `TaskIdempotencyConflictError`
  （`code=TASK_IDEMPOTENCY_CONFLICT`，`category=VALIDATION_ERROR` → 400）。

> **接入层不做「先查后写」** —— 幂等由 Runtime 的「先查 → 撞唯一约束 → SAVEPOINT 回滚 → 再查」
> 两级保护保证（ADR-0035 D3）。接入层**只负责把键传下去**。

### 8.5 不进 `ExecutionContext` / `RequestContext`

CLAUDE.md §5.9 规定 `ExecutionContext` 的字段集**恰为**
`tenant_id` / `user_id` / `session_id` / `task_id` / `run_id` / `roles` / `permissions` /
`request_id` / `conversation_metadata`；`RequestContext` 的字段集**恰为**
`request_id` / `method` / `path` / `client_host`。

**两者都不承载幂等键** —— 幂等键是**端点的局部控制参数**，不是执行上下文的一部分，
也不是请求关联信息。违反这条会让 `ExecutionContext` 的字段集漂移，
而那个字段集是**被显式固定**的。

---

## 9. 默认配置快照发布路径

### 9.1 为什么必须有快照

`runtime.agent_task.config_snapshot_id` 是 `NOT NULL` + 外键 `ON DELETE RESTRICT`。
**没有快照行，就建不出 Task 行** —— 端点会直接撞数据库约束。

这不是「配置管理」问题，而是「**Task 必须绑定一个不可变配置版本**」这条
基线约束（CLAUDE.md §5.4「配置快照不可变：Task 创建时确定本次执行使用的配置版本」）
在**运行时**的必然推论。

### 9.2 三级链形态

```
app.agent_config      (GLOBAL：tenant_id IS NULL，config_type='AGENT_RUNTIME'，status='PUBLISHED')
        │ config_id
        ▼
app.config_revision   (GLOBAL 的修订：revision_no=1，status='PUBLISHED'，config_content 非空)
        │ revision_id
        ▼
app.config_snapshot   (每租户一条：tenant_id = <该租户>，config_version=1)
```

| 表 | `tenant_id` | 理由 |
|---|---|---|
| `app.agent_config` | **可空** → 用 `NULL` 表达 **GLOBAL** | ADR-0041 D2 明写「`agent_config.tenant_id` 可空 ⇒ **默认配置宜用 GLOBAL 形态**，租户级覆盖留 Phase 6」 |
| `app.config_revision` | **无该列**（修订挂在 config 上） | DDL 已如此 |
| `app.config_snapshot` | **NOT NULL** → 必须**按租户各一条** | DDL 已如此；唯一约束 `(config_id, revision_id, tenant_id)` 正好允许「同一 GLOBAL config × N 个租户 = N 条 snapshot」 |

> **这个组合是 DDL 逼出来的唯一解** —— `agent_config` 用 GLOBAL、`snapshot` 用租户级，
> 二者组合起来才既满足「默认配置是全局基线」，又满足 `snapshot.tenant_id` 的 NOT NULL。

### 9.3 发布路径：只在 `scripts/seed_data.py`

[ADR-0041 D2](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) 的裁决：

> **生产代码一行不写配置表** —— 配置表保持「PostgreSQL 为事实来源、发布后不可变」的只读语义；
> **快照的语义是「已发布的不可变配置版本」**，不得为每个 Task 现场造行。

**为什么落在 `scripts/seed_data.py` 而不是新建一条生产写入路径** —— 因为
**租户本身也只有 seed 路径**：`TenantRepository.create()` 存在，但无 service、无 API，
生产唯一租户来源就是 `scripts/seed_data.py`（ADR-0041 D2 的理由段）。
所以「租户与它的初始配置快照同批由 seed 创建」**不是为 Task 端点新开一个口子**，
而是把「运维 provisioning」这件事**做完整**。

**seed 脚本的行为**（幂等，与既有的租户/角色/用户判存在逻辑同构）：

| 步骤 | 判存在依据 | 动作 |
|---|---|---|
| ① GLOBAL `agent_config` | `tenant_id IS NULL AND config_type='AGENT_RUNTIME'` | 存在则跳过 |
| ② GLOBAL `config_revision` | `(config_id, revision_no=1)` | 存在则跳过 |
| ③ 租户级 `config_snapshot` | `(config_id, revision_id, tenant_id)` | 存在则跳过 |

> **脚本当前只处理一个租户**（`EA_SEED_TENANT_CODE`）——
> 因此「每租户一条」在当前形态下就是**一条**。脚本的**形态**按「每个它创建的租户一条」写，
> 以便将来支持多租户时不需要改结构。

**`config_content` 的内容**（`jsonb`，NOT NULL）：

```json
{
  "model_name": "<EA_MODEL_NAME 的值>",
  "max_iterations": 20,
  "execution_timeout_seconds": 120
}
```

- **不含凭据** —— `EA_MODEL_API_KEY` **绝不进入** `config_content`
  （CLAUDE.md §4 红线 11「凭据不落盘到明文」）；
- **不含 `base_url`** —— 内网地址不属配置版本的身份信息，且可能随环境漂移；
- 取值来自 `Settings`（脚本与进程共用同一份配置入口）。

> ⚠️ **本切片的已知限制（必须写明）** —— 快照内容**当前不被执行链路消费**：
> Engine 的模型配置仍来自 `EA_MODEL_*` 环境变量（Phase 1 的形态）。
> 本切片交付的是「**Task 绑定一个不可变配置版本**」这件**身份事实**，
> 「按快照取模型配置」属 Phase 3 / Phase 6。详见 §18.2。

### 9.4 只读读取路径

**新增** `backend/src/enterprise_agent/application/config/repository.py`：

| 方法 | 语义 |
|---|---|
| `find_published_for_tenant(session, tenant_id)` | 取该租户**已发布**的快照中 `config_version` **最大**的那条；无则返回 `None` |

**硬约束（验收项 A10）**：

- **只有读方法** —— 不得出现 `create` / `update` / `delete` / `publish` 之类的方法；
- **不返回裸 ORM 对象** —— 返回领域值对象（沿用 Repository 层的既有纪律）；
- **不开事务、不提交**（与既有 Repository 纪律一致）。

> **为什么不用 `app.config_snapshot.published_at` 排序而用 `config_version`** ——
> `config_version` 是**发布时递增的版本号**，语义明确且与「版本」一一对应；
> `published_at` 在同一事务批量发布时可能相同，排序不稳定。

### 9.5 端点如何解析快照

端点在事务内调用 `ConfigSnapshotRepository.find_published_for_tenant`：

- **找到** → 用它的 `id` 作为 `create_task` 的 `config_snapshot_id`；
- **没找到** → **503 `DEPENDENCY_UNAVAILABLE`**（§7.6）。

> **端点不缓存快照** —— 缓存会引入「快照已发布但端点还拿着旧的」的一致性窗口，
> 而 Phase 2 的量级下每次多一次 `SELECT` 的成本可以忽略。
> 缓存策略属 Phase 6 配置中心的职责。

### 9.6 「端点只对已 seed 的租户可用」

ADR-0041 D2 明写这句约束。它的含义是：

- 端点**不为未开通的租户做任何隐式兜底**；
- 未 seed 的租户调用 → 503，且 `details.reason = "config_snapshot_not_published"`；
- **与 `POST /auth/login` 的现状完全同构** —— 未 seed 的租户**登录不了**，
  未 seed 的租户**也建不了 Task**。两道门的形态一致。

---

## 10. Worker 回写 assistant 消息

### 10.1 现状

`apps/agent_worker/consumer.py` 的 `_write_back` 现状：

```text
写回写（succeeded: bool, error: Exception | None）
  ├─ 校验租约仍然有效 —— 失权就不写（CLAUDE.md §5.9）
  └─ 同一事务内：
       ├─ transition_run   → SUCCEEDED / FAILED
       └─ transition_task  → SUCCEEDED / FAILED
```

**一条消息都不落** —— 该模块**不 import** `MessageManager`。
这正是 R3 两轮未生效的直接原因（ADR-0039 D3 把 R3 推迟到「切片 B 起生效」，
而切片 B 并不拥有消息落库路径）。

### 10.2 落库时机

**执行成功后立刻落**，且**在转终态之前**：

```text
_write_back(succeeded=True)
  ├─ 校验租约仍然有效（失权则整体不写）
  ├─ ① MessageManager.append_message(role="assistant", task_id=<task.id>, run_id=<run.id>)
  └─ ② 同一事务内：transition_run → SUCCEEDED；transition_task → SUCCEEDED
```

**为什么顺序是「先消息、后终态」** —— Task 状态是「客户端读到的真相」，
assistant 消息是它的**载荷**。先落消息再转状态，Task 变 `SUCCEEDED` 时它的答案**一定已经可读**；
反过来会出现「Task 成功但答案查不到」的窗口。

### 10.3 落库失败时的 Task 终态

| 方案 | 取舍 |
|---|---|
| **(a) Task 仍标 `SUCCEEDED`，另外记失败日志** | ✅ **采纳** |
| (b) Task 标 `FAILED` | ❌ |
| (c) Task 停在 `RUNNING`，等恢复扫描 | ❌ |

- **(b) 否决** —— 执行已成功是**事实**，消息写不进去是**另一个**故障。
  标 `FAILED` 会让用户以为「这次没算出来」并触发重试，白烧一次模型调用；
- **(c) 否决** —— 会留下永不收敛的僵尸 Run，而**切片 D 之前没有恢复扫描**。

**(a) 的缺口必须写明**：Task 成功但**没有答案**。
该缺口**留给切片 D 的恢复扫描**补齐（扫描「`SUCCEEDED` 但无 assistant 消息」的 Task）。
**本切片不实现该扫描**（§15.1）。

### 10.4 消息字段

| 字段 | 值 | 依据 |
|---|---|---|
| `role` | `"assistant"` | 既有取值域 |
| `content` | 执行产出的答复文本 | `TaskExecutor.execute` 的返回值（`AgentEngineExecutor` 已收敛成文本） |
| `task_id` | **本 Task 的 id** | **R3 的核心** |
| `run_id` | **本 Run 的 id** | 同上 |
| `seq` | 由 `MessageRepository.next_seq` 分配 | 会话内单调递增（ADR-0019 R2） |
| `message_metadata` | 可空 | 本切片**不填** |

> **user 消息的 `run_id`** —— 端点落 user 消息时**还没有 Run**（Run 由 Worker 执行时创建），
> 因此 user 消息的 `run_id` 为 `NULL`、`task_id` **非空**。
> 这是本切片唯一的「消息两行、`run_id` 不齐」的形态，规格在此显式记录。

### 10.5 与 R3 的关系

R3（ADR-0019 §2.2 / `docs/database/database-design.md` §2.2）：

> `agent_message.task_id` / `run_id` 均可空；**助手消息必须有 `task_id`，由应用层保证**。

**本切片落地后**：

- **经 Task 执行的 assistant 消息** → `task_id` / `run_id` **必非 `NULL`**（应用层保证），
  即 R3 **生效**；
- **同步路径**（`POST /sessions/{id}/messages`）的 assistant 消息 → **继续恒为 `NULL`**，
  即 R3 **不约束**它（ADR-0041 D4 的适用范围收窄）。

> **R3 是应用层义务，不是 DDL 约束** —— `runtime.agent_message` 的两列**保持可空**，
> 本切片**不改** DDL（ADR-0019 R3 修订段：「两列仍为可空」）。

---

## 11. 装配与进程入口

### 11.1 API 进程的装配增量

`application/api/app.py` 的 lifespan 需要**新增**：

| 挂到 `app.state` | 类型 | 来源 |
|---|---|---|
| `runtime_components` | `RuntimeComponents` | `assemble_runtime_components(session_factory)`（组合层已存在） |
| `task_service` | `TaskService` | 新增 —— 持有 `TaskManager` / `MessageManager` / `SessionManager` / `ConfigSnapshotRepository` |

**注意**：API 进程**仍然不连 RabbitMQ** —— `build_resources(ProcessRole.API, resolved)`
保持只带 Database + Redis（切片 B D15 已裁决「投递器不进 API 进程」）。
Outbox 事件由 `TaskManager.create_task` 在**同事务**内登记到 `outbox_event` 表，
由 **Agent Worker 进程内嵌的投递器**送出。

`application/api/deps.py` 需要**新增**一个依赖：`get_task_service(request)` ——
取不到 → **503**（与 `get_session_service` 同款：依赖数据库与装配，缺一个是部署形态问题）。

### 11.2 Worker 进程的装配增量

`apps/assembly.py` 的 `assemble_worker_components` 需要**新增**：

- 构造一个 `MessageManager` 并注入 `TaskDispatchHandler`；
- `TaskDispatchHandler.__init__` 增一个 `messages: MessageManager` 参数。

**不新增进程** —— `apps/` 下仍只有 `api` 与 `agent_worker` 两个真实入口。

### 11.3 Worker 侧的事务边界

assistant 消息与终态转换**同一个事务**（§10.2 的 ①②）—— 这要求
`MessageManager.append_message` 与 `transition_run` / `transition_task`
**共用调用方的事务**。`TaskDispatchHandler` 现有的 `write_scope` 已经是
「每次调用产出一个处于事务中的会话」，因此**两者的原子性由 `_write_back` 内的一次
`async with self._write_scope()` 覆盖**即可。

> **`write_scope` 是事务作用域，不是会话** —— 它在**调用时**产出会话并开启事务。
> `_write_back` 现有代码已经是 `async with self._write_scope() as session:` 包住两次
> `transition_*`；把 `append_message` 放进**同一个 `async with` 块**即自动同事务。

---

## 12. 配置项清单

> **本切片不新增任何配置项** —— 配置项总数**保持 57 项**（ADR-0041「影响」段）。

| 用途 | 配置项 | 来源 |
|---|---|---|
| `query` 长度上限 | `EA_AGENT_MAX_QUERY_LENGTH` | Phase 1.0 既有 |
| 模型配置（进 `config_content`） | `EA_MODEL_NAME` | Phase 1.0 既有 |
| 执行上限（进 `config_content`） | `EA_AGENT_MAX_ITERATIONS` · `EA_AGENT_EXECUTION_TIMEOUT_SECONDS` | Phase 1.0 既有 |
| 幂等键 | — | **无配置项**（格式与限长由 ADR-0038 固定） |
| 快照选取 | — | **无配置项**（规则固定为「本租户 `config_version` 最大且已发布」） |

> **`config_content` 取值不含 `EA_MODEL_API_KEY`**（§9.3）。

---

## 13. 实施决策清单

> 编号 `D<n>` **只在本规格内有效**（ADR-0031 D3 的编号隔离规则）。

| # | 决策 | 依据 |
|---|---|---|
| **D1** | Task 创建端点定为 **`POST /api/v1/sessions/{session_id}/tasks`**（嵌套式，会话在路径上） | §7.1；ADR-0041「端点的对外契约在切片 E 规格中定案」 |
| **D2** | 端点返回 **202 + `{request_id, task_id, session_id, status}`** —— 异步语义，HTTP **不等**执行结果 | §7.5；ADR-0029 D1 切片 E 验收口径 |
| **D3** | **与既有同步端点并存** —— `POST /agent/execute` 与 `POST /sessions/{id}/messages` **完全不动** | ADR-0041 D4；§7.8 |
| **D4** | 端点在**一个事务**里落「user 消息 + `agent_task` + `outbox_event`」 | §7.7；防止「消息写了但 Task 没建成」的孤儿消息 |
| **D5** | 端点**不落** assistant 消息 —— assistant 消息由 **Worker 回写** | ADR-0041 D4；§10.2 |
| **D6** | 幂等键解析件落 **`application/api/idempotency.py`**，走端点**显式参数** | ADR-0038 D6 ~ D7；§8.2 |
| **D7** | 幂等键规则沿用 ADR-0038（UUID 格式 / ≤64 字符 / 缺失不去重 / 非法 400 / 作用域 `(tenant_id, key)`） | ADR-0038 D1 ~ D5 |
| **D8** | **幂等命中返回 202 + 同一个 `task_id`**（与首次同形），不落第二条 user 消息、不发第二条事件 | §7.5；切片 B 裁决 J3 |
| **D9** | 幂等键命中**另一个 session** 的 Task → `TASK_IDEMPOTENCY_CONFLICT`（400 / `VALIDATION_ERROR`） | ADR-0035 D4 |
| **D10** | 端点**校验会话可见性**（`SessionManager.find_visible`）；不可见 → **404 `RESOURCE_NOT_FOUND`** | §7.6；防同租户内越权 |
| **D11** | 本租户**无已发布配置快照** → **503 `DEPENDENCY_UNAVAILABLE`**（`details.reason = "config_snapshot_not_published"`） | §7.6；ADR-0041 D2 |
| **D12** | 端点**不限制**同一会话的并发 `QUEUED` Task —— 活动 Run 唯一性由 `session_lock` 保证；顺序不确定列为已知限制 | §7.9；CLAUDE.md §5.2 |
| **D13** | `query` 长度上限**复用** `EA_AGENT_MAX_QUERY_LENGTH`；超长或为空 → **400 `VALIDATION_ERROR`**（不用 422） | §7.3；`docs/api/http-error-envelope.md` |
| **D14** | `input_payload` = **`{"query": ..., "metadata": {...}?}`** —— 与 `POST /agent/execute` 同构；Worker 侧只取 `query` | §7.3；`apps/agent_worker/consumer.py` 的 `QUERY_FIELD` |
| **D15** | 配置三级链形态 = **GLOBAL `agent_config` + GLOBAL `config_revision` + 每租户一条 `config_snapshot`** | ADR-0041 D2；§9.2 |
| **D16** | 快照**只由 `scripts/seed_data.py` 发布**；**生产代码一行不写配置表** | ADR-0041 D2；§5.3 |
| **D17** | 配置读取路径落 **`application/config/repository.py`**，**只允许读方法** | §5.3；§9.4 |
| **D18** | 快照选取规则 = **本租户 `config_version` 最大且已发布**的那条；端点**不缓存** | §9.5 |
| **D19** | Worker 回写顺序 = **先落 assistant 消息（带 `task_id` + `run_id`），再转 Run / Task 终态**，**同一事务** | §10.2；§11.3 |
| **D20** | 消息落库失败**不改 Task 终态**（仍 `SUCCEEDED` + 失败日志）；缺口留给切片 D —— **就地修订（2026-12-08）**：缺口**只能可见、不可补齐**（原答案不在任何持久化位置），切片 D 改为**只检测 + 告警**（发 `ERROR` 事件），**不补消息、不重跑** | §10.3；[ADR-0044](../adr/0044-fault-recovery-contract.md) D11 |
| **D21** | **前端零改动** —— 前端改接异步端点属切片 C | §15.1；ADR-0029 D1 切片 C 行 |
| **D22** | **不改 Schema、不新增配置项（仍 57）、不新增生产依赖**；**不扩 Ports 签名** | ADR-0041「影响」段；ADR-0033 D4 |

---

## 14. 测试策略与验收标准

### 14.1 测试分层

| 层 | 范围 | 依赖 |
|---|---|---|
| 单元 | 幂等键解析（缺失 / 空 / 非法 / 超长 / 合法）；快照选取规则（版本最大 / 已发布 / 无）；`TaskService` 的编排分支（幂等命中不重复落消息）；**配置仓储的只读性（源码级）** | 无 |
| 集成（database） | 端点建 Task 的**同事务**（消息 + Task + Outbox 三行同生共死）；幂等键唯一约束；快照三级链的 seed 幂等；Worker 回写后 assistant 消息的 `task_id` / `run_id` 非空 | PostgreSQL（`compose.test.yaml` 的 `postgres-test`） |
| 集成（**真并发**） | **端到端**：HTTP 提交 → Task 落库 → Outbox → RabbitMQ → Worker 消费执行 → assistant 消息带 `task_id` | PostgreSQL + RabbitMQ（`compose.test.yaml` 的 `rabbitmq-test`） |
| 契约 | 端点的请求/响应/错误码契约；`Idempotency-Key` 的请求头契约 | 无（进程内 ASGI） |

### 14.2 验收标准

| # | 验收项 | 测试 |
|---|---|---|
| A1 | 端点：**202 + `{request_id, task_id, session_id, status}`**；响应字段与既有端点的命名风格一致 | 契约 |
| A2 | 端点**同事务**落三行：`agent_message`（user）· `agent_task` · `outbox_event`；事务回滚则**三行都不落** | 集成（database） |
| A3 | `Idempotency-Key` **缺失** → 建新 Task；**合法 UUID** → 幂等生效；**非法 / 超长** → **400 `VALIDATION_ERROR`** | 单元 + 契约 |
| A4 | **幂等命中**：同一个键重复提交 → **只有一个 Task**、**只有一条 user 消息**、**只有一条 Outbox 事件**，且响应返回**同一个 `task_id`** | 集成（database） |
| A5 | 幂等键命中**另一个 session** 的 Task → **400 `TASK_IDEMPOTENCY_CONFLICT`** | 集成（database） |
| A6 | 目标会话**不可见** → **404 `RESOURCE_NOT_FOUND`**（不泄漏会话是否存在） | 契约 |
| A7 | 本租户**无已发布快照** → **503 `DEPENDENCY_UNAVAILABLE`**，`details.reason = "config_snapshot_not_published"` | 集成（database） |
| A8 | seed 脚本**幂等** —— 重复执行**不新增** `agent_config` / `config_revision` / `config_snapshot` 行；三级链的 `tenant_id` / `config_version` / `status` 符合 D15 | 集成（database） |
| A9 | **端到端**：HTTP 提交 → Worker 消费 → 助手消息**带 `task_id` 与 `run_id`**（R3 生效）；同会话的 `agent_message` 里 **user 与 assistant 两条都带同一个 `task_id`** | 集成（真并发） |
| A10 | **配置仓储只读** —— `application/config/` 下**不存在**任何写方法（源码级断言） | 单元（源码级） |
| A11 | **同步路径不受影响** —— `POST /sessions/{id}/messages` 的 assistant 消息 `task_id` / `run_id` **仍恒为 `NULL`** | 集成（database） |
| A12 | **本切片不改 Schema** —— `scripts/sql/` **零新增脚本**，`V0001 ~ V0003` **零变更**（Schema 变更面断言） | 单元 |
| A13 | **配置项仍 57 项** —— `EA_*` 清单数量断言不变 | 单元 |
| A14 | **`apps/` 下仍无 `import aio_pika`**（本切片不新增 MQ 直连） | 架构守卫（规则五） |

### 14.3 改动 → 必跑测试集

| 改动 | 必跑 |
|---|---|
| `application/api/idempotency.py` | `tests/unit/test_idempotency_key.py` |
| `application/api/routers/v1/tasks.py` | `tests/integration/api/test_task_endpoint.py`、`tests/unit/test_architecture_imports.py` |
| `application/services/task_service.py` | `tests/unit/test_task_service.py`、`tests/integration/api/test_task_endpoint.py` |
| `application/config/repository.py` | `tests/unit/test_config_snapshot_repository.py`（含 A10 只读断言） |
| `application/api/app.py` · `application/api/deps.py` | `tests/integration/api/`（全量）、`tests/unit/test_architecture_imports.py` |
| `apps/agent_worker/consumer.py` | `tests/integration/rabbitmq/test_task_dispatch_flow.py`、`tests/unit/test_agent_worker_contract.py` |
| `apps/assembly.py` | `tests/unit/test_worker_assembly.py`（若存在）、`tests/integration/rabbitmq/` |
| `runtime/message/manager.py` | `tests/integration/database/test_message_repository.py` |
| `scripts/seed_data.py` | `tests/integration/database/test_seed_config_snapshot.py`（新增） |
| 文档 | `tests/unit/test_docs_consistency.py` |

> **跑批纪律** —— 遵循 CLAUDE.md §6.4：默认只跑**与本次改动直接相关**的最小充分测试集；
> 改动面大、跨模块、发布前或用户明确要求时才跑全量，且**跑之前先说明代价**。
> 报告中**未实际执行的测试必须写明「未跑」，不得写成「通过」**。

---

## 15. 明确不在本阶段范围内的内容

### 15.1 已裁决归属别处

| 排除项 | 归属 |
|---|---|
| Event Manager 实现、`AgentEvent.seq` 分配改造、SSE Gateway、Checkpointer 接入 | 切片 C |
| **前端改接异步端点**、`frontend/` 目录的**任何**改动、轮询 / SSE / 中断 | 切片 C |
| Scheduler、Maintenance Worker、失联 Worker 的批量回收、投递失败退避重试 | 切片 D |
| 「`SUCCEEDED` 但缺 assistant 消息」的**补偿扫描**（§10.3 的缺口） | ~~切片 D~~ —— **已落地（2026-12-08）**，但**不是补偿**：改为**只检测 + 告警**（原答案不可恢复，补一条假的 assistant 消息会污染对话历史，重跑会重放工具调用） | ADR-0044 D11 |
| 配置管理界面、配置版本历史浏览、租户级配置**覆盖** | Phase 6 |
| 生产环境的**配置写入路径**（配置表只读语义） | Phase 6（ADR-0041 D2） |
| **文档一致性守护的「根 README 缺项」盲区扩展** | 独立待开工工单（ADR-0041 D5；台账 §待办第 ① 项） |
| R3 在**同步路径**上的适用 | 永不适用（ADR-0041 D4 收窄范围） |

### 15.2 依据同层排除（不提前实现）

| 不做的事 | 理由 |
|---|---|
| 不给 `agent_message.task_id` / `run_id` 加 **NOT NULL** 约束 | R3 是**应用层义务**；加约束会**拒掉同步路径的合法消息**（ADR-0019 R3 修订段） |
| 不给 `agent_task` / `agent_run` 加任何列 | ADR-0041「不改数据库 Schema」 |
| 不新增 `outbox_event.event_type` 取值 | 当前 CHECK 枚举**只有 `TASK_CREATED`**，本切片用的就是它 |
| 不新增消息类型 / 不改 `TaskDispatchMessage` 契约 | 切片 B 已把消息契约定死（ADR-0029 D2 / ADR-0034 D1） |
| 不扩 `runtime/ports/` 的签名去传幂等键 / 快照 | 幂等键走端点显式参数；快照是 Task 的**列**，不是执行期参数（ADR-0033 D4） |
| 不在 `application/config/` 里加**任何**写方法 | ADR-0041 D2（验收项 A10） |
| 不做「同一会话只允许一个 QUEUED Task」的拒绝逻辑 | D12；`session_lock` 是执行期的约束 |
| 不给端点做**配置快照缓存** | D18；缓存的一致性窗口属 Phase 6 |
| 不把 `Idempotency-Key` 放进 `ExecutionContext` / `RequestContext` | CLAUDE.md §5.9 的字段集是**显式固定**的 |
| 不实现「消息落库失败」的**补偿** | §10.3；~~补偿属切片 D~~ —— **切片 D 已落地，但结论是「不可补偿」**（原答案不在任何持久化位置）；切片 D 改为**只检测 + 告警** | ADR-0044 D11 |

---

## 16. 交付物清单

> **已实施** —— 2026-12-07 由 `EA-2E0-T07` 回填实际落点。

| # | 交付物 | 状态 | 实际落点 / 票据 |
|---|---|---|---|
| 1 | `docs/development/phase-2.0e-access-and-config-publication.md` | ✅ | 本规格 |
| 2 | `docs/development/phase-2.0e-access-and-config-publication-tickets.md` | ✅ | 票据拆分（7 票，全部实施完毕） |
| 3 | `backend/src/enterprise_agent/application/api/idempotency.py` | ✅ | 幂等键解析件 · T03 |
| 4 | `backend/src/enterprise_agent/application/api/routers/v1/tasks.py` | ✅ | Task 创建端点 · T04 |
| 5 | `backend/src/enterprise_agent/application/services/task_service.py` | ✅ | 端点编排 · T04 |
| 6 | `backend/src/enterprise_agent/application/config/repository.py` | ✅ | 配置快照**只读**仓储 · T01 |
| 7 | `backend/src/enterprise_agent/application/api/app.py` · `deps.py` | ✅ | API 进程装配 · T04 |
| 8 | `backend/apps/agent_worker/consumer.py` | ✅ | Worker 回写 assistant 消息 · T05 |
| 9 | `backend/apps/assembly.py` | ✅ | Worker 侧注入 `MessageManager` · T05 |
| 10 | `scripts/seed_data.py` | ✅ | 配置三级链发布 · T02 |
| 11 | `backend/src/enterprise_agent/runtime/message/manager.py` | ✅ | docstring 口径修订（`task_id` 不再恒为 `None`） · T05 |
| 12 | 测试资产 | ✅ | `test_idempotency_key.py` · `test_task_service.py` · `test_config_snapshot_repository.py` · `test_task_endpoint.py` · `test_task_dispatch_flow.py` · `test_seed_config_snapshot.py` · T01 ~ T06 |
| 13 | 文档回填 | ✅ | 台账 · 根 README · `database-design.md` §2.2 R3 · ADR-0019 / ADR-0039 就地指针 · `CLAUDE.md` §7.2 · T07 |
| 14 | `backend/src/enterprise_agent/application/runtime_components.py` | ✅ | **新增**（装配入口从组合层下沉到 Application 层 —— 见 §17 落地差异 L4） · T04 |

**目标达成对照**（§1.2 的 G1 ~ G5）：

| 目标 | 落点 | 验收用例 |
|---|---|---|
| **G1** 有入口 | `routers/v1/tasks.py` + `services/task_service.py` | A1 / A2 · `tests/integration/api/test_task_endpoint.py` |
| **G2** 有幂等 | `api/idempotency.py` + `runtime/task/manager.py`（既有） | A3 / A4 / A5 |
| **G3** 有配置来源 | `scripts/seed_data.py` + `application/config/repository.py` | A7 / A8 / A10 |
| **G4** 有回写 | `apps/agent_worker/consumer.py` | A9 · `tests/integration/rabbitmq/test_task_dispatch_flow.py` |
| **G5** R3 生效 | 同上 | A9 / A11 |

---

## 17. 实施记录

> **已实施** —— 2026-12-07 第 1 轮（`EA-2E0-T01 ~ T07` 全部落地）。

| 轮次 | 日期 | 票 | 说明 |
|---|---|---|---|
| 1 | 2026-12-07 | T01 ~ T07 | **切片 E 收官** —— Task 创建端点落地（202 + 幂等）、配置三级链由 seed 发布、Worker 回写带 `task_id` 的 assistant 消息（R3 生效） |

### 17.1 落地差异（与规格的偏差）

| # | 差异 | 理由 |
|---|---|---|
| L1 | **「已发布」的口径** —— 规格 §9.4 只说「已发布」，未说由什么表达；实现取「`config_snapshot.published_at` **已设置** + 其 `config_revision.status = 'PUBLISHED'` + 其 `agent_config.status = 'PUBLISHED'`」 | DDL 里 `app.config_snapshot` **没有** `status` 列（快照是发布动作的产物，不是可流转状态的实体）；「DRAFT / ARCHIVED」属**修订与配置主体**两张表。口径写死在仓储的 docstring 里 |
| L2 | **落库顺序是「先 Task、后 user 消息」**（规格 §7.7 的示意顺序相反） | `agent_message.task_id` 是**指向** `runtime.agent_task.id` 的外键 —— Task 行不存在时**插不进**带 `task_id` 的消息。规格 §7.7 表达的是**同一事务里的三件事**，不是物理顺序 |
| L3 | **幂等命中的判据是「该 Task 是否已有 user 消息」**（而不是「先查后写」） | 规格 §8.4 明确「接入层**不做**先查后写」；本判据直接检验**要维持的不变式**（「一个 Task 对应一条 user 消息」），且并发窗口里另一个请求已落下的消息**能被看见**，比预读更贴近事实 |
| L4 | **新增** `backend/src/enterprise_agent/application/runtime_components.py` —— `assemble_runtime_components` 从组合层（`apps/assembly.py`）**下沉**到 Application 层 | API 进程也需要该装配产物，而组合层在分层图上**高于** Application —— 接入层反向 import 组合层会形成**向上的依赖**（CLAUDE.md §3）。`apps/assembly.py` **转出**它，对外表面（名字与签名）不变，既有调用方零改动 |
| L5 | **seed 的 GLOBAL `agent_config` 判存键**取 `(tenant_id IS NULL, config_type, name)` | DDL 的部分唯一索引是 `uq_agent_config_config_type_name_where_tenant_null (config_type, name) WHERE tenant_id IS NULL` —— 判存在必须与它**逐字对齐**，否则会撞唯一约束 |
| L6 | **seed 的租户级快照判存在**复用 T01 的只读仓储（`find_published_for_tenant`） | 票据 T02 要求「复用只读仓储的判存在逻辑，避免写两遍」；该查询问的是「该租户是否已有**已发布**的快照」，与「是否需要再发一条」同义 |
| L7 | **`parse_identity_uuid` 上移到** `application/iam/identity.py` | 「身份标识 → UUID」的判定原本是 `session_service.py` 的**私有**函数；Task 服务需要同一份规则 —— **规则只有一份**，不复制第二份实现（连带把 `session_service.py` 的私有副本改为调用它） |
| L8 | **Worker 的 assistant 消息落在 SAVEPOINT 里**（`session.begin_nested()`） | 规格 D20 要求「消息落库失败**不改** Task 终态」。若消息写入与终态转换共用**同一个**事务且不带保存点，一次失败会**毒化整个事务** —— 终态也推进不了。SAVEPOINT 让失败只回滚消息那一段，外层事务仍可提交终态 |
| L9 | **`runtime/message/models.py` 的 docstring 一并修订**（票据只列了 `manager.py`） | 该文件里「**Phase 1.2 恒为 NULL**（ADR-0039 D3）」的注释**同属旧口径**；不改会让代码与文档当场打架 |

### 17.2 验收项核对

| 验收项 | 结论 | 证据 |
|---|---|---|
| A1 | ✅ | `tests/integration/api/test_task_endpoint.py::test_返回202与四字段响应体` |
| A2 | ✅ | `test_同事务落三行`（三行齐落） + `test_消息落库失败则三行都不落`（回滚侧） |
| A3 | ✅ | `test_非法幂等键返回400` + `tests/unit/test_idempotency_key.py` |
| A4 | ✅ | `test_同键重复提交只产生一份`（一个 Task / 一条 user 消息 / 一条 Outbox 事件 / 同一个 `task_id`） |
| A5 | ✅ | `test_幂等键命中另一个会话报冲突`（400 `TASK_IDEMPOTENCY_CONFLICT`） |
| A6 | ✅ | `test_会话不可见返回404`（bob 提交 alice 的会话） |
| A7 | ✅ | `test_无快照租户返回503`（503 `DEPENDENCY_UNAVAILABLE`） |
| A8 | ✅ | `tests/integration/database/test_seed_config_snapshot.py`（三级链齐备 / 幂等 / 外键自洽 / 不含凭据） |
| A9 | ✅ | `tests/integration/rabbitmq/test_task_dispatch_flow.py::test_端到端助手消息带task_id与run_id` |
| A10 | ✅ | `tests/unit/test_config_snapshot_repository.py`（零写方法 / 零写操作调用 / 公开面唯一） |
| A11 | ✅ | 既有同步路径**零改动**（`POST /sessions/{id}/messages` 不动；assistant 消息 `task_id` 仍为 `NULL`） |
| A12 | ✅ | `scripts/sql/` **零新增脚本**，`V0001 ~ V0003` **零变更**；`application/config/models.py` **零改动** |
| A13 | ✅ | 配置项仍 **57** 项（未新增任何 `EA_*`） |
| A14 | ✅ | `apps/` 下**零** `import aio_pika`（既有架构守卫 + `test_agent_worker_contract.py`） |

### 17.3 审查处置

| # | 发现 | 处置 |
|---|---|---|
| F1 | **`ruff format` 会重排仓库既有代码**（`pyproject.toml` 的 `line-length = 100`，但仓库既有代码按 88 排布；CI 只跑 `ruff check`，不跑 `ruff format --check`） | **已回退**全部与本次改动无关的格式化改动 —— diff 只含本切片的实质变更 |
| F2 | `test_agent_worker.py::test_重复投递只建一条Run且只执行一次` **偶发失败**（约 1/3） | **既有的竞态，非本切片引入**：把本次的 Worker 改动 revert 后重跑，仍能复现同样的失败。竞态发生在「`ensure_run` → 领租约 → 条件 UPDATE 抢 `RUNNING`」之间（两个投递并发时，一方抢到执行权、另一方被夺走租约，双方都不执行）。**留作独立工单**，本切片不处置 |

### 17.4 遗留项

| # | 遗留 | 归属 |
|---|---|---|
| R1 | **配置快照内容不被执行链路消费** —— Engine 的模型配置仍来自 `EA_MODEL_*` | Phase 3 / Phase 6（§18.2 限制 1） |
| R2 | **「Task 成功但无 assistant 消息」的补偿扫描**未实现（规格 D20 的已知缺口） | 切片 D（§18.2 限制 3） |
| R3 | **同一会话内多个排队 Task 的执行顺序不确定** | 切片 C（§18.2 限制 2） |
| R4 | **端点只对已 seed 的租户可用** | Phase 6（§18.2 限制 4） |
| R5 | **新端点在切片 E 阶段没有前端调用方** | 切片 C（§18.2 限制 6） |
| R6 | **Worker 的重复投递竞态**（F2） | 独立工单（§17.3） |

---

## 18. Further Notes

### 18.1 本规格的取舍来源

2026-12-07 `/grill-me` 的三轮取舍（分叉点见票据文档「§二」）：

- ① **端点路径取嵌套式**（`/sessions/{id}/tasks`）而非 `/tasks` + 请求体带 `session_id` ——
  会话是路径上的资源，与既有消息端点形状一致；
- ② **与既有同步端点并存**而非改造 —— ADR-0041 D4 已把同步路径显式保留；
- ③ **端点同时落 user 消息**且与 Task **同事务** —— 否则会出现「有提问没回答」的孤儿消息；
- ④ **配置三级链取「GLOBAL config + 租户级 snapshot」** —— 这是 `agent_config.tenant_id` 可空
  与 `config_snapshot.tenant_id` NOT NULL 组合下的**唯一解**；
- ⑤ **Worker 回写「先消息、后终态」**，且**落库失败不改终态** —— 执行成功是事实，
  消息写不进去是另一个故障；
- ⑥ **票据切 7 张**，配置的**读路径**与**写路径**分票（纪律相反，混票必被顺手破坏）；
- ⑦ **前端不触碰** —— 前端改接异步端点必然牵扯「怎么等答案」，那是切片 C 的裁决范围。

### 18.2 已知限制（本切片落地后仍然存在）

| # | 限制 | 归属 |
|---|---|---|
| 1 | **配置快照内容不被执行链路消费** —— Engine 的模型配置仍来自 `EA_MODEL_*`；本切片交付的是「Task 绑定一个不可变配置版本」这件**身份事实** | Phase 3 / Phase 6 |
| 2 | **同一会话内多个排队 Task 的执行顺序不确定** | 切片 C（事件流呈现顺序） |
| 3 | **「Task 成功但无 assistant 消息」的补偿**未实现 | 切片 D（恢复扫描） |
| 4 | **端点只对已 seed 的租户可用** —— 未 seed 的租户**登录不了**，**也建不了 Task** | Phase 6（租户开通流程） |
| 5 | **同步路径的 assistant 消息仍无 `task_id`** —— 仓库里同时存在两种形态的消息 | 永不适用（ADR-0041 D4） |
| 6 | **新端点在切片 E 阶段没有前端调用方** —— 契约与后端能力先行，前端改接属切片 C | 切片 C |

### 18.3 与既有文档的关系

- **本规格不修改**任何 ADR —— ADR-0041 D1 ~ D6 已把切片 E 的归属与前置条件裁死；
  本规格填的是 ADR-0041「影响」段明确留下的空白：**端点的对外契约**；
- **本规格落地后需回填**（T07）：台账 §阶段表 + §阶段文档清单表、根 README 的 Phase 2.0e 行、
  `docs/database/database-design.md` §2.2 的 R3 行、ADR-0019 §2.2 与 ADR-0039 D3 的
  **就地指针**（R3 已生效）、`CLAUDE.md` §7.2 的现状快照；
- **回填一律加就地指针，不静默覆盖既有 ADR 正文**（ADR-0031 的修订留痕纪律）。

### 18.4 下一步

- 按票据文档的**阻塞图**实施 `EA-2E0-T01 ~ T07`；
- 切片 E 收官后进入**切片 C**（流式与可观测）—— 它依赖本切片交付的**异步入口**与
  **带 `task_id` 的助手消息**。


---

## 修订（就地修订 · Phase 2.0d 切片 D）

> **纪律** —— 按 [ADR-0031](../adr/0031-adr-granularity-ladder-and-retrofit.md) D3，
> **加指针、不静默覆盖**（规则写在被修订处，原始裁决保留）。

| # | 被修订处 | 修订内容 | 依据 |
|---|---|---|---|
| 1 | §13 D20 | 「缺口留给切片 D **补齐**」→ **只能可见、不可补齐** —— 原答案不在任何持久化位置；切片 D 改为**只检测 + 告警** | [ADR-0044](../adr/0044-fault-recovery-contract.md) D11 |
| 2 | §16 排除项表（「补偿扫描」一行） | **已落地**，但**不是补偿** | ADR-0044 D11 |
| 3 | §16 排除项表（「不实现补偿」一行） | 同上 | ADR-0044 D11 |
