---
name: agent-runtime-development
description: Enterprise Agent V2.0 中 Agent Runtime 层（Session/Task/Run/Worker/Lease/Checkpoint/Event/Scheduler）的专项开发规范。用于设计、实现、测试和审查 Runtime 模块，确保状态生命周期、并发约束、幂等、租约与故障恢复符合架构基线。当任务涉及 Session/Task/Run 状态流转、Worker Pool、RabbitMQ 消费、Lease/Heartbeat/Fencing Token、Checkpoint 引用、AgentEvent 与 SSE、Outbox、定时恢复扫描时使用。
---

# Agent Runtime 层开发规范

本 Skill 把架构基线中的 Runtime 设计转化为**可执行的工程开发规范**：怎么建模、接口怎么切、状态怎么流转、并发和故障窗口怎么处理、测试怎么写。

**它不是架构决策文档。** 架构边界、依赖方向、技术选型的裁决权属于 `enterprise-architecture` 和架构基线文档。本 Skill 只在其约束之下给出实现层做法。

## 权威来源与阅读顺序

冲突时按此顺序裁决：

1. `Enterprise Agent V2.0 架构与实现设计文档.md`（仓库根目录）—— 正式架构基线
2. `CLAUDE.md`（仓库根目录）—— 工程规范与已确认决策
3. `docs/architecture/agent-harness-runtime-boundary.md` —— Harness / Runtime 边界补充
4. `docs/adr/` —— 架构决策记录

本 Skill 是**第四层参考**，与上述任一来源冲突时，以上述为准，并**显式报告冲突**，不得在本 Skill 内自行改写架构决策。

开始任何 Runtime 任务前，先读基线 §2.5（Runtime 层）、§9（Runtime 生命周期）、§11（Event Manager）、§13.4 / §13.7 / §13.8（Schema 与约束）、§14（可靠性）、§17.3（横向扩展）、Phase 2 章节。不必通读全文。

## Runtime 层职责总览

**Runtime = 可靠运行层**，回答"在哪跑、跑多久、失败了怎么办"。**不回答"做什么、怎么做"**——那是 Harness 的事。

核心模块（基线 §2.5）与模块位置（基线 §18，包根 `backend/src/enterprise_agent/`，导入路径 `enterprise_agent.*`）：

| 模块 | 职责一句话 | 模块位置 |
|---|---|---|
| Session Manager | 会话生命周期与会话级约束 | `runtime/session/` |
| Task Manager | 用户任务的生命周期 | `runtime/task/` |
| Run Manager | 执行尝试的生命周期 | `runtime/run/` |
| Worker Pool Manager | Worker 注册、池容量与分发 | `runtime/worker/` |
| Scheduler | 周期扫描、超时检测、恢复触发 | `runtime/scheduler/`（进程入口 `backend/apps/scheduler`） |
| Lease Manager / Heartbeat Manager | 执行权的授予与续约 | `runtime/lease/` |
| Recovery Manager | 故障判定与恢复编排 | `runtime/recovery/` |
| Checkpoint Coordinator | Checkpoint **引用**的维护与恢复协调 | `runtime/checkpoint/` |
| Event Manager | AgentEvent 持久化与通知 | `runtime/event/` |
| Concurrency Limiter | 并发与配额（租户 / Session / 全局） | `runtime/`（具体子目录**待确认**，见末尾待确认清单） |
| Runtime Ports | Harness 与 Runtime 之间的窄接口 | `runtime/ports/` |

**Runtime 层的"不负责"清单（硬边界）**：

- 不参与 LLM 推理，不决定 Graph 走向，不实现业务工具。
- 不做权限校验、审批判断、凭据解析（属 Harness 的 Tool Executor）。
- 不直接访问外部业务系统（属 Harness → Integration）。
- Runtime 层模块**不得 import Harness 实现类**。Runtime ↔ Harness 交互一律经 Runtime Ports；**Runtime Ports 由 Runtime 定义、Runtime 提供实现、Harness 依赖端口**。
- Engine / Executor 不得直接改 Task / Run 状态、直接 ACK MQ、直接获取 Lease——这些归 Worker / Runtime。

### Ports 分层约定（Runtime Ports 目录已确认，Infrastructure Ports 目录待确认）

Ports 按**能力提供方**分类，**不要把所有接口统一塞进 `runtime/ports/`**：

