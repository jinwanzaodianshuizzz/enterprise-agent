# Phase 0.6-01 —— 基础设施资源生命周期管理 Spec

> 状态：**已实施**（工单 #63 ~ #71 全部落地；实际测试结果见文末「实施结果（回写）」）。
> 关联阶段：Phase 0.5B（数据库访问基础层）、Phase 0.5D-01（Redis 客户端）、Phase 0.5E-01（请求上下文）、Phase 0.5F-01（统一配置管理）。
> 关联 ADR：ADR-0020（应用骨架）、ADR-0021（错误信封与探针）、ADR-0022（数据库访问基础层）、ADR-0024（Redis 客户端基线）。
> 本阶段**不新增 ADR**：本规格中的决策均为既有 ADR 的具体化与补齐；后续若涉及「基础设施层反向依赖」等结构性调整，按 `docs/adr/README.md` 的编号约定另行记录。

---

## 1. 背景与目标

### 1.1 问题陈述

工程已经落地了 PostgreSQL 与 Redis 两个基础设施客户端，两者的连接池、惰性连接、释放语义、错误契约都已就位；但**「资源生命周期」这件事本身没有独立的设计**。它散落在三处：

- 生命周期协议（`ManagedResource`）与资源集合编排器（`ResourceManager`）定义在 **Application 层**的 API 模块里（`application/api/lifespan.py`），而真正的资源实现（`DatabaseResource`、`RedisResource`）在 **Infrastructure 层**。两层之间靠**结构化（鸭子类型）**契合 —— Infrastructure 层不能 import Application 层的协议，所以「协议」在代码上没有任何强制力，只能靠文档维持。
- 资源集合是**硬编码的一串**（`build_resources()` 固定返回配置容器 + 数据库 + Redis），与「进程角色」无关。组合层的 `DatabaseSessionProvider` 复用了同一串，因此 **Worker 类进程会顺带建立一个自己根本不用的 Redis 客户端**（只要 `EA_REDIS_URL` 有值）。
- 「未配置」与「已释放」在两个资源上语义不一致：Redis 能精确区分并给出可定位的拒绝理由，数据库只说「未配置」，排障时会误导。

再往后看，基线文档第 13 章规划的其余基础设施（RabbitMQ、Milvus、MinIO、Langfuse）**目前一个都不存在**：没有 SDK 依赖、没有配置项、没有模块、没有测试实例。这意味着如果不先把生命周期契约与扩展点定下来，后面接入每一种资源都会重新发明一遍「谁建、谁持有、谁释放、失败怎么办」。

### 1.2 目标

把「基础设施资源生命周期」从 Application 层的一小段代码，提升为**一层独立、可复用、可测试的工程能力**：

1. **统一的生命周期契约**：所有基础设施资源遵循同一套 `start` / `stop` 语义与同一套失败处理规则，且这份契约**由基础设施层自己定义、自己实现**，不靠鸭子类型维持。
2. **按进程角色划分资源集合**：API 进程、Worker 进程各自只建立自己需要的资源，互不越界。
3. **可诊断的资源状态**：任意资源在任意时刻都能回答「我现在是什么状态、为什么不能用」，覆盖「未配置 / 已启用 / 已释放」三态。
4. **可测试**：从 FastAPI lifespan 这一最高层接缝，到单资源释放顺序这一最细粒度，都有确定的测试落点。
5. **面向未来**：为 RabbitMQ / Milvus / MinIO 的接入预留明确契约，**但本阶段不实现它们**（不引入依赖、不写代码、不加配置项）。

### 1.3 非目标（详版见第 10 章）

不实现 Agent Runtime、LangGraph 工作流、Session/Task、RAG 检索流程、业务级连接管理、分布式连接池、动态配置中心、熔断与自动重连体系，也不新增任何基础设施服务。

---

## 2. 当前工程实现现状

> 以下全部以当前仓库代码为准核对过，不以基线文档的规划为准。

### 2.1 已经具备生命周期能力的资源

| 资源 | 实现 | 建立 | 释放 | 访问入口 |
|---|---|---|---|---|
| PostgreSQL | `DatabaseResource` | `start()` 创建 `AsyncEngine`（**不建 TCP 连接**，`pool_pre_ping=True`）；`EA_DATABASE_URL` 为空时静默跳过 | `stop()` 先清引用再 `engine.dispose()` | `deps.get_session_factory` → 会话工厂；`deps.get_database_resource` → 资源本体 |
| Redis | `RedisResource` | `start()` 创建 `Redis(connection_pool=pool)`（**不建 TCP 连接**）；未配置时跳过；重复 `start()` 幂等 | `stop()` 先清引用，再 `client.aclose()`；`aclose()` 失败仍执行 `pool.disconnect()`，且**重新抛出** `aclose` 的异常 | `deps.get_redis_resource` → 资源本体；`deps.get_redis_client` → 原生 `redis.asyncio.Redis` 客户端 |

两者共同具备的性质：

- **惰性连接**：构造连接池对象时不打开 TCP 连接。理由是 ADR-0022 D3 / ADR-0024 D3 ——「基础设施故障不得被放大成接入层故障」，启动期只做**配置形状**校验，不做**连通性**校验。
- **释放先清引用**：释放前先把内部引用置空，避免释放过程中被并发取到半开对象。
- **失败语义分层**：资源自身释放失败**向上抛**（不吞），由编排层统一兜底。

### 2.2 尚未存在的资源（现状确认）

| 资源 | SDK 依赖 | 配置项 | 代码模块 | 测试栈实例 |
|---|---|---|---|---|
| RabbitMQ | ❌ 无（`aio-pika` 未在生产依赖中） | ❌ 无 | ❌ 无 | ❌ 无（仅 dev compose 有） |
| Milvus | ❌ 无（`pymilvus` 未引入） | ❌ 无 | ❌ 无 | ❌ 无（仅 dev compose 有） |
| MinIO | ❌ 无（`minio` 未引入） | ❌ 无 | ❌ 无 | ❌ 无（仅 dev compose 有） |
| Langfuse | ❌ 无 | ❌ 无 | ❌ 无 | ❌ 无 |

结论：**这三种资源连「客户端」都还没有**，本阶段无法也不应该为其编写实现代码。本阶段对它们只产出**接入契约**（第 4 章），实施推迟到各自模块落地时。

### 2.3 现有装配与访问机制

- **协议与编排器**：`ManagedResource`（`start()` / `stop()`）、`ResourceManager`（按序建立、逆序释放、逐个隔离异常）、`AppResources`（配置容器，仅置一个 `started` 标志）都在 `application/api/lifespan.py`。
- **资源集合**：`build_resources(settings)` 硬编码返回 `[AppResources, DatabaseResource, RedisResource]`。
- **FastAPI 接入**：`create_app()` 的 lifespan 内建立资源 → 挂到 `app.state.resources` / `app.state.database` / `app.state.redis` → `yield` → 关闭时逆序释放。
- **依赖注入**：`application/api/deps.py` 提供 `get_settings` / `get_request_id` / `get_database_resource` / `get_session_factory` / `get_redis_resource` / `get_redis_client`；`get_redis_client` 把资源的 `RuntimeError` 翻译成 `DependencyUnavailableError` → HTTP 503。
- **组合层复用**：`apps/assembly.py` 的 `DatabaseSessionProvider` 自行构造 `ResourceManager` + `build_resources(settings)`，为将来的 Worker 进程提供会话工厂。

### 2.4 现有测试设施

| 资产 | 位置 | 覆盖 |
|---|---|---|
| 生命周期单元测试 | `tests/unit/test_lifespan.py` | 资源注册顺序、启动失败时已启动资源被释放且**失败资源自身不被释放**、释放异常不阻塞其它资源且不外泄 |
| ASGI 进程内契约 | `tests/integration/api/` | 用 `asgi-lifespan` 的 `LifespanManager` 真正进出 lifespan（httpx `ASGITransport` **不触发** lifespan） |
| 真实 Redis 集成 | `tests/integration/redis/` | 独立 `redis-test` 实例（端口 16379）、逐用例 key 前缀、`SCAN` 清理、失败留痕 |
| 真实 PostgreSQL 集成 | `tests/integration/database/` | 会话级独立临时库 + 逐用例事务回滚 |
| 架构守卫 | `tests/unit/test_architecture_imports.py` | 规则一（业务包不得直连驱动）、规则二（基础设施不得反向依赖业务层）、规则三（禁 `create_all`）、规则四（动态导入白名单）、规则五（Redis SDK 归属唯一）、规则六（`shared/` 不得越层）、规则七（禁直读环境变量） |
| 测试配置入口 | `tests/settings.py` | 只读 `EA_TEST_*` 前缀变量 |

