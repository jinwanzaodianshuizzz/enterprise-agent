# Phase 2.0b · Ticket 拆分索引与票面

> 本页是 **Phase 2.0b（切片 B · 消息与执行）** 的票据拆分结果。
>
> - **唯一需求依据** 是
>   [`phase-2.0b-runtime-message-and-execution.md`](./phase-2.0b-runtime-message-and-execution.md)（下称「规格」）。
>   **不引入规格未定义的功能**；规格未覆盖处的分叉点已在 §十四逐条裁决并落到对应票。
> - 内部编号 `EA-2B0-Txx` 用于代码注释与提交信息追溯。
> - **本阶段不新增 GitHub Issue**（沿用第二代承载方式，见 `docs/development/README.md` §三）。
> - 决策留痕：[ADR-0034](../adr/0034-runtime-messaging-contract-and-queue-topology.md)，
>   由 **T10** 落地，**不静默覆盖**既有 ADR。

---

## 一、票一览

| 内部编号 | 标题 | 阻塞于（Blocked by） | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-2B0-T01` | 消息契约模型与事件类型枚举 | 无（可立即开始） | Runtime | ✅ 已实施 |
| `EA-2B0-T02` | RabbitMQ 基础设施适配器 + `aio-pika` 引入 | 无（可立即开始） | Infrastructure | ✅ 已实施 |
| `EA-2B0-T03` | MQ 窄接口（Ports） | T01、T02 | Runtime | ✅ 已实施 |
| `EA-2B0-T04` | `V0003` Schema 变更（`outbox_event`） | 无（可立即开始） | 数据库 | ✅ 已实施 |
| `EA-2B0-T05` | Outbox 抢占与 Publisher | T02、T03、T04 | Runtime | ✅ 已实施 |
| `EA-2B0-T06` | Lease Manager（执行权编排） | 无（可立即开始） | Runtime | ✅ 已实施 |
| `EA-2B0-T07` | Agent Worker 消费循环与进程入口 | T03、T05、T06、T11 | 组合层 / Runtime | ✅ 已实施 |
| `EA-2B0-T08` | 配置项与 Worker 装配 | T02、T06 | Infrastructure / 组合层 | ✅ 已实施 |
| `EA-2B0-T09` | 测试栈 `rabbitmq-test` 实例与集成测试 | T02 | 测试 | ✅ 已实施 |
| `EA-2B0-T10` | 文档回填（ADR-0034 / 台账 / `CLAUDE.md` / 规格） | T01 ~ T09、T11 全部 | 文档 | ✅ 已实施（第 6 轮 · 2026-12-07） |
| `EA-2B0-T11` | **生产者侧**：`create_task` 发出 Outbox 事件 | T01、T04 | Runtime | ✅ 已实施 |

> **不单独占票的两项**（规格已明确，避免票据冗余）：
> - `runtime/messaging/contracts.py` 的**消息契约**随 **T01** 落地 —— 它是投递器与消费端
>   共用的唯一形状来源，拆票只会制造「两个地方各定义一次」的机会；
> - **投递失败的退避重试**与 **`FAILED` 事件重投**属切片 D（需要「下次重试时间」列），
>   本切片**不做**（规格 §16.1）。

---

## 二、阻塞图与推荐实施顺序

```text
        T01（消息契约）        T02（MQ 适配器）      T04（V0003 Schema）
              │                       │                       │
              └──────┬────────────────┴───────────┬───────────┘
                     ▼                            ▼
                T03（MQ 窄接口）              T05（Outbox Publisher）
                     │                            │
        T06（Lease Manager）                     │
                     └──────────┬─────────────────┘
                                ▼
                T11（生产者侧：create_task 发事件）
                                │
                                ▼
                     T07（Agent Worker + 内嵌投递器）
                                │
                     T08（配置与装配）
                                │
                     T09（测试栈与集成测试）
                                │
                     T10（文档回填）
