# Phase 2.0b · 切片 B：Runtime 消息与执行（规格）

> **章节索引**：§1 背景与目标 · §2 工程现状核对 · §3 用户故事 · §4 术语澄清与分层落位 · §5 模块职责与边界 · §6 核心组件与关系 · §7 消息契约 · §8 Outbox Publisher · §9 Agent Worker 消费与执行 · §10 Lease / Heartbeat / Fencing · §11 RabbitMQ 接入契约与拓扑 · §12 配置项清单 · §13 装配与进程入口 · §14 实施决策清单 · §15 测试策略与验收标准 · §16 明确不在本阶段范围内的内容 · §17 交付物清单 · §18 Further Notes。

> **状态**：**已裁决，已实施**（2026-12-06 裁决落定；第 1 ~ 6 轮
> **T01 ~ T11 全部落地**，实施记录见同目录
> 票据文档「一·五 · 第 1 轮实施记录」及其后续五节）。
> **依据**：[ADR-0029](../adr/0029-phase-2-slicing-and-key-choices.md) D1 ~ D4（切片划分与三项技术选型）、
> [ADR-0032](../adr/0032-runtime-orchestration-state-and-concurrency-contract.md) D1 ~ D6（状态与并发契约）、
> [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md) D1 ~ D3（Ports 通道契约）、
> 切片 A 规格 [`phase-2.0a-runtime-orchestration.md`](./phase-2.0a-runtime-orchestration.md) §10 / §11 / §14。
> **不引入**规格未定义的功能。

---

## 1. 背景与目标

### 1.1 问题陈述

切片 A 把 Runtime 的**状态层**做实了：Session / Task / Run 三个 Manager、状态机、
`session_lock` 互斥、Checkpoint Coordinator、Ports 通道。但它**刻意停在没有消息的地方** ——
`apps/agent_worker/` 至今**只有 12 行 docstring**，`runtime/` 里的 `outbox_event` /
`worker_lease` 两张表**没有任何写入方**。于是 Phase 2 基线的三条验收里，
只有「Session、Task、Run 状态正确」这条能跑；「**重复消息不会重复创建 Run**」
与「**Worker 重启后可以恢复任务**」都还悬着。

切片 B 面对三个具体困境：

1. **消息从哪来、到哪去** —— `outbox_event` 的 `event_type` 是**自由 `Text`**（无 CHECK、无枚举），
   `append()` 收**裸 `dict`** —— 「有存储没契约」。RabbitMQ 从未接入（`aio-pika` 不在依赖里，
   `infrastructure/` 下没有 `rabbitmq` 子包），队列拓扑、死信策略、`EA_RABBITMQ_*`
   清单全部待决（ADR-0029 §D4 明确留给本切片）。
2. **谁去执行、执行的权是什么** —— `worker_lease` 表有 `fencing_token`（PG 序列 `nextval`），
   `WorkerLeaseRepository.renew / release` 已经**按 token 条件校验**，但**没有生产它的地方**：
   没有进程创建 lease、没有心跳、没有失联判定；而 Task / Run 的状态写入**不带任何执行权条件**
   —— 一个过期 Worker 仍能把 Run 从 `RUNNING` 改成 `SUCCEEDED`。
3. **重复投递怎么收敛** —— 基线验收「重复消息不会重复创建 Run」在切片 A 已下沉为
   `RunManager.ensure_run`（幂等，先查 + SAVEPOINT 撞约束读回）。但**「不重复执行」**
   还没有闸门：同一消息投两次，第二次拿到的既有 Run 处于什么状态、该不该再跑一遍，
   没有任何地方裁决。

### 1.2 目标

| # | 目标 | 对应基线验收 |
|---|---|---|
| G1 | 消息**有契约** —— 事件类型枚举 + 版本字段，pydantic 模型定义，序列化进 `payload` | — |
| G2 | Outbox **能投递** —— 投递器把 `PENDING` 事件发进 RabbitMQ，并可靠标记已发布 | — |
| G3 | Agent Worker **能执行** —— 消费消息 → 领 Task → 建 Run → 取得执行权 → 调 Harness 执行 → 回写状态 → ACK | — |
| G4 | 执行权**有落点** —— Lease / Heartbeat / Fencing Token 的**写入路径**落地；过期 Worker 不能继续产生有效写入 | Worker 重启后可以恢复任务（前半） |
| G5 | 重复投递**收敛** —— 同一消息重复消费不重复创建 Run、不重复执行 | 重复消息不会重复创建 Run |

### 1.3 目标之外

- **不做流式** —— Event Manager 实现、`AgentEvent` 的 `seq` 分配改造、SSE Gateway 属**切片 C**；
- **不做恢复扫描** —— Scheduler、Maintenance Worker、失联 Worker 的批量回收属**切片 D**；
  本切片只提供**单个 Worker 进程内**的心跳与失联判定；
- **不接 Checkpointer** —— 属切片 C；本切片的 Worker 调用 Harness 时**不接** Checkpointer；
- **不改 `agent_task` 的幂等键设计** —— 服务端侧能力**已由 ADR-0035 落地**
  （`create_task` 的 `idempotency_key` 已实现，作用域 `(tenant_id, idempotency_key)`）；
  键的**来源契约**已由 ADR-0038 裁决（客户端提供 + `Idempotency-Key` 请求头）。
  本切片**不改**这两处既有设计，只在 §7.2 说明与本切片的边界。

---

## 2. 工程现状核对

### 2.1 可直接复用的资产（不动）

| 资产 | 位置 | 说明 |
|---|---|---|
| `OutboxEvent` 表 + ORM | `runtime/outbox/models.py:54` | 列：`event_type`（自由 Text）/ `routing_key` / `payload` JSONB / `status`（`PENDING/PUBLISHED/FAILED`）/ `publish_attempt` / `last_error` / `published_at` |
| `OutboxRepository` | `runtime/outbox/repository.py:74` | `append` / `list_pending` / `mark_published` / `mark_failed`（**无 claim、无重试调度**） |
| `AgentEvent` 表 + `EventRepository` | `runtime/event/` | `(task_id, seq)` 唯一；`next_seq` 是读-改-写（切片 C 再动） |
| `Worker` / `WorkerLease` 表 + 仓储 | `runtime/worker/` | `worker_lease` 有 `fencing_token`（BigInt，无默认）+ `(worker_id, fencing_token)` 唯一；`renew` / `release` **已按 token 条件校验** |
| `next_fencing_token` | `runtime/worker/repository.py:264` | PG 序列 `runtime.fencing_token_seq` 的 `nextval` —— 全局单调，无读-改-写竞争 |
| `RunManager.ensure_run` | `runtime/run/manager.py:73` | **幂等建 Run** —— MQ 消费端复用（切片 A §10.2 的既定落点） |
| Task / Run 状态机 | `runtime/{task,run}/status_machine.py` | 迁移表 + `assert_*_transition` |
| `SessionManager` 会话锁 | `runtime/session/manager.py:101` | 过期锁可抢占并换新 `fencing_token`（与 Worker Lease 的令牌**各自独立**） |
| `EventPort` 协议 | `runtime/ports/event_port.py:75` | **只有协议、无实现** —— 实现属切片 C，本切片不动 |
| `DatabaseSessionProvider` + `assemble_runtime_components` | `apps/assembly.py:66,145` | Worker 角色的资源集合**只含数据库**（不含 Redis） |
| RabbitMQ **接入契约** | `infrastructure/future_contracts.py:93` | 归属路径 `infrastructure/rabbitmq`；进程级连接、Channel 由使用方作用域自建自关、释放顺序 channel→connection、**订阅型是惰性连接原则的例外** |
| compose 编排层的 rabbitmq | `deploy/compose/compose.yaml:127` | 已有服务与 `RABBITMQ_*` 变量（**只在编排层**） |

