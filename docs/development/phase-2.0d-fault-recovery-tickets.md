# Phase 2.0d · Ticket 拆分索引与票面

> 本页是 **Phase 2.0d（切片 D · 故障恢复）** 的票据拆分结果。
>
> - **唯一需求依据** 是
>   [`phase-2.0d-fault-recovery.md`](./phase-2.0d-fault-recovery.md)（下称「规格」）。
>   **不引入规格未定义的功能**；规格未覆盖处的分叉点已在 §二逐条裁决并落到对应票。
> - 内部编号 `EA-2D0-Txx` 用于代码注释与提交信息追溯。
> - **本阶段不新增 GitHub Issue**（沿用第二代承载方式，见 `docs/development/README.md` §三）。
> - 决策留痕：**ADR-0044**《故障恢复契约》（由 **T05** 落地回填）与
>   **ADR-0045**《Outbox 投递可靠性》（由 **T02** 落地回填）——
>   **两份 ADR 尚未产出**（文件随对应票创建），**不静默覆盖**既有 ADR。
>   编号已占用，下一个可用编号为 `0046`。

---

## 一、票一览

| 内部编号 | 标题 | 阻塞于（Blocked by） | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-2D0-T01` | Schema 变更（`V0005`）+ 枚举/列扩展 + 7 项配置项 | 无（可立即开始） | 基础设施 · 配置 | ✅ 已实施 |
| `EA-2D0-T02` | Outbox 退避重试（`RETRYING` 状态 + 退避写入）+ ADR-0045 | T01 | Runtime | ✅ 已实施 |
| `EA-2D0-T03` | 恢复请求消息契约（`TaskRecoveryRequestedMessage`） | T01 | Runtime | ✅ 已实施 |
| `EA-2D0-T04` | 恢复扫描与判定（条件 A / B） | T01、T03 | Runtime | ✅ 已实施 |
| `EA-2D0-T05` | 恢复编排（标 `LOST` → 重排队 → 登记派发事件，同事务）+ 恢复上限 + ADR-0044 | T03、T04 | Runtime | ✅ 已实施 |
| `EA-2D0-T06` | 缺口检测（`SUCCEEDED` 但无 assistant 消息 → 告警） | T04 | Runtime | ✅ 已实施 |
| `EA-2D0-T07` | Checkpointer 读能力 + 失联 Worker 标记（仓储/基础设施层能力） | 无（可立即开始） | Runtime · 基础设施 | ✅ 已实施 |
| `EA-2D0-T08` | Scheduler 进程入口（`SCHEDULER` 角色：Database only） | T01、T03、T04 | 组合层 | ✅ 已实施 |
| `EA-2D0-T09` | Maintenance Worker 进程入口（`MAINTENANCE` 角色：DB + MQ）+ 拓扑 + 引用补登记接线 | T02、T05、T07、T08 | 组合层 | ✅ 已实施 |
| `EA-2D0-T10` | 守卫测试改写与新增断言 + 文档回填（就地修订指针） | T01 ~ T09 全部 | 测试 · 文档 | ✅ 已实施 |

> **实施状态（2026-12-08）** —— 十张票**全部实施完毕**；
> 逐票的落地内容、实施期的**显式偏离**与**变异检验**记录见
> [`phase-2.0d-fault-recovery.md`](./phase-2.0d-fault-recovery.md) §16。

> **票据编号沿用规格 §15 的交付物归属** —— 规格已把 16 项交付物钉到 T01 ~ T10，
> 本页**不重排编号**，只细化每票的边界、前置依赖与验收项。

> **对规格 §15 的三处边界细化**（均在 §二「边界细化」表内给出理由，**不改规格结论**）：
>
> | # | 规格 §15 的写法 | 本拆票的写法 | 理由 |
> |---|---|---|---|
> | ① | 配置项落 T09 | **7 项配置项整体落 T01** | 文档一致性守护断言「`CLAUDE.md` §7.2 清单 ↔ `Settings.model_fields` **名称集合与数量**一致」；配置项分散在多票落地 ⇒ 中间态清单与模型不一致 ⇒ 守护变红。**必须同票落地** |
> | ② | 引用补登记落 T07 | **能力（Checkpointer 读 + 仓储方法）落 T07，接线落 T09** | 守卫规则十二：`runtime/` 不得 import `langgraph` ⇒ 读 Checkpointer 的动作必须由组合层（`apps/maintenance_worker/`）发起；`apps/maintenance_worker/` 在 T09 才存在 |
> | ③ | 枚举扩展随 DDL 同票（T01） | **保持**（枚举与 CHECK 扩域**必须**同票） | 守卫 M6 组断言 ORM 枚举与 DDL CHECK 取值域**逐字、含顺序**一致 ⇒ 分票落地必在中间态变红 |

---

## 二、阻塞图与推荐实施顺序

```text
   T01（Schema + 枚举 + 7 项配置项）
          │
          ├──► T02（Outbox 退避重试 · ADR-0045）
          ├──► T03（恢复请求消息契约）
          │         │
          │         ▼
          └──► T04（恢复扫描与判定）
                    │
        ┌───────────┼───────────┐
        ▼           ▼           │
   T05（恢复编排   T06（缺口     │
    · ADR-0044）   检测）        │
        │                        │
   T08（Scheduler 进程）         │
        │                        │
        └───────────┬────────────┘
                    ▼
   T07（Checkpointer 读 + Worker LOST 标记）──┐
                    │                          │
                    ▼                          ▼
   T09（Maintenance Worker 进程 + 拓扑 + 引用补登记接线）
                    │
                    ▼
   T10（守卫 + 文档回填）
