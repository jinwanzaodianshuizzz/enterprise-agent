# ADR-0045：Outbox 投递可靠性（退避重试与失败终态的语义收窄）

- **状态**：Accepted（2026-12-08 项目负责人裁决）
- **日期**：2026-12-08
- **来源**：Phase 2 切片 D（故障恢复）规格 §9 —— [phase-2.0d-fault-recovery.md](../development/phase-2.0d-fault-recovery.md)
  §9（Outbox 投递可靠性）、规格 §17.1 D10
- **关联**：
  [ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与就地修订纪律）、
  [ADR-0034](0034-runtime-messaging-contract-and-queue-topology.md)（消息契约与队列拓扑）、
  [ADR-0023](0023-orm-mapping-and-repository.md) D6（约束名逐字对齐）、
  [ADR-0015](0015-database-cross-cutting-conventions.md)（版本化 SQL 脚本）、
  `CLAUDE.md` §4 红线 13（幂等与可靠性）、§6.1（架构守卫）、§6.2（数据库）
- **正式基线位置**：`Enterprise Agent V2.0 架构与实现设计文档.md` §9.3（Maintenance Worker Pool）、
  §14.1（Outbox Pattern 行 1555–1584）
- **CLAUDE.md 位置**：§4 红线 13、§6.1、§6.2
- **裁决人**：项目负责人

## 问题

### 缺口：投递失败即永久丢失

Phase 2 切片 B 落地后，Outbox 的投递失败路径是**单向门**：

- `runtime/outbox/repository.py` 的 `mark_failed` 把 `status` 置为 `FAILED`；
- `claim_pending` **只捞 `PENDING`**。

两者相乘 ⇒ **一次投递失败**（MQ 抖动、连接断、Broker 重启）就让这条
Task 的派发事件**永久消失** —— Task 卡在 `QUEUED` 无人问津，
而没有任何代码路径会把它捞出来。

### 为什么不能靠「人工重投」

基线 §9.3 要求各 Worker Pool 支持独立配置「**重试次数 / 消息死信策略**」，
这条要求在切片 B 落地时**没有落点**。把重投寄托在人工上，等于让
「一次网络抖动」变成「一次人工工单」—— 故障恢复能力必须**自动**。

### 为什么不能靠「加重投」

无限重投的坏消息会把投递器打成**活锁**（一条永远投不出去的事件
持续占用批次）。必须有**次数上限**与**可诊断的终态**。

### 为什么不能靠「加一列判断」

一种朴素做法是「靠 `next_attempt_at IS NULL` 区分可重试 / 终态」。
但那样**状态、枚举、DDL CHECK 三处的语义对不齐** —— 状态字段说的是
「投递失败」，行为说的是「放弃」，两个事实藏在同一列的空值里。
本 ADR 选择**扩枚举**（见 D1）。

## 决策

### D1 · `OutboxStatus` 扩一个取值 `RETRYING`

| 取值 | 语义 |
|---|---|
| `PENDING` | 待投递（既有） |
| `PUBLISHED` | 已投递成功（既有） |
| `FAILED` | **投递失败且已达重试上限** —— 终态，不再自动重投，留 `last_error` 待人工（既有取值，**语义收窄**） |
| `RETRYING` | **投递失败、可重试** —— 配 `next_attempt_at`，到期后重新可捞（**新增**） |

**新成员追加到枚举末尾** —— ORM 枚举与 DDL CHECK 的取值域必须**逐字、含顺序**
一致（守卫 M6），插在中间会让既有库的 CHECK 顺序与枚举漂移。

**`FAILED` 的语义收窄** —— 原义是「投递失败」，现义是「投递失败**且放弃**」。
这是一处**语义收窄**（不是新增能力），须在切片 B 规格 §10.3 与排除项表
加**就地修订指针**（不静默覆盖，见 ADR-0031 D3）。

### D2 · 新增 `next_attempt_at` 列（可空 `timestamptz`）

「下次可领取时刻」。空 = **不参与退避调度**（`PENDING` 行天然为空；
已达上限的终态行也为空 —— 它不会再被领取）。

**为什么用一列而不是派生** —— 退避时刻**由投递器算**（配置 + 失败次数），
不是能从其它列推出来的。

### D3 · 退避是指数退避 + 封顶

```
退避时长 = base × 2^(已失败次数 - 1)     封顶到 max
```

- `base` / `max` / 最大投递次数：**配置项**
  （`EA_OUTBOX_RETRY_BASE_SECONDS` / `EA_OUTBOX_RETRY_MAX_SECONDS` /
  `EA_OUTBOX_MAX_PUBLISH_ATTEMPTS`）；
- 首次失败 ⇒ `base × 2^0 = base`。

**为什么指数** —— 固定间隔在「上游整体不可用」时会持续加压；
指数退避把重试压力随恢复时间**递减**。

**为什么封顶** —— 指数增长无上限，最终会大到「事件实际被遗弃」。

### D4 · 领取条件扩为「`PENDING` 或已到期的 `RETRYING`」

```sql
status = 'PENDING'
OR (status = 'RETRYING' AND next_attempt_at IS NOT NULL AND next_attempt_at <= now())
```

**互斥机制不变** —— 仍是 `FOR UPDATE SKIP LOCKED`，
**多个投递器实例天然互斥**（规格 §11.4：投递器可多实例）。

**方法名不改** —— `claim_pending` 的语义扩展为「领取可投递事件」，
改名会让既有调用方与测试一起改，而语义变化在 docstring 里写清即可。

### D5 · 上限判定在投递器，不在仓储

仓储是**数据访问**（不该知道配置）；上限是**投递策略**（要配置）。
边界在投递器的 `_mark_failure`：

- **未达上限** ⇒ `mark_retry`（落 `RETRYING` + 写 `next_attempt_at`）；
- **已达上限** ⇒ `mark_failed`（落 `FAILED` 终态 + 保留 `last_error`）。

**不留「无条件置 `FAILED`」的后门路径** —— 可重试的失败一律走 `mark_retry`。

### D6 · `publish_attempt` 语义扩展为「累计投递次数」

原义是「失败次数」。现义是「**累计投递次数**」—— 每次领取并尝试投递即 +1
（**含成功那次**）。只有这样「达上限 ⇒ 停 `FAILED`」的上限才是
「总投递次数上限」而非「失败次数上限」，与规格 §9.3「最大投递次数」一致。

### D7 · 取代「`FAILED` 事件重投」

切片 B 规格留给切片 D 的两条里，「**`FAILED` 事件重投**」被本 ADR 的
`RETRYING` 机制**取代**：可重试的失败**不再终态**，由 `next_attempt_at`
驱动自动重试；只有超限的失败才停在 `FAILED`。**不是并存**。

### D8 · `mark_published` 接受 `RETRYING` 行

退避重投的那次，行的状态已是 `RETRYING` —— 条件更新若仍限定 `PENDING`，
它就永远停在 `RETRYING` 里。故 `mark_published` / `mark_retry` /
`mark_failed` 的条件统一为「当前是 `PENDING` **或** `RETRYING`」。

## 后果

### 正面

- **投递失败不再永久丢失** —— 一次 MQ 抖动不再让一个 Task 卡在 `QUEUED`；
- **失败可诊断** —— 终态保留 `last_error`，且 `next_attempt_at` 让「还在重试」
  与「已经放弃」在数据上**可区分**；
- **多投递器实例仍然安全** —— 互斥机制（`SKIP LOCKED`）未变。

### 代价与取舍

- **`FAILED` 的语义变了** —— 既有依赖「失败即终态」的判断要改
  （本切片内只有投递器一个调用方）；
- **多了一列与一个枚举取值** —— DDL CHECK 需 `DROP` + `ADD`（PostgreSQL 的
  CHECK 不支持扩域语法）；
- **退避期间事件处于中间态** —— `RETRYING` 的事件既不是「待投递」也不是
  「已放弃」，查询口径必须区分（`list_pending` 只列 `PENDING`，
  `claim_pending` 才是「可领取」口径）。

### 不做

- **无限重投**（会活锁）、**无上限的终态**（无法诊断）；
- **重投的事件重建** —— 沿用**同一条** `outbox_event` 行推进状态，
  不新建行（避免同一逻辑事件在表里出现多行）；
- **DLQ 消费者 / 死信重投运维流程** —— 属 Phase 7 运维范畴。

## 修订与追溯

- **就地修订**（加指针，不静默覆盖）：
  - 切片 B 规格 §10.3 与排除项表 —— `FAILED` 语义收窄 + 「`FAILED` 事件重投」被取代；
  - `docs/database/database-design.md` §2.1.10 表定义与 §2.2 R9 裁决项；
  - `runtime/outbox/models.py` 的 `OutboxStatus` docstring。
- **落地实现**：`EA-2D0-T02`（退避重试），Schema 变更在 `EA-2D0-T01`。
