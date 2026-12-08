# ADR-0044：故障恢复契约（判据、事务边界、进程形态与事件复用）

- **状态**：Accepted（2026-12-08 项目负责人裁决）
- **日期**：2026-12-08
- **来源**：Phase 2 切片 D（故障恢复）规格 —— [phase-2.0d-fault-recovery.md](../development/phase-2.0d-fault-recovery.md)
  §7（恢复判定规则）、§8（恢复执行序列）、§11（进程与角色）、§17.1 D1 ~ D21
- **关联**：
  [ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与就地修订纪律）、
  [ADR-0032](0032-runtime-orchestration-state-and-concurrency-contract.md) D2（Task / Run 迁移表 · `LOST` 是终态）、
  D4（过期锁可抢占）、D6（恢复流程与锁的时序耦合属切片 D）、
  [ADR-0033](0033-runtime-ports-session-and-error-contract.md) D4（执行权校验点在 Runtime 侧编排层）、
  [ADR-0042](0042-phase-2-slice-c-streaming-and-observability.md) D12（Ports 不需扩宽的终局结论）、
  [ADR-0034](0034-runtime-messaging-contract-and-queue-topology.md)（消息契约与队列拓扑）、
  [ADR-0036](0036-checkpoint-reference-run-decoupling.md) D2（跨 Run 复用 checkpoint 是恢复的正常动作）、
  [ADR-0041](0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1（切片序列 A → B → E → C → D）、
  [ADR-0043](0043-worker-lease-preemption-scope-and-idempotent-registration.md) D1（租约抢占只跨 attempt）、
  [ADR-0012](0012-maintenance-worker-app-entry.md)（`apps/maintenance_worker/` 在 Phase 2 创建）、
  `CLAUDE.md` §4 红线 1 / 3 / 4 / 5 / 8 / 13、§5.2（Session / Task / Run 粒度）、
  §5.3（Checkpoint 管理）、§5.9（AgentEngine 执行契约与 Engine → Runtime 边界）、§6.1（架构守卫十二条）
- **正式基线位置**：`Enterprise Agent V2.0 架构与实现设计文档.md` §9.3（Maintenance Worker Pool）、
  §9.4（Worker 执行流程）、§9.5（Lease、Heartbeat 和 Fencing Token）、§9.6（故障恢复）、
  §十九 Phase 2 验收（「Worker 重启后可以恢复任务」）
- **CLAUDE.md 位置**：§4、§5.2、§5.3、§5.9、§6.1、§6.2
- **裁决人**：项目负责人

## 问题

基线 Phase 2 的**唯一验收项**是「**Worker 重启后可以恢复任务**」。
到切片 D 开工时（2026-12-08），这条链路上：

- **协议有** —— `RunStatus.LOST` 枚举有、`PENDING → LOST` 迁移边有
  （ADR-0032 D2 明写「不可省」）、`RUNNING → RETRYING → QUEUED` 迁移边有；
- **表有** —— `worker_lease`、`execution_checkpoint_ref`、`outbox_event` 都在；
- **端点无、扫描器无** —— `apps/scheduler/` 只有 docstring，
  `apps/maintenance_worker/` 目录不存在，`runtime/recovery/` 子包不存在；
- **`RunManager.mark_lost` 零生产调用方**、`TaskStatus.RETRYING` 零生产触发。

更严重的是三条**做错了就永远回不来**的链路级缺口：

### 缺口 1 —— 优雅停机后 Task 永久卡在 `RUNNING`

停机路径上，drain 超时**取消**在途 handler task ⇒ 抛出的
`asyncio.CancelledError` 在 Python 3.11 里继承 `BaseException` 而非 `Exception`
⇒ **越过** `except Exception` ⇒ `_reject` 与 `_acknowledge` **都不执行**
⇒ 消息**未确认**（不是 NACK，不进死信）⇒ Broker 重投 ⇒ 重投后命中既有 Run
（`RUNNING`）⇒ 状态闸门判「非 `PENDING` → 不执行」⇒ **直接 ACK**。

**Task 就此永远停在 `RUNNING`**，且没有任何代码路径会把它捞出来。

### 缺口 2 —— 消息投递失败即永久丢失

（已由 [ADR-0045](0045-outbox-delivery-reliability.md) 独立裁决 —— 本 ADR 不重复该主题。）

### 缺口 3 —— assistant 消息落库失败的缺口事后补不回

落库失败时发出的 `ERROR` 事件 payload 只有 `{code, category, message}`，
`MESSAGE_COMPLETED` 在落库失败时**不发** ⇒ **原答案只存在于进程内存**。

**结论**：切片 E D20 写的「留给切片 D 的恢复扫描**补齐**」在事实上**无法补齐**。

## 决策

### D1 · 切片的范围

**G1 恢复闭环 + G2 投递可靠性 + G3 消息缺口可见化**。排除 DLQ 消费者（运维）、
清理 / 归档 / 超时检测（Phase 3 / 7）。

### D2 · 不做 Resume（从 checkpoint 续跑）

基线验收原文是「Worker 重启后**可以恢复任务**」，**不等于**「从 checkpoint 续跑」。
「从 checkpoint 续跑」归 Phase 3 候选。

本期靠**工具幂等键 + 外部业务状态查询**兜底（基线 §9.6 恢复八步的第 4 / 7 步仍适用，
第 3 / 5 步退化为「Run 是否 `LOST`」）。

### D3 · 重新投递走新建 Outbox 事件

新 `event_id`、新 `idempotency_key`，走既有投递链路 —— 与 `create_task` 同构；
**不动** `status = 'PUBLISHED'` 的旧事件。

### D4 · 判定与执行分两个进程

| 进程 | 做什么 | **不**做什么 |
|---|---|---|
| Scheduler | 周期触发判定；**只登记**恢复请求事件 | **不改** Task / Run 状态 |
| Maintenance Worker | 消费恢复请求 → 执行恢复动作；读 Checkpointer 补登记引用；标记失联 Worker | **不做**判定；**不执行** Agent 图 |

**为什么分开** —— ADR-0032 D2 关心的是「状态机一旦散落」；分离后
**状态写入只发生在执行侧一处**，与 Worker 的写入路径各自内聚。
判定是**只读**的 ⇒ 可以安全地多实例部署。ADR-0012 当初「恢复与超时检测被塞进
scheduler 造成职责混淆」的担忧因此化解 —— 不是把两者混进一个，是**两个进程各司其职**。

### D5 · Checkpoint 引用修复口径：只增不减

- Checkpointer 有 checkpoint、引用表缺 ⇒ **补登记**（用既有 `register_reference`）；
- 引用表有、Checkpointer **没有**对应状态 ⇒ 以 **Checkpointer 为准**，
  该引用视为无效，**不据此恢复**，**不删除引用行**。

**为什么在恢复路径顺带修复**（不做全量对账扫描）——
`register_reference` **已幂等**且**已明许跨 Run 复用**（ADR-0036 D2）⇒
不扩 Ports，保 ADR-0042 D12 的终局结论。

**为什么是组合层发起** —— 守卫规则十二：`runtime/` 不得 import `langgraph` ⇒
**Scheduler 读不了 Checkpointer**，补登记必须由 `apps/maintenance_worker/` 发起。

### D6 · 「待恢复」的权威判据：「当前没有有效执行权」

> **有效租约** = 存在 `released_at IS NULL AND expires_at > now()` 的租约行。

**不是**「租约过期」—— 优雅停机时 Worker 在 `finally` 里**正常释放**了租约 ⇒
`released_at` **非空**但 `expires_at` **仍在未来**。按「租约过期」判 ⇒
**漏掉整整一类**。按「存在有效租约」判 ⇒ 已释放的租约**不算数** ⇒ 正确命中。

**宽限期** = `EA_WORKER_LEASE_TTL_SECONDS`（与切片 B 的失联判定**同一口径**，不另立）——
两个互相打架的「失联标准」正是要避免的。

> **就地修订（2026-12-08 · 实施期补做）** —— `now()` 取「**本次判定的参考时刻**」，
> **可由调用方注入**（`has_valid_lease(..., now=...)`）。**理由**：一次判定里的
> 两个判据（「停滞超宽限期」与「租约仍有效」）**必须用同一个时刻** ——
> 两个时钟 ⇒ 边界上的 Task 会得到**自相矛盾**的结论（按时刻 A 算它停滞超期，
> 按时刻 B 算它还有有效租约），且结论取决于实现细节而非业务事实。
> **时钟口径不变** —— 租约的 `expires_at` 由 `LeaseManager` 按**应用侧**时钟写入，
> 判定也按应用侧时钟比较 ⇒ 写与读**同一个钟**（不引入数据库 `now()` 的节点间偏差）。

### D7 · 恢复尝试上限：默认 3 次

计数口径是该 Task 的**最大 `agent_run.attempt`**（**不加计数列** ——
`agent_run.attempt` 已是事实来源，加列会让「次数」有两个来源）。
超限 ⇒ Task → `FAILED`（终态）+ 发 `TASK_FAILED` 事件 + `error_code = INTERNAL_ERROR`。

### D8 · 恢复动作经 Outbox 中转

Scheduler 登记恢复请求事件 ⇒ 投递到维护队列 ⇒ MW 执行 ——
保住「状态与事件**同事务**」的一致性。

### D9 · 恢复请求事件类型单列

新增 `TASK_RECOVERY_REQUESTED`（**扩 CHECK 域**）——
`event_type` 的语义要能自证；消费端行为与 `TASK_CREATED` **完全不同**。

### D10 · Outbox 退避重试

见 [ADR-0045](0045-outbox-delivery-reliability.md)（独立 ADR，一主题一份）。

### D11 · assistant 消息缺口：只检测 + 告警

**不补消息**（原答案不可恢复，造一条假的 assistant 消息会污染对话历史）、
**不重跑**（重跑会重放工具调用 ⇒ 外部业务副作用可能重复）。

### D12 · Session 互斥只在恢复路径单点检查

恢复前检查「该 Task 所属 Session 是否已有非终态 Task」⇒ 有则**本轮跳过**。

**不把 `session_lock` 接进 Worker 主流程**（改切片 B / C 已定链路，另立缺口）——
现状如实记录：`session_lock` 生产链路从未接线，「同一 Session 同时最多一个活动 Run」
这条约束**目前没有强制**；本切片**不修**它，只**不让恢复放大它**。

### D13 · 恢复动作的事务边界：三件事同事务

| # | 动作 |
|---|---|
| ① | 旧 Run → `LOST` |
| ② | Task `RUNNING → RETRYING → QUEUED`（两跳同事务） |
| ③ | 登记新 attempt 的派发事件 |

**分开会造出一个恰好落在恢复判据之外的缺口**：
「状态已推进成 `QUEUED`，但派发事件没登记」⇒ 该 Task 的派发事件**不存在** ⇒
条件 B 的排除逻辑（事件不在 `PENDING`/`RETRYING`）在「无事件」时**不成立**
⇒ **永久卡死**。

### D14 · 恢复请求与派发事件是**两个不同的事件**

- **恢复请求** = 新类型（`TASK_RECOVERY_REQUESTED`）；
- **新 attempt 的派发** = **复用 `TASK_CREATED`**（`attempt` 字段已有）
  ⇒ **Agent Worker 主流程零改动**。

### D15 · 并发与终态容忍：复用既有原语

唯一索引 + 条件 UPDATE + `ensure_run` 读回。捕获「已是终态」的
`InvalidStateTransitionError` → **重读** → 按「已完成」处理
（与 `request_cancel` 同模式，**不改** `mark_lost` 的严格语义）。

### D16 · 失联 Worker 的回收范围

标 `LOST` + **不删任何行**（Worker 行与租约行都是审计链）；
过期租约**不手工处理**（`acquire()` 的跨 attempt 作废正好覆盖）；
恢复动作发事件使其可观测。

### D17 · Checkpoint 引用修复只在恢复路径顺带修复

见 D5。

### D18 · 投递器归属：可多实例

Maintenance Worker 亦内嵌一个投递器。**就地修订**切片 B D15。

**理由是恢复能力的自指问题** —— 投递器只住在 Worker 里 ⇒
**Agent Worker 全挂时，恢复请求事件永远投不出去** ——
恢复能力在它最需要的场景里自己停摆。

### D19 · 进程角色

新增 `SCHEDULER`（**Database only**）与 `MAINTENANCE`（**Database + RabbitMQ**）——
最小资源集合；**Scheduler 不直连 MQ** ⇒ MQ 抖动不停摆判定。

### D20 · 验收与测试口径

单元 + 集成（**真 PG + 真 RabbitMQ**，不 mock）；覆盖三种停机形态 +
事务边界 + 退避 + 幂等 + 并发；**不做 e2e**（ADR-0028 已记录「e2e 用例就位后
必须补起 compose 三步」）。

### D21 · 不提供运维入口

不提供手动触发 / 待恢复列表端点 —— Phase 1 不开发管理后台；
恢复动作发流式事件即可观察。

## 后果

### 正面

- **基线 Phase 2 的唯一验收项有了落点** —— Worker 重启后 Task 能被恢复并跑完；
- **状态写入收口到一处** —— 执行侧（`runtime/recovery/`）与 Worker 路径各自内聚；
- **恢复能力不依赖任何单一进程存活** —— 投递器可多实例。

### 代价与取舍

- **多两个进程** —— Scheduler 与 Maintenance Worker（ADR-0012 已预留后者）；
- **「缺口可见」不等于「缺口可补」** —— 成功但无 assistant 消息的 Task 只能告警，
  用户拿不到答案（这是**事实约束**，不是实现取舍）；
- **`session_lock` 仍未接线** —— 「同一 Session 同时最多一个活动 Run」这条约束
  在本期**依然没有强制**（D12 明写）。

### 不做

Resume、DLQ 消费者、事件历史清理 / 归档、会话清理、Task 级独立执行超时、
`session_lock` 接入 Worker 主流程、手动触发 / 待恢复列表端点、
工具调用幂等与外部业务状态查询（归 Phase 4）。

## 修订与追溯

- **就地修订**（加指针，不静默覆盖）：
  - 切片 B 规格 D15（投递器可多实例 —— D18）；
  - 切片 C 规格 §16 排除项（Resume 明确不做，进 Phase 3 —— D2）；
  - 切片 E 规格 §10.3 / D20（缺口改为「只检测告警」 —— D11）；
  - 切片 A 规格 D8 的理由（「维护 Worker 在切片 D 才存在」这一前提已成立）；
  - ADR-0041（缺口补偿口径修订 —— D11）；
- **落地实现**：`EA-2D0-T04`（判定）、`EA-2D0-T05`（编排 + 上限）、
  `EA-2D0-T06`（缺口检测）、`EA-2D0-T08`（Scheduler）、`EA-2D0-T09`（Maintenance Worker）。
- **代码审查后的补做**（2026-12-08，实施期补做，**决策条款本身未变**）：
  - **D12 的单点检查已接线** —— `TaskRepository.has_active_in_session` +
    `RecoveryOrchestrator.recover` 前置检查（同会话另有非终态 Task ⇒ 本轮跳过）；
    **D12 的另一半（不把 `session_lock` 接进 Worker 主流程）保持原样**；
  - **D16 的事件可观测已接线** —— 判定 / 恢复 / 超限三处均发事件
    （经 `EventPort`，不直连事件仓储）；
  - **Checkpoint 引用补登记已接线**（D5）—— 组合层构造
    `CheckpointCoordinator` 与 `SessionRepository`，用**旧 Run** 的标识补登记
    （新 attempt 的 Run 此刻还不存在）。
- **组合层的去重与归属**（2026-12-08，实施期补做，**架构裁决不变**）：
  - **消息适配器上移到组合层根**（`apps/messaging.py`）—— 它被 Agent Worker
    与 Maintenance Worker **共用** ⇒ 确认 / 拒绝语义**只有一处**；
    切片 B D17 的「落在组合层」裁决**不变**，变的只是组合层内的位置
    （切片 B §14 D17 已加就地修订指针）；
  - **停机信号处理抽到 `apps/lifecycle.py`** —— 三个进程入口**不再各带一份**。