```

| 轮次 | 票 | 说明 |
|---|---|---|
| 1 | T01、T02、T04、T06 | 四票**互不依赖**，可并行 |
| 2 | T03、T05 | T03 定接口形状，T05 依赖它 |
| 3 | **T11** | 生产者侧（**2026-12-06 第 2 轮后新增**）—— ✅ 已实施 |
| 4 | T07 | 消费循环 + 内嵌投递器，依赖 T03 / T05 / T06 / **T11** —— ✅ 已实施 |
| 5 | T08、T09 | 配置装配与测试栈 —— ✅ 已实施 |
| 6 | T10 | 文档回填 —— ✅ 已实施（**切片 B 收官**） |

---

## 一·五 · 第 1 轮实施记录（2026-12-06）

**第 1 轮四票（T01 / T02 / T04 / T06）全部实施完毕。** 下面是本轮的
**落地差异**（超出票面文件清单的部分，均给出理由）与**遗留项**。

### 落地差异（超出票面文件清单的部分）

| 票 | 额外触及的文件 | 理由 |
|---|---|---|
| T02 | `infrastructure/config/settings.py`、`backend/.env.example` | 票面要求「同步**配置项数量断言**」—— `EA_RABBITMQ_URL` 等配置项必须先存在，断言才有意义。**本轮落地规格 §12 的 8 项 `EA_RABBITMQ_*`**；另 5 项 `EA_WORKER_*` 属 T08（届时总数 **52 → 57**，与规格 §12 一致） |
| T04 | `runtime/outbox/repository.py` | 票面测试要求「同一 `(tenant_id, idempotency_key)` 重复 **`append`** → 冲突」—— `append` 不接受幂等键，这条要求根本无法验证 |
| T04 | `tests/_support/ddl.py` | 离线 DDL 解析器只认 `ALTER TABLE ... ADD CONSTRAINT ... UNIQUE`，不认 `... CHECK` —— V0003 的 CHECK 会被误判成「ORM 声明了但 DDL 没有」 |
| T04 | `tests/integration/database/catalog.py`、`orm_guard.py` | **PostgreSQL 把单值 `IN` 列表化简成 `= '值'`**（`IN ('A')` → `= 'A'::text`）。两处 CHECK 解析器只认 `= ANY (ARRAY[...])`，会把 `outbox_event.event_type` 解析成「未知」—— 行工厂随即给它填**非法**随机值 |
| T04 | `docs/database/database-design.md`、`design_spec.py`、两处**数量断言** | 设计文档是数据库结构的**事实来源**；新增两列 + CHECK 枚举 + 部分唯一索引必须同步登记，否则结构守卫立刻变红 |
| T06 | `runtime/worker/repository.py` | 「**已过期**的租约不得续租」需要写进 UPDATE 的 WHERE —— 先读后判留竞态窗口（读时未过期、写时已过期） |

### 存量测试的连带修正

* `tests/integration/database/test_runtime_repositories_worker.py` —— 原用
  `event_type="TASK_STARTED"`（**从来不是合法取值**，此前无 CHECK 才没暴露）。
  `event_type` 收敛为枚举后必须改为 `TASK_CREATED`。
* `tests/unit/test_architecture_imports.py` —— 「预留条目 ↔ 未来资源契约」
  断言的口径从「契约里的 SDK 全是预留」改为「**未落地**的契约 SDK 才是预留」
  （`aio_pika` 已落地并转为**受限条目**）。
* `tests/unit/test_future_resource_contracts.py` —— 「未来资源的 SDK 未出现在
  依赖声明中」拆成两半：**已落地**的必须在依赖声明里，**未落地**的必须不在。

### 遗留项（属后续票，不在本轮）

* **MQ 窄接口**（T03）与 **Outbox Publisher**（T05）—— 本轮只落了消息**契约**
  与基础设施**适配器**，两者的连接件（端口协议与投递器）属第 2 轮；
* **Worker 进程的装配**（T08）—— `RabbitMQResource` **尚未进入任何角色的
  资源集合**（`infrastructure/resource_sets.py` 未改）：本轮只落地适配器本身；
* **测试栈 `rabbitmq-test` 实例**（T09）—— 本轮的 RabbitMQ 用例全部是
  **单元级**（假连接）；真实 Broker 的往返（连接 / 发布 / 确认 / 消费）待 T09。

---

### 一·五·二 · 第 2 轮实施记录（2026-12-06）

**第 2 轮两票（T03 / T05）全部实施完毕。** 本轮把「消息有契约」与
「Outbox 能投递」这两块**接起来** —— 第 1 轮只落了契约与基础设施适配器，
中间的连接件（端口协议与投递器）在本轮补齐。

### 裁决留痕：`consume` 端口签名的形状

**票面 T03 写的签名自相矛盾** —— `consume(queue: str, *, handler) -> AsyncIterator[ReceivedMessage]`
既给 ``handler`` 又返回迭代器。**2026-12-06 裁决：按票面字面落地**，
语义定死为：

| 要素 | 落位 |
|---|---|
| **处理入口** | ``handler`` —— 适配器收消息后 **``await handler(message)``** |
| **确认语义** | **适配器独占** —— handler 正常返回即 **ACK**，抛异常即 **NACK（不重入队）** |
| **迭代器** | 同一条消息的**观察视图** + **消费的生命周期句柄**（取消迭代即取消消费） |

**为什么不把 ACK 交给调用方** —— 确认一旦交给调用方，「处理完了没有」
就变成调用方的自觉，而那正是最容易出错的一环（处理中途崩溃 → 消息已被
确认 → 活没干完）。**为什么迭代器与回调并存** —— 端口只有两种能力，
迭代器是**唯一**能表达「停止消费」的出口；回调是**唯一**能把「处理完成」
与「确认」绑在一起的形状。

### 落地差异（超出票面文件清单的部分）

| 票 | 额外触及的文件 | 理由 |
|---|---|---|
| T05 | `runtime/messaging/__init__.py`（**仅 docstring**） | 投递器落地后，包说明「本包是契约层、不定义怎么送」已不准确。补记「契约 + 投递器」两块，并写明**为什么本模块不导出投递器** —— 在 ``__init__`` 里导出会形成**导入环**（``messaging/__init__`` → ``outbox_publisher`` → ``outbox/repository`` → ``outbox/models`` → ``messaging/contracts`` → ``messaging/__init__``），**已实测验证**（`ImportError: cannot import name 'OutboxEvent' from partially initialized module`） |
| T05 | `infrastructure/redaction.py`（新增 `redact_connection_urls_in_text`） | 投递器原先**自写** ``amqps?://`` 正则 —— Runtime 层不该知道 AMQP 的连接串形态。把「文本里出现连接串」下沉成**协议无关**的脱敏能力（脱敏模块只认「``scheme://…``」这个**形状**） |
| T05 | `tests/_support/messaging_fakes.py`（新增） | 假消息端口被单元与集成两个测试文件**重复**定义（审查发现）—— 抽到 `_support/`（与既有 `asgi.py` / `fakes.py` 同一约定） |
| T03 | `runtime/ports/__init__.py`（**仅 docstring**） | 目录说明原写「Harness 与 Runtime 之间的唯一依赖通道」，而 MQ 端口服务的是**组合层**。补记两条通道的分工；ADR-0034 的 D1 / D3 落位口径同步登记进该 ADR 的「修订」段 |

### 本轮审查（Standards 轴 + Spec 轴）的处置

两轴共提出 9 条。**6 条已处置**，3 条**经评估后不采纳**（附理由）：

| # | 来源 | 发现 | 处置 |
|---|---|---|---|
| 1 | 两轴 | 台账（`docs/development/README.md`）未更新，与「唯一来源」冲突（ADR-0027 D1） | **已修** —— 阶段表行、切片 B 小节、文档索引表三处同步 |
| 2 | Spec | 轮询节奏偏离规格 §8.2 —— 实现**每批都 sleep**，规格是「**空批才 sleep**」 | **已修** —— 积压时每批插一个间隔会把吞吐钉死在 ``batch_size / poll_interval``；改为「抢到就立刻投下一批，空转才等」 |
| 3 | Spec | ``last_error`` **截断 500 字**无规格依据，且会丢掉真正的根因（列是 ``text``，无上限） | **已修** —— 去掉截断，**保留脱敏**（红线 11 / 14） |
| 4 | Standards | Runtime 层自写 AMQP 连接串正则 → 内嵌协议知识 | **已修** —— 下沉到 `infrastructure/redaction.py` 的协议无关入口 |
| 5 | Standards | 两个测试文件**重复**定义假端口 | **已修** —— 抽到 `tests/_support/messaging_fakes.py` |
| 6 | Standards | 单元测试用假仓储 → 与「禁 mock 数据库」的纪律有张力 | **已修（补说明）** —— 单元文件补一句「本文件**不验证锁语义**，锁语义由集成用例承担」 |
| 7 | Spec | 投递器**不校验契约载荷** | **不采纳，但补口径** —— 投递器是**哑中继**；校验点在**生产端**与**消费端**（``parse_task_dispatch``，A1 已由 T01 覆盖）。在投递器**不校验**就需要「事件类型 → 契约」映射表 = 规格 §16.2 明确**不做**的「消息注册表」。已在投递器 docstring 写明该口径 |
| 8 | Spec | ``runtime`` import ``infrastructure.redaction`` → 应移 ``shared/`` | **不采纳** —— Runtime → Infrastructure 是**既有方向**（``runtime/checkpoint/coordinator.py`` 即 import ``infrastructure.database.*``）；架构守卫规则②只禁**反向**。移 ``shared/`` 会牵动 Redis 客户端与配置模块，超出本轮 |
| 9 | Standards | 投递轮询循环属进程级编排 → 应下沉到组合层 | **不采纳，但补口径** —— 规格 §4 把投递器落位在 ``runtime/messaging/``，§8.2 的伪码就是这段循环；「进程归属」（谁来跑）留 **T08** 裁决 |

### ⚠️ 切片级缺口（**十张票都没覆盖**，须在第 3 轮前裁决）

**`TaskManager.create_task` 的 ``message_contract`` 预留位仍未填充。**

* **规格怎么说** —— §6 的组件图写着「API 进程：``create_task + outbox.append``
  ──► 同事务提交」；§18 把它列为切片 A 留下的三个「留好位」之一
  （「§7 填充消息契约」）；§7.2 的口径订正也写着「本切片只让 Task 落库
  **并发出 Outbox 事件**」。
* **代码现状** —— ``runtime/task/manager.py`` 的 ``create_task`` 仍显式
  ``del message_contract``；**十张票里没有一张覆盖「生产者侧」**。
  后果：**投递器在真实链路里没有事件可投**（本轮集成用例的事件是手工登记的）。
* **未决问题**（不自行裁决）——
  ① 事件 ID（``outbox_event.id``）由谁生成（契约的 ``event_id`` 必须等于它，
  而 Task 的 ID 是入库后才知道）；
  ② **幂等重放**时要不要再发一次事件（``create_task`` 命中既有 Task 会直接返回）；
  ③ ``message_contract`` 参数的类型 —— 现为 ``dict``，而契约模型是 pydantic 模型。

### 验收项裁剪（勿误读为已满足）

规格 §15.2 的 **A3 / A4**（投递往返、真并发抢占）在本轮由**假端口 + 真实
PostgreSQL** 覆盖；**真实 Broker 往返**需要 ``rabbitmq-test`` 实例 —— 属 **T09**。

### 遗留项（属后续票，不在本轮）

* **`MessagePort` 的具体实现** —— 本轮只落地**协议**（与 ``EventPort`` 同一形态）。
  基础设施侧的 ``RabbitMQChannel.consume(queue, handler)`` 目前签名是
  ``handler: Any``（收到 ``aio_pika`` 的 ``IncomingMessage``）；要让 Runtime 侧
  适配器满足端口，需先在 ``infrastructure/rabbitmq/`` 加一层**中立 DTO**
  （``body`` / ``routing_key`` / ``delivery_tag`` / ``redelivered`` + ack/nack），
  再由 Runtime 侧转成端口 DTO。**属 T07**。
* **投递器的进程归属** —— 谁跑 ``OutboxPublisher.run()``（API 进程内嵌 vs
  独立投递进程）待 **T08** 装配时裁决。
* **投递失败的退避重试** 与 ``FAILED`` 事件重投 —— 切片 D（需要「下次重试时间」列）。

---

### 一·五·三 · 第 2 轮后的裁决（2026-12-06 · **只裁决，不开发**）

第 2 轮实施 + 双轴审查后暴露的**切片级缺口**已裁决。三条裁决（本轮**不写代码**，
只留痕；实施见 `EA-2B0-T11` 与 `EA-2B0-T07` / `EA-2B0-T08`）：

| # | 裁决 | 内容 | 理由 |
|---|---|---|---|
| **J1** | 生产者侧**新开一票 `T11`** | ``create_task`` 发出 Outbox 事件归 `EA-2B0-T11`，列为**第 3 轮** | 规格 §6 / §18 要求「Task 落库**并发出 Outbox 事件**」，但**十张票无一张覆盖生产者侧**；生产者与消费者**分票**，各自可独立验收。且 `create_task` **当前无任何生产调用方**，改动面小 |
| **J2** | 投递器跑在 **Agent Worker 进程**内嵌 | ``OutboxPublisher.run()`` 由 Agent Worker 进程持有（**不是** API 进程，**不是**独立投递进程） | Worker **必须**有 MQ（T08 的启动期护栏：无 `EA_RABBITMQ_URL`` 则 Worker 拒绝启动）→ 「Worker 起来了就在投递」是**结构性保证**。放到 API 进程则 MQ 对 API 是**可选依赖**（`RabbitMQResource` 未配 URL 时不建连、不报错），忘配 MQ 会让事件**静默堆积**在表里 |
| **J3** | 幂等命中**不发**事件 + 事件 ID **预分配** | 幂等重放直接返回既有 Task、**不发**第二条事件；事件 ID 用 `new_uuid7()` **预分配**；事件另设 `idempotency_key`（租户内唯一）由 V0003 的部分唯一索引**兜底** | 契约的 `event_id`` 必须**等于** `outbox_event.id`，而 Task 的 ID **入库后才知道** → 必须预分配。「幂等命中不发」比「每次都发、撞唯一索引兜底」**少一条错误路径**（后者要捕 `IntegrityError` + 回滚 SAVEPOINT） |

**顺带定下的三处实现口径**（不另开票，属 T11 / T07 / T08 的实施要求）：

1. **`message_contract` 参数位改型** —— 由 `dict[str, Any] | None` 改为
   `TaskDispatchMessage | None`（该参数**当前无任何调用方**，改型零风险）；
   传 `None` 时由 `create_task` 按规格 §7 **自动构造**（`attempt=1`），
   调用方可显式传入以**覆盖**（如重试时 `attempt=2`）；
2. **投递器是 Worker 进程的一个组件**，与消费循环**并行**（独立协程 +
   独立 Channel 作用域）—— 两者共用同一个 MQ 端口实现，但 **Channel 不共享**
   （`infrastructure/rabbitmq/` 的契约硬要求）；
3. **`RabbitMQResource` 进入 Worker 角色的资源集合**（T08 的装配要求）——
   投递器与消费循环都要 MQ。**Worker 角色仍不含 Redis**（现状不变）。

---

### 一·五·四 · 第 3 轮实施记录（2026-12-06）

**第 3 轮一票（T11 · 生产者侧）实施完毕。** Outbox Pattern 的**前半段**
闭合：``create_task`` 与「登记 Outbox 事件」现在**同事务**落库，
投递器（T05）终于有事件可投。

### 实施口径（三处「票面没写死」的落法）

| 口径 | 落法 | 理由 |
|---|---|---|
| **契约的 ``task_id``** | **一律以实际建出的 Task 为准**（调用方传的值被覆盖） | Task 的 ID 是**入库后**才有的（UUIDv7 由 ORM 在 flush 时生成），调用方**不可能**提前知道 |
| **契约的 ``tenant_id`` / ``session_id``** | 与入参**不一致即报错**（``TaskMessageContractMismatchError``），**不静默覆盖** | 静默覆盖会让调用方的错误**无声消失**：调用方以为发的是 A 会话的事件，实际发出去的是 B 会话的；报错发生在**写入之前**，事务干净 |
| **契约的 ``event_id`` / ``attempt``** | 以**调用方**为准 | 「事件 ID 预分配」「重试时 attempt 递增」是调用方的语义（裁决 J3） |

### 落地差异（超出票面文件清单的部分）

| 票 | 额外触及的文件 | 理由 |
|---|---|---|
| T11 | `runtime/errors.py`（新增 `TaskMessageContractMismatchError`） | 契约作用域不一致需要**可分支判断**的稳定错误码 —— 裸 ``ValueError`` 不符合 Runtime 层的错误契约（``runtime/errors.py`` 模块 docstring） |
| T11 | `tests/_support/task_fakes.py`（**新建**，从 `tests/unit/test_task_idempotency.py` 抽出） | 幂等测试与生产者侧测试**共用**同一批替身；各写一份就是两处会漂移的副本（第 2 轮审查已就「假端口重复定义」提过同类问题） |
| T11 | `tests/_support/outbox_fakes.py`（**新建**） | 假 Outbox 仓储被**两个**测试文件用到（生产者侧 + 幂等侧「不发第二条事件」） |
| T11 | `tests/unit/test_task_idempotency.py` | ``TaskManager`` 现在**持有** Outbox 仓储，不注入就会走到真实仓储去碰数据库（单元测试里那是硬失败） |
| T11 | `tests/unit/test_runtime_managers.py` | 原「**三个** Manager 都不得写 Outbox」的守护**已过期** —— 裁决 D14 把生产者侧落到了 ``TaskManager``；守护**收窄**为「``SessionManager`` / ``RunManager`` 不得写」，并**新增**一条**正向**断言（``TaskManager`` **必须**引用 Outbox 模块 —— 否则「同事务登记」这条契约会被静默删掉而无人发现） |
| T11 | `runtime/outbox/repository.py` | ``append`` 增**可选** ``event_id`` 参数（契约的 ``event_id`` 必须**逐字等于** ``outbox_event.id``，而契约在事件登记**之前**就已构造好 —— 必须预分配同一个 UUID） |

### 本轮的一个**设计取舍**（值得记一笔）

**事件登记放在 SAVEPOINT 内**（幂等路径）—— 若 INSERT 撞唯一约束，
SAVEPOINT 回滚会把**事件一起撤掉**；否则会留下一条指向
「根本没建成的 Task」的**孤儿事件**，Worker 消费时才发现。

### 验收项核对

- [x] ``create_task`` 的 ``message_contract`` 预留位**已填充**（不再是 ``del message_contract``）；
- [x] 事件与 Task **同事务**（集成测试：事务回滚 → 两者都不落库）；
- [x] 契约的 ``event_id`` **逐字等于** ``outbox_event.id``；
- [x] 幂等命中**不发**第二条事件；
- [x] ``agent_task`` / ``agent_run`` 的 DDL **零变更**。

### 本轮审查（Standards 轴 + Spec 轴）的处置

两轴共提出 13 条。**7 条已处置**，6 条**经评估后不采纳**（附理由）：

| # | 来源 | 发现 | 处置 |
|---|---|---|---|
| 1 | 两轴 | 切片 A 文档（规格 §14 D14 / 票面 §3）与 ``run/manager.py`` docstring 仍写「三个 Manager 都不写 Outbox」 | **已修** —— 三处各加**就地修订指针**（指向本轮实施记录），并把 ``RunManager`` 的理由改写为「**只有生产者侧**写」 |
| 2 | 两轴 | 台账仍以**现在时**写「``message_contract`` 预留位仍未填充 …… ``del message_contract``」 | **已修** —— 改为**历史时态**（「当时仍显式忽略」）+ 「✅ 该缺口已在第 3 轮闭合」的指针 |
| 3 | Spec | 契约的「谁说了算」策略不一致：``task_id`` **静默覆盖**、``tenant_id`` / ``session_id`` **报错** | **不采纳，但补口径** —— 判据是「调用方**能不能**知道」：``task_id`` 入库后才存在（调用方**不可能**知道，只能覆盖）；``tenant_id`` / ``session_id`` 调用方**知道**，明知故犯是 bug（必须报错）。已在 ``_build_dispatch_message`` 的 docstring 写明该判据 |
| 4 | Spec | 契约的 ``attempt`` 覆盖与 CLAUDE.md §5.2「Task 重试 Task ID 不变」有张力 | **不采纳，但补 caveat** —— §5.2 的「Task ID 不变、attempt 递增」是 **Run 层**语义（``ensure_run(task_id, attempt)``），**不经过本方法**；本方法每次都新建 Task。已在 docstring 写明边界 |
| 5 | Standards | ``_build_dispatch_message`` 逐字段重建冻结契约 —— 契约日后新增字段会**静默丢掉** | **已修** —— 改用 ``model_copy(update=...)``（新字段原样带过去） |
| 6 | Standards | 单元测试装配四件套重复 9 处 | **已修** —— 打成 ``装配件`` dataclass + 一个 pytest fixture |
| 7 | Standards | ``tests/unit/test_task_idempotency.py`` 用中文别名转发 ``_support`` 里的替身（双命名） | **已修** —— 统一用英文名（``FakeTaskRepository`` / ``FakeWriteSession`` / ``make_task_record``） |
| 8 | Standards | 集成测试文件缺 ``database`` 类别标记 | **已修** —— 补上（与同目录其他文件一致） |
| 9 | Standards | 路由键 ``"task.created"`` 硬编码、与事件类型枚举「两处各写一遍」 | **不采纳** —— 路由键**不可由枚举派生**（``TASK_CREATED``.lower() 是 ``task_created``，不是 ``task.created``）；票面要求「与规格 §11.1 **逐字**一致」，常量即最直白的落地 |
| 10 | Standards | 契约要求调用方填 ``task_id``（它不可能知道）—— Primitive Obsession | **不采纳** —— 参数类型由**票面 §5** 逐字规定（``TaskDispatchMessage | None``）；改窄类型会偏离票面 |
| 11 | Spec | 新增 ``TaskMessageContractMismatchError`` 超票面「修改文件范围」 | **不采纳** —— 需要**可分支判断**的稳定错误码；裸 ``ValueError`` 不符合 Runtime 层错误契约。已在本轮的「落地差异」表中登记 |
| 12 | Spec | 「作用域不一致即报错」比票面严 | **不采纳** —— 票面只规定「``None`` 时自动构造」，**未**规定传入时的处置；报错是**更安全**的一侧（静默覆盖会让调用方的错误无声消失） |
| 13 | Spec | ``idempotency_key = str(task.id)`` 使同一 Task 只能有一条事件 | **不采纳** —— 票面 §5 **逐字**要求该取值；它正是「同一 Task 不重复发事件」的 DB 底座 |

### 遗留项（属后续票，不在本轮）

* **投递器的进程归属** —— 已由裁决 D15 定为「Agent Worker 进程内嵌」，实施属 **T07 / T08**；
* **真实 Broker 往返** —— 属 **T09**（``rabbitmq-test`` 实例）；
* **消费端幂等**（同一 ``event_id`` 被投递两次时的收敛）—— 属 **T07**。

---

### 一·五·五 · 第 4 轮实施记录（2026-12-06）

**第 4 轮一票（T07 · Agent Worker 消费循环与进程入口）实施完毕。**
消息第一次**真的被执行**：消费 → 领 Task → 建 Run → 取执行权 → 执行 →
回写 → ACK。

### 实施口径（三处「票面没写死」的落法）

| 口径 | 落法 | 理由 |
|---|---|---|
| **端口实现的位置** | 落在**组合层**（`apps/agent_worker/messaging.py`）—— 既不落基础设施层，也不落 Runtime 层 | 基础设施层 import Runtime 的端口协议 = **反向依赖**（架构守卫规则②）；Runtime 不该知道「RabbitMQ」这个具体 Broker。组合层正是**依赖注入的装配点** |
| **执行入口** | 抽成窄接口 `TaskExecutor`（协议）+ `AgentEngineExecutor`（Harness 实现） | US-07「Worker 的执行入口是**可装配、可注入**的」—— 切片 C 接 Checkpointer 时不必回头改 Worker 骨架 |
| **并发闸门的位置** | 在**端口实现内部**（处理任务里），不在调用方 | 「确认」必须与「处理完成」**绑定**；闸门若卡在调用方，确认就会早于处理完成 —— 那正是端口语义要防的事 |

### 落地差异（超出票面文件清单的部分）

| 票 | 额外触及的文件 | 理由 |
|---|---|---|
| T07 | `infrastructure/rabbitmq/resource.py` | 第 2 轮遗留项落地：加**中立 DTO** `IncomingEnvelope`（body / routing_key / delivery_tag / redelivered + ack / nack）与 `consume_envelopes` —— `aio_pika` 的 `IncomingMessage` **不得**越出基础设施层 |
| T07 | `shared/execution_context.py` | Phase 1.0 的「丢弃 `session_id` / `task_id` / `run_id`」纪律**随 Worker 的出现而失效** —— Worker 是这三个标识符的**第一个生产者**（规格 §18） |
| T07 | `runtime/errors.py`（新增 `TaskNotFoundError`） | 「消息指向的 Task 不存在」需要**可分支判断**的稳定错误码（毒消息 → 死信） |
| T07 | `runtime/worker/lease_manager.py`（新增 `ensure_worker`） | 进程启动时**登记 Worker 自身** —— 心跳才有地方可写（规格 §10.4） |
| T07 | `infrastructure/resource_sets.py` | 裁决 D15 / J2：`RabbitMQResource` **进入** Worker 角色的资源集合（仍**不含** Redis） |
| T07 | `apps/agent_worker/{options,executor,errors,topology}.py`（新建） | 票面只列了 `main.py` 与 `consumer.py`，但「Worker 参数」「执行入口」「装配期异常」「拓扑声明」这四块职责必须有**专属落点** —— 塞进 `main.py` 会让它变成第二个 `assembly.py` |
| T07 | `deploy/compose/compose.test.yaml` + `backend/tests/settings.py` + `tests/unit/test_future_resource_contracts.py` | **T09 的前置**：T07 的集成验收需要**真实 Broker** —— 提前落了 `rabbitmq-test` 实例；T09 的其余部分（失败留痕纪律、管理接口清理）留待第 5 轮 |
| T07 | `tests/unit/test_execution_context.py`、`tests/unit/test_lifespan.py` | 存量守护随行为变更同步（Phase 2 的生产者出现 / Worker 资源集合新增 RabbitMQ） |
| T07 | `backend/pyproject.toml`（**mypy 覆盖组合层**） | 组合层此前**不在 mypy 的检查范围**里 —— 本轮 `find_rabbitmq_resource` 的缺失正是被它漏掉的（直到**进程冒烟**才暴露）。把 `apps` 纳入 `packages` 后，组合层与业务层**同一把尺子** |
| T07 | `.gitignore`（`rabbitmq/` → `/rabbitmq/`） | **第 1 轮的 RabbitMQ 适配器从未进版本库** —— 裸 `rabbitmq/` 模式匹配**任何**同名目录，把 `backend/src/enterprise_agent/infrastructure/rabbitmq/`（源码包）与 `backend/tests/integration/rabbitmq/`（测试包）一起忽略了。锚定到仓库根后，两个包**恢复可跟踪** |

### 三个**坑**（实测踩到，值得记一笔）

> **第 0 个坑（也是本轮最贵的一个）** —— 组合层**不在 mypy 的检查范围**里：
> `find_rabbitmq_resource` 写漏了，单元测试、集成测试、mypy **全绿**，
> 直到**进程冒烟**（真起一个 Worker 进程）才炸。组合层从此纳入 mypy。
>
> **第 0·5 个坑（更贵）** —— **第 1 轮的 RabbitMQ 适配器根本没进版本库**：
> `.gitignore` 里的裸 `rabbitmq/` 模式匹配**任何**同名目录，把
> `backend/src/enterprise_agent/infrastructure/rabbitmq/` 一并忽略了 ——
> 适配器只存在于工作区，**任何一次 clone 都拿不到它**（而第 1 轮的
> 提交信息明写着「RabbitMQ 适配器」已落地）。本轮把模式锚定到仓库根，
> 源码包与测试包**恢复可跟踪**。


1. **鲁棒通道必须显式 `initialize()`** —— `aio_pika` 的 `RobustChannel` 在
   **连接已建立之后**创建时，「已恢复」标记**不会被置位**；不显式初始化，
   第一次 `await`（如 `declare_exchange`）会**永远等下去**
   （实测：集成用例整体挂死）。修复落在
   `RabbitMQResource._channel_for_use()`，并补了一条**单元守护**钉住它。
2. **「开了通道」不等于「通道可用」** —— `open_channel()` 因此变成**协程**
   （要 await 初始化），`assemble_worker_components` 随之变成协程。
3. **「执行被调用」不是「完成」** —— 集成用例最初拿「执行器被调用」当完成
   信号，读到的是**中间态**（状态回写发生在执行**之后**）。改为
   **等状态到终态**。

### 本轮的一处**设计取舍**

**确认权在端口实现、执行权在 Runtime 编排** —— 端口只暴露「发布 / 消费」，
ACK / NACK 由**适配器**独占（端口 docstring 已定）；而「租约有效性校验」
与「状态回写」留在 **Runtime 侧编排层**（规格 §10.3 · ADR-0033 D4）。
两者不冲突：**消息层面**的确认归端口适配器，**状态层面**的执行权归 Worker
的编排 —— 各管各的，不互相越界。

### 验收项核对

- [x] 重复投递只创建**一条** Run 且只**执行一次**（集成：真实 Broker + 真实 PostgreSQL）；
- [x] 执行期间**不持有**数据库事务（执行在事务外；状态回写是独立短事务）；
- [x] 失权后**不写**状态（单元 + 集成）；
- [x] `apps/` 零 `aio_pika` import、零 Checkpointer import（源码级守护）；
- [x] 投递器与消费循环**并行**运行，各持各的 Channel（裁决 J2 / D15）。

### 本轮审查（Standards 轴 + Spec 轴）的处置

两轴共提出 13 条。**10 条已处置**，3 条**经评估后不采纳 / 改判**（附理由）：

| # | 来源 | 发现 | 处置 |
|---|---|---|---|
| 1 | Standards | **停机顺序违反技能 §4**：心跳与消费**并发**停 —— 在途任务期间已无心跳，租约会过期被误判崩溃；在途收尾**无超时上限** | **已修** —— 心跳改用**独立的停机信号**且**最后停**（停收 → 跑完在途 → 释放租约 → 取消订阅 → 心跳停止）；在途收尾加**超时上限**（`drain_timeout`，超时即取消剩余任务） |
| 2 | Standards / Spec | **prefetch 从未设置** —— `EA_RABBITMQ_PREFETCH` 成死配置，Broker 无限投递 | **已修** —— 消费通道 `set_prefetch(max(配置值, 并发上限))`；「在途上限由 prefetch 兜底」的注释**从此成立** |
| 3 | Spec | **A8 只做了假件** —— `acquire` 只**新建**租约行，旧行不失效 ⇒ 旧 Worker 的 `is_valid` 仍为真，**仍可回写** | **已修** —— `acquire` 现在**作废同一 Task/Run 上的既有活跃租约**（新增 `list_active_by_task`）；「抢占即失权」这条等价判据这才真正成立。补**集成用例**（A8）+ 单元用例 |
| 4 | Spec | **失联判定未落地**（规格 §10.4「本进程内的判定」）—— 只有心跳写入，没有「判自己失联」 | **已修** —— 心跳停滞超过**租约时长**即把 Worker 行标成 `LOST`（心跳恢复则撤销判定）。阈值**取租约时长**而非另立一个 —— 避免两个口径打架 |
| 5 | Spec | 「apps/ 零 Checkpointer」断言**空转** —— 只匹配 `ast.Import`（漏 `ast.ImportFrom`），且把 Runtime 的**引用协调器**也当成了 Checkpointer | **已修** —— 断言改为**覆盖两种导入语法**，并拆成两条：①组合层零 **Checkpointer 实现**（`langgraph.checkpoint` / `langgraph_checkpoint_postgres`）；②**Worker 包**零 `checkpoint` 相关导入（连引用协调器都不碰） |
| 6 | Standards | `LeaseManager._resolve_worker` 成了**转发层**（Middle Man） | **已修** —— 删掉转发层，`acquire` 直接调 `ensure_worker` |
| 7 | Standards | **Speculative Generality** —— `WorkerOptions.lost_after_seconds` 无消费方 | **已修** —— 删掉该字段；失联阈值改由**租约时长**派生（见第 4 条） |
| 8 | Standards | `build_worker_options(settings)` **不读** `settings`（第二配置来源的嫌疑）；且与装配层**重复**同一份启动护栏 | **已修** —— 参数去掉（`EA_WORKER_*` 属 T08），docstring 写明「宁可只有一个来源且暂时写死，也不要第二处口径」；重复的护栏**只留装配层一处** |
| 9 | Standards | Worker 复用 `application/api/app.py` 的 `assemble_agent_runtime` —— Worker 随 API 层演进而动（Divergent Change） | **已修** —— 把装配抽到**新模块** `application/agent_runtime.py`（`assemble_agent_engine` 给 Worker，`assemble_agent_runtime` 给 API）；三个测试文件的 monkeypatch 目标随之更新 |
| 10 | Standards | `execution_context.py` 删掉 warning 后 `logger` 成死代码；`main.py` 的 `agent_runtime: Any` 擦除类型 | **已修** —— 删死代码；类型改为 `AgentRuntime | None` |
| 11 | Standards | `MessagePort` 实现落在**组合层** —— 与 CLAUDE.md §5.9「Runtime 窄接口由 Runtime 提供实现」有张力 | **不采纳，但补口径** —— 基础设施层实现 Runtime 的端口 = **反向依赖**（守卫规则②）；Runtime 层实现则要认识具体 Broker。落点已由**规格 D17** 明确记录；**建议 T10 时把这条口径写进 ADR-0034 的修订段** |
| 12 | Spec | 「T09 的测试栈 / mypy 覆盖 apps / `ExecutionContext` 解除丢弃 / 第 1 轮适配器重新入库」属**范围蔓延** | **不采纳（各有理由）** —— ①`rabbitmq-test` 是 T07 **集成验收的前置**（没有真实 Broker 就验不了「重复投递只执行一次」），T09 的其余部分仍留待第 5 轮；②组合层此前**不在 mypy 范围内**（本轮漏写 `find_rabbitmq_resource` 直到进程冒烟才暴露）；③`ExecutionContext` 的「丢弃」纪律**随 Worker 这个第一个生产者出现而失效**；④适配器未入库是 **`.gitignore` 的误伤**，补入是修复不是蔓延 |
| 13 | Spec | 规格 §9.2 的顺序是「申请 Lease → 状态闸门」，实现把闸门前置；Task 用 `transition_task` 而非 §9.4 提到的 `claim_task` | **不采纳（等价且更安全）** —— 闸门前置**少一次租约申请**（不必为一条注定不执行的消息申请执行权）；`transition_task` 同样是**条件 UPDATE**（`WHERE status = 当前状态`），与 `claim_task` 的判定手法一致 |

### 遗留项（属后续票，不在本轮）

- **配置项**（T08）—— 本轮把 Worker 参数收进 `WorkerOptions`
  （默认值与规格 §12 **逐字一致**）；`EA_WORKER_*` 配置项、启动期护栏与
  `assemble_worker_components` 的配置化属 T08；
- **测试栈的其余纪律**（T09）—— `rabbitmq-test` 实例已落地；
  「失败留痕 + 脱敏清理命令」「管理接口清理」属 T09；
- **文档回填**（T10）—— ADR-0034 / 台账 / `CLAUDE.md` / 规格回写。

### 一·五·六 · 第 5 轮实施记录（2026-12-07）

**第 5 轮两票（T08 · 配置与装配 / T09 · 测试栈收尾）实施完毕。**
Worker 的参数**全部收进配置**；RabbitMQ 集成测试补齐**失败留痕**纪律与
**适配器级**用例。

### 实施口径（三处「票面没写死」的落法）

| 口径 | 落法 | 理由 |
|---|---|---|
| **跨字段护栏放在哪一层** | 放在**组合层的 `WorkerOptions` 构造期校验**，并翻译成 `WorkerConfigurationError` | 「心跳间隔 < 租约时长 / 2」拿不到另一个字段做上界 —— pydantic 做不到。裸 `ValueError` 只能靠**匹配消息文本**分支，那是最脆的分法；Worker 的调用方要能区分「配置错了」（部署问题）与「运行时故障」（要重试） |
| **护栏在哪一刻触发** | **先于任何连接** —— 进程入口与装配入口**共用** `ensure_rabbitmq_configured` | 配置错了就不该先建连接池、再在装配阶段报错（那时进程已经占住了外部资源）；两处共用一个函数，运维看到的**报错文案只有一个版本** |
| **实例标识的来源** | 未配置时派生「主机名 + 进程号」 | 同机多实例天然不冲突（`runtime.worker.instance_id` 是唯一键），进程重启后自然变化。显式配置它是为了**重启后找回自己的 Worker 行** |

### 落地差异（超出票面文件清单的部分）

| 票 | 额外触及的文件 | 理由 |
|---|---|---|
| T08 | `apps/agent_worker/options.py`（`build_worker_options` **从 `main.py` 迁入**） | 组合层入口放在参数模块旁边，单测不必 import 整个进程入口 |
| T08 | `apps/assembly.py`（抽出 `ensure_rabbitmq_configured`） | 进程入口与装配入口**共用**一条护栏（见上表） |
| T08 | `apps/agent_worker/main.py`（`main()` 捕获 `WorkerConfigurationError` → 退出码 2 + 一行原因） | 启动期护栏是**部署问题**：抛一整页堆栈只会让人在日志里翻找那一句真正的原因 |
| T08 | `CLAUDE.md` §7.2（配置项 **52 → 57** 项 + 补 5 个变量名） | 文档一致性守护要求清单与 `Settings` 模型**双向一致**（少列一项就报错） |
| T09 | `tests/integration/rabbitmq/conftest.py`（`保留拓扑` / `_清理命令` / `_打印保留现场` / `pytest_sessionfinish`） | **失败即保留**（与 Redis / PG 同一纪律）；清理命令**已实测可用**（`rabbitmqctl delete_queue` + `rabbitmqadmin delete exchange`，口令从**容器环境变量**取，不出现在命令里） |
| T09 | `tests/integration/rabbitmq/test_rabbitmq_broker.py`（新建） | 票面 §6 要求的「连得上、发布、确认、消费一轮」—— Broker 语义**不可 mock**（测试规范 §4.2） |
| T09 | `tests/integration/rabbitmq/conftest.py` 的 `pytest_sessionfinish` **显式委托**数据库套件的同名钩子 | 两个套件的钩子只应有一份；`pytest_sessionfinish` 在一个模块命名空间里只能有一个实现 |

### 本轮的两处**连带修正**

1. **`WorkerOptions.max_concurrency` 默认值 `1 → 4`** —— 规格 §12 的逐字值是 **4**；
   此前代码里的 `1` 与该模块 docstring 声称的「默认值与 `EA_WORKER_*` 逐字一致」
   **自相矛盾**（本轮随配置项一起对齐）。
2. **配置项总数 `44 → 57`** —— `EA_RABBITMQ_*`（8 项，T02）+ `EA_WORKER_*`
   （5 项，T08），与规格 §12 的 13 项清单一致。

### 验收项核对

- [x] 13 项配置项落地且有默认值（除 `EA_RABBITMQ_URL`）；
- [x] 两条启动期护栏生效（缺 MQ 地址 / 心跳间隔越界 → 装配期抛错）；
- [x] Worker 资源集合**仍不含 Redis**，但**含 RabbitMQ**（裁决 J2）；
- [x] `rabbitmq-test` 在 `compose.test.yaml` 里，端口与口令独立；
- [x] 用例之间**不串消息**（逐用例唯一拓扑 + 断言队列初始为空）；
- [x] 失败用例**保留现场**并输出**脱敏**清理命令（已实测：保留 → 打印 → 手动清理可用）。

### 遗留项

- **文档回填**（T10）—— ADR-0034 / 台账 / `CLAUDE.md` / 规格回写；本轮只同步了
  `CLAUDE.md` §7.2 的**配置项清单**（守护要求），其余留待 T10。

### 本轮审查（Standards 轴 + Spec 轴）的处置

两轴共提出 12 条。**9 条已修**，3 条**经评估后不采纳 / 改判**（附理由）：

| # | 来源 | 发现 | 处置 |
|---|---|---|---|
| 1 | Standards | **配置层的非法取值仍吐整页堆栈** —— `Settings()` 在 `try` 之外，`EA_WORKER_MAX_CONCURRENCY=0` 这类值由 pydantic 抛 `ValidationError` | **已修** —— `main()` 一并接住 `ValidationError`（配置层未就绪，日志还没配，直接打 stderr），统一「非零退出 + 一行原因」 |
| 2 | Standards | **`worker_pool_type` 未收窄** —— 裸 `str`，拼错的值要到登记 Worker 行时才被 DDL 的 CHECK 约束拒绝 | **已修** —— 配置层按 `Literal["agent", "tool", "rag", "maintenance"]` 收窄；取值来源（DDL CHECK + `runtime.worker.models.WorkerPoolType`）在 docstring 里**显式指出**（本层不能反向依赖 Runtime 层） |
| 3 | Standards | **空串口径分裂** —— `worker_instance_id` 靠 `build_worker_options` 的 `or` 隐式兜底，与本模块「空串 = 未设置」的既有口径不一致 | **已修** —— 配置层加 `field_validator` 把空串 / 纯空白归一成 `None` |
| 4 | Standards | **失败集合跨套件耦合** —— 本套件借用数据库套件的 `FAILED_TESTS`；而 Redis 套件自持一份 | **已修** —— 本套件**自持**一份，并在**本地包装**失败钩子，把同一个失败**同时**写进两边（与 `tests/integration/lifecycle/conftest.py` 同一做法）。**直接 import 他人 `pytest_*` 钩子会让同名钩子互相覆盖** —— 那条静态守护盯的就是这个写法 |
| 5 | Standards | **`pytest.raises(Exception)` 断言过宽** —— 任何无关异常都会让「无法路由即失败」变绿 | **已修** —— 断到 `aio_pika.exceptions.DeliveryError` |
| 6 | Spec | **异常契约只覆盖一条路径** —— 直接构造 `WorkerOptions` 抛裸 `ValueError`，「可分支判断」只在经 `build_worker_options` 时成立 | **已修** —— `WorkerOptions.__post_init__` 直接抛 `WorkerConfigurationError`（它**继承自** `ValueError`，既有的「参数非法」断言仍然成立） |
| 7 | Spec | **票面 §5 的「9 项 + 4 项」与规格 §12 的表格（8 + 5）矛盾** | **已修** —— 票面按规格订正，并写明订正理由 |
| 8 | Spec | **`CLAUDE.md` §7.2 的依赖清单仍写「尚未引入 `aio-pika`」** —— 而它已在生产依赖里 | **已修** —— 同段依赖清单同步（本轮动的就是这一段） |
| 9 | Standards | 「配置项默认值与 `Field` 约束重复校验」（`WorkerOptions` 与 `Settings` 各校验一遍） | **不采纳（有意重复）** —— 两层校验的**对象不同**：配置层挡「环境变量写错」，构造期挡「**代码直接构造**了非法参数」（绕过配置层的那条路径）。删掉任一层都会留下一条绕过路径 |
| 10 | Spec | **心跳护栏应落在配置层** —— 规格 §12 把该约束列在「配置项清单」的约束段 | **不采纳，但显式记录理由** —— §12 同段的「`EA_RABBITMQ_URL` 未配置时 **Worker 进程**拒绝启动」是**同一个作用域**（Worker 进程）。配置层做跨字段校验会让 **API 进程**也因一个**它根本不消费**的参数而拒绝启动 —— 炸开的范围比问题大。护栏因此留在**装配层**，并在 `Settings` 的 docstring 里写明该口径 |
| 11 | Standards | **`contract` 类别标记语义偏移** —— 该标记按技能定义指「对外契约（ToolResult / ToolError / AgentEvent 等）」 | **不采纳** —— 同一目录的 `test_agent_worker.py`（第 4 轮）已用该标记标「Outbox / Run 的对外契约」；Broker 的 ACK / 死信语义是**可靠性契约**（基线 §14.1），与既有用例**同口径** |
| 12 | Spec | **`max_concurrency` 默认值 `1 → 4` 改变了第 4 轮消费循环的运行期并发**（预取同步抬到 4） | **改判为「按规格订正」** —— 规格 §12 的默认值就是 **4**；此前的 `1` 与该模块 docstring 声称的「默认值与规格逐字一致」**自相矛盾**。属**订正**，不是行为变更；已在上面的「连带修正」里声明 |

---

### 一·五·七 · 第 6 轮实施记录（2026-12-07）

**第 6 轮一票（T10 · 文档回填）实施完毕。** 切片 B 的**十一张票全部落地**，
本轮把「四份文档对同一批事实的表述」拉齐 —— **文档为主，另有一处守护修复**。

### 票面与现状的三处**口径差**（本轮按现状订正票面）

| 票面写法 | 实际 | 处置 |
|---|---|---|
| 「`CLAUDE.md` §7.2 配置项 **39 → 52**」 | **44 → 57**（Phase 1.1 的 5 项 `EA_AUTH_*` 已在基数里） | **已按现状订正票面** —— 票面写于 Phase 1.1 之前，基数已变；`CLAUDE.md` 的**实际清单**在第 5 轮已同步为 57 项，本轮只做**终态核对** |
| 「新增 `docs/adr/0034-*.md`」 | **已存在**（第 2 轮随 T03 / T05 落地时一并裁决写入） | **不重复新建** —— 本轮只补**落地状态指针**（ADR 的「修订」段），不覆盖既有正文 |
| 「`docs/development/README.md` 切片表里 B 行是规划态」 | 已是 🔶「第 1 ~ 5 轮已落地」 | 改为 ✅「第 1 ~ 6 轮已落地」，并补**第 6 轮记录** |

### 本轮改动的文件（11 份）

| 文件 | 改动 |
|---|---|
| `docs/development/phase-2.0b-runtime-message-and-execution-tickets.md`（本页） | T10 票面状态与口径订正、轮次表、**第 6 轮实施记录**、T10 与 **T01 ~ T09 / T11 共 30 处**验收项勾选 |
| `docs/development/phase-2.0b-runtime-message-and-execution.md` | 头部状态、§17 交付物清单**逐项回填** + 目标达成对照表、§18 裁决状态 |
| `docs/development/README.md` | 台账行、阶段文档表、**第 6 轮记录**、切片 B 落地说明段、票据状态句 |
| `README.md`（根） | 阶段表 Phase 2.0b 行状态（原写「未开始（规格已就绪）」—— **已过期**） |
| `CLAUDE.md` | §7.1 目录树补 `runtime/messaging` / `runtime/outbox`；§7.3 阶段索引表补 Phase 2.0b 行 |
| `docs/adr/0034-runtime-messaging-contract-and-queue-topology.md` | 「修订」段补**落地状态指针**（D1 ~ D6 已实施） |
| `docs/adr/0019-runtime-schema-design.md` | §六 就地指针 + 「修订」段补**生效时点订正** |
| `docs/adr/0039-phase-1.2-session-persistence-and-message-persistence.md` | D3 就地指针 + 「修订」段补**生效时点订正** |
| `docs/adr/0038-task-idempotency-key-source.md` | 「修订」段**显式提出**与切片 B 落地的出入（D6 的前提已失效） |
| `docs/database/database-design.md` | 两处 R3 表述订正（义务**尚未生效**） |
| `backend/tests/unit/test_docs_consistency.py` | **守护修复**：子阶段正则吃掉字母后缀 + 新增一条自证用例 |

> **ADR 里只放指针、不放实施记录**（ADR-0031 D2）—— 本轮**未新增**任何 ADR 小节，
> 只在既有的「修订」段追加条目与就地指针；实施细节留在本页与台账。

### 本轮的**事实核对**（不是抄文档，是对代码）

- **配置项 57 项** —— 由 `Settings.model_fields` 与 `CLAUDE.md` §7.2 的清单
  **双向比对**确认（文档一致性守护规则三本身就在盯这一条）；
- **13 项新增配置项**（`EA_RABBITMQ_*` 8 + `EA_WORKER_*` 5）—— 与规格 §12 的表格逐行核对；
- **交付物 13 项**（规格 §17）—— 逐项确认文件**真实存在**（目录与 `V0003` 脚本名以仓库为准）；
- **T01 ~ T09 / T11 的 30 处验收项** —— 逐条回到代码核对后勾选
  （`extra="forbid"` / `frozen=True`、`skip_locked=True`、PG 序列取 token、
  `create_task` 不再 `del message_contract`、`apps/` 零 `aio_pika` import 等）；
- **根 README 阶段表** —— 原写「未开始（规格已就绪）」，而切片 B 已落地 11 票 —— 属 ADR-0028
  规则四所治的**同类漂移**（当时因解析键位落到 `Phase 2.0` 上而未被守护拦下，**不代表它合规**）。

### 验收项核对

- [x] 四份文档表述一致（ADR-0034 / 台账 / `CLAUDE.md` / 规格）；
- [x] `CLAUDE.md` §7.2 的配置项与依赖清单与代码一致（57 项 + `aio-pika`）；
- [x] 根 README 阶段表与台账一致（`test_根README阶段表与阶段台账状态一致` +
  `test_已落地的子阶段不出现在根README的未开始名单里`）；
- [x] 文档一致性守护全绿（`tests/unit/test_docs_consistency.py`，**23 passed**）。

### 回填中发现的**跨文档缺口**（切片 B 落地后仍**未闭合**的一项）

「**助手消息必须有 `task_id`**」（ADR-0019 §2.2 R3）曾被 ADR-0039 D3 推迟到
「Phase 2 切片 B 起生效」—— 切片 B 已落地，该义务**却仍未生效**：

| 事实 | 依据 |
|---|---|
| 切片 B **不拥有**消息落库路径（规格 §7.2 / §14 D10：本切片只让 Task 落库并发出 Outbox 事件，**不引入** Task 创建端点；消息落库在**接入层**） | 规格 §7.2 / §14 D10 |
| `runtime.agent_task.config_snapshot_id` 为 `NOT NULL`（外键指向 `app.config_snapshot`），而**配置快照的创建路径属 Phase 6 配置中心** | ADR-0039 D3 的理由段 + `runtime/task/manager.py` 的 `create_task` 签名 |
| 当前实现：`agent_message.task_id` / `run_id` **恒为 `NULL`** | `runtime/message/manager.py`（`task_id` 恒 `None`） |

**处置** —— 本轮**只订正表述，不改代码**：实际生效时点随
**Task 创建端点**（ADR-0038 D6 ~ D7）落地而定。
已在五处**就地订正**：ADR-0019 的 §六 指针与「修订」段、ADR-0039 的 D3 指针与
「修订」段、`docs/database/database-design.md` 的两处 R3 表述；
并按 T10 §5「**不得**静默覆盖既有 ADR」的要求，在
**ADR-0038** 的「修订」段**显式提出**：其 **D6** 把 Task 创建路径划归切片 B，
而切片 B **未交付**该端点 —— **D6 的前提已失效，待项目负责人裁决**归属。
**不得**因为「切片 B 已落地」就把这条义务写成已生效 —— 那是**用一个
已完成的阶段去担保一件没做的事**。

### 遗留项

- **Task 创建端点的归属未决** —— ADR-0038 D6 把它划归切片 B，切片 B 已收官
  而端点**未交付**；本轮**只显式提出，不自行裁决**（跨 ADR 的决策面，
  超出 T10「文档回填」的范围）。**待项目负责人裁决**。
  **✅ 已裁决（2026-12-07）** —— 由
  [ADR-0041](../../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md)
  D1 ~ D6 收口：**归入 Phase 2 新增的「E 接入层与配置发布」切片**
  （切片序列四 → 五，依赖序 A → B → E → C → D）；
  ADR-0038 D6 ~ D7 的契约本身不变。
- **文档一致性守护的其余盲区** —— 本轮修掉了「子阶段键位」这一处
  （`Phase 2.0a` / `Phase 2.0b` / `Phase 2.0 前置` 曾撞成同一个键）；
  「根 README 与台账**都提到**该子阶段」之外的其它形态（如根 README 完全
  不提某子阶段）本轮**未扩展**，留待后续裁决。
  **⚠ 盲区已复现坐实**（2026-12-07）—— 删除根 README 整行 `Phase 2.0b`
  后规则四 / 规则五**均放行**；现实中已存在四个处于该形态的子阶段
  （`Phase 0.2B` / `Phase 0.3` / `Phase 0.4A` / `Phase 0.5A`）。
  **已裁决单独立票**（ADR-0041 D5），本轮**不改守护规则**。

### 本轮审查（Standards 轴 + Spec 轴）的处置

两轴共提出 **10 条**（Standards 6 · Spec 4）。**9 条已修**（其中 #9 为
**部分采纳**），无「不采纳」项（附处置理由）：

| # | 来源 | 发现 | 处置 |
|---|---|---|---|
| 1 | Standards | **引用了不存在的规格条款** —— 「规格 §16.1 把消息落库排除在本切片之外」；§16.1 的排除表**没有**「消息落库」这一行 | **已修** —— 改引真实出处（规格 §7.2 / §14 D10：「本切片只让 Task 落库并发出 Outbox 事件，**不引入** Task 创建端点」） |
| 2 | Standards | **ADR-0019 内部自相矛盾** —— §六 仍写「推迟到切片 B 生效」，文末修订段写「仍未生效」，两处并存且无就地指针 | **已修** —— §六 与 ADR-0039 的 D3 各补一条**就地指针**，指到文末修订段 |
| 3 | Standards | **台账副本与 ADR-0029 漂移** —— 回填时改了台账「切片规划」表 B 行的「对应基线验收」列，而 ADR-0029 D1（**决策表**）仍是「—」 | **已修** —— **撤回该列改动**（副本不得自行改写决策表）；说明改放台账正文的「切片 B 已落地」段 |
| 4 | Standards | **守护盲区** —— 子阶段正则只截到 `Phase 2.0`，`2.0a` / `2.0b` / `2.0 前置` 撞成同一个键，而解析用 `setdefault` 只留首行 → 规则四与规则五**从未比较过**切片 A / 切片 B 的状态 | **已修** —— 正则改为吃掉字母后缀，并新增一条**自证用例**（构造「2.0a 已落地 / 2.0b 未开始」的样例，断言两者解析为独立键）。**变异检验**：把根 README 的 2.0b 行改回「未开始」→ 规则四与规则五**两条同时报错**（修复前它们对 2.0b 是**静默放行**的） |
| 5 | Standards | **票面「口径差」表声称的处置未执行** —— 写着「按现状订正票面」，票面 §2 / §3 原文却没改 | **已修** —— 票面 §2 / §3 **真的改了**（保留原快照 + 括注第 6 轮现状） |
| 6 | Standards | **新一轮记录偏离前五轮房格**（缺「遗留项」与「审查处置」两节；文件表漏 3 份） | **已修** —— 补齐两节，文件表改为**实际 11 份** |
| 7 | Spec | 与 #1 同源（假引用在 ADR 修订块里更难发现） | **已修**（同上） |
| 8 | Spec | **ADR-0038 D6 与「切片 B 收官」互相矛盾** —— D6 把 Task 创建路径划归切片 B，而本轮宣告切片 B 已收官 | **已修** —— 在 ADR-0038 的「修订」段**显式提出**该出入，标为**待裁决**（不自行改写既有 ADR 的决策） |
| 9 | Spec | **ADR 修订块混入了实施期事实**（落地顺序、实测行为），而 ADR-0031 D2 把它们判归 `docs/development/` | **部分采纳** —— 保留**决策面**必须的内容（「D6 的前提已失效」「义务仍未生效」），删去可省的实施细节；实施细节在本页与台账 |
| 10 | Spec | **票面内部矛盾** —— 文档宣称「十一张票全部落地」，而 T01 ~ T09 / T11 的 30 处验收项仍是未勾选 | **已修** —— 30 处**逐条回代码核对后勾选**（不是批量打勾：核对项见上「事实核对」） |

---

### EA-2B0-T01：消息契约模型与事件类型枚举

**1. 实施目标**

让「消息」有**唯一形状**：事件类型枚举 + 版本字段 + pydantic 模型，
序列化进 `outbox_event.payload`。

**2. 当前代码现状**

- `runtime/outbox/models.py:78` 的 `event_type` 是**自由 `Text`**（无 CHECK）；
- `OutboxRepository.append()`（`runtime/outbox/repository.py:74`）收**裸 `dict`**；
- `runtime/event/models.py:44` 另有一套 `event_type` CHECK（17 值，`AgentEvent` 用）——
  **两套事件类型是不同概念**，本票**不合并**（`AgentEvent` 是切片 C 的流式事件）。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/messaging/__init__.py`、
  `backend/src/enterprise_agent/runtime/messaging/contracts.py`
