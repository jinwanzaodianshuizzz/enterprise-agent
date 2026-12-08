# Phase 2.0a —— Runtime 编排内核 Spec

> 状态：**待实施**。
> 票据拆分：[phase-2.0a-runtime-orchestration-tickets.md](./phase-2.0a-runtime-orchestration-tickets.md)（EA-2A0-T01 ~ T09）。
> 决策留痕：[ADR-0032](../adr/0032-runtime-orchestration-state-and-concurrency-contract.md)（本阶段新增）。
> 关联阶段：Phase 1.0（Agent 核心执行运行时）、Phase 0.5C-01（ORM 映射与 Repository）、Phase 0.5F-01（配置管理）。
> 关联 ADR：ADR-0023（ORM 映射与 Repository）、ADR-0026（Agent 核心执行运行时）、ADR-0029（Phase 2 切片规划与关键选型）、ADR-0030（`CLAUDE.md` §7 职责边界）、ADR-0031（ADR 粒度阶梯）；**本阶段新增 ADR-0032**（见 §14 D17）。
> 基线依据：《Enterprise Agent V2.0 架构与实现设计文档》§2.5 / §9.1 / §9.2 / §9.4 / §9.5 / §9.6 / §13.4 / §13.7 / §14.1 / §19（Phase 2）；`docs/architecture/agent-harness-runtime-boundary.md` §3。
>
> **章节索引**：§1 背景与目标 · §2 工程现状核对 · §3 用户故事 · §4 术语澄清与分层落位 · §5 模块职责与边界 · §6 核心组件与关系 · §7 状态机设计 · §8 Session 互斥与 `session_lock` · §9 Manager 设计 · §10 幂等设计 · §11 Runtime Ports 设计 · §12 RuntimeExecutionContext · §13 Checkpoint Coordinator · §14 实施决策清单 · §15 测试策略与验收标准 · §16 明确不在本阶段范围内的内容 · §17 交付物清单 · §18 Further Notes。

---

## 1. 背景与目标

### 1.1 问题陈述（用户视角）

工程在 Phase 1.0 之后有了一条**能跑通一次 Agent 执行**的链路（`POST /api/v1/agent/execute` → `AgentEngine` → LangGraph → 模型），但那是一条**没有记忆、没有账本、没有并发约束**的链路：

- 每一次执行都是**执行完即弃** —— 没有 Session（这段对话是谁在聊）、没有 Task（用户提交了什么事）、没有 Run（这次执行尝试是什么）。
- `runtime/` 下 8 张表的 ORM 与 Repository 早在 Phase 0.5C-01 就落地了，但它们**从没有任何调用方** —— `runtime/` 下**零 Manager、零 Service、零状态机**，全仓对 `runtime.*` 的 import 只有测试。
- `runtime/ports/` 是一个**只有 docstring 的空壳** —— 架构上「Harness ↔ Runtime 只能经 Ports 单向交互」这条规则目前**没有承载物**，也就没有可被守护的东西。
- 「同一 Session 同一时刻只允许一个活动 Run」（基线 §9.2）这条**硬性并发约束**在代码里**零体现** —— `runtime.session_lock` 的 DDL 建好了（含部分唯一索引），但**没有 ORM、没有 Repository、没有任何一行代码**用它。
- Task 与 Run 的状态**可以被任意改写** —— 现有 `update_status(from_status, to_status)` 只比对 `from_status`，任何调用方都能把 `SUCCEEDED` 改成 `RUNNING`，只要参数填对。

于是 Phase 2 的第一个切片面对的是三个具体困境：

1. **想加状态机，不知道合法迁移是什么** —— 基线 §9.1 只给了 Task 8 状态、Run 7 状态的**集合**，用的是「建议状态」措辞，**没有给迁移图**。没有迁移表，状态机就是一句口号。
2. **想实现 Session 互斥，不知道怎么落** —— 部分唯一索引 `UNIQUE (session_id) WHERE released_at IS NULL` 是裁决好的（ADR-0019 §三），但「抢不到锁怎么办」「过期锁能不能抢」「抢占时怎么防止旧 Worker 还在写」全都没有答案。
3. **想保证「重复消息不重复创建 Run」，不知道幂等键放哪** —— `agent_task` 表**没有**业务幂等键列，`outbox_event` 也只有主键、没有业务幂等约束（ADR-0029 §D1 已把这两处标为缺口）。

### 1.2 目标

本切片交付 **Runtime 编排内核** —— 一个**不依赖 RabbitMQ、不依赖 Redis、不依赖 Checkpointer**、纯 PostgreSQL 的编排层，让「Session / Task / Run 的状态正确性」从**只有表**变成**有契约、有状态机、有并发约束、有测试**：

| # | 目标 | 对应基线验收 |
|---|---|---|
| G1 | Task / Run 状态**有集中收口的迁移表**，非法迁移明确失败 | Session、Task、Run 状态正确 |
| G2 | 「同一 Session 只允许一个活动 Run」**由数据库约束 + Runtime 语义共同保证** | 同一 Session 不会出现并行活动 Run |
| G3 | 「重复消息不重复创建 Run」**下沉为幂等接口**并在切片内可验证 | 重复消息不会重复创建 Run |
| G4 | `runtime/ports/` 从空壳变成**有协议、有 DTO、有实现体**的窄接口通道 | — |
| G5 | `runtime.session_lock` 补齐 ORM 与 Repository | — |

**本切片不承担**基线 Phase 2 的另外三条验收（Worker 重启恢复任务 → 切片 D；SSE 断线重连 → 切片 C；前端可观察流式与中断 → 切片 C），也不承担任何消息投递、Worker 进程、SSE、恢复扫描。

### 1.3 目标之外

- **不做消息队列** —— `aio-pika` 不引入，Outbox Publisher 不实现（切片 B）。
- **不做 Checkpointer 接入** —— `langgraph-checkpoint-postgres` 不引入（切片 C）。
- **不做 Worker 进程与 Lease** —— Lease / Heartbeat / Fencing Token 的**写入路径**属切片 B；本切片只在 `session_lock` 上使用 `fencing_token`（§8.4）。
- **不做 SSE / Event Manager 实现** —— 本切片只定义 `EventPort` 协议，实现体在切片 C（§11.3）。
- **不改数据库 Schema** —— 41 张表的 DDL 已定，本切片不新增列、不改约束（§14 D2）。
- **不改 `ExecutionContext`** —— 它那三个被丢弃的 ID 字段本切片不动（§14 D15）。

---

## 2. 工程现状核对

### 2.1 已具备且可直接复用的资产

| 资产 | 位置 | 本切片怎么用 |
|---|---|---|
| 8 张 `runtime.*` 表的 ORM 映射 | `runtime/{session,task,run,worker,outbox,event,checkpoint}/models.py` | 直接复用，只补 `session_lock`（§8.1） |
| 8 个 Repository（含**条件更新 + 受影响行数判定**的原子原语） | 同上 `repository.py` | Manager 的全部写操作基于它们（§2.2） |
| `runtime.agent_run` 的 `(task_id, attempt)` **唯一约束** | ORM + DDL 双重落地 | 「重复消息不重复创建 Run」的数据库兜底（§10） |
| `runtime.session_lock` 的**部分唯一索引** | `scripts/sql/V0001__initial_schema.sql` | Session 互斥的数据库兜底（§8.2） |
| `runtime.fencing_token_seq` **全局序列** | 同上 | `session_lock` 抢占时分配 `fencing_token`（§8.4） |
| `runtime.execution_checkpoint_ref` 的 ORM + Repository | `runtime/checkpoint/` | Checkpoint Coordinator 的引用维护底座（§13） |
| 通用 Repository 基类与 `affected_rows` | `infrastructure/database/repository.py` | 条件更新成败判定的**唯一**入口 |
| ORM ↔ DDL 一致性守护 | `tests/integration/database/orm_guard.py` | 新增 `session_lock` 映射后自动纳入比对 |
| 集成测试三重隔离（独立临时库 / 事务回滚 / 独立库） | `tests/integration/database/conftest.py`、`orm_fixtures.py` | 新增集成测试直接复用 |
| `apps/assembly.py` 的 `DatabaseSessionProvider` | `apps/assembly.py` | Runtime 组件装配的落点（§9.4） |
| `shared/exceptions/` 的 `EnterpriseAgentError` | `shared/exceptions/` | Runtime 领域异常的基类（§9.5） |

### 2.2 当前**不存在**的能力（现状确认）

| 缺口 | 现状 | 本切片补 |
|---|---|---|
| **状态机** | 只有 `update_status(from_status, to_status)` 的行级条件更新，**无迁移表、无集中收口** | §7 |
| **Manager 层** | `runtime/` 下只有 `models.py` + `repository.py` 两种角色，**零 service / manager** | §9 |
| **`runtime.session_lock` 映射** | DDL 已建（含 2 个索引），**无 ORM、无 Repository**；`application/orm_registry.py` 的 13 张表清单里没有它 | §8.1 |
| **Runtime Ports** | `runtime/ports/` **只有 `__init__.py` 的 docstring**，零个 Protocol；`harness/` 对 `runtime.*` **零 import** | §11 |
| **`RuntimeExecutionContext`** | **不存在**（CLAUDE.md §5.9 定义了字段集，Phase 1.0 §13.3 D3 明确后置到 Phase 2） | §12 |
| **Checkpoint Coordinator** | 只有 `CheckpointRefRepository`（3 个方法），**无 Coordinator** | §13 |
| **幂等创建 Run** | `RunRepository.create` docstring 明写「**不做预检**」，重复插入直接撞约束抛 `IntegrityError` | §10 |
| **Runtime 领域异常** | `shared/exceptions/` 只有 `EnterpriseAgentError` 与 `ResourceNotFoundError` | §9.5 |

### 2.3 事实核对（与既有文档的出入）

