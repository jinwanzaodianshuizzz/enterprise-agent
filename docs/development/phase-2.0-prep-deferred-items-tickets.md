# Phase 2.0 前置 · 三项待决项收口 —— 票据

规格：[`phase-2.0-prep-deferred-items.md`](./phase-2.0-prep-deferred-items.md)
决策：[ADR-0035](../adr/0035-task-level-idempotency-key.md) ·
[ADR-0036](../adr/0036-checkpoint-reference-run-decoupling.md)

## 一、票一览

| 内部编号 | 标题 | 阻塞于 | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-2P0-T01` | 离线 DDL 解析器支持 `ALTER TABLE` 与多版本脚本 | 无 | 测试支撑 | ✅ 已完成 |
| `EA-2P0-T02` | `V0002` 版本化 SQL 脚本（Task 幂等键 + Checkpoint 解耦） | T01 | 数据库 | ✅ 已完成 |
| `EA-2P0-T03` | 设计文档更新（`database-design.md`） | T02 | 文档 | ✅ 已完成 |
| `EA-2P0-T04` | Task 幂等键 —— ORM / 仓储 / Manager / 异常 | T02 | Runtime | ✅ 已完成 |
| `EA-2P0-T05` | Checkpoint 解耦 —— ORM / 仓储 / 协调器 / Ports | T02 | Runtime | ✅ 已完成 |
| `EA-2P0-T06` | `frontend/` 最小骨架 | 无 | 前端 | ✅ 已完成 |
| `EA-2P0-T07` | 文档回填（台账 / `CLAUDE.md` / 切片 B 版本号顺延） | T01 ~ T06 | 文档 | ✅ 已完成 |

**全部完成（2026-12-06）** —— 实施记录见
[`phase-2.0-prep-deferred-items.md`](./phase-2.0-prep-deferred-items.md)
与 ADR-0035 / ADR-0036。

## 二、阻塞图

```text
T01 ──► T02 ──► T03
             ├─► T04
             └─► T05