**已有接缝（seam）清单**：`create_app()` 工厂、`ResourceManager` + 可控替身资源、`build_resources()` 列表、`app.state.*`、`deps` 访问器、`compose.test.yaml` 的真实 PG/Redis 实例。

### 2.5 现状问题小结

| # | 问题 | 影响 |
|---|---|---|
| P1 | 生命周期协议定义在 Application 层，Infrastructure 层靠鸭子类型实现 | 契约无强制力；新增资源时容易写歪 |
| P2 | 资源集合与进程角色无关，Worker 进程会顺带建立用不到的 Redis | 多余连接、无谓的失败面 |
| P3 | 「未配置」与「已释放」两个资源语义不一致 | 排障时错误定位困难 |
| P4 | `AppResources` 只是「配置 + 一个标志位」的占位资源 | 生命周期语义被稀释（`started` 列表里混着非资源项） |
| P5 | `ResourceManager` 与 `ManagedResource` 在 API 模块里，组合层要 import Application 层 | 依赖方向别扭 |
| P6 | 健康探针完全不感知资源状态 | 无法回答「进程现在能不能用」 |

---

## 3. 资源生命周期设计

### 3.1 生命周期契约（`ManagedResource`）

**归属层：Infrastructure 层。** 这是本阶段最关键的结构性决策。理由：

- 契约的**定义方与实现方同层** → Infrastructure 层的资源可以显式 `import` 并实现协议，不再靠鸭子类型；契约变更由编译器（mypy）与运行时检查共同守护。
- Application 层**向下依赖** Infrastructure 层是允许的方向（`CLAUDE.md` §3 依赖方向自上而下）；反之则禁止。因此契约下沉**不产生**反向依赖。
- 契约本身不是「跨层通用基础类型」，所以**不放 `shared/`**（`CLAUDE.md` §5.9：`shared/` 不作为所有 Protocol 的默认存放位置）。

**协议形状**（语义以散文约定，形状保持最小）：

```
ManagedResource:
    name -> str              # 稳定标识（诊断与就绪报告用，如 "database"）
    async start() -> None
    async stop()  -> None
    额外提供：状态查询（见 3.3）
```

> **`name` 是实施阶段追加的契约成员**（见偏差表第 9 条）：就绪报告与诊断日志
> 需要一个**稳定标识**来指称资源，而 `type(resource).__name__` 是**实现类名**
> （会随重构变化、且不同实现的类名不统一）—— 不适合作为对外契约。
> 该成员在协议上一律声明为 `@abstractmethod`，
> **显式继承**本协议的资源必须实现全部成员，否则 mypy 与运行期都会拒绝实例化
> （只写 `...` 的协议体对显式继承没有约束力）。

**`start()` 语义**：

1. 建立资源所需的**进程内对象**（连接池、客户端、SDK 会话）。
2. **不要求**建立到远端的连接（惰性连接原则，见 3.4）。
3. 失败时**不得留下半初始化状态** —— 要么完整可用，要么等价于「未建立」。
4. **幂等**：重复调用应当安全（重复 `start()` 不得产生第二个连接池 / 第二份池配置）。当前 `RedisResource.start()` 已是幂等；`DatabaseResource.start()` 需要在实施时对齐（重复 `start()` 不得重建引擎）。
5. 失败时抛出**可定位的异常**：异常消息必须说明「哪个资源、因什么原因不可用」，且**不含凭据**。

**`stop()` 语义**：

1. 释放远端连接与本地句柄；释放顺序满足「**后建先释**」（依赖者先于被依赖者释放）。
2. **幂等**：重复调用安全；第二次调用是无操作。
3. 释放失败**不吞异常**（见 3.5 的两层契约）。
4. 释放后，资源的访问入口必须给出**明确的拒绝理由**（区分「已释放」与「未配置」）。

### 3.2 编排器（`ResourceManager`）

保留现有语义（三点已实现且正确，本阶段**不改行为**）：

- **按注册顺序 `start`**；
- **启动失败 → 逆序释放已成功启动的资源 → 抛出原始异常**（失败资源自身不释放 —— 它没建立成功，释放它是空操作或可能掩盖问题）；
- **`stop_all` 逐个捕获释放异常，记日志，继续释放其余资源**，绝不把异常抛给调用方（关闭阶段的异常不应阻止进程退出）。

新增两点：

- **`stop_all` 幂等**：第二次调用不重复释放（当前 `stop_all` 通过 `pop()` 已天然满足）。
- **注册期校验**：`ResourceManager` 只接受满足 `ManagedResource` 协议的实例（`isinstance` + `runtime_checkable`），注册时即刻校验，**不等到启动时才炸**。

> **校验口径（实施后澄清）**：`runtime_checkable` Protocol 的 `isinstance` **只校验成员是否存在**，不校验签名 —— 因此它拦得住「完全不是资源」的对象，拦不住「方法签名写歪」的类。契约的**完整性**由**显式继承 + `@abstractmethod`** 保证：实现方 `class X(ManagedResource)` 后，漏实现成员会被 mypy 拒绝，漏实现还会在实例化时被 `abstractmethod` 拒绝。`issubclass` 对 Protocol 会抛 `TypeError`（协议可被结构化实现），故采用**属性存在性**的运行期校验 + **显式继承**的静态保证，二者分工。

### 3.3 资源状态三态

统一为三个状态，取代现在「未配置 / 已释放」语义不一致的做法（修正 P3）：

| 状态 | 含义 | 访问入口的响应 |
|---|---|---|
| `DISABLED` | 该资源在当前部署形态下**未启用**（如未配置 `EA_REDIS_URL`） | 拒绝，理由明确指向「未配置对应环境变量」 |
| `ACTIVE` | 资源已建立，可用 | 正常返回句柄 |
| `RELEASED` | 资源曾建立但已被释放 | 拒绝，理由明确指向「已被释放」（并指向应用生命周期阶段） |

状态由资源自身维护（`DatabaseResource` 与 `RedisResource` 各自实现），编排器不推断、不缓存。**查询状态不得触发任何远端 IO**。

### 3.4 惰性连接原则（沿用并显式化）

**启动期只校验配置形状，不校验连通性。** 沿用 ADR-0022 D3 / ADR-0024 D3：

- 好处：PostgreSQL / Redis 的**短暂不可用不会阻止进程启动**；本地开发、单元测试不需要真实外部服务；避免「启动时的一次网络抖动导致整个服务起不来」。
- 代价：真实连通性问题**推迟到第一次实际使用时**才暴露，因此**必须**保证使用点的错误契约是干净的（503 + 统一错误信封，见 3.6）。

这条原则在本阶段**不放宽**。唯一例外已在基线中写明：**订阅型资源**（未来 RabbitMQ 消费端）必须建立连接才能开始工作，其「启动期必须连通」的例外留给 Phase 2 落地 Worker 时单独决策，本阶段仅在第 4 章写明该差异。

### 3.5 释放异常的两层契约

这是对现有实现的**显式化**，不是改变：

| 层 | 职责 | 释放失败时 |
|---|---|---|
| 资源自身 `stop()` | 尽最大努力释放本地与远端资源 | **向上抛**，让真实失败原因可见 |
| 编排器 `stop_all()` | 保证「所有资源都被尝试释放」 | **捕获、记日志、不外抛**，不阻塞其它资源的释放 |

现有的 `RedisResource.stop()` 正是这个形状（`aclose()` 失败仍执行 `pool.disconnect()`，但重新抛出 `aclose` 的异常）。`DatabaseResource.stop()` 的实现需在实施时对齐到同一形状。

**关闭阶段不设重试、不设熔断** —— 释放失败只记录日志并继续，进程退出码不受影响。

### 3.6 运行期失败的处理边界

| 场景 | 发生位置 | 处理 |
|---|---|---|
| 配置形状非法（连接串格式错） | 进程启动**之前**（`Settings` 构造期） | 拒绝启动，错误消息定位到具体环境变量 |
| 资源对象建立失败 | lifespan 启动期 | 逆序释放已建立资源 → 进程启动失败 |
| 首次真实连接失败 | 业务请求 / 消费时 | 映射到统一错误契约 → HTTP 503（`DependencyUnavailableError`）；**不在本阶段引入自动重连** |
| 连接池耗尽 | 业务请求时 | 由驱动自身超时（`pool_timeout` / `socket_timeout`）暴露 → 同样映射为 503 / 上游错误；**不在本阶段做池扩容或排队** |
| 客户端命令异常 | 业务请求时 | 由调用方（未来的 Tool Executor / Repository）按统一 `ToolError` 契约处理；**本阶段不定义** |