| # | 出入 | 处置 |
|---|---|---|
| F1 | ADR-0029 与 `docs/development/README.md` 均称「已有 **17 个**数据层原子原语」。实测：8 个 Repository 的**自有 public async 方法共 28 个**（含 `create` / `list_*` / `append`），加基类继承的 `find_by_id` / `get_by_id` 是 44 个，加模块级 `next_fencing_token` 是 45 个 —— **17 对不上任何口径** | 本规格 §2.4 重新锚定真实清单；两份文档**加勘误**（§14 D18） |
| F2 | `runtime/ports/__init__.py` 的 docstring 列出的内部模块含 `scheduler` / `lease` / `recovery` —— 这三个子包**不存在**（Lease 逻辑寄生在 `worker/repository.py`） | 本切片不建这三个子包；docstring 的规划清单**不动**（它描述的是规划态，修改会误导后续阶段） |
| F3 | `session_lock.fencing_token` 在 DDL 里**可空、无 DEFAULT**，而 `worker_lease.fencing_token` 是 `NOT NULL` | 切片 A 映射时按 DDL 原样可空（§8.1）；写入时由应用层赋值的语义在 §8.4 明确 |
| F4 | `RunRepository.update_status` **不带 `tenant_id` 条件**，而 `TaskRepository.update_status` 带 | 本切片**不动**这两个 Repository 的签名；Manager 层在调用前完成租户校验（§9.3） |
| F5 | `EventRepository.next_seq` 是**读-改-写**（docstring 已标注前提），并发下靠 `(task_id, seq)` 唯一约束兜底失败 | 本切片**不碰** Event（实现体在切片 C）；§11.3 记录该风险随实现体一并处理 |
| F6 | ORM ↔ DDL 守护**只做单向断言**（「库里有、ORM 未映射」不失败） | 本切片新增 `session_lock` 映射后，它**必须**逐字对上 DDL（含约束名 `session_lock_pkey` / `session_lock_*_fkey`） |

### 2.4 可复用的数据层原子原语（重新锚定的真实清单）

**写类**（`create` / `append`）：`SessionRepository.create`、`TaskRepository.create`、`RunRepository.create`、`WorkerRepository.create`、`WorkerLeaseRepository.create`、`OutboxRepository.append`、`EventRepository.append`、`CheckpointRefRepository.create` —— **8 个**。

**条件更新类**（返回 `bool`，由**受影响行数**判定成败）：`TaskRepository.claim_queued`、`TaskRepository.update_status`、`RunRepository.update_status`、`WorkerRepository.heartbeat`、`WorkerRepository.update_status`、`WorkerLeaseRepository.renew`、`WorkerLeaseRepository.release`、`OutboxRepository.mark_published`、`OutboxRepository.mark_failed` —— **9 个**。

**序列取值类**：`next_fencing_token`（`SELECT nextval('runtime.fencing_token_seq')`）—— **1 个**。

**查询类**：`SessionRepository.find_by_thread_id`、`TaskRepository.list_by_session`、`RunRepository.list_by_task`、`WorkerRepository.find_by_instance_id`、`WorkerLeaseRepository.list_active_by_worker`、`OutboxRepository.list_pending`、`EventRepository.list_by_task`、`EventRepository.list_by_session`、`CheckpointRefRepository.list_by_run`、`CheckpointRefRepository.find_by_checkpoint` —— **10 个**。

**读-改-写类**（有并发前提）：`EventRepository.next_seq` —— **1 个**。

**合计 29 个原子原语** = **28 个 Repository 自有 public async 方法**
（写类 8 + 条件更新类 9 + 查询类 10 + 读-改-写类 1）
+ **1 个模块级函数** `next_fencing_token`。
另有基类继承的 `find_by_id` / `get_by_id` 各 8 个，**不计入**。

> **口径澄清（2026-12-05）**：本清单初稿写「合计 **29 个自有方法**」——
> 但 29 里含模块级函数 `next_fencing_token`，它**不是任何 Repository 的方法**。
> **统一口径**：
> - 「**自有方法**」= **28 个**（8 个 Repository 上的 public async 方法）；
> - 「**原子原语**」= **29 个**（28 个方法 + 1 个模块级序列取值函数）。
>
> ADR-0029 与台账的勘误块、票据 §五 裁决 24 一律用「**28 个自有方法**」这一口径。

> 本清单是「切片 A 建在什么之上」的**事实基准**。ADR-0029 与台账里的「17 个」是估计值，与代码对不上 —— 按 ADR-0031 D2 的「副本即删除」原则，这类事实陈述必须勘误而不是各写各的（§14 D18）。

---

## 3. 用户故事

**US-01 · 切片开发者**：作为切片 A 的实现者，我希望 Session / Task / Run 的状态变更有**唯一收口的地方**，以便我不必在每个调用点都重新判断「这个迁移合法吗」。

**US-02 · 切片开发者**：作为切片 A 的实现者，我希望知道**哪些状态迁移是合法的**，以便我能写出状态机而不是靠直觉改状态。

**US-03 · 切片开发者**：作为切片 A 的实现者，我希望 `session_lock` 的语义（获取 / 抢占 / 释放）是**明确且可测的**，以便我能证明「同一 Session 不会并行活动 Run」。

**US-04 · 切片 B 的开发者**：作为下一切片的开发者，我希望现在就有**幂等的 Run 创建接口**，以便 MQ 消费端重复投递时能直接复用，而不必回头改切片 A 的接口。

**US-05 · 切片 C 的开发者**：作为下一切片的开发者，我希望 `runtime/ports/` 里**已经有 Harness 要用的协议与 DTO**，以便我接入 Checkpointer 与 AgentEvent 时不必重新设计跨层边界。

**US-06 · 切片 B 的开发者**：作为下一切片的开发者，我希望 Runtime 组件**能在组合层被装配起来**，以便 Worker 进程启动时能把它们注入 Harness。

**US-07 · 安全审查者**：作为安全审查者，我希望**非法状态迁移明确失败**而不是静默生效，以便状态表不会积累出「既不是成功也不是失败」的中间态。

**US-08 · 测试开发者**：作为测试开发者，我希望**并发断言有现成的多连接夹具**，以便我写不出「顺序调用假装并发」这种证伪不了的测试。

---

## 4. 术语澄清与分层落位

### 4.1 「切片 A」这个名字

「Phase 2.0a」指的是 **Phase 2 的第一个切片**，不是「Phase 2.0 的子版本」。切片划分见 ADR-0029 §D1。

### 4.2 其它易混术语

| 术语 | 含义 | 不是 |
|---|---|---|
| **Manager** | Runtime 层对某个领域实体的**状态与生命周期编排**单元 | 不是 Repository（数据映射），不是 Service（Application 层的用例编排） |
| **状态机 / 迁移表** | 「某状态允许迁到哪些状态」的**纯逻辑表 + 校验** | 不是 SQL CHECK 约束（那管取值域，不管迁移） |
| **活动 Run** | 一个 Session 下**当前未终结**的 Run | 不是「最近创建的 Run」 |
| **幂等创建** | 同一业务键重复请求，**返回既有结果**而非报错 | 不是「预检存在就跳过」（有竞态窗口） |
| **Session 锁** | `runtime.session_lock` 的一行记录，由部分唯一索引保证一 Session 至多一条 | 不是 Redis 锁（基线 §9.2 明确不能只依赖 Redis） |
| **过期锁** | `expires_at < now()` 且 `released_at IS NULL` 的锁 | 不是「已释放的锁」 |
| **抢占** | 用条件 UPDATE 把**过期锁**的持有者改写为新持有者 | 不是「无条件覆盖」（那是把并发安全打开了） |

### 4.3 与 Phase 1.2「Session 最小持久化」的边界

ADR-0027 D2 已裁决：**Phase 1.2 只做「建立并持久化会话」**，**不含** Session 并发约束、`session_lock` 互斥语义、Session Manager 状态机 —— 那些属 Phase 2 的 Runtime。

因此二者**不重叠**：

| | Phase 1.2 | 本切片 |
|---|---|---|
| 建立 `runtime.agent_session` 行 | ✅ | 复用其仓储能力 |
| `thread_id` ↔ `session_id` 一一对应 | ✅ | 复用 |
| `session_lock` 互斥 | ❌ | ✅ |
| Session Manager 状态机 | ❌ | ✅（见 §9.2：Session 无 `status` 列，管理的是**锁**而非状态） |
| 依赖 | IAM 登录（Phase 1.1） | **无外部依赖** |

**排期含义**：本切片**不依赖** Phase 1.1 / 1.2，可独立实施；Phase 1.2 可在本切片之后随时落地（它只用到本切片建好的 `SessionRepository`）。

### 4.4 分层落位

| 组件 | 落位 | 理由 |
|---|---|---|
| Manager / 状态机 / `session_lock` Repository | `runtime/` 各域子包 | Runtime 层职责（基线 §2.5） |
| Ports 协议与 DTO | `runtime/ports/` | CLAUDE.md §5.9「Runtime 窄接口统一定义于此」 |
| `RuntimeExecutionContext` | `shared/` | 跨层数据契约，Harness 与 Runtime 双方都用（§12.1） |
| Runtime 领域异常 | `runtime/errors.py` | Runtime 语义，不跨层（§9.5） |
| 装配 | `apps/assembly.py` | 组合层（CLAUDE.md §5.9「Worker 在组合层完成依赖注入」） |

---

## 5. 模块职责与边界

### 5.1 本阶段新增 / 变更的模块清单

| 模块 | 动作 | 说明 |
|---|---|---|
| `runtime/session/manager.py` | 新增 | `SessionManager` |
| `runtime/session/lock_repository.py` | 新增 | `SessionLockRepository`（§8.1） |
| `runtime/session/models.py` | 变更 | 新增 `SessionLock` ORM 模型（§8.1） |
| `runtime/task/manager.py` | 新增 | `TaskManager` |
| `runtime/task/status_machine.py` | 新增 | Task 迁移表与校验 |
| `runtime/run/manager.py` | 新增 | `RunManager` |
| `runtime/run/status_machine.py` | 新增 | Run 迁移表与校验 |
| `runtime/errors.py` | 新增 | Runtime 领域异常 |
| `runtime/ports/checkpoint_port.py` | 新增 | `CheckpointRefPort` 协议 + DTO |
| `runtime/ports/event_port.py` | 新增 | `EventPort` 协议 + DTO |
| `runtime/checkpoint/coordinator.py` | 新增 | `CheckpointCoordinator`（引用维护与查询） |
| `shared/runtime_execution_context.py` | 新增 | `RuntimeExecutionContext` |
| `apps/assembly.py` | 变更 | 提供 Runtime 组件的装配入口 |
| `application/orm_registry.py` | 变更 | 登记 `runtime.session_lock`（13 → **14** 张表） |