| Ports 类型 | 表达什么 | 谁实现 |
|---|---|---|
| **Runtime Ports** | Runtime 提供的运行时能力（Checkpoint 引用、AgentEvent 发布、状态转换、租约等） | Runtime |
| **Infrastructure Ports** | 业务模块需要的基础设施能力（数据库会话、Redis、MQ、对象存储等） | Infrastructure Adapters |

- **Infrastructure Adapters** 实现基础设施访问，对上只暴露 Infrastructure Ports；业务模块（含 Runtime）**不得直接依赖 PostgreSQL / Redis / RabbitMQ 等底层 SDK**。
- Runtime Ports 与 Infrastructure Ports 是**两套并列的窄接口**，不得互相嵌套或互相实现。
- Runtime Ports 的归属已确认（`backend/src/enterprise_agent/runtime/ports/`）；**Infrastructure Ports 的具体目录结构尚未确认**，实施前按架构基线与 `enterprise-architecture` 的结论落定，**不要自行拍板**。

> Agent Worker 是**跨层边界上的宿主进程**：承担 Runtime 职责（领取、Lease、Heartbeat、状态更新、ACK），并在内部装配调用 Harness 的 `AgentEngine.execute()`。**这不是 Runtime 反向依赖 Harness**，组合发生在 Worker 进程内。Runtime 层的其他模块仍然不得 import Harness。

## 模块开发规范

以下每个模块给出：**职责 / 关键接口 / 状态流转 / 硬约束 / 必测场景**。表中"建议状态"来自基线 §9.1，属可演进集合；扩展状态需走 ADR。

### 1. Session Manager

**职责**：Session 的创建、查询、更新、关闭；会话与 Tenant / User / Task 的关联；会话历史与消息关联；多租户数据隔离。

- **关键接口**：`create_session` / `get_session` / `list_sessions` / `update_session` / `close_session`。
- **状态**：Session 状态集合需明确（活跃 / 已关闭等），并规定关闭后能否继续建 Task。
- **约束**：
  - Session 归属唯一 Tenant + User。**所有查询必须带 `tenant_id`**，禁止跨租户可见。
  - **并发约束**：同一 Session 同一时刻最多一个活动 Run（基线 §9.2）。锁由 `runtime.session_lock` 持久化记录管理，**不得只依赖 Redis Lock**。
  - Session 与 LangGraph `thread_id` 一一对应（基线 §9.1）。
  - Session 关闭语义要明确：关闭是否中断活动 Run、是否允许后续追加消息。
- **必测**：租户隔离（A 租户不可见 B 租户 Session）、Session 锁互斥、关闭后行为、并发创建。

### 2. Task Manager

**职责**：**每次用户提交消息创建一个 Task**（基线 §5.2 / §9.1）；Task 生命周期状态管理；排队、执行、取消、重试；Task 与 Run 的关联；Task 幂等。

- **关键接口**：`create_task` / `get_task` / `transition_task` / `request_cancel` / `list_tasks_by_session`。
- **状态**（基线 §9.1）：`QUEUED` / `RUNNING` / `WAITING_APPROVAL` / `RETRYING` / `SUCCEEDED` / `FAILED` / `CANCEL_REQUESTED` / `CANCELLED`。
- **约束**：
  - **状态迁移必须集中收口**（统一状态转换服务），所有变更经它执行；不得在各处散落 `UPDATE ... SET status`。
  - 每次迁移需校验**合法前驱状态**；非法迁移应抛明确异常而非静默生效。
  - **Task 幂等**：同一用户提交需有业务幂等键（基线 §13.7 / §14.1），重复提交不产生第二个 Task。
  - Task 创建与 Outbox 事件写入**必须同事务**（基线 §14.1 Outbox Pattern）。
  - 状态变更需携带 `tenant_id` 条件。
  - **Task 终态由 Runtime 统一决策**：依据关联 Run 的执行结果与重试策略推进，Run 不得自行改写 Task 终态；多 Run 并存时的具体聚合规则**待确认**（见待确认清单）。
- **必测**：状态机全部合法/非法迁移、幂等重复提交、取消语义（基线 §14.3：未执行直接取消、执行中置 `CANCEL_REQUESTED`、等审批则取消审批并结束）。

### 3. Run Manager