### 2.2 缺口清单

| 缺口 | 类别 | 本切片处置 |
|---|---|---|
| `aio-pika` 未引入；`infrastructure/rabbitmq/` 不存在 | 需新建 | §11 |
| `event_type` 自由 `Text`、无 CHECK；`payload` 无契约 | 需改 Schema | §7（D5 · `V0003`） |
| `outbox_event` 无业务幂等约束 | 需改 Schema | §7（D5 · `V0003`） |
| `OutboxRepository` 无 claim 语义 | 需新建（不改表） | §8（D3） |
| 消息契约模型不存在 | 需新建 | §7 |
| `apps/agent_worker/` 只有 docstring | 需新建 | §9 / §13 |
| 无 lease 生产者、无心跳、无失联判定 | 需新建 | §10 |
| Task / Run 状态写入**不带执行权条件** | 需新建（不改表） | §10（D6） |
| `EA_RABBITMQ_*` / Worker 配置项不存在（现 44 项） | 需新建 | §12 |
| `compose.test.yaml` 无 rabbitmq-test 实例 | 需新建 | §15 |

---

## 3. 用户故事

| # | 角色 | 故事 |
|---|---|---|
| US-01 | **API 侧调用方** | 我提交一个 Task 后，希望系统把「该执行了」这件事**可靠地**记下来 —— 即使进程当场崩溃，重启后这件事也不会丢 |
| US-02 | **投递器** | 我从 `outbox_event` 里捞出待投递事件，**不重复、不漏发**地投进 RabbitMQ，并把结果如实标记回去 |
| US-03 | **Agent Worker** | 我消费到一条消息后，能幂等地领到对应的 Task、创建对应的 Run，取得执行权（Lease + fencing token），并真正把执行跑起来 |
| US-04 | **重复投递** | 同一条消息被投递两次时，**不会重复创建 Run**，也**不会重复执行** |
| US-05 | **过期 Worker** | 我的 Lease 过期、被别人抢走之后，就**不能再写 Runtime 状态**，也不能继续产生有效副作用 |
| US-06 | **运维** | 我需要用配置项把 RabbitMQ 的地址、队列、租约时长、心跳间隔这些参数调出来，不用改代码 |
| US-07 | **切片 C 的开发者** | 我需要 Worker 的执行入口是**可装配、可注入**的 —— 切片 C 接 Checkpointer 时不必回头改 Worker 的骨架 |

---

## 4. 术语澄清与分层落位

| 术语 | 含义 | 落位 |
|---|---|---|
| **Outbox 事件** | 业务事务内写入的「待投递事实」 | `runtime/outbox/` |
| **消息契约** | 消息的**结构**定义（pydantic 模型 + 类型枚举 + 版本） | `runtime/messaging/contracts.py` |
| **投递器（Publisher）** | 把 Outbox 事件发进 RabbitMQ 的进程组件 | `runtime/messaging/outbox_publisher.py` |
| **消息端口（MQ Port）** | Harness / Runtime 与 RabbitMQ 之间的**窄接口** | `runtime/ports/messaging_port.py` |
| **执行权** | 「当前哪个 Worker 有权写这个 Run 的状态」 | `runtime.worker_lease` + `fencing_token` |
| **fencing token** | 执行权的**单调令牌**（PG 序列） | `runtime.fencing_token_seq` |
| **Worker 租约（Lease）** | Worker 对某个 Task/Run 的**有期限的执行权凭证** | `runtime.worker_lease` |

**边界纪律（CLAUDE.md §3 / §4）**：

- `aio_pika` 的类型**只出现在** `infrastructure/rabbitmq/`（架构守卫规则五的 SDK 归属表）；
  `runtime/` 与 `apps/` **不得**直接 import `aio_pika` —— 一律经 `runtime/ports/` 的窄接口
  （ADR-0029 §影响② ②）；
- **RabbitMQ 不是权限来源**（CLAUDE.md §4 红线 9 的同构纪律）—— 它只是投递通道，
  租户与身份一律由**服务端从 Task 行反查**（切片 A §11.3.1 的同一纪律）；
- 消息里的标识符**不可信** —— 消费端必须以数据库里的行为准（切片 A 的
  `_assert_run_belongs_to_task` 同一口径）。

---

## 5. 模块职责与边界

```text
backend/src/enterprise_agent/
├── infrastructure/rabbitmq/          # 【新建】aio_pika 的唯一归属
│   ├── resource.py                   # RabbitMQResource（ManagedResource，进程级连接）
│   ├── client.py                     # 连接/通道构造 + 发布确认
│   └── health.py                     # 健康探针（复用既有连接，零新连接）
├── runtime/messaging/                # 【新建】消息契约与投递器
│   ├── contracts.py                  # 事件类型枚举 + pydantic 消息模型 + 版本字段
│   └── outbox_publisher.py           # Outbox Publisher（轮询 → 投递 → 标记）
├── runtime/ports/messaging_port.py   # 【新建】MQ 窄接口（发布 / 消费）
├── runtime/worker/                   # 【扩充】执行权编排
│   └── lease_manager.py              # 【新建】租约申请 / 续租 / 释放 / 失联判定
├── apps/agent_worker/                # 【新建】进程入口
│   ├── main.py                       # 进程入口（组合 + 消费循环 + 优雅停机）
│   ├── consumer.py                   # 消费循环（领任务 → 执行 → 回写 → ACK）
│   ├── topology.py                   # 队列 / 交换机 / 死信的声明
│   ├── executor.py                   # 执行入口的窄接口 + Harness 实现
│   ├── options.py                    # Worker 进程参数
│   └── errors.py                     # 装配期异常
├── apps/messaging.py                 # MessagePort 的实现（组合层装配，ADR-0034 D3）
│                                     # 【切片 D 修订】由 apps/agent_worker/ 上移 ——
│                                     #   它已被两个进程共用（见 §14 D17 就地修订）
└── apps/assembly.py                  # 【扩充】装配 Worker 所需组件
```

**不属于本切片的**：`runtime/scheduler/`（切片 D）、`runtime/event/` 的实现（切片 C）、
`runtime/checkpoint/` 的恢复协调（切片 C）。

---

## 6. 核心组件与关系

```text
API 进程
  └─ create_task + outbox.append ──► 同事务提交
                                        │
                             outbox_event (PENDING)
                                        │
                       OutboxPublisher（轮询 + 抢占）
                                        │ publish
                                        ▼
                              RabbitMQ: ea.events (topic)
                                        │ routing_key = task.created
                                        ▼
                            队列 ea.agent.tasks
                                        │ 消费 + ACK
                                        ▼
Agent Worker 进程
  └─ 收到消息 → 按 task_id 取 Task 行（租户由行反查）
       ├─ ensure_run(task_id, attempt)   ← 幂等，重复消息只建一条 Run
       ├─ 申请 Lease → 拿 fencing_token  ← 执行权
       ├─ 状态检查闸门：Run 已在执行/已终态 → 不重复执行，直接 ACK
       ├─ 调 Harness Agent Engine 执行（切片 B 不接 Checkpointer）
       ├─ 回写 Run / Task 状态（带执行权校验）
       └─ ACK 消息
```

---

## 7. 消息契约

### 7.1 形态：pydantic 模型（ADR-0029 D2 裁决）

```python
class OutboxEventType(StrEnum):
    """Outbox 事件类型 —— 收敛 `outbox_event.event_type` 的取值域。"""

    TASK_CREATED = "TASK_CREATED"


class TaskDispatchMessage(BaseModel):
    """「该执行这个 Task 了」的消息体。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    message_version: int = 1          # 版本字段：契约演进留抓手
    event_id: uuid.UUID                # outbox_event.id —— 幂等键
    tenant_id: uuid.UUID               # 消费端**不信任**，只作日志与交叉校验
    task_id: uuid.UUID
    session_id: uuid.UUID
    attempt: int = 1
```

