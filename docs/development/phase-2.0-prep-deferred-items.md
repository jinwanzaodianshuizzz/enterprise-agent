# Phase 2.0 前置 · 三项待决项收口

**阶段定位**：本阶段**不属于**基线 Phase 2 的四个切片（A/B/C/D），
而是把三件**已被识别、已被挂账、且阻塞后续阶段**的待决项一次收口。
三项分属不同主题，故按 [ADR-0031](../adr/0031-adr-granularity-ladder-and-retrofit.md)
D1 ~ D3 的粒度阶梯**分列三份 ADR**：

| 待决项 | 决策文档 | 实施落点 |
|---|---|---|
| Task 级业务幂等键 | [ADR-0035](../adr/0035-task-level-idempotency-key.md) | `runtime.agent_task` + `runtime/task/` |
| Checkpoint 引用与 Run 解耦 | [ADR-0036](../adr/0036-checkpoint-reference-run-decoupling.md) | `runtime.execution_checkpoint_ref` + `runtime/checkpoint/` |
| `frontend/` 脚手架提前 | 本文档 §三（实施顺序决策，不单独立 ADR） | 仓库根 `frontend/` |

**为什么单独成阶段而不是塞进切片 B** —— 切片 B 的规格已定案并被
[ADR-0034](../adr/0034-runtime-messaging-contract-and-queue-topology.md) 收口；
这三项里有两项**改的是切片 A 已交付的表结构**（DML 与 DDL 都动），
塞进切片 B 会让切片 B 的验收范围从「消息与执行」膨胀到「消息与执行 + 数据层改表 + 前端」。

**版本号占用** —— 本阶段的 DDL 变更占用 `scripts/sql/V0002__*.sql`；
切片 B 原计划的 `outbox_event` 变更**顺延为 `V0003`**
（[ADR-0035](../adr/0035-task-level-idempotency-key.md) D7）。

---

## 一、Task 级业务幂等键

**决策**：[ADR-0035](../adr/0035-task-level-idempotency-key.md) D1 ~ D8。

### 1.1 落点清单

| 层 | 文件 | 改动 |
|---|---|---|
| DDL | `scripts/sql/V0002__runtime_data_layer.sql` | `agent_task` 加列 + 唯一约束 |
| DDL | `scripts/init_db.sql` / `scripts/dev_reset_db.sql` | 引入 `V0002`；表数量口径 41 → 42 |
| 文档 | `docs/database/database-design.md` | §2.1.3 加列与唯一约束；§9.1 表数量口径；附录 B / C |
| ORM | `runtime/task/models.py` | `AgentTask.idempotency_key` + 唯一约束 |
| 数据层 | `runtime/task/repository.py` | `create()` 增参数；新增 `find_by_idempotency_key()` |
| 领域层 | `runtime/task/manager.py` | `create_task()` 实现两级幂等保护 |
| 领域层 | `runtime/errors.py` | 新增 `TaskIdempotencyConflictError` |
| 测试支撑 | `tests/_support/ddl.py` | 支持 `ALTER TABLE` / 多版本脚本 |
| 测试 | `tests/unit/test_orm_models.py` 等 | 列集合与约束断言 |

### 1.2 幂等语义（ADR-0035 D1 ~ D4）

* 作用域 `(tenant_id, idempotency_key)`；列为**可空**，无键的 Task 不参与去重；
* 命中 ⇒ **返回既有 Task**（重放），不报错；
* 命中但 `session_id` 不同 ⇒ 抛 `TaskIdempotencyConflictError`；
* 并发 ⇒ **先查 → 撞唯一约束 → 回滚 SAVEPOINT → 再查**（与
  `RunManager.ensure_run` / `CheckpointCoordinator` 同一手法）；
* 只翻译「正是那条唯一约束」的冲突，别的完整性故障原样抛出。

### 1.3 验收

* 同一 `(tenant_id, key)` 连续两次 `create_task` ⇒ 返回**同一个** `task_id`，
  且库中只有**一行**；
* 不同 `tenant_id` 的同一 key ⇒ **互不影响**；
* 同一 key 但不同 `session_id` ⇒ 抛 `TaskIdempotencyConflictError`；
* 并发两次同 key ⇒ 只有**一行**，两个调用都拿到**同一个** `task_id`；
* `idempotency_key=None` ⇒ **不去重**，每次新建一行。