### 5.2 Runtime 做什么、不做什么

| 事项 | 本阶段答案 |
|---|---|
| Session / Task / Run 状态流转 | **Runtime**（本切片全部交付） |
| Session 并发约束（同一 Session 一个活动 Run） | **Runtime**（本切片全部交付） |
| Checkpoint 引用维护 | **Runtime Checkpoint Coordinator**（引用维护 + 查询交付；恢复协调挂账切片 C） |
| AgentEvent 发布 | **Runtime Event Manager** —— 本切片**只定义 Ports 协议**，实现体在切片 C |
| RabbitMQ 消费与 ACK、Worker 生命周期、Lease | **切片 B** |
| 状态持久化 | **Runtime**（PostgreSQL 是唯一事实来源） |

### 5.3 Harness 做什么、不做什么

本切片**Harness 侧零改动**。原因：`harness/` 与 `runtime/` 的交互在切片 C 才第一次发生（切 RabbitMQ → Worker → Engine → Checkpointer / Event）。本切片只**定义** Ports 协议，**不建立** `harness/` → `runtime/` 的 import —— 那会先于真实使用方产生一批无法验证的耦合。

### 5.4 Integration 层

零改动。本切片无任何外部协议、SDK、客户端。

### 5.5 Application 层

**零端点新增**（§14 D14）。Application 层现有的 `POST /agent/execute` 是**同步执行**路径，不触碰 Session / Task / Run。

---

## 6. 核心组件与关系

### 6.1 组件关系图

```text
┌─────────────────────────────────────────────────────────────┐
│ 组合层 apps/assembly.py                                     │
│   DatabaseSessionProvider（已有）+ Runtime 组件装配（新增）  │
└───────────────┬─────────────────────────────────────────────┘
                │ 注入
                ▼
┌─────────────────────────────────────────────────────────────┐
│ Runtime 层 runtime/                                         │
│                                                             │
│  ports/                     ← Harness 的唯一依赖通道        │
│    checkpoint_port.py   (CheckpointRefPort 协议 + DTO)       │
│    event_port.py        (EventPort 协议 + DTO)              │
│         ▲                                                 │
│         │ 实现                                             │
│  checkpoint/coordinator.py  (CheckpointCoordinator)          │
│                                                             │
│  session/manager.py    (SessionManager)                     │
│  task/manager.py       (TaskManager)  ← task/status_machine  │
│  run/manager.py        (RunManager)   ← run/status_machine   │
│  errors.py             (Runtime 领域异常)                    │
│                                                             │
│  {session,task,run}/repository.py（已有 + session_lock 补充）│
└───────────────┬─────────────────────────────────────────────┘
                │
                ▼
┌─────────────────────────────────────────────────────────────┐
│ Infrastructure 层 infrastructure/database/                  │
│   PostgreSQL（唯一事实来源）                                │
└─────────────────────────────────────────────────────────────┘
```

### 6.2 组件职责一句话表

| 组件 | 一句话职责 |
|---|---|
| `SessionManager` | 建会话；**持有 Session 锁**（获取 / 续约 / 释放 / 抢占过期锁） |
| `TaskManager` | 建任务；按状态机推进 Task 状态；抢占排队中的 Task |
| `RunManager` | **幂等**建 Run；按状态机推进 Run 状态 |
| `status_machine`（各域） | 该域的**合法迁移表**与迁移前校验 —— **纯逻辑，无 IO** |
| `CheckpointCoordinator` | 维护与查询 Run ↔ Checkpoint 的**引用关系**（不含 Graph State） |
| `runtime/ports/*` | Harness → Runtime 的**窄接口**协议与 DTO |
| `RuntimeExecutionContext` | 一次执行的**运行时标识**（`task_id` / `run_id` / `attempt` / `fencing_token`） |

### 6.3 为什么状态机要独立成文件

迁移表是**纯逻辑**（无 IO、无 ORM），独立成 `status_machine.py` 有三个好处：①能被纯函数单测覆盖，不需要数据库；②Manager 与调用方都只有一个依赖点，不会各写一份判断；③「合法前驱」这张表**可被直接读** —— 将来写文档、画图、做审计都有唯一依据。

---

## 7. 状态机设计

### 7.1 为什么必须集中收口

现状：`TaskRepository.update_status(session, tenant_id, task_id, *, from_status, to_status, ...)` 与 `RunRepository.update_status(...)` 都是**行级条件更新** —— `WHERE status = from_status`，受影响行数判成败。这防的是**并发覆盖**，不防**非法迁移**：调用方把 `from_status` 填成 `SUCCEEDED`、`to_status` 填成 `RUNNING`，SQL 照样执行成功。

基线 §9.1 把状态集合标注为「**建议**状态」—— 那说的是**取值集合可演进**，不等于「迁移可以随意」。状态合法性属于 Runtime 的职责（基线 §2.5「Runtime 负责任务生命周期、并发调度、状态持久化」），不是每个调用方的自觉。

**本切片的处置**：所有状态变更**必须**经 `status_machine` 校验合法前驱；非法迁移抛 `InvalidStateTransitionError`（§9.5），**不静默生效**。

### 7.2 Task 迁移表

| from | 允许的 to | 语义说明 |
|---|---|---|
| `QUEUED` | `RUNNING` / `CANCEL_REQUESTED` / `FAILED` | 被 Worker 抢占；或排队期间被取消；或直接失败 |
| `RUNNING` | `WAITING_APPROVAL` / `SUCCEEDED` / `FAILED` / `CANCEL_REQUESTED` / `RETRYING` | 进入审批等待；执行终态；取消请求；转入重试 |
| `WAITING_APPROVAL` | `RUNNING` / `SUCCEEDED` / `FAILED` / `CANCEL_REQUESTED` | 审批通过后继续执行；审批期间终态 |
| `RETRYING` | `QUEUED` / `FAILED` / `CANCEL_REQUESTED` | 重新排队（**attempt 递增、Task ID 不变**，基线 §9.1）；重试放弃；重试期间取消 |
| `CANCEL_REQUESTED` | `CANCELLED` / `SUCCEEDED` / `FAILED` | 取消完成；**取消指令到达时执行已实际完成**；取消前置失败 |
| `SUCCEEDED` | —— | **终态** |
| `FAILED` | —— | **终态** |
| `CANCELLED` | —— | **终态** |

**终态不可回** —— 一旦 Task 进入 `SUCCEEDED` / `FAILED` / `CANCELLED`，**永不可回**。即使随后发现执行出错，也只能**另建 Task**，不能把终态改回去。依据：基线 §9.6 恢复策略第 6 步「无法恢复时**创建新的 Run**」—— 恢复走 Run 维度，不走 Task 状态回退。

**`RETRYING → QUEUED` 的往返是允许的**（`QUEUED` 是入口状态，不是终态）。

### 7.3 Run 迁移表

| from | 允许的 to | 语义说明 |
|---|---|---|
| `PENDING` | `RUNNING` / `FAILED` / `CANCELLED` / `LOST` | 开始执行；未开跑即失败 / 取消；**领了 Task 但未转 RUNNING 就失联** |
| `RUNNING` | `WAITING_APPROVAL` / `SUCCEEDED` / `FAILED` / `CANCELLED` / `LOST` | 执行中的各终态与异常终态 |
| `WAITING_APPROVAL` | `RUNNING` / `SUCCEEDED` / `FAILED` / `CANCELLED` / `LOST` | 审批返回后继续或终态 |
| `SUCCEEDED` | —— | **终态** |
| `FAILED` | —— | **终态** |
| `CANCELLED` | —— | **终态** |
| `LOST` | —— | **终态**（Worker 失联；恢复流程另建新 Run） |

**`PENDING → LOST` 这条边不可省** —— Worker 领到 Task、创建了 Run，但还没把它推进到 `RUNNING` 就失联，这个窗口必须有出路，否则 Run 永远卡在 `PENDING`，恢复扫描（切片 D）认不出它是「需要恢复」还是「还在跑」。

**`LOST` 是终态** —— 恢复走「Task ID 不变、attempt 递增、另建新 Run」（基线 §9.1 / §9.6），不回退旧 Run 的状态。

### 7.4 状态转换服务的接口形态

两个 `status_machine` 都是**纯逻辑模块**，不碰数据库：

```python
# runtime/task/status_machine.py（形态示意）
TASK_TRANSITIONS: Mapping[TaskStatus, frozenset[TaskStatus]] = {...}

def assert_task_transition(from_status: TaskStatus, to_status: TaskStatus) -> None:
    """合法则返回；非法抛 InvalidStateTransitionError。"""
```

- **入参用枚举值**（`TaskStatus` / `RunStatus`），不用裸字符串 —— 现有 Repository 的 `update_status` 收 `str`，Manager 层负责把枚举转成字符串传入仓储。
- **不抛异常以外的任何东西** —— 不返回布尔、不记日志。判定逻辑单一出口，便于单测穷举。

### 7.5 与仓储的关系

状态机**只判定合法性**，实际写入仍由既有 Repository 的条件更新完成：

```text
Manager.transition_task(task_id, to_status)
  → 读当前 status（find_by_id）
  → status_machine.assert_task_transition(current, to_status)
  → TaskRepository.update_status(from_status=current, to_status=to_status)
  → 受影响行数 == 0 → 抛出「并发导致状态已变」（同样是 InvalidStateTransitionError）
```

**「先读后写」在这里是安全的** —— 判定与写入之间即使发生并发，最终的**条件更新**会因 `from_status` 不匹配而失败（受影响行数为 0），不会写入非法状态。**真正保证正确性的是条件更新，不是先读**。

---

## 8. Session 互斥与 `session_lock`

### 8.1 ORM 映射与 Repository