- 新增测试：`backend/tests/unit/test_messaging_contracts.py`

**4. 前置依赖** —— 无。

**5. 具体实施要求**

- `OutboxEventType`（`StrEnum`）：本切片**只有一种消息** —— `TASK_CREATED`；
- `TaskDispatchMessage`（`BaseModel`）：字段 `message_version: int = 1` /
  `event_id: UUID` / `tenant_id: UUID` / `task_id: UUID` / `session_id: UUID` /
  `attempt: int = 1`；`model_config = ConfigDict(frozen=True, extra="forbid")`；
- **序列化名**：`payload` 列存 `model_dump_json()`；
- **反序列化入口**：从 `payload` 字符串反序列化；**不合契约即抛**（不静默吞）；
- **不做消息注册表** —— 只有一种消息，不为「将来可能有多���」做抽象（规格 §16.2）。

**6. 测试要求**

- 单元：缺字段 / 多字段（`extra`）/ 版本字段缺失 → **明确失败**；
- 单元：`model_dump_json()` → 反序列化**往返**一致；
- 单元：枚举取值清单**逐字、含顺序**固定（后续 CHECK 约束以它为源）。

**7. 验收标准**

- [x] `OutboxEventType` 与 `TaskDispatchMessage` 落位于 `runtime/messaging/contracts.py`；
- [x] `extra="forbid"` + `frozen=True`；
- [x] 序列化 / 反序列化往返测试通过；
- [x] 零 `runtime/ports/` import（消息契约是 Runtime **内部**契约）。