- **事件类型枚举 + 版本字段**是 ADR-0029 §D2 的既定要求；
- `extra="forbid"` —— 契约外的字段**直接拒绝**，不静默吞掉（拼错只有运行期才炸）；
- `payload` 列存 `message.model_dump_json()` 的结果（**契约的序列化**，不是裸 dict）。

### 7.2 幂等键（ADR-0029 §D1 点的缺口）

**问题** —— `outbox_event` 只有主键保证，**无业务幂等约束**：同一业务事实
（如「这个 Task 被创建了」）被写入两次，就会在队列里出现两条消息。

**处置（D5 · 改 Schema）** —— 新增版本化 SQL 脚本 `scripts/sql/V0003__*.sql`
（**版本号顺延** —— `V0002` 已被 Phase 2.0 前置的 Task 幂等键与
Checkpoint 解耦占用，见 ADR-0035 D7 / ADR-0036 D7）：

| 变更 | 内容 |
|---|---|
| `outbox_event.idempotency_key` | `Text`，**可空**（不提供业务幂等键的调用方不受影响） |
| 条件唯一索引 | `UNIQUE (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL` |
| `outbox_event.event_type` | 收敛为 **CHECK 枚举**（对齐 `OutboxEventType` 的取值清单，**顺序即 DDL 顺序** —— 一致性守卫逐字比对） |
| `outbox_event.message_version` | `SmallInteger NOT NULL DEFAULT 1` |

**为什么可空** —— 参照 `runtime.tool_execution` 的既有做法
（`idempotency_key` + `UNIQUE(tenant_id, idempotency_key)`，`V0001:734,747`）；
**可空**让「不提供业务键」与「提供了业务键」两种调用方共存。

**Task 级业务幂等键** —— **已落地，不在本切片的改动范围**。
服务端侧能力由 [ADR-0035](../adr/0035-task-level-idempotency-key.md) 实施：
`TaskManager.create_task` 的 `idempotency_key` **已生效**（作用域
`(tenant_id, idempotency_key)`，命中返回既有 Task，跨会话复用报冲突）。
键的**来源契约**由 [ADR-0038](../adr/0038-task-idempotency-key-source.md) 裁决：
**客户端提供** + `Idempotency-Key` 请求头 + UUID 格式，服务端**不做内容派生**。

> **口径订正（2026-12-06）** —— 本节此前写「`create_task` 的 `idempotency_key`
> 参数位**保持被忽略**」，与代码现状**矛盾**（该参数已被 ADR-0035 实现并生效）。
> 真正的未落地项是**读取点** —— 幂等键从请求头取出并显式传给 `create_task`
> 的那一步，随**Task 创建端点**一同落地（ADR-0038 D6 ~ D7；
> `POST /agent/execute` 是同步执行路径、**不落 Task**，故**不接**）。
> 本切片只让 Task 落库并发出 Outbox 事件，**不引入** Task 创建端点，
> 因此**不触碰**幂等键的既有设计。

---

## 8. Outbox Publisher

### 8.1 抢占语义（D3 · 不改 Schema）

现状 `list_pending` 只是 `SELECT ... WHERE status='PENDING' ORDER BY created_at`，
**没有行锁** —— 多个投递器实例会捞到同一批事件。

**处置** —— 仓储新增一个方法，**不加列**：

```python
async def claim_pending(self, session, *, limit: int) -> list[OutboxEventRecord]:
    """锁定并取出一批待投递事件（FOR UPDATE SKIP LOCKED）。"""
    # SELECT ... WHERE status='PENDING' ORDER BY created_at
    #   FOR UPDATE SKIP LOCKED LIMIT :limit
```

`SKIP LOCKED` 让**多个投递器实例**各取各的，互不阻塞、互不重复。

### 8.2 投递与标记（**在同一个事务内**）

```text
loop:
  async with transaction(session_factory) as session:
      事件们 = await outbox.claim_pending(session, limit=100)
      if not 事件们:
          sleep(poll_interval); continue
      for 事件 in 事件们:
          try:
              await publisher.publish(路由键=事件.routing_key, 载荷=事件.payload)
          except Exception as exc:
              await outbox.mark_failed(session, 事件.id, last_error=摘要(exc))
              continue
          await outbox.mark_published(session, 事件.id, published_at=now())
      # 事务提交 → 锁释放
```

**为什么 publish 在事务内** —— 「已发布」与「已标记」必须**同时**生效，
否则会出现「标记了但没发」（丢消息）。代价是**事务时长 = 投递耗时**，
且「发成功但事务回滚」会**重复投递** —— 这是 Outbox Pattern 的**至少一次**语义，
由**消费端幂等**（§9.4）兜底。

**为什么不在事务外 publish** —— 那需要「已认领」的标记列（`claimed_by` / `claimed_at`），
而**加列要走 Schema 变更**（§7.2 已经要动一次表，能一次做完的事不拖两刀）。
本切片**不引入**认领列。

### 8.3 失败与重试

- `mark_failed` 置 `FAILED` 并 `publish_attempt + 1` —— **本切片不做退避重试调度**
  （那属投递器的职责，但需要一个「下次何时重试」的列，属 Schema 变更；见 §16.2）；
- `FAILED` 事件**不再被 `claim_pending` 捞起**（只捞 `PENDING`）——
  重投需要人工或切片 D 的恢复扫描介入。

---

## 9. Agent Worker 消费与执行

### 9.1 进程骨架

```text
apps/agent_worker/main.py
  ├─ Settings → build_resources(ProcessRole.WORKER) → DatabaseSessionProvider
  ├─ 装配 Runtime 组件（三个 Manager + Coordinator + Lease Manager + MQ 端口）
  ├─ 声明队列（passive=False，幂等声明 durable 队列 + 绑定 + 死信）
  ├─ 消费循环（并发上限 = Worker.max_concurrency）
  └─ SIGTERM → 停止取新消息 → 跑完在途 → 释放租约 → 关连接
```

### 9.2 消息处理流程

```text
收到消息
  ├─ 反序列化 → TaskDispatchMessage（pydantic 校验；不合契约 → NACK/丢弃并记日志）
  ├─ 取 Task 行（按 task_id；租户**由行反查**，不信消息里的 tenant_id）
  ├─ ensure_run(task_id, attempt)   ← 幂等：重复消息只建一条 Run
  ├─ 申请 Lease（拿 fencing_token）
  ├─ 状态闸门：Run 已是 RUNNING / 终态 → **不重复执行**，直接 ACK
  ├─ 推进 Run → RUNNING
  ├─ **校验租约仍然有效**（D13）—— 失权即放弃执行
  ├─ 调 Harness 执行（切片 B 不接 Checkpointer）
  ├─ 回写 Run / Task 终态（带执行权校验，§10.3）
  └─ ACK
```

> **一道校验覆盖两处写入** —— 「租约有效性」在**执行前**校验一次，
> 其效力覆盖该次执行期间的**全部** Runtime 写入：状态回写，以及执行过程中
> Harness 经 Ports 做的 Checkpoint 登记（ADR-0033 D4）。

### 9.3 事务边界

- **领取与状态推进**在各自的事务里（`transaction()` / `read_session()`，ADR-0022 D4）；
- **执行本身不在事务里** —— 一次 Agent 执行是**长耗时**的外部调用，
  绝不能持有数据库事务跨越它（连接池会被打满，长事务还会拖住锁）；
- **状态回写**是短事务。

### 9.4 「不重复执行」的闸门（D4 · 不改 Schema）

「重复消息不重复创建 Run」由 `ensure_run` 保证（切片 A）。但**不重复执行**要另说：