`runtime.session_lock` 的 DDL 已建（`scripts/sql/V0001__initial_schema.sql`），本切片补 ORM 映射与 Repository：

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | uuid | NN | — | PK，约束名 `session_lock_pkey` |
| `tenant_id` | uuid | NN | — | FK → `iam.tenant.id`（`session_lock_tenant_id_fkey`） |
| `session_id` | uuid | NN | — | FK → `runtime.agent_session.id`（`session_lock_session_id_fkey`） |
| `task_id` | uuid | 可空 | — | FK → `runtime.agent_task.id` |
| `run_id` | uuid | 可空 | — | FK → `runtime.agent_run.id` |
| `fencing_token` | bigint | **可空** | — | 锁持有令牌（§8.4） |
| `acquired_at` | timestamptz | NN | `now()` | 获取时刻 |
| `expires_at` | timestamptz | NN | — | 过期时刻 |
| `released_at` | timestamptz | 可空 | — | 释放时刻；**`IS NULL` 即「活动」** |

索引：`uq_session_lock_session_id_where_released_is_null`（**UNIQUE `(session_id) WHERE released_at IS NULL`**）、`idx_session_lock_expires_at_where_released_is_null`（过期锁清理路径）、4 条 FK 索引。

**Repository 位置**：与既有模式一致 —— **同域并列**（§14 D1），落 **`runtime/session/lock_repository.py`**（独立文件，与 `SessionRepository` 分开）。同文件内放两个仓储会打破「一个文件一个仓储」的现状，且 `SessionLockRepository` 的方法集（获取 / 续约 / 释放 / 查活动锁）与 `SessionRepository`（建会话 / 按 thread_id 查）**没有交集**。**已定，不得再改。**

**ORM 登记**：`application/orm_registry.py` 的显式导入清单新增 `runtime.session_lock` → 覆盖口径 **13 → 14 张表**。

### 8.2 获取锁：靠唯一索引冲突，不靠先查后写

```text
acquire_session_lock(session_id, task_id, run_id, expires_at)
  → INSERT INTO runtime.session_lock (...)
  → 撞 uq_session_lock_session_id_where_released_is_null
  → IntegrityError → 转 SessionLockedError
```

**明确不做「先查后写」** —— 「查不到活动锁 → 插入」存在检查与写入之间的竞态窗口：两个并发请求可能都查到「无锁」，然后都插入，其中一个撞唯一约束失败。那种写法只是把竞态从「应用层」搬到「唯一约束」，且错误类型从明确变成偶发。

**依赖数据库约束** —— 基线 §9.2 明确「不能只依赖 Redis Lock 实现最终并发安全」，裁决（ADR-0019 §三）也明确「以数据库约束直接实现『一个 Session 一个活动 Run』，不依赖应用层检查」。

### 8.3 释放与重新获取

```text
release_session_lock(session_id, holder_run_id_or_task_id)
  → UPDATE ... SET released_at = now()
    WHERE session_id = ? AND released_at IS NULL AND <持有者匹配>
  → 受影响行数 == 0 → 锁已不在活动态（幂等，不报错）
```

**释放是幂等的** —— 重复释放不报错（受影响行数为 0 即视为已释放）。释放后 `released_at IS NOT NULL`，部分唯一索引**不再阻止**该 Session 重新获取锁。

**持有者匹配条件**：释放必须校验持有者，避免**旧持有者**在锁已被抢占后把新持有者的锁释放掉。持有者以 `run_id` 为主（`run_id` 可空时用 `task_id`）。

### 8.4 过期锁的抢占与 `fencing_token`

**过期锁允许抢占**：

```text
acquire_session_lock(...)
  → 先尝试 INSERT
  → 撞唯一索引 → 说明存在活动锁
  → 条件 UPDATE 抢占：
      UPDATE runtime.session_lock
         SET run_id = ?, task_id = ?, fencing_token = <nextval>, acquired_at = now(), expires_at = ?
       WHERE session_id = ? AND released_at IS NULL AND expires_at < now()
  → 受影响行数 == 0 → 锁未过期且被他人持有 → SessionLockedError
```

**为什么允许抢占** —— 若过期锁不可抢占，Worker 崩溃后该 Session 会被**永久卡死**：切片 A~C 期间维护 Worker（切片 D）尚不存在，没有任何人清理过期锁。

**抢占必须换 `fencing_token`** —— 抢占的前提是「原持有者可能还活着」（心跳过期 ≠ 进程已死）。新持有者从 `runtime.fencing_token_seq` 取新值写入（基线 §13.7「Worker Lease 使用 `fencing_token` —— 由 PostgreSQL 全局序列分配，全局单调递增」）。旧持有者手上的 token 因此失效，它后续对 `session_lock` 的条件写入会被拒绝。

> `session_lock.fencing_token` 在 DDL 里**可空**（F3）—— 这是因为「首次获取」时可以不分配；本切片的实现口径是：**获取与抢占时都分配**（`acquired_at` 有值必有 token），可空仅为 DDL 兼容。切片 B 的 Worker Lease 有自己的 `fencing_token`（`worker_lease` 表），两者**各自独立**（一个是会话锁令牌，一个是执行权令牌），不要求相等。

### 8.5 锁由谁持有

**`SessionManager`**（§14 D9）。锁的业务语义是「这段对话现在有人在用」，其唯一键维度是 `session_id`；`RunManager` 是锁的**使用者**（「建 Run 前必须先拿到锁」），不是所有者。锁的生命周期比 Run 长 —— Run 结束时锁未必释放（可能仍有后续 Run 排队）。

### 8.6 锁与「活动 Run」的对应关系

「同一 Session 只允许一个活动 Run」在数据上有**两层保障**：

| 层 | 机制 | 覆盖 |
|---|---|---|
| 数据库 | `uq_session_lock_session_id_where_released_is_null` | **硬约束** —— 同一 Session 至多一条活动锁 |
| Runtime | Manager 保证「持锁 → 建 Run → 持锁期间不建第二个 Run」 | **语义约束** —— 保证锁与 Run 生命周期对齐 |

**数据库层是最终防线**：即便 Runtime 逻辑有 bug 并发建了两个 Run，`session_lock` 也只会允许一条活动锁，第二个 Run 要么拿不到锁、要么必须等前一个释放 —— 攻击面收敛在数据库。

---

## 9. Manager 设计

### 9.1 三个 Manager 的方法集

| Manager | 方法 | 说明 |
|---|---|---|
| **`SessionManager`** | `create_session` | 建会话（薄封装 `SessionRepository.create`） |
| | `find_by_thread_id` | 按 `thread_id` 查会话 |
| | `acquire_session_lock` | 获取 / 抢占锁（§8.2 / §8.4） |
| | `renew_session_lock` | 续约（延长 `expires_at`，条件更新） |
| | `release_session_lock` | 释放（§8.3） |
| | `find_visible` | 按主键查**当前身份可见**的会话（Phase 1.2 · ADR-0039 D2 增补） |
| | `list_visible` | 列当前身份可见的会话（按 `updated_at` 倒序，Phase 1.2 增补） |
| | `count_visible` | 统计当前身份可见的会话总数（Phase 1.2 增补） |
| | `touch` | 刷新会话 `updated_at`（追加消息后调用，Phase 1.2 增补） |
| **`TaskManager`** | `create_task` | 建任务（`status = QUEUED`） |
| | `list_by_session` | 列出会话下的任务 |
| | `claim_task` | 抢占排队中的任务（条件更新 `QUEUED → RUNNING`） |
| | `transition_task` | **经状态机**推进 Task 状态（§7.5） |
| **`RunManager`** | `ensure_run` | **幂等**建 Run（§10） |
| | `list_by_task` | 列出任务下的 Run（按 `attempt`） |
| | `transition_run` | **经状态机**推进 Run 状态 |
| | `mark_lost` | 标记 Run 失联（`→ LOST`） |

**三个 Manager 都不写 Outbox**（§14 D14）—— 消息契约是切片 B 的裁决项（ADR-0029 §D4），但 `create_task` 的签名**预留消息契约的位置**（参数位存在，实现留空并注明「切片 B 填充」）。

> ⚠️ **该条已被切片 B 第 3 轮修订**（2026-12-06 · 票据 `EA-2B0-T11` · 裁决 D14）——
> **只有生产者侧** `TaskManager` 写 Outbox（`create_task` 与事件登记**同事务**）；
> `SessionManager` / `RunManager` **仍不写**。
> 实施记录见
> [`phase-2.0b-runtime-message-and-execution-tickets.md`](./phase-2.0b-runtime-message-and-execution-tickets.md)
> 「一·五·四 · 第 3 轮实施记录」。

### 9.2 Session Manager 管锁不管状态

`runtime.agent_session` **没有 `status` 列** —— 基线 §9.1 只定义了 Task 与 Run 的状态，设计文档 §2.1.1 明确「基线未给 Session 定义状态字段」，裁决 R14 进一步确认「**不新增**归档 / 软删除字段 —— 删除语义统一用状态位表达，会话清理走维护任务」。

因此 `SessionManager` **没有状态机**，它管的是**锁**。Session 的「活跃 / 已关闭」语义留白，等有真实需求时再走 ADR（基线「建议状态」可演进）。

### 9.3 Manager 不开事务

ADR-0023 D3 已定「Repository 接收外部传入的会话，自身不开事务、不提交」。**Manager 同样不开事务** —— 接收外部传入的 `AsyncSession`，一次 Manager 调用可以跨多次仓储写，事务边界由调用方划定。

**这是硬约束，不是偏好**：基线 §14.1 要求 **Outbox 写入与业务状态更新在同一事务内**。切片 B 里「建 Task + 写 Outbox 事件」必须同事务；若 `TaskManager.create_task` 自己 `begin`/`commit`，调用方就无法把 Outbox 写纳入同一事务，Outbox Pattern 的原子性直接失效。

**租户校验在 Manager 层**：现有 `RunRepository.update_status` **不带 `tenant_id` 条件**（F4），因此 Manager 在调用仓储前**必须**自行校验租户归属（读到的实体 `tenant_id` 必须与调用方的 `tenant_id` 一致），否则跨租户越权。

### 9.4 装配

**组合层**（`apps/assembly.py`）提供 Runtime 组件的装配入口 —— 与既有 `DatabaseSessionProvider` 同处，遵循 CLAUDE.md §5.9「Worker 在组合层完成 Runtime 与 Harness 的依赖注入」。

装配入口提供：给定一个 `AsyncSession` 工厂，产出 `SessionManager` / `TaskManager` / `RunManager` / `CheckpointCoordinator` 四个组件。**本切片不建任何进程入口**（§14 D14）。

### 9.5 Runtime 领域异常