**职责**：每次 Task 执行创建一个 Run；重试时 **Task ID 不变，创建新 Run，`attempt` 递增**；Run 生命周期；Run 与 Worker 的关联；Run 超时、失败、取消、恢复。

- **关键接口**：`create_run` / `get_run` / `transition_run` / `mark_run_lost` / `list_runs_by_task`。
- **状态**（基线 §9.1）：`PENDING` / `RUNNING` / `WAITING_APPROVAL` / `SUCCEEDED` / `FAILED` / `CANCELLED` / `LOST`。
- **约束**：
  - **`(task_id, attempt)` 唯一**（基线 §13.7）。
  - **重复消息不得重复创建 Run**（基线 §14.1、Phase 2 验收）：消费端幂等，靠唯一约束 + 原子条件更新兜底。
  - 一个 Session 同时最多一个活动 Run；不同 Session 可并行。
  - **由 Worker 执行过程发起**的 Run 状态写入必须校验该 Run 的有效 `fencing_token`，防止失效 Worker 覆盖新 Worker 结果（基线 §9.5）。
  - **Run 与 Task 的职责切分**：
    - Run 描述**单次执行尝试**。
    - Task 描述**用户提交的整体任务**。
    - **Task 终态由 Runtime 统一决策**，依据关联 Run 的执行结果及重试策略推进。
    - 多 Run 情况下的具体终态聚合规则**待确认**，不得自行补充聚合算法。
- **必测**：重试 attempt 递增且 Task ID 不变、重复投递不重复建 Run、并发抢占同一 Task 只有一个 Run 胜出、`fencing_token` 过期写入被拒。

### 4. Worker Pool

**覆盖四类 Pool**（基线 §9.3）：Agent Worker Pool / Tool Worker Pool / RAG Worker Pool / Maintenance Worker Pool（任务恢复、超时检测、数据清理）。每个 Pool 独立 RabbitMQ Queue、独立配置（Worker 数量、最大并发、Prefetch、超时、重试次数、死信策略）。

| Pool | 队列 | 进程入口（基线 §18） |
|---|---|---|
| Agent Worker Pool | `agent.queue` | `backend/apps/agent_worker` |
| Tool Worker Pool | `tool.queue` | `backend/apps/tool_worker` |
| RAG Worker Pool | `rag.queue` | `backend/apps/rag_worker` |
| Maintenance Worker Pool | `maintenance.queue` | `backend/apps/maintenance_worker`（**Phase 2 创建**，ADR-0012） |

**职责**：Worker 启动与关闭、RabbitMQ 消费、消息 ACK / NACK、Pool 容量管理、Worker 注册与状态（`runtime.worker`）、横向扩展。

- **启动 / 关闭**：
  - 启动顺序：注册 Worker → 建立 MQ 消费 → 开始 Heartbeat → 置为可服务。
  - 关闭顺序：**停止接新消息 → 等待在途任务收尾或安全中断 → 释放 Lease 与 Session Lock → 取消订阅 → 心跳停止 → Worker 标记下线**。**先停消费再停心跳**，避免在途任务 Lease 提前过期被误判为崩溃。
  - 优雅关闭需有超时上限，超时后强制释放（并接受该 Run 会被 Recovery 判定为 LOST）。
- **ACK / NACK 规则**（关键，容易写错）：
  - 消息**处理成功且状态已落库**后 ACK。
  - **可重试失败**（Worker 崩溃、临时性下游错误）→ NACK + requeue（配合 prefetch 与退避，避免热循环）。
  - **不可重试失败**（参数非法、权限拒绝）→ NACK 到**死信**或标记后 ACK，不得无限 requeue。
  - **处理成功但进程在 ACK 前崩溃** → 消息重投 → **消费端必须幂等**（基线 §14.1）。
  - ACK 与 Checkpoint 都不等于业务 Exactly Once（基线 §9.6）。
