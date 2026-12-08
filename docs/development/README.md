# 开发阶段索引与实施进度台账

本目录存放**阶段规格、票据拆分与验收审计**文档。

> **本文档的定位（见 [ADR-0027](../adr/0027-phase-numbering-mapping-and-phase1-acceptance-trim.md) D1）**：
> 本文档是**唯一的实施进度台账**，维护「基线 Phase ↔ 实施子阶段」的映射关系。
> - **基线 Phase 1 ~ 7** 是**架构级里程碑**，定义在
>   [`Enterprise Agent V2.0 架构与实现设计文档.md`](../../Enterprise%20Agent%20V2.0%20架构与实现设计文档.md)
>   §十九，**不随实施进度增删**；
> - **实施子阶段**（Phase 0.2A、Phase 1.0 等）是某一基线 Phase 的**切片**，
>   只有「实现」或「前移」两种关系；
> - **进度的唯一事实来源**是各阶段文档 / ADR 的**状态字段**与 Git 记录；
>   本文档与根目录 `README.md` 的阶段表**从这些来源派生**，不独立演化。

---

## 一、基线 Phase ↔ 实施子阶段映射

| 基线 Phase | 实施子阶段 | 关系 | 状态 |
|---|---|---|---|
| — （工程前置） | Phase 0.2A | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.2B | 工程前置 | ✅ 已完成（07A 分析文档状态为「待人工确认」，结论已由后续 ADR 落地） |
| — （工程前置） | Phase 0.3 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.4A / 0.4B | 工程前置 | ✅ 已完成（0.4A 已定案并由 0.4B 实施） |
| — （工程前置） | Phase 0.5A / 0.5B | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.5C-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.5D-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.5E-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.5F-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.6-01 | 工程前置 | ✅ 已完成 |
| — （工程前置） | Phase 0.7-01 | 工程前置 | ✅ 已完成 |
| **Phase 1** 工程基础与核心 Agent | **Phase 1.0** | 实现（Agent 核心执行运行时） | ✅ 已落地 |
| **Phase 1** | **Phase 1.1** | 实现（IAM 登录与令牌） | ✅ 已落地（2026-12-06） |
| **Phase 1** | **Phase 1.2** | 实现（Session 最小持久化） | ✅ 已落地（2026-12-06） |
| **Phase 1** | **Phase 1.3** | 实现（最小聊天前端 6 项） | ✅ 已落地（2026-12-06） |
| **Phase 2** Runtime 与异步执行 | **Phase 2.0 前置**（三项待决项收口） | 实现 | ✅ 已落地（2026-12-06） |
| **Phase 2** Runtime 与异步执行 | **Phase 2.0a**（切片 A · 编排内核） | 实现 | ✅ 已落地（2026-12-06） |
| **Phase 2** | **Phase 2.0b**（切片 B · 消息与执行） | 实现 | ✅ 已落地（第 1 ~ 6 轮，T01 ~ T11 **全部**实施完毕，2026-12-06 ~ 12-07） |
| **Phase 2** | **Phase 2.0e**（切片 E · 接入层与配置发布） | 实现 | ✅ 已落地（第 1 轮，票据 `EA-2E0-T01 ~ T07` **全部**实施完毕，2026-12-07；规格见 [`phase-2.0e-access-and-config-publication.md`](./phase-2.0e-access-and-config-publication.md)） |
| **Phase 2** | **Phase 2.0c**（切片 C · 流式与可观测） | 实现 | ✅ 已落地（2026-12-07；票据 `EA-2C0-T01 ~ T08` **全部**实施完毕；规格见 [`phase-2.0c-streaming-and-observability.md`](./phase-2.0c-streaming-and-observability.md)；架构裁决见 [ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md) D1 ~ D14） |
| **Phase 2** | **Phase 2.0d**（切片 D · 故障恢复） | 实现 | ✅ 已落地（2026-12-08；票据 `EA-2D0-T01` ~ `T10` **全部**实施完毕；规格见 [`phase-2.0d-fault-recovery.md`](./phase-2.0d-fault-recovery.md)；ADR-0044 / ADR-0045） |
| **Phase 3** Agent Harness 完善 | — | 未启动 | ⬜ 待实施 |
| **Phase 4** 企业 Tool 系统 | — | 未启动 | ⬜ 待实施 |
| **Phase 5** 企业知识库与 RAG | — | 未启动 | ⬜ 待实施 |
| **Phase 6** 管理端与配置中心 | — | 未启动 | ⬜ 待实施 |
| **Phase 7** 生产化和性能优化 | — | 未启动 | ⬜ 待实施 |

**当前基线 Phase 1 完成度**：4 个子阶段**全部已落地**（1.0 / 1.1 / 1.2 / 1.3）。
基线 Phase 1 验收里的「SSE 流式输出」与「生成中断」两项**后置 Phase 2 切片 C** ——
落地它们才算基线 Phase 1 完整闭环。
**基线 Phase 1 完成 = 1.1 + 1.2 + 1.3 全部落地，且 Phase 2 落地后前端补齐
SSE 流式与生成中断两项**（ADR-0027 D2）。

### Phase 2 切片规划（2026-12-05 确认 · **2026-12-07 增至五个**）

