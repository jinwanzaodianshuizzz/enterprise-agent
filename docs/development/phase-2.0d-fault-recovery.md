# Phase 2.0d · 切片 D：故障恢复（规格）

> **章节索引**：§1 背景与目标 · §2 工程现状核对 · §3 用户故事 · §4 术语澄清与分层落位 · §5 模块职责与边界 · §6 核心组件与关系 · §7 恢复判定规则 · §8 恢复执行序列 · §9 Outbox 投递可靠性 · §10 Checkpoint 引用修复 · §11 进程与角色 · §12 依赖、配置项与装配 · §13 测试策略与验收标准 · §14 明确不在本阶段范围内的内容 · §15 交付物清单 · §16 实施记录 · §17 Further Notes。

> **状态**：**✅ 已落地**（2026-12-08；决策来自 `/grill-me` 六轮访谈，逐项裁决见 §17.1；票据 `EA-2D0-T01` ~ `T10` **全部**实施完毕，实施记录见 §16；决策留痕见 [ADR-0044](../adr/0044-fault-recovery-contract.md) 与 [ADR-0045](../adr/0045-outbox-delivery-reliability.md)）。
> **依据**：[ADR-0029](../adr/0029-phase-2-slicing-and-key-choices.md) D1（切片 D 的内容定义与依赖序）、
> [ADR-0032](../adr/0032-runtime-orchestration-state-and-concurrency-contract.md) D2（Task / Run 迁移表 · `LOST` 是终态）/ D4（过期锁可抢占）/ D6（**恢复流程与锁的时序耦合明确属切片 D**）、
> [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md) D4（执行权校验点在 Runtime 侧编排层 · Ports 不扩宽）、
> [ADR-0034](../adr/0034-runtime-messaging-contract-and-queue-topology.md)（消息契约与队列拓扑；投递器归属见切片 B 规格 D15）、
> [ADR-0035](../adr/0035-task-level-idempotency-key.md)（Task 级业务幂等键）、
> [ADR-0036](../adr/0036-checkpoint-reference-run-decoupling.md) D2（跨 Run 复用 checkpoint 是**恢复的正常动作**）/ D7（按 Task 找最近 Checkpoint 的查询路径）、
> [ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1（切片序列 A → B → E → C → D）、
> [ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md) D11（**只写不 Resume**，Resume 属切片 D）/ D12（Ports 不扩宽的终局结论）、
> [ADR-0043](../adr/0043-worker-lease-preemption-scope-and-idempotent-registration.md) D1（租约抢占**只跨 attempt**）/ D2（Run 状态机是唯一仲裁者）、
> [ADR-0012](../adr/0012-maintenance-worker-app-entry.md)（`apps/maintenance_worker/` 在 Phase 2 创建）、
> [ADR-0031](../adr/0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与就地修订纪律）、
> `CLAUDE.md` §4 红线 1 / 3 / 4 / 5 / 8 / 13、§5.2（Session / Task / Run 粒度）、§5.3（Checkpoint 管理）、§5.5（审批）、§5.6（Tool 错误契约）、§6.1（架构守卫十二条）、§6.2（数据库）、§6.4（测试规范）、
> `Enterprise Agent V2.0 架构与实现设计文档.md` §9.3（Maintenance Worker Pool）、§9.4（Worker 执行流程）、§9.5（Lease / Heartbeat / Fencing Token）、§9.6（**故障恢复**）、§十九 Phase 2 验收。
> **不引入**规格未定义的功能。

---

## 1. 背景与目标

### 1.1 问题陈述

切片 A（编排内核）、B（消息与执行）、E（接入层与配置发布）、C（流式与可观测）已先后落地。
到 2026-12-08，Phase 2 的核心链路已经跑通：

> 用户认证 → Session → Task → Outbox → RabbitMQ → Worker → Agent Engine → LangGraph → Checkpoint → AgentEvent → SSE

这条链**每一环都有活人守着**。但只要有一个环节的进程死掉，链路就断在一个**没人回收**的地方 ——
而基线 Phase 2 的**唯一验收项**恰恰是这一条：

> **Worker 重启后可以恢复任务**

开工前的实测状态是「**协议有、表有、端点无、扫描器无**」：

| 交付物 | 现状 |
|---|---|
| Scheduler | `apps/scheduler/` **只有 `__init__.py` 的 docstring**（13 行），无任何代码 |
| Maintenance Worker | `apps/maintenance_worker/` **目录不存在**（ADR-0012 定 Phase 2 创建） |
| 故障恢复扫描 | 全仓**零**扫描 / 回收 / sweep / reap 代码；`runtime/recovery/` 子包不存在 |
| `RunStatus.LOST` | 枚举有、`PENDING → LOST` 迁移边有（ADR-0032 D2 明写「不可省」），但 `RunManager.mark_lost` **零生产调用方** |
| `TaskStatus.RETRYING` | 枚举有、`RUNNING → RETRYING → QUEUED` 迁移边有，但**零生产触发** |
| 失联 Worker 批量回收 | 只在切片 B 规格里被**明确排除**（D11：「本切片只做进程内判定」） |
| 投递失败退避重试 | `outbox_event.status` 的 `FAILED` 是**终态**且 `claim_pending` 只捞 `PENDING` ⇒ **投递失败即永久丢失** |
| Checkpoint 引用修复 | `CheckpointCoordinator` **只有登记与查询**，无对账 / 修复能力 |

更要紧的是**三条实测出来的链路级缺口** ——
它们不是「还没做」，而是**做错了就永远回不来**：

**缺口 1 —— 优雅停机后 Task 永久卡在 `RUNNING`，且无任何机制会捞它。**

实测停机路径：`apps/agent_worker/main.py:254` 收到停止信号 → `messaging.py:248-250` 的 drain 超时
**取消**在途 handler task → 抛出的 `asyncio.CancelledError` 在 Python 3.11 里继承 `BaseException` 而非 `Exception`
⇒ **越过** `messaging.py:188` 的 `except Exception` ⇒ `_reject` 与 `_acknowledge` **都不执行**
⇒ 消息**未确认**（不是 NACK，不进死信）⇒ Broker 重投 ⇒ 重投后 `consumer.py:211-217` 的 `ensure_run`
命中既有 Run（`RUNNING`）⇒ `consumer.py:219-228` 的状态闸门判定「非 `PENDING` → 不执行」⇒ **直接 ACK**。
**Task 就此永远停在 `RUNNING`**，且 `RunManager.mark_lost` 无生产调用方、`TaskStatus.RETRYING` 零触发 ——
**没有任何代码路径会把它捞出来。**

**缺口 2 —— 消息投递失败即永久丢失。**

`runtime/outbox/repository.py:191-207` 的 `mark_failed` 把 `status` 置 `FAILED`，
而 `claim_pending`（`:143-174`）**只捞 `PENDING`** ⇒ 一次投递失败（MQ 抖动、连接断）
就让这条 Task 的派发事件**永久消失**，Task 卡 `QUEUED` 无人问津。
基线 §9.3 要求各 Pool 支持独立配置「**重试次数 / 消息死信策略**」，这一条至今没有落点。

**缺口 3 —— assistant 消息落库失败的缺口事后补不回。**

切片 E D20 裁定「消息落库失败**不改 Task 终态**（仍 `SUCCEEDED` + 失败日志）」，
并把补偿扫描留给切片 D。实测：落库失败时发出的 `ERROR` 事件 payload 只有
`{code, category, message}`（`consumer.py:610-614`），**不含原始答案**；
`MESSAGE_COMPLETED` 在落库失败时**不发** ⇒ **答案只存在于进程内存**，进程一退就没了。
切片 E §10.3 写的「留给切片 D 的恢复扫描补齐」，**在事实上无法补齐**。

### 1.2 目标

| # | 目标 | 对应基线验收 |
|---|---|---|
| G1 | **失联的 Task 能被捞出来** —— 恢复扫描判定出「无有效执行权且停滞超期」的 Task | — |
| G2 | **恢复动作真的发生** —— 旧 Run 标 `LOST`、Task 重排队、新 attempt 重新派发并被执行 | **Worker 重启后可以恢复任务** |
| G3 | **派发本身不丢** —— Outbox 投递失败可退避重试，不再一次失败即永久丢失 | — |
| G4 | **恢复动作自身可靠** —— 判定、事务、幂等、并发在崩溃与重复投递下都收敛 | — |
| G5 | **恢复过程可观察** —— 恢复动作产生流式事件，前端可见 | — |
| G6 | **Checkpoint 引用不丢** —— Checkpointer 已写而引用缺失时，由恢复流程补登记 | — |

> **G1 → G2 是同一条链的两段** —— 判定出对象（G1）→ 执行恢复（G2）。
> 只有 G1 会攒出一堆"知道坏了但没人修"的 Task；只有 G2 会留下一堆"修好了但没人知道该修"的 Task。
> **G3 是 G2 的入口可靠性前提** —— 派发事件丢了，恢复链路连触发都触发不了。
> **G5 不是可选项** —— 恢复动作会改用户可见的 Task 状态，不发事件等于让用户对着一个"卡住的任务"干瞪眼。

### 1.3 目标之外

- **不做 Resume（从 checkpoint 续跑）** —— 属 Phase 3 候选；本期靠工具幂等键 + 外部业务状态查询兜底
  （基线 §9.6 恢复八步的第 4 / 7 步仍适用，第 3 / 5 步退化为「Run 是否 `LOST`」）；
- **不做 DLQ 消费者** —— 运维范畴，不在 Phase 2 验收；**丢进死信的消息由恢复扫描兜回**（见 §7.4）；
- **不做事件历史清理 / 归档、会话清理、数据清理** —— Phase 3 / 7 的运维债；
- **不做 Task 级独立执行超时** —— 租约时长**就是**执行超时依据，不另立口径；
- **不把 `session_lock` 接进 Worker 主流程** —— 改切片 B / C 已定的执行链路，另立缺口；
  本期只在**恢复路径**做单点检查；
- **不改 Agent Worker 主流程** —— 新 attempt 靠一条**普通**的 `TASK_CREATED` 事件（`attempt` = 旧+1）
  重新走既有路径（详见 §8.5）；
- **不改同步路径** —— `POST /agent/execute` 与 `POST /sessions/{id}/messages` 完全不改；
- **不新增对外端点** —— 无手动触发扫描端点、无待恢复列表端点（Phase 1 不开发管理后台）；
- **不改 AgentEventType 枚举与 DDL CHECK** —— 恢复动作复用现有事件类型（见 §6.4）；
- **不建 Checkpointer 内部表** —— 本仓库 DDL 不碰那三张表（守卫规则十）。

---

## 2. 工程现状核对

> 本章是**写规格当下的实测事实**，不是设计意图。行号以写规格时的仓库状态为准。

### 2.1 可直接复用的资产（不动）

| 资产 | 位置 | 复用方式 |
|---|---|---|
| **Task / Run 状态机** | `runtime/task/status_machine.py:36-78` / `runtime/run/status_machine.py:35-66` | `RUNNING → RETRYING → QUEUED` 与 `PENDING/RUNNING → LOST` **两条边都已定义**，零改动 |
| **`RunManager.mark_lost`** | `runtime/run/manager.py:265-292` | 已实现（委托 `transition_run`），只是**零生产调用方** —— 本切片接上 |
| **`TaskManager.transition_task`** | `runtime/task/manager.py:527-612` | 条件 UPDATE（`WHERE status = from_status`）+ 租户校验；**并发正确性已由状态机保证** |
| **`ensure_run` 幂等** | `runtime/run/manager.py:76-140` | 先查 → SAVEPOINT 内插 → 撞 `(task_id, attempt)` 读回 —— **新 attempt 的建 Run 路径现成** |
| **`TaskDispatchMessage.attempt`** | `runtime/messaging/contracts.py:103` | **消息契约已有 attempt 字段**；消费端 `consumer.py:216` 已按它建 Run ⇒ **恢复链路末端零改动** |
| **Outbox 幂等锚点** | `runtime/outbox/models.py:90-96` | `(tenant_id, idempotency_key)` 部分唯一索引 —— 恢复并发去重的现成锚点 |
| **Outbox 抢占** | `runtime/outbox/repository.py:143-174` | `FOR UPDATE SKIP LOCKED` ⇒ **多投递器实例天然互斥** |
| **租约跨 attempt 作废** | `runtime/worker/lease_manager.py:197-226` | `_preempt_stale_leases` 只作废"同 Task 上属于其他 Run 的租约" ⇒ 正好覆盖恢复场景 |
| **`CheckpointCoordinator.register_reference`** | `runtime/checkpoint/coordinator.py:221-287` | **已幂等**且**已明许跨 Run 复用**（ADR-0036 D2）⇒ 补登记不需要新语义 |
| **流式事件通道** | `runtime/event/manager.py` + SSE Gateway | 恢复动作可发事件，无需新增出口 |
| **`query_messages` / `list_messages`** | `runtime/message/manager.py:88-99` | 缺口检测用 |
| **失联判定口径** | `apps/agent_worker/main.py:81-93` | 阈值**取租约时长**而非另立 ⇒ 本切片**沿用同一口径** |
| **扫描用索引** | `V0001:926/933/936` | `idx_worker_lease_expires_at_where_released_is_null` / `idx_agent_task_status_updated_at` / `idx_agent_run_status_updated_at` **全部就位** |

### 2.2 缺口清单

| # | 缺口 | 落点 |
|---|---|---|
| 1 | 恢复扫描（判定 + 执行）无任何实现 | 新建 `runtime/recovery/` |
| 2 | `TaskManager` 无「置 `RETRYING` / 重排队」的方法 | `runtime/task/manager.py` |
| 3 | `TaskRepository` / `RunRepository` / `WorkerLeaseRepository` 无「按状态 / 停滞时长扫描」的方法 | 各 repository |
| 4 | `OutboxStatus` 无「待重试」态、`outbox_event` 无「下次重试时间」列 | Schema + ORM |
| 5 | `OutboxPublisher` 固定间隔轮询、无退避 | `runtime/messaging/outbox_publisher.py` |
| 6 | 恢复请求无事件类型、无消息契约、无队列 | `runtime/messaging/contracts.py` + 拓扑 + 配置 |
| 7 | `ProcessRole` 无 `SCHEDULER` / `MAINTENANCE` | `infrastructure/resource_sets.py` |
| 8 | Checkpointer 无「按 thread 取最新 checkpoint」的读能力 | `infrastructure/database/checkpointer.py` |
| 9 | `CheckpointCoordinator` 无补登记入口（`register_reference` 够用，但需调用方能拿到 checkpoint_id） | `runtime/checkpoint/coordinator.py` |
| 10 | 投递器只在 Agent Worker 进程 ⇒ **Worker 全挂时恢复链路自己停摆** | `apps/agent_worker/main.py` + 切片 B 规格 D15 的就地修订 |
| 11 | 「Task 成功但无 assistant 消息」的检测 | 补偿扫描（**只检测告警**，见 §10.4） |

### 2.3 与既有文档的出入

| # | 出入 | 处置 |
|---|---|---|
| 1 | 切片 B 规格 §10.3 把「投递失败的退避重试」与「`FAILED` 事件重投」留给切片 D，且**需要「下次重试时间」列 → Schema 变更** | 本切片落地；「`FAILED` 事件重投」被 §9 的 `RETRYING` 机制**取代**（切片 B 规格加就地修订指针） |
| 2 | 切片 C 规格 §12.3 把「Resume」留给切片 D（ADR-0042 D11） | 本切片**明确不做**（§1.3），Phase 3 候选 |
| 3 | 切片 E 规格 §10.3 / D20 把「`SUCCEEDED` 但缺 assistant 消息」的**补偿扫描**留给切片 D | 实测**原答案不可恢复** ⇒ 本切片改为**只检测 + 告警**（§10.4），切片 E 加就地修订指针 |
| 4 | 切片 A 规格 D8 的理由写「维护 Worker 在切片 D 才存在，没有任何人清理过期锁」 | 本切片落地后该前提成立 —— 切片 A 规格加就地修订指针 |
| 5 | ADR-0032 D6 明写「**恢复流程与锁的时序耦合**属切片 D」 | 本切片给出该耦合的裁决（§7.2） |
| 6 | 切片 B 规格 D15 把投递器判给 Agent Worker 进程 | 本切片**就地修订**：投递器**可多实例**，MW 亦内嵌（§11.4）—— 理由是恢复能力的自指问题 |
| 7 | ADR-0034 D15 提到「`FAILED` 事件不再被 `claim_pending` 捞起 —— 重投需要人工或切片 D 的恢复扫描介入」 | 本切片给出自动路径（§9） |
| 8 | 切片 C 规格 §16 排除项把「事件历史清理 / 归档」列为切片 D | 本切片**不做**（§1.3），继续往后推 |

---

## 3. 用户故事

> 编号连续；`EA` 表示内部验收项，编号在票据阶段对应到票。

1. **作为系统管理员**，我需要失联的 Task 被自动捞出来并恢复，**以便**用户的请求不会因为某个 Worker 进程崩溃而永久卡住。
2. **作为系统管理员**，我需要 Worker 优雅停机后留下的 Task 同样被恢复，**以便**滚动发布不产生"看不见的僵尸任务"。
3. **作为系统管理员**，我需要恢复扫描能识别「仍在运行」与「需要恢复」两种状态，**以便**不会把正在干活的 Task 抢走重跑。
4. **作为系统管理员**，我需要判定依据是「当前没有有效执行权」而不是「心跳看起来旧了」，**以便**判定与租约 / fencing token 的语义一致。
5. **作为系统管理员**，我需要失联判定的宽限期与租约时长同口径，**以便**不出现两个互相打架的"失联"标准。
6. **作为系统管理员**，我需要恢复请求事件走 Outbox 登记，**以便**恢复动作与状态变更同事务，不会出现"改了状态但没派发"的缺口。
7. **作为系统管理员**，我需要多个 Scheduler 实例同时扫描时不会对同一个 Task 重复发起恢复，**以便**恢复风暴不会自我放大。
8. **作为系统管理员**，我需要多个 Maintenance Worker 同时消费同一恢复请求时收敛到同一个结果，**以便**重复投递不产生重复执行。
9. **作为系统管理员**，我需要恢复动作的三件事（标 `LOST`、重排队、登记派发事件）在一个事务里，**以便**不会出现"状态推进了但事件没登记"的永久卡死。
10. **作为系统管理员**，我需要恢复尝试有次数上限，**以便**坏 Task 不会无限重跑烧掉模型与工具调用额度。
11. **作为系统管理员**，我需要超过上限的 Task 进入 `FAILED` 终态并发出事件，**以便**运维能看见并介入。
12. **作为系统管理员**，我需要投递失败的事件能自动退避重试，**以便**一次 MQ 抖动不会永久丢掉一个 Task。
13. **作为系统管理员**，我需要投递重试有退避与次数上限，**以便**坏消息不会把投递器打成活锁。
14. **作为系统管理员**，我需要投递达到上限后停在可诊断的终态，**以便**运维能查到失败原因而不是看到事件凭空消失。
15. **作为系统管理员**，我需要恢复链路在所有 Agent Worker 都失联时仍然能工作，**以便**最需要恢复的场景恰好是恢复能力失效的场景。
16. **作为系统管理员**，我需要失联的 Worker 行被标记出来，**以便**运维能看出哪些实例掉过线。
17. **作为系统管理员**，我需要过期租约在接管时被自动作废，**以便**旧持有者无法继续写入。
18. **作为系统管理员**，我需要恢复出的新 attempt 沿用同一个 Task ID，**以便**会话与消息的归属关系不变。
19. **作为系统管理员**，我需要 Checkpointer 已写而引用缺失时能被补登记，**以便**恢复时能找到正确的 checkpoint。
20. **作为系统管理员**，我需要补登记走既有的幂等登记路径，**以便**不引入第二套引用写入语义。
21. **作为系统管理员**，我需要 Checkpointer 实际状态缺失时能被识别，**以便**不以"引用存在"冒充"状态可用"。
22. **作为用户**，我需要恢复过程在会话里可见，**以便**我知道任务不是死了，而是在恢复。
23. **作为用户**，我需要恢复后的新 attempt 产出新的助手消息，**以便**我最终拿到答案。
24. **作为用户**，我需要恢复不产生重复的助手消息，**以便**对话历史不被污染。
25. **作为用户**，我需要我的会话在我等待期间不被打断，**以便**恢复不干扰我正在做的别的事。
26. **作为用户**，我需要任务最终要么给出答案、要么明确失败，**以便**不会无限期悬着。
27. **作为用户**，我需要「成功但没有消息」这种情况对我可见，**以便**我知道系统出了问题而不是我操作错了。
28. **作为开发人员**，我需要新 attempt 的派发复用现有的 `TASK_CREATED` 契约，**以便**Agent Worker 主流程不需要为恢复开特例。
29. **作为开发人员**，我需要恢复判定与执行分离（Scheduler 只判定、Maintenance Worker 执行），**以便**扫描逻辑与状态写入逻辑各自内聚。
30. **作为开发人员**，我需要投递器可以被多个进程内嵌，**以便**恢复链路不依赖任何单一进程存活。
31. **作为开发人员**，我需要 Scheduler 只依赖数据库、不依赖 RabbitMQ，**以便**MQ 抖动不会停摆判定。
32. **作为开发人员**，我需要新增的进程角色按最小资源集合装配，**以便**新进程不拖着用不上的依赖启动。
33. **作为开发人员**，我需要 `runtime/` 不引入 LangGraph 依赖，**以便**架构分层不被破坏。
34. **作为开发人员**，我需要恢复相关的并发与幂等都有回归用例，**以便**下一个人不会把修复改回去。
35. **作为开发人员**，我需要每个修复都做过变异检验，**以便**断言真的能失败。

---

## 4. 术语澄清与分层落位

| 术语 | 本规格的定义 | 与易混概念的区分 |
|---|---|---|
| **失联（Worker）** | `runtime.worker.last_heartbeat_at` 距今**超过租约时长** | 与 `WorkerStatus.LOST` **不是同一件事** —— 后者是**行上的状态位**，由进程内自判写入；本切片的扫描判据是**租约是否还有效** |
| **有效租约** | 存在 `released_at IS NULL AND expires_at > now()` 的租约行 | **不是**"租约未过期" —— 已 release 但未到期的租约**同样无效**（优雅停机正是这一形态） |
| **有效执行权** | 该 Task / Run 当前**有**有效租约 | 与"Worker 进程还活着"**不等价** —— 进程活着但续租失败也会失权 |
| **恢复** | 把一个失联的 Task 重新推回可执行队列并**让它真的被执行完** | **不是** Resume（从 checkpoint 续跑）；**不是**"把状态改成 QUEUED"就完事 |
| **重排队** | `RUNNING → RETRYING → QUEUED` 两跳同事务 | 与 `TaskStatus.RETRYING` 这个**中间态**是同一件事的两跳 |
| **恢复请求** | Scheduler 判定后登记的一条 Outbox 事件（`TASK_RECOVERY_REQUESTED`） | **不是**恢复动作本身 —— 它只是"请来恢复这个 Task"的**请求** |
| **派发事件** | 让某个 attempt 被执行的 `TASK_CREATED` 事件（`attempt` = 目标 attempt） | 与恢复请求**是两个不同的事件**，语义与消费端行为都不同 |
| **新 attempt** | `attempt` = 该 Task 现有最大 attempt + 1 的 Run | Task ID **不变**（ADR-0032 D2）；**不是**新 Task |
| **缺口检测** | 检出「Task 终态 `SUCCEEDED` 但无 assistant 消息」 | **不是**补偿 —— 原文不可恢复（§10.4） |

**分层落位**：

| 关注点 | 归属层 | 理由 |
|---|---|---|
| 判定"谁需要恢复" | **Runtime 层**（`runtime/recovery/`） | 状态语义是 Runtime 的职责 |
| 执行恢复动作（改状态、登记事件） | **Runtime 层** | 状态推进收口到域 Manager 是既有纪律（ADR-0032 D1） |
| 定时触发判定 | **Runtime 层**（`runtime/scheduler/`） | Scheduler 属 Runtime 侧职责（`CLAUDE.md` §7.1） |
| 读 Checkpointer 实际状态 | **组合层**（`apps/maintenance_worker/`） | 守卫规则十二：`runtime/` 不得 import `langgraph` |
| 投递 Outbox 事件 | **Runtime 层**（复用 `runtime/messaging/`） | 既有边界 |
| 消费恢复请求 | **组合层**（`apps/maintenance_worker/`） | Worker 是跨层边界上的宿主进程 |

---

## 5. 模块职责与边界

### 5.1 Runtime 层新增子包

| 子包 | 职责 | **不做** |
|---|---|---|
| `runtime/recovery/` | 恢复判定（扫描 + 判据）与恢复编排（标 `LOST` → 重排队 → 登记派发事件） | 不碰 Checkpointer、不直接发 MQ |
| `runtime/scheduler/` | 周期性触发判定的**编排**（何时扫、扫多宽） | 不做判定本身、不改状态 |

> 两个子包的名字取自 `runtime/ports/__init__.py` 的规划清单（切片 A D4 明确"本切片不建这三个子包；docstring 的规划清单**不动**"）——
> 本切片**兑现**其中两个（`recovery` 与 `scheduler`）；`lease` 子包不建 —— 租约能力已落在
> `runtime/worker/lease_manager.py`，再建一个子包是**同一职责的两个家**。

### 5.2 Runtime 层既有模块的改动

| 模块 | 改动 |
|---|---|
| `runtime/task/manager.py` | 新增「置 `RETRYING`」与「重排队」两个方法（`transition_task` 之上的一层语义封装） |
| `runtime/task/repository.py` | 新增按状态 / 停滞时长的扫描查询 |
| `runtime/run/repository.py` | 新增按 `task_id` 取**最大 attempt** 的查询 |
| `runtime/worker/repository.py` | 新增「列出某 Task 上无有效租约的 Run」与「标记 Worker `LOST`」 |
| `runtime/outbox/models.py` | `OutboxStatus` 扩一个取值；`OutboxEvent` 加一列 |
| `runtime/outbox/repository.py` | 扩展 `claim_pending`（捞 `RETRYING` 且到期）与 `mark_failed`（区分可重试 / 终态） |
| `runtime/messaging/contracts.py` | `OutboxEventType` 扩一个取值；新增恢复请求消息契约 |
| `runtime/messaging/outbox_publisher.py` | 退避计算与「下次重试时间」的写入 |
| `runtime/event/types.py` | **不动** —— 恢复动作复用现有事件类型 |

### 5.3 组合层新增

| 模块 | 职责 |
|---|---|
| `apps/scheduler/` | 进程入口：定时触发 `runtime/scheduler/` 的判定 |
| `apps/maintenance_worker/` | 进程入口：消费恢复请求 → 调 `runtime/recovery/` 执行恢复 → 读 Checkpointer 补登记引用 |
| `apps/assembly.py` | 新增两个进程角色的装配函数 |

### 5.4 边界上的三条硬约束

1. **`runtime/` 不得 import `langgraph` / `harness`**（守卫规则十二）⇒ Scheduler **读不了 Checkpointer**，
   补登记引用必须由组合层（`apps/maintenance_worker/`）发起。
2. **`apps/` 不得直读环境变量**（守卫规则七）⇒ 新配置项一律经 `Settings`。
3. **`runtime/` 不得 import 事件仓储**（守卫规则十一的镜像）⇒ 恢复动作发事件**经 `EventPort`**，
   不直接写 `runtime/event/repository.py`。

---

## 6. 核心组件与关系

### 6.1 恢复闭环全景

```
┌─ Scheduler 进程（ProcessRole.SCHEDULER：Database only）───────────────────┐
│                                                                           │
│  runtime/scheduler/  ──周期触发──►  runtime/recovery/ 扫描判定            │
│                                          │                                │
│                                          ├─ 条件 A：无有效租约 + 停滞超期 │
│                                          ├─ 条件 B：QUEUED 且派发事件已终态│
│                                          │                                │
│                                          ▼                                │
│                            登记 Outbox 事件（恢复请求）                    │
│                            idempotency_key = recovery:{task_id}:{attempt}│
│                            event_type = TASK_RECOVERY_REQUESTED         │
│                            routing_key  = task.recovery                 │
└───────────────────────────────────────────────────────────────────────────┘
                                    │ 同事务：登记事件 + 不改状态
                                    ▼
┌─ 投递器（可多实例：Agent Worker + Maintenance Worker 各一）──────────────┐
│    FOR UPDATE SKIP LOCKED 互斥 ⇒ 实例间天然安全                          │
│                                    ▼                                     │
│                          exchange ea.events (topic)                      │
└───────────────────────────────────────────────────────────────────────────┘
                                    │
                    ┌───────────────┴────────────────┐
                    ▼                                ▼
        queue ea.maintenance.tasks        queue ea.agent.tasks
                    │                                │
                    ▼                                ▼
┌─ Maintenance Worker（ProcessRole.MAINTENANCE：DB + RabbitMQ）────────────┐
│  消费恢复请求（重复投递 ⇒ 幂等收敛）                                       │
│    ① 旧 Run → LOST                                                      │
│    ② Task RUNNING → RETRYING → QUEUED（同事务两跳）                       │
│    ③ 登记新 attempt 的派发事件（attempt = 旧最大 + 1）                      │
│       idempotency_key = retry:{task_id}:{attempt}                         │
│       event_type = TASK_CREATED   routing_key = task.created             │
│    ④ 补登记缺失的 Checkpoint 引用（读 Checkpointer → register_reference） │
│  同时：内嵌 Outbox 投递器 + 标记失联 Worker 为 LOST                        │
└───────────────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼ （投递器把派发事件发到 ea.agent.tasks）
┌─ Agent Worker（主流程零改动）─────────────────────────────────────────────┐
│  ensure_run(task_id, attempt) → 新 Run (PENDING) → 正常执行 → 回写          │
└───────────────────────────────────────────────────────────────────────────┘
```

### 6.2 组件关系表

| 组件 | 依赖 | 被依赖 |
|---|---|---|
| `runtime/scheduler/` | `runtime/recovery/`（判定） | `apps/scheduler/` |
| `runtime/recovery/` | Task / Run / Worker 仓储 + `OutboxRepository` + `EventPort` | `runtime/scheduler/`、`apps/maintenance_worker/` |
| `runtime/outbox/`（扩） | — | `runtime/recovery/`、`runtime/messaging/` |
| `runtime/messaging/contracts.py`（扩） | — | 投递器 + Maintenance Worker |
| `apps/scheduler/` | `runtime/scheduler/` | — |
| `apps/maintenance_worker/` | `runtime/recovery/` + `runtime/messaging/` + Checkpointer 适配器 | — |

### 6.3 恢复动作的事务边界

**恢复请求被消费后，MW 在一个事务里做三件事**：

| # | 动作 | 幂等锚点 |
|---|---|---|
| ① | 旧 Run → `LOST` | 条件 UPDATE（`WHERE status = from_status`）；已是 `LOST` ⇒ 受影响行数 0 ⇒ **捕获后重读、按"已完成"处理**（与 `TaskManager.request_cancel` 同一模式） |
| ② | Task `RUNNING → RETRYING → QUEUED` | 同上，两跳同事务 |
| ③ | 登记新 attempt 的派发事件 | `outbox_event` 的 `(tenant_id, idempotency_key)` 部分唯一索引 |

> **为什么必须同事务** —— 分开会造出一个**恰好落在恢复判据之外**的缺口：
> 「状态已推进成 `QUEUED`，但派发事件没登记」⇒ 该 Task 的派发事件**不存在** ⇒
> 条件 B 的排除逻辑（事件不在 `PENDING`/`RETRYING`）在"无事件"时**不成立** ⇒ **永久卡死**。
> 分开还有第二个问题：`RETRYING` 与 `QUEUED` 之间若被别的路径插入，
> 就会留下一个既不在待恢复集合、也不在正常执行路径上的 `RETRYING` Task。

### 6.4 恢复动作的事件

恢复动作**复用现有 `AgentEventType`**（17 个取值**一字不动**，不改 DDL CHECK）：

| 时点 | 事件 | 说明 |
|---|---|---|
| 判定出待恢复 | `EXECUTION_PROGRESS` | payload 记「检测到失联 Task、准备恢复」 |
| 旧 Run 标 `LOST` | `TASK_FAILED` | payload 记 `LOST` 与原因（恢复语义下的失败） |
| 恢复完成（重排队） | `EXECUTION_PROGRESS` | payload 记「已重新派发，attempt = N」 |
| 超过恢复上限 | `TASK_FAILED` | payload 记「恢复尝试超限」 |
| 缺口检测命中 | `ERROR` | payload 记「Task 成功但无 assistant 消息」 |

> **为什么不新增事件类型** —— `agent_event_event_type_check` 扩域要改 DDL CHECK，
> 而恢复动作的语义可以由 **`EXECUTION_PROGRESS`（推进）+ `TASK_FAILED`（失败）+ `ERROR`（异常）**
> 这三个现有取值表达完整。**新增取值不是没有代价的**（守卫 M6 组要求 ORM 枚举与 DDL 逐字含顺序一致）。

### 6.5 恢复与执行的竞态

| 竞态 | 收敛机制 |
|---|---|
| 恢复扫描判定的同时，Worker 正在正常推进 Task | 条件 UPDATE（`WHERE status = from_status`）—— 状态机仲裁，**恢复只影响还在 `RUNNING` 的 Task** |
| 旧 Worker 在租约过期后"复活"继续写 | 租约失效 ⇒ `renew` 返回 `False` ⇒ Worker 走失权路径，**不写状态**（既有 `consumer.py:348-353`） |
| 用户取消与恢复撞车 | `TaskManager.request_cancel` 已是"捕获 + 重读 + 按当前状态返回"；恢复侧同构 |
| 同一 Task 被两个 Scheduler 判定 | `outbox_event` 唯一索引 ⇒ 只有一条恢复请求 |
| 同一恢复请求被两个 MW 消费 | ①③ 的条件 UPDATE / 唯一索引 ⇒ 收敛到同一结果 |

---

## 7. 恢复判定规则

### 7.1 待恢复集合

**条件 A —— 执行权失效型**

> Task 处于 `RUNNING`（或 `RETRYING`），其**当前 Run**（该 Task 的最大 attempt）**不存在任何有效租约**，
> 且该 Task 的停滞时长**超过宽限期**。

- 「有效租约」= 存在 `released_at IS NULL AND expires_at > now()` 的租约行；
- 「宽限期」= **`EA_WORKER_LEASE_TTL_SECONDS`**（与切片 B 失联判定**同一口径**，不另立）；
- 「停滞时长」从 Task 的 `updated_at` 起算（状态推进时刷新 —— SQLAlchemy 的 `onupdate`
  在 Core 层 `update()` 下同样生效，已实测）。

**条件 B —— 派发丢失型**

> Task 处于 `QUEUED`，且它的**派发事件不在 `PENDING` / `RETRYING`**（即已发布却没被消费，
> 或投递已终态失败），且停滞时长**超过宽限期**。

### 7.2 「有效租约」的定义为什么不是「租约未过期」

这是本切片**最容易被写错**的一条。

优雅停机时（§1.1 缺口 1），Worker 在 `finally` 里**正常释放**了租约 ⇒
`released_at` **非空**，但 `expires_at` **仍在未来**（TTL 未到）。
若按"租约过期"（`expires_at < now`）判定 ⇒ **漏掉这一整类**。
按"**存在有效租约**"（`released_at IS NULL AND expires_at > now`）判定 ⇒
已释放的租约**不算数** ⇒ 正确命中。

> 换言之：**判据是"当前还有没有人持有执行权"，不是"租约的时间戳过没过期"** ——
> 这与 ADR-0033 D4「执行权校验点落在 Runtime 侧编排层」是**同一条语义**。

### 7.3 条件 B 的排除逻辑为什么必要

一个刚创建、正在排队等 Worker 的 Task，其派发事件**仍在 `PENDING`** ⇒ 条件 B **不命中** ⇒ 不动。

若没有这条排除，**每个排队超过一个宽限期的 Task 都会被反复判为"派发丢失"并重新派发** ——
虽然 Run 层幂等不至于重复执行，但会持续制造噪音事件与额外投递。

### 7.4 死信里的消息怎么办

条件 B 的判据 `事件不在 PENDING / RETRYING` **天然覆盖死信**：
消息被 NACK（`requeue=False`）⇒ 进 `ea.agent.tasks.dlq` ⇒ **消费端从未处理** ⇒
该 Task 的派发事件早已 `PUBLISHED`（不在 `PENDING`/`RETRYING`）⇒ **条件 B 命中** ⇒ 被恢复。

**这就是本切片不实现 DLQ 消费者的原因** —— 死信不是终点，恢复扫描会把那个 Task 捞回来。

### 7.5 判定不做什么

- **不判定 `Task` 处于任何终态** —— `SUCCEEDED` / `FAILED` / `CANCELLED` 一律不动；
- **不判定"有有效租约但执行很久"** —— 慢任务不是坏任务；
- **不判定 `QUEUED` 且派发事件仍在 `PENDING`/`RETRYING`** —— 见 §7.3。

---

## 8. 恢复执行序列

### 8.1 序列

```
Scheduler（周期触发）
  └─ runtime/recovery/ 扫描
       └─ 命中待恢复集合
            └─ 登记恢复请求 Outbox 事件（同事务只登记事件，不改状态）
                 └─ 投递器（任一实例）发到 ea.maintenance.tasks
                      └─ Maintenance Worker 消费
                           ├─ ① 旧 Run → LOST
                           ├─ ② Task RUNNING → RETRYING → QUEUED
                           ├─ ③ 登记新 attempt 的派发事件
                           └─ ④ 补登记缺失的 Checkpoint 引用
                                └─ 投递器把派发事件发到 ea.agent.tasks
                                     └─ Agent Worker 正常消费 → 新 Run → 执行 → 回写
```

### 8.2 恢复请求事件

| 项 | 值 |
|---|---|
| `event_type` | `TASK_RECOVERY_REQUESTED`（**枚举新增成员，追加到末尾**） |
| `routing_key` | `task.recovery` |
| `idempotency_key` | `recovery:{task_id}:{attempt}`（attempt = 被恢复的那个 Run 的 attempt） |
| 消息契约 | 新增 pydantic 模型（`extra="forbid"` + `message_version`，与既有 `TaskDispatchMessage` 同构） |
| 队列 | `ea.maintenance.tasks`（durable）+ 死信队列；交换机**复用** `ea.events` |

### 8.3 新 attempt 的确定

> **`attempt` = 该 Task 现有最大 attempt + 1**（Task ID 不变，ADR-0032 D2）。

- 现有最大 attempt 从 `agent_run` 表按 `task_id` 取；
- **不新增计数列** —— `agent_run.attempt` 已是事实来源；
- 恢复上限的判定同样用它：**最大 attempt ≥ 上限 ⇒ 不再恢复**。

### 8.4 恢复尝试上限

| 项 | 值 |
|---|---|
| 默认上限 | **3**（可配置） |
| 计数口径 | 该 Task 的**最大 `agent_run.attempt`** |
| 超限动作 | Task → **`FAILED`**（终态）+ 发 `TASK_FAILED` 事件 + `error_code = INTERNAL_ERROR` |
| 为何不加列 | `agent_run.attempt` 已是事实来源；Task 表加一列会让"次数"有两个来源 |

### 8.5 新 attempt 怎么被执行

**不改 Agent Worker 主流程** —— 恢复走一条**普通的** `TASK_CREATED` 事件：

| 项 | 值 |
|---|---|
| `event_type` | `TASK_CREATED`（**既有取值，不扩**） |
| `routing_key` | `task.created`（既有） |
| `attempt` | 新 attempt（`TaskDispatchMessage` **已有该字段**） |
| `idempotency_key` | `retry:{task_id}:{attempt}`（**区别于**原始派发事件的 `str(task.id)`） |

消费端 `consumer.py:216` 已经按 `contract.attempt` 调 `ensure_run` ⇒ **零改动**。

> **为什么不新增一个"恢复执行"事件类型** —— 那要求 Worker 侧为它开一条**不同的分支**
> （不同的 Run 建立方式、不同的状态推进顺序）。复用 `TASK_CREATED` 让恢复的执行路径
> **与正常执行路径完全同一条** —— 这是本切片"最小改动"的核心收益。

### 8.6 恢复中的 Session 互斥（单点检查）

恢复前检查：**该 Task 所属 Session 是否已有非终态 Task**？
有 ⇒ **本轮跳过**（等下一轮）；无 ⇒ 继续恢复。

- **只做这一处检查** —— 不把 `session_lock` 接进 Worker 主流程（改切片 B / C 已定链路，另立缺口）；
- 现状如实记录：`session_lock` **生产链路从未接线**（`acquire_session_lock` 只在测试里出现），
  "同一 Session 同时最多一个活动 Run" 这条约束**目前没有强制**；
- 本切片**不修**这个缺口，只**不让恢复放大它**。

### 8.7 失联 Worker 的回收

| 动作 | 范围 |
|---|---|
| Worker 行 → `LOST` | 该 Worker 名下心跳超期的实例（幂等，可重复标记） |
| 过期租约作废 | **不手工处理** —— 新 attempt 的 Worker 调 `acquire()` 时，`_preempt_stale_leases` 自动作废"同 Task 上属于其他 Run"的租约（ADR-0043 D1 的跨 attempt 作用域，**正好覆盖恢复场景**） |
| 行删除 | **不删** —— Worker 行与租约行都是"谁在什么时候持有过执行权"的审计链 |

---

## 9. Outbox 投递可靠性

### 9.1 现状与问题

`mark_failed` 把 `status` 置 `FAILED`（终态），而 `claim_pending` 只捞 `PENDING`
⇒ **投递失败即永久丢失**。

### 9.2 状态机扩展

`OutboxStatus` 扩一个取值：

| 取值 | 语义 |
|---|---|
| `PENDING` | 待投递（**既有**） |
| `PUBLISHED` | 已投递成功（**既有**） |
| `FAILED` | **投递失败且已达重试上限** —— 终态，不再自动重投，留 `last_error` 待人工（**既有取值，语义收窄**） |
| `RETRYING` | **投递失败、可重试** —— 配 `next_attempt_at`，到期后重新可捞（**新增**） |

> **`FAILED` 的语义变了** —— 原义是"投递失败"，新义是"投递失败**且放弃**"。
> 这是一条**语义收窄**，需要在切片 B 规格加就地修订指针（其 §10.3 与排除项表都提到 `FAILED` 语义）。
> **不选**「靠 `next_attempt_at IS NULL` 区分可重试 / 终态」—— 那会让状态、枚举、DDL CHECK 三处的语义对不齐。

### 9.3 重试调度

| 项 | 值 |
|---|---|
| 新增列 | `outbox_event.next_attempt_at`（可空） |
| 退避 | **指数退避 + 封顶**：base × 2^(已失败次数-1)，封顶到 max |
| base / max | 可配置（默认 base 2 秒、max 5 分钟） |
| 领取条件 | `status = 'PENDING'` **或**（`status = 'RETRYING'` 且 `next_attempt_at <= now()`） |
| 最大投递次数 | 可配置（默认 10） |
| 超限动作 | `status = 'FAILED'`（终态）+ `publish_attempt` 保留 + `last_error` 保留 |
| `publish_attempt` | **既有列**，语义扩展为"累计投递次数"（原义是失败次数） |

### 9.4 取代「`FAILED` 事件重投」

切片 B 留给 D 的两条里，「**`FAILED` 事件重投**」被本节的 `RETRYING` 机制**取代**：
可重试的失败**不再终态**，由 `next_attempt_at` 驱动自动重试；
只有超限的失败才停在 `FAILED`。

### 9.5 「幂等命中不发第二条事件」的延续

`create_task` 的既有语义（ADR 切片 B D16）：幂等命中**不发**第二条事件，直接返回既有 Task。
恢复路径**同构** —— 恢复请求事件的幂等键 `recovery:{task_id}:{attempt}` 命中 ⇒ 返回既有事件，**不重复登记**。

---

## 10. Checkpoint 引用修复

### 10.1 需求来源

`CLAUDE.md` §5.3：「Checkpointer 已写入但引用缺失时，由 Runtime 恢复流程**修复引用**；
引用存在但 Checkpointer 实际状态不存在时，由 Runtime 恢复流程**识别并处理**」，
且「**恢复时以 Checkpointer 中实际可用的状态为准**」。

### 10.2 修复路径

**只在恢复路径顺带修复**（不做全量对账扫描）：

1. 组合层（`apps/maintenance_worker/`）读 Checkpointer 的该 thread 的最新 checkpoint；
2. 引用表缺 `(thread_id, checkpoint_id)` ⇒ 调**既有** `CheckpointCoordinator.register_reference` 补登记；
3. **不改 `CheckpointCoordinator` 的公开方法集** —— `register_reference` **本就幂等**，
   且 ADR-0036 D2 **明许跨 Run 复用**（这正是恢复的正常动作）。

### 10.3 「识别并处理」的处理口径

| 情形 | 处理 |
|---|---|
| Checkpointer 有 checkpoint、引用表缺 | **补登记**（§10.2） |
| 引用表有、Checkpointer **没有**对应状态 | **以 Checkpointer 为准** —— 该引用视为无效，不据此恢复；**不删除引用行** |

> **为什么不删除引用行** —— 引用行是**追加日志**；`checkpoint_id` 在新 attempt 里会被复用登记，
> 删除与补登记会互相打架；删除还会丢掉"曾经存在过"的审计线索。

### 10.4 「Task 成功但无 assistant 消息」的缺口

**只检测 + 告警**，不补消息、不重跑：

| 项 | 口径 |
|---|---|
| 检出 | Task `status = SUCCEEDED` 且该 Task 名下**无** `role = assistant` 的消息 |
| 动作 | 发 `ERROR` 事件 + 结构化日志 |
| **不补消息** | **原答案不可恢复** —— 落库失败时 `ERROR` payload 只有 `{code, category, message}`，`MESSAGE_COMPLETED` 不发，答案只在进程内存（§1.1 缺口 3） |
| **不重跑** | 重跑会重放工具调用 ⇒ 外部业务副作用可能重复（违反"重试策略必须考虑工具幂等性"），且超出切片范围 |

> **连带修订** —— 切片 E D20 写的是"缺口留给切片 D 的恢复扫描**补齐**"，
> 而事实是**事后不可补偿，只能让缺口可见**。切片 E 规格与 ADR-0041 需加**就地修订指针**。

---

## 11. 进程与角色

### 11.1 新增进程角色

| 角色 | 资源集合 | 理由 |
|---|---|---|
| `SCHEDULER` | **Database only** | Scheduler 只登记 Outbox 事件；**不直连 MQ** ⇒ MQ 抖动不停摆判定 |
| `MAINTENANCE` | **Database + RabbitMQ** | 消费恢复请求；**不需要 Redis** |

按 `ROLE_RESOURCE_BUILDERS` 的**登记式扩展**（`resource_sets.py:100` 注释明写"新增进程角色时**必须**先在此登记"）。

### 11.2 两个进程的职责

| 进程 | 做什么 | **不**做什么 |
|---|---|---|
| `apps/scheduler/` | 周期触发 `runtime/scheduler/` 的判定；登记恢复请求事件 | **不改 Task / Run 状态**（只登记事件） |
| `apps/maintenance_worker/` | 消费恢复请求 → 执行恢复动作；读 Checkpointer 补登记引用；标记失联 Worker；内嵌 Outbox 投递器 | **不做判定**；**不执行 Agent 图**（那是 Agent Worker 的事） |

### 11.3 为什么判定与执行要分开

- ADR-0032 D2 关心的是"**状态机一旦散落**（切片 B 的 Worker 直接写 status、切片 D 的恢复扫描直接改 status）"；
  判定与执行分离后，**状态写入只发生在执行侧一处**（`runtime/recovery/`），与 Worker 的写入路径各自内聚；
- 判定是**只读**的 ⇒ 可以安全地多实例部署；
- ADR-0012 当初的担忧是"恢复与超时检测被塞进 scheduler 造成职责混淆"——
  本切片的分工是**两个进程各司其职**，不是把两者混进一个。

### 11.4 投递器：可多实例（**就地修订切片 B D15**）

**问题** —— 投递器按切片 B D15 只住在 Agent Worker 进程。
于是：**Agent Worker 全挂时，恢复请求事件永远投不出去** ——
**恢复能力在它最需要的场景里自己停摆**（自指问题）。

**裁决** —— **投递器可多实例**，Maintenance Worker 亦内嵌一个。

| 项 | 值 |
|---|---|
| 实例数 | 1 ~ N（每进程一个） |
| 互斥 | **既有机制**：`claim_pending` 用 `FOR UPDATE SKIP LOCKED` ⇒ 实例间天然互斥 |
| 依据修订 | 切片 B 规格 D15 的**就地修订指针**（不静默覆盖） |
| 为何不改 ADR-0034 | D15 是**切片 B 规格**的条款（ADR-0034 只有 D1 ~ D6）；本条是实施期裁决，按 ADR-0031 就地修订纪律走规格指针 |

---

## 12. 依赖、配置项与装配

### 12.1 新增生产依赖

**无。** —— 全部复用既有依赖（`aio-pika` / `psycopg` / `langgraph-checkpoint-postgres` 已就位）。

### 12.2 新增配置项

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `EA_MAINTENANCE_QUEUE` | `ea.maintenance.tasks` | 维护队列名 |
| `EA_MAINTENANCE_DEAD_LETTER_QUEUE` | `ea.maintenance.tasks.dlq` | 维护队列的死信队列名 |
| `EA_MAINTENANCE_SCAN_INTERVAL_SECONDS` | `30` | 恢复扫描周期 |
| `EA_RECOVERY_MAX_ATTEMPTS` | `3` | 恢复尝试上限 |
| `EA_OUTBOX_RETRY_BASE_SECONDS` | `2` | 退避基数 |
| `EA_OUTBOX_RETRY_MAX_SECONDS` | `300` | 退避封顶 |
| `EA_OUTBOX_MAX_PUBLISH_ATTEMPTS` | `10` | 单事件最大投递次数 |

- 改名理由：`EA_RABBITMQ_*` 是**既有族**（交换机 / 队列 / 死信 / prefetch / 超时 / 心跳），
  维护队列属同一族 → 沿用该族前缀，不另起 `EA_MAINTENANCE_*`；
- **必须同步** `CLAUDE.md` §7.2 的配置项清单（**含数量声明**）与 `backend/.env.example`
  —— 文档一致性守护会核对清单与 `Settings.model_fields` 的**名称集合与数量**。

### 12.3 Schema 变更

**一次版本化脚本**（`V0005`）：

| 变更 | 说明 |
|---|---|
| `outbox_event` 新增列 `next_attempt_at` | 可空 `timestamptz` |
| `outbox_event.status` 的 CHECK 扩域 | 加 `RETRYING`（**追加到末尾**，与 ORM 枚举**逐字含顺序**一致） |
| `outbox_event.event_type` 的 CHECK 扩域 | 加 `TASK_RECOVERY_REQUESTED`（**追加到末尾**） |
| 既有约束处理 | 先 `DROP CONSTRAINT IF EXISTS` 再 `ADD CONSTRAINT`（既有 `V0003` 的做法） |

**约束**：
- 脚本名 `V0005__<英文短横线小写描述>.sql`，编号**连续不复用**；
- 必须追加到 `scripts/init_db.sql` 的 `\ir` 引入段（`test_init_flow.py` 强制每个脚本都在其中登记）；
- **不得出现** `checkpoints` / `checkpoint_blobs` / `checkpoint_writes`（守卫规则十）；
- ORM 侧同步：`OutboxStatus` / `OutboxEventType` 枚举 + `OutboxEvent` 新列；
- ORM ↔ DDL 一致性由既有 M6 组断言守住（约束名逐字一致、CHECK 取值域逐字含顺序一致）。

### 12.4 资源集合变更

| 角色 | 资源集合 |
|---|---|
| `SCHEDULER`（新增） | Database |
| `MAINTENANCE`（新增） | Database + RabbitMQ |

需同步 `test_lifespan.py` 的枚举成员与资源集合断言。

### 12.5 对外端点变化

**无。** —— 本切片不新增、不改动任何 HTTP 端点（§1.3）。

---

## 13. 测试策略与验收标准

### 13.1 必跑测试集（改动 → 必跑映射）

| 改动 | 必跑 |
|---|---|
| `runtime/recovery/`、`runtime/scheduler/` | 新增单元测试 + 集成测试（真实 PG） |
| `runtime/task/manager.py` / `repository.py` | 单元 + 集成 |
| `runtime/outbox/`（扩） | 单元 + 集成（真实 PG） |
| `runtime/messaging/outbox_publisher.py` | 单元 + 集成（真实 RabbitMQ） |
| `runtime/messaging/contracts.py` | 单元（契约校验） |
| `apps/scheduler/`、`apps/maintenance_worker/` | 单元（装配与护栏）+ 集成（进程内 ASGI 不涉及） |
| `infrastructure/resource_sets.py` | `test_lifespan.py` |
| `scripts/sql/V0005` | 集成（DDL 一致性 + `test_init_flow.py`） |
| 文档回填 | `test_docs_consistency.py` + `test_architecture_imports.py` |

### 13.2 测试分层与纪律

- **层标记**：`unit` / `integration`（一个用例恰有一个）；**类别标记**：`contract` / `security` / `database`（可叠加）；
- **真实基础设施**：PostgreSQL 与 RabbitMQ **不 mock**（不引 `fakeredis`、不 mock Redis）；
- **配置唯一入口**：`backend/tests/settings.py`，只读 `EA_TEST_*`；
- **Redis 隔离**：逐用例独立 key 前缀，清理用 `SCAN`（**不用 `KEYS`**）；
- **PG 隔离**：会话级临时库 + 逐用例事务回滚；失败用例**保留现场**并输出脱敏清理命令；
- **变异检验**：每条修复都要"回退即红、恢复即绿"的证据 —— 恢复的并发窗口是概率性的，
  **串行跑绿不能证明修复成立**。

### 13.3 验收标准

| # | 项 | 判据 |
|---|---|---|
| A1 | 优雅停机后 Task 被恢复 | 停掉 Worker ⇒ Task 停滞超宽限期 ⇒ 被判定 ⇒ 恢复 ⇒ **新 attempt 执行完并落 assistant 消息** |
| A2 | 崩溃后 Task 被恢复 | `kill -9` Worker ⇒ 同上 |
| A3 | 正常执行不被抢走 | 有有效租约的 Task **不被判定** |
| A4 | 排队中的 Task 不被重复派发 | 派发事件仍在 `PENDING` ⇒ **不判定** |
| A5 | 派发丢失被捞回 | 派发事件终态 `FAILED` 或消息进了死信 ⇒ 被判定 ⇒ 被重新派发 |
| A6 | 恢复事务原子 | 三件事同事务（注入失败 ⇒ 全部回滚，无"状态推进了但事件没登记"的中间态） |
| A7 | 重复投递幂等 | 同一恢复请求被消费两次 ⇒ **收敛到同一结果**，不重复执行 |
| A8 | 恢复上限 | 超过上限 ⇒ Task `FAILED` + `TASK_FAILED` 事件，**不再重试** |
| A9 | 投递退避 | 投递失败 ⇒ `RETRYING` + `next_attempt_at` ⇒ 到期重新投递 ⇒ 成功则 `PUBLISHED` |
| A10 | 投递超限 | 达上限 ⇒ `FAILED` + `last_error` 保留，**不再自动重投** |
| A11 | 多投递器实例 | 两个实例并发捞 ⇒ **互斥**（`SKIP LOCKED`），不重复投递同一条 |
| A12 | 多 Scheduler 实例 | 并发判定同一 Task ⇒ **只产生一条恢复请求** |
| A13 | 失联 Worker 标记 | 心跳超期 ⇒ Worker 行 `LOST` |
| A14 | 过期租约被作废 | 接管时旧 attempt 的租约被作废 ⇒ 旧持有者无法续租、无法写状态 |
| A15 | Checkpoint 引用补登记 | 引用缺失 ⇒ 恢复流程补登记；引用存在而 Checkpointer 无 ⇒ **不删除引用**、以 Checkpointer 为准 |
| A16 | 缺口可见 | `SUCCEEDED` 但无 assistant 消息 ⇒ 有 `ERROR` 事件 + 日志，**不补消息、不重跑** |
| A17 | Agent Worker 主流程零改动 | 恢复派发走**普通** `TASK_CREATED` 事件，`attempt` = 新值 ⇒ 消费端**未因恢复开任何特例分支** |
| A18 | 配置与文档 | `CLAUDE.md` §7.2 清单与 `Settings.model_fields` **名称集合与数量**一致 |

### 13.4 不做的测试

- **e2e 段** —— 真实 Worker `kill -9` + compose 编排**不属本切片**（ADR-0028 已记录"e2e 用例就位后必须补起 compose 三步"）；
  A1 / A2 用**集成级**等价手段覆盖（进程内模拟失联 + 真实 PG + 真实 RabbitMQ）；
- **覆盖率阈值** —— 不设阈值（尚无真实基线，ADR-0028 D5）。

---

## 14. 明确不在本阶段范围内的内容

| # | 内容 | 去向 |
|---|---|---|
| 1 | Resume（从 checkpoint 续跑） | Phase 3 候选 |
| 2 | DLQ 消费者 / 死信重投运维流程 | Phase 7 运维 |
| 3 | 事件历史清理 / 归档 | Phase 7 |
| 4 | 会话清理 / 数据清理 | Phase 7 |
| 5 | `session_lock` 接入 Worker 主流程 | 单独立项（改切片 B / C 已定链路） |
| 6 | 手动触发扫描端点 / 待恢复列表端点 | Phase 6 管理端 |
| 7 | Task 级独立执行超时配置 | 不做 —— 租约时长即口径 |
| 8 | 工具调用幂等与外部业务状态查询（基线 §9.6 第 4 / 7 步的**实现**） | Phase 4 企业 Tool 系统 |
| 9 | 审批与高风险操作 | Phase 4 |
| 10 | e2e 段与覆盖率阈值 | 分别见 §13.4 与 ADR-0028 D5 |

---

## 15. 交付物清单

| # | 交付物 | 落点 | 票 |
|---|---|---|---|
| 1 | Schema 变更（`next_attempt_at` + 两处 CHECK 扩域） | `scripts/sql/V0005__*.sql` | T01 |
| 2 | `OutboxStatus` / `OutboxEventType` 扩展 + `OutboxEvent` 新列 | `runtime/outbox/models.py` | T01 |
| 3 | Outbox 退避重试（领取条件、`mark_failed` 分流、`next_attempt_at` 写入） | `runtime/outbox/repository.py` / `runtime/messaging/outbox_publisher.py` | T02 |
| 4 | 恢复请求事件类型 + 消息契约 | `runtime/messaging/contracts.py` | T03 |
| 5 | 恢复扫描与判定（条件 A / B） | `runtime/recovery/` | T04 |
| 6 | 恢复编排（标 `LOST` → 重排队 → 登记派发事件，同事务） | `runtime/recovery/` | T05 |
| 7 | `TaskManager` 的 `RETRYING` / 重排队方法 | `runtime/task/manager.py` | T05 |
| 8 | 恢复上限判定与 `FAILED` 收敛 | `runtime/recovery/` | T05 |
| 9 | 缺口检测（`SUCCEEDED` 但无 assistant 消息） | `runtime/recovery/` | T06 |
| 10 | Checkpointer 读能力（按 thread 取最新 checkpoint）+ 引用补登记 | `infrastructure/database/checkpointer.py` + `apps/maintenance_worker/` | T07 |
| 11 | 失联 Worker 标记 | `runtime/worker/repository.py` | T07 |
| 12 | Scheduler 进程入口 | `apps/scheduler/` | T08 |
| 13 | Maintenance Worker 进程入口（含内嵌投递器） | `apps/maintenance_worker/` | T09 |
| 14 | 新增进程角色与资源集合 | `infrastructure/resource_sets.py` | T09 |
| 15 | 拓扑（维护队列 + 死信）与配置项 | `apps/maintenance_worker/topology.py` + `infrastructure/config/settings.py` | T09 |
| 16 | 守卫与文档回填 | `tests/unit/test_architecture_imports.py` + 文档 | T10 |

> **实施记录** —— 十张票**全部落地**（2026-12-08）；逐票的**显式偏离**、
> **变异检验**记录与验收项对照见 §16。

---

## 16. 实施记录

> 实施期按轮次回填。格式参照切片 C 的 §18。

**状态**：**✅ 已落地**（2026-12-08；票据 `EA-2D0-T01` ~ `T10` **全部**实施完毕）。

| 轮次 | 票 | 内容 |
|---|---|---|
| 1 | T01 | Schema 变更（`V0005`）+ ORM 枚举/列扩展 + 7 项配置项（`EA_*` 60 → 67） |
| 2 | T02 | Outbox 投递退避重试（`RETRYING` + `next_attempt_at`）+ ADR-0045 |
| 3 | T03 | 恢复请求消息契约（`TaskRecoveryRequestedMessage`） |
| 4 | T04 | 恢复扫描与判定（条件 A / B）+ `runtime/scheduler/` 编排 |
| 5 | T05 | 恢复编排（三件事同事务）+ 恢复上限 + ADR-0044 |
| 6 | T06 | 缺口检测（只检测 + 告警） |
| 7 | T07 | Checkpointer 按 thread 取最新 checkpoint + 失联 Worker 标记 |
| 8 | T08 | Scheduler 进程入口（`SCHEDULER` 角色：Database only） |
| 9 | T09 | Maintenance Worker 进程入口（`MAINTENANCE` 角色：DB + MQ）+ 拓扑 + 引用补登记接线 |
| 10 | T10 | 守卫断言（规则十一之镜像）+ 文档回填（就地修订指针） |

### 16.1 实施期的**显式偏离**（相对本规格）

| # | 规格写法 | 实施口径 | 理由 |
|---|---|---|---|
| 1 | §15 交付物 #10「引用补登记」整体落 T07 | **能力**（Checkpointer 读 + 仓储方法）落 T07，**接线**落 T09 | 守卫规则十二：`runtime/` 不得 import `langgraph` ⇒ 读 Checkpointer 必须由**组合层**发起，而 `apps/maintenance_worker/` 在 T09 才存在 |
| 2 | §12.2 的 7 项配置项散落在各票 | **同在 T01** 落地 | 文档一致性守护断言「`CLAUDE.md` §7.2 清单 ↔ `Settings.model_fields` **名称集合与数量**一致」；分散落地必让中间态守护变红 |
| 3 | §15 交付物 #14「新增进程角色与资源集合」落 T09 | `SCHEDULER` 角色随 T08、`MAINTENANCE` 随 T09 | 否则 T08 的 Scheduler **无法启动**（角色未登记） |
| 4 | §8.6「Session 互斥单点检查」 | **已落地**（实施期补做）—— `TaskRepository.has_active_in_session` + `RecoveryOrchestrator.recover` 前置单点检查 | 代码审查发现该检查**缺失**会「放大」同会话并发（恢复推进出第二个活动 Task）⇒ 补做。**仍然不把 `session_lock` 接进 Worker 主流程**（ADR-0044 D12 口径不变）：本项只是**恢复路径上的单点检查**，不替代那条约束本身 |
| 5 | §7.1 条件 A「其**当前 Run**不存在有效租约」 | 判据放宽为「该 **Task** 上不存在有效租约」 | 有效租约按 `task_id` 判定（租约表有 `task_id` 列）；「当前 Run 的租约」需先定位 Run，而租约表上 `run_id` **可空**（Task 级接管形态），按 Run 判会漏判 |
| 6 | §12.2 的命名（`EA_MAINTENANCE_QUEUE` 等） | **按表格取值**（表格与同节「改名理由」段**自相矛盾**，见 §17.1 的说明） | 表格是具体取值（裁决结果），理由段是残留表述 |
| 7 | §5.2「`runtime/scheduler/` 编排（何时扫、扫多宽）」 | 调度器放在 `runtime/scheduler/scheduler.py`，**判定器**放在 `runtime/recovery/scan.py` | 与 §5.1 的「判定在 `runtime/recovery/`、编排在 `runtime/scheduler/`」一致；此处只是把 §5.2 的表述与 §5.1 对齐 |
| 8 | §15 交付物 #9 的 Maintenance Worker **复用** Agent Worker 的消息适配器 | 适配器**上移**到组合层根 `apps/messaging.py`（切片 B 的 `apps/agent_worker/messaging.py` **移走**） | 它已被**两个进程**共用 ⇒ 放在 `agent_worker/` 下会让 Maintenance Worker 变成「借用别人的私有模块」；**确认 / 拒绝语义只有一处**（分叉 ⇒ 「消息被确认了但活没干完」只在一半进程里出现） |
| 9 | 三个进程入口各自实现停机信号处理 | 抽到 `apps/lifecycle.py::install_signal_handlers`（**唯一实现**） | 三份**逐字相同**的实现 = 三个独立修改点 ⇒ 某个进程的停机行为与其余两个不一致，而这种不一致**只在真停机时**暴露 |
| 10 | `RecoveryCandidate.reason` 为裸 `str` | 改为 `RecoveryReason` 枚举（`StrEnum`） | 该值会**进事件载荷**（`trigger`）⇒ 是跨进程可观测数据；裸字符串「拼错一个字母」无任何报错，只会让下游静默收到陌生取值 |
| 11 | `RecoveryRequestHandler` 的 `checkpoint_coordinator` / `sessions` 形参为 `Any \| None` | 收窄为 `CheckpointRefPort` / `SessionRepository` | `Any` 等于**放弃类型检查**；组合层拿得到精确类型（`CheckpointCoordinator` 实现 `CheckpointRefPort`）⇒ 签名对不上时 mypy 直接报错 |

### 16.2 变异检验记录

| # | 断言 | 回退即红 |
|---|---|---|
| 1 | `has_valid_lease` 改为「租约未过期」判 | `test_已释放但未到期的租约不算有效` 转红（优雅停机形态被漏判） |
| 2 | `mark_failed` 改为「无条件置 `FAILED`」 | `test_投递失败未达上限即落重试` 转红 |
| 3 | `mark_published` 条件退回只接受 `PENDING` | `test_到期后被重新领取并可重投成功` 转红（永远停在 `RETRYING`） |
| 4 | `claim_pending` 只捞 `PENDING` | `test_到期后被重新领取并可重投成功` 转红 |
| 5 | 恢复编排三件事**不**同事务（事件登记失败不回滚状态） | `test_登记事件失败则状态一并回滚` 转红 |
| 6 | 恢复编排**不**先查幂等键 | `test_重复消费收敛到同一结果` 转红（撞唯一约束） |
| 7 | `OutboxStatus.RETRYING` **不**追加到末尾（插在中间） | ORM ↔ DDL 一致性断言（M6 组）转红 |
| 8 | `runtime/recovery/` import 事件仓储 | 规则十一之镜像断言转红 |
| 9 | 枚举含中文标识符 | 规则九断言转红（`gap_detection.py` 实施期实测） |
| 10 | 恢复编排**不**按当前状态分流（一律走 `RUNNING → RETRYING → QUEUED` 两跳） | `test_RETRYING的任务只重排队` 转红（`RETRYING → RETRYING` 无此边 ⇒ 消息进死信、Task 永久卡住） |
| 11 | 恢复编排**不**比对消息 attempt 与当前最大 attempt | `test_重复投递不打断正在执行的尝试` 转红（把**健康的** attempt 标 `LOST` 并重新派发） |
| 12 | 恢复编排**不**发事件（去掉 `EventPort` 调用） | `test_恢复动作发事件` / `test_超限发失败事件` 转红（恢复过程无痕迹） |
| 13 | 进程入口**不**接 `CheckpointCoordinator` / `SessionRepository`（传 `None`） | `test_进程入口接线了引用补登记` 转红（引用补登记成**死代码**） |
| 14 | Agent Worker **不**声明维护拓扑 | `test_AgentWorker也声明维护拓扑` 转红（维护队列在 Agent Worker 全挂时**不可路由** ⇒ 恢复请求投递失败） |
| 15 | 恢复编排**不**做 Session 互斥单点检查 | `test_同会话另有活动任务则本轮跳过` 转红（恢复会**放大**同会话并发） |
| 16 | 进程目录下**放一份**消息适配器副本 | `test_没有进程私有的消息适配器副本` 转红（确认 / 拒绝语义分叉成两份） |
| 17 | 进程入口**自带一份** ``_install_signal_handlers`` | `test_进程入口不重复实现信号处理` 转红（停机语义分叉成三份） |
| 18 | 进程入口**不**接共享的信号处理 | `test_进程入口使用共享的信号处理` 转红（抽出来了但没人用） |
| 19 | `has_valid_lease` **忽略**注入的参考时刻（按真实时钟判） | `test_租约判定与停滞判定用同一个时刻` 转红（一次判定的两个判据用了两个时钟） |

### 16.3 验收项对照

§13.3 的 A1 ~ A18 **全部落地**（A1 / A2 / A3 / A4 / A5 / A6 / A7 / A8 / A9 / A10 / A11 / A12 / A13 / A14 / A15 / A16 / A17 / A18）。
其中 **A1 / A2（优雅停机 / 崩溃后被恢复并跑完）** 由集成级等价手段覆盖
（进程内模拟失联 + 真实 PG + 真实 RabbitMQ）—— **e2e 段按 §13.4 不在本阶段**。

**代码审查后的补做**（2026-12-08）让三项验收从「口径成立」变成「**行为被测到**」：

| 验收项 | 补做前 | 补做后 |
|---|---|---|
| **A8**（恢复上限 ⇒ `FAILED` + 事件） | 状态收敛有测；**事件没发**（编排器未接 `EventPort`） | 编排器接 `EventPort` ⇒ 超限发 `TASK_FAILED`（`test_超限发失败事件`） |
| **A15**（Checkpoint 引用补登记） | 只被**源码断言**覆盖（接线存在）；**行为**无测 | 新增**行为级**集成用例（真实 `CheckpointCoordinator` + 真实 PG）：登记成功、登记的是**旧 Run**、无 checkpoint 时不登记（`tests/integration/database/test_maintenance_recovery_handler.py`） |
| **A16**（恢复动作发事件使其可观测） | 判定 / 恢复 / 超限三处**都没发** | 三处均接 `EventPort`（`test_恢复动作发事件` / `test_超限发失败事件` / `test_判定出待恢复发事件`） |

### 16.4 遗留（不在本阶段，但已记录）

| # | 项 | 去向 |
|---|---|---|
| 1 | `session_lock` 生产链路**从未接线**（「同一 Session 同时最多一个活动 Run」**目前没有强制**） | 单独立项 —— 改切片 B / C 已定链路（ADR-0044 D12） |
| 2 | Resume（从 checkpoint 续跑） | Phase 3 候选（ADR-0044 D2） |
| 3 | DLQ 消费者 / 死信重投运维流程 | Phase 7 运维 |
| 4 | 事件历史清理 / 归档、会话清理 / 数据清理 | Phase 7 |
| 5 | e2e 段（真实 Worker `kill -9` + compose 编排） | ADR-0028 记录的「e2e 用例就位后必须补起 compose 三步」 |

---

## 17. Further Notes

### 17.1 决策清单（`/grill-me` 六轮访谈，逐项裁决）

| # | 决策 | 裁决 |
|---|---|---|
| **D1** | **切片的范围** | **G1 恢复闭环 + G2 投递可靠性 + G3 消息缺口可见化**；排除 DLQ 消费者（运维）、清理 / 归档 / 超时检测（Phase 3 / 7） |
| **D2** | **恢复的粒度** | **不做 Resume** —— 基线验收原文是"Worker 重启后**可以恢复任务**"，不等于"从 checkpoint 续跑"；`(b)` 归 Phase 3 |
| **D3** | **重新投递怎么做** | **新建一条 Outbox 事件**（新 `event_id`、新 `idempotency_key`），走既有投递链路 —— 与 `create_task` 同构；不动 `status = 'PUBLISHED'` 的旧事件 |
| **D4** | **进程形态** | **两个进程**：Scheduler 只判定与编排，Maintenance Worker 执行动作 —— 对齐基线 §9.3 / §9.6，且化解 ADR-0012 的"职责混淆"担忧 |
| **D5** | **Checkpoint 引用修复口径** | **只增不减**：缺则补登记（用既有 `register_reference`）；引用存在而 Checkpointer 无 ⇒ 以 Checkpointer 为准，**不删除**引用行 |
| **D6** | **"待恢复"的权威判据** | **"当前没有有效执行权"**（不存在 `released_at IS NULL AND expires_at > now` 的租约）+ 停滞超宽限期；**不是**"租约过期"（漏判优雅停机） |
| **D7** | **恢复尝试上限** | **默认 3 次**，以该 Task 的**最大 `agent_run.attempt`** 计数（不加列）；超限 ⇒ `FAILED` + `TASK_FAILED` 事件 |
| **D8** | **恢复动作的中转路径** | **经 Outbox**：Scheduler 登记恢复请求事件 ⇒ 投递到维护队列 ⇒ MW 执行 —— 保住"状态与事件同事务"的一致性 |
| **D9** | **恢复请求的事件类型** | **新增 `TASK_RECOVERY_REQUESTED`**（扩 CHECK 域）—— `event_type` 的语义要能自证；消费端行为与 `TASK_CREATED` 完全不同 |
| **D10** | **Outbox 退避重试** | **扩 `OutboxStatus` 加 `RETRYING`** + 新增 `next_attempt_at` 列；指数退避 + 封顶 + 次数上限；超限 ⇒ `FAILED` 终态 |
| **D11** | **assistant 消息缺口** | **只检测 + 告警** —— 原答案**不可事后恢复**；不补消息（污染对话历史）、不重跑（副作用可能重复） |
| **D12** | **Session 互斥** | **只在恢复路径单点检查**；**不**把 `session_lock` 接进 Worker 主流程（改切片 B / C 已定链路，另立缺口） |
| **D13** | **恢复动作的事务边界** | **三件事同事务** —— 分开会造出"状态推进了但派发事件没登记"的永久卡死 |
| **D14** | **恢复请求的事件类型 vs 派发事件** | 恢复请求 = **新类型**；新 attempt 的派发 = **复用 `TASK_CREATED`**（`attempt` 字段已有）⇒ **Agent Worker 主流程零改动** |
| **D15** | **并发与终态容忍** | 复用既有原语（唯一索引 + 条件 UPDATE + `ensure_run` 读回）；**捕获"已是终态"的 `InvalidStateTransitionError` → 重读 → 按"已完成"处理**（与 `request_cancel` 同模式，**不改** `mark_lost` 的严格语义） |
| **D16** | **失联 Worker 的回收范围** | 标 `LOST` + **不删任何行**；过期租约**不手工处理**（`acquire()` 的跨 attempt 作废正好覆盖）；恢复动作发事件使其可观测 |
| **D17** | **Checkpoint 引用修复** | **只在恢复路径顺带修复**（不做全量对账）；`register_reference` **已幂等且明许跨 Run 复用** ⇒ 不扩 Ports，保 ADR-0033 D12 的终局结论 |
| **D18** | **投递器归属** | **可多实例** —— Maintenance Worker 亦内嵌（**就地修订**切片 B D15）；理由是恢复能力的自指问题 |
| **D19** | **进程角色** | **新增 `SCHEDULER`（DB only）与 `MAINTENANCE`（DB + MQ）** —— 最小资源集合；Scheduler 不直连 MQ ⇒ MQ 抖动不停摆判定 |
| **D20** | **验收与测试口径** | 单元 + 集成（**真 PG + 真 RabbitMQ**，不 mock）；覆盖三种停机形态 + 事务边界 + 退避 + 幂等 + 并发；**不做 e2e** |
| **D21** | **运维入口** | **不提供**手动触发 / 待恢复列表端点 —— Phase 1 不开发管理后台；恢复动作发流式事件即可观察 |

### 17.2 与既有文档的关系

- 本规格**新增**两份 ADR：**ADR-0044**（故障恢复契约）与 **ADR-0045**（Outbox 投递可靠性）——
  一 ADR 一主题（ADR-0031 D1），下一个可用编号为 `0044`；
- 需**就地修订**（加指针，不静默覆盖，ADR-0031 D3）：
  - 切片 B 规格 §10.3 与排除项表（`FAILED` 语义收窄 + `retry` 取代「`FAILED` 重投」）；
  - 切片 B 规格 D15（投递器可多实例）；
  - 切片 C 规格 §16 排除项（Resume 明确不做，进 Phase 3）；
  - 切片 E 规格 §10.3 / D20（缺口改为"只检测告警"）；
  - 切片 A 规格 D8 的理由（"维护 Worker 在切片 D 才存在"这一前提已成立）；
- 文档一致性守护要求（`test_docs_consistency.py`）：
  - 根 `README.md` 阶段表**必须**新增一行，子阶段列**必须含字面量 `Phase 2.0d`** ——
    现「切片 D（故障恢复）」行的子阶段列**不含** `Phase X.Y`，**不可解析**（守护规则四 / 五按
    `Phase \d+\.\d+[A-Za-z]?` 提取）；本规格落地时一并修正；
  - 台账 `docs/development/README.md` 的映射表与阶段文档清单表**必须**同步登记。

### 17.3 本规格的取舍来源

2026-12-08 `/grill-me` 的六轮决策访谈（共 21 项裁决，见 §17.1）。五条最关键的：

- ① **判据是"有效执行权"而不是"租约过期"** —— 优雅停机正常释放租约，
  按"过期"判会**漏掉整整一类**；这条判据的措辞直接决定扫描器的实现；
- ② **恢复的末端复用 `TASK_CREATED`** —— `TaskDispatchMessage` 已有 `attempt` 字段，
  于是"新 attempt 重跑"**不需要改消息契约、不需要 Resume、不需要改 Agent Worker 主流程**；
- ③ **投递器可多实例** —— 恢复的**目的**是处理 Worker 失联，而投递器只住在 Worker 里
  ⇒ 最需要恢复的场景恰好是恢复能力自己停摆的场景（自指问题）；
- ④ **缺口只可见、不可补** —— 事实是原答案不在任何持久化位置；
  与其补一条假的 assistant 消息污染对话历史，不如让缺口被看见；
- ⑤ **判定与执行分两个进程** —— 状态写入只发生在执行侧一处，
  对齐 ADR-0032 D2 关心的"状态机散落"，也兑现 ADR-0012 当初的职责边界。