- **Outbox**：Task 状态变更与 `runtime.outbox_event` 同事务写入，由 Publisher 投递到 MQ；Outbox 事件有唯一事件 ID（基线 §13.7）。Publisher 重投不得造成重复副作用。
- **横向扩展**（基线 §17.3）：多 Worker 实例靠 MQ 分发 + Session Lock + Lease 竞争，**不依赖单机内存状态**。Worker 无状态化：重启后能凭 PG 状态接管。
- **Agent Worker 特注**：它是**跨层宿主进程**。内部装配 Harness 的 Agent Engine。Worker 对外只做 Runtime 职责（领取、Lease、Heartbeat、状态更新、ACK）+ 调用 Engine 入口；**Harness 的业务逻辑不得写进 Runtime 模块，Runtime 模块也不得被 Worker 反向依赖**。

### 5. Lease、Heartbeat 与 Fencing Token

基线 §9.5 + 边界文档 §6。三者**各管一件事**：

| 机制 | 回答的问题 | 归属 |
|---|---|---|
| Lease | 我此刻**是否持有**执行权 | Runtime（Lease Manager） |
| Heartbeat | 我**是否还活着** | Runtime（Heartbeat Manager） |
| Fencing Token | 我（Worker）发起的写入**是否仍然有效** | Runtime 生成 / 续租 / 校验 |

- **Lease 获取**：Worker 领取任务后获取 Lease；Lease 有 TTL。获取需原子条件更新（PostgreSQL），避免双持有。
- **Lease 续租**：由 Heartbeat 周期触发，随 Heartbeat 一起续约。**续租失败 = 失去执行权**，Worker 必须停止一切有效写入。
- **Heartbeat**：周期性更新 Worker 存活与 Lease 到期时间。Heartbeat 过期 → Scheduler 判定 Worker 崩溃 → 触发 Recovery。
- **Lease 超时检测**：Scheduler 扫描过期 Lease，释放资源并重新分配任务（基线 §9.6）。
- **Fencing Token**：**每次获取执行权时分配递增 token**（基线 §9.5）。
  - **校验范围（Worker 执行过程 vs Runtime 系统操作）**：

    | 写入发起方 | 是否必须携带 Worker Fencing Token |
    |---|---|
    | **Worker 执行过程**发起的关键写入（Run 状态、Task 状态、Checkpoint 引用、AgentEvent 发布等） | **必须**校验对应 Run 的有效 Fencing Token |
    | **用户主动取消 / Scheduler 调度 / Recovery 接管 / 管理员操作**等 Runtime 系统操作 | **不强制**要求携带 Worker Token |

  - Runtime 系统操作通过**对应的 Runtime 状态转换服务、数据库事务条件和必要的操作权限**保证正确性，而非依赖 Worker Token。
  - **不得因此削弱旧 Worker 的写入隔离**：Worker 路径的 token 校验是强制项，任何"系统操作免 token"的豁免都不得延伸到 Worker 发起的写入。
  - 写入方式：**PostgreSQL 原子条件更新**（`WHERE fencing_token = :current`），受影响行数为 0 即判定失效。
  - **校验失败返回明确失败语义**，不静默降级为"忽略写入"（边界文档 §6）。
  - **Harness 只携带和传递 token**（`RuntimeExecutionContext` 内），不实现校验、不做续租。
- **Worker 崩溃处理**：Heartbeat 过期 → Lease 过期 → Recovery 编排：确认旧 Worker 已失去执行权 → 用 token 阻止旧 Worker 写入 → 查最近 Checkpoint → 检查未完成外部业务操作 → 判断可否恢复当前 Run，不能则新建 Run → 更新 Task 状态并重新投递（基线 §9.6 八步）。
- **任务重新分配**：新 Worker 领取时**生成新 token**，旧 token 立即失效。
- **事务边界**：Lease 获取、token 分配、Run 创建必须原子；token 递增需数据库序列或等价机制，不得靠读-改-写。

### 6. Checkpoint Coordinator

**必须区分两个东西**（基线 §5.3 / §9.4，边界文档 §7）：

- **Graph State** —— 由 **LangGraph Postgres Checkpointer** 实际持久化。Coordinator 不碰。
- **Checkpoint 引用** —— 由 **Runtime Checkpoint Coordinator** 维护在 `runtime.execution_checkpoint_ref`，只存关联与执行元数据。

**硬约束**：

- 不重复保存 Graph State；不直接修改 LangGraph Checkpointer 内部表结构。
- **Worker 不直接操作 `execution_checkpoint_ref`**，只经 Runtime 受控接口间接生效。
- **Checkpoint 实际状态一律以 Checkpointer 为准。**

**恢复协调三种情形**：