---

### EA-2B0-T02：RabbitMQ 基础设施适配器 + `aio-pika` 引入

**1. 实施目标**

把 `aio-pika` 收进 `infrastructure/rabbitmq/`，并让**架构守卫的判定范围**覆盖它。

**2. 当前代码现状**

- `aio-pika` **不在** `backend/pyproject.toml` 的生产依赖里；
- `infrastructure/` 下**没有** `rabbitmq` 子包；
- `infrastructure/future_contracts.py:93` 已把契约钉死：归属路径
  `infrastructure/rabbitmq`、`connection_scope="process"`、
  `channel_scope="scope"`、释放顺序 `("channel","connection")`、
  `lazy_connect=False`（订阅型是惰性连接原则的**例外**）。

**3. 修改文件或模块范围**

- 修改：`backend/pyproject.toml`（生产依赖 + `aio-pika`）
- 新增：`backend/src/enterprise_agent/infrastructure/rabbitmq/{__init__.py,resource.py,client.py,health.py}`
- 修改：`backend/src/enterprise_agent/infrastructure/future_contracts.py`（SDK 归属条目转「已落地受限条目」）
- 修改：`backend/tests/unit/test_future_resource_contracts.py`（依赖清单断言 + 配置项数量断言）
- 修改：`backend/tests/unit/test_architecture_imports.py`（规则五覆盖 `apps/`）
- 新增测试：`backend/tests/unit/test_rabbitmq_adapter.py`