新增 `runtime/errors.py`，两个类，均继承 `shared.exceptions.EnterpriseAgentError`：

| 异常 | `code` | `category` | 何时抛 |
|---|---|---|---|
| `InvalidStateTransitionError` | `INVALID_STATE_TRANSITION` | `VALIDATION_ERROR` | 状态迁移非法；或条件更新受影响行数为 0（并发导致状态已变） |
| `SessionLockedError` | `SESSION_LOCKED` | `VALIDATION_ERROR` | 锁被他人持有且未过期，抢占失败 |

**为什么 `category` 都是 `VALIDATION_ERROR`** —— CLAUDE.md §5.6 的 `ErrorCategory` 是**统一错误分类**（9 个值，无 `CONFLICT`）；**增枚举值要改共享契约**，代价大于收益。细分语义由 `code` 承载 —— `EnterpriseAgentError` 的 docstring 明写「`code`：稳定的错误码 —— 供调用方做分支判断，不要依赖 `message` 文本」。

**为什么放 `runtime/errors.py` 而不是 `shared/`** —— `ResourceNotFoundError` 进 `shared/` 的理由是它被 Runtime 与 Application 的 IAM 仓储**共同使用**；状态迁移异常与锁异常**只有 Runtime 产生**，不跨层。

**实施期追加第三个类（2026-12-06 · EA-2A0-T08）** —— 实现 Checkpoint
Coordinator 时新增 `CheckpointReferenceError`（`code =
CHECKPOINT_REFERENCE_INVALID`，`category = VALIDATION_ERROR`），用 `reason`
区分拒绝原因：`INVALID_IDENTIFIER`（入参不是合法 UUID）/
`THREAD_MISMATCH`（线程与会话不一致）/ `RUN_TASK_MISMATCH`（执行尝试不属于
该任务）/ `DUPLICATE_REFERENCE`（**同一幂等键指向另一个执行尝试** ——
2026-12-06 D3 修订后语义收窄；**普通的重复登记是幂等命中，不抛这个异常**）。
**为什么不复用既有两类** —— 非法状态迁移与锁冲突是**另两个语义**
（不同调用点、不同可分支判断），复用会让 `code` 失去区分力；**为什么不用
`ResourceNotFoundError`** —— 「找不到 Task / Run」与「引用不合法」是两类
语义，前者才是资源不存在。

**落位修正（2026-12-06 · 复审）** —— 该异常**最终不落在
`runtime/errors.py`**，而是定义在**它所属的通道模块**
`runtime/ports/checkpoint_port.py`：它会**穿过 Ports 边界**向上传播，
Harness 要按 `reason` 分支就得 import 得到它 —— 而 `runtime/errors.py` 是
Runtime **实现模块**，Harness import 它即违反边界文档 §3.3。
「只由 Runtime 内部消费、不跨层」的异常（状态迁移、锁冲突）继续留在
`runtime/errors.py`。见 [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md) D2。

---

## 10. 幂等设计

### 10.1 目标与下沉

基线 Phase 2 验收原句是「**重复消息**不会重复创建 Run」。但「消息」是 RabbitMQ 概念 —— **切片 B 才引入 MQ**，切片 A 里没有消息可重投。

因此本切片把这条验收**下沉一层**，落到它真正的支点上：

> **对同一 `(task_id, attempt)` 的重复创建请求，只产生一个 Run，且第二次调用返回既有 Run 而不是报错。**

切片 B 的 MQ 消费端**复用同一个接口**，基线原句在切片 B 闭环（§15.2 G3）。

### 10.2 实现：撞唯一约束 → 返回既有 Run

`runtime.agent_run` 的 `(task_id, attempt)` 唯一约束**已在 ORM 与 DDL 双重落地**。本切片**不改 Schema**（§14 D2），幂等完全靠这条约束 + 应用层的一次「读回」：

```text
ensure_run(task_id, attempt, ...)
  → 先查：SELECT ... WHERE task_id = ? AND attempt = ?
  → 查到 → 直接返回既有 Run（幂等成功）
  → 没查到 → INSERT
       → 撞唯一约束（并发下另一个请求刚插入）
       → IntegrityError → 再查一次 → 返回既有 Run
```

**「先查后写」+「撞约束后读回」的双保险**：先查覆盖绝大多数情况（无异常开销）；撞约束覆盖**真并发**窗口 —— 这是「只查不写」和「只写不查」都做不到的。

**关键语义**：撞约束**不是错误**，是「已经有人建过了」的正常结果。`RunRepository.create` 现在的 docstring 明写「`(task_id, attempt)` 唯一由**数据库**保证 —— **不做预检**」，本切片在 **Manager 层**补上「预检 + 撞约束读回」，**Repository 层不动**。

### 10.3 为什么不在 `agent_task` 上加幂等键列

「同一用户重复提交产生第二个 Task」是**用户重复提交**，与「重复消息」是**两件事**：

| | 重复消息 | 用户重复提交 |
|---|---|---|
| 场景 | 同一个 MQ 消息被投递两次 | 用户手滑提交两次 |
| 落点 | Run 创建（`ensure_run`） | Task 创建 |
| 本切片 | ✅ 覆盖 | ❌ 不覆盖 |

基线 §13.7 的**正式约束**清单里有「工具执行记录需要业务幂等键 `(tenant_id, idempotency_key)` 唯一」，**没有**「Task 业务幂等键」这一条。项目 Skill 里的「Task 幂等：同一用户提交需有业务幂等键」比基线更严，但**扩容基线需要独立裁决**（改 41 张表已定的 DDL 要走版本化 SQL 脚本 + 一致性守护）。

本切片的处置：**不做**，**不预留表列**，但把 `create_task` 的签名**留出幂等键参数位**（默认 `None`，当前实现忽略并注明「Task 业务幂等键待独立裁决」）。**单独立项，不混进切片 A**。

### 10.4 `outbox_event` 的业务幂等约束

ADR-0029 §D1 已把这条列为缺口（「现有 `outbox_event` 只有主键保证、无业务幂等约束」），并裁决「该能力在切片 B 才真正用到，但**接口要在切片 A 留好**」。

本切片的「留好」= **不实现、不改表**，但在 `runtime/ports/` 与 Manager 签名里**预留事件类型与幂等键的位置**（`create_task` 的消息契约参数位同此）。具体事件类型清单、幂等键列的落地 → 切片 B（ADR-0029 §D4 已裁决）。

---

## 11. Runtime Ports 设计

### 11.1 通道定位

`runtime/ports/` 是 **Harness ↔ Runtime 的唯一依赖通道**（CLAUDE.md §5.9、边界文档 §3.2）。依赖方向固定：

```text
Harness  ──依赖──▶  runtime/ports/（Protocol）  ◀──实现──  runtime/（实现）
```

五条规则（边界文档 §3.3）：**单一通道**、**单向**、**窄接口**、**无循环**、**组合在 Worker**。

### 11.2 本切片的协议范围

边界文档 §3.4 已定「第一阶段 Ports 覆盖范围」：**Checkpoint 引用维护与查询**、**AgentEvent 发布**。本切片**只定义这两个**，不增不减：

| 文件 | 协议 | 实现体 |
|---|---|---|
| `runtime/ports/checkpoint_port.py` | `CheckpointRefPort` | **本切片落地**（`CheckpointCoordinator`，§13） |
| `runtime/ports/event_port.py` | `EventPort` | **切片 C**（Event Manager 属切片 C，ADR-0029 §D1） |

**为什么 `EventPort` 只定义不实现** —— Event Manager 被 ADR-0029 划在切片 C。提前实现会与切片 C 的 Event Manager 撞车；只留协议，切片 C 直接实现它。

### 11.3 方法集

```text
CheckpointRefPort
  register_reference(task_id, run_id, thread_id, checkpoint_id, checkpoint_ns, metadata) -> CheckpointRefInfo
  list_by_run(run_id) -> Sequence[CheckpointRefInfo]
  find_by_checkpoint(thread_id, checkpoint_id) -> CheckpointRefInfo | None

EventPort
  publish(task_id, event_type, payload, run_id=None) -> EventInfo
```

**`EventPort.publish` 不暴露 `seq` 参数** —— `seq` 分配权必须收在实现方一处。现有 `EventRepository.next_seq` 是**读-改-写**（F5），并发下靠 `(task_id, seq)` 唯一约束兜底失败；若 `seq` 由调用方传入，两个调用方各自算 seq 会直接撞唯一约束。**`seq` 是实现方的内部职责**，随 Event Manager（切片 C）一并处理该风险。

### 11.3.1 租户归属与 `fencing_token` 的落点（**Ports 不传，Runtime 实现方解析**）

`runtime.agent_event` 的 `tenant_id` / `session_id` 与 `runtime.execution_checkpoint_ref` 的
`tenant_id` 在 DDL 里均为 **NOT NULL**（`scripts/sql/V0001__initial_schema.sql`），
而上面的方法集**不含**这两个字段。这不是漏写，是**有意的落位**：

| 字段 | Ports 签名 | 由谁解析 | 怎么解析 |
|---|---|---|---|
| `tenant_id` | **不传** | Runtime 实现方 | 由 `task_id` 查 `runtime.agent_task` 取其 `tenant_id`（`agent_task` 已有 `tenant_id` 与 `session_id`） |
| `session_id` | **不传** | Runtime 实现方 | 同上 —— `agent_task.session_id` |
| `fencing_token` | **不传** | Runtime 实现方 | 由调用方携带的 `RuntimeExecutionContext` 提供；校验发生在实现方 |

**为什么不让 Ports 传 `tenant_id`** —— CLAUDE.md §4 红线 6：可信身份（`tenant_id` / `user_id`）
**一律由服务端注入**，LLM 与前端**不可修改**。若 `tenant_id` 走 Ports 参数，
等于把租户身份变成**调用方可以选择填的字段** —— Harness 填错即跨租户写入。
**由 Runtime 实现方从 `task_id` 反查**，租户归属就被钉死在**数据本身**上，
调用方无从干预 —— 这比「校验一个传进来的租户参数」更强。