---

## 二、Checkpoint 引用与 Run 解耦

**决策**：[ADR-0036](../adr/0036-checkpoint-reference-run-decoupling.md) D1 ~ D9。

### 2.1 落点清单

| 层 | 文件 | 改动 |
|---|---|---|
| DDL | `scripts/sql/V0002__runtime_data_layer.sql` | 新建关联表；引用表去 `run_id`；**回填**关联表 |
| 文档 | `docs/database/database-design.md` | §2.1.12 改写；新增 §2.1.13 关联表；§9.1 与附录 B / C 数量 |
| ORM | `runtime/checkpoint/models.py` | `ExecutionCheckpointRef` 去 `run_id`；新增 `ExecutionCheckpointRunRef` |
| 数据层 | `runtime/checkpoint/repository.py` | 新增 `CheckpointRunRefRepository` |
| 领域层 | `runtime/checkpoint/coordinator.py` | 登记语义改写（D2）；`list_by_run` 改走关联表 |
| 契约 | `runtime/ports/checkpoint_port.py` | docstring 更新；`DUPLICATE_REFERENCE` 语义收窄 |
| 装配 | `application/orm_registry.py` | 显式导入清单增关联表模型 |
| 文档 | `docs/adr/0033-*.md` | D3 修订段的「调用方责任」条款**作废**并注明 |

### 2.2 语义（ADR-0036 D1 ~ D4）

* 引用行 = 「某个 thread 上的某个 checkpoint 的一次登记」，
  **不含 `run_id`**，唯一约束仍是 `(thread_id, checkpoint_id)`；
* 关联表 `runtime.execution_checkpoint_run_ref`：
  `(checkpoint_ref_id, run_id)` 唯一，承担多对多；
* 登记命中既有引用且 **`task_id` 相同** ⇒ **允许**（补关联行）——
  这就是「跨 Run 复用」被允许的落点；
* 命中既有引用但 **`task_id` 不同** ⇒ 仍是 `DUPLICATE_REFERENCE`；
* `run_id` 归属校验（`RUN_TASK_MISMATCH`）**保留**。

### 2.3 验收

* 同一 Run 重复登记同一 `(thread_id, checkpoint_id)` ⇒ 幂等返回**同一引用行**；
* **另一个 Run**（同 Task）登记同一 `(thread_id, checkpoint_id)` ⇒ **成功**，
  关联表**多一行**，引用行**仍是同一行**；
* 另一个 **Task** 登记同一 `(thread_id, checkpoint_id)` ⇒ 抛
  `CheckpointReferenceError(reason="DUPLICATE_REFERENCE")`；
* `run_id` 不属于该 Task ⇒ 抛 `RUN_TASK_MISMATCH`；
* `list_by_run(run_id)` 返回该 Run 关联的**全部**引用。

---

## 三、`frontend/` 脚手架提前

**性质**：这是**实施顺序**决策（要不要在切片 C 之前把前端脚手架搭起来），
不是架构决策，故**不单独立 ADR**。

### 3.1 背景

`frontend/` 目录**至今不存在**（`CLAUDE.md` §7.1 已标注「尚未创建」）。
两处依赖它：

* **Phase 1.3**（最小聊天前端 6 项：登录 / 会话列表 / 新建会话 / 消息发送 /
  SSE 流式接收 / Markdown 渲染 / 中断生成 / 基础错误展示）；
* **切片 C**（SSE Gateway + 前端 SSE 流式与生成中断）。

两者都在**Phase 1.1 之后**。若脚手架等到 Phase 1.3 才搭，
Phase 1.1 交付的登录端点**没有东西可验证**（只能靠 curl）。

### 3.2 决策

**现在就建最小骨架** —— 目标是「**能构建、能跑起来、能连上后端**」，
**不含**任何聊天功能（聊天功能属 Phase 1.3）。

**边界**（明确不做，避免范围蔓延）：

* 不实现登录页、会话列表、消息发送、SSE、中断 —— 全部属 Phase 1.3；
* 不接入 CI 门禁 —— 前端构建纳入 CI 属独立决策，
  待脚手架稳定、Phase 1.3 落地后再议（避免在 CI 上引入不稳定因素）；