| Run 状态（消费时刻） | 动作 |
|---|---|
| `PENDING` | 正常执行 |
| `RUNNING` / `WAITING_APPROVAL` | **不执行**（另一次投递已经在跑）→ ACK |
| `SUCCEEDED` / `FAILED` / `CANCELLED` / `LOST` | **不执行**（已终态）→ ACK |

闸门即 **Run 状态机**本身 —— 不需要新表新列。
**「推进到 RUNNING」用条件 UPDATE**（`WHERE status='PENDING'`），
受影响行数为 0 就说明**别人抢先了** → 不执行、直接 ACK（与切片 A
`TaskManager.claim_task` 的条件更新同一手法）。

### 9.5 与 Harness 的边界

- Worker 进程**装配** Harness 的 `AgentEngine` 并调用它 —— **组合层的事**（`apps/`）；
- Harness **不知道** RabbitMQ 的存在（ADR-0029 §影响②）——
  Worker 侧的「消息 → 领域对象」转换发生在 **Runtime 侧**，
  不进入 `harness/` 包；
- 切片 B **不接 Checkpointer**（切片 C）—— 执行时按 Phase 1.0 的方式跑，
  不写 `execution_checkpoint_ref`。

---

## 10. Lease / Heartbeat / Fencing

### 10.1 现状与目标

| 项 | 现状 | 本切片 |
|---|---|---|
| `fencing_token` 的**生产者** | 无 | **Lease Manager** 申请租约时用 `next_fencing_token` 分配 |
| 租约续期 / 释放 | 仓储**已按 token 条件校验** | Worker 在执行期间**定期续租** |
| 心跳 | `WorkerRepository.heartbeat` 只更新时间戳，**不判超时** | Worker 周期心跳；**失联判定**在本切片内做（单进程内） |
| 状态写入的执行权校验 | **无** | 状态回写**前**校验租约仍有效（§10.3） |

### 10.2 Lease Manager（新建 `runtime/worker/lease_manager.py`）

```text
acquire(tenant_id, task_id, run_id, ttl)
  → 创建 worker 行（首次）
  → next_fencing_token() → 写 worker_lease（expires_at = now + ttl）
  → 返回 (lease_id, fencing_token)

renew(lease_id, fencing_token, ttl)
  → WorkerLeaseRepository.renew（**已按 token + released_at IS NULL 条件**）→ False 即失权

release(lease_id, fencing_token)
  → WorkerLeaseRepository.release（同上）
```

**失权判定** —— `renew` 返回 `False` 即：**租约已被释放、被抢占、或已过期**
（`expires_at` 已过）。Worker 收到 `False` 必须**立刻停止执行**并**放弃后续写入**。

> **修订（2026-12-07 · ADR-0043 D1）** —— 「**被抢占**」的作用面收窄为
> **同一 Task 的不同 attempt**：申请租约时**只作废别的 Run 上的遗留租约**，
> **同一个 Run 上的租约一律不作废** —— 那是**竞争**，仲裁者是 Run 状态机的
> 条件更新（§9.4「闸门就是 Run 状态机本身」）。原实现无条件作废同 Task/Run 上的
> 既有租约，导致重复投递时**败者毁掉胜者的租约**，双方都不写终态、Task 永久
> 卡在 `RUNNING`。**跨 attempt 的接管语义不变** —— 前任 attempt 的租约仍被作废，
> A8 验收项继续成立。详见文末「修订」段与
> [ADR-0043](../adr/0043-worker-lease-preemption-scope-and-idempotent-registration.md)。

### 10.3 状态写入的执行权校验（D6 · 不改 Schema）

CLAUDE.md §5.9：「**过期 Worker 不得继续写入 Runtime 状态或产生有效的执行副作用**」。

**问题** —— `agent_task` / `agent_run` **没有** `fencing_token` 列；
`transition_task` / `transition_run` 的条件 UPDATE 只按状态与租户，不带执行权。

**处置（不改 Schema）** —— Worker 在**每次状态回写前**先校验租约：

```text
回写 Run 状态前：
  有效 = await lease_manager.is_valid(lease_id, fencing_token)   # 未释放且未过期
  if not 有效: 放弃写入（记日志），不推进状态
  else: transition_run(...)
```

**为什么不给 Task / Run 加 `fencing_token` 列** —— 加列要改两张核心状态表的 DDL
（42 张表已定，改表走版本化 SQL + 一致性守护），而**「租约是否仍有效」已经是一个
等价的判据** —— 租约由 `next_fencing_token` 单调分配、被抢占时换新 token，
旧 Worker 的 `renew` 必然失败。

**为什么这不是 TOCTOU 窗口** —— 校验与写入**不在同一个事务**（§9.3：状态回写是短事务），
确实存在「校验通过 → 租约被抢 → 写入落下」的窗口。**收敛手段**：
① 状态机的条件 UPDATE 保证**状态迁移合法**（被抢占的 Worker 想写 `SUCCEEDED`，
而 Run 已被新 Worker 推进到别的状态，迁移非法 → 状态机拒绝）；
② 真正的「副作用」是 Agent 执行本身 —— 那是**外部调用**，无法用数据库事务兜住，
只能靠**执行权在执行前有效**这一条（CL 明确「执行副作用」由 fencing 语义约束，
而 fencing 的落点在 lease 的 token 校验）。

> **执行权校验点的落位（已裁决 · 2026-12-06）** —— 「Checkpoint 登记的
> fencing 校验」与「Ports 通道是否传递 `fencing_token`」曾是**跨 ADR 的张力**
> （ADR-0033 D1 明确 Ports 签名**不传执行权令牌**，而 CLAUDE.md §5.9 要求
> 「Runtime 提供的 Checkpoint 等受控接口**在必要时校验** `fencing_token`」）。
> **已裁决**（[ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)
> **D4**）：**校验点落在 Runtime 侧编排层** —— Worker 在**登记与状态写入之前**
> 先校验租约有效性；**Ports 签名不变宽**，`CheckpointCoordinator` 不感知执行权
> （与它「租户由数据反查」同源）。
> **切片 C 的复核触发条件**（非开放问题）：接 Checkpointer 后，登记语义从
> 「登记一条引用」变成「登记一条**与 Checkpointer 实际状态对照**的引用」，
> 届时复核该对照是否要求 Ports 携带 Checkpointer 侧标识；
> **若结论为「不需要」，即为终局**。

### 10.4 心跳与失联

- Worker 每 `EA_WORKER_HEARTBEAT_INTERVAL_SECONDS` 更新 `worker.last_heartbeat_at`；
- **失联判定**：`now - last_heartbeat_at > EA_WORKER_LOST_AFTER_SECONDS` → 判定 `LOST`；
- **本切片只做「本进程内」的判定** —— 批量回收失联 Worker 的扫描属**切片 D**
  （Scheduler + Maintenance Worker）。

---

## 11. RabbitMQ 接入契约与拓扑

### 11.1 拓扑（D2 · ADR-0029 §D4 留给本切片）

| 项 | 取值 | 理由 |
|---|---|---|
| 交换机 | `ea.events`（**topic**，durable） | 事件按 `aggregate_type.event_type` 路由，后续加事件类型不改拓扑 |
| 路由键 | `task.created` | 与 `outbox_event.routing_key` 列一致 |
| 队列 | `ea.agent.tasks`（durable） | Agent Worker 的消费队列 |
| 死信交换机 / 队列 | `ea.events.dlx` / `ea.agent.tasks.dlq` | 消费端 NACK(requeue=False) 的去处 |
| 消息持久化 | `delivery_mode=2` | 队列与交换机均 durable —— 消息不因 Broker 重启丢失 |
| 发布确认 | **开启 publisher confirm** | 「发出去」必须是**确认过**的，否则 Outbox 的「已发布」标记不可信 |