| 情形 | 处理 |
|---|---|
| Checkpointer 已写入，引用记录缺失 | Runtime 恢复流程**修复引用** |
| 引用存在，Checkpointer 实际状态不存在 | Runtime 恢复流程**识别并处理**，不得据此宣称可恢复 |
| 两者一致 | 以 Checkpointer 状态继续恢复 |

**Resume 定位流程**：以 `run_id` / `task_id` 查引用 → 取 Checkpointer 实际可用的最新 Checkpoint → 校验其可用性与归属 → 决定恢复当前 Run 或创建新 Run。**恢复时允许修复引用元数据**（基线 §5.3）。

**必测**：引用缺失可修复、引用悬空被识别、Resume 定位到正确 Checkpoint、引用表不含 Graph State。

### 7. Event Manager

**归属划分（不得混淆）**：

| 环节 | 归属 | 职责 |
|---|---|---|
| **Event Projector** | **Harness** | 把 LangGraph 原始事件转换成标准 AgentEvent |
| **Event Publisher Port** | Runtime 定义、Harness 依赖 | Harness 发布的标准化事件通道 |
| **Event Manager** | **Runtime** | 事件持久化、`seq` 分配、Redis Pub/Sub 通知 |

- **Runtime 不依赖 LangGraph，也不解析 LangGraph 内部事件结构**。Runtime 只见标准 AgentEvent，不见 LangGraph 原始事件。
- **统一 AgentEvent**（基线 §11.1）：事件类型固定为 `TASK_CREATED` / `TASK_STARTED` / `TASK_COMPLETED` / `TASK_FAILED` / `TASK_CANCELLED` / `EXECUTION_PROGRESS` / `LLM_STARTED` / `LLM_COMPLETED` / `RETRIEVAL_STARTED` / `RETRIEVAL_COMPLETED` / `TOOL_STARTED` / `TOOL_COMPLETED` / `APPROVAL_REQUIRED` / `APPROVAL_COMPLETED` / `MESSAGE_DELTA` / `MESSAGE_COMPLETED` / `ERROR`。
- **发布链路**：Harness 经 Event Projector 标准化 → 经 Runtime Event Publisher Port 发布 → Runtime Event Manager 负责持久化 / `seq` 分配 / Redis 通知。**Harness 不直接写 `runtime.agent_event` 表。**
- **持久化**：`runtime.agent_event` 是**唯一事实来源**。字段含 `id` / `tenant_id` / `session_id` / `task_id` / `run_id` / `seq` / `event_type` / `payload` / `created_at`。唯一约束 `(task_id, seq)`，**每个 Task 内 seq 单调递增**。
- **通知**：Redis Pub/Sub **只负责通知，不负责保存事件**（基线 §11.3）。Redis 丢失通知时，SSE 仍可从 PG 补发。
- **SSE 断线重连**：客户端携带 `Last-Event-ID` → SSE Gateway 按 `seq` 从 PostgreSQL **补发缺失事件** → 再继续接收 Redis 通知（基线 §11.3）。
- **顺序与重复**：`seq` 单调递增保证顺序；重复事件按 `(task_id, seq)` 幂等去重；`MESSAGE_DELTA` 允许批量推送，不逐 Token 落库。
- **多 Worker 场景**：多个 Worker 产生的事件通过 seq 保证 Task 内全局有序；写入需处理并发 seq 分配（唯一约束冲突重试）。
- **安全**：事件中**不暴露模型内部思维链**；敏感数据脱敏（基线 §11.1）。
- **必测**：断线重连补发不丢不重、事件顺序、重复事件幂等、多 Worker 并发写入 seq。

### 8. Scheduler

**职责**：周期扫描与定时任务。

- **扫描项**：RUNNING Task 超时、Worker Heartbeat 过期、Lease 失效、Run 异常中断、Task 是否需要恢复。**扫描依据是 PostgreSQL 中的 Runtime 状态。**
- **与 RabbitMQ 的职责切分**：
  - RabbitMQ 自身负责**未 ACK 消息的重新投递**。
  - Scheduler **不扫描 RabbitMQ 未确认消息**，只根据 PG 中的 Task / Run / Worker / Lease 状态检测异常。
  - **重新投递的消息由 Worker 消费时执行幂等识别与状态校验**（重复投递不得重复建 Run、不得重复执行）。
  - **不新增 RabbitMQ Management API 依赖**。
