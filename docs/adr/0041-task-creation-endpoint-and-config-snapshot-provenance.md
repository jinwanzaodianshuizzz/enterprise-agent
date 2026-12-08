# ADR-0041：Task 创建端点的归属与配置快照来源

- **状态**：Accepted（2026-12-07 项目负责人裁决）
- **日期**：2026-12-07
- **来源**：切片 B 收官时的文档回填发现的**跨文档缺口**
  （[`docs/development/phase-2.0b-runtime-message-and-execution.md`](../development/phase-2.0b-runtime-message-and-execution.md) §18
  与同目录票据文档「一·五·七 · 第 6 轮实施记录」）
- **关联**：[ADR-0029](0029-phase-2-slicing-and-key-choices.md) D1（切片规划）、
  [ADR-0038](0038-task-idempotency-key-source.md) D6 ~ D7（幂等键来源与载体）、
  [ADR-0039](0039-phase-1.2-session-persistence-and-message-persistence.md) D3（R3 的推迟）、
  [ADR-0019](0019-runtime-schema-design.md) §2.2 R3（消息的 `task_id` 可空性）、
  [ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯）、
  [ADR-0035](0035-task-level-idempotency-key.md) D1 ~ D8（Task 级业务幂等键）、
  [ADR-0017](0017-app-schema-design.md)（`app` Schema 配置版本化模型）、
  `CLAUDE.md` §5.4（配置管理）、§5.9（`ExecutionContext` / `RequestContext` 边界）、
  §4 红线 6（可信身份由服务端注入）
- **正式基线位置**：`Enterprise Agent V2.0 架构与实现设计文档.md` 第十九章（分阶段实施）、
  §13.3（`app` 配置表族）
- **CLAUDE.md 位置**：§5.4、§5.9、§7.2（配置项清单）
- **裁决人**：项目负责人

## 问题

切片 B（Phase 2.0b）于 2026-12-07 收官时，文档回填暴露了一处**跨文档缺口**：
一项已裁决的义务**既不属于任何一个已落地的切片，也没有指向任何一张已开的票**。

缺口由三个事实叠加而成：

### 一、ADR-0038 的端点归属前提已失效

[ADR-0038](0038-task-idempotency-key-source.md) D6 把 Task 创建路径
（接入层建 Session + Task → 写 Outbox → MQ → Worker 建 Run）划归
**Phase 2 切片 B**，并规定幂等键的**读取点**随该端点一同落地。
但切片 B 的规格 §7.2 / §14 D10 明确把「Task 创建端点」排除在本切片之外 ——
切片 B 只落了 `create_task` 的**生产者侧**（同事务登记 Outbox 事件）与
**消费侧**（Worker 领 Task、建 Run、取执行权）。
**切片 B 已收官且未交付该端点。**

### 二、切片 C / D 的既定范围里没有这个端点

[ADR-0029](0029-phase-2-slicing-and-key-choices.md) D1 是切片范围的**唯一定义处**：
切片 C = Event Manager + SSE Gateway + Checkpointer 接入 + 前端 SSE 流式与生成中断；
切片 D = Scheduler + Maintenance Worker + 故障恢复扫描。
**两者均未提及 Task 创建端点。**
于是「归回切片 B」不可行（切片已关闭），而 C / D 都需要显式扩范围。

### 三、R3 义务被拆开挂账，至今未生效

[ADR-0019](0019-runtime-schema-design.md) §2.2 R3「助手消息必须有 `task_id`」
经 [ADR-0039](0039-phase-1.2-session-persistence-and-message-persistence.md) D3
推迟到「切片 B 起生效」。但切片 B **不拥有消息落库路径**，于是该义务至今未兑现。

### 四、真正的硬阻塞：配置快照在生产上无来源

`TaskManager.create_task` 强制要求 `config_snapshot_id`
（`runtime/task/manager.py` 签名中为**无默认值的必填关键字参数**），
而 `runtime.agent_task.config_snapshot_id` 是 `NOT NULL` +
外键 `ON DELETE RESTRICT`（`scripts/sql/V0001__initial_schema.sql`）。
**`app.config_snapshot` 在生产环境当前无法产生任何一行**：

- 无 repository / service / API（`application/config/` 下只有 ORM 模型，无数据访问层）；
- 无种子 SQL（`scripts/sql/` 下的 `INSERT INTO` 只有一处，属 `runtime` 表）；
- `scripts/seed_data.py` 完全不涉及 `app.*` 表。

唯一写入方是**测试夹具**。这意味着：**即使现在把端点写出来，也建不出 Task 行。**

### 五、还有一项此前无人列出的工作量

Worker 当前的执行回写**只更新 Task / Run 状态，不落 assistant 消息**
（`backend/apps/agent_worker/consumer.py` 只调用 `transition_task`）。
要让 R3 生效，必须**新增一条「落 assistant 消息并带上 `task_id` / `run_id`」的写入** ——
这是「执行与落库」职责，既不属切片 B（已关闭），也不属切片 C（「流式与可观测」）。

## 决策

### D1 —— Phase 2 切片序列增为五个；新增「E 接入层与配置发布」，置于 C 之前

[ADR-0029](0029-phase-2-slicing-and-key-choices.md) D1 的切片表增为五行，
依赖序为 **A → B → E → C → D**：

| 切片 | 内容 | 外部依赖 | 对应基线验收 |
|---|---|---|---|
| **E 接入层与配置发布** | Task 创建端点 + 幂等键读取点 + 默认配置快照发布路径 + Worker 回写 assistant 消息 + R3 生效 | RabbitMQ | 用户提交 → Task 落库 → Outbox → MQ → Worker 执行 → assistant 消息带 `task_id` |

切片 A / B / C / D 的内容、依赖与验收**全部不变**。

**E 必须在 C 之前** —— 切片 C 的「前端 SSE 流式与生成中断」需要一个异步入口，
而当前唯一的消息入口 `POST /sessions/{id}/messages` 是**同步执行**、
不落 Task、不产出可流式的事件（`application/services/session_service.py`
的全链路无 Task / Run / Outbox / MQ）。
前端与后端的 SSE 能力**两端都是零**（前端无 `EventSource`，
后端无 `text/event-stream`，只有 `EventPort` 协议与 `runtime.agent_event` 表）。

**为什么 E 自成一片** ——
① 「入口是 C 的前置」这个直觉只在 C 已开工时成立；C 尚未开工，
没有既成约束把入口钉在 C 里；② E 这一组（端点 + 配置 + Worker 回写）
**本身构成一个完整、可独立验收的端到端故事**，
符合 ADR-0029 D1「每个切片单独出规格、单独验收」；
③ 「默认配置快照发布路径」从 Phase 6 的模糊前置变成 Phase 2 的**明确归属交付物**；
④ 切片 C 已有四项交付物，再并入三项会成为大杂烩，
且「Worker 回写 assistant 消息」属执行侧职责，塞进「流式与可观测」是职责错配。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| 归入切片 C（扩 C 的内容清单） | 见上述①④；且 C 与 D 均未在 ADR-0029 D1 中提及该端点，扩范围需同时改两份 ADR 的决策表，而新开 E 只改一处 |
| 挂到 Phase 6 配置中心 | 会让 ADR-0038 D6 ~ D7 无限期悬空、R3 继续不生效、切片 C 继续无入口 —— 三个缺口一个都不关 |

### D2 —— 默认配置快照由运维/种子路径发布；生产代码不写配置表

**裁决** —— 在 `scripts/seed_data.py` 中，**与租户同批**创建三级链：
`app.agent_config`（`config_type='AGENT_RUNTIME'`，`status='PUBLISHED'`）→
`app.config_revision`（`revision_no=1`，`status='PUBLISHED'`，`config_content` 非空）→
`app.config_snapshot`（引用前两者，`tenant_id` 必填，`config_version=1`）。
该脚本**幂等**（现状即幂等）。

**约束**

- **生产代码一行不写配置表** —— 配置表保持「PostgreSQL 为事实来源、
  发布后不可变」的只读语义；
- **快照的语义是「已发布的不可变配置版本」**，不得为每个 Task 现场造行；
- 端点**只对已 seed 的租户可用** —— 与 `POST /auth/login` 的现状完全同构；
- `app.agent_config.tenant_id` 可空（用 `tenant_id IS NULL` 表达 GLOBAL，
  配有成对部分唯一索引）⇒ **默认配置宜用 GLOBAL 形态**，
  租户级覆盖留 Phase 6。

**理由** —— **租户本身也只有 seed 路径**：`TenantRepository.create()` 存在，
但无 service、无 API，生产唯一租户来源是 `scripts/seed_data.py`。
所以「租户与它的初始配置快照同批由 seed 创建」
**不是为 Task 端点新开一个口子**，而是把「运维 provisioning」这件事做完整。

**否决的替代方案**

| 方案 | 否决理由 |
|---|---|
| 运行时惰性兜底（Task 创建时若无快照就现场造一行） | 快照是「已发布的配置版本」；惰性造行会把 `config_snapshot` 变成运行日志表，与 `CLAUDE.md` §5.4「配置快照不可变、Task 创建时确定配置版本」的意图相反 |
| 改 DDL 让 `config_snapshot_id` 可空 | 正面撞 §5.4 红线；且需版本化 SQL 脚本 + ORM + 一致性守卫改动 |
| 为 Task 端点新建一条生产配置写入路径 | 与「配置管理属 Phase 6」冲突；且租户创建路径本身都不存在于生产，单独为配置开出写入路径是倒置依赖 |

### D3 —— ADR-0038 D6 的端点归属改判为切片 E；幂等键读取点随之落地

[ADR-0038](0038-task-idempotency-key-source.md) **D6 ~ D7 的决策本身不变** ——
幂等键载体是 `Idempotency-Key` 请求头、格式为 UUID、客户端生成、
缺失即不去重、非法即 400 `VALIDATION_ERROR`、
不进 `ExecutionContext` / `RequestContext`、走端点显式参数、
作用域仍为 `(tenant_id, idempotency_key)`。
**仅「落点属哪一轮」改判** —— 由「切片 B」改为「切片 E」。

**连带落地** —— 切片 E 交付幂等键的**读取点**：
从请求头取出并显式传给 `create_task`。
ADR-0038 D7「只裁决、不实现无人调用的解析件」的**前提在切片 E 落地时失效**，
届时解析件必须实现。

### D4 —— ADR-0019 §2.2 R3 的适用范围收窄，生效时点定为切片 E

**适用范围收窄** —— R3「助手消息必须有 `task_id`」
**只约束「经 Task 执行的助手消息」**。
同步路径（`POST /sessions/{id}/messages`）产出的 assistant 消息，
其 `task_id` / `run_id` **继续恒为 `NULL`**。

**生效时点** —— **随切片 E 落地而生效**：
Worker 执行完成后新增一条「落 assistant 消息并带上 `task_id` / `run_id`」的写入。

**理由** ——
① 同步路径一次请求内完成执行，天然有消息行本身可查；
把 `config_snapshot_id` 的 NOT NULL 依赖拽进已交付的同步路径，
是**拿一条义务换一条跨 Phase 的依赖链**；
② R3 这条义务的历史正是**被拆开挂账的结果**（上一轮它挂在切片 B，
而切片 B 不拥有消息落库路径，于是至今未生效）——
故本次把端点、幂等键读取点、配置来源、Worker 回写、R3 措辞
**并入同一切片一次落完**，不再拆。

### D5 —— 文档一致性守护的「根 README 缺项」盲区：已复现坐实，单独立票

**已复现的事实** —— 删除根 README 整行 `Phase 2.0b` 后，
规则四的冲突集为空、规则五的遗漏集为空，**两条均通过**：
规则四只比较两表**共同**的子阶段；规则五的判据是
「台账=完成 且 根表取值='未完成'」，缺项时取值为空，**漏检**。
**该形态在现实中已存在四项** —— 台账标完成、根 README 根本没提的
`Phase 0.2B` / `Phase 0.3` / `Phase 0.4A` / `Phase 0.5A`。

**附带发现** —— 台账里切片 C / D 两行的子阶段列写的是
「切片 C（流式与可观测）」「切片 D（故障恢复）」，
**不匹配**子阶段正则 ⇒ 这两行在规则四/五的解析中**不产生任何键**。

**裁决** —— 本 ADR **不修改**文档一致性守护的规则。
守护扩展属阶段实施期范畴，与本 ADR 的决策面无关；
且**扩展会立刻暴露**上述四个存量子阶段，规则与数据须一并处置。

**连带** —— 切片 E 落地时，台账与根 README 的阶段表
**须同步新增「Phase 2.0e」行**（否则同样落入本盲区）。

### D6 —— 台账「Phase 2 关键技术事实（已核实）」段的处置：加过期抬头，不逐条订正

该段本质是**切片 B 落地前**的快照，多条已被推翻。
**保留原文，加「⚠ 本段为 2026-12-05 快照，已过期，事实见各阶段记录」的抬头。**

**理由** —— 逐条订正会逼该段长期维持「半现状半待办」的混合体
（它同时含切片 D 才有的待办：投递退避重试、`apps/` 其余四个入口），
注定再次漂移；整段删除会丢掉既有决策所依赖的那份基线快照的理由链。
加抬头是**零信息损失**的处理。

**唯一真正与现状冲突的数字** —— 台账中以「当前」口径写 `44` 的一处订正为 `57`。
其余 `44` / `52` 出现在实施期历史叙述中的，按 ADR-0031 的粒度阶梯允许保留历史口径。

## 影响

- **切片序列变化** —— Phase 2 由四个切片增为五个，依赖序 A → B → E → C → D。
  ADR-0029 D1 的切片表与台账的切片规划表**同步更新**。
- **不新增配置项、不新增生产依赖** —— 配置项仍为 57 项；
  种子脚本的新增内容只涉及 `app.*` 三张表与 `iam.tenant` 的既有列。
- **不改数据库 Schema** —— `V0001` ~ `V0003` 全部不动；
  `app.agent_config` / `app.config_revision` / `app.config_snapshot` 的 DDL 已足够支撑
  D2 的三级链（`agent_config.tenant_id` 可空、`config_revision` 无 `tenant_id`、
  `config_snapshot` 三列外键均已存在）。
- **端点的对外契约在切片 E 规格中定案** —— 本 ADR 只裁决**归属与前置条件**，
  不裁决请求体字段、响应形态与错误码（那些属切片 E 规格）。
- **R3 的措辞同步收窄** —— ADR-0019 §2.2 R3 与 ADR-0039 D3 的就地指针
  指向本 ADR D4。

## 修订

- **2026-12-07** —— 初版裁决通过（§D1 ~ §D6）。
- **2026-12-08** —— 切片 D 落地带来的**口径修订**（加指针，不静默覆盖）：
  **「`SUCCEEDED` 但缺 assistant 消息」的补偿扫描由切片 D 承担**这件事，
  在切片 E 规格 D20 的原口径下被理解为「**补齐**」；实测**原答案不在任何持久化位置**
  （落库失败时 `MESSAGE_COMPLETED` 不发，答案只在进程内存）⇒
  **事后不可补偿**。切片 D 因此把该缺口改为**只检测 + 告警**（发 `ERROR` 事件），
  **不补消息、不重跑**。详见
  [ADR-0044](0044-fault-recovery-contract.md) D11 与
  [ADR-0045](0045-outbox-delivery-reliability.md)。