**为什么不让 Ports 传 `fencing_token`** —— CLAUDE.md §5.9 要求
「Runtime 提供的事件发布、Checkpoint 等受控接口**在必要时校验 `fencing_token`**」。
「必要时」由**实现方**判定最准：Checkpoint Coordinator 与 Event Manager 手里
有 `RuntimeExecutionContext`（`CLAUDE.md` §5.9 已定其字段集含 `fencing_token`），
由它们在写入前校验「本执行权的 token 是否仍有效」。
把它塞进 Ports 签名会强迫**所有**调用方都传 —— 而 Harness 的部分调用场景
（如启动阶段的事件）本就没有执行权令牌。

**对本切片的具体约束**：

- `CheckpointCoordinator.register_reference` 必须由 `task_id` 解析出
  `tenant_id` 与 `session_id` 后再落库；**不得**接受调用方传入的租户标识。
- `CheckpointCoordinator` **不校验** `fencing_token` —— 切片 A 没有 Worker
  与 Lease，`fencing_token` 无生产者（§12.3）；校验随切片 B 的执行权接入一并落地。
- `EventPort` 的实现体（切片 C）按同一口径解析 `tenant_id` / `session_id`，
  并在写入前校验 `fencing_token`。

### 11.4 类型边界：Ports 不暴露 Runtime 内部数据结构

边界文档 §3.4 的硬规则：**Ports 只暴露 Harness 真正需要的能力，不暴露 Runtime 内部数据结构**。

现有 Repository 返回的是 runtime 层内部的 `*Record` 数据类（如 `CheckpointRefRecord`）。若 Protocol 直接用 `*Record`，Runtime 的内部形状就被钉死在 Harness 侧 —— Record 会随仓储实现演进，而演进时 Harness 会被迫跟着改。

**处置**：在 `runtime/ports/` 内**另定义轻量 DTO**（frozen dataclass），Protocol 的签名只用这些 DTO + 标量：

| DTO | 字段 |
|---|---|
| `CheckpointRefInfo` | `id` / `task_id` / `run_id` / `thread_id` / `checkpoint_id` / `checkpoint_ns` / `metadata` |
| `EventInfo` | `id` / `task_id` / `run_id` / `seq` / `event_type` / `created_at` |

**不用裸 dict** —— 裸 dict 把字段名变成运行时才炸的字符串。

**DTO 放 `runtime/ports/`** —— 它们是**跨层数据契约**，与 `ExecutionContext` 同类；但它们**只在 Ports 通道里流通**，不进 `shared/`（`shared/` 只放真正被多层直接使用的基础类型，`RuntimeExecutionContext` 是另一回事，见 §12.1）。

---

## 12. RuntimeExecutionContext

### 12.1 归属：`shared/`

CLAUDE.md §5.9 定义了三个上下文对象，本切片只补第三个：

| 对象 | 现状 | 落位 |
|---|---|---|
| `ExecutionContext` | ✅ 已在 `shared/execution_context.py` | `shared/` |
| `ConfigSnapshot` | 属 `app.config_snapshot`（Phase 0.5C-01 已映射） | `app/` 侧，**本切片不动** |
| `RuntimeExecutionContext` | ❌ **不存在** | **`shared/runtime_execution_context.py`（新增）** |

**为什么进 `shared/`** —— CLAUDE.md §5.9 那句「`shared/` 只放真正跨层通用的基础类型，**不作为所有 Protocol 的默认存放位置**」：判据是「**是不是跨层通用**」，不是「是不是 Protocol」。`RuntimeExecutionContext` 是**数据类不是 Protocol**，且 **Harness 与 Runtime 双方都要用**（Harness 携带传递、Runtime 生成与校验）—— 完全符合「跨层通用」。

**不放 `runtime/ports/`** —— 那是**协议通道**，不是数据契约；数据契约放协议目录会混淆「接口」与「数据」两类东西。

### 12.2 字段集

CLAUDE.md §5.9 已定字段集，**恰为四个**，多一个就与已确认的架构决策冲突：

| 字段 | 类型 | 说明 |
|---|---|---|
| `task_id` | `str` | 任务标识 |
| `run_id` | `str` | 执行尝试标识 |
| `attempt` | `int` | 第几次尝试（从 1 起） |
| `fencing_token` | `int` | 当前执行权令牌（切片 B 的 Worker 填充） |

**ID 用 `str`**，与 `ExecutionContext` 的 ID 表达方式一致（`shared/execution_context.py` 里 `tenant_id` / `user_id` / `session_id` 全部是 `str`）—— **跨层不泄漏 ORM 类型**（CLAUDE.md §5.9）。

**不可变**：`frozen=True` 的 dataclass，与 `ExecutionContext` 同规。

### 12.3 本切片不填值

`RuntimeExecutionContext` 的四个字段在**切片 A 全部没有生产者**：`task_id` / `run_id` 要等 Worker 执行时才有（切片 B），`attempt` / `fencing_token` 同理。本切片只**定义这个类型**，不装配、不填充。

**这与 `ExecutionContext` 那三个恒 `None` 的 ID 是同一类留白**，处理方式也一致 —— 见 §14 D15。

---

## 13. Checkpoint Coordinator

### 13.1 职责边界

CLAUDE.md §5.3 定 Checkpoint Coordinator 的职责是三件：**引用维护**、**查询**、**恢复协调**。

| 职责 | 本切片 | 说明 |
|---|---|---|
| 引用维护 | ✅ | 登记 Run ↔ Checkpoint 的关联与执行元数据 |
| 查询 | ✅ | 按 `run_id` 列引用；按 `(thread_id, checkpoint_id)` 查单条 |
| **恢复协调** | ❌ **挂账切片 C** | 需要读 LangGraph Checkpointer 的**实际状态** —— Checkpointer 是切片 C 才引入的 |

**为什么不能把恢复协调一起做** —— Phase 1.0 规格 §7.5 拒绝接 Checkpointer 时的原话：「本阶段若私自接 Checkpointer，会在没有引用表维护、没有 Session 归属的情况下产生**无法回收、无法追溯**的状态 —— 比不接更糟」。切片 A 同样：没有 Checkpointer，「恢复协调」只能凭空实现一个读不到真实状态的版本。

### 13.2 硬约束

| # | 约束 | 来源 |
|---|---|---|
| 1 | **不存 Graph State** | CLAUDE.md §5.3 / 设计文档 §2.1.12 |
| 2 | **不直接修改 LangGraph Checkpointer 内部表结构** | 同上 |
| 3 | **Worker 不直接操作 `execution_checkpoint_ref`**，只经 Runtime 受控接口 | CLAUDE.md §5.3 / 边界文档 §8.2 |
| 4 | 引用已存在但 Checkpointer 状态不存在 → 恢复流程**识别并处理**（切片 C） | CLAUDE.md §5.3 |

### 13.3 实现体

`runtime/checkpoint/coordinator.py` 的 `CheckpointCoordinator` 实现 `CheckpointRefPort`（§11.3），内部委托既有的 `CheckpointRefRepository`（3 个方法：`create` / `list_by_run` / `find_by_checkpoint`）。

**Coordinator 只做三件事**：①把 ports DTO 与仓储 Record 之间的转换收在一处；②校验 `thread_id` 与 `agent_session.thread_id` 的一致性（§13.4）；③提供受控入口，避免调用方直接摸 `execution_checkpoint_ref`。

### 13.4 `thread_id` 一致性校验

`runtime.agent_session.thread_id` 是「与 LangGraph Checkpointer 关联的桥梁」（设计文档 §1.4）。`execution_checkpoint_ref.thread_id` 必须与它**一致** —— 不一致意味着引用指向了另一个会话的 Checkpoint，恢复时会串。

`CheckpointCoordinator` 在登记引用时**校验这一点**：`thread_id` 必须能对上 `task_id → session_id → agent_session.thread_id` 的链路。**本切片不校验 Checkpointer 侧是否真有这个 checkpoint** —— 那需要 Checkpointer（切片 C）。

**实施期加固（2026-12-06 · code-review Spec 轴提出）** —— 登记时**同时校验
`run_id` 属于该 Task 且与其同租户**。理由：外键只保证「这个 run 存在」，
**不保证**「这个 run 属于这个 task」；不校验的话，调用方可以把 A 租户的 task
与 B 租户的 run 关联起来 —— 落库行的 `tenant_id` 取自 task、`run_id` 却指向
别的租户，「租户归属被钉死在数据本身」（§11.3.1）就只钉了一半。

**实施期加固（2026-12-06 · 二次 · code-review Spec 轴提出，项目负责人裁决后落地）**
—— 登记**幂等**：同一 `(thread_id, checkpoint_id)` 重复登记**返回既有行**，
不报错。

* **幂等键 = `(thread_id, checkpoint_id)`** —— 就是表上那条唯一约束，
  **不新增列**（§14 D2 不变）；
* **手法与 §10.2 的 `ensure_run` 同一** —— 先查（命中即返回）+ SAVEPOINT 内
  插入 + 撞约束读回；SAVEPOINT 是**正确性前提**（PostgreSQL 撞唯一约束会把
  整个事务置为 failed），它开的是**保存点**不是事务边界；
* **读回的行必须指向同一 Task 与同一 Run** —— 否则是**冲突**
  （`DUPLICATE_REFERENCE`），不是幂等命中；
* **读不回就翻译成领域异常** —— 撞的正是那条唯一约束却读不回既有行时，
  抛 `DUPLICATE_REFERENCE`（原始 `IntegrityError` 以 `from` 链保留）——
  **裸 `IntegrityError` 不得穿出 Ports 边界**（ADR-0033 D3）；
* **首次写入优先** —— 幂等命中时不覆盖已落库的 `checkpoint_ns` /
  `checkpoint_metadata`。

> **完整规则以 ADR-0033 为准** —— 见
> [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)
> 「修订」段（2026-12-06 · D3 修订）；本页只留实施记录。

### 13.5 会话来源与事务边界（实施口径 · 2026-12-06 追加）

§11.3 的 Ports 方法集里**没有数据库会话**，而 §11.3.1 明确 Ports **不传**
租户 / 会话 / 执行权令牌 —— 那么 `CheckpointCoordinator` 的会话从哪来？

* **边界文档 §5.1**：跨层上下文**不传递数据库 Session**。Harness 手里没有
  会话（会话属 Worker 进程），因此 **Ports 通道不可能带会话**。