T06 （独立）
T07 （收尾）
```

---

### EA-2P0-T01：离线 DDL 解析器支持 `ALTER TABLE` 与多版本脚本

**为什么先做** —— `tests/_support/ddl.py` 的 `parse_ddl()` 此前只解析
**单个** `V0001__initial_schema.sql` 的 `CREATE TABLE`，加上「延后外键」形态的
`ALTER TABLE ... ADD CONSTRAINT ... FOREIGN KEY`。本阶段的 DDL 变更用到
`ADD COLUMN` / `ADD CONSTRAINT ... UNIQUE` / `DROP COLUMN`，
且落在**第二个**版本脚本里 —— 解析器不先扩展，ORM ↔ DDL 的单元测试
（`tests/unit/test_orm_models.py`）会把新增列误判成「多出来的列」。

**实现要点**

* 按**版本号升序**读取 `scripts/sql/V*.sql`（`V0001`、`V0002`…）；
* 支持 `ALTER TABLE <schema>.<table> ADD COLUMN <col> <type> [NULL|NOT NULL] [DEFAULT ...]`；
* 支持 `ALTER TABLE <schema>.<table> DROP COLUMN <col>`；
* 支持 `ALTER TABLE <schema>.<table> ADD CONSTRAINT <name> UNIQUE (<cols>)`；
* 既有「延后外键」解析保持不变；
* **不解析** `CREATE TABLE IF NOT EXISTS` 之外的 DDL（索引、序列、DO 块）——
  与既有口径一致。

**验收**

* 解析 V0001 + V0002 后的表集合 = 42 张；
* `runtime.agent_task` 的列集合含 `idempotency_key`、**不含** `run_id` 之外的误改；
* `runtime.execution_checkpoint_ref` **不含** `run_id`；
* `runtime.execution_checkpoint_run_ref` 被解析出来且列集合正确；
* 既有 V0001-only 的解析结果**不变**（回归）。

**必跑**：`tests/unit/test_orm_models.py`、`tests/unit/test_ddl_parser*.py`（新增）

---

### EA-2P0-T02：`V0002` 版本化 SQL 脚本

**内容**（**顺序敏感**，ADR-0036 D7）：

1. `CREATE TABLE IF NOT EXISTS runtime.execution_checkpoint_run_ref`；
2. **回填**：从既有 `execution_checkpoint_ref` 行按 `run_id` 建关联行
   （`DO` 块 + 存在性判断，保证**幂等**可重复执行）
   —— **必须在删列之前**：回填的数据源就是 `run_id` 列；
3. `ALTER TABLE runtime.execution_checkpoint_ref DROP CONSTRAINT IF EXISTS execution_checkpoint_ref_run_id_fkey`；
4. `ALTER TABLE runtime.execution_checkpoint_ref DROP COLUMN IF EXISTS run_id`；
5. `ALTER TABLE runtime.agent_task ADD COLUMN IF NOT EXISTS idempotency_key text`；
6. `ALTER TABLE runtime.agent_task ADD CONSTRAINT agent_task_tenant_id_idempotency_key_key UNIQUE (tenant_id, idempotency_key)`（`DO` 块 + 存在性判断）。

> **初稿的顺序写错了** —— 把「删列」排在「回填」之前，那样回填无从下手。
> 已按实施修正（ADR-0036 D7 的修订块同步记录）。

**连带**

* `scripts/init_db.sql` 加 `\ir sql/V0002__*.sql`；
* `scripts/dev_reset_db.sql` 加同一行 `\ir`，并把「41 张表已重建」改为 **42**；
* 约束名与 ORM 的 `unique_constraint_name("agent_task", "tenant_id", "idempotency_key")`
  **逐字一致**（ADR-0023 D6）。

**验收**

* 在既有 V0001 库上执行 V0002 ⇒ 成功；**重复执行** ⇒ 成功且结构不变；
* 既有引用行**没有失联** —— 回填后关联表行数 = 迁移前引用行数。

---

### EA-2P0-T03：设计文档更新

`docs/database/database-design.md` 是数据库结构的**事实来源** ——
集成测试 `tests/integration/database/test_schema_structure.py`
直接解析这份 Markdown 逐列比对真实库。**不改这份文档 = 集成测试必红**。

**改动点**

* §2.1.3 `runtime.agent_task` —— 加 `idempotency_key` 行 + 唯一约束条目；
* §2.1.12 `runtime.execution_checkpoint_ref` —— 去掉 `run_id` 行，
  唯一约束与索引说明改写；
* **新增** §2.1.13 `runtime.execution_checkpoint_run_ref`；
* §2.2 裁决项汇总 —— 加 R15 / R16；
* §9.1 表数量口径 —— 42/41 → **43/42**；
* 附录 B 表清单核对、附录 C ORM 模型 ≠ DDL —— 同步。

---

### EA-2P0-T04：Task 幂等键 —— ORM / 仓储 / Manager / 异常

见规格 §一 / §1.2。要点：

* `AgentTask.idempotency_key`（`Text`，可空）+ 唯一约束；
* `TaskRecord` 增字段；`TaskRepository.create()` 增参数；
  新增 `find_by_idempotency_key()`；
* `TaskManager.create_task()` —— 先查 → 撞约束 → **SAVEPOINT** → 再查；
* `runtime/errors.py` 新增 `TaskIdempotencyConflictError`
  （`code = "TASK_IDEMPOTENCY_CONFLICT"`，`category = VALIDATION_ERROR`）；
* 命中但 `session_id` 不同 ⇒ 抛冲突异常（ADR-0035 D4）。

**必跑**：`tests/unit/test_task_manager*.py`、
`tests/integration/database/test_runtime_repositories_core.py`

---

### EA-2P0-T05：Checkpoint 解耦 —— ORM / 仓储 / 协调器 / Ports

见规格 §二 / §2.2。要点：

* `ExecutionCheckpointRef` 去 `run_id`；新增 `ExecutionCheckpointRunRef` ORM；
* 新增 `CheckpointRunRefRepository`；
* `CheckpointCoordinator._register_reference` —— 命中且 `task_id` 相同 ⇒
  **允许跨 Run**（补关联行），不再抛 `DUPLICATE_REFERENCE`；
* `list_by_run` 改走关联表；
* `CheckpointRefPort` docstring 更新（`run_id` 语义变化）；
* `application/orm_registry.py` 显式导入清单增关联表模型；
* `docs/adr/0033-*.md` D3 修订段的「调用方责任」条款**标注作废**。

**必跑**：`tests/unit/test_checkpoint_coordinator*.py`、
`tests/integration/database/test_checkpoint_ref*.py`

---

### EA-2P0-T06：`frontend/` 最小骨架

见规格 §三。要点：Vue 3 + TS + Element Plus + Vite；
`package.json` 精确版本；`npm ci` / `npm run build` / `npm run type-check` 三条命令可用；
开发服务器能通过代理访问后端健康检查。

**不做**：聊天功能、CI 接入、前端测试框架。

---

### EA-2P0-T07：文档回填

* `docs/development/README.md` —— 台账：新增本子阶段；更新「已知待办」；
* `CLAUDE.md` §7.2 —— ORM 覆盖口径 **41 / 14 → 42 / 17**；
* 切片 B 票据 `EA-2B0-T04` 与规格 —— `V0002` → **`V0003`** 顺延；
* `docs/development/phase-2.0-prep-deferred-items.md` 的实现状态回填。