**声明方式** —— Worker 进程启动时**声明**（`durable` + 幂等声明，重复声明不报错）；
投递器**只 publish**，不声明（少一处拓扑所有权）。

### 11.2 基础设施适配器（`infrastructure/rabbitmq/`）

按 `infrastructure/future_contracts.py` 已定的契约落地：

- **进程级连接**（`connection_scope="process"`）—— `RabbitMQResource` 实现
  `ManagedResource`，与 `RedisResource` 同一形状；
- **Channel 不共享**（`channel_scope="scope"`）—— 使用方在自己的作用域里开 Channel、
  退出即关（避免多协程共享 Channel 的并发问题）；
- **释放顺序** `("channel", "connection")`；
- **订阅型是惰性连接原则的例外** —— 消费端**必须**在启动期建立连接与通道
  （否则「连不上」会推迟到第一条消息才暴露）；
- **`aio_pika` 类型不外泄** —— 该包的类型不出现在 `runtime/` 与 `apps/`；
  `runtime/ports/messaging_port.py` 用**自己的 DTO** 表达「发布一条消息 / 消费一条消息」。

### 11.3 依赖引入的前置条件（ADR-0029 §影响②）

引入 `aio-pika` 必须同步三处，否则架构守卫会拦：

1. **SDK 归属表** —— `aio_pika` 条目从「预留（已落地=False）」转为「已落地受限条目」；
2. **规则五覆盖组合层** —— `apps/` 下**不得**出现 `import aio_pika`
   （Worker 消费代码必须经 `runtime/ports/` 拿能力）；
3. **生产依赖清单断言 + 配置项数量断言** —— `tests/unit/test_future_resource_contracts.py`
   的两项断言须同步更新（配置项现为 **44** 项）。

---

## 12. 配置项清单（D6 · ADR-0029 §D4 留给本切片）

新增 `EA_*` 配置项（现 44 项 → 本切片新增 **13** 项 = 57 项）：

> **落点拆分（2026-12-06 · 第 1 轮）** —— **T02 落地 8 项** `EA_RABBITMQ_*`
> （适配器自身需要的连接与拓扑参数，配置项总数 **44 → 52**）；
> **T08 落地 5 项** `EA_WORKER_*`（Worker 池与租约参数，**52 → 57**）。
> 两票合起来与本节的 13 项清单一致。

| 变量 | 默认 | 说明 |
|---|---|---|
| `EA_RABBITMQ_URL` | 无 | 完整连接串（`amqp://user:pass@host:port/vhost`）；**未配置时 Worker 不启动** |
| `EA_RABBITMQ_EXCHANGE` | `ea.events` | 交换机名 |
| `EA_RABBITMQ_QUEUE` | `ea.agent.tasks` | 消费队列名 |
| `EA_RABBITMQ_DEAD_LETTER_EXCHANGE` | `ea.events.dlx` | 死信交换机 |
| `EA_RABBITMQ_DEAD_LETTER_QUEUE` | `ea.agent.tasks.dlq` | 死信队列 |
| `EA_RABBITMQ_PREFETCH` | `1` | 每消费者预取数 —— 公平分发 |
| `EA_RABBITMQ_PUBLISH_TIMEOUT_SECONDS` | `10` | 单次发布超时 |
| `EA_RABBITMQ_HEARTBEAT_SECONDS` | `30` | AMQP 心跳间隔 |
| `EA_WORKER_POOL_TYPE` | `agent` | Worker 池类型（`agent` / `tool` / `rag` / `maintenance`） |
| `EA_WORKER_INSTANCE_ID` | 无 | 进程实例标识（**不配置则用 hostname + pid 派生**） |
| `EA_WORKER_MAX_CONCURRENCY` | `4` | 单进程并发上限 |
| `EA_WORKER_LEASE_TTL_SECONDS` | `60` | 租约时长 |
| `EA_WORKER_HEARTBEAT_INTERVAL_SECONDS` | `15` | 心跳间隔（须 < 租约时长的一半） |

**约束**：

- **口令**用 `SecretStr` 承载，`redacted()` 视图脱敏（CLAUDE.md §4 红线 11）；
- `EA_RABBITMQ_URL` **未配置时 Worker 进程拒绝启动**（生产化必须显式配置；
  与 `EA_DATABASE_URL` 的 production 护栏同一口径）；
- `EA_WORKER_HEARTBEAT_INTERVAL_SECONDS` **必须小于**
  `EA_WORKER_LEASE_TTL_SECONDS / 2` —— 否则租约会在两次心跳之间过期。

---

## 13. 装配与进程入口

- `apps/assembly.py` **扩充**：新增 `assemble_worker_components(session_factory, mq_port)`
  → 产出 `WorkerComponents`（三个 Manager + Coordinator + **Lease Manager** + MQ 端口
  + **Outbox Publisher**）；
- `apps/agent_worker/main.py` **进程入口**（与 `apps/api/main.py` 同一形状）；
- **Worker 角色的资源集合不含 Redis**（现状如此，保持 —— Redis 的用武之地是切片 C 的
  Event Pub/Sub）；
  > **⚠ 已于切片 C 修订（2026-12-07）** —— Worker 切片 C 起**引入 `RedisResource`**。
  > 见本文件 §13 的 D9 就地指针与
  > [ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md) D7 / D8。
- **`RabbitMQResource` 进入 Worker 角色的资源集合**（裁决 **D15**）——
  投递器与消费循环都要 MQ。

> **投递器跑在哪个进程** —— 裁决 **D15**：由 **Agent Worker 进程**内嵌持有
> （与消费循环**并行**，独立协程 + 独立 Channel 作用域）。
> 理由：Worker **必须**有 MQ（`EA_RABBITMQ_URL` 未配置即拒绝启动），
> 「Worker 起来了就在投递」是**结构性保证**；若放 API 进程，MQ 对 API 是
> **可选依赖**，忘配 MQ 会让事件**静默堆积**在表里。

---

## 14. 实施决策清单

> 编号 `D<n>` **只在本规格内有效**（ADR-0031 D3 的编号隔离规则）。

| # | 决策 | 依据 |
|---|---|---|
| **D1** | 消息契约用 **pydantic 模型**（事件类型枚举 + `message_version` + `extra="forbid"`），序列化进 `payload` | ADR-0029 §D2 |
| **D2** | 拓扑：**topic 交换机 `ea.events`** + 路由键 `task.created` + 队列 `ea.agent.tasks` + 死信 `ea.agent.tasks.dlq`；消息持久化 + **开启 publisher confirm** | ADR-0029 §D4 留给本切片 |
| **D3** | Outbox 抢占用 `FOR UPDATE SKIP LOCKED`（**不加认领列**），**publish 与标记同事务** → 至少一次投递，消费端幂等兜底 | §8 |
| **D4** | 「不重复执行」的闸门 = **Run 状态机**（`PENDING` 才执行；条件 UPDATE 抢 `RUNNING`），**不新增表列** | §9.4 |
| **D5** | **改 Schema（`V0003`）**：`outbox_event` 增 `idempotency_key`（可空）+ 条件唯一索引、`event_type` 收敛为 CHECK 枚举、增 `message_version` | ADR-0029 §D1 点的缺口 |
| **D6** | **执行权校验不改 Task / Run 表** —— 状态回写前校验租约有效性；`fencing_token` 的生产者是 **Lease Manager** | CLAUDE.md §5.9；§10.3 |
| **D7** | 新增 **13 项** `EA_*` 配置项（44 → 57）；`EA_RABBITMQ_URL` 未配置时 **Worker 拒绝启动**；心跳间隔 **必须 < 租约时长 / 2** | ADR-0029 §D4；§12 |
| **D8** | **`aio-pika` 引入**并同步三处守卫（SDK 归属表 / 规则五覆盖 `apps/` / 依赖与配置项数量断言） | ADR-0029 §影响② |
| **D9** | **Redis 不进 Worker 资源集合**；`EventPort` 协议本切片**不动**（实现属切片 C） | 现状 + 切片 C 边界 |