**明确不做**：自动重连、熔断、指数退避、分布式故障恢复 —— 基线与现有 ADR 均未要求，且属于 Phase 6/7 的生产化范畴。

---

## 4. 各基础设施客户端职责

> 原则：**不为了统一管理而把不同客户端强行封成同一个抽象**。统一的只是**生命周期契约**（`start` / `stop` / 状态），不是**使用抽象**。PostgreSQL 是「连接池 + 会话工厂」，Redis 是「客户端 + 池」，RabbitMQ 是「连接 + Channel」，Milvus / MinIO 是「SDK 客户端」—— 各自的使用方式**保持原生**，不强求同构。

### 4.1 已落地资源（本次调整职责边界）

**PostgreSQL**

| 项 | 归属 |
|---|---|
| 创建者 | `DatabaseResource.start()` —— 唯一创建 `AsyncEngine` 与 `async_sessionmaker` 的地方 |
| 持有者 | `DatabaseResource`（进程内单例，由 lifespan 持有） |
| 访问方式 | 业务代码经 `deps.get_session_factory` 取**会话工厂**，自行开/关会话与事务；**不得**触碰 `AsyncEngine` |
| 释放责任 | `DatabaseResource.stop()` → `engine.dispose()`；由编排器在关闭阶段触发 |
| 禁止 | 业务层 `create_engine` / `create_async_engine`（架构守卫规则一已守） |

**Redis**

| 项 | 归属 |
|---|---|
| 创建者 | `RedisResource.start()` —— 唯一创建 `ConnectionPool` 与 `Redis` 客户端的地方 |
| 持有者 | `RedisResource` |
| 访问方式 | 业务代码经 `deps.get_redis_client` 取**原生 `redis.asyncio.Redis`**；不额外包一层缓存/仓储抽象（本阶段无缓存语义） |
| 释放责任 | `RedisResource.stop()` → `client.aclose()` → `pool.disconnect()`（**顺序不可颠倒**：先关客户端再拆池） |
| 禁止 | 业务层 `import redis`（架构守卫规则五已守） |

### 4.2 未来资源的接入契约（**本阶段只定义，不实现**）

以下三节是「未来接入时必须满足的形状」，供 Phase 2 / Phase 5 落地时直接执行。**本阶段不写代码、不加依赖、不加配置项。**

**RabbitMQ（连接 与 Channel 必须分开）**

| 项 | 约定 |
|---|---|
| 创建者 | 进程级资源持有**一个**鲁棒连接（`aio_pika` 的 robust connection） |
| Channel | **不进程级共享**。Channel 由使用方（消费循环 / 发布动作）在**自己的作用域内**创建并关闭 —— Channel 不是并发安全的，跨协程共享是常见事故源 |
| 访问方式 | 未来经 `runtime/ports/` 或等价窄接口暴露，**不**把 aio-pika 类型泄漏到 Harness / Application 层 |
| 释放责任 | 连接由资源负责关闭；Channel 由创建它的作用域负责关闭，**必须先关 Channel 再关连接** |
| 生命周期差异 | **订阅型资源是惰性原则的例外** —— 消费进程必须先连通才能开始工作。其启动期连通性要求、失败重试、优雅停机语义属于 Phase 2 决策，本阶段**只登记** |

**Milvus**

| 项 | 约定 |
|---|---|
| 创建者 | 资源创建 `MilvusClient`（自带连接管理） |
| 持有者 | 进程内单例，由 lifespan 持有；**RAG Worker 与 API 进程各自持有自己的一份**，不跨进程共享 |
| 访问方式 | 未来经 Integration 层 Adapter 暴露，**不**把 pymilvus 类型泄漏到上层 |
| 释放责任 | 资源 `stop()` 关闭客户端 |
| 隔离 | 测试用**逐用例独立 collection**（与 Redis 逐用例 key 前缀、PG 逐用例临时库同一纪律） |

**MinIO（对象存储）**

| 项 | 约定 |
|---|---|
| 创建者 | 资源创建 SDK 客户端（内部持连接池） |
| 持有者 | 进程内单例；应用侧 MinIO 与 Milvus 自带的 MinIO 是**两个独立实例**，不共享 |
| 访问方式 | 未来经 Integration 层 Adapter 暴露 |
| 释放责任 | 资源 `stop()` 关闭客户端 |
| 隔离 | 测试用**逐用例独立 bucket** |

---

## 5. FastAPI lifespan 集成方案

### 5.1 装配流程

`create_app()` 的 lifespan 维持现有顺序，语义不变：

1. 解析 `Settings`（未传入则构造；构造失败 = 进程启动失败）。
2. 配置日志，输出脱敏配置摘要（沿用 Phase 0.5F-01）。
3. **按进程角色**取得资源集合（本阶段只有 API 角色）。
4. 交给编排器**按序 `start`**。
   - 任一资源 `start()` 失败 → 编排器逆序释放已建立资源 → 异常上抛 → **进程启动失败**（不降级为「部分可用」）。
5. 把资源挂到 `app.state`。
6. `yield`（服务可用）。
7. 关闭时：编排器**逆序 `stop`**，逐个隔离异常 → 进程正常退出。

### 5.2 按进程角色划分资源集合（修正 P2）

引入「**角色 → 资源集合**」的映射，作为唯一的资源构建入口：

| 角色 | 资源集合 | 说明 |
|---|---|---|
| `api` | PostgreSQL（必需，生产强制配置）、Redis（可选） | 本阶段唯一落地的角色 |
| `agent_worker` / `tool_worker` / `rag_worker` / `scheduler` / `maintenance_worker` | **待 Phase 2 决策** | Worker 未来需要 RabbitMQ（订阅型）与 PostgreSQL；Tool Worker 的长耗时工具不需要 Redis 缓存 |

**硬约束**：不同角色的资源集合**不得共享**。Worker 进程**不得**因为复用了 API 的构建函数而顺带建立 Redis 客户端（修正 P2）。组合层的会话工厂提供者因此改为只请求「PostgreSQL 一个资源」，而不是整串资源。

### 5.3 `app.state` 承载什么

保留现有 `app.state.resources` / `app.state.database` / `app.state.redis` 的形态（业务模块经 `deps` 取用，**不直接读 `app.state`** —— 保持既有依赖注入边界不变）。

新增约定：

- **`app.state` 上只挂「资源本体」，不挂原始 SDK 客户端。** 业务层取客户端一律经 `deps` 的访问器 —— 这样访问器是唯一入口，也才有地方做状态翻译（→ 503）。
- **资源释放后，`app.state` 上对应的引用被清空。** 避免「释放之后仍然取得到一个半开客户端」。
- 状态**不挂 `app.state`**（避免状态快照与资源真实状态不一致）—— 状态由资源自身提供，`deps` 访问器在取用时判断。

### 5.4 与健康探针的关系（修正 P6，但不扩大范围）

现状：`/health/live` **零依赖注入**；`/health/ready` 只检查配置项。本阶段的处理：

- **liveness 保持零依赖**：进程活着就是活着，**绝不受**任何外部资源影响（ADR-0024 D7 已确立的立场，本阶段沿用）。
- **readiness 本阶段不加入外部资源连通性探测**。理由与 ADR-0024 D7 一致：探针每次都做一次 Redis/PG 往返，会把外部依赖的延迟引入**每一次**健康检查；而在 k8s 语境下，「依赖不可用」的正确表达是**请求返回 503**（由 `deps` 访问器翻译），不是「容器不健康」。
- **readiness 改为反映「资源状态」而非「外部连通性」**：readiness 判定为「**配置可用，且已启用资源均处于 `ACTIVE` 状态**」。这一判定**不触发任何远端 IO**（资源状态是内存态查询），因此既回答了「进程现在能不能用」，又不会把外部延迟引入探针。
  - 例：Redis 资源在 lifespan 关闭阶段被释放后，若仍有请求进入，readiness 应报告不就绪 —— 这正是「`RELEASED` 状态要可见」的实用价值。
  - **「`DISABLED` 一律不算不就绪」的前提必须写清楚**（否则 §5.2 的「PostgreSQL 必需」会被读成矛盾）：
    `DISABLED` 被忽略，**只对「可选依赖」成立** —— 本阶段唯一可选依赖是 Redis
    （基线 §13.4：Redis 不是事实来源，生产环境不强制配置）。
    **必需依赖（PostgreSQL）处于 `DISABLED` 不是探针该管的事** ——
    它由**配置期**保证：`Settings` 构造时即校验 `EA_DATABASE_URL`，
    **生产环境缺该配置直接拒绝启动**（ADR-0022 D3），因此生产进程根本不会带着
    「PostgreSQL 未启用」活到探针阶段；开发 / 测试环境未配置数据库属正常形态。
    换言之：**必需性由启动期的配置校验兑现，可选性由探针的 `DISABLED` 豁免兑现**，
    两者不重叠。探针**不承担**判定「这个依赖是不是必需的」的职责 ——
    那需要一份「依赖必需性」清单，是配置模型的事，不在本阶段范围内。
    **遗留**：一旦将来出现「生产可选但运行期必需」的依赖（例如某阶段强依赖 Redis），
    需在本节显式登记其必需性，届时 readiness 需要一个新的状态语义。
