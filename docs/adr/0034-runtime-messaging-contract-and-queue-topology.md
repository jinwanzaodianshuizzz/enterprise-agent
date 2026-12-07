# ADR-0034：Runtime 消息契约、队列拓扑与 RabbitMQ 接入

- **状态**：Accepted（2026-12-06 项目负责人裁决，随 Phase 2.0b 切片 B 落地）
- **日期**：2026-12-06
- **来源**：[ADR-0029](0029-phase-2-slicing-and-key-choices.md) §D4（**明确不裁决**的四项：
  RabbitMQ 版本约束、队列拓扑细节与死信策略、`EA_RABBITMQ_*` 配置项清单、
  测试栈 RabbitMQ 实例的端口与口令、Outbox 消息的具体类型清单）
  + 切片 B 规格 [`phase-2.0b-runtime-message-and-execution.md`](../development/phase-2.0b-runtime-message-and-execution.md)
- **关联**：[ADR-0029](0029-phase-2-slicing-and-key-choices.md) §D2（消息契约用 pydantic 模型）、
  [ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与编号隔离）、
  [ADR-0032](0032-runtime-orchestration-state-and-concurrency-contract.md) D1 ~ D6、
  [ADR-0033](0033-runtime-ports-session-and-error-contract.md) D1（Ports 通道的会话来源）、
  [ADR-0015](0015-database-cross-cutting-conventions.md)（横切约定）、
  [ADR-0006](0006-alembic-migration-policy.md)（不用迁移框架，改表走版本化 SQL 脚本）、
  [ADR-0022](0022-database-access-foundation.md) D4（读写分离的事务入口）
- **裁决人**：项目负责人

## 问题

切片 A 交付的是 Runtime 的**状态层**：Session / Task / Run 三个 Manager、状态机、
`session_lock` 互斥、Checkpoint Coordinator、Ports 通道。切片 B 要补上**消息与执行** ——
而这一层有四件事**每个实现方都得重新踩一遍**，它们**不是某个实现体的细节**：

### 一、消息契约没有落点

`runtime.outbox_event.event_type` 是**自由 `Text`**（无 CHECK、无枚举），
`OutboxRepository.append()` 收**裸 `dict`** —— 「有存储没契约」。后果很具体：
字段拼错只有运行期才炸；事件类型取值域从未收敛，无法给 DDL 加 CHECK；
消费端拿到的 `payload` 是一坨没有形状保证的 JSON。

[ADR-0029](0029-phase-2-slicing-and-key-choices.md) §D2 已裁决「**用 pydantic 模型定义
消息 schema**（事件类型枚举 + 版本字段），序列化进 `payload`」—— 但**模型长什么样、
放哪、枚举怎么与 DDL 对齐**，还没定。

### 二、队列拓扑与死信策略没定

RabbitMQ 从未接入（`aio-pika` 不在依赖里，`infrastructure/` 下没有 `rabbitmq` 子包）。
「交换机用什么类型、路由键怎么拼、队列叫什么、死信去哪、消息要不要持久化、
发布要不要 confirm」—— ADR-0029 §D4 **明确不裁决**，留给切片 B。
这些细节看起来琐碎，但**每一个都会变成运维与排障的日常**；没有裁决，
实现就会各写各的。

### 三、`aio-pika` 的引入有前置条件，且条件本身会改变守卫的判定

[ADR-0029](0029-phase-2-slicing-and-key-choices.md) §影响② 已经写明：引入 `aio-pika`
**必须**同时满足三个条件 —— ①SDK 归属表里 `aio_pika` 条目从「预留」转为
「已落地受限条目」，否则架构守卫规则五**不做越界判定**；②规则五**覆盖组合层
`apps/`** —— Worker 消费代码**不得直接** `import aio_pika`；③生产依赖清单断言与
配置项数量断言须同步更新。这三条不是「实现细节」，是**架构守卫的判定范围本身**。

### 四、投递器的抢占语义需要落点

`outbox_event` 只有主键保证、**无业务幂等约束**（ADR-0029 §D1 点的缺口）；
`OutboxRepository` 只有 `list_pending`（**没有行锁**）—— 多个投递器实例会捞到同一批事件。
「投递器如何抢占、抢占用什么机制、要不要加列」需要裁决，否则要么重复投递、
要么得加认领列（改 Schema）。

## 决策

### D1 —— 消息契约用 **pydantic 模型**：事件类型枚举 + 版本字段 + `extra="forbid"`

- 模型定义在 **`runtime/messaging/contracts.py`** —— Runtime 层的**中立位置**：
  投递器与消费端**都在 Runtime 侧**（Worker 进程属 Runtime 侧装配），
  定义在 `runtime/messaging/` 让两者共用一个落点；
- **事件类型枚举**（`OutboxEventType`）与 **CHECK 约束**取值清单**逐字对齐、含顺序**
  —— 一致性守卫逐字比对（与 ORM ↔ DDL 守卫同一手法）；
- **版本字段** `message_version: int = 1` —— 契约演进的抓手；
- **`extra="forbid"`** —— 契约外的字段**直接拒绝**，不静默吞掉；
- `payload` 列存 `model_dump_json()` 的结果。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| 继续用裸 `dict` | 拼错只有运行期才炸；事件类型无法收敛为枚举，DDL 加不了 CHECK —— 这正是 ADR-0029 §D2 要解决的现状 |
| 用 dataclass / TypedDict | 无运行时校验；`extra` 行为要自己实现 —— pydantic 是已锁定的核心依赖，不新增依赖 |
| 模型定义在 `runtime/ports/` | Ports 层是**跨层**通道；消息契约是 Runtime **内部**的投递契约（消费端也在 Runtime 侧），放 Ports 会让 Harness 看见它不需要看见的东西 |

### D2 —— 队列拓扑：**topic 交换机 + 路由键 + 死信队列 + 持久化 + publisher confirm**

| 项 | 取值 |
|---|---|
| 交换机 | `ea.events`（**topic**，durable） |
| 路由键 | `task.created`（与 `outbox_event.routing_key` 列一致） |
| 队列 | `ea.agent.tasks`（durable） |
| 死信交换机 / 队列 | `ea.events.dlx` / `ea.agent.tasks.dlq` |
| 消息持久化 | `delivery_mode=2` |
| 发布确认 | **开启 publisher confirm** |

- **交换机与队列由 Worker 进程声明**（幂等声明），**投递器只 publish** ——
  拓扑所有权只有一处；
- **publisher confirm 必须开** —— 「发出去」必须是**确认过**的，
  否则 Outbox 的「已发布」标记不可信。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| direct 交换机 + 固定 routing key | 加第二种事件类型就要改交换机类型；topic 的前缀路由（`task.*`）能一条绑定覆盖多类事件 |
| 不开死信 | NACK(requeue=False) 的消息**无处可去**，直接丢；排障时看不到「被拒绝过」的消息 |
| 不持久化消息 | Broker 重启即丢 —— 与 Outbox「已发布」的语义矛盾（业务侧已认为投递完成） |
| 不开 publisher confirm | 「已发布」标记可能在消息根本没出去时就落下 —— 丢消息且不可察觉 |

### D3 —— `aio-pika` 引入的**三个前置条件**与 SDK 归属

[ADR-0029](0029-phase-2-slicing-and-key-choices.md) §影响② 的三条**全部照办**：

1. SDK 归属表里 `aio_pika` 从「预留（已落地=False）」转为「**已落地受限条目**」，
   归属路径 `infrastructure/rabbitmq`；
2. **规则五覆盖组合层 `apps/`** —— `apps/` 下**不得**出现 `import aio_pika`；
   Worker 消费代码一律经 `runtime/ports/` 的窄接口拿能力；
3. **生产依赖清单断言**与**配置项数量断言**同步更新。

**`aio_pika` 的类型不出现在 `runtime/` 与 `apps/`** —— MQ 窄接口用自己的 DTO
表达「发布一条消息 / 消费一条消息」。

### D4 —— `EA_RABBITMQ_*` 与 Worker 参数：显式配置，缺配置**拒绝启动**

> **修订**：2026-12-06 —— 本条的**基数**已被 Phase 1.1 推高：
> 配置项总数为 **44** 项（[ADR-0037](0037-local-authentication-and-token-contract.md)
> 影响①新增 5 项 `EA_AUTH_*`）。**本切片新增 13 项不变**，
> 故目标总数为 **44 → 57**（原写 39 → 52）。数量口径以**规格 §12** 为准。

- 新增 **13 项**配置项（现 44 → 57），清单见规格 §12；
- **`EA_RABBITMQ_URL` 未配置时 Worker 进程拒绝启动** —— 与 `EA_DATABASE_URL`
  在 production 的护栏同一口径（生产化必须显式配置，不能靠默认值蒙混）；
- **`EA_WORKER_HEARTBEAT_INTERVAL_SECONDS` 必须小于
  `EA_WORKER_LEASE_TTL_SECONDS / 2`** —— 否则租约会在两次心跳之间过期，
  Worker 会平白失权；
- 口令用 `SecretStr` 承载，**不得**进日志与事件。

### D5 —— Schema 变更走 `V0003`：`outbox_event` 三处；**不改 Task 级幂等键的既有设计**

> **修订**：2026-12-06 —— 本条有**两处**已被后续裁决取代：
> ①**版本号** —— `V0002` 已被 Phase 2.0 前置占用（Task 业务幂等键与
> Checkpoint 引用解耦，见 [ADR-0035](0035-task-level-idempotency-key.md) D7），
> 本切片的 Schema 变更**顺延为 `V0003`**；
> ②**Task 级幂等键的表述** —— 「不在本切片」**成立**，
> 但**理由已变**：服务端侧能力已由
> [ADR-0035](0035-task-level-idempotency-key.md) **实施**
> （`create_task` 的 `idempotency_key` **已生效**，不再是「保持被忽略」），
> 键的**来源契约**已由
> [ADR-0038](0038-task-idempotency-key-source.md) 裁决。
> 本切片**不触碰**其既有设计。

`scripts/sql/V0003__*.sql` 三处变更：`idempotency_key`（可空）+ 条件唯一索引
`UNIQUE (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL`；
`event_type` 收敛为 CHECK 枚举；新增 `message_version`。

- **幂等键可空** —— 让「不提供业务键」与「提供了业务键」的调用方共存，
  参照 `runtime.tool_execution` 的既有做法；
- **不改 Task 级业务幂等键的既有设计** —— 服务端侧已由 ADR-0035 实施、
  来源契约已由 ADR-0038 裁决；本切片**不引入** Task 创建端点，
  故**不触碰**幂等键的**读取点**（ADR-0038 D6 ~ D7）；
- 改表**不走 Alembic**（ADR-0006），走**版本化 SQL 脚本** + ORM ↔ DDL 一致性守卫。

### D6 —— 投递器抢占用 `FOR UPDATE SKIP LOCKED`（**不加认领列**），publish 与标记**同事务**

- `OutboxRepository` 新增 `claim_pending()`：`SELECT ... WHERE status='PENDING'
  ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT :limit` ——
  多个投递器实例各取各的，互不阻塞、互不重复；
- **「投递」与「标记已发布」在同一事务内** —— 否则会出现「标记了但没发」（丢消息）；
- 代价是「发成功但事务回滚」会**重复投递** —— 这是 Outbox Pattern 的**至少一次**语义，
  由**消费端幂等**兜底（`ensure_run` 建 Run 幂等 + Run 状态机作执行闸门）；
- **不加 `claimed_by` / `claimed_at` 认领列** —— `SKIP LOCKED` 已经够用；
  认领列属于「为多实例认领」预留，而本切片**没有**这个需求。

## 影响

- **消息有了契约** —— 事件类型可收敛为枚举、DDL 可加 CHECK、字段拼错在**边界**就炸；
- **拓扑有了唯一答案** —— 交换机、路由键、队列、死信的命名从此固定，
  运维与排障有共同词汇；
- **`aio-pika` 的引入落进守卫的判定范围** —— 组合层 `apps/` 也被规则五覆盖，
  Worker 消费代码**必须**经 Ports 窄接口；
- **Outbox 的业务幂等约束有了 DB 底座** —— 「同一业务事实不重复入队」从约定变成约束；
- **投递语义明确为「至少一次」** —— 重复投递是**契约的一部分**而不是意外，
  消费端因此**必须**幂等；
- **无新依赖之外的代价** —— 新增 `aio-pika` 一个生产依赖；配置项 44 → 57；
  `outbox_event` 一处 DDL 变更（版本化脚本）；
- **挂账项已收口** —— 「Ports 通道是否传递 `fencing_token`」这一跨 ADR 张力
  （ADR-0033 D1 明确 Ports 签名**不传执行权令牌**，而 CLAUDE.md §5.9 要求
  「Runtime 提供的 Checkpoint 等受控接口**在必要时校验** `fencing_token`」）
  **已裁决** —— 见 [ADR-0033](0033-runtime-ports-session-and-error-contract.md)
  **D4**：**校验点落在 Runtime 侧编排层**（Worker 在登记与写入前校验租约有效性），
  **Ports 签名不变宽**；切片 C 只在接 Checkpointer 后做一次**复核**
  （复核触发条件见 ADR-0033 D4 末段）。

## 落地动作

1. `docs/adr/0034-runtime-messaging-contract-and-queue-topology.md` —— 本文件。
2. `docs/development/phase-2.0b-runtime-message-and-execution.md` —— 切片 B 规格
   （D1 ~ D12 实施决策清单）。
3. `docs/development/phase-2.0b-runtime-message-and-execution-tickets.md` —— 票据拆分。
4. `backend/src/enterprise_agent/infrastructure/rabbitmq/` —— 适配器（D2 / D3）。
5. `backend/src/enterprise_agent/runtime/messaging/contracts.py` —— 消息契约（D1）。
6. `backend/src/enterprise_agent/runtime/ports/messaging_port.py` —— MQ 窄接口（D3）。
7. `backend/src/enterprise_agent/runtime/messaging/outbox_publisher.py` —— 投递器（D6）。
8. `backend/src/enterprise_agent/infrastructure/config/settings.py` + `backend/.env.example`
   —— 配置项（D4）。
9. `scripts/sql/V0003__*.sql` —— Schema 变更（D5）。
10. `docs/adr/README.md` —— 索引补录 `0034`。
11. `docs/development/README.md` —— 台账补记切片 B 规格与本裁决。

## 修订

- **2026-12-06 · 状态转为 Accepted** —— D1 ~ D6 逐条由项目负责人裁决采纳。
  同日，规格 §10.3 末尾那处**跨 ADR 挂账**（「Ports 通道是否传递
  `fencing_token`」）**一并收口** —— 裁决落在
  [ADR-0033](0033-runtime-ports-session-and-error-contract.md) **D4**
  （校验点落在 Runtime 侧编排层，Ports 签名不变宽）；本 ADR 的 D1 ~ D6
  **均未因此改变**。
- **2026-12-06 · 实施前口径订正** —— 本 ADR 裁决于 Phase 2.0 前置**之前**，
  彼后有三项事实变化落地，使本 ADR 的**引用性数值与理由**过期：
  ①**D4 / 「影响」段的配置项基数** —— Phase 1.1 新增 5 项 `EA_AUTH_*`
  （[ADR-0037](0037-local-authentication-and-token-contract.md) 影响①），
  总数 **39 → 44**；本切片仍新增 **13** 项，故为 **44 → 57**。
  ②**D5 的 Schema 版本号** —— `V0002` 已被 Phase 2.0 前置占用，
  本切片顺延为 **`V0003`**（[ADR-0035](0035-task-level-idempotency-key.md) D7）。
  ③**D5 中「Task 级幂等键」的表述** —— 服务端侧已由 ADR-0035 **实施**
  （不再是「参数位保持被忽略」），来源契约已由
  [ADR-0038](0038-task-idempotency-key-source.md) 裁决。
  **三项均只订正引用与理由，D1 ~ D6 的决策本身不变** ——
  拓扑、契约模型、抢占语义、`SKIP LOCKED` 与「至少一次」语义
  全部维持原样。
- **2026-12-06 · D1 与 D3 的落位口径澄清**（切片 B 第 2 轮实施后）——
  D1 把**消息契约**排除在 Ports 之外（理由：「放 Ports 会让 Harness 看见它
  不需要看见的东西」），D3 又把 **MQ 窄接口**放进 `runtime/ports/`。
  二者**不是同一条通道**，此前并列陈列易被读成自相矛盾，特此澄清：

  | 对象 | 落位 | 通道 | 服务对象 |
  |---|---|---|---|
  | **消息契约**（`contracts.py`） | Runtime **内部** | —— | Runtime 内部（投递器 / 消费端） |
  | **MQ 窄接口**（`messaging_port.py`） | `runtime/ports/` | Runtime ↔ **组合层** | Agent Worker / 组合层 |

  **MQ 窄接口进 Ports 的理由不是「Harness 要用它」**，而是「它是一条
  **跨层窄接口**」——组合层（`apps/`）不得直接 import `aio_pika`
  （D3 的规则五约束），而 Harness 并不消费队列消息。
  **D1 ~ D6 的决策本身不变。**
- **2026-12-07 · 落地状态** —— **D1 ~ D6 全部实施完毕**（切片 B 的
  11 张票 `EA-2B0-T01 ~ T11` 全部落地，第 1 ~ 6 轮）。
  **本 ADR 的决策正文一字未改** —— 实施记录、落地路径与验收用例
  一律在
  [`docs/development/phase-2.0b-runtime-message-and-execution.md`](../development/phase-2.0b-runtime-message-and-execution.md)
  （§17 交付物清单）
  与同目录票据文档（各轮实施记录），**此处只留指针**
  （ADR-0031 D2）。