> **⚠ D9 已于切片 C 被修订（2026-12-07）** —— 「Redis 不进 Worker 资源集合」
> **失效**：切片 C 落地时 Worker **引入 `RedisResource`**（按 Task 一个
> Pub/Sub channel 做事件通知），`EventPort` 的实现亦在该切片落地。
> 裁决见 [ADR-0042](../adr/0042-phase-2-slice-c-streaming-and-observability.md)
> **D7 / D8**，实施契约见
> [`phase-2.0c-streaming-and-observability.md`](./phase-2.0c-streaming-and-observability.md)
> §14.3。**D9 当时的理由原文是「Redis 的用武之地是切片 C 的 Event Pub/Sub」**
> —— 即它是**为本切片预留的临时排除**，不是终局结论。
> 本行保留原文作为决策过程记录（ADR-0031 的修订留痕纪律）。
| **D10** | **不改 Task 级业务幂等键的既有设计** —— 服务端侧已由 ADR-0035 实施、来源契约已由 ADR-0038 裁决；本切片**不引入** Task 创建端点，故**不触碰**读取点 | 规格 §7.2 |
| **D11** | **Worker 角色不含 Scheduler / Maintenance Worker**；失联 Worker 的**批量回收**属切片 D，本切片只做进程内判定 | 切片划分 |
| **D12** | **Checkpointer 不接入**；Worker 执行不写 `execution_checkpoint_ref` | 切片 C 边界 |
| **D13** | **执行权校验点落在 Runtime 侧编排层** —— Worker 在**登记与状态写入之前**校验租约有效性；**Ports 签名不变宽**，`CheckpointCoordinator` 不感知执行权 | ADR-0033 D4；CLAUDE.md §5.9 |
| **D14** | **生产者侧新开一票 `EA-2B0-T11`** —— `create_task` **同事务**登记 Outbox 事件（闭合 Outbox Pattern 的前半段）；生产者与消费者**分票** | §6 / §18；2026-12-06 裁决 J1 |
| **D15** | **投递器由 Agent Worker 进程内嵌持有** —— 与消费循环**并行**（独立协程 + 独立 Channel 作用域）；**不进 API 进程**（MQ 对 API 是可选依赖，忘配 MQ 会静默堆积）、**不新增独立投递进程**（超出既有进程清单） | 2026-12-06 裁决 J2；§13 |
| **D15（就地修订 · 2026-12-08）** | **投递器可多实例** —— Maintenance Worker 进程**亦内嵌**一个投递器。**理由是恢复能力的自指问题**：投递器只住在 Agent Worker 里 ⇒ **Agent Worker 全挂时，恢复请求事件永远投不出去** —— 恢复能力在它最需要的场景里自己停摆。**其余表述不变** | [ADR-0044](../adr/0044-fault-recovery-contract.md) D18；[ADR-0045](../adr/0045-outbox-delivery-reliability.md) |
| **D16** | **事件 ID 预分配 + 幂等命中不发事件** —— `new_uuid7()` 预分配并**同时**用作契约的 `event_id` 与 `outbox_event.id`；幂等重放**直接返回既有 Task、不发第二条事件**；事件另设 `idempotency_key`（租户内唯一）由部分唯一索引兜底 | 2026-12-06 裁决 J3；§7.1 / §7.2 |
| **D17** | **`MessagePort` 的实现落在**组合层**（`apps/agent_worker/messaging.py`）—— 既不落基础设施层（那是**反向依赖**，规则②），也不落 Runtime 层（Runtime 不该知道具体 Broker） | ADR-0034 D3；2026-12-06 第 4 轮实施裁决 |
| **D17（就地修订 · 2026-12-08）** | **实现的**位置仍在组合层**，但**上移到组合层根**（`apps/messaging.py`）—— 切片 D 起它被 **Agent Worker 与 Maintenance Worker 两个进程共用** ⇒ 留在 `apps/agent_worker/` 下会让另一个进程变成「借用别人的私有模块」，且**确认 / 拒绝语义一旦分叉成两份**，缺陷就只在一半进程里出现。**「落在组合层」这一裁决本身不变** | [ADR-0044](../adr/0044-fault-recovery-contract.md) D18；切片 D 规格 §16.1 偏离 #8 |
| **D18** | **鲁棒通道必须显式 `initialize()`** —— `aio_pika` 的 `RobustChannel` 在**连接已建立之后**创建时，「已恢复」标记不会被置位；不显式初始化，第一次 `await` 会**永久挂死** | 2026-12-06 第 4 轮实施裁决（实测挂死） |

---

## 15. 测试策略与验收标准

### 15.1 测试分层

| 层 | 范围 | 依赖 |
|---|---|---|
| 单元 | 消息契约的序列化/校验、路由键与队列名装配、Lease Manager 的状态判定、装配签名 | 无 |
| 集成（database） | Outbox 抢占（`SKIP LOCKED` 的并发抢占）、发布与标记同事务、幂等键唯一约束、Run 幂等与执行闸门、租约续期与失权 | PostgreSQL（`compose.test.yaml` 的 `postgres-test`） |
| 集成（**真并发**） | 两个投递器实例**各取各的**事件；同一消息重复消费只建一条 Run、只执行一次 | PostgreSQL + RabbitMQ（**新增 `rabbitmq-test` 实例**） |
| 契约 | MQ 窄接口的 DTO 往返；消息在 RabbitMQ 上的实际投递与消费 | RabbitMQ |

### 15.2 验收标准

| # | 验收项 | 测试 |
|---|---|---|
| A1 | 消息契约：缺字段 / 多字段 / 版本不匹配 → **明确失败**，不静默吞掉 | 单元 |
| A2 | `outbox_event.event_type` 的取值域 == 枚举取值清单（**逐字、含顺序**） | 单元 + 一致性守卫 |
| A3 | 投递器把 `PENDING` 事件投出去并标记 `PUBLISHED`；投递失败标记 `FAILED` 且 `publish_attempt + 1` | 集成（RabbitMQ） |
| A4 | 两个投递器实例**并发**抢同一批事件 → **各取各的，无重复投递** | 集成（真并发） |
| A5 | 同一业务幂等键重复 `append` → **冲突**（不产生第二条事件） | 集成（database） |
| A6 | 同一消息**重复消费** → 只创建**一条** Run，且只**执行一次** | 集成（真并发） |
| A7 | 租约：申请 → 续租 → 释放；`renew` 在 token 不符 / 已释放 / 已过期时返回 `False` | 集成（database） |
| A8 | **失权后不得写入状态** —— 租约被抢占后，旧 Worker 的状态回写被拒绝 | 集成（database） |
| A9 | Worker **不接 Checkpointer**、不写 `execution_checkpoint_ref` | 单元（源码级断言） |
| A10 | `apps/` 下**零** `import aio_pika` | 架构守卫（规则五覆盖组合层） |
| A11 | `EA_RABBITMQ_URL` 未配置 → **Worker 拒绝启动**；心跳间隔 ≥ 租约时长 / 2 → **启动即失败** | 单元 |
| A12 | 本切片**不改** `agent_task` / `agent_run` 的 DDL（只有 `V0003` 改 `outbox_event`） | 单元（Schema 变更面断言） |

### 15.3 改动 → 必跑测试集