**4. 前置依赖** —— 无。

**5. 具体实施要求**

- `RabbitMQResource` 实现 `ManagedResource`，形状与 `RedisResource` 一致：
  **未配置 URL 时不建客户端、启动不失败**（但 **Worker 进程**拒绝启动 —— 见 T08）；
- **进程级连接**；**Channel 由使用方作用域自建自关**，**不共享**；
- **发布必须开 publisher confirm**；单次发布有超时；
- **健康探针**：复用既有连接、**不新建连接**、超时归一化为既有 `ProbeReason`；
- `aio_pika` 的类型**不出现在** `infrastructure/rabbitmq/` 之外。

**6. 测试要求**

- 单元：资源生命周期（建连 → 释放 → 释放顺序 channel→connection）；
- 单元：SDK 归属与规则五断言更新后仍能**拦住**越界 import；
- 集成（RabbitMQ）：真实连接、发布、确认、消费一轮。

**7. 验收标准**

- [x] `aio-pika` 进入生产依赖，三处守卫断言同步；
- [x] SDK 归属表条目转「已落地受限条目」，规则五**覆盖 `apps/`**；
- [x] `aio_pika` 类型零外泄；
- [x] 探针**零远端新连接**。

---

### EA-2B0-T03：MQ 窄接口（Ports）

