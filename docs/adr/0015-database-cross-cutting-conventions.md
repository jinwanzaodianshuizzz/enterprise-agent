# ADR-0015：数据库横切规范与核心 ID 策略

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：Phase 0.2B-01 数据库设计核对（只读审查）与 `docs/database/database-design.md` 第一部分
- **裁决人**：项目负责人

## 问题

正式架构基线 §13.2 ~ §13.6 给出了 42 张表的**表名与职责**，但**没有一张表有字段级定义**；主键策略、外键关联列、唯一约束落表、索引清单、枚举类型载体均未定义。其中有 8 项属跨表横切约定，不确定就无法开展逐表设计，因而阻塞 Phase 0.2B 的 `scripts/init_db.sql`（详见 `docs/database/database-design.md` 附录 A 的 B1–B8）。

同时，基线 §13.7 行 1527「租户业务数据**尽可能**带 tenant_id」措辞过软，无法直接转为 DDL；基线 §13.1 行 1430–1432「LangGraph Checkpointer 使用独立管理的 Schema **或**独立数据库连接配置」为二选一未决。

本 ADR 一次性收敛这些横切约定，作为逐表设计与 DDL 的共同前提。

## 决策

### 一、主键与 ID 类型：UUIDv7，应用层生成

全部 42 张表的主键使用 `uuid` 类型，值由应用层生成 UUIDv7。

**IAM 表例外**：

| 表 | 主键 | 附加约束 |
|---|---|---|
| `iam.permission` | `code` 直接作主键 | 权限码全局共享 |
| `iam.tenant` | `uuid` 代理键 | `code` 唯一 |
| `iam.user` | `uuid` 代理键 | `username` 唯一 |
| `iam.role` | `uuid` 代理键 | `(tenant_id, code)` 唯一 |

理由：多 Worker 并发写入区（`runtime.agent_event`、`outbox_event`、`tool_execution`、`worker_lease`）应用层生成避免序列单点争用；UUIDv7 前缀含毫秒时间序，主键 B-tree 插入接近顺序写，抵消 UUID 相对 BIGINT 的体积代价；`agent_event.seq`（Task 内单调）与业务 id 解耦，互不干扰。

**实现约束**：Python 3.11 无标准库 `uuid.uuid7()`（3.14 起），PostgreSQL 原生 `uuid7()` 需 PG 18。0.2B 依赖清单需引入相应生成方案，或由本仓库实现生成逻辑。此项属依赖选型，不属架构决策。

> **落地裁决（2026-12-03 · [ADR-0022](0022-database-access-foundation.md) D1）**：目标 PG 版本定为 **16**，
> 因此**不采用** PG 18 的原生 `uuid7()`；`uuid6` 依赖保留，并在
> `shared/utils/ids.py` 收敛为**唯一入口** `new_uuid7()` —— 业务代码不得直接 import `uuid6`。
> 本条与 ADR-0022 D1 **不构成矛盾**：此处定的是「ID 语义与生成位置（应用层）」，
> ADR-0022 D1 定的是「用哪个库实现」，两者结论一致（应用层生成 UUIDv7）。

### 二、IAM 角色体系租户化：`iam.role` / `iam.user_role` / `iam.role_permission` 携带 `tenant_id`

`iam.role` 的唯一约束作用域为 `(tenant_id, code)`。`iam.permission` 作为全局权限码目录，**不携带** `tenant_id`。

理由：支持租户内自定义角色，避免后续扩展时改表结构。租户差异同时通过 `app.agent_config` / `app.tool_permission` / `app.knowledge_permission` 等配置表表达。

`app.model_provider` 同理视为**全局共享目录，不携带** `tenant_id`；租户通过 `app.model_config` 引用。

`iam.tenant`（自身）与 `iam.permission` 不携带 `tenant_id`。

### 三、`fencing_token` 分配：PostgreSQL 全局序列

`runtime.worker_lease.fencing_token` 为 `bigint`，由数据库序列分配，全局单调递增。分配不产生读-改-写竞争，无事务锁。

理由：全局序列使任意两个 token 可直接比较新旧（失效 Worker 与新 Worker 的写入裁决依赖此比较，`CLAUDE.md` §5.9）；per-worker 自增方案下跨 Worker 的 token 不可比，需额外列补足，复杂度不划算。