| 改动 | 必跑 |
|---|---|
| `infrastructure/rabbitmq/` | `tests/unit/test_architecture_imports.py`、`tests/unit/test_future_resource_contracts.py`、`tests/integration/rabbitmq/` |
| `runtime/messaging/` | `tests/unit/test_messaging_contracts.py`、`tests/unit/test_outbox_publisher.py`、`tests/integration/database/test_outbox_publisher.py` |
| `runtime/ports/messaging_port.py` | `tests/unit/test_messaging_port.py`、`tests/unit/test_architecture_imports.py` |
| `infrastructure/redaction.py` | `tests/unit/test_config_redaction.py` |
| `runtime/worker/lease_manager.py` | `tests/integration/database/test_worker_lease.py` |
| `runtime/task/manager.py`（生产者侧 · T11） | `tests/unit/test_task_outbox_producer.py`、`tests/integration/database/test_runtime_managers.py`、`tests/unit/test_task_idempotency.py` |
| `apps/agent_worker/` | `tests/integration/rabbitmq/test_agent_worker.py` |
| `V0003` SQL | `tests/unit/test_orm_models.py`（ORM ↔ DDL 一致性守卫） |
| 配置项 | `tests/unit/test_settings_*.py`、`tests/unit/test_future_resource_contracts.py` |

---

## 16. 明确不在本阶段范围内的内容

### 16.1 已裁决归属别处

| 排除项 | 归属 |
|---|---|
| Event Manager 实现、`AgentEvent.seq` 分配改造、SSE Gateway | 切片 C |
| Checkpointer 接入、恢复协调、Checkpoint 登记的 fencing 校验 | 切片 C |
| Scheduler、Maintenance Worker、**失联 Worker 的批量回收**、投递失败退避重试 | 切片 D |
| **Task 级业务幂等键**的**读取点**（从 `Idempotency-Key` 请求头取出并传给 `create_task`） | 随 **Task 创建端点**落地 —— ADR-0038 D6 ~ D7 |
| 前端（`frontend/` 目录） | Phase 1.3 / 切片 C |
| 投递器的**退避重试**与 `FAILED` 事件重投 | ~~切片 D（需要「下次重试时间」列 → Schema 变更）~~ —— **已落地（2026-12-08）**：切片 D 以 `RETRYING` 状态 + `next_attempt_at` 列实现退避重试；「`FAILED` 事件重投」**被取代**（不再是独立机制）：可重试的失败落 `RETRYING`，由到期重投驱动；只有超限才停在 `FAILED`。**`FAILED` 的语义因此收窄**为「投递失败**且已达上限、放弃**」 | [ADR-0045](../adr/0045-outbox-delivery-reliability.md) D1 / D7 |

### 16.2 依据同层排除（不提前实现）

| 不做的事 | 理由 |
|---|---|
| 不给 `agent_task` / `agent_run` 加 `fencing_token` 列 | §10.3 D6 —— 租约有效性是等价判据 |
| 不加 `outbox_event.claimed_by` / `claimed_at` 认领列 | §8.2 D3 —— `SKIP LOCKED` 足够 |
| 不实现消息注册表 / 消息路由的抽象基类 | 只有一种消息（`TASK_CREATED`），不做「为将来准备」的设计 |
| 不扩 Ports 签名去传 `fencing_token` | **已裁决（ADR-0033 D4）** —— 校验点落在 Runtime 侧编排层（Worker 登记与写入前校验租约有效性）；切片 C 只做一次**复核**（§10.3） |
| 不把 `aio_pika` 的类型放进 `runtime/ports/` 的 DTO | 跨层契约不承载基础设施类型（CLAUDE.md §3） |

---

## 17. 交付物清单

> **回填（2026-12-07 · 第 6 轮 · T10）** —— 13 项**全部落地**；
> 路径以**仓库实际**为准（脚本名、V0003 文件名取实际值）。

| # | 交付物 | 状态 | 实际落点 / 票据 |
|---|---|---|---|
| 1 | `docs/development/phase-2.0b-runtime-message-and-execution.md` | ✅ | 本规格 |
| 2 | `docs/development/phase-2.0b-runtime-message-and-execution-tickets.md` | ✅ | 票据拆分（11 票） |
| 3 | `docs/adr/0034-runtime-messaging-contract-and-queue-topology.md` | ✅ | 架构裁决（**第 2 轮写入**，第 6 轮补落地指针） |
| 4 | `backend/src/enterprise_agent/infrastructure/rabbitmq/` | ✅ | 适配器（`client` / `health` / `resource`）· T02 / T07 |
| 5 | `backend/src/enterprise_agent/runtime/messaging/` | ✅ | `contracts.py` / `outbox_publisher.py` · T01 / T05 |
| 6 | `backend/src/enterprise_agent/runtime/ports/messaging_port.py` | ✅ | MQ 窄接口 · T03 |
| 7 | `backend/src/enterprise_agent/runtime/worker/lease_manager.py` | ✅ | 执行权编排 · T06 |
| 8 | `backend/apps/agent_worker/` | ✅ | `main` / `consumer` / `messaging` / `topology` / `executor` / `options` / `errors` · T07 / T08 |
| 9 | `scripts/sql/V0003__outbox_event_idempotency_and_contract.sql` | ✅ | `outbox_event` 的幂等键 / 枚举 / 版本列 · T04 |
| 10 | `deploy/compose/compose.test.yaml` | ✅ | `rabbitmq-test` 实例（第 4 轮随 T07 提前落地）· T07 / T09 |
| 11 | `backend/apps/assembly.py` | ✅ | Worker 组件装配 · T07 / T08 |
| 12 | `backend/.env.example` + `infrastructure/config/settings.py` | ✅ | **13 项**配置项（`EA_RABBITMQ_*` 8 + `EA_WORKER_*` 5）· T02 / T08 |
| 13 | `backend/src/enterprise_agent/runtime/task/manager.py` + `runtime/outbox/repository.py` | ✅ | **生产者侧**：`create_task` 同事务登记 Outbox 事件 · T11（裁决 D14） |

**目标达成对照**（§1.2 的 G1 ~ G5）：

| 目标 | 落点 | 验收用例 |
|---|---|---|
| **G1** 消息有契约 | `runtime/messaging/contracts.py`（枚举 + 版本 + `extra="forbid"`） | `tests/unit/test_messaging_contracts.py` |
| **G2** Outbox 能投递 | `runtime/messaging/outbox_publisher.py`（`SKIP LOCKED` 抢占 + 同事务标记） | `tests/unit/test_outbox_publisher.py` · `tests/integration/database/test_outbox_publisher.py` |
| **G3** Worker 能执行 | `apps/agent_worker/`（消费 → 领 Task → 建 Run → 取执行权 → 执行 → 回写 → ACK） | `tests/integration/rabbitmq/test_agent_worker.py` · `tests/unit/test_agent_worker_contract.py` |
| **G4** 执行权有落点 | `runtime/worker/lease_manager.py`（Lease / Heartbeat / Fencing） | `tests/unit/test_lease_manager.py` · `tests/integration/database/test_worker_lease.py` |
| **G5** 重复投递收敛 | 消费端幂等（`ensure_run` + Run 状态机闸门） | `tests/integration/rabbitmq/test_agent_worker.py`（重复消费只建一条 Run、只执行一次） |

---

## 18. Further Notes

- **本规格的取舍来源** —— 2026-12-06 `/grill-me` 的一轮取舍：
  ①「切片 B 规格」列为下一步；②「outbox 业务幂等约束」**并入本切片**，
  不单独立项（真实消费场景在切片 B 才存在）；③「Task 级业务幂等键」**继续挂账**
  —— ⚠️ **该取舍已被后续裁决取代**（2026-12-06）：服务端侧由 ADR-0035 实施、
  来源契约由 ADR-0038 裁决，**不再挂账**。
