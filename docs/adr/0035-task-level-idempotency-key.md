# ADR-0035：Task 级业务幂等键

- **状态**：Accepted（2026-12-06 项目负责人裁决）
- **日期**：2026-12-06
- **来源**：切片 B 规格 [`phase-2.0b-runtime-message-and-execution.md`](../development/phase-2.0b-runtime-message-and-execution.md)
  §10.3（「Task 级业务幂等键继续挂账 —— 独立立项」裁决）+
  [`docs/development/README.md`](../development/README.md) §五「已知待办」
- **关联**：[ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与编号隔离）、
  [ADR-0033](0033-runtime-ports-session-and-error-contract.md) D3（登记幂等的 SAVEPOINT 手法）、
  [ADR-0006](0006-alembic-migration-policy.md)（不用迁移框架，改表走版本化 SQL 脚本）、
  [ADR-0015](0015-database-cross-cutting-conventions.md)（横切约定：唯一约束由数据库保证）、
  [ADR-0023](0023-orm-mapping-and-repository.md) D6（约束名逐字对齐）、
  [ADR-0026](0026-agent-core-runtime-phase-1.0.md)（`CLAUDE.md` §5.2 的 Task 粒度规则）
- **裁决人**：项目负责人

## 问题

`runtime.agent_task` 表**没有**业务幂等键，而「每次用户提交消息创建一个 Task」
（`CLAUDE.md` §5.2）意味着**同一次提交可能被重复送达**：前端重试、消息队列
至少一次投递、用户手抖双击。重复投递的后果不是「多建一条 Task」这么轻 ——
它会多建一条 Run、多发一轮 LLM 调用、多扣一次配额。

现状是「**参数位留着，实现挂着**」：`TaskManager.create_task()` 接收
`idempotency_key` 参数，却在函数体里 `del idempotency_key` —— 参数存在但无人用。
切片 B 规格 §10.3 裁决「Task 级业务幂等键不在本切片，继续挂账，独立立项」。
本 ADR 就是那次独立立项的裁决。

有三个问题必须在动工前定下来，否则实现会各写各的：

1. **幂等键的作用域是什么** —— 全局？每租户？每会话？
   作用域不定，唯一约束就无从建起。
2. **幂等命中时返回什么** —— 返回既有 Task（**重放**），还是报错？
   前者是幂等的本义，后者是「去重检查」，两者语义不同。
3. **并发同一键的两个请求怎么办** —— 「先查后插」在并发下必然漏判，
   必须靠数据库唯一约束兜底，而兜底会抛 `IntegrityError` —— 该异常不能
   直接穿出 Runtime 层（[ADR-0033](0033-runtime-ports-session-and-error-contract.md) D3
   的同一口径：撞约束要翻译成领域异常，且不能掩盖**别的**完整性故障）。

## 决策

### D1 —— 幂等键作用域是 **`(tenant_id, idempotency_key)`**

**为什么带 `tenant_id`** —— 幂等键是**调用方**给的字符串，可能撞车；
不同租户用同一个键（如 `"submit-1"`）互不相干，不该被牵连。租户隔离是
`CLAUDE.md` §4 红线 6 与 §6.2 的硬约束，幂等键也不例外。

**为什么键本身**可空 —— 不是所有 Task 都有幂等语义。没有幂等键的 Task
（系统内部创建、种子数据）**必须**能建，且**多个**没有键的 Task 能共存 ——
所以列可空，唯一约束建在 `(tenant_id, idempotency_key)` 上。
PostgreSQL 的唯一约束**默认视多个 `NULL` 为互不相同**，正好满足
「无键的 Task 不参与去重」。

### D2 —— 幂等命中时**返回既有 Task**，不报错

重复投递是**正常业务现象**，不是错误。`create_task` 命中既有键时返回那条
既有 Task（值对象），调用方据此知道「这次提交已经受理过了」。

**冲突只在一种情况下抛** —— 同一个幂等键被复用到**另一个会话**：
那不是重放，是**调用方 bug**（同一个键理应对应同一次提交）。
此时抛 `TaskIdempotencyConflictError`。

### D3 —— 幂等实现是「**先查 → 撞约束读回**」两级保护

与 `RunManager.ensure_run` 和 `CheckpointCoordinator._register_reference`
**同一手法**（[ADR-0033](0033-runtime-ports-session-and-error-contract.md) D3）：

1. **先查** `(tenant_id, idempotency_key)` —— 命中即返回既有 Task
   （覆盖绝大多数重试，无异常开销）；
2. **未命中则插入** —— 撞唯一约束说明并发窗口里另一个请求刚建过 →
   **回滚到 SAVEPOINT** → 在同一事务里**再查一次**。

**SAVEPOINT 是必需的** —— PostgreSQL 撞唯一约束会把整个事务置为 failed，
不回滚到保存点就无法在同一事务里读回。

**只翻译「正是那条唯一约束」的冲突** —— 外键违规、NOT NULL 违规等
**别的**完整性故障原样抛出 —— 翻译它们会**掩盖真实故障**。

### D4 —— 命中时校验 `session_id` 一致，否则抛冲突异常

既有 Task 的 `session_id` 与本次请求的 `session_id` 不同 ⇒ 幂等键被复用到
**另一个会话** ⇒ 调用方 bug ⇒ 抛 `TaskIdempotencyConflictError`
（`code = "TASK_IDEMPOTENCY_CONFLICT"`，`category = VALIDATION_ERROR`）。

**为什么不自动放行** —— 同一个键横跨两个会话，要么是键生成策略有问题
（键里没带会话维度），要么是客户端状态串了。**静默放行**会让第二次提交
的消息**落到第一个会话的 Task 里**，用户看不到自己的消息 —— 比报错难查得多。

### D5 —— 唯一约束建在 **`(tenant_id, idempotency_key)`**，由数据库保证

**不做「先查后插」的预检**（那正是 D3 里第一级保护覆盖的场景；
预检防不住并发）。唯一约束是**事实来源**，
ORM 侧用 `unique_constraint_name("agent_task", "tenant_id", "idempotency_key")`
与 DDL **逐字对齐**（[ADR-0023](0023-orm-mapping-and-repository.md) D6）。

### D6 —— 变更走 **`V0002` 版本化 SQL 脚本**，不改 `V0001`

`CLAUDE.md` §6.2：表结构变更的唯一路径是版本化 SQL 脚本，
**不使用 `create_all` 修改已有数据库表结构**（[ADR-0006](0006-alembic-migration-policy.md)）。

**连带后果**：切片 B 的 `outbox_event` 变更原计划占用 `V0002`，
**顺延为 `V0003`**（见 D7）。

### D7 —— 版本号冲突的处置：**切片 B 的 Schema 变更顺延为 `V0003`**

`scripts/sql/` 下的版本号**连续、不复用、不跳号**。本 ADR 占用 `V0002`，
切片 B 票据 `EA-2B0-T04` 的 `outbox_event` 变更相应顺延为 `V0003`。
两个变更**互不相干**（一张表加列 vs 另一张表加列），合在一个脚本里反而
会让「谁改了什么」不可追溯。

### D8 —— `create_task` 的 `message_contract` 预留位**继续保留**，本次不填

`message_contract` 属切片 B（Outbox 消息契约），
与本 ADR 无关，**原样保留**。

## 影响

### 影响① —— `runtime.agent_task` 表结构变化

新增列 `idempotency_key`（`text`，可空）与唯一约束
`(tenant_id, idempotency_key)`。

**DDL 口径**：`docs/database/database-design.md` §2.1.3 同步更新 ——
该文档是数据库结构的**事实来源**（集成测试逐列解析它比对真实库）。

### 影响② —— ORM 映射与数据层

* `AgentTask` 增列 + 增唯一约束；
* `TaskRecord` 增 `idempotency_key` 字段；
* `TaskRepository.create()` 增参数、`find_by_idempotency_key()` 新增；
* `TaskManager.create_task()` 实现 D3 的两级保护；
* `runtime/errors.py` 增 `TaskIdempotencyConflictError`。

### 影响③ —— 离线 DDL 解析器必须支持 `ALTER TABLE`

`backend/tests/_support/ddl.py` 的 `parse_ddl()` 此前只解析**单个**
`V0001` 里的 `CREATE TABLE` 与「延后外键」的 `ALTER TABLE ... ADD CONSTRAINT
... FOREIGN KEY`。本 ADR 引入的 `ADD COLUMN` / `ADD CONSTRAINT ... UNIQUE`
/ `DROP COLUMN` 以及**多文件按版本号顺序**解析，都是它此前**没有**的能力 ——
该缺口是「版本化 SQL 机制」落地的必然伴生改动，不是一次性补丁。

### 影响④ —— 数量口径

* 设计文档定义的表：**42 张**（不变 —— 本 ADR 不新增表）；
* DDL 创建的表：**41 张**（不变）；
* ORM 映射的表：**14 张**（不变 —— 只改列，不改表）；
* **配置项数量**：不变（39 项）。

### 影响⑤ —— 幂等键的**生成方**不在本 ADR 范围

本 ADR 只定义**服务端如何对待**幂等键。**谁生成它**（客户端？
接入层从请求头取？还是服务端按「用户 + 会话 + 消息内容哈希」派生？）
属**接入层契约**，随 Phase 1.1（登录与令牌）与最小聊天前端一并裁决。

**本 ADR 明确不做**：不引入「自动派生幂等键」的隐式行为 ——
`idempotency_key` 为 `None` 时**不启用**任何去重。
**2026-12-06 实施期补充** —— 接入层的**幂等键契约**（客户端从哪拿键、
放哪个请求头）**仍未裁决**：它需要客户端与前端配合，属独立立项，
已挂账到 [`docs/development/README.md`](../development/README.md)
「已知待办」。本 ADR 只提供**服务端侧**的去重能力
（`create_task(idempotency_key=...)`），不定义键的来源；
在契约落地前，调用方**不传**该参数即不启用去重。


## 修订

* **2026-12-06** —— 初版裁决通过（§D1 ~ §D8）。
