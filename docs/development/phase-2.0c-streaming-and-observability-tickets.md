# Phase 2.0c · Ticket 拆分索引与票面

> 本页是 **Phase 2.0c（切片 C · 流式与可观测）** 的票据拆分结果。
>
> - **唯一需求依据** 是
>   [`phase-2.0c-streaming-and-observability.md`](./phase-2.0c-streaming-and-observability.md)（下称「规格」）。
>   **不引入规格未定义的功能**；规格未覆盖处的分叉点已在 §二逐条裁决并落到对应票。
> - 内部编号 `EA-2C0-Txx` 用于代码注释与提交信息追溯。
> - **本阶段不新增 GitHub Issue**（沿用第二代承载方式，见 `docs/development/README.md` §三）。
> - 决策留痕：[ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md)
>   （切片 C 的架构决策，已 Accepted），由 **T08** 落地回填，**不静默覆盖**既有 ADR。

---

## 一、票一览

| 内部编号 | 标题 | 阻塞于（Blocked by） | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-2C0-T01` | Checkpointer 依赖 + `checkpointer` 空 Schema + SDK 归属登记 + 新增配置项 | 无（可立即开始） | 基础设施 · 配置 | ✅ 已落地 |
| `EA-2C0-T02` | Event Manager（`EventPort` 实现 + `seq` 分配 + Redis 通知 + 补发查询） | T01（Worker 侧 Redis 资源需先可用） | Runtime | ✅ 已落地 |
| `EA-2C0-T03` | Harness 侧事件产生（图节点注入 `EventPort`） | T02 | Harness | ✅ 已落地 |
| `EA-2C0-T04` | Worker 侧生命周期事件 + Checkpointer 接入与引用登记 + Worker 资源集合加 Redis | T01、T02、T03 | 组合层 · Runtime | ✅ 已落地 |
| `EA-2C0-T05` | SSE Gateway（端点 + 补发 + 保活 + 鉴权） | T02 | Application | ✅ 已落地 |
| `EA-2C0-T06` | 取消端点与 Worker 取消感知（PG 状态 + Redis 通知双路） | T04 | Application · 组合层 | ✅ 已落地 |
| `EA-2C0-T07` | 前端改走异步端点 + SSE 客户端 + 取消按钮 | T05、T06 | 前端 | ✅ 已落地 |
| `EA-2C0-T08` | 守卫测试改写与新增断言 + 文档回填 | T01 ~ T07 全部 | 测试 · 文档 | ✅ 已落地 |

> **实施状态（2026-12-07）** —— 八张票**全部实施完毕**；
> 逐票的落地内容、实施期的**显式偏离**与**变异检验**记录见
> [`phase-2.0c-streaming-and-observability.md`](./phase-2.0c-streaming-and-observability.md) §18。

> **不单独占票的四项**（规格已明确，避免票据冗余）：
> - **`MESSAGE_COMPLETED` 与 assistant 消息落库的先后**（规格 D2）随 **T04** 落地 ——
>   它是 Worker 回写路径上的一个**顺序约束**，不是独立功能；
> - **SSE 帧格式与保活帧**（规格 §7.3、§11.2）随 **T05** 落地 ——
>   它们与端点是**同一个契约面**（规格 §11），拆票会制造「契约与实现分处两地」；
> - **取消的幂等语义**（规格 §12.1）随 **T06** 落地 —— 与端点契约同面；
> - **Redis 通知失败不影响落库**（规格 D4）随 **T02** 落地 —— 那是 Event Manager
>   **内部的一个形状约束**（通知失败不得冒泡），拆票反而让人以为「通知失败的处置是别的事」。

> **读路径与写路径分票** —— **T02 写**（事件落库 + 通知）、**T05 读**（订阅 + 补发 + 推送）。
> 纪律相反，混在一票里实施者极可能顺手在 SSE 侧直接写库，
> 绕开 Event Manager 的 `seq` 分配与事务边界（规格 §8）。

---

## 二、阻塞图与推荐实施顺序

```text
   T01（依赖 + 空 Schema + 配置项）
          │
          ├──────────────────┬──────────────────┐
          ▼                  ▼                  ▼
   T02（Event Manager）  T03（Harness 事件）  T04（Worker 事件 + Checkpointer）
          │                  │                  │
          └──────────────────┴─────────┬────────┘
                                       │
                          ┌────────────┴────────────┐
                          ▼                         ▼
                   T05（SSE Gateway）        T06（取消）
                          │                         │
                          └────────────┬────────────┘
                                       ▼
                                T07（前端）
                                       │
                                       ▼
                                T08（守卫 + 回填）