- 这一改动**不改变 readiness 的响应形状**（仍是现有的依赖检查列表结构），只改判定内容。

> **修订（2026-12-04 · Phase 0.7-01）**：本节「readiness 本阶段不加入外部资源连通性探测」
> 与「零远端 IO」的立场**已被显式修订** —— 原文保留以便追溯。
> 修订见 [ADR-0025](../adr/0025-health-check-readiness-model.md)：
>
> - **readiness 现在纳入关键依赖的连通性探测**（PostgreSQL 为关键依赖），
>   并新增**进程阶段**门控（`INITIALIZING` / `DRAINING` / `STOPPED` 均不就绪）；
> - 理由：「请求返回 503」解决的是**已进来的请求**怎么办，解决不了
>   **要不要放新流量进来** —— 摘流是编排系统的动作，需要 readiness 给出否定答案；
> - 「每次往返引入延迟」的顾虑由 **TTL 缓存 + 并发合并**消解：
>   远端往返频率从「每请求」降到「每 TTL」；
> - **「`DISABLED` 一律不算不就绪」的豁免原则保持有效** ——
>   未启用的依赖探测结果为 `skipped`，**不阻断**就绪；
> - 「`RELEASED` 状态要可见」的实用价值**被强化**：关键资源处于 `RELEASED`
>   同样使 readiness 不就绪，且响应中显式可见；
> - 可选依赖（Redis）的探测结果列在**独立的 `optional` 分区**，
>   **不参与**就绪判定。

---

## 6. 资源访问与依赖注入方案

### 6.1 唯一入口原则

> **每一个基础设施客户端，在进程内只有一个创建点、一个持有者、一个释放点。**

三道防线：

1. **创建点唯一**：由资源集合构建器统一创建（`build_*_resources(settings)`）。
2. **持有者唯一**：由 lifespan / 组合层持有，挂在 `app.state`（API 进程）或组合层提供者（Worker 进程）。
3. **访问点唯一**：业务代码经 `deps` 访问器取用，**不直接 import SDK**。

### 6.2 避免模块自行创建重复客户端

| 机制 | 作用 |
|---|---|
| **架构守卫规则五扩展** | 现有规则已把 Redis SDK 的 import 限制在基础设施的 Redis 子包内。本阶段把该规则**从「Redis 一条」扩展为「SDK 归属表」**：PostgreSQL 驱动 / SQLAlchemy / Redis / （未来）aio-pika / pymilvus / minio 各自只能出现在自己的基础设施子包内。新增基础设施时**必须**先在归属表中登记 —— 依赖未落地前该条目留空即可 |
| **依赖注入访问器** | 业务代码只能经 `deps` 取客户端，取不到就是 503，而不是自己造一个 |
| **连接池参数唯一来源** | 连接池大小、超时等**只**来自 `Settings`；代码中不得出现硬编码的池参数常量 |

**守卫的边界**：守卫只管 **import 位置**与**硬编码池参数**；它**不**能证明「没有创建第二个客户端」。后者靠代码评审与「创建点唯一」的纪律保证 —— 架构守卫是**兜底**，不是唯一防线。

### 6.3 访问器的统一错误契约

现有 `get_redis_client` 的做法是正确样板，本阶段**推广到所有访问器**：

- 资源处于 `DISABLED` → `DependencyUnavailableError` → **HTTP 503**（`DEPENDENCY_UNAVAILABLE` / `UPSTREAM_ERROR`）。语义是「服务正常，该依赖在此部署形态下不可用」。
- 资源处于 `RELEASED` → 同样 503，但**理由文本不同**（区分「未配置」与「已释放」）—— 503 相同，诊断信息不同。
- **资源「从未装配」→ HTTP 500**（`INTERNAL_ERROR`）。这是**实施阶段追加**的第三种分支（见偏差表第 10 条）：
  `app.state` 上根本没有编排器登记，说明 `create_app()` 的装配流程没走到该步 ——
  那是**代码缺陷**，不是部署形态，落 500 才对。
  判据与 ADR-0024 D4 的既有口径一致：**「已释放」与「未配置」是 503，「从未装配」是 500**。
- 错误信息**不含**堆栈、连接串、口令（`CLAUDE.md` §4 红线 14；ADR-0021 D2）。

### 6.4 测试实例与应用实例之间的隔离

| 隔离维度 | 做法 |
|---|---|
| **对象隔离** | 每次 `create_app()` 都**新建**一套资源对象；两个应用实例**不共享**连接池、客户端、编排器 |
| **进程隔离** | 每个测试进程自己连测试栈实例（`compose.test.yaml`：`postgres-test` 15432 / `redis-test` 16379），**不连**开发栈 |
| **数据隔离** | PG 逐用例独立临时库 + 事务回滚；Redis 逐用例 key 前缀 + `SCAN` 清理（**不用 `KEYS`**） |
| **生命周期隔离** | 测试用 `LifespanManager` 进入与退出 lifespan，退出时资源必须已释放；测试结束后的资源残留由「释放后状态为 `RELEASED`」的断言守住 |
| **配置隔离** | 测试只读 `EA_TEST_*` 前缀变量；`tests/settings.py` 是**唯一**测试配置入口 |

**隔离的具体落点**：现有 `tests/conftest.py` 的 `app` 夹具是 **session 作用域且不进入 lifespan**（因为不需要外部资源）。本阶段**新增**一个「进入 lifespan 的应用实例」夹具，供需要真实资源的集成测试使用；两套夹具并存，各自的用途明确区分。

---

## 7. 初始化失败与资源清理策略

### 7.1 失败场景与处理

| 场景 | 检测点 | 处理 | 进程结局 |
|---|---|---|---|
| 配置形状非法（连接串格式） | `Settings` 构造期 | 拒绝构造，消息定位到具体环境变量 | 启动失败 |
| 生产环境缺 `EA_DATABASE_URL` | `Settings` 构造期 | 拒绝构造（既有规则） | 启动失败 |
| 资源对象建立失败 | lifespan `start_all` | 逆序释放**已成功建立**的资源 → 上抛原始异常 | 启动失败 |
| 资源建立失败且**先前**资源也已失败 | 同上 | 只释放成功建立的那些（失败者自身不释放） | 启动失败 |
| 关闭阶段某资源释放失败 | lifespan `stop_all` | 记日志（`logger.exception`），继续释放其余 | **正常退出**，退出码不受影响 |
| 运行期首次连接失败 | 业务请求 | 503 + 统一错误信封 | 服务继续运行 |
| 连接池耗尽 | 业务请求 | 驱动超时 → 503 | 服务继续运行 |

### 7.2 部分成功的清理策略（明确规则）

> **规则：只清理「成功建立」的资源。失败的那个资源自身不调用 `stop()`。**

理由：失败资源的 `start()` 可能只完成了一半（部分句柄已分配），此时调用 `stop()` 有两种风险 —— 要么空转（无害但无意义），要么在「半初始化」状态上执行释放逻辑而抛出新的、掩盖真实根因的异常。现有实现与现有测试都遵循这条规则，本阶段**显式固化**它。

释放顺序：**逆序**（后建先释）。当前 PG 与 Redis 之间无依赖关系，但逆序是**通用且安全的**默认 —— 未来的资源（例如「用 Redis 存会话的数据库包装」）必须遵循它。

### 7.3 清理失败不阻断后续清理

编排器逐个资源 `try/except`：**一个资源释放失败，不得阻止其它资源被释放**，也不得把异常抛给调用方。清理阶段的异常**只进日志**。

### 7.4 启动失败后的进程状态

启动失败时进程**直接退出**（不进入服务状态）。此时：
- 已释放的资源**不应**再出现在 `app.state` 上（`app.state` 在 lifespan 内才赋值，失败路径上赋值发生在 `start_all` **之后**，因此失败时 `app.state` 上**不会**留下半初始化引用 —— 这正是现有装配顺序的正确之处，本阶段**保持该顺序不变**：**先 `start_all` 成功，再挂 `app.state`**）。