- **恢复触发**：按基线 §9.6 八步执行。
- **任务重试**：重试时 **Task ID 不变，创建新 Run，`attempt` 递增**（基线 §5.2）。
- **调度幂等**：同一 Task 在同一轮扫描中**只被恢复一次**；多轮扫描不产生重复 Run / 重复投递。靠唯一约束 + 条件更新保证。
- **多 Scheduler 并发竞争**：多个 Scheduler 实例同时扫描时，必须保证**同一任务只被一个 Scheduler 接手**——用 `SELECT ... FOR UPDATE SKIP LOCKED` 或等价原子领取，避免重复恢复。
- **职责边界**：Scheduler 只**编排**恢复动作，具体的 Lease 释放、Run 创建、状态更新由对应 Manager 执行；Scheduler 不直接写业务状态表。

## Runtime 层工程开发规范

1. 优先复用 Matt Pocock Skills 既有工作流（`/tdd`、`/implement`、`/code-review` 等），不重复实现已有能力。
2. 需求不明确时**先澄清**再写代码；文档没规定的地方标记**待确认**，不自行补为既定决策。
3. **先明确模块职责、接口与数据流，再进入实现**（先接口后实现）。
4. 复杂任务先拆分为小任务，保持每步可验证。
5. **TDD**：先写失败测试，再实现，再重构。
6. **不允许为了通过测试而删除或弱化断言**；测试失败如实报告，不得写成"通过"。
7. **不允许随意修改其他模块的代码**；跨模块改动先说明。
8. **不允许未经确认修改数据库结构**——走版本化 SQL 脚本（`scripts/init_db.sql` 及后续版本），不用 `create_all`，不擅自引入 Alembic。
9. **不允许在 Runtime 中实现 Agent Harness 业务逻辑**（推理、工具、审批、知识检索一律不进 Runtime）。
10. **不允许绕过统一 Runtime 接口直接操作其他模块内部状态**——状态变更经统一状态转换服务；Runtime ↔ Harness 交互经 **Runtime Ports**，基础设施访问经 **Infrastructure Ports**。
11. **关键状态流转必须有测试覆盖**（每条合法迁移 + 非法迁移）。
12. **并发、幂等、异常恢复必须有专项测试**，不能只测 happy path。
13. 涉及**数据库事务、消息投递、Worker 崩溃恢复**时，必须显式考虑**故障窗口**：
    - 写库成功、发消息失败（→ Outbox 补偿）
    - 消息已发、处理成功、ACK 前崩溃（→ 重投 + 消费端幂等）
    - Lease 过期瞬间旧 Worker 仍在写（→ Fencing Token 拦截）
    - Checkpointer 写入成功、引用写入失败（→ 恢复流程修复引用）
    - Task 已置终态、消息仍在队列（→ 消费端识别终态并安全 ACK）
14. 所有状态变更**必须考虑多租户隔离和权限边界**：条件带 `tenant_id`；Runtime 不做业务授权，但也不得成为绕过授权的路径。
15. **不允许把 Redis 当作关键 Runtime 状态的唯一事实来源**——任务、审批、消息历史、Checkpoint 的事实来源是 PostgreSQL；Redis 仅用于缓存、Pub/Sub、限流、加速锁。

**补充（来自架构基线）**：

- Runtime 层模块**不得直接依赖底层存储 SDK**（PG / Redis / MQ 客户端），统一走 Infrastructure 层封装：业务模块依赖 **Infrastructure Ports**，由 **Infrastructure Adapters** 实现基础设施访问。
- Worker 数量、并发、Prefetch、超时、重试、死信策略**按 Pool 独立配置**，不写死在代码里。
- 第一阶段**不引入**新基础设施（额外 MQ / 缓存系统、Kubernetes、微服务拆分）。

## 开发工作流（按序执行）