* **三个 Manager 为什么能「收外部会话」** —— 它们**只被 Worker（Runtime 侧）**
  调用，调用方手里有会话；`CheckpointCoordinator` 是**被 Harness 经 Ports
  调用**的，调用方手里没有。
* **取定**：协调器**构造时注入两个「会话作用域」**（`write_scope` /
  `read_scope`），类型是
  `Callable[[], AbstractAsyncContextManager[AsyncSession]]`；
  **组合层**（`apps/assembly.py`）用基础设施层的 `transaction()` /
  `read_session()` 构造并注入。
* **读写分两个作用域** —— ADR-0022 D4：读路径**结构上就没有提交能力**。
* **协调器自己不调 `begin` / `commit`** —— 事务边界由注入方决定，
  与三个 Manager「不开事务」的纪律同源。
* **装配入口签名随之变化** —— `assemble_runtime_components(session_factory)`
  由「无参」改为「给定会话工厂」（§9.4「给定一个 `AsyncSession` 工厂，
  产出四个组件」）。

> **本节已被 ADR-0033 D1 承接** —— 2026-12-06 复审判定：这条约定**对所有
> 未来的 Ports 实现都成立**（切片 C 的 Event Manager 必然继承）、**无上下文
> 令人意外**（后来者一定会问「Ports 实现怎么拿会话」）、**存在真实权衡**
> （ADR-0031 D1 三条件齐备），且改动要动**所有** Ports 实现与装配层 ——
> 不属「可逆的实现细节」，**必须进 ADR**。见
> [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md) D1。

---

## 14. 实施决策清单

| 编号 | 决策 | 理由 |
|---|---|---|
| **D1** | Manager 与既有 `models.py` / `repository.py` **同域并列**（`runtime/<域>/manager.py`），不新建 `runtime/manager/` 聚合目录 | 现有 `runtime/` 是「按域分子包」结构；聚合目录会把一个域的模型 / 仓储 / 管理器劈到两处。**布局本身是可逆实现细节，不进 ADR**（ADR-0031 D1 的三条件不满足） |
| **D2** | 本切片**不改数据库 Schema**；幂等靠既有 `(task_id, attempt)` 唯一约束 | 41 张表的 DDL 已定，改表要走版本化 SQL 脚本 + 一致性守护；而「重复消息不重复创建 Run」在 Run 层已可闭环。Task 级业务幂等键**不在基线 §13.7 的正式约束清单**里，扩容需独立裁决 |
| **D3** | 状态变更**集中收口**到各域 `status_machine.py`；非法迁移抛 `InvalidStateTransitionError`，**不静默生效** | 基线 §9.1 只给状态集合，未给迁移图；状态合法性属 Runtime 职责。现有 `update_status` 只比对 `from_status`，防并发不防非法迁移 |
| **D4** | Task 迁移表 = §7.2 的表 | 三个终态（`SUCCEEDED` / `FAILED` / `CANCELLED`）**无出边**；`RETRYING → QUEUED` 允许往返；`CANCEL_REQUESTED → SUCCEEDED` 覆盖「取消到达时已执行完」 |
| **D5** | Run 迁移表 = §7.3 的表 | `PENDING → LOST` 不可省（Worker 领了 Task 未转 RUNNING 就失联）；`LOST` 是终态，恢复走新 Run |
| **D6** | 三个 Manager **都不开事务**（收外部 `AsyncSession`） | 基线 §14.1 要求 Outbox 与业务写入同事务；Manager 自己开事务会让调用方无法把 Outbox 写纳入同一事务 |
| **D7** | 获取锁靠**唯一索引冲突**，**不做先查后写** | 先查后写有竞态窗口；基线 §9.2 + ADR-0019 §三均定「以数据库约束直接实现」 |
| **D8** | 过期锁**允许抢占**，抢占时从 `runtime.fencing_token_seq` 取新 `fencing_token` | 不可抢占则 Worker 崩溃后 Session 永久卡死（~~维护 Worker 在切片 D 才存在~~ —— **该前提已成立**：Maintenance Worker 于 2026-12-08 随切片 D 落地）；换 token 防旧持有者继续写 |
| **D9** | `session_lock` 由 **`SessionManager`** 持有 | 锁的唯一键维度是 `session_id`，语义是「这段对话现在有人在用」；`RunManager` 是使用者不是所有者 |
| **D10** | 释放操作**幂等**，且**校验持有者** | 重复释放不报错；旧持有者不得释放已被抢占的新持有者的锁 |
| **D11** | Ports 覆盖范围 = `CheckpointRefPort` + `EventPort`（边界文档 §3.4 已定，不增不减）；`EventPort` **只定义不实现** | Event Manager 属切片 C；提前实现会撞车 |
| **D12** | Ports 签名用 **ports 层独立 DTO**，不暴露 `*Record`、不用裸 dict | 边界文档 §3.4「不暴露 Runtime 内部数据结构」 |
| **D13** | `RuntimeExecutionContext` 落 `shared/runtime_execution_context.py`，字段集**恰为四个** | CLAUDE.md §5.9「`shared/` 只放真正跨层通用的基础类型」；它是数据类不是 Protocol，且双方都用 |
| **D14** | 本切片**不建任何进程入口、不新增 HTTP 端点**；装配只落在 `apps/assembly.py` | Phase 1.0 规格 §13.5 D5 已否决「提前引入半成品」；基线链路优先级里 HTTP 入口在 RabbitMQ 之后 |
| **D15** | `ExecutionContext` 的三个恒 `None` ID **本切片不动**（warning 保留） | 那个 warning 是留给「Runtime 开始真正注入」的信号；切片 A 只产出 ID，不注入执行上下文。留到切片 B |
| **D16** | `CheckpointCoordinator` 本切片做到**引用维护 + 查询**；「恢复协调」挂账切片 C | 恢复协调需读 Checkpointer 实际状态，Checkpointer 是切片 C 才引入的 |
| **D17** | 本切片产出 **1 份 ADR-0032**（状态与并发契约）；实现契约留在本规格 D 清单 | ADR-0031 D1 的判据：「对所有未来阶段都成立的取舍」才进 ADR；可逆实现细节不进 |
| **D18** | 并发断言**必须用两个独立 `AsyncSession`**（各持独立连接）真实并发，**禁止单 session 顺序调用模拟** | 顺序调用证伪不了竞态；现有 runtime 集成测试的并发断言都是顺序模拟，不能照抄 |
| **D19** | 重新锚定「可复用原子原语」真实清单（§2.4），并在 ADR-0029 与台账**加勘误** | 「17 个」与代码对不上，是事实陈述错误；ADR-0031 D2 的推论是事实错了就勘误，别让它继续漂 |

---

## 15. 测试策略与验收标准

### 15.1 测试分层与接缝

| 层 | 测什么 | 依赖 |
|---|---|---|
| **单元** | 状态机的迁移表（**穷举所有合法 / 非法组合**）、异常类型与 `code`、ports DTO 的不可变性 | 无 |
| **集成（database）** | Manager 与 Repository 的真实交互；`session_lock` 的部分唯一索引行为；`(task_id, attempt)` 幂等 | PostgreSQL（`compose.test.yaml` 的 `postgres-test`） |
| **集成（真并发）** | Session 互斥、Run 幂等 —— **两个独立 `AsyncSession` 真实并发** | 同上 |

### 15.2 验收标准

| # | 验收项 | 判定方式 |
|---|---|---|
| A1 | `runtime/ports/` 下有 `checkpoint_port.py` 与 `event_port.py` 两个主题文件，各定义对应 Protocol | 代码审查 + 单测 |
| A2 | Ports 签名只用 ports 层 DTO 与标量，**不出现** `*Record` | 单测断言（AST 或签名检查） |
| A3 | `runtime/` **零** `import harness`；`harness/` **零** `import runtime.*`（本切片） | 架构守卫 + 代码审查 |
| A4 | 三个 Manager 的方法集与 §9.1 一致 | 单测 |
| A5 | 三个 Manager **不开事务**（不出现 `begin` / `commit`） | 代码审查 + 单测（用未提交会话调用后仍可观察到写入） |
| A6 | Manager **不写 Outbox** | 代码审查 |
| A7 | Task 迁移表与 §7.2 一致，**穷举**合法与非法组合 | 单元测试（参数化） |
| A8 | Run 迁移表与 §7.3 一致，**穷举**合法与非法组合 | 单元测试（参数化） |
| A9 | 非法迁移抛 `InvalidStateTransitionError`（`code=INVALID_STATE_TRANSITION`），**不静默生效** | 单元测试 |
| A10 | Task 三个终态、Run 四个终态**无出边** | 单元测试（穷举） |
| A11 | `runtime.session_lock` 的 ORM 与 DDL **逐字一致**（含约束名与两个索引） | ORM ↔ DDL 一致性守护 |
| A12 | `application/orm_registry.py` 登记 `session_lock`，ORM 覆盖 **13 → 14 张表** | 单测 + `CLAUDE.md` §7.2 同步 |
| A13 | **真并发**下同一 Session 只持有**一条**活动锁 | 集成测试（两个独立 `AsyncSession`） |
| A14 | 过期锁**可被抢占**，抢占方获得**新的 `fencing_token`** | 集成测试 |
| A15 | 未过期锁**抢不到**时抛 `SessionLockedError` | 集成测试 |
| A16 | 释放后同 Session **可再次获取**锁；重复释放**幂等不报错** | 集成测试 |
| A17 | 旧持有者**不能**释放已被抢占的锁 | 集成测试 |
| A18 | 同一 `(task_id, attempt)` 重复 `ensure_run` **只产生一条 Run**，且**返回既有 Run 而非抛错** | 集成测试（顺序） |
| A19 | **真并发**下同一 `(task_id, attempt)` 重复 `ensure_run` **只产生一条 Run** | 集成测试（两个独立 `AsyncSession`） |
| A20 | `CheckpointCoordinator` 的引用登记与查询可用；**不触碰 Graph State** | 集成测试 + 代码审查 |
| A21 | 引用登记**幂等** —— 重复登记同一 `(thread_id, checkpoint_id)` **返回既有行**、只落一行；**真并发**下同样只落一行 | 集成测试（顺序 + 真并发） |
| A22 | 同一幂等键指向**另一个执行尝试** → 领域异常（`DUPLICATE_REFERENCE`）；裸 `IntegrityError` 不穿出 Ports 边界 | 集成测试 + 单元测试 |
| A21 | `RuntimeExecutionContext` 字段集**恰为四个**且不可变 | 单测 |
| A22 | 装配入口能产出四个 Runtime 组件 | 单测 |
| A23 | 并发断言**全部**使用两个独立 `AsyncSession`；**无**单 session 顺序调用模拟 | 代码审查 |
| A24 | `uv run ruff check .` 与 `uv run mypy` 全绿 | 静态检查 |
| A25 | 文档一致性守护全绿（含 ADR 条款编号连续与引用可解析） | `pytest tests/unit/test_docs_consistency.py` |
| A26 | ADR-0032 落地；`CLAUDE.md` §7.2 同步；台账更新；ADR-0029 与 `docs/development/README.md` 的「17 个」**已勘误** | 文档审查 |