基线 Phase 2 含 14 项开发内容，一次做完周期长、中途难纠偏，
且 RabbitMQ / Checkpointer / SSE 三块新技术的风险会叠加。
故切成**可独立验收的切片**（依赖有序）——
初版切为**四个**（2026-12-05）；
**2026-12-07 由 [ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1
增为五个**，新增「E 接入层与配置发布」并**置于 C 之前**，
依赖序 **A → B → E → C → D**：

| 切片 | 内容 | 外部依赖 | 对应基线验收 |
|---|---|---|---|
| **A 编排内核** | `runtime/ports/` 协议 + Session/Task/Run Manager + `session_lock` ORM 与 Repository + Checkpoint Coordinator + `apps/` 装配骨架 | **无**（纯 PostgreSQL） | Session、Task、Run 状态正确；重复消息不重复创建 Run；同一 Session 不并行活动 Run |
| **B 消息与执行** | RabbitMQ 客户端 + Outbox Publisher + Agent Worker 消费 + Lease / Heartbeat / Fencing Token | RabbitMQ | — |
| **E 接入层与配置发布** | Task 创建端点 + 幂等键读取点 + 默认配置快照发布路径 + Worker 回写 assistant 消息 + R3 生效 | RabbitMQ | 用户提交 → Task 落库 → Outbox → MQ → Worker 执行 → assistant 消息带 `task_id` |
| **C 流式与可观测** | Event Manager + SSE Gateway + Checkpointer 接入 + 前端 SSE 流式与生成中断 | RabbitMQ + Redis + Checkpointer | SSE 支持断线重连 |
| **D 故障恢复** | Scheduler + Maintenance Worker + 故障恢复扫描 | RabbitMQ | Worker 重启后可以恢复任务 |

**切片 A 已落地（2026-12-06）** —— 票据 `EA-2A0-T01 ~ T09` 全部实施完毕：
Runtime Ports 协议与 DTO、Runtime 领域异常、Task / Run 状态机、
`runtime.session_lock` ORM 与仓储、`RuntimeExecutionContext`、
Session / Task / Run 三个 Manager、Checkpoint Coordinator，
以及 `apps/assembly.py` 的**四组件**装配。架构裁决见
[ADR-0032](../adr/0032-runtime-orchestration-state-and-concurrency-contract.md)、
[ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)（Ports 通道的会话与失败契约），
实施契约见
[`phase-2.0a-runtime-orchestration.md`](./phase-2.0a-runtime-orchestration.md)
与同目录票据。

**切片 A 是唯一无外部依赖的切片**，且 `runtime/` 已有 **28 个**数据层原子原语
（口径：**28 个 Repository 自有 public async 方法** + 模块级序列取值函数
`next_fencing_token` 1 个 = **29 个原子原语**，见规格 §2.4）
（`claim_queued` / `heartbeat` / `renew` / `release` / `next_seq` /
`mark_published` 等）可直接复用 —— 是**在其上建编排层**，不是从零写数据访问。

> **勘误（2026-12-05）**：此处原写「**17 个**」，与代码对不上 ——
> 实测 8 个 Repository 的**自有 public async 方法共 28 个**（另有基类继承的
> `find_by_id` / `get_by_id` 各 8 个、模块级 `next_fencing_token` 1 个）。
> 逐条清单见
> [`phase-2.0a-runtime-orchestration.md`](./phase-2.0a-runtime-orchestration.md) §2.4；
> 同源勘误见
> [ADR-0029](../adr/0029-phase-2-slicing-and-key-choices.md) 的修订块。
> 切片划分结论**不受影响**。

**切片 A 的连带事项**：「重复消息不重复创建 Run」需要幂等键设计
（基线 §6.2 要求 `(task_id, attempt)` 唯一 + Outbox 事件唯一 ID），
而现有 `outbox_event` 只有主键保证、无业务幂等约束 ——
该能力在切片 B 才真正用到，但**接口要在切片 A 留好**。

**切片 A 补充修订（2026-12-06 · 登记幂等）** —— Checkpoint 引用的登记语义
从「撞唯一约束 → 领域异常」改为**幂等**（重复登记返回既有行），裁决见
[ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md) 的
「修订」段（D3 修订）：幂等键就是表上那条唯一约束、**不新增列**；
SAVEPOINT 内插入是**正确性前提**（PostgreSQL 撞唯一约束会把整个事务置为
failed）。证据：两轮 code-review（Standards + Spec 双轴）+ 三处**变异检验**
（去掉 SAVEPOINT / 读回路径改直接抛 / 去掉跨 Run 冲突判定 —— 各自都会让
对应用例失败）。验收记录见提交 `1304e13`。

> **挂账（已收口 · 2026-12-06）** —— 「**跨 Run** 复用同一个 checkpoint id」
> （崩溃恢复后走新 Run、却去登记旧 Run 留下的 checkpoint id）原按**冲突**
> 处理（抛 `DUPLICATE_REFERENCE`），是否改为「引用与 Run 解绑」曾被挂账为
> 独立裁决。**该挂账已由 [ADR-0036](../adr/0036-checkpoint-reference-run-decoupling.md)
> 收口并实施**：引用行去 `run_id`，Run 关系移到 `runtime.execution_checkpoint_run_ref`，
> **跨 Run 复用由「冲突」改为「允许」**（同一个 checkpoint 属于**另一个任务**时
> 仍是冲突）。下文的「Phase 2.0 前置」小节即该裁决的落地记录。

**切片 B 已落地（2026-12-07）** —— 票据 `EA-2B0-T01 ~ T11` **全部实施完毕**
（第 1 ~ 6 轮）：RabbitMQ 基础设施适配器、消息契约（事件类型枚举 + 版本字段）、
MQ 窄接口（Ports）、`V0003` Schema 变更（`outbox_event` 幂等键 / 枚举 / 版本列）、
Outbox 抢占与 Publisher（`SKIP LOCKED` + 同事务标记）、Lease Manager
（Lease / Heartbeat / Fencing）、生产者侧（`create_task` 同事务登记 Outbox 事件）、
Agent Worker 消费循环与进程入口、13 项 `EA_RABBITMQ_*` / `EA_WORKER_*` 配置项、
`rabbitmq-test` 测试栈实例。架构裁决见
[ADR-0034](../adr/0034-runtime-messaging-contract-and-queue-topology.md)
与 [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)（**D4**
执行权校验点的落位），实施契约见
[`phase-2.0b-runtime-message-and-execution.md`](./phase-2.0b-runtime-message-and-execution.md)
与同目录票据。

**切片 B 的 P0 修复（2026-12-07）** —— 切片 C 收官推送后，CI ③ 依赖阶段在切片 B 的
验收用例 `test_重复投递只建一条Run且只执行一次` 上**红灯**（Task 永远停在 `RUNNING`）。
根因是**两处独立的并发缺陷**，都在 Worker 租约这一层：

1. **抢占作用域画宽了** —— `acquire()` 无条件作废同 Task/Run 上的既有租约，
   于是重复投递时**败者毁掉胜者的租约**，双方都不写终态。已收窄为
   **只作废别的 Run 上的遗留租约**；同 Run 的竞争由 **Run 状态机**仲裁。
2. **Worker 行登记非幂等** —— `ensure_worker()` 无 SAVEPOINT，并发登记时裸
   `IntegrityError` 逃出 → 消息被 reject 进死信 → **Task 丢失**。已改为
   「先查 → SAVEPOINT 内插入 → 撞约束读回既有行」，与 `RunManager.ensure_run` 同构。

架构裁决见
[ADR-0043](../adr/0043-worker-lease-preemption-scope-and-idempotent-registration.md)
（**D1 ~ D4**），实施记录见
[`phase-2.0b-runtime-message-and-execution.md`](./phase-2.0b-runtime-message-and-execution.md)
§19.1。**两条回归用例均经变异检验**（回退修复即红、恢复即绿）——
重复投递的并发窗口是概率性的，串行跑绿不能证明修复成立。

**切片 B 的边界** —— **不接 Checkpointer**、**不做 SSE / Event Manager**（属切片 C）、
**不做恢复扫描与投递退避重试**（属切片 D）；切片 B 让「消息能可靠地从库里
投到队列、再被 Worker 领走执行」这条链路**首次闭合**，但**对外**还没有
「Task 创建端点」与「流式输出」。

**切片 C 已落地（2026-12-07）** —— 票据 `EA-2C0-T01 ~ T08` **全部实施完毕**：
Event Manager（`EventPort` 的 Runtime 实现 + `seq` 分配 + Redis 通知）、
Harness 侧图节点发 `LLM_STARTED` / `LLM_COMPLETED`、
Worker 侧生命周期事件 + Checkpointer 接入与引用登记、
SSE Gateway（任务级订阅 + `Last-Event-ID` 补发 + 保活）、
取消端点（PG 状态为准 + Redis 通知加速）、
前端改走异步 Task 端点 + 手写 SSE 客户端 + 取消按钮。

架构裁决见
[ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md)
（**D1 ~ D14**），实施契约见
[`phase-2.0c-streaming-and-observability.md`](./phase-2.0c-streaming-and-observability.md)
与同目录票据。

**切片 C 推翻切片 B 的 D9** —— 「Worker 资源集合不含 Redis」失效。
D9 当时的理由原文是「Redis 的用武之地是切片 C 的事件流」，
即它是**为本切片预留的临时排除**；切片 C 落地时按 ADR-0031 的
**就地修订指针**纪律在切片 B 的规格与票据中回填（**不静默覆盖既有正文**）。

**切片 C 的落地内容** —— Event Manager（`runtime/event/manager.py`：
`EventPort` 的 Runtime 实现 + `seq` 分配 + Redis 通知 + 补发查询）、
Harness 侧图节点发 `LLM_STARTED` / `LLM_COMPLETED`
（`harness/graph/nodes.py`，经**注入**的 `EventPort`）、
Worker 侧生命周期事件 + Checkpointer 接入与引用登记
（`apps/agent_worker/consumer.py` + `infrastructure/database/checkpointer.py`）、
SSE Gateway（`application/api/routers/v1/events.py` +
`application/services/event_stream_service.py`：任务级订阅 +
`Last-Event-ID` 补发 + 保活帧）、
取消端点（`application/api/routers/v1/tasks.py` +
`application/services/task_cancel_service.py`：PG 状态为准 + Redis 通知加速）、
前端改走异步 Task 端点 + 手写 SSE 客户端 + 取消按钮
（`frontend/src/api/sse.ts` 等）。

**切片 C 的三条连锁口径变化**（务必与代码同步看）：

1. **Worker 资源集合加入 Redis** —— 登记顺序「数据库 → RabbitMQ → Redis」，
   释放逆序。**Redis 仍是可选依赖** —— 未配置 `EA_REDIS_URL` 时资源保持
   DISABLED、不报错、不阻断启动；事件**仍落 PG**，SSE 仍可经
   `Last-Event-ID` 补发（**只是失去实时性**；ADR-0042 D8）；
2. **配置项总数 57 → 60** —— 新增 `EA_SSE_KEEPALIVE_SECONDS`（默认 15 秒）
   与 `EA_CHECKPOINTER_POOL_MIN_SIZE` / `EA_CHECKPOINTER_POOL_MAX_SIZE`
   （连接池参数不得硬编码 —— `CLAUDE.md` §6.1 守卫规则八）；
3. **对外端点 7 → 9** —— 新增 SSE 订阅端点与取消端点。

**切片 C 收口了切片 B §10.3 的复核** —— 「登记的是否要与 Checkpointer 实际
状态对照、该对照是否要求 Ports 携带 Checkpointer 侧标识」的结论是
**「不需要，Ports 签名不变宽，且此结论为终局」**（ADR-0042 D12；
ADR-0033 的就地指针已就位）。

### Phase 2.0b · 切片 B · 第 1 轮（T01 / T02 / T04 / T06 · 2026-12-06）

切片 B 的**第 1 轮**（四票互不依赖，可并行）全部实施完毕：

| 票 | 内容 | 落点 |
|---|---|---|
| `EA-2B0-T01` | 消息契约（事件类型枚举 + 版本字段 + pydantic 模型） | `runtime/messaging/contracts.py` |
| `EA-2B0-T02` | RabbitMQ 适配器 + **`aio-pika` 引入** | `infrastructure/rabbitmq/` + 8 项 `EA_RABBITMQ_*` 配置 |
| `EA-2B0-T04` | `V0003` Schema 变更（业务幂等键 + 事件类型枚举 + 消息版本） | `scripts/sql/V0003__*.sql` + `runtime/outbox/models.py` |
| `EA-2B0-T06` | Lease Manager（执行权编排 —— `fencing_token` 终于有了生产者） | `runtime/worker/lease_manager.py` |

**三项连锁口径变化**（务必与代码同步看）：

1. **`outbox_event.event_type` 由自由 Text 收敛为 CHECK 枚举** —— 取值域只剩
   `TASK_CREATED`（与 `OutboxEventType` 逐字、含顺序一致）。
   **存量用例里凭空写的 `TASK_STARTED` 已被 CHECK 拒绝** —— 那从来不是合法取值，
   此前没有 CHECK 才没暴露；
2. **配置项总数 44 → 52** —— 本轮落地规格 §12 的 8 项 `EA_RABBITMQ_*`；
   T08 落地另 5 项 `EA_WORKER_*` 后为 **57**（与规格 §12 的终值一致）；
3. **`aio_pika` 在 SDK 归属表里从「预留」转为「已落地受限条目」** ——
   规则五开始对它做越界判定（`infrastructure/rabbitmq/` 之外的 import 一律判失败），
   `apps/` 同样在判定范围内。

**落地差异与遗留项**见票据文档「一·五 · 第 1 轮实施记录」。

### Phase 2.0b · 切片 B · 第 2 轮（T03 / T05 · 2026-12-06）

切片 B 的**第 2 轮**（T03 定接口形状 → T05 依赖它）全部实施完毕：

| 票 | 内容 | 落点 |
|---|---|---|
| `EA-2B0-T03` | MQ 窄接口（发布 / 消费两种能力 + 自有 DTO） | `runtime/ports/messaging_port.py` |
| `EA-2B0-T05` | Outbox 抢占（`SKIP LOCKED`）+ 投递器（抢占→投递→标记同事务） | `runtime/outbox/repository.py` + `runtime/messaging/outbox_publisher.py` |

**本轮裁决** —— `consume` 端口签名的形状。票面写的是
`consume(queue, *, handler) -> AsyncIterator[ReceivedMessage]`，既有回调又有
迭代器。**裁决：按票面字面落地**，语义定死为
「**handler 是处理入口**（适配器在处理完成后才 ACK / NACK）、
**迭代器是同一条消息的观察视图 + 消费的生命周期句柄**」。
详见票据文档「一·五·二 · 第 2 轮实施记录」。

**⚠️ 本轮暴露的切片级缺口 → 已裁决（2026-12-06 · 只裁决不开发）** ——
`TaskManager.create_task` 的 **`message_contract` 预留位当时仍未填充**：
规格 §6 / §18 要求「Task 落库**并发出 Outbox 事件**」，但**十张票里没有一张
覆盖「生产者侧」**。当时 `create_task` 仍显式忽略该参数
（`del message_contract`），**投递器在真实链路里没有事件可投**。
> ✅ **该缺口已在第 3 轮（`EA-2B0-T11`）闭合** —— `create_task` 现在
> **同事务**登记 Outbox 事件（见下方「第 3 轮」小节）。
> 当时的**三条裁决**（规格 §14 的 **D14 ~ D16**）：

| # | 裁决 | 要点 |
|---|---|---|
| **D14** | 生产者侧**新开一票 `EA-2B0-T11`** | 列为**第 3 轮**；生产者与消费者**分票**，各自可独立验收 |
| **D15** | 投递器由 **Agent Worker 进程**内嵌持有 | 与消费循环**并行**（独立协程 + 独立 Channel 作用域）。**不进 API 进程**（MQ 对 API 是可选依赖，忘配 MQ 会静默堆积）、**不新增独立投递进程**（超出既有进程清单） |
| **D16** | 事件 ID **预分配** + 幂等命中**不发**事件 | `new_uuid7()` 预分配并同时用作契约的 `event_id` 与 `outbox_event.id`；幂等重放直接返回既有 Task、不发第二条事件；事件另设 `idempotency_key` 由部分唯一索引兜底 |

详见票据文档「一·五·三 · 第 2 轮后的裁决」与票面 `EA-2B0-T11`。

**验收项裁剪（勿误读为已满足）** —— 规格 §15.2 的 **A3 / A4**
（投递往返、真并发抢占）在本轮由**假端口 + 真实 PostgreSQL** 覆盖，
**真实 Broker 往返**（`rabbitmq-test` 实例）属 **T09**。

### Phase 2.0b · 切片 B · 第 3 轮（T11 · 生产者侧 · 2026-12-06）

切片 B 的**第 3 轮**（T11）实施完毕 —— Outbox Pattern 的**前半段**闭合：

| 票 | 内容 | 落点 |
|---|---|---|
| `EA-2B0-T11` | `create_task` **同事务**登记 Outbox 事件（事件 ID 预分配 + 幂等命中不发事件） | `runtime/task/manager.py` + `runtime/outbox/repository.py` |

**本轮的三处实现口径** —— 契约的 `task_id` 一律以**实际建出的 Task** 为准
（调用方不可能提前知道）；`tenant_id` / `session_id` 与入参不一致**即报错**
（不静默覆盖）；`event_id` / `attempt` 以**调用方**为准。

**连带的守护变更** —— 原「**三个** Manager 都不得写 Outbox」的守护**已过期**
（裁决 D14 把生产者侧落到了 `TaskManager`）：守护**收窄**为
「`SessionManager` / `RunManager` 不得写」，并**新增**一条**正向**断言
（`TaskManager` **必须**引用 Outbox 模块）。

详见票据文档「一·五·四 · 第 3 轮实施记录」与票面 `EA-2B0-T11`。

### Phase 2.0b · 切片 B · 第 4 轮（T07 · 消费与执行 · 2026-12-06）

切片 B 的**第 4 轮**（T07）实施完毕 —— 消息第一次**真的被执行**：

| 票 | 内容 | 落点 |
|---|---|---|
| `EA-2B0-T07` | Agent Worker **消费循环 + 进程入口**（消费 → 领 Task → 建 Run → 取执行权 → 执行 → 回写 → ACK），并**内嵌 Outbox 投递器**（裁决 D15 / J2） | `apps/agent_worker/`（`main` / `consumer` / `messaging` / `topology` / `executor` / `options` / `errors`）+ `apps/assembly.py` |

**本轮的三处实现口径** —— `MessagePort` 的实现落在**组合层**（既不落
基础设施层（反向依赖），也不落 Runtime 层）；执行入口抽成**可注入**的窄接口
`TaskExecutor`；并发闸门落在**端口实现内部**（确认必须与「处理完成」绑定）。

**三个坑** —— ①`aio_pika` 的**鲁棒通道必须显式 `initialize()`**，否则第一次
`await` **永久挂死**（已补单元守护）；②`open_channel()` 因此变成协程；
③集成用例不能拿「执行被调用」当完成信号（状态回写在执行**之后**）。

**连带变更** —— `ExecutionContext` 不再丢弃 `session_id` / `task_id` / `run_id`
（Worker 是它们的**第一个生产者**）；`RabbitMQResource` **进入** Worker 角色的
资源集合（仍不含 Redis）。

详见票据文档「一·五·五 · 第 4 轮实施记录」与票面 `EA-2B0-T07`。

### Phase 2.0b · 切片 B · 第 5 轮（T08 配置与装配 / T09 测试栈收尾 · 2026-12-07）

切片 B 的**第 5 轮**实施完毕 —— Worker 的参数**全部收进配置**，
RabbitMQ 集成测试补齐**失败留痕**纪律与**适配器级**用例：

| 票 | 内容 | 落点 |
|---|---|---|
| `EA-2B0-T08` | **5 项 `EA_WORKER_*` 配置项**（池类型 / 实例标识 / 并发上限 / 租约时长 / 心跳间隔）+ **两条启动期护栏** + Worker 装配从配置取参 | `infrastructure/config/settings.py` + `apps/agent_worker/options.py` + `apps/agent_worker/main.py` + `apps/assembly.py` + `backend/.env.example` |
| `EA-2B0-T09` | **失败即保留**用例级拓扑（并打印**脱敏**清理命令）+ **适配器级**集成用例（连接 / 发布 / 确认 / 拒绝→死信 / 无法路由即失败 / 不串消息） | `tests/integration/rabbitmq/conftest.py` + `tests/integration/rabbitmq/test_rabbitmq_broker.py` |

**配置面** —— `EA_RABBITMQ_*`（8 项，T02）与 `EA_WORKER_*`（5 项，T08）合起来
**13 项**，配置项总数 **44 → 57**。

**两处实现口径** —— ①**跨字段护栏不放配置层**：「心跳间隔 < 租约时长 / 2」
拿不到另一个字段做上界（pydantic 做不到），因此由 `WorkerOptions` 的
**构造期校验**承担，并翻译成**可分支判断**的 `WorkerConfigurationError`
（裸 `ValueError` 只能靠匹配消息文本分支）；②**护栏先于任何连接**：
缺 `EA_RABBITMQ_URL` 与参数越界都在**建立连接之前**失败（进程入口与
装配入口**共用同一个校验函数**，避免两版报错文案）。

**连带修正** —— `WorkerOptions.max_concurrency` 的默认值由 `1` 改为 **4**
（规格 §12 的逐字值；此前与「默认值与规格逐字一致」的注释相矛盾），
`build_worker_options` 因此**从 `main.py` 迁到 `options.py`**（组合层入口，
便于单测）。

**测试栈** —— `rabbitmq-test` 实例与 `EA_TEST_RABBITMQ_URL` 已在第 4 轮
提前落地（T07 的集成验收前置）；本轮补齐**失败留痕**（与 Redis / PG
同一纪律：失败**不删**拓扑、打印脱敏清理命令、清理命令**已实测可用**）
与**适配器级**用例（Broker 语义不可 mock）。

**本轮双轴审查的处置** —— 12 条里 **9 条已修**（配置层收窄池类型取值、
空串归一为未设置、配置层非法取值也干净退出、失败集合改为自持 + 本地包装
钩子、断言断到具体异常、异常类型统一、票面与 `CLAUDE.md` 的两处口径订正），
3 条**不采纳 / 改判**并附理由（详见票据文档「本轮审查（Standards 轴 + Spec 轴）
的处置」）。

详见票据文档「一·五·六 · 第 5 轮实施记录」与票面 `EA-2B0-T08` / `EA-2B0-T09`。

### Phase 2.0b · 切片 B · 第 6 轮（T10 文档回填 · 2026-12-07）

切片 B 的**第 6 轮**实施完毕 —— **文档为主，另有一处守护修复**。切片 B 的
**11 张票（T01 ~ T11）至此全部落地**，本轮把「四份文档对同一批事实的表述」拉齐：

| 文件 | 改动 |
|---|---|
| 票据文档 | T10 票面状态与口径订正、轮次表、**第 6 轮实施记录**、**T01 ~ T09 / T11 共 30 处**验收项勾选 |
| 规格文档 | 头部状态、§17 交付物清单**逐项回填** + 目标达成对照表、§18 裁决状态 |
| 本台账 | 阶段表、阶段文档表、切片 B 落地说明段、票据状态句、**第 6 轮记录** |
| 根 `README.md` | 阶段表 Phase 2.0b 行（原写「未开始（规格已就绪）」—— **已过期**） |
| `CLAUDE.md` | §7.1 目录树补 `runtime/messaging` / `runtime/outbox`；§7.3 阶段索引表补 Phase 2.0b 行 |
| `ADR-0034` | 「修订」段补**落地状态指针**（D1 ~ D6 已实施）—— **不新增 ADR 小节**（ADR-0031 D2） |
| `ADR-0019` / `ADR-0039` | §六 / D3 补**就地指针** + 「修订」段补**生效时点订正** |
| `ADR-0038` | 「修订」段**显式提出**与切片 B 落地的出入（D6 的前提已失效）—— **待裁决** |
| `docs/database/database-design.md` | 两处 R3 表述订正（义务**尚未生效**） |
| `backend/tests/unit/test_docs_consistency.py` | **守护修复**：子阶段正则吃掉字母后缀 + 新增一条自证用例 |

**票面与现状的三处口径差** —— ①票面写的配置项基数「39 → 52」实际是「**44 → 57**」
（Phase 1.1 的 5 项 `EA_AUTH_*` 已在基数里）；②`ADR-0034` **已存在**（第 2 轮写入），
本轮只补指针、不覆盖正文；③根 README 的阶段表与台账**互相矛盾** ——
这是 ADR-0028 规则四所治的**同类漂移**（当时因解析键位落到 `Phase 2.0` 上
而**未被守护拦下**，但那不代表它合规）。

**一处守护盲区被本轮发现并修掉** —— 子阶段正则只截到 `Phase 2.0`，
`Phase 2.0a` / `Phase 2.0b` / `Phase 2.0 前置` **撞成同一个键**，
而解析用 `setdefault` 只留首行 → 规则四与规则五**从未比较过**切片 A / 切片 B
的状态（**静默放行**）。修法：正则吃掉字母后缀 + 新增一条自证用例。
**变异检验**：把根 README 的 2.0b 行改回「未开始」→ 规则四与规则五**两条同时报错**
（修复前它们对 2.0b 是放行的）。

**核对方式不是抄文档，是对代码** —— 配置项 **57 项**与 `Settings.model_fields`
**双向比对**；规格 §12 的 **13 项**新增配置项逐行核对；规格 §17 的 **13 项**
交付物逐项确认**文件真实存在**；**30 处验收项**逐条回代码核对后勾选。

**回填中发现一项**切片 B 落地后**仍未闭合**的跨文档缺口** —— 「助手消息必须有
`task_id`」（ADR-0019 §2.2 R3）原被 ADR-0039 D3 推迟到「切片 B 起生效」，但切片 B
**不引入** Task 创建端点（规格 §7.2 / §14 D10），且 `create_task` 需要
`config_snapshot_id`（其创建路径属 Phase 6 配置中心）—— 该义务**实际**随
**Task 创建端点**（ADR-0038 D6 ~ D7）落地才生效。本轮**只订正表述**（ADR-0019 /
ADR-0039 的就地指针与「修订」段 + `docs/database/database-design.md` 两处 R3），
**不改代码**；并按 T10 §5「不得静默覆盖既有 ADR」在 **ADR-0038** 显式提出该出入。

详见票据文档「一·五·七 · 第 6 轮实施记录」与票面 `EA-2B0-T10`。

### Phase 2.0 前置 · 三项待决项收口（已落地 2026-12-06）

切片 A 遗留的三项待决项一次性收口 —— 规格
[`phase-2.0-prep-deferred-items.md`](./phase-2.0-prep-deferred-items.md)、
决策 [ADR-0035](../adr/0035-task-level-idempotency-key.md) /
[ADR-0036](../adr/0036-checkpoint-reference-run-decoupling.md)：

| 待决项 | 结论 | 落点 |
|---|---|---|
| Task 级业务幂等键 | 作用域 `(tenant_id, idempotency_key)`；命中返回既有 Task；跨会话复用报冲突 | `V0002` + `runtime/task/` |
| Checkpoint 引用与 Run 解耦 | 引用行去 `run_id`；Run 关系移到 `runtime.execution_checkpoint_run_ref`；**跨 Run 复用由「冲突」改为「允许」** | `V0002` + `runtime/checkpoint/` |
| `frontend/` 脚手架提前 | **最小骨架已建**（Vue 3 + TS + Element Plus + Vite）；聊天功能仍属 Phase 1.3 | `frontend/` |

**连带的口径变化** —— DDL 表数 **41 → 42**（设计文档 42 → 43）；
ORM 映射 **14 → 15** 张；唯一约束 25 → 27 条；外键 122 → 123 条。

**版本号顺延** —— 本阶段占用 `V0002`，切片 B 的 `outbox_event` 变更
**顺延为 `V0003`**（[ADR-0035](../adr/0035-task-level-idempotency-key.md) D7）。

**`V0001` 的一处前向兼容修正** —— V0001 里有一条建立在**将被删除的
`run_id` 列**上的索引；删列会连带删掉它，导致「重复执行 `init_db.sql`」
失败。索引已改为按 `task_id` 建立（真实用途：恢复协调按 Task 找最近
Checkpoint）。理由见 [ADR-0036](../adr/0036-checkpoint-reference-run-decoupling.md)
的「修订」段。

### Phase 1.1 · IAM 登录与令牌（已落地 2026-12-06）

规格 [`phase-1.1-iam-login-and-tokens.md`](./phase-1.1-iam-login-and-tokens.md)、
决策 [ADR-0037](../adr/0037-local-authentication-and-token-contract.md)：

* `POST {EA_API_PREFIX}/auth/login` —— 租户编码 + 登录名 + 口令换令牌；
* 口令哈希用**标准库 PBKDF2-HMAC-SHA256**，哈希串**自带算法标识**；
* 令牌是**标准库实现的 HS256 JWT**，载荷**只放身份标识**；
* **不新增任何第三方依赖**（`pyproject.toml` 未变）；
* 身份注入：**Bearer 令牌优先**，无令牌回退开发态身份；
* 每次解析令牌都**回查数据库**（用户状态 + 角色）—— 禁用用户**立即失效**；
* 新增 5 项 `EA_AUTH_*` 配置项（配置项总数 **39 → 44**），
  `production` **必须**配置 `EA_AUTH_TOKEN_SECRET` 且长度 ≥ 32；
* ORM 映射增 `iam.role` / `iam.user_role`（15 → **17 张**）。

**种子脚本** —— `scripts/seed_data.py`（幂等；口令从环境变量读，
**不硬编码任何默认口令**）。

### Phase 1.2 · Session 持久化与消息落库（已落地 2026-12-06）

规格 [`phase-1.2-session-persistence.md`](./phase-1.2-session-persistence.md)、
票据 [`phase-1.2-session-persistence-tickets.md`](./phase-1.2-session-persistence-tickets.md)
（`EA-1120-T01 ~ T08`）、决策 [ADR-0039](../adr/0039-phase-1.2-session-persistence-and-message-persistence.md)：

* 四个端点 —— `POST /sessions`（201）、`GET /sessions`（200）、
  `GET /sessions/{session_id}/messages`（200）、
  `POST /sessions/{session_id}/messages`（200，**同步执行**）；
* **会话可见性** —— 归属判定为「同租户 **且** 创建者是本人或为空」，
  不存在与无权看**同返 404**（不泄露存在性）；
* **`thread_id` 与 `session_id` 是两个不同的 UUID** —— 前者是会话行主键，
  后者是 Checkpointer 会话标识；
* **消息落库顺序** —— user 消息**先**落库，执行**在事务之外**，
  assistant 消息**后**落库 ⇒ 执行失败也留痕；
* **`seq` 分配** —— `max(seq) + 1`，唯一性由数据库约束兜底；
* **ORM 映射增 `runtime.agent_message`**（17 → **18 张**）；
* **`task_id` / `run_id` 本阶段恒为 NULL** —— ADR-0019 R3 的
  「助手消息必须带 `task_id`」**明确修订为延后至 Phase 2 切片 B**
  （`runtime.agent_task.config_snapshot_id` NOT NULL 且当前无配置数据）。

**未落地项** —— Phase 1.2 **不含** SSE 流式与生成中断（属 Phase 2 切片 C）。

### Phase 1.3 · 最小聊天前端（已落地 2026-12-06）

规格 [`phase-1.3-minimal-chat-frontend.md`](./phase-1.3-minimal-chat-frontend.md)、
票据 [`phase-1.3-minimal-chat-frontend-tickets.md`](./phase-1.3-minimal-chat-frontend-tickets.md)
（`EA-1130-T01 ~ T08`）、决策 [ADR-0040](../adr/0040-phase-1.3-minimal-chat-frontend-stack-and-state.md)：

* **六项功能全部落地** —— 登录 / 会话列表 / 新建会话 / 消息发送 /
  Markdown 渲染 / 基础错误展示；
* **路由** `vue-router@4.6.5` —— 两条路由（`/login` / `/chat`）+ 认证守卫；
* **HTTP** 用浏览器原生 `fetch`（**不引 `axios`**）—— 统一错误信封解析成
  `ApiError`，网络故障翻译成面向用户的文案；
* **Markdown** 用 `markdown-it@15.0.3`，**`html: false`** ——
  渲染结果经 `v-html` 注入 DOM，禁用内嵌 HTML 解析是 XSS 底线；
* **状态管理不引 `pinia`** —— 认证态用模块级 `ref` 组合式函数；
* **令牌存 `sessionStorage`**（**不落 `localStorage`**）——
  按 `savedAt + expiresIn` 判过期，刷新保留、关闭标签页即失效；
* **会话标题前端懒派生** —— 取首条用户消息；后端 `title` 列**留 `NULL`**；
* **消息列表回源重拉** —— 不做本地乐观拼接（`seq` 由服务端分配）；
* **前端测试基建** `vitest@5.1.2` + `jsdom@31.0.1` —— 18 个用例，
  只测纯逻辑（错误信封解析 / 认证态 / 标题派生），**不做组件快照**；
* **后端零改动** —— 本阶段**不新增任何后端端点或字段**。

**未落地项** —— SSE 流式接收与生成中断（属 Phase 2 切片 C）；
会话重命名 / 删除（无后端端点）；审批 UI（CLAUDE.md §5.5）；管理后台（Phase 6）。

### Phase 2 已确认的三项决策（2026-12-05）

| # | 议题 | 决策 |
|---|---|---|
| 1 | 切片粒度 | **四切片递进**（见上表），每个切片单独出规格、单独验收 |
| 2 | Outbox 消息契约 | **用 pydantic 模型定义消息 schema** —— 事件类型枚举 + 版本字段；序列化进 `payload` jsonb。理由：现状 `append()` 收裸 `dict`，`event_type` 是自由 `Text`（无 CHECK、无枚举），**只有存储没有契约**；强类型可校验、可演进 |
| 3 | Checkpointer 连接池 | **接受上游自带池** —— 装独立包 `langgraph-checkpoint-postgres`，用其自带的 `psycopg-pool`。理由：Checkpointer 的表由它自己管理（ADR-0015 横切约定 9），它内部用自己的池是合理的；自建适配层需重写连接管理、偏离上游、升级时易碎。代价：仓库多一套池（与自建池并存） |

### 切片 B 规格已就绪（2026-12-06 裁决 · 切片 B 已于 2026-12-07 实施完毕）

ADR-0029 §D4 **明确不裁决**的五项（RabbitMQ 版本约束、队列拓扑细节与死信策略、
`EA_RABBITMQ_*` 配置项清单、测试栈 RabbitMQ 实例的端口与口令、Outbox 消息的
具体类型清单）已由以下两份文档裁决：

- 规格：[`phase-2.0b-runtime-message-and-execution.md`](./phase-2.0b-runtime-message-and-execution.md)
  （§14 实施决策清单 D1 ~ D13）
- 裁决：[ADR-0034](../adr/0034-runtime-messaging-contract-and-queue-topology.md)
  （**Accepted**，2026-12-06）+ [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)
  **D4**（执行权校验点的落位 —— 校验点落在 Runtime 侧编排层，Ports 签名不变宽）

票据：[`phase-2.0b-runtime-message-and-execution-tickets.md`](./phase-2.0b-runtime-message-and-execution-tickets.md)
（`EA-2B0-T01 ~ T11`，**全部实施完毕**，第 1 ~ 6 轮，2026-12-06 ~ 12-07）。

> **取舍与裁决来源** —— 2026-12-06 `/grill-me` 一轮 + 用户裁决：
> ①切片 B 规格列为下一步；②「outbox 业务幂等约束」**并入切片 B**
> （真实消费场景在切片 B 才存在），不单独立项；③「Task 级业务幂等键」
> **继续挂账**（独立立项）；④ADR-0034 的 D1 ~ D6 **逐条裁决采纳**；
> ⑤规格 §10.3 末尾那处**跨 ADR 挂账**（Ports 是否传 `fencing_token`）
> **收口为 ADR-0033 D4**。
>
> ⚠️ **其中 ③ 已被后续裁决取代** —— 「Task 级业务幂等键」**不再挂账**：
> 服务端侧由 [ADR-0035](../adr/0035-task-level-idempotency-key.md) **实施**、
> 来源契约由 [ADR-0038](../adr/0038-task-idempotency-key-source.md) **裁决**。
> 切片 B **不触碰**其既有设计（规格 §7.2 已订正）。

### Phase 2 关键技术事实（已核实）

> ⚠ **本段为 2026-12-05 的快照，已过期** —— 记于切片 B 实施之前，
> 下列多条已被切片 B 的落地推翻（Publisher 不存在 / 无消息 schema /
> `event_type` 是自由 Text / 无 `SKIP LOCKED` / 无 RabbitMQ 测试实例 /
> 配置项 44 项 —— 实为 57）。
> **事实以各阶段记录为准**（切片 A / 前置 / B 的规格与票据文档），
> 本段**保留原文**作为基线快照（既有决策的理由链引用了它），
> **不逐条订正** —— 裁决见
> [ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) D6。
> 仍**成立**的两条：`apps/` 仍需建 5 个入口（只建了 `agent_worker`）；
> 「新增依赖会触碰的断言」那条的**数字**已过期但**断言仍在**。

- **`aio-pika` 是全新引入**：`uv.lock` 零命中（langgraph / langchain-core 不带入）。
  归属路径已由 `infrastructure/future_contracts.py` 钉死为
  `infrastructure/rabbitmq`（`owner_path=("infrastructure", "rabbitmq")`）；
  引入时须把 SDK 归属表里的 `aio_pika` 条目从「预留（已落地=False）」转为
  「已落地受限条目」，否则规则五不做越界判定。
  版本约束建议 `>=9,<11`（沿用 `phase-0.2b-07a` 的历史选型结论）。
  ⚠ **规则五覆盖组合层 `apps/`** —— Worker 消费代码不得直接 `import aio_pika`，
  必须经 `runtime/ports/` 窄接口拿能力。
- **Checkpointer 需独立发行包**：`langgraph` 1.2.25 **不含** postgres 实现
  （其依赖只有 langchain-core / langgraph-checkpoint / langgraph-prebuilt /
  langgraph-sdk / pydantic / xxhash）；`langgraph.checkpoint.postgres`
  由独立包 **`langgraph-checkpoint-postgres`**（3.2.1）提供。
  Checkpointer 的表**由它自己创建，本仓库不建不改**（ADR-0015 横切约定 9）。
- **Outbox 现状与缺口**：
  - 已有 —— `append` / `list_pending` / `mark_published`（条件更新）/ `mark_failed`，
    `payload` 为 `JSONB` 列，`published_at` 与 `publish_attempt` 列**已存在**；
  - 缺 —— **消息 schema**（无 pydantic 模型）、**事件类型枚举**（`event_type` 是自由 Text）、
    **Publisher 完全不存在**（全仓零命中）、**FAILED 事件无法被重新捞起**
    （`list_pending` 只取 PENDING，无「FAILED → PENDING」回退）、
    无退避时间列（`next_attempt_at`）、无 `FOR UPDATE SKIP LOCKED`、
    无消费端幂等设施（消息去重表）。
- **测试栈无 RabbitMQ 实例**：`deploy/compose/compose.test.yaml` 只有
  postgres-test / redis-test，Phase 2 需新增（对照 `redis-test` 的既有做法）。
  ⚠️ **已部分落地**（2026-12-06 第 4 轮）：`rabbitmq-test` 实例**已加**
  （独立端口 15673、独立一次性口令、tmpfs、数据目录不落盘）；
  T09 的其余纪律（失败留痕 + 脱敏清理命令、管理接口清理）待补。
- **`apps/` 需建 5 个入口**：现有 `agent_worker` / `tool_worker` / `rag_worker` /
  `scheduler` 四个目录**只有 docstring**；第四类 Worker Pool 对应的
  `apps/maintenance_worker/` **目录尚不存在**（ADR-0012 定 Phase 2 创建）。
  ⚠️ **已部分落地**（2026-12-06 第 4 轮）：`apps/agent_worker/` **已有进程入口**
  （消费循环 + 内嵌 Outbox 投递器 + 心跳）；其余四个入口待建。
- **新增依赖会触碰的断言**：`tests/unit/test_future_resource_contracts.py`
  逐项比对生产依赖清单与配置项数量（**当前 57 项**），加 `aio-pika` / `EA_RABBITMQ_*`
  须同步改。

### 切片 B 收官后的待裁决事项（**2026-12-07 已全部裁决**）

切片 B（Phase 2.0b）于 2026-12-07 收官时的文档回填，暴露了一处**跨文档缺口**：
一项已裁决的义务既不属于任何一个已落地的切片，也没有指向任何一张已开的票。

**已由 [ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md)
D1 ~ D6 一次性收口**（2026-12-07 项目负责人裁决）：

| # | 议题 | 裁决 |
|---|---|---|
| 1 | **Task 创建端点归入哪一轮** | **Phase 2 新增「E 接入层与配置发布」切片**（切片序列四 → 五，依赖序 A → B → E → C → D）。ADR-0038 D6 ~ D7 的契约本身不变 |
| 2 | **配置快照在生产上无来源**（硬阻塞） | **由 `scripts/seed_data.py` 与租户同批发布** `agent_config` → `config_revision` → `config_snapshot` 三级链；**生产代码不写配置表** |
| 3 | **R3「助手消息必须有 `task_id`」** | **适用范围收窄**为「只约束经 Task 执行的助手消息」；**生效时点 = 切片 E**（需新增「Worker 执行后回写 assistant 消息并带 `task_id` / `run_id`」的写入） |
| 4 | **幂等键的读取点** | 随切片 E 落地；届时 ADR-0038 D7「只裁决不实现」的**前提失效** |
| 5 | **文档一致性守护的「根 README 缺项」盲区** | **已复现坐实**（删根 README 整行 `Phase 2.0b` → 规则四/五均放行；现实中已存在 `Phase 0.2B` / `0.3` / `0.4A` / `0.5A` 四项）—— **单独立票**，本轮不改规则 |
| 6 | **台账「Phase 2 关键技术事实（已核实）」段过期** | **保留原文 + 加过期抬头**，不逐条订正；唯一真正冲突的数字已订正（44 → 57） |

**尚未开工的工单** ——
① **守护扩展**（规则四/五覆盖「根 README 完全不提某子阶段」+ 修正切片 D 行的子阶段列使其可解析 + 处置四个存量子阶段）；
② ~~**切片 E 规格与票据**~~ —— ✅ **已完成**（2026-12-07）：
[`phase-2.0e-access-and-config-publication.md`](./phase-2.0e-access-and-config-publication.md)
+ [`phase-2.0e-access-and-config-publication-tickets.md`](./phase-2.0e-access-and-config-publication-tickets.md)
（票据 `EA-2E0-T01 ~ T07` **已全部实施完毕**）；
③ ~~**切片 C 规格与票据**~~ —— ✅ **已完成**（2026-12-07）：
[`phase-2.0c-streaming-and-observability.md`](./phase-2.0c-streaming-and-observability.md)
+ [`phase-2.0c-streaming-and-observability-tickets.md`](./phase-2.0c-streaming-and-observability-tickets.md)
（票据 `EA-2C0-T01 ~ T08` **已全部实施完毕**；架构裁决见
[ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md) D1 ~ D14）。

### Phase 2 前置的未决事项

| 议题 | 状态 |
|---|---|
| `frontend/` **聊天功能未实现** —— 骨架已建（Vue 3 + TS + Element Plus + Vite），Phase 1.3 的 6 项（登录 / 会话列表 / 新建会话 / 消息发送 / Markdown 渲染 / 错误展示）与切片 C 的 SSE / 中断待落地 | Phase 1.3 |
| `runtime.session_lock` 等 28 张表的 ORM 映射 | 随切片 A 补 `session_lock`；其余按需 |

---

## 二、阶段文档清单

| 阶段文档 | 类型 | 状态 | 配套票据 | 关联 ADR |
|---|---|---|---|---|
| `phase-0.2a-repo-cleanup-and-scaffold.md` | 规格 | 已完成 | — | ADR-0001 / 0002 / 0014 |
| `phase-0.2b-07a-python-dependency-analysis.md` | 只读分析（非正式规格） | 待人工确认（结论已落地） | — | ADR-0015 ~ 0019 |
| `phase-0.4a-fastapi-application-skeleton.md` | 规格 | 已定案，由 0.4B 实施 | — | ADR-0020 |
| `phase-0.5b-database-access-foundation.md` | 规格 | 已完成 | — | ADR-0022 |
| `phase-0.5c-01-orm-mapping-and-repository.md` | 规格 | 已实施 | `phase-0.5c-01-tickets.md` | ADR-0023 |
| `phase-0.5d-01-redis-client.md` | 规格 | 已实施 | `phase-0.5d-01-tickets.md` | ADR-0024 |
| `phase-0.5e-01-request-context-and-middleware.md` | 规格 | 已实现 | `phase-0.5e-01-tickets.md` | — |
| `phase-0.5f-01-configuration-management.md` | 规格 | 已实施并关票 | `phase-0.5f-01-tickets.md` | — |
| `phase-0.6-01-infrastructure-lifecycle.md` | 规格 | 已实施 | `phase-0.6-01-tickets.md` | — |
| `phase-0.7-01-health-check-and-readiness.md` | 规格 | 已实施 | `phase-0.7-01-tickets.md` | ADR-0025 |
| `phase-1.0-agent-runtime-core.md` | 规格 | 已实施 | `phase-1.0-agent-runtime-core-tickets.md` | ADR-0026 |
| `phase-1.0-agent-runtime-core-audit.md` | 验收审计 | PASS WITH ISSUES（20 项已修复） | — | — |
| `phase-2.0a-runtime-orchestration.md` | 规格 | 已实施（2026-12-06） | `phase-2.0a-runtime-orchestration-tickets.md` | ADR-0032 / ADR-0033 |
| `phase-2.0b-runtime-message-and-execution.md` | 规格 | ✅ 已实施（2026-12-07；第 1 ~ 6 轮全部落地） | `phase-2.0b-runtime-message-and-execution-tickets.md` | ADR-0034 / ADR-0033 D4 |
| `phase-2.0e-access-and-config-publication.md` | 规格 | ✅ 已实施（2026-12-07；第 1 轮全部落地） | `phase-2.0e-access-and-config-publication-tickets.md` | ADR-0041 / ADR-0038 / ADR-0035 |
| `phase-2.0c-streaming-and-observability.md` | 规格 | ✅ **已实施**（2026-12-07；票据 `EA-2C0-T01 ~ T08` 全部落地） | `phase-2.0c-streaming-and-observability-tickets.md` | ADR-0042 / ADR-0033 D12 |
| `phase-2.0d-fault-recovery.md` | 规格 | ✅ **已实施**（2026-12-08；票据 `EA-2D0-T01` ~ `T10` 全部落地） | `phase-2.0d-fault-recovery-tickets.md` | ADR-0044 / ADR-0045 |
| `phase-2.0-prep-deferred-items.md` | 规格 | ✅ 已实施（2026-12-06） | `phase-2.0-prep-deferred-items-tickets.md` | ADR-0035 / ADR-0036 |
| `phase-1.1-iam-login-and-tokens.md` | 规格 | ✅ 已实施（2026-12-06） | `phase-1.1-iam-login-and-tokens-tickets.md` | ADR-0037 |
| `phase-1.2-session-persistence.md` | 规格 | ✅ 已实施（2026-12-06） | `phase-1.2-session-persistence-tickets.md` | ADR-0039 |
| `phase-1.3-minimal-chat-frontend.md` | 规格 | ✅ 已实施（2026-12-06） | `phase-1.3-minimal-chat-frontend-tickets.md` | ADR-0040 |

**没有独立阶段文档的子阶段**（以产出物作为阶段产物，追溯链不断裂）：

| 子阶段 | 阶段产物 |
|---|---|
| Phase 0.4B（FastAPI 骨架实施） | [ADR-0021](../adr/0021-fastapi-skeleton-supplementary-decisions.md) |
| Phase 0.5A（公共基础能力现状分析） | [ADR-0022](../adr/0022-database-access-foundation.md) |
| Phase 0.3（本地基础设施栈） | `deploy/compose/` |
| CI 门禁流水线 | [ADR-0028](../adr/0028-ci-gate-and-doc-consistency-guard.md) + `.github/workflows/ci.yml` |
| `CLAUDE.md` §7 职责边界裁决 | [ADR-0030](../adr/0030-claude-md-section-7-boundary.md)（纯文档裁决；含两条新增文档一致性守护） |
| ADR 粒度阶梯裁决与存量回溯重构 | [ADR-0031](../adr/0031-adr-granularity-ladder-and-retrofit.md)（纯文档裁决；含两条新增文档一致性守护；含 30 份存量 ADR 的逐份重构） |

---

## 三、票据承载方式

仓库内存在**两代**票据承载方式并存：

| 世代 | 阶段 | 承载方式 |
|---|---|---|
| 第一代 | Phase 0.5C-01 ~ Phase 0.6-01 | 阶段文档内的 `-tickets.md` **+** GitHub Issue 双轨 |
| 第二代 | Phase 0.7-01 / Phase 1.0 | 票据**只在** `-tickets.md` 文档内，**不另开** GitHub Issue |

第二代替代第一代的原因：票据文档已承载全部验收标准，再开 Issue 会造成同一份内容
两处维护。**新阶段沿用第二代方式**（票据只在文档内；需要外部跟踪时再单开 Issue）。

---

## 四、命名约定

| 约定 | 规则 | 例 |
|---|---|---|
| 阶段文档 | `phase-<阶段号>[-<子阶段号>]-<英文短横线标题>.md` | `phase-0.7-01-health-check-and-readiness.md` |
| 票据文档 | `<阶段文档名>-tickets.md` | `phase-0.7-01-tickets.md` |
| 审计报告 | `<阶段文档名>-audit.md` | `phase-1.0-agent-runtime-core-audit.md` |
| 子阶段号 | `-NN` 后缀表示**分片序号**；`-NNN` 三段式（如 `0.2b-07a`）表示**工单子序号**，二者语义不同 | — |
| 编号回收 | 子阶段号与 ADR 号**一律不复用、不回收** | — |

---

## 五、已知待办（不在当前阶段范围）

以下问题已识别但**尚未裁决**，各自需单独立项：

| 议题 | 性质 | 出处 |
|---|---|---|
| ~~`CLAUDE.md` §7 随阶段线性膨胀~~ | ✅ 已由 [ADR-0030](../adr/0030-claude-md-section-7-boundary.md) 裁决：§7 只承载常青结构与现状快照，阶段实施记录归 `docs/development/`；新增两条文档一致性守护防复发 | ADR-0030 |
| ~~ADR 粒度漂移（架构分叉 → 逐表裁决 → 阶段实施期副本）~~ | ✅ 已由 [ADR-0031](../adr/0031-adr-granularity-ladder-and-retrofit.md) 裁决：一份 ADR = 一个决策主题；三类内容各有其家（ADR / 专题文档 / `docs/development/`）；条款编号按文档隔离、ADR 内连续、跨文档引用必须带限定符；30 份存量 ADR 逐份处置；新增两条文档一致性守护（规则七 / 规则八）| ADR-0031 |
| ~~缺 CI~~ | ✅ 已由 [ADR-0028](../adr/0028-ci-gate-and-doc-consistency-guard.md) 落地 | ADR-0028 |
| ~~Phase 2 无规格文档~~ | ✅ 切片 A 规格已就绪并**已实施**：[`phase-2.0a-runtime-orchestration.md`](./phase-2.0a-runtime-orchestration.md)（含实施决策 D1 ~ D19）+ 票据（EA-2A0-T01 ~ T09）+ [ADR-0032](../adr/0032-runtime-orchestration-state-and-concurrency-contract.md) + [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)；**切片 B ~ D 的规格**待各自启动前产出 | 整体计划复核 |
| ~~ORM 只覆盖 13 / 41 张表（`runtime.session_lock` 等关键表未映射）~~ | ✅ `runtime.session_lock` 随切片 A 落地 → 覆盖口径 **13 → 14 张**；其余 27 张按需映射 | 整体计划复核 |
| CI **尚未在 GitHub Actions 上真实运行过** | ✅ 已由 PR #77 触发：③ 段首次失败于 psql 版本断言（runner 预装 18.7，非 16，已修），**第二次运行全绿**（③ 段真实跑出 1199 passed / 0 跳过） | ADR-0028 Further Notes |
| ~~Task 级业务幂等键~~ | ✅ 已由 [ADR-0035](adr/0035-task-level-idempotency-key.md) 裁决并实施：作用域 `(tenant_id, idempotency_key)`、命中返回既有 Task、跨会话复用报冲突 | ADR-0035 |
| ~~Checkpoint 引用与 Run 解耦~~ | ✅ 已由 [ADR-0036](adr/0036-checkpoint-reference-run-decoupling.md) 裁决并实施：引用行去 `run_id`、Run 关系移到关联表、跨 Run 复用由「冲突」改为「允许」 | ADR-0036 |
| ~~`frontend/` 目录不存在~~ | ✅ **最小骨架已建**（Vue 3 + TS + Element Plus + Vite）；聊天功能属 Phase 1.3 | Phase 2.0 前置 |
| ~~Task 幂等键的来源未裁决~~ | ✅ 已由 [ADR-0038](adr/0038-task-idempotency-key-source.md) 裁决：**客户端提供** + `Idempotency-Key` 请求头 + UUID 格式 + **服务端不做内容派生**；读取点随**未来的 Task 创建端点**落地（`POST /agent/execute` 不创建 Task，不接） | ADR-0038 |
| 覆盖率无基线、无阈值 | Skill §12.2：需先建立基线再防下降 | ADR-0028 D5 |
| **④ e2e 段未起 compose** | 现在能过是因为 e2e **零用例**；用例就位后必须补「起 compose + 健康确认 + 显式 `EA_TEST_*` 地址」三步 | ADR-0028 Further Notes |
| ~~**`frontend/` 目录不存在**~~ | ✅ **最小骨架已建**（2026-12-06）—— 聊天功能（SSE / 中断）仍属 Phase 1.3 | Phase 2.0 前置 |