> ⚠️ 实施要点：现有代码的 `app.state` 赋值在 `start_all()` **之前**（`app.py` 中先赋值 `app.state.database` 等，再 `await manager.start_all()`）。本阶段**需要调整顺序为「先 start 成功，后挂 state」**，使失败路径天然不残留引用。这是一个明确的小改动点。

---

## 8. 测试策略

### 8.1 接缝（seams）—— 优先使用最高层接缝

| 层级 | 接缝 | 用途 |
|---|---|---|
| **最高** | FastAPI lifespan（`create_app()` + `LifespanManager`） | 端到端验证「启动 → 访问 → 关闭 → 资源已释放」 |
| 高 | `ResourceManager` + 可控替身资源 | 顺序、失败回滚、异常隔离（**不 mock 被测对象**，替身是被注入的协作者） |
| 中 | 单个资源（`DatabaseResource` / `RedisResource`） | 状态三态、幂等、释放后拒绝理由 |
| 底 | 真实 PG / Redis（`compose.test.yaml`） | 真实连通与真实释放（**禁止 mock** 基础设施语义） |

### 8.2 测试矩阵

**单元测试**（`tests/unit/`）

| # | 场景 | 断言 |
|---|---|---|
| U1 | 资源按注册顺序建立 | 替身记录到的启动顺序与注册顺序一致 |
| U2 | 释放为逆序 | 释放顺序与启动顺序相反 |
| U3 | 单资源启动失败 | 已启动资源被释放（各 1 次）；**失败资源自身不被释放**（0 次） |
| U4 | 多资源部分成功后失败 | 全部已成功资源都被释放；失败资源不被释放；异常上抛 |
| U5 | 某资源释放抛异常 | 其它资源**仍被释放**；异常**不外泄**；日志记录 |
| U6 | 释放异常后再次释放 | 幂等：不重复释放、不抛异常 |
| U7 | 资源状态三态 | 未配置 → `DISABLED`；启动 → `ACTIVE`；释放 → `RELEASED` |
| U8 | 重复 `start()` | 幂等：不产生第二个引擎 / 第二个客户端 |
| U9 | 状态查询不触发远端 IO | 未配置远端时查询状态仍正常返回 |
| U10 | 编排器注册期校验 | 非 `ManagedResource` 实例注册即被拒 |
| U11 | API 角色资源集合 | 恰好包含 PostgreSQL 与 Redis 两项；**不含**配置占位资源 |
| U12 | Worker 类提供者的资源集合 | 只含 PostgreSQL，**不含** Redis（修正 P2） |
| U13 | 架构守卫：SDK 归属表 | 越位 import 被判失败；未登记的 SDK 导入同样被判失败 |
| U14 | 架构守卫：无硬编码池参数 | 池参数只来自 `Settings` |

**集成测试**（`tests/integration/`）

| # | 场景 | 断言 |
|---|---|---|
| I1 | lifespan 正常进入与退出 | 退出后资源状态为 `RELEASED`；`app.state` 上的引用被清空 |
| I2 | 真实 PostgreSQL | lifespan 内可开会话并执行一次读查询；退出后引擎已 `dispose`（再取会话失败） |
| I3 | 真实 Redis | lifespan 内 `ping()` 成功；退出后客户端已关闭（再 `ping` 抛连接错误） |
| I4 | 多应用实例隔离 | 两个 `create_app()` 实例持有**不同的**资源对象与不同的连接池；释放 A 不影响 B |
| I5 | 释放后经 `deps` 取客户端 | 503 + 统一错误信封；错误**不含**堆栈与凭据；`DISABLED` 与 `RELEASED` 的理由文本**不同** |
| I6 | readiness 反映资源状态 | 资源释放后 readiness 报告不就绪；**不**因外部依赖不可用而报告不就绪（零远端 IO 判定） |
| I7 | liveness 不受影响 | 资源全部不可用时 liveness 仍返回存活 |
| I8 | 测试夹具自身不残留资源 | 用例结束后资源状态为 `RELEASED` |

> **矩阵外的补充用例**（修复轮次新增）：`tests/integration/lifecycle/test_failure_retention_hooks.py`
> 是 **H2 修复本身的回归守卫** —— 它验证的是**测试基础设施**（失败留痕钩子是否真的写进两侧失败集合）
> 的正确性，而非产品行为，因此**不新增**矩阵场景；`tests/unit/test_lifespan.py` 中
> 「释放异常后再次释放」等补充用例则是矩阵内 U6 的**路径补全**，不是新场景。

### 8.3 测试纪律（对齐 `enterprise-backend-testing`）

- **Mock 白名单**：LLM / Embedding、MCP、目标业务系统、外部 HTTP、时间。
- **Mock 黑名单**：PostgreSQL 事务与约束、Redis Pub/Sub、RabbitMQ ACK/NACK/requeue/DLQ、LangGraph Checkpointer、真实权限与审批链。
  - 本阶段涉及 PostgreSQL / Redis 的**连通与释放语义** —— **必须**打真实测试实例，**不得** mock。
  - 单元测试里使用的「可控替身资源」**不是**对被测对象的 mock，而是**注入的协作者** —— 被测对象（`ResourceManager`）的逻辑（顺序、失败处理）被完整执行。
- **层级 / 类别标记**：层标记唯一（`unit` / `integration`），类别标记可叠加（`contract` / `security` / `slow` / `database`）。
- **最小充分测试集**：本阶段只跑与改动直接相关的用例（`tests/unit/test_lifespan.py`、新增的生命周期单元测试、架构守卫测试、`tests/integration/api/`、`tests/integration/database/`、`tests/integration/redis/` 的相关子集）。**不跑全量回归**；报告里未实际执行的段落写「未跑」，不得写成「通过」。
  - **补充说明（实施阶段回写）**：本阶段的**基线要求**是最小充分测试集；
    实际执行中**额外**跑了 `uv run pytest tests/unit tests/integration -q`（修复轮次后 1927 passed, 7 skipped）。
    这**不是**把「不跑全量回归」推翻，而是**在基线之上多做了一件已记录的事**——
    理由：本阶段触及了**架构守卫**（规则五数据化、新增规则八），
    守卫的判定范围覆盖**整个 `src/` + `apps/`**，单元测试集无法证明守卫改动没误伤其它模块，
    因此在交付前跑了一次 `unit + integration` 全集作为**兜底验证**。
    **代价**：该次运行约 **1 分钟**（真实 PostgreSQL / Redis 测试实例在场）——
    代价可控，且这是本阶段的**最后一次**全量运行。
    该次运行的结果已如实记入「实施结果（回写）」的测试表。
    **纪律不变**：最小充分测试集**始终**是必跑项；全量回归是**可选的额外确认**，
    不得反过来把「跑全量」当作「可以不跑最小集」的借口；
    后续小改动默认**只跑**最小充分测试集。
- **隔离**：Redis 逐用例 key 前缀 + `SCAN` 清理；PG 逐用例临时库 + 事务回滚；失败用例保留现场并输出脱敏清理命令。

### 8.4 先例

- `tests/unit/test_lifespan.py` —— 生命周期语义的既有测试，**本阶段在其基础上扩展**，不另起炉灶。
- `tests/integration/api/test_redis_dependency.py` —— 「未启用 → 503 + 信封形状 + 无堆栈凭据」的既有契约测试，**本阶段为 PostgreSQL 与「已释放」态补齐同构用例**。
- `tests/unit/test_architecture_imports.py` —— 架构守卫的既有写法，SDK 归属表按同风格扩展。

---

## 9. 验收标准

**资源契约**

- [ ] 所有基础设施资源实现同一份生命周期契约，且该契约**由基础设施层定义**（Infrastructure 层显式实现，不再依赖鸭子类型）。
- [ ] `start()` 幂等；重复调用不产生第二个连接池 / 客户端。
- [ ] `stop()` 幂等；先清引用再释放；释放失败向上抛、不吞异常。
- [ ] 资源状态三态（`DISABLED` / `ACTIVE` / `RELEASED`）语义统一，状态查询**不触发远端 IO**。
- [ ] 释放后经 `deps` 取用得到 503，且理由能区分「未配置」与「已释放」。

**编排与失败处理**

- [ ] 资源按注册顺序建立、逆序释放。
- [ ] 启动失败 → 已成功建立的资源被清理，**失败资源自身不被清理**，异常上抛，进程启动失败。
- [ ] 释放异常 → 记日志、继续释放其余资源、不外泄异常、进程正常退出。
- [ ] lifespan 装配顺序为「**先 `start_all` 成功，后挂 `app.state`**」；启动失败路径不残留 `app.state` 引用。
- [ ] 关闭后 `app.state` 上的资源引用被清空。

