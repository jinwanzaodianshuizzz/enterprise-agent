# ADR-0036：Checkpoint 引用与 Run 解耦

- **状态**：Accepted（2026-12-06 项目负责人裁决）
- **日期**：2026-12-06
- **来源**：切片 A 交付后的挂账（[`docs/development/README.md`](../development/README.md)
  §切片 A 补充修订「挂账（切片 C 前需再裁决一次）—— 跨 Run 复用同一个 checkpoint id」）+
  [ADR-0033](0033-runtime-ports-session-and-error-contract.md) D3 修订段
  （「调用方不得用旧 Run 的 checkpoint id 在新 Run 登记」）
- **关联**：[ADR-0032](0032-runtime-orchestration-state-and-concurrency-contract.md) D1 ~ D6、
  [ADR-0033](0033-runtime-ports-session-and-error-contract.md) D2 ~ D4、
  [ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3、
  [ADR-0006](0006-alembic-migration-policy.md)、[ADR-0015](0015-database-cross-cutting-conventions.md)、
  [ADR-0023](0023-orm-mapping-and-repository.md) D6、
  `CLAUDE.md` §5.3（Checkpoint 管理）
- **裁决人**：项目负责人

## 问题

`runtime.execution_checkpoint_ref` 行同时记着 `run_id` —— 一次登记把
**checkpoint** 和**某一次执行尝试**绑死了。切片 A 把它做成幂等的，
并在 [ADR-0033](0033-runtime-ports-session-and-error-contract.md) D3 修订段写下
一条契约条款：

> **调用方责任** —— 不得用旧 Run 的 checkpoint id 在新 Run 登记：
> 幂等命中要求既有行指向**同一个 Task 与同一个 Run**；
> 跨 Run 复用同一个 checkpoint id 属于**冲突**（抛 `DUPLICATE_REFERENCE`）。

这条条款当时是**有意为之**：LangGraph 每次写入都产生新的 checkpoint id，
「拿旧 id 去新 Run 登记」看起来就是调用方 bug，所以按 bug 处理。

但切片 C 要做**故障恢复**，那条条款的前提就站不住了：

### 一、恢复场景与「调用方 bug」不是一回事

Worker 在图执行中途崩溃 → 恢复流程为同一个 Task **创建一个新的 Run**
（`CLAUDE.md` §5.2：重试时 Task ID 不变，创建新的 Run，`attempt` 递增）→
新 Run 要**接着旧 Run 的进度继续** → 它必须**引用旧 Run 写下的那个 checkpoint**。

此时「新 Run 拿旧 checkpoint id 来登记」不是 bug —— **它正是恢复的正常动作**。
按 bug 处理的结果是：恢复流程在第一次登记时就撞上 `DUPLICATE_REFERENCE`，
恢复**根本走不下去**。

### 二、这条条款把「登记」和「引用」混成了一件事

「幂等重放」与「跨 Run 复用」被塞进同一条唯一约束 `(thread_id, checkpoint_id)`，
于是**一个 checkpoint 只能属于一个 Run**。但从数据语义上看：

* **checkpoint 是 thread 上的一次状态快照**，它属于**线程**（即会话）；
* **Run 是线程上的一次执行尝试**，同一个线程上可以有多个 Run
  （重试、恢复、并行分支）。

「快照属于线程、被若干次执行尝试使用」是更贴近事实的模型。
把 `run_id` 写进快照行，等于**在快照上刻了「我只属于那一次执行」的烙印**。

### 三、`run_id` 在引用行上无法表达「多个 Run 使用同一 checkpoint」

这不是「换个约束」能解决的 —— 要表达「引用 ↔ Run」是**多对多**，
就必须有**独立的关联载体**。

## 决策

### D1 —— 引用行**去掉 `run_id`**，Run 关系移到**独立关联表**

* `runtime.execution_checkpoint_ref` —— **不再有 `run_id` 列**。
  行 = 「某个 thread 上的某个 checkpoint 的一次登记」，
  唯一约束仍是 `(thread_id, checkpoint_id)`；
* **新增** `runtime.execution_checkpoint_run_ref` —— 关联表，
  列：`id` / `checkpoint_ref_id` / `run_id` / `created_at`，
  唯一约束 `(checkpoint_ref_id, run_id)`，外键均 `ON DELETE RESTRICT`。

**为什么引用行保留 `task_id`** —— 恢复流程需要**按 Task 找 checkpoint**。
`task_id` 冗余在引用行上让这条查询不必绕关联表；而 `tenant_id` 更是
`NOT NULL` 的租户归属锚点（见 D3）。

**为什么关联表要有 `created_at`** —— 关联关系本身有先后
（哪个 Run 先用到这个 checkpoint），恢复流程按它排序即可还原时间线。

### D2 —— 登记的**幂等键仍是 `(thread_id, checkpoint_id)`**，语义随之改变

* **命中既有引用行且 `task_id` 相同** ⇒ **不再冲突** ——
  改为**确保关联行 `(checkpoint_ref_id, run_id)` 存在**（不存在则插入，
  已存在则视为幂等命中）。这正是「跨 Run 复用」被**允许**的落点；
* **命中既有引用行但 `task_id` 不同** ⇒ **仍是冲突**
  （`DUPLICATE_REFERENCE`）—— 同一个 checkpoint 属于**另一个任务**，
  那是**串了**，不是复用。

**为什么 `task_id` 不同就是冲突** —— checkpoint 属于线程；
同一个线程上的多个 Task 共享 `thread_id`，但**恢复是按 Task 进行的**。
若允许跨 Task 复用同一 checkpoint，恢复流程按 Task 找引用时会拿到
**别的任务的进度** —— 比跨 Run 复用严重得多。

### D3 —— 租户归属仍**由 `task_id` 反查**，调用方不能指定

沿用切片 A 的口径（规格 §11.3.1）：`CheckpointRefPort` 的签名**不含**
`tenant_id`，落库行的 `tenant_id` 取自 `task_id` 反查出来的 Task 行 ——
可信身份由服务端注入，调用方无从干预（`CLAUDE.md` §4 红线 6）。

**关联表不重复存 `tenant_id`** —— 它的两列都指向已有实体
（引用行与 Run 行），租户归属经引用行可达；冗余一列只会带来
「两份租户不一致」的新可能。

### D4 —— `run_id` 与 `task_id` 的归属校验**保留**

登记时仍校验 `run_id` 指向的 Run **属于该 Task 且与其同租户**
（`RUN_TASK_MISMATCH`）。解耦的是**引用行与 Run 的绑定关系**，
不是**放弃校验** —— 一个不属于本 Task 的 Run 照样不能被关联进来。

### D5 —— Ports 通道的 `CheckpointRefInfo` **字段集不变**

`CheckpointRefInfo` 仍含 `run_id` —— 但它的含义从
「**这条引用属于**哪个 Run」变为「**本次登记由**哪个 Run **发起**」。
返回的视图对应**本次登记关联到的 Run**，Harness 侧无需改动。

**为什么不删字段** —— `CLAUDE.md` §5.9 强调 Ports 契约的稳定性；
删字段会让已落地的 Harness 调用方（`AgentEngine`）被迫同步修改，
而语义变化用 docstring 说明即可。

### D6 —— `list_by_run` 的实现改为**经关联表**查询

`list_by_run(run_id)` 的对外语义不变（「某个 Run 的全部引用」），
实现改为：关联表按 `run_id` 查出引用行 id → 取引用行 → 按引用行的
`created_at` 排序返回。

### D7 —— 变更走 **`V0002` 版本化 SQL 脚本**

与 [ADR-0035](0035-task-level-idempotency-key.md) D6 / D7 **共用同一个 `V0002`**
—— 两者是同一次「Runtime 数据层收口」的组成部分，**改动面小、彼此相关**
（一个改 `agent_task`、一个改 `execution_checkpoint_ref` 并新增一张关联表），
放在一个脚本里更符合「一次收口」的语义。

**脚本内容**（**顺序敏感**）：

1. `CREATE TABLE runtime.execution_checkpoint_run_ref`；
2. **从既有引用行回填**关联表（按 `run_id` 建关联行）——
   **不是可选步骤**：既有数据里的引用行必须保留其 Run 归属，
   否则历史引用会「失联」；
3. `ALTER TABLE runtime.execution_checkpoint_ref DROP CONSTRAINT
   execution_checkpoint_ref_run_id_fkey`；
4. `ALTER TABLE runtime.execution_checkpoint_ref DROP COLUMN run_id`。

> **⚠ 回填必须在删列**之前**（2026-12-06 实施期修正）** —— 回填的
> **数据源就是 ``run_id`` 列**；先删列再回填，那一列已经不存在，
> 脚本必然失败。初稿把「删列」排在「回填」之前是**笔误**，
> 实现按「先建表 → 先回填 → 再删约束 → 再删列」执行（见
> `scripts/sql/V0002__runtime_data_layer.sql`）。

**回填用 `DO` 块做存在性判断**（与 `V0001` 里循环 FK 回填同一手法），
保证脚本**幂等**可重复执行；判据是「``run_id`` 列是否还存在」——
列已删说明回填**已经发生过**，跳过即可。

**索引** —— 关联表的两列都是外键，各自建索引（架构守卫要求
「外键列有索引」）：`(run_id)` 与 `(checkpoint_ref_id)`；
引用表新增 `(task_id, created_at DESC)`（恢复协调按 Task 找最近
Checkpoint，ADR-0036 影响①）。

### D8 —— 关联表纳入 ORM 映射

`ExecutionCheckpointRunRef` 加入 ORM 与显式导入清单，
映射表数量由 **14 张 → 15 张**。

**为什么这张表必须映射** —— 它承载「哪个 Run 用了哪个 checkpoint」，
是恢复协调（切片 C）的主查询路径；不映射就得用裸 SQL 查业务表 ——
违反 `CLAUDE.md` §6.1「不跨层直接访问其他模块内部实现」的同源纪律。

### D9 —— 数量口径

* 设计文档定义的表：**42 张 → 43 张**（新增关联表）；
* DDL 创建的表：**41 张 → 42 张**；
* ORM 映射的表：**14 张 → 15 张**；
* 配置项数量：不变（39 项）。

## 影响

### 影响① —— 恢复流程的查询路径变了

切片 C 的恢复协调将按 **Task** 找 checkpoint（`task_id` → 引用行 →
最新 checkpoint id），再由 Checkpointer 侧取实际可用的状态 ——
`CLAUDE.md` §5.3 的「恢复时以 Checkpointer 中实际可用的状态为准」不变。

### 影响② —— `CheckpointReferenceError` 的 `DUPLICATE_REFERENCE` 语义收窄

**仍然抛** 的场景：同一 `(thread_id, checkpoint_id)` 被登记到**另一个 Task**。
**不再抛** 的场景：同一 `(thread_id, checkpoint_id)` 被**另一个 Run**（同一 Task）
登记 —— 这现在是**合法的跨 Run 复用**。

### 影响③ —— 契约条款撤除

[ADR-0033](0033-runtime-ports-session-and-error-contract.md) D3 修订段的
「调用方不得用旧 Run 的 checkpoint id 在新 Run 登记」条款**作废**，
由本 ADR D2 取代。Ports 模块的 docstring 同步更新。

### 影响④ —— 离线 DDL 解析器的能力扩展

同 [ADR-0035](0035-task-level-idempotency-key.md) 影响③：
`DROP COLUMN` / `ADD COLUMN` / `ADD CONSTRAINT ... UNIQUE` /
**多文件按版本号顺序**解析，都是 `parse_ddl()` 此前没有的能力。

## 修订

* **2026-12-06** —— 初版裁决通过（§D1 ~ §D9）。
* **2026-12-06 · 实施期修正** —— `scripts/sql/V0001__initial_schema.sql`
  里有**一条**改动：原
  `CREATE INDEX idx_execution_checkpoint_ref_run_id_created_at ON runtime.execution_checkpoint_ref (run_id, created_at DESC)`
  改成了按 `task_id` 建立（`idx_execution_checkpoint_ref_task_id_created_at`）。

  **为什么必须改** —— 该索引建立在**本 ADR 要删掉的 `run_id` 列**上；
  删列会**连带删掉**这条索引，于是「**重复执行 `init_db.sql`**」时
  V0001 会重新尝试建它、因列不存在而失败 —— **`init_db.sql` 的幂等性
  被破坏**。

  **改后的索引不是「凑数」** —— 按 `task_id` 建索引正是恢复协调的真实
  用途（ADR-0036 影响①：恢复流程按 Task 找最近 Checkpoint）。

  **对全新初始化的库结构等价**；对已跑过旧版 V0001 的库，`V0002` 会
  补建同名索引（`CREATE INDEX IF NOT EXISTS`）。

  **这不是「改版本化脚本」的普遍许可** —— 版本化脚本的**内容变更**只在
  「后续版本会删掉它所依赖的对象」这一种情形下发生，且必须写明理由。
  常规的表结构变更仍然**只走新的版本脚本**（`CLAUDE.md` §6.2）。