- **与切片 A 的衔接** —— 切片 A 留下的三个「留好」位在本文档落地：
  `TaskManager.create_task` 的 `message_contract` 参数位（§7 填充消息契约）、
  `outbox_event` 的业务幂等约束位（§7.2）、`RuntimeExecutionContext` 的
  `task_id` / `run_id` / `attempt` / `fencing_token` 四个字段（§9.2 / §10.2 首次有生产者）。
  ⚠️ **第一个留好位曾**无票覆盖**（第 2 轮实施后暴露）—— 已由
  **D14** 裁决为**新开一票 `EA-2B0-T11`**（生产者侧）；该票已于
  **第 3 轮实施完毕**（`create_task` 同事务登记 Outbox 事件）。
- **裁决与实施状态（2026-12-07 终态）** —— 本规格的 D1 ~ D13 **已逐条裁决采纳**，
  架构裁决落在 [ADR-0034](../adr/0034-runtime-messaging-contract-and-queue-topology.md)
  （Accepted）与 [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)
  **D4**（执行权校验点的落位）。**票据 `EA-2B0-T01 ~ T11` 全部实施完毕** ——
  第 1 轮（T01 / T02 / T04 / T06）、第 2 轮（T03 / T05）、
  第 3 轮（**T11** · 生产者侧）、第 4 轮（**T07** · 消费与执行）、
  第 5 轮（T08 / T09 · 配置与测试栈）、第 6 轮（**T10** · 文档回填）；
  实施记录见同目录票据文档「一·五 · 第 1 轮实施记录」及其后续五节。
  **D14 ~ D16** 为第 2 轮后追加的裁决，已随 **T11** 落地；
  **D17 / D18** 为第 4 轮的追加裁决，已随 **T07** 落地。
  **余票：无** —— 切片 B **收官**。
- **一项随切片 B 收官而暴露的**跨文档缺口**（2026-12-07 第 6 轮回填时发现）——
  ADR-0019 §2.2 R3「助手消息必须有 `task_id`」经 ADR-0039 D3 推迟到
  「切片 B 起生效」，而切片 B **不引入** Task 创建端点（§7.2 / §14 D10），
  `create_task` 所需的 `config_snapshot_id` 的创建路径又属 Phase 6 配置中心
  —— 该义务**尚未生效**，实际生效时点随 **Task 创建端点**落地而定；
  而 ADR-0038 D6 把该端点划归切片 B，其**前提已失效**（**待项目负责人裁决**）。
  记录见
  [`phase-2.0b-runtime-message-and-execution-tickets.md`](./phase-2.0b-runtime-message-and-execution-tickets.md)
  「一·五·七 · 第 6 轮实施记录」与
  [ADR-0038](../adr/0038-task-idempotency-key-source.md) 的「修订」段。
  **✅ 已裁决（2026-12-07）** —— 该缺口由
  [ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md)
  D1 ~ D6 一次性收口：Task 创建端点归入 **Phase 2 新增的「E 接入层与配置发布」切片**；
  默认配置快照由**种子路径**与租户同批发布；R3 的**适用范围收窄**为「只约束经 Task
  执行的助手消息」、**生效时点 = 切片 E**；ADR-0038 D6 ~ D7 的契约本身不变。
- **实施时需要重点看的三处** —— D3（publish 与标记同事务的取舍）、
  D6（状态写入的执行权校验不靠 Schema）、D13（登记前同样校验租约有效性）。

---

## 19. 修订

### 19.1 租约抢占作用域收窄 + Worker 行登记幂等（2026-12-07 · ADR-0043）

**来源** —— 切片 C 收官后推送，CI ③ 依赖阶段在切片 B 的验收用例
`tests/integration/rabbitmq/test_agent_worker.py::test_重复投递只建一条Run且只执行一次`
上红灯 —— 该用例在「等待终态」处超时（Task 永远停在 `RUNNING`）。

**根因** —— 两处独立的并发缺陷，都在 Worker 租约这一层：

| # | 缺陷 | 后果 | 修复 |
|---|---|---|---|
| 1 | `acquire()` 在申请阶段**无条件作废**同 Task/Run 上的既有租约 | 重复投递时**败者毁掉胜者的租约** → 胜者「执行前租约已失效」放弃回写，**双方都不写终态** | 抢占只作用于**别的 Run** 上的遗留租约；同 Run 的竞争由 **Run 状态机**仲裁（§9.4） |
| 2 | `ensure_worker()` 是「先查 → 未命中就建」且**无 SAVEPOINT** | 并发登记撞 `worker_instance_id_key` → 裸 `IntegrityError` 逃出 → 消息被 reject 进死信 → **Task 丢失** | 改为「先查 → **SAVEPOINT 内**插入 → 撞约束**读回既有行**」，与 `RunManager.ensure_run`（ADR-0033 D3）同构 |

**实施落点** ——

- `runtime/worker/lease_manager.py` —— 抢占作用域收窄 + `ensure_worker` 幂等登记；
- `runtime/worker/repository.py` —— 新增 `list_preemptable_by_task`；
- `LeaseGrant` 新增 `run_id` 字段（租约凭证要能回答「我占的是哪个 Run」）。

**不改 Schema** —— `worker_lease` 与 `worker` 两张表的 DDL 一字未动。

**验证 —— 变异检验是这次的关键** —— 重复投递的并发窗口本身是**概率性**的
（本地约 1/8 复现），「串行跑绿」**不能**证明修复成立。因此：

- 两条回归用例各做一次**变异检验**：把修复回退到缺陷形态后，用例**必须变红**；
  恢复后必须变绿。已实测通过 —— 缺陷一形态下
  `test_同一Run上后到者申请租约不作废先到者` 红（先到者的租约被作废），
  缺陷二形态下 `test_并发登记worker行只建一行` 红（一方拿不到 Worker 行）。
- 真并发用例用**两个独立会话**（`concurrent_sessions` 夹具）且**先后提交** ——
  未提交的租约对另一个事务不可见（READ COMMITTED），那种并发窗口**复现不出**缺陷一。

**架构裁决** —— [ADR-0043](../adr/0043-worker-lease-preemption-scope-and-idempotent-registration.md)
（Accepted）：D1 抢占作用域、D2 执行权仲裁者唯一是 Run 状态机、D3 登记幂等口径、
D4 幂等键是 `instance_id` 而非进程实例。

**规格 §10.3 的收敛机制本身不变** —— 状态迁移非法 → 状态机拒绝，仍是
「旧 Worker 写入被拒」的最终保障；本次修的是**竞争场景下胜者的执行权凭证
被误毁**这一更前置的问题。



---

## 18. 修订（就地修订 · Phase 2.0d 切片 D）

> **纪律** —— 切片 D 落地后，本规格有三处**实施期裁决**需要回写；
> 按 [ADR-0031](../adr/0031-adr-granularity-ladder-and-retrofit.md) D3，
> **加指针、不静默覆盖**（规则写在被修订处，原始裁决保留）。

| # | 被修订处 | 修订内容 | 依据 |
|---|---|---|---|
| 1 | §14 D15 | **投递器可多实例** —— Maintenance Worker 亦内嵌一个投递器（自指问题：恢复能力不能只活在 Agent Worker 里） | ADR-0044 D18 |
| 2 | §16.1 排除项表（末行） | 「`FAILED` 事件重投」**被取代**；`FAILED` 语义**收窄**为「失败**且已达上限**」 | ADR-0045 D1 / D7 |
| 3 | §16.1 排除项表（Scheduler / Maintenance Worker / 失联 Worker 批量回收 / 投递失败退避重试一行） | **已落地** —— 切片 D 以 Scheduler + Maintenance Worker 两个进程落地（`EA-2D0-T08` / `T09`） | ADR-0044 D4 / D19 |
| 4 | §7.1 目录树（`apps/agent_worker/messaging.py` 一行） + §14 D17 | **消息适配器上移到组合层根**（`apps/messaging.py`）—— 它已被两个进程共用；「落在组合层」这一裁决**不变**，变的只是**组合层内的位置** | ADR-0044 D18；切片 D 规格 §16.1 偏离 #8 |
