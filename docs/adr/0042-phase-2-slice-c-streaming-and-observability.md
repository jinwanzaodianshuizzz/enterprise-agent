# ADR-0042：Phase 2 切片 C（流式与可观测）的架构决策

- **状态**：Accepted（2026-12-07 项目负责人裁决）
- **日期**：2026-12-07
- **来源**：切片 E 收官后的 `/grill-me` 决策访谈（四轮共 33 项决策，逐项裁决）
- **关联**：[ADR-0029](0029-phase-2-slicing-and-key-choices.md) D1（切片规划与依赖序）、
  [ADR-0033](0033-runtime-ports-session-and-error-contract.md) D1 / D4（Ports 通道契约与执行权校验点落位）、
  [ADR-0034](0034-runtime-messaging-contract-and-queue-topology.md)（消息契约与队列拓扑）、
  [ADR-0036](0036-checkpoint-reference-run-decoupling.md)（引用与 Run 解耦）、
  [ADR-0040](0040-phase-1.3-minimal-chat-frontend-stack-and-state.md) D2 / D7（前端栈与「回源重拉」）、
  [ADR-0041](0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1 / D4（切片序列与 R3 适用范围）、
  [ADR-0015](0015-database-cross-cutting-conventions.md) 默认采用项 9（Checkpointer 归属）、
  [ADR-0025](0025-health-check-readiness-model.md) D4（Redis 不进 readiness）、
  [ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与就地修订纪律）、
  `CLAUDE.md` §4 红线 5（PostgreSQL 是事实来源）、§4 红线 12（LLM 不拥有检索权限）、
  §5.3（Checkpoint 职责边界）、§5.9（Runtime Ports）、§6.1（架构守卫九条）
- **正式基线位置**：`Enterprise Agent V2.0 架构与实现设计文档.md` 第十一章（SSE Event Manager）、
  §十四 14.3（任务取消）、§十七 17.3（横向扩展）、§十九 Phase 2
- **CLAUDE.md 位置**：§5.3、§5.9、§7.2（现状快照）
- **裁决人**：项目负责人

## 问题

[ADR-0029](0029-phase-2-slicing-and-key-choices.md) D1 把 Phase 2 切成五片，
依赖序 **A → B → E → C → D**。切片 C 的内容自 2026-12-05 起就是固定的四句话：

> **C 流式与可观测** = Event Manager + SSE Gateway + Checkpointer 接入 +
> 前端 SSE 流式与生成中断

切片 A / B / E 已于 2026-12-06 ~ 12-07 全部落地。切片 C 开工前的实测事实是：
**四句话里的每一项都只有协议或只有表，没有实现**。

| # | 交付物 | 开工前实测状态 |
|---|---|---|
| 1 | **Event Manager** | `runtime/ports/event_port.py` 的 `EventPort` **只有协议、零实现、零调用方**；`runtime/event/` 只有 `models.py` + `repository.py`，**无 Manager** |
| 2 | **`AgentEvent.seq` 分配改造** | `EventRepository.next_seq` 是**读-改-写**（`SELECT seq … ORDER BY seq DESC` 后 +1），docstring 自陈「并发下靠 `(task_id, seq)` 唯一约束兜底失败」 |
| 3 | **SSE Gateway** | 全仓**零** `text/event-stream` / `StreamingResponse` / `EventSource`；`application/api/routers/v1/` 下只有 `agent.py` / `auth.py` / `sessions.py` / `tasks.py` / `health.py` |
| 4 | **Checkpointer 接入** | `langgraph-checkpoint-postgres` **在 `pyproject.toml` 与 `uv.lock` 中均不存在**；`LangGraphExecutor.compile()` **不传 checkpointer**；`runtime.execution_checkpoint_ref` 是**空表**（生产无写入方） |
| 5 | **前端 SSE 流式与生成中断** | `frontend/src/` 全目录 grep `stream\|sse\|abort\|interrupt\|cancel\|EventSource\|ReadableStream` **零命中**；前端**完全没调**切片 E 刚交付的 `POST /sessions/{id}/tasks` |

于是切片 C 面对的不是「实现已定好的东西」，而是**一整片需要先定口径的空白**。
本 ADR 把访谈中裁定的 14 项架构决策固化下来；实施细节（模块落点、时序、测试策略）
落 `docs/development/phase-2.0c-streaming-and-observability.md`。

### 贯穿全片的三条张力

**张力一：流式粒度与三个已冻结协议。**
基线 §11.1 的事件类型里有 `MESSAGE_DELTA`（token 增量），
天然指向 token 级流式。但 `ChatModel` 协议**明文写着**「不加 `bind_tools` /
`stream` / `batch` / `aclose`」，`GraphRunner` 协议**明文写着**「不加 `resume` /
`interrupt` / `astream`」，`EnterpriseAgentState` 的字段集**恰为六个且被验收锁定**。
token 级流式要同时改这三个 —— 每一个都不是本切片能顺手改的。

**张力二：Redis 进不进 Worker。**
基线 §11.3 的事件链路画的是 `Worker → PG agent_event → Redis Pub/Sub → SSE Gateway`，
明确「Redis Pub/Sub 只负责通知，不负责保存事件」。
但切片 B 的裁决 **D9** 把 Redis**排除在 Worker 资源集合之外**，
且当时的理由是「Redis 的用武之地是切片 C 的事件流」——
也就是说，D9 是**为切片 C 预留**的临时排除，不是终局结论。切片 C 一开工就必须重开它。

**张力三：登记语义从「登记一条引用」变成「与 Checkpointer 实际状态对照的引用」。**
切片 B 规格 §10.3 明确留了一条**复核触发条件**：
「接 Checkpointer 后，登记语义从『登记一条引用』变成『登记一条**与 Checkpointer 实际状态对照**
的引用』，届时复核该对照是否要求 Ports 携带 Checkpointer 侧标识；
**若结论为『不需要』，即为终局**。」
这条复核**必须在切片 C 收口**，不能顺延。

## 决策

### D1 —— 流式粒度取**事件级**，不做 token 级

**裁决** —— 本切片的流式是**节点/阶段级**的事件流：
Worker 在生命周期节点发 `TASK_STARTED` / `TASK_COMPLETED` / `TASK_FAILED` /
`TASK_CANCELLED` / `MESSAGE_COMPLETED` / `ERROR`，
Harness 的图节点发 `LLM_STARTED` / `LLM_COMPLETED`。
**最终答案一次性送达**（`MESSAGE_COMPLETED` 的 payload 带完整文本）。
**不产生 `MESSAGE_DELTA`** —— 该类型在 `AgentEventType` 枚举与 DDL CHECK 中**保留**，
但本切片**无产生者**。

**理由** ——

1. 基线 Phase 2 的验收口径是「聊天前端可观察到 SSE 流式输出与生成中断」，
   **未要求 token 级**；
2. token 级要改 `ChatModel`（加 `stream`）、`GraphRunner`（加 `astream`）、
   LLM 适配器（走上游 SSE）、`generate` 节点（改消费方式）——
   **四处**都要动，且每一处都明文写过「不加」；
3. 当前图是**固定三节点线性图**（`load_context → generate → format_answer`），
   节点内部的 LLM 边界只有两处（`LLM_STARTED` / `LLM_COMPLETED`），
   事件级流式已能给出「模型在思考 → 模型答完了 → 消息可读了」的完整可感知节奏。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| token 级流式（`MESSAGE_DELTA` 逐 token） | 见上述②③；且失败模式（上游 SSE 断流、半截 token、usage 统计在流式下的归属）与切片的定位不匹配 |
| 只做 SSE 通道、不做实时事件 | 等于放弃「流式」二字 —— 事件照发但前端只在终态拿到答案，SSE 退化为纯补发通道；基线验收「可观察到 SSE 流式输出」不成立 |
| 给 `EnterpriseAgentState` 加字段承载进度 | State 字段集恰为 6 个是被验收锁定的（A5）；加字段会把「图状态」与「观测事件」混为一谈 |

### D2 —— 前端改走异步 Task 端点

**裁决** —— 前端的消息发送路径从**同步** `POST /sessions/{id}/messages`
改为**异步** `POST /sessions/{id}/tasks`（切片 E 交付，202 + `{task_id}`），
随后由前端自行建立 SSE 订阅。

**理由** ——

1. 同步端点在**一次请求内跑完 Agent**，消息返回时答案已在手上 ——
   **SSE 没有任何可流的内容**；不改前端，切片 C 的核心交付物（流式）**没有消费方**；
2. 切片 E 遗留 R5 已明写「新端点在切片 E 阶段没有前端调用方，**前端改接属切片 C**」；
3. 同步端点**继续保留**（ADR-0041 D4 已裁定其 assistant 消息 `task_id` / `run_id`
   恒为 `NULL` 是**永不适用**的形态），本裁决**不改**它。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| 保留同步端点为主，另加 SSE 作旁路 | 前端主流程仍是「一次请求等到答案」，SSE 退化为装饰；两套并存且用户看不到流 |
| 同步端点也改成 `text/event-stream` 直接返回 | 与基线 §11.3 的「`Last-Event-ID` → 从 PG 补发」断线重连设计对不上 —— 没有可寻址的 `id:` 就没有补发锚点 |

### D3 —— SSE 订阅粒度取**任务级**，`id:` 承载 `seq`

**裁决** ——

- 订阅端点：`GET /sessions/{session_id}/tasks/{task_id}/events`；
- SSE 帧的 `id:` 字段 = 该事件的 `seq`（**Task 内序号**）；
- `event:` 字段 = `event_type`；
- `data:` 字段 = JSON `{task_id, run_id, seq, event_type, payload, created_at}`；
- 重连时浏览器自动携带的 `Last-Event-ID` 即上次的 `seq`，
  Gateway 据此**按 `seq > N` 从 PG 补发**。

**理由** ——

1. `runtime.agent_event` 的唯一约束是 **`UNIQUE(task_id, seq)`** —— `seq` 的语义域是
   **Task 内单调**，不是会话内全局。任务级订阅与这个粒度**逐字对齐**，
   补发逻辑就是一条 `WHERE task_id = ? AND seq > ? ORDER BY seq`；
2. 会话级订阅需要跨 Task 的全局顺序 —— 要么改 DDL 加全局单调列，
   要么把游标做成 `(created_at, task_id, seq)` 复合键，
   后者的 `Last-Event-ID` 语义脆弱且无法用一个整数表达；
3. `id: = seq` 让「`Last-Event-ID` → 按 seq 补发」这条链**天然成立**，
   无需任何映射表。

**连带** —— 会话内多个排队 Task 的**执行顺序不确定**（切片 E 遗留 R3）
由前端**按 Task 分组渲染**解决，**不改数据库、不改事件语义**。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| 会话级订阅 + V0004 加全局 `seq` 列 | 动 DDL + ORM + 唯一约束口径；且 `(task_id, seq)` 唯一约束是否保留要一并裁决，收益（跨 Task 全局序）远小于代价 |
| `id:` 用事件 uuid | `Last-Event-ID` 拿到 uuid 后**无法定位补发位置**（PG 里按 seq 查） |

### D4 —— 事件由**图节点**经 `EventPort` 产生；生命周期事件由 Worker 产生

**裁决** ——

| 环节 | 归属 | 产出者 |
|---|---|---|
| **Event Projector（标准化）** | **Harness** | 图节点构造期注入 `EventPort`，节点执行时调 `publish(...)` |
| **`LLM_STARTED` / `LLM_COMPLETED`** | Harness | `generate` 节点 |
| **`TASK_STARTED` / `MESSAGE_COMPLETED` / `TASK_COMPLETED` / `TASK_FAILED` / `TASK_CANCELLED` / `ERROR`** | Runtime 编排层 | Worker（`apps/agent_worker/`） |
| **持久化 / `seq` 分配 / Redis 通知** | **Runtime** | Event Manager（EventPort 的实现方） |

`task_id` / `run_id` 从 `ExecutionContext` 取 —— 节点已能通过
`langgraph.runtime.get_runtime()` 读到 `context`（`harness/graph/nodes.py` 既有能力）。

**理由** ——

1. `LLM_STARTED` / `LLM_COMPLETED` 的发生时刻**只有节点知道**
   （`ChatModel.generate` 的调用点在 `generate` 节点内）；
2. 节点靠**构造期注入依赖**是既有模式（`chat_model` / `model_name` /
   `timeout_seconds` 都这么注入），加一个 `EventPort` 不违背节点纪律
   （节点纪律约束的是「不读环境变量 / 不读数据库 / 不读 Redis / 不原地改 state」，
   而 `EventPort` 是**注入进来的窄接口**）；
3. 这正是 `agent-runtime-development` SKILL §7 定的归属：
   「Harness 经 Event Projector 标准化 → 经 Runtime Event Publisher Port 发布 →
   Runtime Event Manager 负责持久化 / `seq` 分配 / Redis 通知。
   **Harness 不直接写 `runtime.agent_event` 表。**」

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| Worker 侧包装发全部事件 | `LLM_*` 只有 Harness 知道 —— 要么 Worker 猜（不可接受），要么让 Harness 回调 Worker（把 Harness 依赖倒置到 Worker，违反 Ports 纪律） |
| Engine 层（`AgentEngine.execute`）发全部事件 | 拿不到节点内部的 LLM 边界；除非节点把信息回写 State，而 State 字段集被锁定 |

### D5 —— `EventPort` 的实现落 **Runtime 层**，每次 `publish` 自开短事务

**裁决** —— Event Manager 实现类落 `runtime/event/manager.py`，
构造期注入 `session_factory`；`publish()` **内部自开一个短事务**写库、
**提交后再**发 Redis 通知。

**理由** ——

1. 与 D6 的「每条事件独立事务」天然契合；
2. `session_factory` 已是 `apps/assembly.py` 的既有依赖，**零新装配概念**；
3. 「装配期不建连接」是本仓库既有纪律（`OpenAICompatibleChatModel` 惰性建
   `httpx.AsyncClient`；`RedisResource` 惰性建池）—— 图节点持有的是长生命周期对象，
   每次 `publish` 自开短事务，不在装配期持有连接。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| `EventManager` 由 Worker **每任务**构造 | 图节点要拿到 per-task 实例 → 图必须**每任务重新编译**，与「编译产物跨请求复用」的前提冲突 |
| 节点持有 `ExecutionContext` 里的数据库 Session | 正面撞 `CLAUDE.md` §5.9「不传递 ORM 对象、数据库 Session」 |

### D6 —— 事件落库**每条独立事务**；`seq` 沿用读-改-写 + 唯一约束兜底

**裁决** ——

1. **每条事件独立事务** —— `publish()` 自开自提，**不与任何业务写入同事务**；
2. **先提交 PG、后发 Redis 通知** —— 顺序不可颠倒
   （否则 Gateway 收到通知去查 PG 会查不到该事件）；
3. **`seq` 沿用读-改-写**（读 `max(seq)+1`），
   撞 `(task_id, seq)` 唯一约束则**重试**。

**理由** ——

1. 事件是**观测流水**不是业务事实 —— 落库失败不应回滚执行，也不应拖慢执行；
2. 执行是分钟级的长耗时过程，**不可能与终态同事务**；
3. `seq` 分配的并发压力在「同一 Session 同一时刻只有一个活动 Run、
   一个 Run 只有一个 Worker 持有租约」的既有约束下**实际为零**；
   唯一约束本身就是幂等保证；
4. 行锁方案（`SELECT … FOR UPDATE` 锁 task 行）会与 Worker 现有的
   **Task 行条件 UPDATE 抢 `RUNNING`** 形成锁竞争，且有死锁风险；
5. PostgreSQL sequence 方案会让同一 Task 的 `seq` **出现空洞**
   （全局序列被别的 Task 抢号），让「按 `seq > N` 补发」多一层解释成本。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| 事件与 Run / Task 状态变更同事务 | 执行长耗时，物理上不可行；且事件是观测数据，不该有回滚业务语义的能力 |
| PostgreSQL sequence 分配 `seq` | 引入空洞；且 `seq` 的语义域是 Task 内（`UNIQUE(task_id, seq)`），全局序列与之不同构 |
| `FOR UPDATE` 锁 task 行 | 与 Worker 的 Task 行条件 UPDATE 争锁，死锁风险 |
| 批量攒一批再落 | 引入缓冲与延迟，事件实时性下降；本切片的事件量是每 Task 数十条量级 |

### D7 —— Worker 引入 Redis 做 Pub/Sub；**按 Task 一个 channel**（推翻切片 B 的 D9）

**裁决** ——

- Worker 进程的资源集合**新增 `RedisResource`**；
- channel 命名规则：`ea:events:task:{task_id}`，
  **写死为代码常量，不进配置项**；
- 通知消息体：`{"task_id": ..., "seq": N}`（`N` = 通知时的最新 `seq`）；
- Gateway 收到通知后按 `seq > N` 从 PG 拉取实际事件。

**理由** ——

1. 这是基线 §11.3 明确画的链路
   （`Worker → PG → Redis Pub/Sub → SSE Gateway → Browser`），
   本切片是它**第一次被实现**的机会；
2. **推翻切片 B 的 D9 是必须的** —— D9 当时的理由原文是
   「Redis 的用武之地是切片 C 的事件流」，即 D9 **是为本切片预留的临时排除**；
3. **按 Task 一个 channel** 与 D3 的任务级订阅对齐 ——
   Gateway 每个连接独立订阅自己的 task，**无过滤、无广播**；
4. Redis Pub/Sub 的模型本就是「通道即订阅者」，按 Task 切分是它的原生用法。

**channel 命名不进配置的理由** —— channel 名由 `task_id` 派生，
是**内部协议**不是部署参数；进配置会允许运维改出一个与 Gateway 不一致的规则
（两处读同一配置项也可能不一致）。
**协议归代码，配置归部署** —— 与 ADR-0029 D2「消息契约用 pydantic 模型定义」的取向一致。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| 全局一个 channel，消息体带 `task_id`，Gateway 侧过滤 | 每条消息广播给所有 API 实例的所有连接；多 Task 并行时连接数线性放大 |
| 按 Session 一个 channel | 与 D3 的任务级订阅粒度不一致，Gateway 侧仍需按 task 过滤 |
| channel 前缀进配置项 | 见上述「协议归代码」 |
| Worker → RabbitMQ 事件队列 → API 订阅 | 让 API 变成 MQ 消费者，破坏「API 不依赖 MQ」的解耦（切片 E 刻意设计），且忘配 MQ 时整条 SSE 不可用 |

### D8 —— Redis 对 Worker 仍是**可选依赖**

**裁决** —— 未配置 `EA_REDIS_URL` 时，Worker 的 `RedisResource` 保持
「未启用」状态（不建客户端、不报错、不阻断启动）；
**事件仍落 PG**（事实来源不受影响），SSE 仍能通过 `Last-Event-ID` 从 PG 补发拿到全部事件，
**只是失去实时性**。

**理由** ——

1. 与 ADR-0025 D4（Redis 不进 readiness、绝不影响 liveness）一致；
2. Redis 在本链路的定位是**通知加速器**，不是事实来源 ——
   这个定位一旦模糊就会污染全局（基线 §11.3 原文：
   「Redis Pub/Sub **只负责通知，不负责保存事件**」）；
3. 降级路径**本就存在** —— 基线 §11.3 明写
   「Redis 丢失通知时，SSE 仍可从 PG 补发」。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| Worker 启动时 Redis 缺失即拒绝启动（比肩 RabbitMQ 的 `ensure_rabbitmq_configured`） | RabbitMQ 缺失会让 Worker「起来也不干活」，硬失败合理；Redis 缺失只损失实时性，不损失正确性 —— 硬失败是把「可选的加速器」当成「必需件」 |
| 引入 Redis 缺失时的 PG 轮询兜底 | 引入第三种机制（轮询）来伺候一个可选依赖；本切片的降级语义定为「失去实时性但不失正确性」，轮询可留待实测有需求时再议 |

### D9 —— SSE Gateway 挂在**现有 API 进程**，不新增进程角色

**裁决** —— SSE 端点由 API 进程承载（基线 §2.3「SSE Gateway 属 Application Layer」）；
不新增 `apps/` 下的第六个进程目录。

**理由** ——

1. 基线 §2.3 把 SSE Gateway 与 API Gateway、Authentication 同列在
   Application Layer —— 同层同进程是自然归属；
2. API 进程**已持有 Redis 客户端**（`build_api_resources` = 数据库 + Redis，
   `get_redis_client` DI 已存在），SSE 端点零新增装配概念；
3. 基线 §17.3 把「FastAPI 多实例」与「SSE Gateway 多实例」**并列**为横向扩展手段 ——
   SSE 端点挂在 API 进程上，API 多实例时 SSE 随之扩展，**不需要额外的扩缩容机制**；
4. `apps/` 现有四个目录已明确「其余 Worker 进程入口属 Phase 2」，
   新增第六个进程要牵动部署配置与资源角色两套配置 —— 当前规模下不划算。

**实现细节（属规格）** —— SSE 端点必须是**异步端点**，
事件推送在事件循环内完成，不占用线程池；生产部署需关闭反向代理的响应缓冲
（`X-Accel-Buffering: no`）。

### D10 —— 生成中断：**取消整个 Task**；PG 状态为准，Redis 通知加速

**裁决** ——

1. **语义** —— 用户请求中断 = **取消整个 Task**：
   Task 转 `CANCEL_REQUESTED` → 当前 Run 随之 `CANCELLED` → Task 转 `CANCELLED`。
   **正在执行的外部业务副作用不撤销**（基线 §14.3 原文：
   「取消操作不等于外部业务副作用已经撤销」）；
2. **传播** —— API 端点把 Task 置为 `CANCEL_REQUESTED`（**落 PG**），
   并**经 Redis 发取消通知**；Worker **双路**感知：
   收到 Redis 通知**立即查 PG 确认**，且**周期性查 PG** 作为兜底
   （Redis 通知可能丢）；
3. **端点** —— `POST /sessions/{session_id}/tasks/{task_id}/cancel`，
   返回 **202** + `{request_id, task_id, status}`；
4. **幂等** —— 已取消再取消返回当前状态，**不报错**。

**理由** ——

1. Task 状态机**已支持** `CANCEL_REQUESTED → CANCELLED`
   （`runtime/task/status_machine.py`），本裁决与既有迁移一致；
2. 「只取消当前 Run、Task 回 `QUEUED` 等重试」与用户点「停止」的意图冲突；
3. 「取消记成 `FAILED`」混淆了「失败」与「主动停止」两种语义，污染失败统计；
4. **PG 状态是事实来源**（`CLAUDE.md` §4 红线 5）——
   只用 Redis 通知则通知一丢就永远取消不掉，**不可接受**；
5. 202 而非 200 —— 取消是**请求**，实际生效由 Worker 异步完成。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| 只用 PG 状态、Worker 轮询检查 | 单独用会让取消延迟等于轮询间隔；作为 (a) 的兜底已被包含，但不应是唯一手段 |
| 只用 Redis 通知、不查 PG | Redis 通知可能丢，丢了就永远取消不掉 |
| `DELETE /sessions/{id}/tasks/{task_id}` | HTTP 语义上「取消」≠「删除」；DELETE 意味着资源不存在了，易误解 |
| 中断 = 取消当前 Run 且 Task 回 `QUEUED` | 与用户意图冲突 |
| 中断 = 取消当前 Run 且 Task 转 `FAILED` | 污染失败统计 |

### D11 —— Checkpointer：`AsyncPostgresSaver`，**只写不 Resume**

**裁决** ——

1. 引入独立包 **`langgraph-checkpoint-postgres`**（3.2.1），
   用其**异步**实现 `AsyncPostgresSaver`；
2. `LangGraphExecutor` 编译时**传 checkpointer**，
   `thread_id` 取 **`agent_session.thread_id`**；
3. **本切片不做 Resume** —— 「Worker 重启后恢复任务」属**切片 D**；
4. `checkpointer` **独立 Schema**，由**上游 `.setup()` 自行建表**；
   本仓库的版本化 SQL 脚本**只建空 Schema**（`CREATE SCHEMA IF NOT EXISTS checkpointer`），
   **不建任何 Checkpointer 内部表**。

**理由** ——

1. **异步** —— Worker 全异步；同步 `PostgresSaver` 会把阻塞 IO 带进事件循环；
2. **上游自带池** —— ADR-0029 D3 已裁决「Checkpointer **接受上游自带池**」，
   用 `from_conn_string`（自带 `psycopg-pool`）正是该裁决的落地形态；
3. **上游的硬约束** —— `autocommit=True` + `row_factory=dict_row`，
   否则 `.setup()` 无法正确提交建表、且行访问会抛 `TypeError`；这是**配置层面**的一次性设置；
4. **只写不 Resume** —— 当前图是固定三节点线性图、无工具、无循环，
   checkpoint 的唯一价值是「可恢复」，而恢复的另一半（Worker 重启后重新领取）
   属切片 D；本切片落地 ADR-0029 要求的「接入」，并把
   `runtime.execution_checkpoint_ref` 从**空表**填上真实数据；
5. **`thread_id` 用 `agent_session.thread_id`** —— 该列已存在且
   `UNIQUE NOT NULL`（ADR-0015 默认采用项 4 已定「thread_id 是 Session 级属性，
   与 session_id 一一对应」），`CheckpointCoordinator._assert_thread_matches`
   的既有校验**直接生效**。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| 同步 `PostgresSaver` | 阻塞 IO 进入事件循环；或需 `run_in_executor` 多引一层线程池与上下文管理 |
| `thread_id` 用 `session_id` | 与既有 `thread_id` 列与 ADR-0015 决策冲突，且 `CheckpointCoordinator` 校验逻辑要改 |
| `thread_id` 用 `task_id` | 会破坏会话级上下文延续（基线 §9.1「一段持续对话对应一个 thread_id」） |
| 复用 `runtime` Schema 放 Checkpointer 表 | 与 ADR-0015 默认采用项 9 已裁决的「独立 Schema」冲突；且污染 `runtime`（该 Schema 下 13 张表全由本仓库 ORM 管） |
| 不显式 `.setup()`、靠首次使用惰性建表 | 上游文档明写「首次使用必须调 `.setup()`」 |
| 本切片一并实现 Resume | 与切片 D 的恢复扫描职责重叠；`GraphRunner` 协议明文「不加 `resume`」 |

### D12 —— `checkpoint_id` 经 `aget_tuple` 读回；**Ports 不需扩宽**（切片 B §10.3 的复核结论）

**裁决** ——

1. **`checkpoint_id` 的取法** —— 执行结束后用
   `await checkpointer.aget_tuple(config)` 读回最新 checkpoint，
   取其 `.config["configurable"]["checkpoint_id"]`，
   再经 `CheckpointCoordinator.register_reference(...)` 登记。
   **登记的是「与 Checkpointer 实际状态对照过」的引用**；
2. **复核结论：不需要 Ports 携带 Checkpointer 侧标识** ——
   `CheckpointRefPort` / `EventPort` 的签名**不变宽**，
   `CheckpointCoordinator` **不感知 Checkpointer**，
   校验点仍落在 Runtime 侧编排层（ADR-0033 D4）；
   **此结论为终局**（切片 B §10.3 的复核触发条件至此收口）。

**理由** ——

1. `ainvoke` 的返回值**只有 state，不含 checkpoint id**
   （实测：`{"x": 2}`，无 config）；
   而 `aget_tuple` 返回的 `CheckpointTuple` 的 `.config` 正是
   `RunnableConfig`，其中 `configurable.checkpoint_id` 即最新 checkpoint id ——
   这条路径**天然满足**基线 §5.3「恢复时**以 Checkpointer 中实际可用的状态为准**」；
2. 引用登记的调用方是 **Worker（Runtime 编排层）** ——
   它自己就能拿到 Checkpointer 侧的 id，**不需要**经 Ports 传递；
3. `CheckpointCoordinator` 保持「租户由数据反查、不感知执行权、不感知 Checkpointer」的纯粹性
   —— 与它现有设计同源；
4. 这与 ADR-0033 D1「Ports 签名不变宽」**完全一致**，不需要推翻任何既有裁决。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| 改用 `astream` 执行、从 yield 的 config 取 id | 要给 `GraphRunner` 加 `astream`（协议明文「不加」），且 `stream_mode` 下 config 的确切形状需实测 —— 改动面大且不确定 |
| 从执行 state 里读 checkpoint id | 物理上不存在该字段；加字段撞 State 六字段锁定 |
| 扩 `CheckpointRefPort` 签名传 Checkpointer 侧标识 | 违反 ADR-0033 D1；且 Worker 本就能直连 Checkpointer，扩签名是纯负担 |
| 本切片不登记引用（留到切片 D） | `runtime.execution_checkpoint_ref` 会继续是空表，ADR-0029 要求的「接入」落空 |

### D13 —— 守卫测试**精确放宽**，而非删除

**裁决** —— `tests/unit/test_agent_worker_contract.py` 的两条测试改写为：

| 现状 | 改写后 |
|---|---|
| `test_组合层零Checkpointer实现导入`：禁 `langgraph.checkpoint*` / `langgraph_checkpoint_postgres*` / `checkpointer*` 全部 import | **允许** `langgraph_checkpoint_postgres` 在**指定路径**下 import；仍禁止组合层直接 import 其他 Checkpointer 实现 |
| `test_Worker包零Checkpoint引用导入`：禁 `apps/agent_worker/` 下任何含 `checkpoint` 的 import | **允许** `apps/agent_worker/` import `runtime.checkpoint.coordinator`；**仍禁止** import `runtime.checkpoint.repository` |

**理由** ——

1. 守卫测试的价值是「**约束边界**」，不是「禁止某功能」——
   切片 C 就是要接 Checkpointer，约束应从「禁止接」改为「**接的方式受限**」
   （Worker 用协调器、不直接用仓储与 SDK）；
2. 删除测试（备选）会失去约束，后续容易乱引；
3. 保留原样 + `xfail`（备选）会让测试长期带「预期失败」的噪声。

**新增守护** —— 架构守卫**新增一条**断言：
`scripts/sql/` 下的版本化脚本**不得出现** Checkpointer 的内部表名
（`checkpoints` / `checkpoint_blobs` / `checkpoint_writes`）——
把 ADR-0015 默认采用项 9 的红线**变成可执行断言**，而不是文档里的一句话。

### D14 —— 前端 SSE 客户端用 `fetch` + `ReadableStream` **手写解析**，零新依赖

**裁决** —— 前端新增一个最小 SSE 解析模块（解析 `data:` / `event:` / `id:` 行与
`\n\n` 分帧），基于**原生 `fetch` + `ReadableStream`**；
**不引入** `EventSource`、**不引入** SSE 第三方库。

**理由** ——

1. **原生 `EventSource` 不能带 `Authorization` 头** ——
   而前端令牌存在 `sessionStorage`（ADR-0040 D5），
   唯一可用的替代 `?token=` query 传参会让**令牌进 URL → 进 Nginx access log**，
   是实质安全缺陷，**排除**；
2. `api/client.ts` 本就是**原生 `fetch` 封装**（ADR-0040 D2 已定「不引入 axios」），
   加一个 SSE 解析模块不违反该裁决，且风格一致；
3. SSE 格式简单且稳定，手写可控且**零新依赖** ——
   引入 `eventsource-parser` 之类的库，收益（省几十行）小于依赖成本；
4. `fetch` 还能顺带拿到 `AbortController` —— 中断按钮需要的正是它
   （当前 `api/client.ts` 的 `RequestOptions` **没有** `signal`）。

## 影响

- **切片序列不变** —— 仍是 A → B → E → C → D；本 ADR **不改**
  [ADR-0029](0029-phase-2-slicing-and-key-choices.md) D1 的切片表与内容清单。
- **推翻切片 B 的 D9** —— 「Worker 资源集合不含 Redis」失效。
  按 ADR-0031 的**就地修订指针**纪律，在切片 B 规格与票据文档的 D9 处
  加修订指针指向本 ADR，**不静默覆盖既有正文**。
- **新增生产依赖** —— `langgraph-checkpoint-postgres`（3.2.1），
  连带引入 `psycopg-pool` 与 `orjson`；
  需在 SDK 归属表登记（架构守卫规则五随即对其做越界判定）。
- **新增配置项** —— `EA_SSE_KEEPALIVE_SECONDS`（SSE 保活间隔，默认 15 秒）。
  Redis 的 `EA_REDIS_URL` 等**既有配置项复用**，不新增。
- **新增数据库对象** —— **仅一个空 Schema** `checkpointer`
  （由版本化 SQL 脚本建）；Checkpointer 的三张内部表**由上游 `.setup()` 建**，
  本仓库 DDL **不碰**。
- **新增对外端点** —— 2 个（`GET …/events` 与 `POST …/cancel`），
  对外端点总数 7 → **9**。
- **前端有实质改动** —— 消息发送路径从同步改异步 + 新增 SSE 客户端 + 取消按钮 +
  `api/client.ts` 增 `signal` 支持。
- **守卫测试有实质改动** —— 2 条改写 + 1 条新增断言（见 D13）。
- **Phase 3 的输入被限定** —— D1 定的「事件级而非 token 级」意味着
  **token 级流式不在 Phase 3 的默认范围内**；若 Phase 3 要做，
  需重新打开 `ChatModel` / `GraphRunner` 两个协议 —— 这条影响要写进 Phase 3 的规划输入。

## 修订

- **2026-12-07** —— 初版裁决通过（§D1 ~ §D14）。