满足 `agent-runtime-development` SKILL 行 174「token 递增需数据库序列或等价机制，不得靠读-改-写」。

### 四、`runtime.agent_task_context` 定位：持久化的任务级结构化上下文

该表与基线 §四 的上下文管理体系（Context Builder / Token Estimator / Compressor / Pruner）**分离**：

- 基线 §四 的 Harness 内存态上下文**不落此表**；
- 本表存储**跨 Run 可复用、需持久化的任务级结构化数据**，用于 Run 恢复时重建任务上下文。

`context_type` 取值：`slot` / `tool_result` / `citation`。

理由：基线 §13.4 仅给出表名与「结构化任务上下文」一行职责，未给字段定义。两种备选定位中，「运行时装载上下文的持久化快照」与 LangGraph Checkpointer 的 Graph State 存在内容重叠，逼近 `CLAUDE.md` §5.3「不重复保存 Graph State」的相邻红线；本决策选择与 Checkpointer 内容不重叠的定位。

## 同时默认采用的横切约定

以下 10 项在同轮核对中按推荐方案默认采用，一并记录在案，可随时提出修订：

| # | 约定 | 内容 |
|---|---|---|
| 1 | 公共列规范 | `created_at` / `updated_at` 为 `timestamptz NOT NULL DEFAULT now()`，由应用层显式更新，不使用数据库触发器；`created_by` 可空，引用 `iam.user.id` |
| 2 | 删除语义 | 统一用状态位表达删除，不引入 `deleted_at` 软删除标记（`knowledge.document` 已有 `DELETED` 状态） |
| 3 | 枚举载体 | 统一 `text` + `CHECK` 约束，不使用 PostgreSQL 原生 `ENUM`（基线状态集合标注为「建议状态」且可演进） |
| 4 | `thread_id` 落表 | `runtime.agent_session.thread_id` 独立列，`UNIQUE NOT NULL`，与 `session_id` 一一对应 |
| 5 | 跨 Schema 外键 | 启用。PostgreSQL 同库内跨 Schema FK 完全支持，`approval` → `runtime`、`knowledge` → `app` 的引用是硬约束 |
| 6 | 级联删除语义 | 全部 `ON DELETE RESTRICT`（默认 `NO ACTION`）。审计类数据不随主体消失；级联需求改由应用层显式执行 |
| 7 | 外键列索引 | 所有 FK 列建索引（PostgreSQL 不自动为 FK 建索引） |
| 8 | `init_db.sql` 职责 | 入口 + 幂等模式；DDL 承载于 `scripts/sql/VNNNN__*.sql`。破坏性重置脚本单独放 `scripts/dev_reset_db.sql` |
| 9 | Checkpointer 归属 | **排除**在 `init_db.sql` 之外；由 LangGraph Checkpointer 自行管理，本仓库不建不改（基线 §13.1 行 1432、§13.8 行 1546） |
| 10 | `runtime.worker` 的 `tenant_id` | **不携带** —— Worker 是平台级资源，非租户业务数据 |

## 落地动作

- `docs/database/database-design.md` 第一部分状态由「待裁决」转为「已裁决」，各处结论按本 ADR 落定；§2.2 待裁决项表同步更新。
- `docs/adr/0015-database-cross-cutting-conventions.md` —— 本文件。
- 正式架构基线**本次不修改**。本 ADR 属实现期契约，落定后需由另一次显式的基线修订回写 §13.7（补齐索引约定、消除「尽可能」措辞、统一 `(task_id, seq)` 的规范强度）与 §13.1（Checkpointer Schema 归属收敛为「独立 Schema，由 Checkpointer 自行创建」）。

## 影响

- 阻塞项 B2（主键策略）、B3（`thread_id` 落表）、B5（`tenant_id` 范围）、B6（枚举载体）、B7（Checkpointer 归属）解除。
- B4（外键关联列名）随 §5 策略确定，仅剩逐表列名待填。
- B8（脚本职责划分）随第 8 项默认采用解除。
- **B1（39 张表字段级设计）未解除** —— 逐表设计继续进行，DDL 仍待全部 42 张表定稿。
- UUIDv7 的依赖需求进入 Phase 0.2B 依赖清单。
- `iam` Schema 因角色租户化而复杂度上升，Phase 1 需配套租户管理能力才能完整用起该能力。