* 不做单元测试与端到端测试框架接入 —— 同上。

### 3.3 技术选型

| 项 | 取值 | 理由 |
|---|---|---|
| 框架 | Vue 3（Composition API + `<script setup>`） | `CLAUDE.md` §2 已定 |
| 语言 | TypeScript | 同上 |
| 组件库 | Element Plus | 同上 |
| 构建 | Vite | Vue 生态默认；`vite` + `@vitejs/plugin-vue` |
| 类型检查 | `vue-tsc` | 与 TS 配套 |
| 包管理 | npm | 本机可用；仓库无既有前端包管理约定 |

**版本锁定** —— `package.json` 用**精确版本**（不带 `^` / `~`），
`package-lock.json` 纳入版本控制。理由与 Python 侧一致
（`backend/uv.lock` 纳入版本控制）：构建结果可复现。

### 3.4 目录结构

```text
frontend/
├── package.json
├── package-lock.json
├── tsconfig.json      # **单文件** —— vite.config.ts 也在 include 里
├── vite.config.ts
├── index.html
├── .gitignore
├── README.md
└── src/
    ├── main.ts
    ├── App.vue
    ├── env.d.ts
    ├── api/          # 后端调用封装（骨架阶段仅一个健康检查探活）
    └── styles/
```

> **为什么只有一份 `tsconfig.json`** —— Vite 模板惯用
> `tsconfig.json` + `tsconfig.node.json` 两份（一份给应用代码、
> 一份给构建配置）。本骨架只有一个应用代码目录与一个构建配置文件，
> 拆两份反而要维护两处 `include`；`vite.config.ts` 直接进
> `tsconfig.json` 的 `include` 即可。

> **标识符一律英文** —— 与 `CLAUDE.md` §6.1 规则⑨一致：
> 前端的 **JS / TS 变量、函数、类型成员**全部英文；
> **CSS 类名也用英文**（BEM 风格的 `kebab-case`）。
> 界面**文案**仍是中文（面向中文用户）。

### 3.5 验收

* `npm ci` 在干净检出上成功；
* `npm run build` 成功产出 `dist/`；
* `npm run type-check` 通过；
* 开发服务器能起来并通过代理访问后端健康检查端点。

---

## 四、连带的口径更新

本阶段改动会触碰以下**硬编码数量断言**，必须同步：

| 断言位置 | 现值 | 新值 |
|---|---|---|
| `tests/unit/test_orm_models.py`（映射表数） | 14 | **17**（+ 关联表 + `iam.role` + `iam.user_role`） |
| `tests/integration/database/test_schema_structure.py`（表数） | 41 | **42** |
| `tests/unit/test_future_resource_contracts.py`（配置项数） | 39 | **44** |
| `docs/database/database-design.md` §9.1（设计文档表数 / DDL 表数） | 42 / 41 | **43 / 42** |
| `CLAUDE.md` §7.2（ORM 覆盖口径） | 41 / 14 | **42 / 17** |

**配置项 39 → 44 的 5 项全部来自 Phase 1.1**
（[ADR-0037](../adr/0037-local-authentication-and-token-contract.md) 影响①），
不在本阶段的范围内 —— 本阶段只改表，不改配置项。
**两阶段合并实施时，断言一次改到位即可。**

---

## 五、关联文档

* [ADR-0035](../adr/0035-task-level-idempotency-key.md) —— Task 级业务幂等键
* [ADR-0036](../adr/0036-checkpoint-reference-run-decoupling.md) —— Checkpoint 引用与 Run 解耦
* [ADR-0037](../adr/0037-local-authentication-and-token-contract.md) —— 本地登录与令牌契约
* [`phase-1.1-iam-login-and-tokens.md`](./phase-1.1-iam-login-and-tokens.md) —— Phase 1.1 规格
* [`phase-1.1-iam-login-and-tokens-tickets.md`](./phase-1.1-iam-login-and-tokens-tickets.md) —— Phase 1.1 票据
* [切片 B 规格](./phase-2.0b-runtime-message-and-execution.md) —— `V0002` → `V0003` 的顺延需同步