### 15.3 必跑测试集

| 改动类型 | 必跑 |
|---|---|
| 状态机 / 异常 | `tests/unit`（含新增状态机单测） |
| `session_lock` ORM / Repository / Manager | `tests/unit` + `tests/integration/database` |
| Ports 协议与 DTO | `tests/unit` |
| 文档 | `tests/unit/test_docs_consistency.py` |
| **全部** | `uv run pytest tests/unit -q` + `uv run pytest tests/integration/database -q` |

### 15.4 跑批纪律

- 报告里**必须**写明实际执行的测试命令与结果；
- **未跑的项必须写「未跑」**，不得写成「通过」（CLAUDE.md §6.4）；
- 本切片**不跑** e2e / load（无用例），**不跑** Redis 集成测试（无 Redis 依赖）。

---

## 16. 明确不在本阶段范围内的内容

### 16.1 用户明确排除

| 排除项 | 归属 |
|---|---|
| RabbitMQ 客户端、Outbox Publisher、消息契约模型 | 切片 B |
| Agent Worker 进程、Lease / Heartbeat（写入路径）、Worker Pool | 切片 B |
| Event Manager 实现、`AgentEvent` 的 `seq` 分配改造 | 切片 C |
| Checkpointer 接入（`langgraph-checkpoint-postgres`）、恢复协调 | 切片 C |
| SSE Gateway、Event Manager 的流式发布 | 切片 C |
| Scheduler、Maintenance Worker、故障恢复扫描 | 切片 D |
| Task 级业务幂等键（用户重复提交） | 独立立项 |
| `outbox_event` 的业务幂等约束与事件类型枚举 | 切片 B |
| 前端（`frontend/` 目录） | Phase 1.3 / 切片 C |

### 16.2 依据基线同层排除（不提前实现）

| 不做的事 | 理由 |
|---|---|
| 不建 `runtime/scheduler` / `runtime/lease` / `runtime/recovery` 子包 | 属切片 B / D；`runtime/ports/__init__.py` docstring 里的规划清单**保持原样** |
| 不改 `ExecutionContext` | §14 D15 |
| 不建 `apps/maintenance_worker/` | ADR-0012 定 Phase 2 创建，切片 D |
| 不给 `runtime.agent_session` 加 `status` 列 | 基线 §9.1 未定义；裁决 R14 明确不新增 |
| 不动 `EventRepository.next_seq` 的读-改-写实现 | 随 Event Manager（切片 C）一并处理 |

### 16.3 「不预留扩展能力」的具体含义

本切片**不**做以下「为将来准备」的事：

- 不为「将来可能有多种锁类型」设计锁的抽象基类 —— 只有一种锁；
- 不为「将来可能有多种消息类型」设计消息注册表 —— 切片 B 裁决；
- 不为「将来可能有多个 Manager 实现」设计 Manager 抽象基类 —— 三个具体类足够；
- 不在 `agent_task` 上预留幂等键列 —— 预留参数位（§10.3）足够，预留列要动 DDL。

---

## 17. 交付物清单

| # | 交付物 | 类型 |
|---|---|---|
| 1 | `docs/development/phase-2.0a-runtime-orchestration.md`（本文） | 文档 |
| 2 | `docs/development/phase-2.0a-runtime-orchestration-tickets.md` | 文档 |
| 3 | `docs/adr/0032-runtime-orchestration-state-and-concurrency-contract.md` | 文档 |
| 4 | `backend/src/enterprise_agent/runtime/errors.py` | 生产代码 |
| 5 | `backend/src/enterprise_agent/runtime/session/manager.py` | 生产代码 |
| 6 | `backend/src/enterprise_agent/runtime/session/lock_repository.py` | 生产代码 |
| 7 | `backend/src/enterprise_agent/runtime/task/manager.py` | 生产代码 |
| 8 | `backend/src/enterprise_agent/runtime/task/status_machine.py` | 生产代码 |
| 9 | `backend/src/enterprise_agent/runtime/run/manager.py` | 生产代码 |
| 10 | `backend/src/enterprise_agent/runtime/run/status_machine.py` | 生产代码 |
| 11 | `backend/src/enterprise_agent/runtime/ports/checkpoint_port.py` | 生产代码 |
| 12 | `backend/src/enterprise_agent/runtime/ports/event_port.py` | 生产代码 |
| 13 | `backend/src/enterprise_agent/runtime/checkpoint/coordinator.py` | 生产代码 |
| 14 | `backend/src/enterprise_agent/shared/runtime_execution_context.py` | 生产代码 |
| 15 | `backend/apps/assembly.py`（Runtime 组件装配入口） | 生产代码 |
| 16 | `backend/src/enterprise_agent/application/orm_registry.py`（登记 `session_lock`） | 生产代码 |
| 17 | 状态机单元测试（迁移表穷举） | 测试 |
| 18 | `session_lock` / Manager 集成测试（含真并发） | 测试 |
| 19 | 并发测试夹具（多 `AsyncSession`） | 测试 |
| 20 | `CLAUDE.md` §7.2（ORM 覆盖 13 → 14） | 文档 |
| 21 | `docs/development/README.md`（台账更新 + 「17 个」勘误） | 文档 |
| 22 | `docs/adr/0029-phase-2-slicing-and-key-choices.md`（勘误） | 文档 |
| 23 | `docs/adr/README.md`（索引补录 ADR-0032） | 文档 |

**无新增依赖**（`aio-pika` / `langgraph-checkpoint-postgres` 均不引入）、**无新增配置项**、**无 DDL 变更**。

---

## 18. Further Notes

### 18.1 可验证前提

本规格的每条决策都对应**可执行验证**的事实，而非推断：

- 「17 个原子原语对不上」—— 用 `inspect` 在 8 个 Repository 上枚举实测（§2.4）；
- 「`session_lock` 无 ORM」—— `application/orm_registry.py` 的显式清单不含它，`runtime/` 下无相关模块；
- 「`RunRepository.create` 不做预检」—— 其 docstring 明写；
- 「`EventRepository.next_seq` 是读-改-写」—— 其 docstring 明写；
- 「`ExecutionContext` 三个 ID 恒 `None`」—— `shared/execution_context.py` 的 `__post_init__` 明写；
- 「`runtime/ports/` 是空壳」—— 目录下只有 `__init__.py` 的 docstring。

### 18.2 与既有文档的关系

| 文档 | 关系 |
|---|---|
| ADR-0029 | 切片 A 的范围与三项选型来源。本规格**不推翻**其任何决策；仅对其中的**事实陈述**（「17 个」）勘误（§14 D19） |
| ADR-0023 | 提供「Repository 不开事务」与「约束显式命名」两条口径，本规格沿用（§9.3、§8.1） |
| ADR-0027 | 提供 Phase 1.2 与 Phase 2 的边界裁决，本规格沿用（§4.3） |
| ADR-0031 | 提供 ADR 粒度阶梯与编号隔离口径，本规格的 D 编号在**本文档内**独立有效 |
| ADR-0030 | `CLAUDE.md` §7 只承载常青结构与快照 —— 本规格产出后需同步 §7.2 的 ORM 覆盖口径（§14 D19） |
| 设计文档 §2.1.9 / §2.1.10 / §2.1.12 | `session_lock` / `outbox_event` / `execution_checkpoint_ref` 的逐表裁决，本规格的实现口径与其一致 |

### 18.3 已知风险与观察

| # | 风险 | 观察与处置 |
|---|---|---|
| R1 | **状态机收口可能被绕过** —— 切片 B 的 Worker 直接调 `TaskRepository.update_status` 而不经 Manager | 本切片无法阻止（切片 B 才出现调用方）。**处置**：ADR-0032 把「状态变更必须经状态机」写成长期约束；切片 B 的票据里把「Worker 一律经 Manager」列为硬性要求 |
| R2 | **`session_lock` 的持有者匹配条件**在「`run_id` 与 `task_id` 都为空」的边界上语义不明 | 本切片口径：获取时**至少写入 `task_id`**（建 Task 必有 task_id）；`run_id` 可空。切片 B 补 `run_id` |
| R3 | **`ensure_run` 的「先查后写 + 撞约束读回」在极高并发下仍可能让两个调用方都看到「已存在」但返回不同对象** | 两者返回的应是**同一条** Run（唯一约束保证）；集成测试断言返回的 `id` 相同即可 |
| R4 | **过期锁抢占与 Worker 心跳的时序耦合** —— 抢占发生在「心跳过期」之后，而心跳在切片 B | 本切片只保证「抢占是条件更新、原子、可换 token」；心跳与接管的整体时序属切片 B / D |
| R5 | ORM 一致性守护**只做单向断言**（F6），新增映射后若写错列名会**在守护里报错**但若漏列则不报 | 依赖守护 + `session_lock` 的**唯一约束测试**双保险（既有 `test_unique_constraints.py` 已点名该索引） |

### 18.4 下一步

1. 本规格 + 票据 + ADR-0032 落地后，进入**实施**（EA-2A0-T01 ~ T09）。
2. 切片 A 实施完成后，**切片 B 的规格**写 RabbitMQ 客户端、Outbox Publisher、消息契约模型（ADR-0029 §D2 已定用 pydantic 定义）与 Worker 消费。
3. **Phase 1.2「Session 最小持久化」**可在本切片之后随时落地 —— 它只用到本切片建好的 `SessionRepository`（§4.3）。