**进程角色与隔离**

- [ ] API 角色的资源集合恰好为 PostgreSQL + Redis（不含配置占位资源）。
- [ ] Worker 类提供者的资源集合**只含** PostgreSQL，**不**顺带建立 Redis。
- [ ] 两个应用实例持有**不同的**资源对象与连接池；释放其一不影响其二。

**访问与架构守卫**

- [ ] 业务代码取客户端**只**经 `deps` 访问器；`app.state` 上只挂资源本体。
- [ ] 架构守卫规则五扩展为 SDK 归属表；越位 import 与未登记 SDK 导入均被判失败。
- [ ] 连接池参数只来自 `Settings`，代码中无硬编码池参数。
- [ ] **未新增任何第三方依赖**；生产依赖集合与 Phase 0.5F-01 一致。
- [ ] **未修改数据库结构**（本阶段无 SQL 变更）。

**探针**

- [ ] liveness 保持零依赖注入，外部资源全部不可用时仍报告存活。
- [ ] readiness 反映资源状态（零远端 IO），响应**形状**不变。

**测试**

- [ ] 第 8.2 节的单元与集成用例全部实现并通过（**实际执行并如实报告**）。
- [ ] 未跑的全量回归在报告中明确标注「未跑」。

---

## 10. 明确不在本次范围内的内容

| # | 不做 | 理由 |
|---|---|---|
| 1 | RabbitMQ 客户端与连接管理实现 | SDK 依赖未落地；属 Phase 2 Worker 范围。本阶段只定契约（第 4.2 节） |
| 2 | Milvus 客户端实现 | 属 Phase 5 RAG 范围；依赖未落地 |
| 3 | MinIO 客户端实现 | 属 Phase 5 RAG 范围；依赖未落地 |
| 4 | 引入 `aio-pika` / `pymilvus` / `minio` 等依赖 | minimal 生产依赖策略；本阶段不需要 |
| 5 | 新增 RabbitMQ / Milvus / MinIO 的配置项与 `.env.example` 条目 | 与对应客户端同阶段落地，避免「配置存在但无实现」 |
| 6 | 自动重连、熔断、指数退避、分布式故障恢复 | 基线与既有 ADR 未要求；属生产化阶段 |
| 7 | 关闭阶段的重试与超时上限 | 释放失败只记录日志即可满足当前需求；超时上限随 Worker 落地（Phase 2）一并决策 |
| 8 | Agent Runtime、LangGraph 工作流、Session / Task | 超出本阶段 |
| 9 | RAG 检索流程 | 超出本阶段 |
| 10 | 业务级连接管理（业务侧自建连接池、ORM Session 生命周期下沉到业务） | 违反「唯一创建点」原则 |
| 11 | 分布式连接池 / 连接代理（如 PgBouncer） | 部署形态问题，不是代码问题 |
| 12 | 动态配置中心 / 配置热更新 | 属 Phase 6 |
| 13 | 新增基础设施服务（新部署中间件） | 本阶段不新增服务 |
| 14 | 业务规则、审批链、权限判定 | 属 Phase 1 / Phase 4 |
| 15 | 数据库表结构变更 | 本阶段无数据模型变化 |
| 16 | 缓存策略（Redis 缓存封装）、Pub/Sub、Stream、限流 | Redis 的**业务语义**属后续阶段；本阶段只管生命周期 |
| 17 | 资源使用量指标（连接数、命中率）暴露到监控 | 属 Phase 7 生产化；本阶段只提供状态查询这一最小接口 |
| 18 | Worker 进程入口与角色资源集合的最终决策 | 属 Phase 2；本阶段只落地 API 角色，并固定「角色 → 资源集合」的机制 |

---

## 11. 实施影响面（供拆票参考，本阶段不拆）

> 仅列出会被触及的模块，**不**在此处给出文件级施工单。

| 模块 | 变化性质 |
|---|---|
| 基础设施层（新增生命周期契约模块） | **新增**：生命周期协议与编排器从 Application 层下沉至此 |
| 基础设施层 · 数据库 | 调整：`start()` 幂等、`stop()` 释放形状对齐、状态三态 |
| 基础设施层 · Redis | 调整：状态三态（现有「未配置 / 已释放」语义已接近，需统一到三态命名） |
| Application 层 · API lifespan | 简化：不再定义协议与编排器，只负责装配；`app.state` 赋值移到 `start_all` 之后 |
| Application 层 · 依赖注入 | 扩展：访问器统一 `DISABLED` / `RELEASED` 的 503 语义 |
| Application 层 · 健康探针 | 调整：readiness 判定内容（形状不变） |
| 组合层 · 装配 | 调整：Worker 类提供者只请求 PostgreSQL 资源 |
| 架构守卫 | 扩展：规则五 → SDK 归属表；新增「无硬编码池参数」判定 |
| 测试 | 扩展：生命周期单元测试、真实 PG/Redis 生命周期集成测试、多实例隔离用例、进入 lifespan 的应用夹具 |

---

## 12. Further Notes

- **本规格不新增 ADR**：所有决策都是 ADR-0020 / 0021 / 0022 / 0024 的具体化与补齐，符合「不新增大量 ADR、审计报告或决策文档」的约束。若实施中出现「基础设施层反向依赖」等结构性调整，再按编号约定单独记录。
- **与既有 ADR 的一致性**：惰性连接原则沿用 ADR-0022 D3 / ADR-0024 D3；liveness 零依赖沿用 ADR-0021 D1 与 ADR-0024 D7；错误信封与 503 语义沿用 ADR-0021 D2；配置唯一入口沿用 ADR-0020 / Phase 0.5F-01。
  - **唯一需要修订的既有 ADR**：ADR-0022 D3 与 ADR-0024 D4 原写作「登记进 `application/api/lifespan.py` 的 `build_resources()`」——
    资源集合构建入口随编排器一并**下沉**到 `infrastructure/resource_sets.py` 后该路径失效。
    **两条 ADR 的决策内容本身不变**（登记 `ManagedResource`、惰性建连、生产缺配置拒绝启动），
    已在 ADR-0022 D3 / ADR-0024 D4 内以「修订」字段就地标注（沿用 ADR-0024 的既有修订格式）。
    除这两处**路径引用**外，与既有 ADR 无冲突。
- **回写约定**：实施完成后，按既有阶段文档惯例在本文件末尾追加「实施结果（回写）」小节，记录实际落地的模块、实际执行的测试与其结果。
- **下一阶段衔接**：Phase 0.6-01 落地后，Phase 2（Runtime 与异步执行）可以直接复用「角色 → 资源集合」机制新增 `agent_worker` 角色，只需新增一个构建函数，不需要改动编排器。

---

## 实施结果（回写）

> 本段由实施者回写，如实记录**实际跑了什么**、**结果如何**、**未跑什么**
> （`CLAUDE.md` §6.4：未实际执行的测试必须写明「未跑」，不得写成「通过」）。

### 落地产物

| 层 | 产物 |
|---|---|
| 基础设施 · 生命周期 | `infrastructure/lifecycle.py`（`ManagedResource` 协议 + `ResourceState` 三态 + `ResourceManager` 编排器）—— **由应用层下沉**（原 `application/api/lifespan.py` 已删除，应用层只保留 FastAPI 装配职责） |
| 基础设施 · 资源集合 | `infrastructure/resource_sets.py`（`build_resources(role, settings)` 唯一入口；`ProcessRole` 枚举定义 `api` / `worker` 两个角色；`find_resource` 通用查找 + `find_database_resource` / `find_redis_resource`） |
| 基础设施 · 资源实现 | `database/resource.py`、`redis/resource.py` 改为**显式继承** `ManagedResource`；`start()` 幂等、`stop()` 幂等且先清引用、状态三态 |
| 基础设施 · 未来契约 | `infrastructure/future_contracts.py`（`ResourceContract` 契约表：RabbitMQ / Milvus / MinIO 三类接入契约，**只定义不实现**） |
| 接入层 · 应用工厂 | `application/api/app.py` 的 lifespan：按角色取资源 → `start_all()` **成功后才挂** `app.state` → 关闭时逆序 `stop` 并**清空** `app.state.database` / `app.state.redis`（**保留** `app.state.resources`） |
| 接入层 · 依赖注入 | `application/api/deps.py`：`DISABLED` / `RELEASED` 统一落 **503**（`DEPENDENCY_UNAVAILABLE`）且**理由文本可区分**；装配异常落 500 |
| 接入层 · 健康探针 | `application/api/routers/health.py`：readiness 反映**资源状态**（内存态，**零远端 IO**）；只有**失败**的资源出现在 `checks` 里；liveness 不变 |
| 组合层 | `apps/assembly.py` 的 `DatabaseSessionProvider` 改为只请求 **Worker 角色**资源（只含 PostgreSQL，**不顺带建 Redis**） |
| 架构守卫 | `tests/unit/test_architecture_imports.py` 规则五**数据化**：SDK 归属表；预留条目**由未来资源契约派生**（单一来源）；新增规则八「连接池参数不得硬编码」 |
| 测试资产 | `tests/unit/test_lifespan.py`（扩展）、`tests/unit/test_future_resource_contracts.py`（新增）、`tests/integration/api/test_resource_dependency.py`（新增）、`tests/integration/api/test_readiness_resource_state.py`（新增）、`tests/integration/lifecycle/`（新增包：真实 PG + 真实 Redis 生命周期与多实例隔离）、`tests/integration/lifecycle/test_failure_retention_hooks.py`（失败留痕钩子的回归守卫） |