1. **读基线与 CLAUDE.md** —— 定位相关章节（§2.5 / §9 / §11 / §13 / §14 / §17.3 / Phase 2）。
2. **归类模块** —— 明确本次任务属于 Session / Task / Run / Worker Pool / Lease / Checkpoint / Event / Scheduler 中的哪一个或哪几个。
3. **检查现有代码与接口** —— 确认是否已有可复用实现，避免重复造轮子；确认 Ports 边界。
4. **梳理状态流转、数据依赖、异常场景** —— 画出状态机，列出故障窗口。
5. **定义接口与数据模型** —— 方法签名、状态集合、表与索引（含 `tenant_id`、`(task_id, attempt)`、`(task_id, seq)` 等约束）。
6. **编写测试用例** —— 先失败测试，覆盖合法/非法迁移、并发、幂等、崩溃恢复。
7. **实现最小可用功能** —— 不超出本任务范围，不预留无用抽象。
8. **执行测试** —— 先跑**与本次改动直接相关的最小充分测试集**；改动面大 / 跨模块 / 发布前才跑全量，且跑前说明代价。**未跑的必须写"未跑"。**
9. **检查并发、幂等与故障恢复** —— 对照上文"故障窗口"清单逐条过。
10. **执行代码审查** —— 用 `/code-review`，并对照本 Skill 末尾自查清单。
11. **更新开发文档** —— 架构相关变更同步 `CLAUDE.md` / `docs/architecture/` / `docs/adr/`；涉及 Phase 验收口径同步 `docs/development/`。`docs/adr/` 已建立，后续 ADR 按需增加；**改动若与既有 ADR 冲突，必须显式提出，不得静默覆盖**。

## 测试规范

**必测类型**：

| 类型 | 覆盖 |
|---|---|
| 单元测试 | 状态机、幂等键、seq 分配、token 比对等纯逻辑 |
| 数据库集成测试 | 事务、原子条件更新、唯一约束、`FOR UPDATE SKIP LOCKED` |
| RabbitMQ 集成测试 | 消费、ACK / NACK / requeue / 死信、重复投递 |
| Redis 集成测试 | Pub/Sub 通知、缓存失效（**不作为状态事实来源**） |
| 多租户隔离测试 | 跨租户读写全部被拒 |
| 并发竞争测试 | Session 锁互斥、同一 Task 只有一个 Run 胜出、多 Scheduler 不重复恢复 |
| 幂等测试 | 重复消息不重复建 Run / 不重复执行 |
| Worker 崩溃恢复测试 | 崩溃 → Heartbeat 过期 → Lease 过期 → Recovery 重分配 |
| Lease 过期测试 | 过期 Lease 不可续租，任务被重新分配 |
| Fencing Token 测试 | Worker 写入路径旧 token 被拒且返回明确失败语义；Runtime 系统操作路径（取消 / 调度 / Recovery）仍正确生效 |
| SSE 断线重连测试 | `Last-Event-ID` 补发不丢不重 |
| Checkpoint 恢复测试 | 引用缺失可修复、引用悬空被识别、Resume 定位正确 |

**要求**：

- 优先单元测试；数据库 / Redis / RabbitMQ 需要集成测试。
- Runtime **必须**覆盖并发、幂等、故障恢复场景（`CLAUDE.md` §6.4）。
- 用**项目已有** Python 测试技术栈（pytest + pytest-asyncio 等，以仓库实际落地的依赖为准；dev 依赖组已落地，见 `CLAUDE.md` §11）；**不为本 Skill 引入新依赖**。
- 核心业务逻辑 TDD。
- 不为"看起来完整"跑全量回归；跑之前先说明代价并征询。

## 与其他 Skills 的协作

本 Skill **只补 Runtime 专项开发规范**，不重复实现下列 Skill 的功能：

| Skill | 关系 |
|---|---|
| `enterprise-architecture` | 负责架构边界、依赖方向、技术选型裁决。**Runtime 设计结论必须过一遍它的边界清单。** |
| `/grill-me` | 需求澄清 |
| `/grill-with-docs` | 基于文档澄清需求与领域建模 |
| `/to-spec` | 产出技术规格 |
| `/to-tickets` | 拆分实施任务 |
| `/tdd` | 测试驱动实现 |
| `/implement` / `/implement-spec` | 执行实现 |
| `/code-review` | 代码审查 |
| `/diagnosing-bugs` | 故障排查 |

推荐组合：模糊需求 → `/grill-with-docs` → `/to-spec` → `/to-tickets` → 实现时用本 Skill 约束 + `/tdd` → 交付前 `/code-review`。

## 交付前自查清单