**1. 实施目标**

给 Runtime 内部与 RabbitMQ 之间立一条**窄接口**，让 `runtime/` 与 `apps/`
**不直接依赖 `aio_pika`**。

**2. 当前代码现状**

- `runtime/ports/` 现有 `CheckpointRefPort`、`EventPort` 两个协议；
- **无任何 MQ 相关端口**。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/ports/messaging_port.py`
- 修改：`backend/src/enterprise_agent/runtime/ports/__init__.py`
- 新增测试：`backend/tests/unit/test_messaging_port.py`

**4. 前置依赖** —— T01、T02。

**5. 具体实施要求**

- 协议形状（**本切片只两种能力**）：
  - `publish(routing_key: str, body: str, *, message_type: str) -> None`
  - `consume(queue: str, *, handler) -> AsyncIterator[ReceivedMessage]`
    （`ReceivedMessage` 是**本模块的 DTO**：body / routing_key / delivery_tag /
    redelivered）
- **不传基础设施类型** —— `aio_pika` 的 `IncomingMessage` 等**不得**出现在签名里；
- **不传租户 / 身份** —— 消息里的标识符**不可信**，消费端以数据库里的行为准
  （CLAUDE.md §4 红线 6 的同构纪律）。

**6. 测试要求**

- 单元：协议的方法签名**逐个断言**（不多不少）；
- 单元：DTO 字段集**精确比对**。

**7. 验收标准**

- [x] 端口零 `aio_pika` import；
- [x] 零 `harness` / `application` import；
- [x] DTO 不承载任何基础设施类型。

---

### EA-2B0-T04：`V0003` Schema 变更（`outbox_event`）

**1. 实施目标**

给 Outbox 补上**业务幂等约束**、**事件类型枚举**与**消息版本**（ADR-0034 D5）。

**2. 当前代码现状**

- `scripts/sql/` 只有 `V0001__initial_schema.sql`；
- `outbox_event` 只有主键与租户外键，**无任何 UNIQUE 业务约束**；
- `event_type` 无 CHECK；
- `agent_task` **无** `idempotency_key` 列（对照 `runtime.tool_execution` 有）。

**3. 修改文件或模块范围**

- 新增：`scripts/sql/V0003__outbox_event_idempotency_and_contract.sql`
  （**版本号顺延** —— `V0002` 已被 Phase 2.0 前置占用，见 ADR-0035 D7）
- 修改：`backend/src/enterprise_agent/runtime/outbox/models.py`（ORM 同步）
- 修改：`backend/src/enterprise_agent/infrastructure/database/orm.py`（如需新的命名辅助）
- 修改测试：`backend/tests/unit/test_orm_models.py`（若守卫需放宽）
- 新增测试：`backend/tests/integration/database/test_outbox_idempotency.py`

**4. 前置依赖** —— 无。

**5. 具体实施要求**

| 变更 | 内容 |
|---|---|
| `idempotency_key` | `Text` **可空** |
| 条件唯一索引 | `UNIQUE (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL` |
| `event_type` | 收敛为 **CHECK 枚举**（取值清单与顺序**逐字**对齐 `OutboxEventType`） |
| `message_version` | `SmallInteger NOT NULL DEFAULT 1` |

- 走**版本化 SQL 脚本**（ADR-0006：不用 Alembic）；`scripts/init_db.sql` 的 `\ir`
  顺序引入；
- **幂等约束在 ORM 与 DDL 双重落地** —— ORM 侧用**部分索引**表达
  （`postgresql_where`），且**约束名逐字对齐**（ORM ↔ DDL 一致性守卫要求）；
- **不改 `agent_task` / `agent_run`** —— Task 级业务幂等键的**服务端侧**已由
  ADR-0035 实施、**来源契约**已由 ADR-0038 裁决；本切片**不触碰**其既有设计
  （规格 §7.2）。

**6. 测试要求**

- 集成：同一 `(tenant_id, idempotency_key)` 重复 `append` → **冲突**，不产生第二条；
- 集成：`idempotency_key` 为 `None` 时**可重复**（可空语义）；
- 单元：ORM ↔ DDL 一致性守卫全绿（**含 CHECK 取值清单逐字比对**）。

**7. 验收标准**

- [x] `V0003` 脚本存在且被 `init_db.sql` 引入；
- [x] ORM ↔ DDL 守卫全绿；
- [x] `agent_task` / `agent_run` 的 DDL **零变更**。

---

### EA-2B0-T05：Outbox 抢占与 Publisher

**1. 实施目标**

把 `PENDING` 事件**可靠地**投进 RabbitMQ，并如实标记结果。

**2. 当前代码现状**

- `OutboxRepository` 只有 `append` / `list_pending`（**无行锁**）/ `mark_published` /
  `mark_failed`（**无退避调度**）。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/runtime/outbox/repository.py`（新增 `claim_pending`）
- 新增：`backend/src/enterprise_agent/runtime/messaging/outbox_publisher.py`
- 新增测试：`backend/tests/unit/test_outbox_publisher.py`、
  `backend/tests/integration/database/test_outbox_publisher.py`

**4. 前置依赖** —— T02、T03、T04。

**5. 具体实施要求**

- `claim_pending(session, *, limit)`：`FOR UPDATE SKIP LOCKED`（ADR-0034 D6）；
- **投递与标记在同一个事务内** —— 事务边界由**注入的会话作用域**划定
  （与三个 Manager、Checkpoint Coordinator 同一纪律：实现体**不调**
  `begin` / `commit` / `rollback`）；
- 投递失败 → `mark_failed`（`publish_attempt + 1`），**不重抛**（一条失败不拖垮整批）；
- **不做退避重试**（属切片 D）；
- Publisher **只 publish**，**不声明拓扑**（拓扑由 Worker 声明）。

**6. 测试要求**

- 集成：投递成功 → `PUBLISHED` + `published_at` 非空；
- 集成：投递失败 → `FAILED` + `publish_attempt + 1`；
- 集成（**真并发**）：两个 Publisher 实例抢同一批 → **各取各的，无重复投递**。

**7. 验收标准**

- [x] `claim_pending` 使用 `SKIP LOCKED`；
- [x] 投递与标记**同事务**；
- [x] 实现体零事务控制调用（AST 断言）。

---

### EA-2B0-T06：Lease Manager（执行权编排）

**1. 实施目标**

让 `fencing_token` **有生产者**：Worker 能申请租约、续租、释放，并能判定失权。

**2. 当前代码现状**

- `worker_lease` 表有 `fencing_token`（BigInt，**无默认值**）+
  `(worker_id, fencing_token)` 唯一；
- `WorkerLeaseRepository.renew / release` **已按 token 条件校验**；
- `next_fencing_token()`（`runtime/worker/repository.py:264`）是**模块级函数**，
  读 PG 序列 `runtime.fencing_token_seq` 的 `nextval`；
- **没有任何调用方** —— 没有进程创建 lease、没有心跳、没有失联判定。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/worker/lease_manager.py`
- 新增测试：`backend/tests/unit/test_lease_manager.py`、
  `backend/tests/integration/database/test_worker_lease.py`

**4. 前置依赖** —— 无。

**5. 具体实施要求**

- `acquire(tenant_id, task_id, run_id, ttl)` → 建 `worker` 行（首次）+ 分配 token +
  写 `worker_lease`（`expires_at = now + ttl`）→ 返回 `(lease_id, fencing_token)`；
- `renew(lease_id, fencing_token, ttl)` → 委托既有仓储（**token + 未释放**条件）；
- `release(lease_id, fencing_token)` → 同上；
- `is_valid(lease_id, fencing_token)` → **未释放且未过期**；
- **失权判定**：`renew` 返回 `False` 即失权（已释放 / 被抢占 / 已过期）；
- **会话锁的 token 与 Worker Lease 的 token 各自独立**（切片 A §8.4），
  **不得**混用。

**6. 测试要求**

- 集成：申请 → 续租 → 释放，状态流转正确；
- 集成：`renew` 在 **token 不符 / 已释放 / 已过期** 三种情况下返回 `False`；
- 集成：两次 `acquire` 拿到**不同**的 token（单调递增）。

**7. 验收标准**

- [x] token 由 **PG 序列**分配（不是进程内计数）；
- [x] 失权判定三种情况都覆盖；
- [x] 不与 `session_lock` 的 token 混用。

---

### EA-2B0-T07：Agent Worker 消费循环与进程入口

**1. 实施目标**

让消息真正被**执行**：消费 → 领 Task → 建 Run → 取执行权 → 执行 → 回写 → ACK。

**2. 当前代码现状**

- `apps/agent_worker/__init__.py` **只有 12 行 docstring**（无进程入口）；
- `apps/assembly.py` 只装配四个组件（三个 Manager + Coordinator），
  **没有** Lease Manager 与 MQ 端口；
- `RunManager.ensure_run` **已就绪**（幂等）；
- `EventPort` **只有协议、无实现**（切片 C）。

**3. 修改文件或模块范围**

- 新增：`backend/apps/agent_worker/{__init__.py,main.py,consumer.py}`
- 修改：`backend/apps/assembly.py`（新增 `assemble_worker_components`）
- 新增测试：`backend/tests/integration/rabbitmq/test_agent_worker.py`、
  `backend/tests/unit/test_agent_worker_contract.py`

**4. 前置依赖** —— T03、T05、T06、**T11**（生产者侧：没有事件就无从消费）。

**5. 具体实施要求**

- **事务边界**：领取 / 状态推进 / 状态回写各自短事务；**执行本身不在事务里**
  （长耗时外部调用绝不能跨事务持锁）；
- **租户由 Task 行反查**，不信消息里的 `tenant_id`；
- **`ensure_run`** 建 Run（幂等）；
- **执行闸门**：`Run` 已是 `RUNNING` / 终态 → **不重复执行**，直接 ACK；
  推进 `RUNNING` 用**条件 UPDATE**（`WHERE status='PENDING'`），
  受影响行数为 0 → 别人抢先 → 不执行；
- **状态回写前校验租约有效性**（§10.3 D6）；
- **执行前同样校验租约有效性**（D13）—— 失权即放弃执行；这一道校验覆盖
  该次执行期间的**全部** Runtime 写入（状态回写 + Harness 经 Ports 做的
  Checkpoint 登记），**Ports 签名不变宽**（ADR-0033 D4）；
- **不接 Checkpointer**、**不写** `execution_checkpoint_ref`（切片 C）；
- **优雅停机**：SIGTERM → 停止取新消息 → 跑完在途 → 释放租约 → 关连接；
- **不引入 Scheduler / Maintenance Worker**（切片 D）；
- **内嵌投递器**（裁决 J2）—— Worker 进程同时持有 `OutboxPublisher`，
  与消费循环**并行**运行（独立协程 + 独立 Channel 作用域；
  **Channel 不共享**）。投递器与消费者共用同一个 MQ 端口实现。

**6. 测试要求**

- 集成：一条消息 → 一个 Run 跑完 → Task / Run 到终态 → ACK；
- 集成（**真并发**）：同一消息**投递两次** → 只建**一条** Run、只**执行一次**；
- 单元（源码级）：`apps/` 下**零** `aio_pika` import、**零** Checkpointer import。

**7. 验收标准**

- [x] 重复投递只创建一条 Run 且只执行一次；
- [x] 执行期间**不持有**数据库事务；
- [x] 失权后**不写**状态；
- [x] `apps/` 零 `aio_pika` import；
- [x] 投递器与消费循环**并行**运行，互不阻塞（各自的 Channel 作用域）。

---

### EA-2B0-T08：配置项与 Worker 装配

**1. 实施目标**

把 RabbitMQ 与 Worker 的参数**全部收进配置**，并让 Worker 的组件**在组合层装配**。

**2. 当前代码现状**

- `Settings` 现 **44 项** `EA_*`；**无任何** `EA_RABBITMQ_*` 或 Worker 参数；
- `backend/.env.example` 无 RabbitMQ 条目；
- `apps/assembly.py` 的 `DatabaseSessionProvider` 用
  `build_resources(ProcessRole.WORKER, settings)` —— Worker 角色**只请求数据库**
  （**不含 Redis**，保持）。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/infrastructure/config/settings.py`（**13 项**）
- 修改：`backend/.env.example`
- 修改：`backend/apps/assembly.py`（`assemble_worker_components`）
- 修改：`backend/src/enterprise_agent/infrastructure/resource_sets.py`
  （**Worker 角色的资源集合新增 `RabbitMQResource`** —— 裁决 J2）
- 修改：`backend/tests/unit/test_future_resource_contracts.py`（配置项数量断言 44 → 57）
- 新增测试：`backend/tests/unit/test_worker_settings.py`

**4. 前置依赖** —— T02、T06。

**5. 具体实施要求**

- 13 项配置项清单见规格 §12（`EA_RABBITMQ_*` **8** 项 + `EA_WORKER_*` **5** 项）；
  （票面初稿写的是「9 项 + 4 项」，与规格 §12 的表格**不一致**，已按规格订正）
- **`EA_RABBITMQ_URL` 未配置 → Worker 进程拒绝启动**；
- **`EA_WORKER_HEARTBEAT_INTERVAL_SECONDS` ≥ `EA_WORKER_LEASE_TTL_SECONDS / 2`
  → 启动即失败**（否则租约会在两次心跳之间过期）；
- 口令用 `SecretStr`，`redacted()` 视图脱敏；
- `EA_WORKER_INSTANCE_ID` 不配置 → 用 `hostname + pid` 派生；
- **`RabbitMQResource` 进入 Worker 角色的资源集合**（裁决 J2）——
  投递器与消费循环都要 MQ；资源释放顺序仍是「先 Channel 后连接」。

**6. 测试要求**

- 单元：缺 `EA_RABBITMQ_URL` → **Worker 装配抛错**；
- 单元：心跳间隔越界 → **抛错**；
- 单元：`redacted()` 视图里口令是 `***`；
- 单元：配置项数量断言同步（44 → 57）。

**7. 验收标准**

- [x] 13 项配置项落地且有默认值（除 `EA_RABBITMQ_URL`）——
**T02 落地 8 项 `EA_RABBITMQ_*`，T08 落地 5 项 `EA_WORKER_*`**
（配置项总数 44 → 57）；
- [x] 两条启动期护栏生效（缺 `EA_RABBITMQ_URL` / 心跳间隔 ≥ 租约时长 / 2
→ 装配期抛 `WorkerConfigurationError`）；
- [x] Worker 资源集合**仍不含 Redis**，但**含 RabbitMQ**（裁决 J2）。

---

### EA-2B0-T09：测试栈 `rabbitmq-test` 实例与集成测试

**1. 实施目标**

让 RabbitMQ 相关的集成测试有**真实依赖**可打。

**2. 当前代码现状**

- `deploy/compose/compose.test.yaml` 只有 `postgres-test` 与 `redis-test`；
- `tests/unit/test_future_resource_contracts.py:220` **断言测试栈不得新增实例**；
- 编排层 `deploy/compose/compose.yaml:127` **已有** rabbitmq 服务（可参照其镜像与
  健康检查写法）。

**3. 修改文件或模块范围**

- 修改：`deploy/compose/compose.test.yaml`（新增 `rabbitmq-test`）
- 修改：`backend/tests/unit/test_future_resource_contracts.py`（解除「不得新增」断言）
- 新增测试：`backend/tests/integration/rabbitmq/`（本票的夹具与冒烟用例）

**4. 前置依赖** —— T02。

**5. 具体实施要求**

- `rabbitmq-test` 用**独立一次性口令**、**独立端口**（与本机已有服务不冲突）；
- **逐用例独立队列名**（避免用例之间串消息）—— 参照 Redis 隔离的同一纪律；
- 清理用 **RabbitMQ 管理接口或队列删除**，**不得**依赖「重启即清空」；
- 夹具按 `pytest_asyncio.fixture` 声明（async 夹具纪律）。

**6. 测试要求**

- 集成：连得上、发布、确认、消费一轮；
- 集成：失败用例**保留现场**并输出脱敏清理命令（同 Redis / PG 的处置纪律）。

**7. 验收标准**

- [x] `rabbitmq-test` 在 `compose.test.yaml` 里，端口与口令独立
（第 4 轮随 T07 提前落地）；
- [x] 用例之间**不串消息**（逐用例唯一拓扑 + 断言队列初始为空）；
- [x] 守卫断言同步且仍能拦住真正的越界；
- [x] 失败用例**保留现场**并输出**脱敏**清理命令（命令已实测可用）。

---

### EA-2B0-T10：文档回填（ADR-0034 / 台账 / `CLAUDE.md` / 规格）

**1. 实施目标**

让**四份文档对同一批事实的表述一致**，并给切片 B 的裁决留正式痕迹。

**2. 当前代码现状**

> **票面写于 2026-12-06 的状态快照** —— 括号内是 **2026-12-07 第 6 轮**
> 回填时的**现状**（票面原文保留，作为该票提出时的记录）。

- `docs/adr/` 最新编号 `0033`（**第 6 轮现状：`0040`**）；
- `docs/development/README.md` 的切片表里 **B 行是规划态**（无规格链接、无 ADR 指针）
  （**第 6 轮现状：已补齐规格 / 票据 / ADR-0034 指针**）；
- `CLAUDE.md` §7.2 的配置项清单现为 **44 项**、依赖清单无 `aio-pika`
  （**第 6 轮现状：57 项**、`aio-pika` 已在生产依赖 —— 第 5 轮已同步，
  本轮只做终态核对）；
- 规格 §17 的交付物清单逐项待回填（**第 6 轮已逐项回填**）。

**3. 修改文件或模块范围**

- 新增：`docs/adr/0034-runtime-messaging-contract-and-queue-topology.md`
  （**第 6 轮现状：第 2 轮已写入** —— 本轮只补落地状态指针，未改决策正文）
- 修改：`docs/adr/README.md`（索引补录 `0034`）
- 修改：`docs/development/README.md`（台账：切片 B 规格 + 票据 + ADR 指针）
- 修改：`CLAUDE.md` §7.2（配置项 39 → **52**；依赖清单加 `aio-pika`）
  —— **票面写的 39 → 52 已过期**（Phase 1.1 的 5 项 `EA_AUTH_*` 已在基数里），
  实际是 **44 → 57**（第 5 轮已同步）
- 修改：`docs/development/phase-2.0b-runtime-message-and-execution.md`（实施结果回写）
- 修改：本页（实现状态）

**4. 前置依赖** —— T01 ~ T09 全部。

**5. 具体实施要求**

- ADR-0034 的条款编号**连续**（`D1 ~ D6`），**跨文档引用带限定符**；
- ADR **不得**含实施期段落标题（ADR-0031 D5 规则八）——
  实施记录落 `docs/development/`；
- `CLAUDE.md` §7 只承载**常青结构与现状快照** —— 阶段实施记录落 `docs/development/`
  （ADR-0030 D1）；
- **不得**静默覆盖既有 ADR —— 与 ADR-0029 / 0032 / 0033 有出入处**显式提出**。

**6. 测试要求**

- 单元：`tests/unit/test_docs_consistency.py` 全绿（含 ADR 索引、台账指针、
  配置项数量、依赖清单的一致性守护）。

**7. 验收标准**

- [x] 四份文档表述一致；
- [x] `CLAUDE.md` §7.2 的配置项与依赖清单与代码一致（**57 项** + `aio-pika`）；
- [x] 文档一致性守护全绿。

> **实施结果（2026-12-07 · 第 6 轮）** —— 票面 §3 的文件清单**全部落地**，
> 但有两处**已被现状取代**：①`CLAUDE.md` §7.2 的**配置项清单与依赖清单**
> 已随第 5 轮（T08 / T09）同步完毕（**44 → 57** 项、`aio-pika` 已进生产依赖），
> 本轮只做**终态核对**；②`docs/adr/0034-*.md` **已存在**（第 2 轮写入），
> 本轮只补**落地状态指针**，**未新增 ADR 小节**（ADR-0031 D2）。
> 另**超出票面**触及 `README.md`（根）—— 它的阶段表原写「未开始（规格已就绪）」，
> 与台账**互相矛盾**（ADR-0028 规则四所治的同类漂移）。
> 详见本页「一·五·七 · 第 6 轮实施记录」。

---

### EA-2B0-T11：生产者侧 —— `create_task` 发出 Outbox 事件

> **本票由 2026-12-06 的裁决 J1 新增**（第 2 轮实施后暴露的切片级缺口）。
> 与 T05（投递器）合起来才是完整的 Outbox Pattern：**T11 写入，T05 送出**。

**1. 实施目标**

闭合 Outbox Pattern 的**前半段** —— 让「Task 被创建」这件事**同事务**落进
`outbox_event`，使投递器有事件可投。

**2. 当前代码现状**

- `runtime/task/manager.py` 的 `create_task` 收 `message_contract: dict[str, Any] | None`
  参数，但**显式忽略**（`del message_contract`）—— 切片 A 留的「预留位」至今空着；
- 该参数**当前无任何生产调用方**（只有测试）→ 改型**零风险**；
- `OutboxRepository.append` **不接受**事件 ID —— `outbox_event.id` 由 ORM 的
  `default=new_uuid7` 在 flush 时生成（**入库后**才有值）；
- `TaskManager` 只注入 `TaskRepository`，**不持有** Outbox 仓储。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/runtime/outbox/repository.py`
  （`append` 增**可选** `event_id` 参数 —— 显式赋值，而非依赖 ORM 默认）
- 修改：`backend/src/enterprise_agent/runtime/task/manager.py`
  （填充 `message_contract` + 同事务登记事件 + 注入 Outbox 仓储）
- 新增测试：`backend/tests/unit/test_task_outbox_producer.py`
- 修改测试：`backend/tests/integration/database/test_runtime_managers.py`
  （同事务断言）

**4. 前置依赖** —— T01（契约模型）、T04（V0003：`idempotency_key` 列 + 条件唯一索引）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **参数改型** | `message_contract: dict[str, Any] \| None` → `TaskDispatchMessage \| None`；`None` 时由 `create_task` **自动构造**（`event_id` 预分配、`tenant_id` / `session_id` 取入参、`task_id` 取入库后的 Task、`attempt=1`） |
| **事件 ID** | **预分配** —— `new_uuid7()` 生成后**同时**用于契约的 `event_id` 与 `outbox_event.id`（裁决 J3） |
| **载荷** | `message.model_dump_json()` —— 契约的**序列化文本**（不是裸 dict） |
| **幂等键** | `idempotency_key = str(task.id)` —— 租户内唯一，由 V0003 的**部分唯一索引**兜底 |
| **同事务** | 事件登记与 Task 落库**共用调用方的 `transaction()`** —— `create_task` **不开事务、不提交**（既有纪律不变） |
| **幂等命中** | 命中既有 Task 时**直接返回**，**不发**第二条事件（裁决 J3） |
| **事件类型 / 路由键** | `event_type = OutboxEventType.TASK_CREATED.value`；`routing_key = "task.created"` —— 与规格 §11.1 的拓扑**逐字**一致 |
| **不改** | 不动 `agent_task` / `agent_run` 的 DDL；不改 `create_task` 的**幂等语义**（ADR-0035）；**不引入** Task 创建端点 |

**6. 测试要求**

- 单元：新建 Task → **同事务**登记一条事件；载荷可反序列化回**同一个**契约对象；
  契约的 `event_id` **逐字等于** `outbox_event.id`；
- 单元：幂等命中 → **返回既有 Task 且不登记第二条事件**；
- 集成：Task 行与 Outbox 行**同生共死**（事务回滚则**都不**落库）；
- 集成：同一 Task 重复 `create_task`（同一幂等键）→ **只有一条** Outbox 行。

**7. 验收标准**

- [x] `create_task` 的 `message_contract` 预留位**已填充**（不再是 `del message_contract`）；
- [x] 事件与 Task **同事务**；
- [x] 契约的 `event_id` **逐字等于** `outbox_event.id`；
- [x] 幂等命中**不发**第二条事件；
- [x] `agent_task` / `agent_run` 的 DDL **零变更**。

---