**未落地**（按规格 §10 的范围约束刻意不做）：RabbitMQ / Milvus / MinIO 客户端、
其 SDK 依赖、其配置项与 `.env.example` 条目、测试栈实例；Redis 业务语义
（缓存 / Pub/Sub / Stream / 限流）；Worker 进程入口；数据库结构变更。

### 实际执行的测试

| 命令 | 结果 |
|---|---|
| `uv run pytest tests/unit/test_lifespan.py tests/unit/test_architecture_imports.py tests/unit/test_future_resource_contracts.py -q --no-cov` | **123 passed** |
| `uv run pytest tests/integration/api/test_resource_dependency.py tests/integration/api/test_readiness_resource_state.py tests/integration/lifecycle -q --no-cov` | **30 passed**（`tests/integration/lifecycle/` 对**真实** PostgreSQL 与**真实** Redis 测试实例） |
| `uv run pytest tests/unit -q --no-cov` | **785 passed, 4 skipped** |
| `uv run pytest tests/integration -q --no-cov` | **1142 passed, 3 skipped** |
| `uv run pytest tests/unit tests/integration -q --no-cov` | **1927 passed, 7 skipped**（7 项 skip 均为既有项：4 项 ORM CHECK 约束断言、3 项「未授权在非本机实例执行破坏性脚本」，与本阶段无关） |
| `uv run ruff check .` | 通过 |
| `uv run mypy` | 通过（149 个源文件无告警） |

**未跑**：`pytest tests/` 全目录（含 `tests/e2e/` 与 `tests/load/` —— 这两个目录
当前**只有空 `__init__.py`，无对应用例**）；`pytest --cov` 全量覆盖率报告
（本阶段无新增覆盖率阈值要求）。

### 与规格的偏差（均已在票面内裁决并落档）

| # | 规格写法 | 实际落地 | 原因 |
|---|---|---|---|
| 1 | §7.4 注：「实施要点：现有代码的 `app.state` 赋值在 `start_all()` **之前**……本阶段需要调整顺序」 | **已按规格调整**为「先 `start_all()` 成功、后挂 `app.state`」 | —（无偏差，照规格实施） |
| 2 | §5.3：「资源释放后，`app.state` 上对应的引用被清空」 | 引用**被清空**（`app.state.database` / `app.state.redis` 置 `None`），但**编排器登记 `app.state.resources` 保留** | 二者**必须并存**才满足 §6.3：清空引用是「不再交出半开客户端」，保留登记才能让访问器区分「已释放」（503）与「从未装配」（500）。二者不矛盾 |
| 3 | §8.2 I2：「退出后引擎已 `dispose`（再取会话失败）」 | 断言改为**服务端连接数归零**（`pg_stat_activity`），**不**断言「旧引擎连不上」 | SQLAlchemy 的 `dispose()` 只是归还并清空池，**引擎对象仍能再次建连**（SQLAlchemy 既定语义）——「旧引擎连不上」不是本工程能承诺的性质。能承诺的是「资源不再交出会话工厂」+「连接真的被释放」，两者都断言了 |
| 4 | §8.2 I3：「退出后客户端已关闭（再 `ping` 抛连接错误）」 | 断言改为**服务端 `connected_clients` 回到基线** | redis-py 6.4 的 `disconnect()` **不**清空 `_available_connections` 列表，客户端对象再次 `ping()` 会**重连**而非抛错 —— 同样是「本地句柄状态 ≠ 连接真的没了」，以服务端计数为准 |
| 5 | §8.2 I4：「释放 A 不影响 B」 | 测试改为「乙在外、甲在内」的**嵌套** lifespan | 同一应用实例的 lifespan **不可重入**：重复进入会再建一套资源、退出时释放旧的，得到的是假生命周期轨迹。故改为嵌套，释放内层（甲）后验证外层（乙）照常可用 |
| 6 | §6.2 守卫边界：「新增基础设施时必须先在归属表中登记 —— 依赖未落地前该条目**留空**即可」 | 预留条目**由 `future_contracts.py` 派生**（`已落地=False`） | 「留空」与「派生」择一即可满足「必须先登记」；派生保证契约改了归属路径而守卫表**不会漂移**，并新增一条断言校验二者一一对应（SDK 名**与**归属路径都校验） |
| 7 | §4.2「未来资源的接入契约」：写在规格表格里 | 固化为**代码里的契约表** `infrastructure/future_contracts.py` | 票 #70 的实施目标就是「从文档里的约定变成仓库里可执行的扩展点」—— 文档不被评审门禁拦住，代码可以 |
| 8 | §5.2 角色表列出 `agent_worker` / `tool_worker` / `rag_worker` / `scheduler` / `maintenance_worker` | 只落地 `api` 与 `worker` **两个**角色 | 规格 §5.2 自身写明 Worker 角色「**待 Phase 2 决策**」—— Phase 2 只需新增构建函数，不改编排器。`worker` 角色是这些 Worker 的**共同最小集**（只含 PG） |
| 9 | §3.1「协议形状（语义以散文约定，形状保持最小）」只列 `start()` / `stop()` / 状态查询 | **追加 `name` 属性**（稳定标识，如 `"database"`），并在协议上一律声明 `@abstractmethod` | 就绪报告与诊断日志需要一个**稳定标识**指称资源，而 `type(resource).__name__` 是**实现类名**（随重构变化、不同实现不统一），不适合作为对外契约。`@abstractmethod` 则让「显式继承本协议就必须实现全部成员」由编译器与运行期共同守护 —— 只写 `...` 的协议体对显式继承**没有约束力**（漏实现的方法会静默继承成 `None`，调用即 `TypeError`）。协议**语义**（start/stop/状态三态）未变 |
| 10 | §6.3 访问器错误契约只列 `DISABLED` → 503、`RELEASED` → 503 | **追加第三分支：「从未装配」→ 500**（`INTERNAL_ERROR`） | `app.state` 上根本没有编排器登记 ⇒ `create_app()` 的装配流程没走到该步 —— 那是**代码缺陷**而非部署形态，落 500 才对。判据与 ADR-0024 D4 的既有口径一致（「已释放」与「未配置」是 503，「从未装配」是 500）。503 / 500 的既有分支未变 |
| 11 | §5.2「引入「角色 → 资源集合」的映射」未规定表示形式 | 角色用 **`ProcessRole`（`StrEnum`）** 表示（`ProcessRole.API` / `ProcessRole.WORKER`），`build_resources()` 仍接受等值字符串 | 角色是**领域概念**而非任意文本 —— 裸字符串让「拼错角色名」与「角色不存在」在运行期难以区分，也让「哪些角色合法」这一事实散落到调用点。`StrEnum` 保证与字符串等价，既有按字符串调用**不受影响** |
| 12 | §6.1「创建点唯一」只约束创建行为 | 资源**查找**逻辑也收敛到唯一实现：`lifecycle.find_resource(resources, 类型)`，`find_database_resource` / `find_redis_resource` 与接入层 `deps._resolve_resource` **共用**它 | 原先三处各写一遍 `isinstance` 扫描 —— 同一段逻辑在多处重复，改一处漏两处的典型温床。合并不改变任何对外行为。**通用查找放在生命周期模块**（它只依赖 `ManagedResource` 协议，与「角色 → 资源集合」无关）—— 放在资源构建模块会让接入层为了一个通用查找而依赖整个构建模块 |
| 13 | §5.2「引入「角色 → 资源集合」的映射」未规定映射表的**公开程度**与命名 | 映射表命名为 `ROLE_RESOURCE_BUILDERS` 并**列入 `__all__`**（原为模块内中文名 `角色资源集合构建器`） | 映射表是**角色与资源集合之间的事实** —— 组合层与接入层需要能查「有哪些合法角色、每个角色带哪些资源」，公开化让这份事实只有一处可查；同时它是**注册表**，新增角色必须先在此登记，公开可检验。公开化不改变任何既有行为（此前无外部调用方） |