- [ ] 模块归属正确：功能落在 Runtime 而非 Harness / Application。
- [ ] Runtime 模块**未 import** Harness 实现类；Harness 侧只依赖 **Runtime Ports**。
- [ ] 未把 Infrastructure 相关接口塞进 `runtime/ports/`；Runtime 经 Infrastructure Ports 访问底层设施，未直接依赖 PG / Redis / MQ SDK。
- [ ] 状态迁移经**统一状态转换服务**，非法迁移被拒。
- [ ] **Worker 执行过程发起的关键写入**校验了对应 Run 的有效 `fencing_token`，失效写入返回明确失败语义；Runtime 系统操作未误用 Worker Token 豁免削弱旧 Worker 隔离。
- [ ] Task/Run/Session 状态**未混入** LangGraph State。
- [ ] 消息处理有幂等：重复投递不重复建 Run、不重复执行。
- [ ] ACK / NACK / 死信策略按可重试性区分，无无限 requeue。
- [ ] Task 状态变更与 Outbox 同事务。
- [ ] Redis 未被用作关键状态事实来源；Session 锁不只靠 Redis。
- [ ] 事件落 PG，`seq` 单调递增且有唯一约束；SSE 支持 `Last-Event-ID` 补发。
- [ ] Event Projector 归属 Harness；Runtime 不依赖 LangGraph、不解析 LangGraph 内部事件结构；Harness 未直接写事件表。
- [ ] Scheduler 只依据 PG 状态扫描异常；未扫描 RabbitMQ 未确认消息，未引入 RabbitMQ Management API 依赖。
- [ ] Checkpoint 引用与 Graph State 分离；Worker 未直接操作 `execution_checkpoint_ref`。
- [ ] 故障窗口逐条检查过（见规范第 13 条）。
- [ ] 多租户条件（`tenant_id`）覆盖所有读写路径。
- [ ] 并发 / 幂等 / 崩溃恢复测试已写并通过；未跑的用例如实标注。
- [ ] 无新增第三方依赖、无未确认的数据库结构改动。

## 尚未明确的技术问题（待确认，不得自行拍板）

以下为架构基线未规定、需要在实施时向用户确认的点。**确认前按"标记待确认"处理，不写入既定设计**：

1. **Session 状态的完整状态集合** —— 基线只定义 Task / Run 状态，Session 仅有生命周期描述。
2. **Task 状态机的完整迁移表** —— 基线给出状态枚举，未给出逐条合法迁移与触发者。
3. **Session 关闭语义** —— 是否中断活动 Run、是否允许关闭后追加消息。
4. **`runtime.agent_message` 与 Session / Task 的归属关系** —— 消息是否独立于 Task 生命周期。
5. **Lease TTL 与 Heartbeat 间隔的具体数值** —— 需与 RabbitMQ 心跳、Worker 优雅停机时长对齐。
6. **Session Lock 与 Lease 的粒度关系** —— Session Lock 是否即由 Lease 实现，还是两套独立机制。
7. **`fencing_token` 的存储与递增机制** —— 单调递增序列 vs 行版本号。
8. **Outbox Publisher 的运行形态** —— 独立进程、Scheduler 附带，还是 Maintenance Worker 内执行。
9. **Task 多 Run 终态聚合的具体规则** —— Task 终态由 Runtime 依据关联 Run 的执行结果与重试策略统一决策已确认，但多 Run 并存时的具体聚合算法（如最后一次 Run 失败但前序成功如何判定）尚未确认，不得自行补充。
10. **AgentEvent 的 `seq` 跨 Worker 分配方式** —— 数据库序列、乐观锁重试，还是按 Run 分段再合并。
11. **Tool Worker / RAG Worker 与 Agent Runtime 的共享范围** —— 是否复用同一套 Session/Task/Run 状态，还是独立任务模型。
12. **Recovery 与 Scheduler 的职责重叠** —— 基线同时列出 Recovery Manager 与 Scheduler 扫描项，需明确谁主导。
13. **Task 业务幂等键的生成规则与来源** —— 前端提供还是服务端基于内容派生。
14. **Concurrency Limiter 的模块位置** —— 基线 §2.5 列出该模块，基线 §18 的 `runtime/` 目录树未为其单列子目录；放在 `runtime/` 下哪个位置（独立子目录或并入现有 Manager）**尚未确认**，不得自行拍板。