```

| 轮次 | 票 | 说明 |
|---|---|---|
| 1 | T01 | **必须最先** —— Schema、ORM 枚举/列、7 项配置项一次备齐；后续所有票都要用 `RETRYING` 状态、`next_attempt_at` 列与新增配置项 |
| 2 | T02、T03 | 两票**可并行**：T02 在 Outbox 侧做退避，T03 在契约侧加消息模型；二者只在「`OutboxEventType` 枚举已扩展」这一点上有交集（该点由 T01 解决） |
| 3 | T04 | 恢复判定 —— 依赖 T03 的契约（恢复请求消息体）与 T01 的 `RETRYING` 状态（条件 B 的排除逻辑） |
| 4 | T05、T06、T07 | T05 依赖 T04（判定产出的待恢复对象）；T06 依赖 T04（扫描骨架与 `EventPort` 注入点）；**T07 可与之并行**（只加仓储/基础设施层能力，不依赖前序） |
| 5 | T08 | Scheduler 进程入口 —— 依赖 T04（判定）、T03（契约）、T01（配置项）；本票只**判定与登记事件**，不改状态 |
| 6 | T09 | Maintenance Worker 进程入口 —— 依赖 T05（执行恢复）、T07（补登记所需能力）、T02（投递器退避语义）、T08（Scheduler 才能产生恢复请求，端到端验收需要它） |
| 7 | T10 | 守卫测试改写 + 文档回填 —— **切片 D 收官** |

### 边界细化（对规格 §15 的三处细化，理由见 §一）

| # | 细化 | 影响 |
|---|---|---|
| ① | 7 项配置项（`EA_MAINTENANCE_QUEUE` / `EA_MAINTENANCE_DEAD_LETTER_QUEUE` / `EA_MAINTENANCE_SCAN_INTERVAL_SECONDS` / `EA_RECOVERY_MAX_ATTEMPTS` / `EA_OUTBOX_RETRY_BASE_SECONDS` / `EA_OUTBOX_RETRY_MAX_SECONDS` / `EA_OUTBOX_MAX_PUBLISH_ATTEMPTS`）与 `CLAUDE.md` §7.2 清单同步（**60 → 67 项**）、`backend/.env.example` 模板同步**同在 T01** | T02 / T05 / T08 / T09 只**读**配置项，不再各自新增字段 |
| ② | T07 只交付**能力**（Checkpointer 按 thread 取最新 checkpoint、Worker 标 `LOST` 的仓储方法）；**「在恢复路径里调用 `register_reference` 补登记」这条接线随 T09 落地**（组合层才能读 Checkpointer） | 守卫规则十二 |
| ③ | `OutboxStatus.RETRYING` 与 `OutboxEventType.TASK_RECOVERY_REQUESTED` 的**枚举成员与 DDL CHECK 扩域必须同在 T01** | 守卫 M6（ORM ↔ DDL 逐字、含顺序一致） |

### 本轮实施的分叉点裁决（2026-12-08）

规格 §1 ~ §17 已把行为**全部裁死**（§17.1 二十一项裁决）。实施期仍会遇到下列分叉点，预先裁决如下：

| # | 分叉点 | 裁决 |
|---|---|---|
| **J1** | **条件 B 怎么找「那个派发事件」？** | 取该 Task 的**最新一条 `TASK_CREATED` 事件**（按 `created_at` 倒序，`aggregate_id = task_id`），判其 `status` 是否在 `PENDING` / `RETRYING`。**不按 `idempotency_key` 反查** —— 恢复链路自己会登记 `retry:{task_id}:{attempt}` 的新派发事件，按键反查会命中**新**事件而漏判**旧**事件已终态的场景（规格 §7.3 的排除逻辑会失效） |
| **J2** | **`FAILED` 语义收窄后，既有 `mark_failed` 调用方怎么办？** | 只有一个调用方（`OutboxPublisher.publish_batch`）⇒ 语义收窄**不留后门**：`mark_failed` 按「是否达重试上限」分流为 `RETRYING` 或 `FAILED` 两种终局，**不再有「无条件置 `FAILED`」的路径** |
| **J3** | **`publish_attempt` 的计数口径** | 语义扩展为「**累计投递次数**」（原义是失败次数）。**每次领取并尝试投递即 +1**（含成功的那次）—— 只有这样「达上限 ⇒ 停 `FAILED`」的上限才是「总投递次数上限」而非「失败次数上限」，与规格 §9.3「最大投递次数」一致 |
| **J4** | **退避时长怎么算？** | `base × 2^(已失败次数 - 1)`，封顶 `max`。**首次失败**（已失败 1 次）⇒ `base × 2^0 = base`（规格 §9.3 的公式按「已失败次数」计） |
| **J5** | **`claim_pending` 改名吗？** | **不改名** —— 语义扩展为「领取 `PENDING` 或已到期的 `RETRYING`」；改名会让既有调用方与测试一起改，而语义变化在 docstring 里写清即可 |
| **J6** | **恢复请求事件的 `aggregate_type` / `aggregate_id` 是什么？** | `aggregate_type = "task"`、`aggregate_id = task_id`（与既有 `TASK_CREATED` 事件**同形**）—— 判定侧与条件 B 的查询因此可以复用同一条 `aggregate_id` 口径 |
| **J7** | **恢复动作发事件走谁？** | 经 `EventPort`（`runtime/ports/event_port.py`）—— `runtime/recovery/` **不 import** `runtime/event/repository.py`（规格 §5.4 硬约束 3）。`EventManager` 实例由组合层注入 |
| **J8** | **恢复编排发事件时 Task 已是 `QUEUED`，事件归属怎么算？** | `EventManager.publish` 的归属由 **Task 行反查**（租户/会话），与 Task 当前状态无关 ⇒ 恢复后发的事件归属仍然正确，**不需要**额外的归属修正逻辑 |
| **J9** | **两跳状态推进（`RUNNING → RETRYING → QUEUED`）失败在中间怎么办？** | 两跳在**同一事务**内 ⇒ 中间态不可见；失败即整事务回滚，**无「卡在 `RETRYING`」的 Task** |
| **J10** | **「已是终态」的容错怎么判？** | 捕获 `InvalidStateTransitionError` → **重读当前状态** → 若已是终态（`SUCCEEDED` / `FAILED` / `CANCELLED`）⇒ 按「已完成」处理并**不再恢复**；若是别的非法迁移 ⇒ **原样抛出**（规格 D15 / 与 `request_cancel` 同模式，**不改** `mark_lost` 的严格语义） |
| **J11** | **`register_reference` 补登记时 `run_id` 填谁？** | 填**新 attempt 的 Run**（ADR-0036 D2 允许跨 Run 复用同一 checkpoint）—— 补登记的是「这个 Task 的这个 thread 上确实有 checkpoint」这一事实 |
| **J12** | **「引用存在但 Checkpointer 无」怎么落？** | 以 **Checkpointer 为准**：视为该引用无效，**不据此恢复**，**不删除引用行**（规格 §10.3）。**不做自动删除** —— 引用行是追加日志 |
| **J13** | **缺口检测的告警事件类型？** | `ERROR`（既有枚举，规格 §6.4）—— 不新增枚举成员、不改 DDL CHECK（`agent_event_event_type_check` 不动） |
| **J14** | **Scheduler 登记恢复请求事件时要不要同时改状态？** | **不改** —— 只登记事件（规格 §11.2）；状态推进只发生在 T05（执行侧），收口一处 |
| **J15** | **`session_lock` 在恢复路径的单点检查怎么做？** | **只读检查**：该 Task 所属 Session 是否有**非终态** Task ⇒ 有则**本轮跳过**。**不接** `session_lock` 的加解锁路径（规格 §8.6 / D12） |
| **J16** | **投递器多实例要不要改 `OutboxPublisher`？** | **不改** —— 多实例安全靠既有的 `FOR UPDATE SKIP LOCKED`（规格 §11.4）；投递器本身无状态 |
| **J17** | **拓扑由谁声明？** | 沿用切片 B 纪律：**只有 Worker 进程声明拓扑**（投递器只 publish）⇒ `ea.maintenance.tasks` + 其死信队列由 **Maintenance Worker**（T09）声明；`ea.events` 交换机**复用**既有 |
| **J18** | **新 attempt 的派发事件 `idempotency_key`** | `retry:{task_id}:{attempt}`（区别于原始派发事件的 `str(task.id)`）—— 规格 §8.5 |
| **J19** | **恢复请求事件的 `idempotency_key`** | `recovery:{task_id}:{attempt}`，其中 `attempt` = **被恢复的那个 Run 的 attempt**（规格 §8.2）—— 命中即返回既有事件，**不重复登记**（规格 §9.5） |
| **J20** | **恢复上限用哪个数？** | 该 Task 的**最大 `agent_run.attempt`**（不加列，规格 §8.4）⇒ 需 `RunRepository` 新增「按 `task_id` 取最大 attempt」的查询 |
| **J21** | **规格 §12.2 的命名理由与表格冲突** | 表格写 `EA_MAINTENANCE_QUEUE` / `EA_MAINTENANCE_DEAD_LETTER_QUEUE`，而同节「改名理由」要求「不另起 `EA_MAINTENANCE_*` 前缀」⇒ **以表格为准**（具体取值是裁决结果，理由段是残留表述），并在 T10 的**就地修订指针**里订正规格 §12.2 的理由段。**实施期如需改名，先问项目负责人** |

---

## 三、票面

### EA-2D0-T01：Schema 变更（`V0005`）+ 枚举/列扩展 + 7 项配置项

**1. 实施目标**

把本切片的**三处数据面变更**与**七项配置项**一次备齐：
`outbox_event` 多一列 `next_attempt_at`、两处 CHECK 扩域（`status` 加 `RETRYING`、
`event_type` 加 `TASK_RECOVERY_REQUESTED`），以及本切片需要的七个配置入口。
目的是让后续所有票**只读**这些事实，不必再动 Schema 与配置面。

**2. 当前代码现状**

- `runtime/outbox/models.py`：`OutboxStatus` 三个取值（`PENDING` / `PUBLISHED` / `FAILED`）、
  `OutboxEvent` 无 `next_attempt_at` 列；`event_type` 的 CHECK 文本由
  `enum_check_sqltext("event_type", OutboxEventType)` 生成（**枚举是唯一来源**）；
- `runtime/messaging/contracts.py`：`OutboxEventType` **只有** `TASK_CREATED` 一个成员；
- `scripts/sql/` 现有 `V0001` ~ `V0004`，`V0005` 号段空闲；
- `scripts/init_db.sql` 用 `\ir` 引入各版本化脚本（`test_init_flow.py` 强制每个脚本都在其中登记）；
- `Settings` 当前 **60** 个字段（`CLAUDE.md` §7.2 的清单声明与之一致，由
  `test_docs_consistency.py` 双向断言）；
- `backend/.env.example` 与 `Settings.model_fields` 逐字段对应（`test_config_consistency.py`）。

**3. 修改文件或模块范围**

- 新增：`scripts/sql/V0005__*.sql`（文件名用英文短横线小写描述）
- 修改：`scripts/init_db.sql`（`\ir` 引入段追加 `V0005`）
- 修改：`backend/src/enterprise_agent/runtime/outbox/models.py`
- 修改：`backend/src/enterprise_agent/runtime/messaging/contracts.py`（`OutboxEventType`）
- 修改：`backend/src/enterprise_agent/infrastructure/config/settings.py`
- 修改：`backend/.env.example`
- 修改：`CLAUDE.md` §7.2（配置项清单与**数量声明 60 → 67**）
- 新增测试：`backend/tests/unit/test_outbox_models.py`（或并入既有 ORM 断言用例）、
  `backend/tests/integration/database/test_v0005_outbox_retry.py`

**4. 前置依赖** —— 无。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **新列** | `outbox_event.next_attempt_at`，**可空** `timestamptz` —— 空 = 不参与退避调度 |
| **CHECK 扩域** | `status` 加 `RETRYING`；`event_type` 加 `TASK_RECOVERY_REQUESTED`。**两个新成员都追加到末尾** —— 守卫 M6 要求 ORM 枚举与 DDL 取值域**逐字、含顺序**一致，插在中间会让既有库的 CHECK 顺序与枚举漂移 |
| **既有约束处理** | 先 `DROP CONSTRAINT IF EXISTS` 再 `ADD CONSTRAINT`（沿用 `V0003` 的既有做法）；约束名沿用 `check_constraint_name` 生成的名字（`outbox_event_status_check` / `outbox_event_event_type_check`） |
| **ORM 侧** | `OutboxStatus` 加 `RETRYING = "RETRYING"`；`OutboxEventType` 加 `TASK_RECOVERY_REQUESTED = "TASK_RECOVERY_REQUESTED"`；`OutboxEvent` 加 `next_attempt_at` 列（可空、时区感知） |
| **脚本纪律** | 文件名 `V0005__<英文短横线小写描述>.sql`；**编号连续不复用**；追加到 `scripts/init_db.sql` 的 `\ir` 引入段；**不得出现** `checkpoints` / `checkpoint_blobs` / `checkpoint_writes`（守卫规则十） |
| **脚本幂等** | 全部语句可重复执行（`ADD COLUMN IF NOT EXISTS` / `DO` 块做约束存在性判断） |
| **7 项配置项** | `EA_MAINTENANCE_QUEUE`（`ea.maintenance.tasks`）/ `EA_MAINTENANCE_DEAD_LETTER_QUEUE`（`ea.maintenance.tasks.dlq`）/ `EA_MAINTENANCE_SCAN_INTERVAL_SECONDS`（`30`）/ `EA_RECOVERY_MAX_ATTEMPTS`（`3`）/ `EA_OUTBOX_RETRY_BASE_SECONDS`（`2`）/ `EA_OUTBOX_RETRY_MAX_SECONDS`（`300`）/ `EA_OUTBOX_MAX_PUBLISH_ATTEMPTS`（`10`） |
| **配置项纪律** | 经 `Settings` 唯一入口（守卫规则七）；`.env.example` 逐项登记；**连接池参数不得硬编码**（守卫规则八） |
| **文档同步** | `CLAUDE.md` §7.2 清单**追加 7 个变量名**并把数量声明改为 **67** —— 文档一致性守护按**名称集合与数量**双向断言 |
| **不碰** | 不改 `agent_event_event_type_check`（恢复动作复用既有事件类型，规格 §6.4）；不建 Checkpointer 表；不改 `runtime.agent_task` / `runtime.agent_run` |

**6. 测试要求**

- 集成（真实 PG）：`V0005` 执行后 `outbox_event` 有 `next_attempt_at` 列；
  `status` 的 CHECK 接受 `RETRYING`、拒绝任意乱值；`event_type` 的 CHECK 接受
  `TASK_RECOVERY_REQUESTED`；
- 集成：`V0005` **重复执行**不报错（幂等）；
- 单元：ORM 枚举 ↔ DDL CHECK 取值域**逐字、含顺序**一致（守卫 M6 组既有断言须仍绿）；
- 单元：`Settings` 新增 7 个字段的默认值与 `.env.example` 模板值一致
  （`test_config_consistency.py` 既有断言须仍绿）；
- 单元：`CLAUDE.md` §7.2 清单与 `Settings.model_fields` **双向一致**（数量 67）
  （`test_docs_consistency.py` 既有断言须仍绿）。

**7. 验收标准**

- [ ] `V0005` 脚本存在并被 `init_db.sql` 引入；
- [ ] `outbox_event.next_attempt_at` 列存在（可空）；
- [ ] 两处 CHECK 扩域，**新成员在末尾**；
- [ ] ORM 侧枚举与新列同步；
- [ ] 7 项配置项落地，`.env.example` 同步；
- [ ] `CLAUDE.md` §7.2 清单与数量声明（67）同步；
- [ ] `test_docs_consistency.py` / `test_config_consistency.py` / ORM↔DDL 一致性断言全绿。

---

### EA-2D0-T02：Outbox 退避重试（`RETRYING` 状态 + 退避写入）+ ADR-0045

**1. 实施目标**

让**一次投递失败不再是永久丢失**：投递失败的事件进入 `RETRYING` 并带一个
「下次可领取时刻」，到期后被重新领取投递；反复失败到上限才停在 `FAILED` 终态，
并保留失败原因供运维查。

**2. 当前代码现状**

- `runtime/outbox/repository.py`：`claim_pending` 只捞 `status = 'PENDING'`；
  `mark_failed` **无条件**置 `FAILED` 并 `publish_attempt + 1`；**没有** `next_attempt_at` 相关方法；
- `runtime/messaging/outbox_publisher.py`：`publish_batch` 固定轮询、单条失败即
  `mark_failed` 并继续下一条；**无退避计算**；
- 既有部分唯一索引 `UNIQUE (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL`
  与 `FOR UPDATE SKIP LOCKED` 抢占**已在位**（多投递器实例天然互斥）。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/runtime/outbox/repository.py`
- 修改：`backend/src/enterprise_agent/runtime/messaging/outbox_publisher.py`
- 新增：`docs/adr/0045-outbox-delivery-reliability.md`
- 修改：`docs/adr/README.md`（索引登记）
- 新增测试：`backend/tests/unit/test_outbox_publisher.py`（扩展）、
  `backend/tests/integration/database/test_outbox_retry.py`

**4. 前置依赖** —— T01（`next_attempt_at` 列、`RETRYING` 状态、三个退避配置项）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **领取条件** | `status = 'PENDING'` **或**（`status = 'RETRYING'` **且** `next_attempt_at <= now()`）；沿用 `FOR UPDATE SKIP LOCKED`（J5：方法名不变） |
| **`mark_failed` 分流** | 按「是否已达最大投递次数」分流：**未达** ⇒ `RETRYING` + 写 `next_attempt_at`；**已达** ⇒ `FAILED`（终态）+ 保留 `last_error`（J2：不留「无条件置 `FAILED`」的后门路径） |
| **退避公式** | `base × 2^(已失败次数 - 1)`，封顶 `max`（J4）；base/max 取自配置项 |
| **`publish_attempt` 口径** | 语义扩展为「**累计投递次数**」，每次领取并尝试投递即 +1（含成功那次）（J3） |
| **成功路径** | `mark_published` 条件更新（`status = 'PENDING'`）**扩展为同时接受 `RETRYING`** ⇒ 重投成功也能落到 `PUBLISHED` |
| **超限终态** | `status = 'FAILED'` + `last_error` 保留 + **不再自动重投**（规格 §9.3） |
| **语义收窄** | `FAILED` 的含义由「投递失败」收窄为「投递失败**且已达上限、放弃**」⇒ **不静默覆盖**：在 ADR-0045 与 `runtime/outbox/models.py` 的 docstring 里写明，并在 T10 给**切片 B 规格 §10.3 与排除项表**加就地修订指针 |
| **取代旧路径** | 「`FAILED` 事件重投」由 `RETRYING` + `next_attempt_at` 机制**取代**（规格 §9.4）—— 不保留「捞 `FAILED` 重投」的旁路 |
| **ADR-0045** | 一个主题一份 ADR：Outbox 投递可靠性（状态机、退避、上限、`FAILED` 语义收窄、取代旧路径）。**不写**恢复契约（那是 ADR-0044） |

**6. 测试要求**

- 集成（真实 PG）：投递失败 ⇒ `status = 'RETRYING'` **且** `next_attempt_at` 非空
  **且** 早于「立即到期」；
- 集成：`next_attempt_at` 未到 ⇒ **不被领取**；到期 ⇒ 被领取；
- 集成：重投成功 ⇒ `PUBLISHED`；
- 集成：连续失败达上限 ⇒ `FAILED` + `last_error` 保留，**且不再被领取**；
- 集成：**两个投递器实例并发领取** ⇒ 互斥（`SKIP LOCKED`），同一条事件**不被投递两次**；
- 单元：退避时长随失败次数指数增长并**封顶**到 `max`；
- 单元：达上限的分流判定（`publish_attempt` 与 `EA_OUTBOX_MAX_PUBLISH_ATTEMPTS` 的比较）；
- 单元：`mark_published` 对 `RETRYING` 行的条件更新**能成功**（回归）。

**7. 验收标准**

- [ ] 投递失败不再永久丢失（进 `RETRYING` + `next_attempt_at`）；
- [ ] 到期可重投，成功落 `PUBLISHED`；
- [ ] 达上限停 `FAILED` 且保留 `last_error`；
- [ ] 多投递器实例互斥、不重复投递；
- [ ] `FAILED` 语义收窄已记入 ADR-0045 与代码 docstring；
- [ ] ADR-0045 已写并在 `docs/adr/README.md` 登记。

---

### EA-2D0-T03：恢复请求消息契约（`TaskRecoveryRequestedMessage`）

**1. 实施目标**

给「请来恢复这个 Task」这件事一个**跨进程的消息契约** ——
Scheduler 登记的恢复请求事件，其载荷必须能被 Maintenance Worker 严格解析，
且**能被识别为「这是恢复请求」而不是「派发执行」**（两者语义与消费端行为完全不同）。

**2. 当前代码现状**

- `runtime/messaging/contracts.py`：`TaskDispatchMessage`（`extra="forbid"` + `message_version`）
  与 `parse_task_dispatch`（**不合契约即抛**，`message_version` 必须显式存在）**已就位**，
  是新契约的同构模板；
- `OutboxEventType` 已在 T01 加上 `TASK_RECOVERY_REQUESTED`。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/runtime/messaging/contracts.py`
- 新增测试：`backend/tests/unit/test_messaging_contracts.py`（扩展）

**4. 前置依赖** —— T01（`OutboxEventType` 已含 `TASK_RECOVERY_REQUESTED`）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **模型形状** | 新增 `TaskRecoveryRequestedMessage`（pydantic，`frozen=True`、`extra="forbid"`），字段与 `TaskDispatchMessage` **同构**：`message_version` / `event_id` / `tenant_id` / `task_id` / `session_id` / `attempt` |
| **`attempt` 语义** | = **被恢复的那个 Run 的 attempt**（不是新 attempt）—— 消费端据此知道「要恢复的是哪一次尝试」 |
| **解析函数** | `parse_task_recovery_request` —— 与 `parse_task_dispatch` **同纪律**：不合契约即抛 `pydantic.ValidationError`，**版本字段必须显式存在** |
| **版本号** | `message_version` 当前恒为 `1`；消费端遇到不认识���版本**拒绝**而不是尽力解析 |
| **身份字段** | `tenant_id` **不可信**，只作日志与交叉校验（与既有契约同一纪律） |
| **不扩枚举** | 不新增 `AgentEventType` 成员（恢复动作用既有 `EXECUTION_PROGRESS` / `TASK_FAILED` / `ERROR`） |

**6. 测试要求**

- 单元：合法载荷往返（构造 → `model_dump_json` → 解析 → 字段逐字相等）；
- 单元：缺字段 / 多字段 / 类型错 / **缺 `message_version`** ⇒ 抛 `ValidationError`；
- 单元：版本字段不认识 ⇒ 抛错（不宽容解析）；
- 单元：与 `TaskDispatchMessage` **形状一致**（同构断言：字段集合相同）。

**7. 验收标准**

- [ ] `TaskRecoveryRequestedMessage` 与 `parse_task_recovery_request` 落地；
- [ ] 解析纪律与既有契约同构（不合契约即抛、版本必须显式）；
- [ ] 契约单测全绿；
- [ ] 未新增 `AgentEventType` 成员、未改 `agent_event_event_type_check`。

---

### EA-2D0-T04：恢复扫描与判定（条件 A / B）

**1. 实施目标**

让系统能**回答一个问题**：「哪些 Task 现在没人管了？」
产出一份**只读**的待恢复清单 —— 判定本身不改任何状态、不发任何消息，
只登记一条「请来恢复这个 Task」的 Outbox 事件。

**2. 当前代码现状**

- `runtime/recovery/` 子包**不存在**；`runtime/scheduler/` 子包**不存在**
  （`runtime/ports/__init__.py` 的规划清单里提到过，本切片兑现其中两个）；
- `runtime/task/status_machine.py`：`RUNNING → RETRYING`、`RETRYING → QUEUED`、
  `QUEUED → FAILED` 三条边**已在**迁移表里；
- `runtime/run/manager.py`：`mark_lost` **已实现**（委托 `transition_run`）但**零生产调用方**；
- `runtime/task/manager.py`：`transition_task` 是**唯一状态收口点**（条件 UPDATE + 租户校验）；
- `runtime/worker/repository.py`：有 `list_preemptable_by_task` / `list_active_by_worker`，
  **没有**「某 Task 上是否存在有效租约」的查询，也**没有**「按心跳超期列 Worker」的查询；
- `runtime/task/repository.py` / `runtime/run/repository.py`：**没有**按状态/停滞时长的扫描查询，
  也没有「按 `task_id` 取最大 attempt」的查询。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/recovery/`（判定器 + 仓储扫描查询）
- 新增：`backend/src/enterprise_agent/runtime/scheduler/`（周期触发判定的**编排**）
- 修改：`backend/src/enterprise_agent/runtime/task/repository.py`
- 修改：`backend/src/enterprise_agent/runtime/run/repository.py`
- 修改：`backend/src/enterprise_agent/runtime/worker/repository.py`
- 新增测试：`backend/tests/unit/test_recovery_scan.py`、
  `backend/tests/integration/database/test_recovery_scan.py`

**4. 前置依赖** —— T01（`RETRYING` 状态是条件 B 排除逻辑的一部分）、
T03（恢复请求契约）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **条件 A（执行权失效型）** | Task 处于 `RUNNING`（或 `RETRYING`）⇒ 其**当前 Run**（该 Task 的**最大 attempt**）**不存在有效租约** ⇒ 且 Task 的停滞时长（从 `updated_at` 起算）**超过宽限期** |
| **有效租约的定义** | 存在 `released_at IS NULL AND expires_at > now()` 的租约行。**不是**「租约未过期」—— 已 release 但未到期的租约**同样无效**（优雅停机正是这一形态） |
| **宽限期口径** | **取 `EA_WORKER_LEASE_TTL_SECONDS`**（与切片 B 的失联判定**同一口径**，不另立） |
| **条件 B（派发丢失型）** | Task 处于 `QUEUED` ⇒ 且它的派发事件**不在 `PENDING` / `RETRYING`** ⇒ 且停滞超宽限期 |
| **派发事件的取法** | 该 Task 的**最新一条 `TASK_CREATED` 事件**（`aggregate_id = task_id`，按 `created_at` 倒序）（J1） |
| **判定不做什么** | 不判定任何**终态** Task（`SUCCEEDED` / `FAILED` / `CANCELLED`）；不判定「有有效租约但执行很久」；不判定「`QUEUED` 且派发事件仍在 `PENDING`/`RETRYING`」 |
| **登记而非改状态** | 命中 ⇒ **只登记**一条恢复请求 Outbox 事件（同事务只登记事件，**不改** Task/Run 状态）（J14） |
| **恢复请求事件** | `event_type = TASK_RECOVERY_REQUESTED`、`routing_key = task.recovery`、`aggregate_type = "task"`、`aggregate_id = task_id`、`idempotency_key = recovery:{task_id}:{attempt}`（J6 / J18 / J19） |
| **幂等命中** | 幂等键命中 ⇒ **返回既有事件**，**不重复登记**（规格 §9.5） |
| **Session 单点检查** | 该 Task 所属 Session 是否有**非终态** Task ⇒ 有则**本轮跳过**（J15）；**只读检查**，不接 `session_lock` 加解锁路径 |
| **分层** | 判定与编排**分离**：`runtime/scheduler/` 只做「何时扫、扫多宽」，**不做判定本身、不改状态**；判定在 `runtime/recovery/` |
| **只读性** | 判定器**不写** Task/Run 状态（唯一写入是 Outbox 事件登记）⇒ 多实例部署安全 |

**6. 测试要求**

- 集成（真实 PG）：
  - 有**有效租约**的 `RUNNING` Task ⇒ **不判定**（A3）；
  - 无有效租约、停滞超期 ⇒ **判定命中**；
  - **已 release 但未到期**的租约 ⇒ **判定命中**（优雅停机形态，D6 的核心）；
  - `QUEUED` 且派发事件仍在 `PENDING` ⇒ **不判定**（A4）；
  - `QUEUED` 且派发事件 `FAILED`（终态失败）⇒ **判定命中**（A5 的前半）；
  - 停滞**未超**宽限期 ⇒ **不判定**；
  - 终态 Task ⇒ **不判定**；
- 集成：命中 ⇒ `outbox_event` 有一条 `TASK_RECOVERY_REQUESTED`，
  `idempotency_key = recovery:{task_id}:{attempt}`；
- 集成：**两个判定实例并发判定同一 Task** ⇒ **只产生一条**恢复请求（A12，唯一索引兜底）；
- 集成：同一 Session 已有非终态 Task ⇒ **本轮跳过**；
- 单元：宽限期取自 `EA_WORKER_LEASE_TTL_SECONDS`（**不另立阈值**）。

**7. 验收标准**

- [ ] 条件 A / B 判定实现，判据为「**有效执行权**」而非「租约过期」；
- [ ] 有效租约定义含 `released_at IS NULL AND expires_at > now()`；
- [ ] 宽限期与租约时长同口径；
- [ ] 判定只登记事件、**不改状态**；
- [ ] 并发判定只产生一条恢复请求；
- [ ] 集成用例覆盖 A3 / A4 / A5 的判定侧。

---

### EA-2D0-T05：恢复编排（标 `LOST` → 重排队 → 登记派发事件，同事务）+ 恢复上限 + ADR-0044

**1. 实施目标**

让「判定出待恢复」**真的变成「恢复完成」**：
旧 Run 标 `LOST`、Task 两跳重排队、登记新 attempt 的派发事件 ——
**三件事在同一个事务里**，不会出现「状态推进了但派发事件没登记」的永久卡死；
并给反复失败的 Task 一个**次数上限**。

**2. 当前代码现状**

- `runtime/run/manager.py`：`mark_lost`（`→ LOST`，终态）**已实现**、零生产调用方；
- `runtime/task/manager.py`：`transition_task` 是唯一状态收口点，
  **没有**「置 `RETRYING`」与「重排队」的语义封装；
- `runtime/task/status_machine.py`：`RUNNING → RETRYING` 与 `RETRYING → QUEUED`
  两条边**已在**迁移表里；
- `runtime/run/manager.py`：`ensure_run` **已幂等**（先查 → SAVEPOINT 内插 → 撞
  `(task_id, attempt)` 读回）—— 新 attempt 的建 Run 路径现成；
- `runtime/messaging/contracts.py`：`TaskDispatchMessage.attempt` **已有该字段**，
  消费端已按它建 Run ⇒ **恢复链路末端零改动**；
- `runtime/run/repository.py`：**没有**「按 `task_id` 取最大 attempt」的查询。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/runtime/task/manager.py`
- 修改：`backend/src/enterprise_agent/runtime/run/repository.py`
- 修改：`backend/src/enterprise_agent/runtime/recovery/`（编排器）
- 新增：`docs/adr/0044-fault-recovery-contract.md`
- 修改：`docs/adr/README.md`（索引登记）
- 新增测试：`backend/tests/unit/test_recovery_orchestration.py`、
  `backend/tests/integration/database/test_recovery_orchestration.py`

**4. 前置依赖** —— T03（恢复请求契约）、T04（判定产出的待恢复对象与仓储查询）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **事务边界** | 三件事**同事务**（标 `LOST` → `RUNNING→RETRYING→QUEUED` 两跳 → 登记派发事件）（规格 §6.3）—— 分开会造出「恰好落在恢复判据之外」的永久卡死 |
| **① 旧 Run → `LOST`** | 复用 `RunManager.mark_lost`（**不改其严格语义**）；已是 `LOST` ⇒ 捕获后重读、按「已完成」处理（J10） |
| **② Task 两跳** | `TaskManager` 新增两个**语义封装**方法（置 `RETRYING` / 重排队），**之下仍是 `transition_task`**；两跳在**同一事务**内（J9） |
| **③ 登记派发事件** | `event_type = TASK_CREATED`（**既有取值，不扩**）、`routing_key = task.created`、`attempt = 新 attempt`、`idempotency_key = retry:{task_id}:{attempt}`（J18）—— **与原始派发事件的 `str(task.id)` 区分** |
| **新 attempt** | = 该 Task **现有最大 attempt + 1**（Task ID 不变）；**不加计数列**，`agent_run.attempt` 是事实来源；需 `RunRepository` 新增「按 `task_id` 取最大 attempt」查询（J20） |
| **恢复上限** | 默认 **3**（`EA_RECOVERY_MAX_ATTEMPTS`）；计数口径 = 该 Task 的**最大 `agent_run.attempt`**；超限 ⇒ Task → **`FAILED`**（终态）+ 发 `TASK_FAILED` 事件 + `error_code = INTERNAL_ERROR` |
| **超限迁移合法性** | `RUNNING → FAILED` 与 `QUEUED → FAILED` **都已在**状态机迁移表里 |
| **事件** | 复用既有 `AgentEventType`：判定出待恢复 → `EXECUTION_PROGRESS`；标 `LOST` → `TASK_FAILED`；重排队完成 → `EXECUTION_PROGRESS`；超限 → `TASK_FAILED`。**不新增枚举成员** |
| **事件出口** | 经 `EventPort` 注入 —— `runtime/recovery/` **不 import** `runtime/event/repository.py`（J7） |
| **Session 单点检查** | 恢复**前**只读检查：同 Session 有非终态 Task ⇒ **本轮跳过**（J15） |
| **不做的** | 不做 Resume；不手工作废过期租约（新 attempt 的 Worker 调 `acquire()` 时自动作废跨 attempt 的旧租约）；**不改 Agent Worker 主流程** |
| **ADR-0044** | 一个主题一份 ADR：故障恢复契约（判据、事务边界、事件复用、恢复上限、进程形态、投递器多实例的就地修订） |

**6. 测试要求**

- 集成：恢复动作后 —— 旧 Run `LOST`、Task `QUEUED`、
  `outbox_event` 有一条 `TASK_CREATED`（`attempt = 新值`、`idempotency_key = retry:{task_id}:{attempt}`）；
- 集成：**注入中间失败** ⇒ 三件事**全部回滚**，**无**「状态推进了但事件没登记」的中间态（A6）；
- 集成：**同一恢复请求消费两次** ⇒ **收敛到同一结果**，不重复执行（A7）；
- 集成：超过上限 ⇒ Task `FAILED` + 有 `TASK_FAILED` 事件，**不再重试**（A8）；
- 集成：恢复后的新 attempt 被 `ensure_run` 正常建 Run（**读回既有**）；
- 单元：`mark_lost` 对已是终态的 Run **原样抛**（严格语义未变）；
- 单元：恢复编排对「已是终态」的 Task **按已完成处理**、不抛（J10）；
- 单元：事件类型全部落在既有枚举内（**无新增成员**）。

**7. 验收标准**

- [ ] 三件事同事务（注入失败全回滚）；
- [ ] 重复消费幂等收敛；
- [ ] 恢复上限生效（`FAILED` + `TASK_FAILED` 事件）；
- [ ] 新 attempt 复用 `TASK_CREATED` 契约（Agent Worker 侧**零改动**）；
- [ ] 事件复用既有枚举，未改 DDL CHECK；
- [ ] ADR-0044 已写并在 `docs/adr/README.md` 登记。

---

### EA-2D0-T06：缺口检测（`SUCCEEDED` 但无 assistant 消息 → 告警）

**1. 实施目标**

让「任务成功但用户看不到答案」这件事**变得可见** ——
检出「Task 终态 `SUCCEEDED` 但名下没有 `role = assistant` 的消息」，
发一条 `ERROR` 事件并记结构化日志。
**不补消息、不重跑**。

**2. 当前代码现状**

- `runtime/message/manager.py`：`list_messages` / `count_messages` **已就位**；
- 切片 E D20 定的口径是「落库失败**不改 Task 终态**（仍 `SUCCEEDED` + 失败日志）」，
  并把补偿扫描留给切片 D；
- **实测事实**：落库失败时发出的 `ERROR` 事件 payload 只有 `{code, category, message}`，
  `MESSAGE_COMPLETED` 在落库失败时**不发** ⇒ **原答案只存在于进程内存，事后不可恢复**。

**3. 修改文件或模块范围**

- 新增/修改：`backend/src/enterprise_agent/runtime/recovery/`（缺口检测器）
- 新增测试：`backend/tests/unit/test_recovery_gap_detection.py`

**4. 前置依赖** —— T04（扫描骨架与 `EventPort` 注入点）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **检出条件** | Task `status = SUCCEEDED` ⇒ 且该 Task 名下**无** `role = assistant` 的消息 |
| **动作** | 发一条 `ERROR` 事件（payload 记「Task 成功但无 assistant 消息」）+ 结构化日志 |
| **不补消息** | **原答案不可恢复** ⇒ 不造一条假的 assistant 消息（会污染对话历史） |
| **不重跑** | 重跑会重放工具调用 ⇒ 外部业务副作用可能重复（违反「重试策略必须考虑工具幂等性」），且超出切片范围 |
| **事件类型** | `ERROR`（既有枚举，J13）—— **不新增枚举成员、不改 DDL CHECK** |
| **频率** | 随扫描周期跑即可；**同一 Task 不重复刷屏**（判定用既有扫描判据，避免每个周期都发一条） |
| **连带修订** | 切片 E D20 写的是「缺口留给切片 D 的恢复扫描**补齐**」—— 事实是**不可补偿，只能可见** ⇒ **T10** 给切片 E 规格 §10.3 / D20 与 ADR-0041 加**就地修订指针** |

**6. 测试要求**

- 集成：`SUCCEEDED` 且有 assistant 消息 ⇒ **不告警**；
- 集成：`SUCCEEDED` 且**无** assistant 消息 ⇒ **有** `ERROR` 事件 + 日志；
- 集成：非 `SUCCEEDED` 终态 ⇒ **不告警**；
- 集成：同一 Task **连续两轮扫描** ⇒ **不重复**发事件。

**7. 验收标准**

- [ ] 缺口能被检出并告警（`ERROR` 事件 + 结构化日志）；
- [ ] **不补消息、不重跑**；
- [ ] 未新增事件枚举成员、未改 DDL CHECK。

---

### EA-2D0-T07：Checkpointer 读能力 + 失联 Worker 标记（仓储/基础设施层能力）

**1. 实施目标**

补齐恢复路径需要的**两项只读/幂等能力**：
① 能按 `thread_id` 读到 Checkpointer 上最新的 checkpoint 标识（用于补登记引用）；
② 能把心跳超期的 Worker 行标成 `LOST`（运维可观测）。
本票只交付**能力**，**不接线** —— 接线随 T09（组合层才能读 Checkpointer）。

**2. 当前代码现状**

- `infrastructure/database/checkpointer.py`：只提供 `create_checkpointer` / `CheckpointerHandle`
  （建表 + 持池），**没有**「按 thread 取最新 checkpoint」的读能力；
- `runtime/checkpoint/coordinator.py`：`register_reference` **已幂等**且**已明许跨 Run 复用**
  （ADR-0036 D2）⇒ 补登记**不需要新语义**；
- `runtime/worker/repository.py`：`heartbeat` / `update_status` **已就位**，
  **没有**「按心跳超期列 Worker」的查询；
- `runtime/worker/models.py`：`WorkerStatus.LOST` 枚举**已有**；
- `apps/agent_worker/main.py`：只做**进程内自判**（判自己失联），**不批量回收别人**。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/infrastructure/database/checkpointer.py`
- 修改：`backend/src/enterprise_agent/runtime/worker/repository.py`
- 新增测试：`backend/tests/unit/test_checkpointer_latest.py`、
  `backend/tests/integration/database/test_worker_lost_marking.py`

**4. 前置依赖** —— 无。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **Checkpointer 读能力** | 在 `infrastructure/database/checkpointer.py` 增加「按 `thread_id` 取最新 checkpoint 的标识」读方法（返回 `checkpoint_id` / `checkpoint_ns`）；**不建表**（本仓库 DDL 不碰那三张表，守卫规则十） |
| **层纪律** | 该读法**只在基础设施层** —— `runtime/` 不得 import `langgraph`（守卫规则十二）⇒ `runtime/recovery/` 只能**接收**标识，不能自己去读 |
| **失联 Worker 标记** | `WorkerRepository` 新增「列出心跳超期的 Worker」与「标记 `LOST`」两个方法；标记**幂等**（可重复标记） |
| **阈值口径** | 失联阈值**取租约时长**（`EA_WORKER_LEASE_TTL_SECONDS`），与切片 B 的失联判定**同一口径** |
| **不删行** | Worker 行与租约行都是「谁在什么时候持有过执行权」的审计链 ⇒ **不删**任何行 |
| **不作废租约** | 过期租约**不手工处理** —— 新 attempt 的 Worker 调 `acquire()` 时自动作废「同 Task 上属于其他 Run」的租约 |
| **不接线** | 「在恢复路径里调用 `register_reference` 补登记」**不在本票**：读 Checkpointer 的动作必须由组合层发起 ⇒ 接线随 **T09**（边界细化 ②） |
| **`register_reference` 不扩** | **不改** `CheckpointCoordinator` 的公开方法集（ADR-0033 D12 的终局结论） |

**6. 测试要求**

- 集成（真实 PG + 真实 Checkpointer）：写入若干 checkpoint 后 ⇒ 读到的最新标识与最后写入的一致；
- 集成：thread **不存在** ⇒ 返回「无」（**不抛**、**不造**）；
- 集成：心跳超期的 Worker ⇒ 被列出并标记 `LOST`；**重复标记幂等**；
- 集成：心跳**未超期**的 Worker ⇒ **不被标记**；
- 单元：失联阈值取自 `EA_WORKER_LEASE_TTL_SECONDS`；
- 单元（源码级）：`runtime/` 下**不出现** `langgraph` 的 import（守卫规则十二既有断言须仍绿）。

**7. 验收标准**

- [ ] Checkpointer「按 thread 取最新 checkpoint」读能力落地；
- [ ] 失联 Worker 标记幂等、阈值同口径；
- [ ] 未删任何行、未手工作废租约；
- [ ] `CheckpointCoordinator` 公开方法集**未变**；
- [ ] 架构守卫（规则十二）仍绿。

---

### EA-2D0-T08：Scheduler 进程入口（`SCHEDULER` 角色：Database only）

**1. 实施目标**

把「周期性地判定谁需要恢复」变成一个**真的在跑的进程** ——
一个**只连数据库**的轻量进程，周期触发判定、登记恢复请求事件。
它**不直连 RabbitMQ** ⇒ MQ 抖动不停摆判定。

**2. 当前代码现状**

- `apps/scheduler/` 目录**只有 `__init__.py` 的 docstring**（13 行），无任何代码；
- `apps/maintenance_worker/` 目录**尚不存在**（ADR-0012 定 Phase 2 创建）；
- `apps/assembly.py`：已有四组件装配（API 角色 + Worker 角色）；
- `infrastructure/resource_sets.py`：`ProcessRole` 只有 `API` / `WORKER`；
  `ROLE_RESOURCE_BUILDERS` 注释明写「新增进程角色时**必须**先在此登记」；
- `apps/agent_worker/main.py`：既有 Worker 进程入口的形态（消费循环 + 内嵌投递器 + 心跳）可参照。

**3. 修改文件或模块范围**

- 新增：`backend/apps/scheduler/`（进程入口：`main` / `options` / `errors`）
- 修改：`backend/src/enterprise_agent/infrastructure/resource_sets.py`
- 修改：`backend/apps/assembly.py`
- 新增测试：`backend/tests/unit/test_scheduler_assembly.py`

**4. 前置依赖** —— T01（配置项）、T03（契约）、T04（判定）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **角色** | `ProcessRole.SCHEDULER` **必须先在 `ROLE_RESOURCE_BUILDERS` 登记**（资源集合 = **Database only**） |
| **资源集合** | **Database only** —— 不建 RabbitMQ 客户端、不建 Redis 客户端；`build_resources` 对未登记角色**拒绝**（既有纪律） |
| **职责** | 周期触发 `runtime/scheduler/` 的判定 ⇒ 登记恢复请求事件 |
| **不做什么** | **不改 Task / Run 状态**（只登记事件）；**不消费消息**；**不执行 Agent 图** |
| **周期** | `EA_MAINTENANCE_SCAN_INTERVAL_SECONDS`（默认 30） |
| **生命周期** | 停止信号 ⇒ 优雅退出；扫描在途时被打断 ⇒ **不产生半截事务**（判定只登记事件，事务边界由基础设施层划定） |
| **装配** | 经 `apps/assembly.py` 的装配入口（不在进程入口里直建资源） |
| **配置入口** | 一切取自 `Settings`（守卫规则七：`apps/` 不得直读环境变量） |
| **护栏** | 启动期护栏沿用既有形态（环境矩阵：testing 只允许本机地址等） |

**6. 测试要求**

- 单元：`ProcessRole.SCHEDULER` 已登记，资源集合**恰为** Database（**不含** RabbitMQ / Redis）；
- 单元：未登记角色仍被拒绝（回归）；
- 单元：进程入口**不 import** 任何环境变量读取（守卫规则七）；
- 集成（真实 PG）：启动 Scheduler ⇒ 造一个失联 Task ⇒ 周期内 `outbox_event` 出现
  `TASK_RECOVERY_REQUESTED`；
- 集成：**两个 Scheduler 实例同时跑** ⇒ 同一 Task **只产生一条**恢复请求（A12）。

**7. 验收标准**

- [ ] `apps/scheduler/` 进程入口落地，可启动；
- [ ] `SCHEDULER` 角色资源集合 = Database only，且**先登记后使用**；
- [ ] 周期触发判定、只登记事件不改状态；
- [ ] 多实例判定不重复登记；
- [ ] 守卫规则七（环境变量读取）仍绿。

---

### EA-2D0-T09：Maintenance Worker 进程入口（`MAINTENANCE` 角色：DB + MQ）+ 拓扑 + 引用补登记接线

**1. 实施目标**

把「请来恢复这个 Task」**执行掉** ——
一个连数据库 + RabbitMQ 的进程，消费恢复请求、执行恢复动作（标 `LOST`、重排队、
登记派发事件）、顺带补登记缺失的 Checkpoint 引用、标记失联 Worker，
并**内嵌一个 Outbox 投递器**（恢复能力不能只活在 Agent Worker 里）。

**2. 当前代码现状**

- `apps/maintenance_worker/` 目录**尚不存在**；
- `apps/agent_worker/`：`main` / `consumer` / `messaging` / `topology` / `executor` / `options` / `errors`
  —— 既有 Worker 进程形态可参照；
- `apps/agent_worker/topology.py`：**只有 Worker 进程声明拓扑**（投递器只 publish）；
- `runtime/messaging/outbox_publisher.py`：`OutboxPublisher` 已是「抢占 → 投递 → 标记」三段式，
  **无状态** ⇒ 多实例安全（J16）；
- `runtime/checkpoint/coordinator.py`：`register_reference` 已幂等、已明许跨 Run 复用。

**3. 修改文件或模块范围**

- 新增：`backend/apps/maintenance_worker/`（进程入口：`main` / `consumer` / `messaging` / `topology` / `options` / `errors`）
- 修改：`backend/src/enterprise_agent/infrastructure/resource_sets.py`（`MAINTENANCE` 角色）
- 修改：`backend/apps/assembly.py`
- 新增测试：`backend/tests/unit/test_maintenance_worker_assembly.py`、
  `backend/tests/integration/rabbitmq/test_maintenance_topology.py`

**4. 前置依赖** —— T02（投递器退避语义）、T05（恢复编排）、T07（补登记所需能力）、
T08（Scheduler 产生恢复请求；端到端验收需要它）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **角色** | `ProcessRole.MAINTENANCE` 登记在 `ROLE_RESOURCE_BUILDERS`，资源集合 = **Database + RabbitMQ**（**不需要 Redis**） |
| **拓扑** | 声明 `ea.maintenance.tasks`（durable）+ 其死信队列；**交换机复用** `ea.events`；路由键 `task.recovery`（J17：只有 Worker 进程声明拓扑） |
| **队列名来源** | `EA_MAINTENANCE_QUEUE` / `EA_MAINTENANCE_DEAD_LETTER_QUEUE`（**经 `Settings`**，不硬编码） |
| **消费** | 消费恢复请求 ⇒ 调 `runtime/recovery/` 的编排（标 `LOST` → 两跳重排队 → 登记新 attempt 派发事件） |
| **幂等** | **重复投递收敛到同一结果**（条件 UPDATE + 唯一索引 + 编排的终态容错） |
| **引用补登记接线** | 恢复路径中读 Checkpointer 最新 checkpoint ⇒ 引用表缺 `(thread_id, checkpoint_id)` ⇒ 调**既有** `register_reference` 补登记（**不改** Coordinator 的公开方法集）；**不扩 Ports**（J11 / J12） |
| **「引用在、Checkpointer 无」** | 以 **Checkpointer 为准** —— 视为该引用无效，**不据此恢复**、**不删除引用行** |
| **失联 Worker 标记** | 周期把心跳超期的 Worker 行标 `LOST`（T07 的仓储方法） |
| **内嵌投递器** | 本进程**也内嵌**一个 `OutboxPublisher` ⇒ 恢复能力**不依赖任何单一进程存活**（规格 §11.4 的自指问题） |
| **不做什么** | **不做判定**（那是 Scheduler 的事）；**不执行 Agent 图**（那是 Agent Worker 的事）；**不实现 DLQ 消费者**（运维范畴） |
| **消费失败语义** | 处理失败 ⇒ 按既有 Worker 形态**拒绝并入死信**（`requeue=False`）；死信里的消息由**恢复扫描兜回**（条件 B 天然覆盖），**不实现 DLQ 消费者** |

**6. 测试要求**

- 单元：`ProcessRole.MAINTENANCE` 已登记，资源集合 = **Database + RabbitMQ**（**不含** Redis）；
- 单元：拓扑声明的队列/死信名**逐字**等于配置项取值；
- 集成（真实 RabbitMQ）：恢复请求消息可投递到 `ea.maintenance.tasks` 并被消费；
- 集成（真实 PG + 真实 MQ，**端到端**）：
  - **优雅停机**（Worker 正常释放租约后退出）⇒ Task 停滞超期 ⇒ 被判定 ⇒ 被恢复 ⇒
    **新 attempt 执行完并落 assistant 消息**（A1）；
  - **崩溃**（模拟进程被杀）⇒ 同上（A2）；
  - 恢复请求被**投递两次** ⇒ 收敛到同一结果（A7 的消费侧）；
  - 恢复请求**处理中失败** ⇒ 进死信，且**不产生半截状态**（三件事同事务 ⇒ 全回滚）；
- 集成：引用缺失 ⇒ 恢复流程**补登记**；引用存在而 Checkpointer 无 ⇒ **不删除引用行**（A15）；
- 集成：Agent Worker 主流程**零改动** —— 恢复派发走**普通** `TASK_CREATED` 事件（A17）。

**7. 验收标准**

- [ ] `apps/maintenance_worker/` 进程入口落地，可启动、可消费；
- [ ] `MAINTENANCE` 角色 = Database + RabbitMQ，且先登记后使用；
- [ ] 拓扑声明与配置项逐字一致；
- [ ] 恢复动作在 MW 侧完成，重复投递幂等收敛；
- [ ] 引用补登记走**既有** `register_reference`，引用行不被删除；
- [ ] 内嵌投递器 ⇒ Agent Worker 全挂时恢复链路仍能工作；
- [ ] **A1 / A2 端到端验收通过**（新 attempt 执行完并落 assistant 消息）。

---

### EA-2D0-T10：守卫测试改写与新增断言 + 文档回填（就地修订指针）

**1. 实施目标**

把本切片的**结构性约束固化进测试**，并把**四份文档对同一批事实的表述拉齐** ——
守卫保证后来的人不会把修复改回去；文档回填保证追溯链不断。

**2. 当前代码现状**

- `backend/tests/unit/test_architecture_imports.py`：架构守卫**十二条规则**（基于 `ast` 静态判定）；
  其中规则十（版本化 SQL 脚本不得出现 Checkpointer 内部表名）、
  规则十一（`harness/` 不得 import 事件仓储）、
  规则十二（`runtime/` 不得 import `harness` 或 `langgraph`）**与本切片直接相关**；
- `backend/tests/unit/test_docs_consistency.py`：阶段文档 ↔ 台账无孤儿、
  ADR 索引 ↔ ADR 文件、配置项清单 ↔ `Settings` 双向一致、§7 不承载阶段实施记录；
- `docs/development/README.md`：切片 D 行已登记（状态「待实施」）；
- 根 `README.md`：阶段表已有 `Phase 2.0d` 行，但**子阶段列的写法**需与守护规则对齐
  （子阶段列必须含字面量 `Phase 2.0d`）。

**3. 修改文件或模块范围**

- 修改：`backend/tests/unit/test_architecture_imports.py`
- 修改：`backend/tests/unit/test_docs_consistency.py`
- 修改：`CLAUDE.md`（§7.2 配置项清单 —— T01 已改数量，此处只做**终值核对**；§7.3 阶段索引补切片 D 行）
- 修改：`docs/development/README.md`（状态与票据索引回填）
- 修改：`README.md`（根阶段表）
- 修改：`docs/development/phase-2.0d-fault-recovery.md`（§16 实施记录回填）
- **就地修订指针**（加指针，不静默覆盖，ADR-0031 D3）：
  - 切片 B 规格 §10.3 与排除项表（`FAILED` 语义收窄 + `retry` 取代「`FAILED` 重投」）
  - 切片 B 规格 D15（投递器可多实例 —— 规格 §11.4 的就地修订）
  - 切片 C 规格 §16 排除项（Resume 明确不做，进 Phase 3）
  - 切片 E 规格 §10.3 / D20（缺口改为「只检测告警」）
  - 切片 A 规格 D8 的理由（「维护 Worker 在切片 D 才存在」这一前提已成立）
  - ADR-0041（缺口补偿口径修订指针）

**4. 前置依赖** —— T01 ~ T09 全部。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **新守卫断言** | ① `runtime/recovery/`、`runtime/scheduler/` **不 import** `langgraph` / `harness`（规则十二的延伸）；② `runtime/recovery/` **不 import** `runtime.event.repository`（规则十一的镜像）；③ `apps/` 下**不直读环境变量**（规则七，既有断言覆盖新进程）；④ `V0005` **不出现** Checkpointer 内部表名（规则十的延伸） |
| **DDL 一致性** | ORM 枚举 ↔ DDL CHECK **逐字、含顺序**（守卫 M6 组）**必须仍绿** |
| **文档回填** | 根 `README.md` 阶段表 + 台账映射表 + 阶段文档清单表三处同步；子阶段列**必须含字面量 `Phase 2.0d`**（守护规则四 / 五按 `Phase \d+\.\d+[A-Za-z]?` 提取） |
| **CLAUDE.md §7.2** | 配置项清单**终值 67 项**、数量声明一致（与 `Settings.model_fields` 一致） |
| **CLAUDE.md §7.3** | 阶段索引表补切片 D 行（**不写实施细节** —— §7 不承载阶段实施记录，ADR-0030 D1） |
| **实施记录** | 规格 §16 回填：逐票落地内容、实施期的**显式偏离**与**变异检验**记录 |
| **就地修订** | 对既有 ADR / 规格**只加指针**，不静默覆盖；规则写在被修订文档末尾的「修订」段 |
| **不静默覆盖** | ADR-0044 / ADR-0045 已由 T02 / T05 写就，本票只做**索引与交叉引用**核对 |

**6. 测试要求**

- 单元：新增守卫断言全绿；
- 单元：文档一致性守护全绿（阶段文档 ↔ 台账、ADR 索引、配置清单双向一致、§7 纪律）；
- 单元：`ruff check` + `mypy` 全绿；
- 单元：架构守卫**十二条**全部仍绿（**不得**因为新模块而放宽既有规则）。

**7. 验收标准**

- [ ] 新守卫断言落地且全绿；
- [ ] 根 README / 台账 / 规格 §16 三处回填完成；
- [ ] `CLAUDE.md` §7.2（67 项）与 §7.3（切片 D 行）同步；
- [ ] 五处就地修订指针到位（切片 A / B / C / E + ADR-0041）；
- [ ] `ruff` / `mypy` / 文档一致性 / 架构守卫全绿；
- [ ] 规格 §16 实施记录含**变异检验**证据。

---

## 四、实施记录

> 实施期按轮次回填。格式参照切片 C 的 §18。

**2026-12-08 · 十张票全部实施完毕** —— 逐票的落地内容、**显式偏离**与
**变异检验**记录见
[`phase-2.0d-fault-recovery.md`](./phase-2.0d-fault-recovery.md) §16。

| 轮次 | 票 | 提交 |
|---|---|---|
| 1 | T01 | `feat(phase-2.0d): 切片 D 第 1 轮 —— Schema/枚举/配置项` |
| 2 | T02 | `feat(phase-2.0d): 切片 D 第 2 轮 —— Outbox 投递退避重试` |
| 3 | T03 | `feat(phase-2.0d): 切片 D 第 3 轮 —— 恢复请求消息契约` |
| 4 | T04 | `feat(phase-2.0d): 切片 D 第 4 轮 —— 恢复扫描与判定` |
| 5 | T05 | `feat(phase-0d): 切片 D 第 5 轮 —— 恢复编排` |
| 6 | T06 | `feat(phase-2.0d): 切片 D 第 6 轮 —— 缺口检测` |
| 7 | T07 | `feat(phase-2.0d): 切片 D 第 7 轮 —— 恢复所需的两项能力` |
| 8 | T08 | `feat(phase-2.0d): 切片 D 第 8 轮 —— Scheduler 进程入口` |
| 9 | T09 | `feat(phase-2.0d): 切片 D 第 9 轮 —— Maintenance Worker 进程入口` |
| 10 | T10 | `feat(phase-2.0d): 切片 D 第 10 轮 —— 守卫断言与文档回填` |

**2026-12-08 · 代码审查后的修补** —— `/code-review` 发现的 P0 全部修补
（提交 `fix(phase-2.0d): 切片 D 代码审查修补`）：

| # | 缺陷 | 修补 |
|---|---|---|
| P0-1 | `RETRYING → RETRYING` 非法迁移 ⇒ Task 永久卡住 | 按当前状态三分支（`QUEUED` 零跳 / `RETRYING` 一跳 / 其余两跳） |
| P0-2 | 重复投递不收敛 ⇒ 打断正在执行的健康 attempt | 比对消息 attempt 与当前最大 attempt，短路 |
| P0-3 | Checkpoint 引用补登记是死代码 | 回传 `old_run_id`；组合层接真实的 `CheckpointCoordinator` 与 `SessionRepository` |
| P0-4 | 恢复动作完全不发事件 | 编排器与扫描器接 `EventPort`（判定 / 恢复 / 超限三处） |
| P0-5 | 维护队列在 Maintenance Worker 全挂时不可路由 | Agent Worker 也声明维护拓扑（幂等） |
| P0-6 | 缺 Session 互斥单点检查 | 新增 `has_active_in_session`，接进 `recover()` |

补测：编排器 +6 条用例；新增 `tests/integration/database/test_maintenance_recovery_handler.py`
（A15 的行为级覆盖）；变异检验补 6 条（**逐条实测回退即红**）。

规格 §16.1 偏离 #4 改口径、§16.2 补变异记录、§16.3 补 A8 / A15 / A16 对照；
ADR-0044「修订与追溯」补补做记录（**决策条款本身未变**）。

**2026-12-08 · 代码审查的**第二类**问题（结构与重复）** —— 不是「做错了」，
是「放错了 / 复制了 / 放弃了类型检查」：

| # | 问题 | 修补 |
|---|---|---|
| S1 | 消息适配器住在 `apps/agent_worker/`，却被 Maintenance Worker 共用 | 上移到组合层根 `apps/messaging.py`（**确认 / 拒绝语义只有一处**） |
| S2 | 三个进程入口各带一份**逐字相同**的 `_install_signal_handlers` | 抽到 `apps/lifecycle.py::install_signal_handlers`（**唯一实现**） |
| S3 | `RecoveryRequestHandler` 的形参是 `Any \| None` | 收窄为 `CheckpointRefPort` / `SessionRepository` / `TaskRecord` |
| S4 | `RecoveryCandidate.reason` 是裸 `str`（会进事件载荷） | 改为 `RecoveryReason` 枚举（`StrEnum`） |
| S5 | `has_valid_lease` 按**真实时钟**判，而停滞判定用**注入时刻** | 参考时刻**可注入**（`now=`），两个判据**同一个钟** |

补测：新增 `tests/unit/test_composition_layer_ownership.py`（15 条归属与去重守卫）；
`test_recovery_scan.py` 补一条能分辨两个时钟的用例；
变异检验补 4 条（**逐条实测回退即红**）。

规格 §16.1 补偏离 #8 ~ #11、§16.2 补变异记录 #16 ~ #19；
切片 B §7.1 目录树 / §14 D17 / §18 修订表加**就地修订指针**；
ADR-0044 D6 加就地修订（参考时刻可注入）、「修订与追溯」补记录。