### 遗留 / 挂账

- **`app.state.resources` 保留**：编排器登记在应用关闭后仍留着（这是 §6.3 区分
  503 / 500 的依据），但**资源本体已释放** —— 登记是「曾建立过」的记录，
  不是可用的句柄。
- **就绪报告只列失败项**：readiness 的 `checks` 数组里，只有**已释放**的资源
  会作为 `failed` 出现；`ACTIVE` 资源不出现（保持 Phase 0.5D-01 探针契约
  「`checks == ["configuration"]`」不变）。**未启用**的可选资源**不**作为
  不就绪的硬条件。
- **`worker` 角色尚未有进程入口**：`apps/agent_worker/` 等属 Phase 2。
- **`EA_ALLOW_REMOTE_HOSTS` 的 CIDR / 网段粒度**仍挂账（沿自 Phase 0.5F-01，
  与本阶段无关）。

### 验收审查后的修复轮次（2026-12-04）

模块级验收审查发现 **15 项**待处理问题（2 项硬伤 + 5 项覆盖缺口 +
3 项偏差未登记 + 5 项健壮性/风格），已**逐项修复**。本轮**未新增功能**，
只补覆盖、补登记、修健壮性 —— 修复本身也记在偏差表里（见上表第 9～13 条）。
下表按**问题类别**归并成若干行，一行可能对应多项问题。

| 类别 | 问题 | 修复 |
|---|---|---|
| 硬伤 | ADR-0022 D3 / ADR-0024 D4 指向已删除的 `application/api/lifespan.py`；规格 §12 的「与既有 ADR 无冲突」断言为假 | 两条 ADR 就地加「修订」字段；规格 §12 改为「除两处**路径引用**外无冲突」并说明修订内容；`CLAUDE.md` 的 Phase 0.5D-01 段落同步刷新 |
| 硬伤 | 生命周期目录的失败钩子**只生效 Redis 一侧** → PG 临时库在失败时被静默删除 | 改为在生命周期 conftest **本地定义包装钩子**，显式写进两侧的失败集合；两侧 `pytest_sessionfinish` 加**幂等保护**；新增 `test_failure_retention_hooks.py` 作回归守卫 |
| 覆盖 | U1/U2 未断言**全局调用顺序**（各自列表拼接 ≠ 全局顺序）；U5 未断言释放失败**日志**；U6 未覆盖重复释放（**正常**释放后再释放）；U8 未覆盖重复启动；U4 未覆盖「多成功 + 1 失败」 | 逐条补齐（`_假资源` 支持**共享流水**以断言全局顺序） |
| 覆盖 | U6 还缺「**释放抛异常**后再释放」这条路径（`pop()` 先于 `await stop()` 的时序无人守护）；I8 缺「夹具 teardown 后资源状态为 `RELEASED`」的断言 | 补 `test_释放异常后再次释放仍是空操作`（单元）；I8 的断言放进 `生命周期应用` **夹具自身**的 teardown 段 —— pytest **先终结依赖者再终结被依赖者**，依赖它的其它夹具**观察不到**释放后的状态，只有夹具自己知道 |
| 覆盖 | §6.3「从未装配 → 500」只断言 `code != "DEPENDENCY_UNAVAILABLE"`，未断言**具体**错误码 | 收紧为 `code == "INTERNAL_ERROR"` 且 `category == "INTERNAL_ERROR"` |
| 偏差 | `name` 属性、「从未装配 → 500」分支未登记 | 补入偏差表第 9、10 条，并在 §3.1 / §6.3 正文同步说明；另补第 11～13 条（`ProcessRole` / 查找收敛 / 映射表公开化） |
| 偏差 | 规格 §8.3「不跑全量回归」与回写记录的全量运行矛盾 | §8.3 补充说明：最小充分测试集**始终**必跑，全量是**可选的额外确认**（本次因架构守卫改动覆盖面广而额外跑了） |
| 健壮性 | `ManagedResource` 协议的成员只是 `...` → 显式继承无约束力（漏实现会静默继承成 `None`） | 四个成员一律 `@abstractmethod` |
| 健壮性 | 资源查找逻辑在 `deps` 与 `resource_sets` 各写一遍 | 收敛为唯一实现 `find_resource(resources, 类型)`，三处共用 |
| 风格 | 生产代码用中文标识符；进程角色用裸字符串 | 标识符改英文；角色改 `ProcessRole`（`StrEnum`，与字符串等价，不破坏既有调用） |
| 健壮性 | 就绪探针的「`DISABLED` 一律豁免」与 §5.2 的「PostgreSQL 必需」读起来矛盾 | §5.4 与 `health.py` 文档串明确：**豁免只对可选依赖成立**，必需依赖由**启动期配置校验**兑现（生产缺 `EA_DATABASE_URL` 直接拒绝启动） |

### 双轴复审后的第二轮修复（2026-12-04）

对本轮改动做**双轴复审**（Standards 轴 / Spec 轴各一个子代理）后，又发现并修复：

| 类别 | 问题 | 修复 |
|---|---|---|
| **缺陷** | I8 的夹具断言是**死代码** —— 退出 lifespan 时应用的 `finally` 已把 `app.state` 上的引用置空，夹具再从 `app.state` 取只剩 `None`，「资源是否已释放」那条断言从未执行 | 在 `async with` **内部**先抓住资源引用，退出后再对**抓到的引用**断言 `RELEASED`；`app.state` 被清空的断言保持原样 |
| 覆盖 | 失败留痕守卫是**手工驱动钩子函数体**（`next(gen)` / `gen.send(...)`），绕过了 pytest 的插件注册与派发 —— 挡不住「钩子因同名覆盖而**从未被 pytest 调用**」这类真正的 H2 回归形态 | 补一条**子进程真跑 pytest** 的守卫：临时工程里用 `pytest_plugins = ['tests.integration.lifecycle.conftest']` 注册插件 → 跑一个故意失败的用例 → 断言**数据库侧失败集合**确实收到了记录。已用「故意写坏钩子」验证过该守卫**会失败**（有鉴别力） |
| 结构 | 通用查找 `find_resource` 放在**资源构建模块** —— 接入层为了一个通用查找而依赖整个构建模块（Feature Envy） | 下沉到 `lifecycle.py`（它只依赖 `ManagedResource` 协议，与「角色 → 资源集合」无关）；`deps.py` 改从生命周期模块 import |
| 收敛 | `build_resources()` 的未知角色分支绕了一圈（`try` → `None` → `get` → `None`） | 直接在 `except` 里抛领域错误（并列出已知角色） |
| 断言 | §6.3「从未装配 → 500」只断言 `code != "DEPENDENCY_UNAVAILABLE"` | 收紧为 `code == "INTERNAL_ERROR"` 且 `category == "INTERNAL_ERROR"` |
| 文档 | 规格 §3.2 把 `isinstance` 校验说成「注册时即刻校验」，但 `runtime_checkable` Protocol 的 `isinstance` **只校验成员是否存在** | 补口径说明：`isinstance` 拦「完全不是资源」的对象，契约**完整性**由「显式继承 + `@abstractmethod`」保证（mypy + 运行期） |
| 文档 | 「修复轮次」小节自称「8 项问题」，括号内各项合计 15；且「偏差」行只声明补第 9、10 条 | 改为 15 项、下表按类别归并；偏差补登记到第 13 条（`ROLE_RESOURCE_BUILDERS` 公开化） |
| 分层 | `test_failure_retention_hooks.py` 标 `integration` 但不连 PG / Redis | **保留** `integration`：它要 import 两侧 conftest，而 `tests/integration/database/conftest.py` **顶层** `import psycopg`（属 **integration 依赖组**）—— 放进 `tests/unit/` 会让 CI ② 无依赖阶段**收集期就 ImportError**。已在文件头写明理由 |

**本轮额外修复的两处实现细节**（审查时顺带发现）：

- 编排器的失败日志原先用 `type(resource).__name__`（**实现类名**），
  改为 `resource.name`（**稳定标识**）—— 与新增的 `name` 契约成员一致，
  排障时能直接对上就绪报告里的资源名。
- `build_resources()` 对未知角色的报错信息原为固定文案，改为列出**已知角色**
  （`ProcessRole` 化之后才知道有哪些）。