```

| 轮次 | 票 | 说明 |
|---|---|---|
| 1 | T01 | 依赖与基础设施**必须最先** —— 后续所有票都要用到 `checkpointer` Schema、Redis 资源与新增配置项 |
| 2 | T02、T03 | 两票**可并行**：T02 在 Runtime 侧实现 `EventPort`，T03 在 Harness 侧消费它（**只依赖协议，不依赖实现**） |
| 3 | T04 | Worker 侧收口 —— 依赖 T01（Checkpointer）、T02（EventPort 实现）、T03（Harness 已会发事件） |
| 4 | T05、T06 | 两票**可并行**：T05 是 SSE 读路径，T06 是取消写路径 |
| 5 | T07 | 前端 —— 依赖 T05（有 SSE 端点）与 T06（有取消端点） |
| 6 | T08 | 守卫测试改写 + 文档回填 —— **切片 C 收官** |

### 本轮实施的分叉点裁决（2026-12-07）

规格 §1 ~ §19 已把行为**全部裁死**。实施期仍会遇到三类分叉点，预先裁决如下：

| # | 分叉点 | 裁决 |
|---|---|---|
| **J1** | **节点内 `publish` 失败要不要抛？** | **捕获并记 warning，继续执行** —— 事件是观测数据，其失败不应让整个执行失败。这是**唯一**允许节点内 try/except 的地方，代码里必须写明理由（规格 D1）。**不选**「异常原样抛出」（观测数据失败导致业务失败是本末倒置），**不选**「不捕获」（一次 DB 抖动让整个任务失败） |
| **J2** | **`MESSAGE_COMPLETED` 在消息落库前还是后发？** | **落库成功之后发** —— 前端收到即回源重拉能拉到完整消息。落库失败时**不发**该事件，改发 `ERROR`（规格 D2） |
| **J3** | **保活帧用注释帧还是新增业务事件类型？** | **注释帧**（`:keepalive\n\n`）—— SSE 规范内、浏览器自动忽略。业务事件要往 17 值枚举加第 18 个值，**要改 DDL CHECK**（规格 D3） |
| **J4** | **`publish` 里的 Redis 通知失败要不要冒泡？** | **静默吞掉**（记 debug 日志），事件照落 PG —— Redis 是加速器不是事实来源（规格 D4） |
| **J5** | **SSE 连接在 Task 终态后关不关？** | **关** —— 终态事件推完即关；历史可回看（重连时补发），不影响可观测性（规格 D6） |
| **J6** | **前端断线重连谁负责？** | **前端自己实现**（指数退避 + 手动带 `Last-Event-ID`）—— 原生 `EventSource` 不能带 Authorization 头，用不了（规格 D7） |
| **J7** | **payload 要不要限大小？** | **限 64 KB**，超限**截断并记 warning**，不抛错 —— `MESSAGE_COMPLETED.content` 是完整答案，通常远小于此（规格 D8） |
| **J8** | **Redis channel 名要不要进配置？** | **不进** —— 协议归代码、配置归部署（规格 D9 / ADR-0042 D7） |
| **J9** | **`seq` 分配重试几次？** | **5 次**，超限抛内部错误，不无限循环（规格 D10） |

---

## 三、票面

### EA-2C0-T01：Checkpointer 依赖 + `checkpointer` 空 Schema + SDK 归属登记 + 新增配置项

**1. 实施目标**

把「接 Checkpointer」所需的**外部依赖与基础设施前置**一次备齐，
让后续所有票都能直接使用 `checkpointer` Schema 与新增的配置项。

**2. 实施内容**

| # | 内容 | 落点 |
|---|---|---|
| 2.1 | 引入生产依赖 `langgraph-checkpoint-postgres==3.2.1`（连带 `psycopg-pool`、`orjson`） | `backend/pyproject.toml` + `uv.lock` |
| 2.2 | 版本化 SQL 脚本：**只建空 Schema** `CREATE SCHEMA IF NOT EXISTS checkpointer;` | `scripts/sql/V0004__checkpointer_schema.sql` |
| 2.3 | SDK 归属表登记 **import 名** `langgraph.checkpoint.postgres`（发行名是 `langgraph-checkpoint-postgres`；登记发行名会让规则五**永不触发** —— 守卫判定的是 import 语句的模块路径） | `backend/src/enterprise_agent/infrastructure/future_contracts.py` |
| 2.4 | 新增配置项 `EA_SSE_KEEPALIVE_SECONDS`（默认 15）；**实施期增补** `EA_CHECKPOINTER_POOL_MIN_SIZE` / `EA_CHECKPOINTER_POOL_MAX_SIZE`（连接池参数不得硬编码 —— 守卫规则八） | `backend/src/enterprise_agent/infrastructure/config/settings.py` + `backend/.env.example` |
| 2.5 | 配置项总数 57 → **60** | 同上 |

**3. 硬约束**

- **本仓库 DDL 只建空 Schema** ——
  `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` 三张表
  **由上游 `.setup()` 创建**，脚本里**一个字都不许出现**（规格 §15.3 的新增守卫断言）；
- `langgraph-checkpoint-postgres` 要求 `langgraph-checkpoint>=4.3.0,<5.0.0`
  —— 当前锁定 **4.3.2**，兼容；`uv lock` 后确认无版本降级。

**4. 验收**

| # | 项 |
|---|---|
| 4.1 | `uv lock --check` 通过；`langgraph-checkpoint-postgres` 在 lock 中且版本为 3.2.1 |
| 4.2 | `scripts/sql/V0004__checkpointer_schema.sql` 只含 `CREATE SCHEMA`，**零个** Checkpointer 内部表名 |
| 4.3 | SDK 归属表含 `langgraph.checkpoint.postgres`；架构守卫规则五对其做越界判定（归属表匹配支持**带点的模块名**、最长前缀优先） |
| 4.4 | `EA_SSE_KEEPALIVE_SECONDS` 与 `EA_CHECKPOINTER_POOL_*` 出现在 `.env.example`；配置项总数断言更新为 **60** |
| 4.5 | `uv run ruff check .` 与 `uv run mypy` 通过 |

**5. 阻塞关系**

无 —— **可立即开始**。

---

### EA-2C0-T02：Event Manager（`EventPort` 实现 + `seq` 分配 + Redis 通知 + 补发查询）

**1. 实施目标**

把 `EventPort` 从**协议**变成**可用的实现**：事件落 PG、`seq` 单调、提交后发 Redis 通知，
并提供 SSE 补发所需的查询能力。

**2. 实施内容**

| # | 内容 | 落点 |
|---|---|---|
| 2.1 | `EventManager` 实现类：构造期注入 `session_factory` 与**可选的** Redis 客户端 | `backend/src/enterprise_agent/runtime/event/manager.py`（新） |
| 2.2 | `publish()` 的内部时序：校验 `event_type` ∈ `AgentEventType` → 反查租户归属 → 开短事务分配 `seq` 并插入 → **提交后**发 Redis 通知 | 同上 |
| 2.3 | `seq` 分配：沿用 `next_seq`（读-改-写），撞 `(task_id, seq)` 唯一约束则**重试**，上限 **5 次** | 同上 + `runtime/event/repository.py` |
| 2.4 | 新增仓储方法 `list_by_task_after(session, *, task_id, after_seq, limit=500)` | `runtime/event/repository.py` |
| 2.5 | Redis 通知：channel `ea:events:task:{task_id}`（**代码常量**，不进配置），消息体 `{"task_id":..., "seq": N}` | 同上 |
| 2.6 | 通知失败**静默吞掉**（记 debug 日志），**不影响** `publish` 结果 | 同上 |
| 2.7 | payload 大小上限 **64 KB**，超限截断并记 warning | 同上 |

**3. 硬约束**

- **`EventPort` 协议签名不变**（`publish(task_id, event_type, payload, run_id)`）——
  Ports 不因本切片扩宽（ADR-0034 / ADR-0033）；
- **不暴露 `seq` 参数** —— 序号分配权收在实现方一处（协议既有纪律）；
- **不写 `runtime.agent_event` 以外任何表**；
- **不依赖 LangGraph**、不解析 LangGraph 内部事件结构；
- Redis 客户端为**可选** —— 未装配时通知逻辑整体跳过，不报错。

**4. 验收**

| # | 项 | 对应验收项 |
|---|---|---|
| 4.1 | 事件落 PG，`seq` 在 Task 内严格递增、无重复 | A1 |
| 4.2 | 非法 `event_type` 被挡在写库之前（表里无新行） | A2 |
| 4.3 | 事件落库失败**不影响** `publish` 的返回语义（抛错但不污染他表） | A3 |
| 4.4 | 断言调用序：**先提交 PG，后发 Redis 通知** | A4 |
| 4.5 | 通知发出后可从 PG 查到该事件 | A5 |
| 4.6 | `list_by_task_after` 只返回 `seq > after_seq`，按 `seq` 升序，有 limit | — |
| 4.7 | Redis 不可用时 `publish` 仍成功落库 | A21 |
| 4.8 | `runtime/event/manager.py` **零** `harness` import、**零** `langgraph` import | — |

**5. 阻塞关系**

阻塞于 **T01**（Worker 侧 Redis 资源需先可用）。

---

### EA-2C0-T03：Harness 侧事件产生（图节点注入 `EventPort`）

**1. 实施目标**

让**图节点**能发出标准化事件 —— `LLM_STARTED` / `LLM_COMPLETED` 由 `generate` 节点产生。

**2. 实施内容**

| # | 内容 | 落点 |
|---|---|---|
| 2.1 | `build_generate(...)` 增加 `event_port: EventPort \| None = None` 参数（**可空**） | `backend/src/enterprise_agent/harness/graph/nodes.py` |
| 2.2 | 节点内：调模型**前**发 `LLM_STARTED`（payload `{"model": ...}`）、**后**发 `LLM_COMPLETED`（payload `{"model", "usage"?, "finish_reason"?}`） | 同上 |
| 2.3 | `task_id` / `run_id` 从 `ExecutionContext` 取（节点已能经 `get_runtime()` 读到） | 同上 |
| 2.4 | `publish` 异常**捕获并记 warning，继续执行**（规格 D1 / J1） | 同上 |
| 2.5 | `build_state_graph(...)` 透传 `event_port` | `backend/src/enterprise_agent/harness/graph/builder.py` |

**3. 硬约束**

- **节点纪律不变** —— 不读环境变量 / 不读数据库 / 不读 Redis / 不原地改 state /
  不持有请求级可变状态；
- **`EnterpriseAgentState` 字段集仍为六个** —— **不加字段**；
- **Harness 不直接写 `runtime.agent_event`** —— 只经 `EventPort`；
- **不暴露模型内部思维链** —— `LLM_*` 的 payload 只有元信息；
- 2.4 的 try/except 是**唯一**允许的节点内异常捕获，代码里必须写明理由。

**4. 验收**

| # | 项 | 对应验收项 |
|---|---|---|
| 4.1 | 模型调用前后各发一条事件，顺序正确 | A12 |
| 4.2 | `publish` 抛异常时**节点仍正常返回** | A3 |
| 4.3 | `event_port=None` 时节点行为与改造前**完全一致** | — |
| 4.4 | `harness/` 下**无** `runtime.event` 的仓储 import（架构守卫断言） | A10 |
| 4.5 | State 六字段的既有单测**继续通过** | A11 |

**5. 阻塞关系**

阻塞于 **T02**（需要 `EventPort` 的实现存在才能做端到端验证；
但**代码层面只依赖协议**，可与 T02 并行开发）。

---

### EA-2C0-T04：Worker 侧生命周期事件 + Checkpointer 接入与引用登记 + Worker 资源集合加 Redis

**1. 实施目标**

Worker 侧把「一次执行」变成**可观测的事件序列**，并把 Graph State 落进 PG、
把 checkpoint 引用登记入表。

**2. 实施内容**

| # | 内容 | 落点 |
|---|---|---|
| 2.1 | Worker 资源集合新增 `RedisResource`（登记顺序：数据库 → RabbitMQ → Redis，释放逆序） | `backend/src/enterprise_agent/infrastructure/resource_sets.py` |
| 2.2 | `TaskDispatchHandler` 装配 `EventPort`（Runtime 侧 `EventManager` 实现） | `backend/apps/assembly.py` |
| 2.3 | 生命周期事件：抢到 `RUNNING` 后发 `TASK_STARTED`；成功发 `MESSAGE_COMPLETED` + `TASK_COMPLETED`；失败发 `TASK_FAILED`；消息落库失败发 `ERROR` | `backend/apps/agent_worker/consumer.py` |
| 2.4 | **`MESSAGE_COMPLETED` 在 assistant 消息落库成功之后发**（规格 D2 / J2） | 同上 |
| 2.5 | Checkpointer 装配：`AsyncPostgresSaver.from_conn_string(...)`（`autocommit=True` + `row_factory=dict_row`），启动期调 `.setup()` | `backend/src/enterprise_agent/application/agent_runtime.py` |
| 2.6 | `LangGraphExecutor` 编译时**传 checkpointer**；`thread_id` 取 `agent_session.thread_id` | `backend/src/enterprise_agent/harness/graph/executor.py` + `apps/assembly.py` |
| 2.7 | 执行结束 `aget_tuple(config)` 取 `checkpoint_id` → `CheckpointCoordinator.register_reference(...)` | `backend/apps/agent_worker/consumer.py` |
| 2.8 | 登记前**校验租约有效性**（ADR-0033 D4 的执行权校验点仍在编排层） | 同上 |

**3. 硬约束**

- **`.setup()` 的调用参数必须满足上游约束** ——
  `autocommit=True` + `row_factory=dict_row`，否则建表不落库、行访问抛 `TypeError`；
- **Worker 进程**才装配 Checkpointer，**API 进程不装配**（API 不跑图）；
- **`CheckpointRefPort` / `EventPort` 签名不变宽** —— 复核结论见 ADR-0042 D12，
  `CheckpointCoordinator` **不感知 Checkpointer**；
- **Redis 仍是可选依赖** —— 未配 `EA_REDIS_URL` 时资源保持 DISABLED、
  不报错、不阻断启动；事件仍落 PG；
- **Redis 通知失败不影响执行结果**。

**4. 验收**

| # | 项 | 对应验收项 |
|---|---|---|
| 4.1 | Worker 事件序列顺序正确（`TASK_STARTED` → … → `TASK_COMPLETED`） | A12 |
| 4.2 | `MESSAGE_COMPLETED` 在消息落库之后；落库失败时**不发**该事件而发 `ERROR` | A13 |
| 4.3 | Checkpointer 接入后 PG 的 `checkpointer.checkpoints` 有行 | A14 |
| 4.4 | 登记的 `checkpoint_id` 能被 `aget_tuple` 查回同一个 id（**对照过的引用**） | A15 |
| 4.5 | `CheckpointCoordinator` 重复登记同一 `(thread_id, checkpoint_id)` → 返回既有行、不报错 | A16 |
| 4.6 | `thread_id` 等于 `agent_session.thread_id` | A17 |
| 4.7 | Redis 缺失时执行**不受影响**、事件仍落 PG | A21 |
| 4.8 | Worker 的 `EventPort` / Checkpointer 相关 import 满足改写后的守卫约束 | — |

**5. 阻塞关系**

阻塞于 **T01、T02、T03**。

---

### EA-2C0-T05：SSE Gateway（端点 + 补发 + 保活 + 鉴权）

**1. 实施目标**

把事件以 `text/event-stream` 推给浏览器，并做到**断线重连不丢不重**。

**2. 实施内容**

| # | 内容 | 落点 |
|---|---|---|
| 2.1 | SSE 端点 `GET /api/v1/sessions/{session_id}/tasks/{task_id}/events` | `backend/src/enterprise_agent/application/api/routers/v1/events.py`（新） |
| 2.2 | 流服务：订阅 Redis channel → 按 `seq > last_sent` 从 PG 拉 → 推 SSE 帧 | `backend/src/enterprise_agent/application/services/event_stream_service.py`（新） |
| 2.3 | 鉴权：Bearer + Task 属于该 Session + Session 对当前租户可见；**不可见 → 404** | 同上 |
| 2.4 | `Last-Event-ID` 补发：带 N → 推 `seq > N`；不带 → 从 `seq = 0` 起；非法/不存在 → 按不带处理 | 同上 |
| 2.5 | 帧格式：`id:` = `seq`、`event:` = `event_type`、`data:` = JSON `{task_id, run_id, seq, event_type, payload, created_at}` | 同上 |
| 2.6 | 保活：空闲超 `EA_SSE_KEEPALIVE_SECONDS` 发注释帧 `:keepalive\n\n` | 同上 |
| 2.7 | 终态事件（`TASK_COMPLETED` / `TASK_FAILED` / `TASK_CANCELLED`）推完**关闭连接** | 同上 |
| 2.8 | 响应头：`Cache-Control: no-cache`、`Connection: keep-alive`、`X-Accel-Buffering: no` | 同上 |

**3. 硬约束**

- **端点必须是异步端点** —— 事件推送在事件循环内完成，不占用线程池；
- **API 层不写 Agent 业务逻辑** —— 只做校验、鉴权、编排调用与响应转换；
- **错误路径不返回 SSE** —— 鉴权失败走既有 JSON 错误信封（404），
  **不**以 `text/event-stream` 的形式吐错误；
- **`Last-Event-ID` 只认整数** —— 非整数按「不带」处理，**不报错**（规格 D5）。

**4. 验收**

| # | 项 | 对应验收项 |
|---|---|---|
| 4.1 | 帧格式正确（`id:` = `seq`、`event:` = 类型、`data:` 是合法 JSON） | A7 |
| 4.2 | **断线重连不丢不重**：补发的 `seq` 严格 > `Last-Event-ID` 且无重复 | A6 |
| 4.3 | 不带 `Last-Event-ID` 时补全该 Task 的全部事件 | — |
| 4.4 | 空闲后收到 `:keepalive` 注释帧 | A8 |
| 4.5 | 跨租户 / 跨会话访问 → **404**（JSON 错误信封） | A9 |
| 4.6 | 终态事件推完后连接关闭 | — |
| 4.7 | Redis 不可用时端点仍可经 `Last-Event-ID` 补发历史事件 | A21 |
| 4.8 | 端点**不直接**写 `runtime.agent_event`（只经 Event Manager 的仓储读） | — |

**5. 阻塞关系**

阻塞于 **T02**。

---

### EA-2C0-T06：取消端点与 Worker 取消感知（PG 状态 + Redis 通知双路）

**1. 实施目标**

让用户能**真的停住**正在生成的回答。

**2. 实施内容**

| # | 内容 | 落点 |
|---|---|---|
| 2.1 | 取消端点 `POST /api/v1/sessions/{session_id}/tasks/{task_id}/cancel` → **202** + `{request_id, task_id, session_id, status}` | `backend/src/enterprise_agent/application/api/routers/v1/tasks.py` |
| 2.2 | 端点行为：可见性校验 → Task 置 `CANCEL_REQUESTED` → 发 Redis 取消通知 → 幂等返回当前状态 | 同上 |
| 2.3 | `QUEUED` 的 Task → **直接**转 `CANCELLED`（基线 §14.3「尚未执行：直接取消」） | `backend/src/enterprise_agent/runtime/task/manager.py` |
| 2.4 | Worker 取消感知：收到 Redis 通知**立即查 PG 确认** + **周期性查 PG 兜底**（建议 1 秒） | `backend/apps/agent_worker/consumer.py` |
| 2.5 | 发现 `CANCEL_REQUESTED` → 中断执行 → Run `CANCELLED` → Task `CANCELLED` → 发 `TASK_CANCELLED` 事件 | 同上 |
| 2.6 | 取消路径**不发** `MESSAGE_COMPLETED`、**不落** assistant 消息 | 同上 |

**3. 硬约束**

- **PG 状态是事实来源** —— Redis 通知只作加速，
  Worker **必须查 PG 确认**（只信 Redis 则通知一丢就永远取消不掉）；
- **202 而非 200** —— 取消是请求，实际生效由 Worker 异步完成；
- **幂等** —— 已取消再取消返回当前状态，**不报错**；
- **不撤销外部业务副作用**（基线 §14.3）—— 本切片无外部业务操作，
  但语义要落地在代码注释里，Phase 4 接 Tool 时不得推翻。

**4. 验收**

| # | 项 | 对应验收项 |
|---|---|---|
| 4.1 | 执行中取消 → Task 最终转 `CANCELLED` + 发 `TASK_CANCELLED` 事件 | A18 |
| 4.2 | 取消幂等：连调两次不报错、状态一致 | A19 |
| 4.3 | 取消后**不发** `MESSAGE_COMPLETED`、**不落** assistant 消息 | A20 |
| 4.4 | `QUEUED` 的 Task 取消 → 直接 `CANCELLED` | — |
| 4.5 | Redis 通知丢失时，周期检查仍能收敛（兜底路径有效） | — |
| 4.6 | 不可见 → 404 | A9 |

**5. 阻塞关系**

阻塞于 **T04**。

---

### EA-2C0-T07：前端改走异步端点 + SSE 客户端 + 取消按钮

**1. 实施目标**

让前端**真的**用上切片 C 的能力：提交后立即看到状态、答案到达即渲染、
可断线重连、可取消。

**2. 实施内容**

| # | 内容 | 落点 |
|---|---|---|
| 2.1 | `api/client.ts`：`RequestOptions` 新增 `signal?: AbortSignal`；透传给 `fetch` | `frontend/src/api/client.ts` |
| 2.2 | SSE 客户端：基于原生 `fetch` + `ReadableStream`，手写最小解析器（`data:` / `event:` / `id:` 行 + `\n\n` 分帧，忽略 `:` 注释帧） | `frontend/src/api/sse.ts`（新） |
| 2.3 | 消息发送路径：改调 `POST /sessions/{id}/tasks`（202）→ 立即建立 SSE 订阅 | `frontend/src/api/sessions.ts`（或新 `tasks.ts`）+ `frontend/src/views/ChatView.vue` |
| 2.4 | 事件驱动的渲染：`TASK_STARTED` → 「正在思考」；`LLM_STARTED` / `LLM_COMPLETED` → 状态文案；`MESSAGE_COMPLETED` → **用 payload 的 content 即时渲染** | `frontend/src/views/ChatView.vue` |
| 2.5 | 收到 `MESSAGE_COMPLETED` → **回源重拉消息列表**（ADR-0040 D7 的异步形态） | 同上 |
| 2.6 | 取消按钮：渲染在「生成中」态；点击 → `POST …/cancel` + `AbortController.abort()` 断本地连接 | 同上 |
| 2.7 | 断线重连：**自己实现**指数退避（1s → 2s → 4s → 上限 30s），重连时**手动带** `Last-Event-ID` | `frontend/src/api/sse.ts` |
| 2.8 | 错误展示：沿用 Phase 1.3 的可读错误文案（带 `code` 与 `request_id`） | `frontend/src/views/ChatView.vue` |

**3. 硬约束**

- **零新增依赖** —— 不引 `EventSource` polyfill、不引 SSE 库、
  不引 `axios` / `pinia`（ADR-0040 D2 / D4）；
- **不用 `EventSource`** —— 它不能带 `Authorization` 头，
  `?token=` 传令牌会让令牌进 URL → 进 access log（ADR-0042 D14）；
- **`api/client.ts` 的 base URL 与前缀约定不变**；
- **Markdown 渲染不变** —— `markdown-it` 且 `html: false`；
- **令牌仍存 `sessionStorage`**（ADR-0040 D5）。

**4. 验收**

| # | 项 | 对应验收项 |
|---|---|---|
| 4.1 | 提交后**立即**见「正在思考」，答案到达后完整显示 | A23 |
| 4.2 | 断网恢复后**不丢内容**（重连补发） | A24 |
| 4.3 | 点「停止」→ 状态变「已停止」、**无半截答案** | A25 |
| 4.4 | `package.json` **零新增依赖** | A26 |
| 4.5 | `npm test` 全绿 | — |
| 4.6 | `npm run type-check` 通过 | — |
| 4.7 | 手工：未登录访问 `/chat` 仍被重定向到 `/login`（Phase 1.3 既有验收不回归） | — |

**5. 阻塞关系**

阻塞于 **T05、T06**。

---

### EA-2C0-T08：守卫测试改写与新增断言 + 文档回填

**1. 实施目标**

把「边界约束」从「禁止接 Checkpointer」改写为「**接的方式受限**」，
并把切片的决策与进度**回填到所有该回填的地方**。

**2. 实施内容 —— 守卫测试**

| # | 内容 | 落点 |
|---|---|---|
| 2.1 | `test_组合层零Checkpointer实现导入` → 改为**允许** `langgraph_checkpoint_postgres` 在**指定路径**下 import，仍禁止其他 Checkpointer 实现 | `backend/tests/unit/test_agent_worker_contract.py` |
| 2.2 | `test_Worker包零Checkpoint引用导入` → 改为**允许** `apps/agent_worker/` import `runtime.checkpoint.coordinator`，**仍禁止** import `runtime.checkpoint.repository` | 同上 |
| 2.3 | 两条测试的**名字与 docstring 一并改写** —— 注释写明「切片 C 起放宽，理由」（ADR-0042 D13） | 同上 |
| 2.4 | **新增断言**：`scripts/sql/` 下的版本化脚本**不得出现** `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` | `backend/tests/unit/test_architecture_imports.py` |
| 2.5 | 新增断言：`harness/` 下**无** `runtime.event` 的仓储 import（Harness 不直接写事件表） | 同上 |
| 2.6 | 配置项总数断言 57 → **58** | `backend/tests/unit/test_future_resource_contracts.py` |

**3. 实施内容 —— 文档回填**

| # | 内容 | 落点 |
|---|---|---|
| 3.1 | 台账 §阶段表新增「Phase 2.0c」行；§阶段文档清单新增两份文档 | `docs/development/README.md` |
| 3.2 | 台账的切片规划表更新切片 C 的状态 | 同上 |
| 3.3 | 根 README 阶段表新增「Phase 2.0c」行（ADR-0041 D5 的连带要求） | `README.md` |
| 3.4 | `CLAUDE.md` §7.2 现状快照：配置项 57 → **58**；对外端点 7 → **9**；ORM 覆盖口径核对 | `CLAUDE.md` |
| 3.5 | `docs/database/database-design.md` §7 的「Checkpointer 测试隔离」未确认项**解除** | `docs/database/database-design.md` |
| 3.6 | ADR-0033 的复核结论**就地指针**（Ports 不需扩宽，终局） | `docs/adr/0033-runtime-ports-session-and-error-contract.md` |
| 3.7 | 切片 B 规格与票据的 **D9 就地修订指针**（Worker 引入 Redis） | `docs/development/phase-2.0b-runtime-message-and-execution.md` + 同目录票据文档 |
| 3.8 | 本规格 §18 实施记录按轮次回填 | `docs/development/phase-2.0c-streaming-and-observability.md` |

**4. 硬约束**

- **回填一律加就地指针，不静默覆盖既有 ADR 正文**（ADR-0031 的修订留痕纪律）；
- **新增的守卫断言必须真的能失败** —— 逐条做一次变异检验
  （故意写坏 → 断言失败 → 改回）。

**5. 验收**

| # | 项 |
|---|---|
| 5.1 | 两条改写后的守卫测试**能失败**（变异检验：引入越界 import → 判失败） |
| 5.2 | 新增的两条断言**能失败**（变异检验：脚本里加一个 Checkpointer 表名 → 判失败） |
| 5.3 | 文档一致性守护（ADR-0028）全绿 |
| 5.4 | 根 README 与台账的阶段表**逐字一致** |
| 5.5 | `CLAUDE.md` §7.2 的配置项数与端点数与代码一致 |

**6. 阻塞关系**

阻塞于 **T01 ~ T07 全部**。
