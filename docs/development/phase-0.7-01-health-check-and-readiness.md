# Phase 0.7-01 —— 应用健康检查与基础设施就绪状态管理 Spec

> 状态：**已实施**（2026-12-04）—— 实施结果见文末「实施结果（回写）」小节。
> 关联阶段：Phase 0.4B（FastAPI 应用骨架）、Phase 0.5B（数据库访问基础层）、Phase 0.5D-01（Redis 客户端）、Phase 0.5E-01（请求上下文与中间件）、Phase 0.5F-01（统一配置管理）、Phase 0.6-01（基础设施资源生命周期）。
> 关联 ADR：ADR-0020（应用骨架）、ADR-0021（骨架补充裁决，探针路径与错误信封）、ADR-0022（数据库访问基础层）、ADR-0024（Redis 客户端与健康检查归属）、ADR-0025（**本阶段新增**：健康检查三层模型与依赖分级，见 §13.3）。
>
> **章节索引**：§1 背景与目标 · §2 当前工程实现现状 · §3 用户故事 · §4 Liveness 设计 · §5 Readiness 设计 · §6 基础设施健康检查策略 · §7 健康状态管理 · §8 HTTP 接口设计 · §9 Docker Compose 集成 · §10 测试策略 · §11 验收标准 · §12 明确不在本次范围内的内容 · §13 实施决策清单 · §14 交付物清单 · §15 Further Notes。

---

## 1. 背景与目标

### 1.1 问题陈述（用户视角）

运维需要在部署 Enterprise Agent 时回答三个问题，而当前工程一个都答不全：

1. **「这个进程还活着吗？」** —— 当前 `/health/live` 只回一句 `alive`，不看任何东西。这部分其实是对的（ADR-0024 D7 已确立：外部依赖故障绝不影响 liveness），但它**没有区分「正在启动」「正常运行」「正在关闭」「已经关闭」**四种进程状态 —— 排障时看到 `alive` 无法区分「刚起来还没连上库」和「正在优雅停机」。
2. **「这个进程现在能接流量吗？」** —— 当前 `/health/ready` 的判定只看**内存态资源状态**（`ACTIVE` / `RELEASED`），**零远端 IO**（Phase 0.6-01 §5.4）。结果是：PostgreSQL 进程还在、连接串配了、连接池对象建好了，但**数据库服务本身已经挂了**，就绪探针依然回答 `ready` —— 编排系统据此把流量打进来，然后每个业务请求都以 503 收场。排障的人只能在业务错误日志里反推「库挂了」，而不是在探针上直接看到。
3. **「各个外部依赖各自怎么样？」** —— Redis 挂了（它是可选依赖，不影响就绪）、RabbitMQ / Milvus / MinIO 将来接入后各自怎么探，**当前没有任何统一口径**：是各写一套 `try/except`、还是复用连接池、要不要写业务数据、超时怎么定 —— 这些问题留到接入那天会被重新发明一遍。

从用户（运维 / 编排系统 / 排障的开发者）视角，这三个问题的现状是：**能回答「进程活着」，回答不了「能不能接流量」，更回答不了「依赖各自怎么样」**。

### 1.2 目标

1. **分层健康模型**：把「进程是否活着」「能否接流量」「各依赖状态如何」拆成三层**互不越界**的语义 —— liveness 恒定成功，readiness 承担流量闸门，依赖探测结果承担诊断。
2. **依赖分级**：明确区分**关键依赖**（探测失败 → 不就绪 → 503）与**可选依赖**（探测失败 → 不影响就绪，仅在响应中可见）。分级依据来自基线 §13 的定位，不是拍脑袋。
3. **统一探测契约**：所有基础设施用同一套「轻量、只读、有超时、不新建客户端连接」的探测方式；具体检查手段**按组件特性差异化**（不强行统一），且**与业务写入完全隔离**。
4. **探测结果可缓存、并发可合并**：健康检查不成为外部依赖的压力源，也不因并发探针请求而放大远端往返。
5. **进程生命周期显式化**：启动中 / 就绪 / 关闭中 / 已关闭四态可见，就绪判定不再把「还没初始化完」误报为「就绪」。
6. **不泄露敏感信息**：健康检查响应与日志都不出现连接串、口令、主机地址、异常原文。

### 1.3 目标之外（本阶段不做）

见 §12。

---

## 2. 当前工程实现现状

> 全部以当前仓库代码为准核对过。

### 2.1 现有健康探针

| 项 | 现状 |
|---|---|
| 规范路径 | `/health/live`（存活）、`/health/ready`（就绪）—— ADR-0021 D1 |
| 弃用别名 | `/healthz`、`/readyz`（`include_in_schema=False`，不进 OpenAPI） |
| 前缀 | 由 `Settings.health_prefix`（默认 `/health`）决定，探针**不在** `/api/v1` 之下 |
| liveness 判定 | 恒定成功；**不注入配置、不访问任何外部依赖**；响应 `{"status":"alive","app":...,"version":...}` |
| readiness 判定 | `configuration` 存在 **且** 无已释放资源 → 就绪；**零远端 IO**（只看内存态资源状态） |
| readiness 响应 | `{"status":"ready"/"not_ready","environment":...,"checks":[{"name","status"}]}`；失败项才进 `checks` |
| 状态码 | 就绪 200 / 不就绪 503 |
| 敏感信息 | 响应只含状态与依赖名称，不含连接串、口令（已有单测断言） |

**实现位置**：接入层健康路由模块（`application/api/routers/health.py`，路由 + 别名路由）。

### 2.2 现有资源生命周期与可复用资产

| 资产 | 位置 | 可复用点 |
|---|---|---|
| `ManagedResource` 协议 | 基础设施层生命周期模块 | `name` / `state` / `start` / `stop` |
| `ResourceState` 三态 | 同上 | `DISABLED` / `ACTIVE` / `RELEASED` |
| `ResourceManager` | 同上 | 启动失败逆序释放、释放异常隔离 |
| `DatabaseResource` | 基础设施层数据库模块 | 持 `AsyncEngine`（连接池）、`pool_pre_ping=True`、`redacted_url()` |
| `RedisResource` | 基础设施层 Redis 模块 | 持原生 `redis.asyncio.Redis` 客户端、**已有 `ping()` 方法** |
| `create_app` lifespan | 接入层应用工厂 | 资源建立 → 挂 `app.state` → `yield` → 释放 |
| 依赖注入 | 接入层依赖模块 | `get_settings` / `get_database_resource` / `get_redis_resource` / `get_redis_client` |
| 脱敏契约 | 基础设施层脱敏模块 | `redact_connection_url` / `redacted_view` |

### 2.3 尚未存在的资源

RabbitMQ / Milvus / MinIO / Langfuse **连客户端都没有**（SDK 不在生产依赖、无模块、无配置项、无测试实例）—— Phase 0.6-01 只产出了**接入契约**（`infrastructure/future_contracts.py`）。

结论：**本阶段不可能为这三者编写可运行的探测实现**（无客户端可探）。本阶段对它们只产出**检查方式评估与统一契约条款**（§6.3 / §13.2），实施推迟到各自模块落地时。

### 2.4 现有测试设施与先例

| 资产 | 位置 | 覆盖 |
|---|---|---|
| 探针单测 | `tests/unit/test_health_endpoints.py` | 存活 / 就绪语义、别名、**响应不含敏感信息** |
| 就绪 × 资源状态集成测试 | `tests/integration/api/test_readiness_resource_state.py` | 资源释放 → 503；未启用的可选资源不影响就绪；**外部依赖不可达时判定不变**；响应结构断言 |
| 生命周期集成测试 | `tests/integration/lifecycle/` | 真实 PG + 真实 Redis 的启停、连接数归零 |
| Redis 集成测试 | `tests/integration/redis/` | 独立 `redis-test` 实例（16379）、逐用例 key 前缀 |
| 数据库集成测试 | `tests/integration/database/` | 会话级独立临时库 + 逐用例事务回滚 |
| 架构守卫 | `tests/unit/test_architecture_imports.py` | 规则一（业务包不得直连驱动）、规则二（基础设施不得反向依赖业务层）、规则五（**SDK 归属唯一**，数据化）、规则七（禁直读环境变量）、规则八（连接池参数不得硬编码） |
| 配置一致性 | `tests/unit/test_config_consistency.py` | 模板 ↔ 模型**双向**对齐；机密字段逐个断言 |
| Docker 栈 | `deploy/compose/compose.yaml`（开发）、`compose.test.yaml`（测试） | 五个基础设施服务**各自都有 `healthcheck`**，但**没有任何应用容器** |

### 2.5 现状问题小结

| # | 问题 | 影响 |
|---|---|---|
| P1 | readiness **零远端 IO** —— 数据库实际不可用时仍报 `ready` | 编排系统把流量打进一个注定 503 的进程 |
| P2 | 没有进程生命周期状态 —— 「未初始化完成」与「正常运行」都报 `ready` | 启动窗口内的流量打进来必然失败 |
| P3 | 依赖没有关键 / 可选分级 | 不知道「哪个依赖挂了必须摘流量」 |
| P4 | 没有统一探测契约 —— 每个依赖将来各写一套 | 口径漂移、超时与缓存行为不一致 |
| P5 | 探测结果无缓存、无并发合并 | 每次健康检查都打一次远端；故障期间反而放大对故障依赖的冲击 |
| P6 | 应用容器不在编排内 —— 容器级健康检查无落地 | 未来接入容器时容易把 readiness 误当重启依据 |

---

## 3. 用户故事

1. 作为运维人员，我希望 `/health/live` 恒定返回 200 并携带进程阶段，以便区分「启动中 / 就绪 / 关闭中 / 已关闭」，而不必去翻日志。
2. 作为编排系统（k8s / 负载均衡），我需要一个明确的 `/health/ready` 契约：能接流量返回 200，不能接返回 503，以便自动摘流。
3. 作为编排系统，我希望 liveness **绝不**因为外部依赖故障而失败，以免一个健康进程被反复重启。
4. 作为排障的开发者，我希望就绪响应里列出每个依赖的名称、状态与判定结果，以便一眼看出「是库挂了还是 Redis 挂了」。
5. 作为排障的开发者，我希望可选依赖故障时应用仍然就绪（流量不必全断），同时响应里明确显示该依赖已失败，以便我知道「降级了但没断」。
6. 作为排障的开发者，我希望关键依赖故障时就绪返回 503 并指出是哪个依赖，以便摘流而非把请求打给注定失败的进程。
7. 作为排障的开发者，我不希望健康检查响应里出现连接串、口令、主机地址或异常堆栈，以免响应被日志 / 前端消费时泄露凭据。
8. 作为开发 PostgreSQL 探测的人，我希望它复用现有连接池（不另建客户端）、只执行只读语句，以便探测本身不引入新的资源面与副作用。
9. 作为开发 Redis 探测的人，我希望复用现有 `RedisResource` 的客户端与已有的 `ping()`，以便不出现第二套 Redis 入口。
10. 作为运维人员，我希望健康检查有超时边界，以便依赖卡死时探针不会把 API 线程拖住。
11. 作为运维人员，我希望探测结果在短时间内被缓存，以便高频探针不会把依赖打成压力源。
12. 作为运维人员，我希望故障期间探针不会对已故障的依赖持续高频重试，以便故障面不被健康检查放大。
13. 作为开发人员，我希望并发探针请求合并成一次实际探测，以便探针风暴不会传导为远端连接风暴。
14. 作为开发人员，我希望探测内部出错时返回归一化的失败原因（枚举），而不是异常原文，以便既可诊断又不泄露。
15. 作为开发人员，我希望探测契约是接口（Protocol）而不是鸭子类型，以便新增依赖时由编译器与运行期共同守护。
16. 作为开发人员，我希望每个依赖的具体检查手段可以不同（PG 查库、Redis PING、MinIO 列桶），以便用各自最自然的方式确认存活。
17. 作为部署人员，我希望未来应用容器的健康检查只用 liveness，不因 readiness 失败而重启容器，以便依赖抖动不会引发重启风暴。
18. 作为部署人员，我希望应用容器等待基础设施 `service_healthy` 后再启动，以便启动顺序由编排保证。
19. 作为测试人员，我希望探测超时、缓存命中、并发合并这些路径都能被稳定复现，以便回归不靠运气。
20. 作为测试人员，我希望真实 PostgreSQL / Redis 的探测走**真实实例**（不 mock 外部系统），以便测试真的验证了协议行为。
21. 作为架构评审者，我希望本阶段的每一处对既有 ADR 的偏离都被显式记录，而不是静默覆盖。
22. 作为未来接入 RabbitMQ / Milvus / MinIO 的开发者，我希望已经有明确的检查方式约定，以便接入时不必重新发明。

---

## 4. Liveness 设计

### 4.1 语义与判定原则

**Liveness 回答一个问题：这个进程本身是否还活着、还能正常响应 HTTP？**

| 原则 | 说明 |
|---|---|
| **恒定成功** | 只要进程还能回 HTTP，liveness 就返回 200。它**不判定任何外部依赖** —— 这是 ADR-0024 D7 已确立的立场，本阶段**完全保留、不做任何改动** |
| **零外部 IO** | 不查数据库、不连 Redis、不读文件、不做配置校验（连 `Settings` 都不必注入）。判定成本 ≈ 一次函数调用 |
| **不做昂贵检查** | 不扫描、不聚合、不做任何可能阻塞的操作；**绝不允许**因为一个慢查询把 liveness 拖成超时 |
| **只回答「活着没」** | 「该不该继续接流量」是 readiness 的事；「依赖挂了要不要摘我」也是 readiness 的事。liveness 只负责「要不要把我杀掉重启」 |
| **阶段可见** | 响应携带进程阶段（§7.1），让排障的人不必翻日志就知道进程处在哪个阶段 |

### 4.2 三层健康模型

```
┌─────────────────────────────────────────────────────────────────────┐
│ Liveness  /health/live                                             │
│   语义：进程本身是否还在正常响应                                      │
│   判定：恒定成功（进程能回 HTTP 即为活着）                             │
│   外部依赖：零                                                      │
│   失败后果：编排系统重启进程                                          │
└─────────────────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────────────────┐
│ Readiness  /health/ready                                            │
│   语义：现在能不能接业务流量                                          │
│   判定：进程阶段 == 就绪                                             │
│         且 关键依赖探测全部成功                                       │
│         且 关键资源未被释放                                          │
│   外部依赖：关键依赖的**缓存后**连通性探测（只读）                     │
│   失败后果：编排系统摘流量（**不重启**）                               │
└─────────────────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────────────────┐
│ Dependency Probe  探测结果（内嵌于 readiness 响应，不单独成端点）      │
│   语义：每个外部依赖各自的状态                                        │
│   判定：逐依赖独立；critical 的失败影响 readiness，optional 不影响      │
│   外部依赖：按组件特性的轻量只读操作                                   │
└─────────────────────────────────────────────────────────────────────┘
```

**边界纪律**：

- liveness **绝不**引入任何外部依赖判定。
- readiness **不**做「业务级」健康检查（不查业务表、不跑业务查询）。
- 依赖探测**不**是第四个端点 —— 它的结果作为 readiness 响应的一个分区随行返回，避免多一个暴露面。

### 4.3 响应结构

```json
{
  "status": "alive",
  "app": "enterprise-agent",
  "version": "0.1.0",
  "phase": "SERVING"
}
```

- `status` 恒为 `"alive"`（保留既有取值，不改）。
- `phase` 为**新增**字段，取值见 §7.1。

### 4.4 边界纪律（落地口径）

| 场景 | liveness | readiness |
|---|---|---|
| PostgreSQL 服务已宕机 | **200** | 503（关键依赖探测失败） |
| Redis 服务已宕机 | **200** | **200**（可选依赖失败，列在 `optional` 分区） |
| RabbitMQ 不可用 | **200** | 视角色而定（API 可选 / Worker 关键） |
| 应用正在启动（资源尚未建立） | 200（`phase=INITIALIZING`） | **503** |
| 应用正在优雅停机 | 200（`phase=DRAINING`） | **503** |
| 应用已关闭 | 200（`phase=STOPPED`） | **503** |

**这张表是本设计最重要的一致性承诺**：外部依赖的故障**只可能**让 readiness 变红，**永远不会**让 liveness 变红。

---

## 5. Readiness 设计

### 5.1 语义与判定公式

**Readiness 回答一个问题：现在能不能接业务流量？**

判定公式（三条**同时**成立才就绪）：

```
ready = (进程阶段 == SERVING)
    AND (所有关键依赖的探测结果 != failed)
    AND (所有关键资源的状态 != RELEASED)
```

| 条款 | 理由 |
|---|---|
| 阶段必须是 `SERVING` | 启动期资源还没建好、关闭期资源正在释放 —— 这两个阶段接流量都必然失败 |
| 关键依赖不得处于 `failed` | 关键依赖不可用时，提供核心服务的链路是断的（§5.3） |
| 关键资源不得已释放 | 资源已释放 = 生命周期结束，比「连不上」更严重，必须不就绪 |

**「未启用」不等于「失败」**：关键依赖未配置（部署形态）→ 探测结果 `skipped` → **不阻断就绪**（与 Phase 0.6-01 §5.4「`DISABLED` 被豁免」一致）。「是否必需」由启动期配置校验兑现，「此刻是否可用」由探测兑现 —— 两者不重叠。

### 5.2 与既有决策的关系（**必须显式提出的一处偏离**）

ADR-0024 D7 的原文是：

> **readiness（`/health/ready`）**：**本阶段不新增 Redis 检查项，判定逻辑零改动**。
> ……readiness 里给 Redis 单列一项「非必需」—— 响应体里出现一个永远不影响判定的项，只会让人误以为它在起作用。

Phase 0.6-01 §5.4 的立场是：readiness 判定**零远端 IO**，理由是「探针每次都做一次往返，会把外部依赖的延迟引入每一次健康检查」，且「在 k8s 语境下，依赖不可用的正确表达是请求返回 503（由 deps 访问器翻译），不是容器不健康」。

**本阶段的立场（对上述两处的显式修订）**：

| 既有立场 | 本阶段处理 | 理由 |
|---|---|---|
| liveness 绝不受外部依赖影响 | **完全保留** | 无异议 |
| readiness 零远端 IO | **修订**：readiness 纳入**关键依赖**的连通性探测 | 「请求返回 503」解决的是**已进来的请求**怎么办，解决不了**要不要放新流量进来**。摘流是编排系统的动作，它需要 readiness 给出否定答案 |
| 「每次往返引入延迟」的顾虑 | **以工程手段消解**：探测结果按 TTL 缓存 + 并发合并 | 远端往返频率从「每请求一次」降到「每 TTL 一次」，顾虑的前提已不成立 |
| Redis 不新增检查项、判定零改动 | **实质保留 + 字面修订**：Redis 检查项出现在响应中，但**不参与**就绪判定 | Redis 在基线 §13.4 的定位（缓存 / Pub/Sub / 限流 / 协调，非事实来源，生产不强制配置）没有变；变的是「完全不出现」→「出现但明确不影响判定」，且放在**独立分区**而非 `checks` 里，不与判定项混列 |
| readiness 不单列「永远不影响判定的项」 | **遵守**：可选依赖的结果放在独立分区 `optional`，与判定项 `checks` 物理隔离 | 该顾虑通过分区而非通过「不出现」来消解 |

这处修订需要一份新 ADR 记录（**ADR-0025**，见 §13.3），并在实施时同步修订 ADR-0024 D7 的字面表述与 Phase 0.6-01 §5.4 的相关段落。**本阶段不静默覆盖既有 ADR。**

### 5.3 依赖分级

| 依赖 | 级别 | 依据 | 探测失败时 |
|---|---|---|---|
| PostgreSQL | **关键（critical）** | 基线 §13：Runtime 状态事实来源；`deps` 的 503 契约已就位 | readiness → **503**，流量被摘 |
| Redis | **可选（optional）** | 基线 §13.4：缓存 / Pub/Sub / 限流 / 协调，非事实来源，生产不强制配置 | readiness 仍 **200**，结果列在 `optional` 分区 |
| RabbitMQ | 未来：API 进程可选 / Worker 进程关键 | 订阅型资源，消费进程必须连通才能工作（`future_contracts` 的 `lazy_connect_exception=True`） | 待接入时按角色定级 |
| Milvus | 未来：API 可选 / RAG Worker 关键 | 仅知识检索链路依赖 | 待接入时按角色定级 |
| MinIO | 未来：API 可选 / RAG Worker 关键 | 仅文档原件存储依赖 | 待接入时按角色定级 |

**分级是代码里的显式声明，不是隐式推断** —— 每个探测实现自带 `critical: bool`，`checks` 与 `optional` 两个分区由它派生。

### 5.4 判定矩阵

| 进程阶段 | 关键依赖 | 可选依赖 | 就绪 | 状态码 |
|---|---|---|---|---|
| `INITIALIZING` | 不执行探测 | 不执行探测 | 否 | 503 |
| `SERVING` | 全部 `ok` / `skipped` | 任意 | **是** | 200 |
| `SERVING` | 任一 `failed` | 任意 | 否 | 503 |
| `SERVING` | 全部 `ok` / `skipped` | 任一 `failed` | **是** | 200 |
| `DRAINING` | 不执行探测 | 不执行探测 | 否 | 503 |
| `STOPPED` | 不执行探测 | 不执行探测 | 否 | 503 |

**注意第 4 行**：可选依赖失败时**仍然就绪** —— 这是「降级」与「中断」的分界，也是 Redis 被定为可选依赖的全部意义。

---

## 6. 基础设施健康检查策略

### 6.1 统一探测契约

所有探测实现遵循同一套工程要求（**行为统一，执行手段差异化**）：

| 要求 | 具体约束 |
|---|---|
| **只读** | 绝不执行真实业务写入；不得 INSERT / UPDATE / DELETE；不得产生业务副作用 |
| **轻量** | 单次往返、单条最简语句；不得扫描表、不得列举大量对象 |
| **有超时** | 每次探测有独立超时边界（默认 2.0 秒，可配置）；超时归一化为失败原因 `timeout`。**两层边界**：①探测实现**内部**的 `asyncio.timeout`（主 —— 只有它知道超时后如何释放资源）；②判定内核**更宽**的兜底超时（探测超时 × 2.0，**严格宽于**①）—— 只在探测实现**违反契约**（没有自带超时）时兜住，避免就绪请求无限期挂住。两层同值会互相掩盖，故兜底必须严格更宽 |
| **复用客户端** | 探测**不得**新建客户端 / 新建连接池；一律走 Phase 0.6 已有的资源对象 |
| **异常归一化** | 探测内部异常一律转为**枚举原因**，不向外抛原始异常、不透出异常原文 |
| **结果可缓存** | 探测结果按 TTL 缓存（成功与失败都缓存），避免高频探针冲击依赖 |
| **并发可合并** | 同一依赖的并发探测合并为一次实际执行（single-flight） |

### 6.2 契约形状（Protocol，非鸭子类型）

```
DependencyProbe:
    name    -> str            # 稳定标识，与资源 name 对齐（如 "database" / "redis"）
    critical -> bool          # 是否为关键依赖
    async check() -> ProbeResult

ProbeResult:
    status   -> ok | failed | skipped
    reason   -> 归一化原因枚举（仅 status == failed 时有值）
    latency_ms -> int         # 探测耗时（毫秒）
    error_type -> str | None  # 异常**类型名**（仅用于日志；绝不进响应）
```

**`error_type` 的用途**：失败日志要记「异常类型名」（规格 §8.4），
而**异常原文不得进日志也不进响应** —— 判定内核拿不到原文，
只能由探测实现把**类型名**随结果回传。它**不参与判定**，
也**不出现在任何响应体里**（响应映射按数据拼装，见 §8.2）。

**归一化原因枚举**（有限集合，**不含任何自由文本**）：

`timeout` / `connection_refused` / `connection_reset` / `authentication_failed` / `dns_failure` / `not_ready` / `unknown`

**理由**：`connection_refused` 之类原因名不含主机地址、端口、库名、口令；异常原文里往往带这些内容（SQLAlchemy / psycopg 的异常消息会带 host 与 user），因此**异常原文既不进响应，也不进日志**（日志只记异常类型名与归一化原因）。

**归属层**：契约与编排放 **Infrastructure 层**。理由与 Phase 0.6-01 §3.1 同源 —— 定义方与实现方同层，实现方显式实现协议，契约变更由 mypy 与运行期检查共同守护；Application 层向下依赖 Infrastructure 层不违反依赖方向。

### 6.3 组件差异化检查手段

**不强行统一** —— 各组件用各自最自然、最轻的手段：

| 组件 | 检查手段 | 为什么这样选 | 副作用 |
|---|---|---|---|
| PostgreSQL | `SELECT 1`（经现有 `AsyncEngine`，走连接池） | 最小只读往返，验证「连接 + 认证 + 会话」全链路；不触碰任何业务表 | 无 |
| Redis | `PING`（经现有客户端，复用 `RedisResource.ping()`） | Redis 官方存活语义；不读写键 | 无 |
| RabbitMQ（未来） | 复用**进程级已有连接**判断通道是否可用；必要时对已知 exchange / queue 做一次 passive 声明 | 订阅型资源必须复用既有连接（契约明令不新建连接）；passive 声明不创建任何对象 | 无 |
| Milvus（未来） | `list_collections()` 之类的元数据读取 | 只读元数据，确认服务在响应 | 无 |
| MinIO（未来） | `list_buckets()` | 只读元数据，确认服务在响应 | 无 |

**PostgreSQL 探测的连接语义**（实施要点）：

- 使用 `DatabaseResource` 已持有的 `AsyncEngine` —— **同一连接池**，不新建池。借连接时 `pool_pre_ping=True` 会先探活，数据库真死时借连接即失败，判定天然正确。
- 单条 `text("SELECT 1")`，不涉及任何业务表。
- 超时通过 `asyncio.timeout()` 包裹整次探测。取消后 SQLAlchemy 的 `async with engine.connect()` 退出路径会回滚并归还连接；若连接已失效则由连接池丢弃 —— 不留下悬空连接。
- **不得**为探测单独配置连接池参数（规则八：连接池参数不得硬编码，且只有一个配置来源）。

**Redis 探测的连接语义**：直接复用 `RedisResource.ping()`（已存在），不新增 Redis 入口（与 ADR-0024 D5-5 的「Redis 访问始终收口在基础设施层」一致）。

### 6.4 未接入组件的处置

RabbitMQ / Milvus / MinIO 本阶段**无客户端可探**。处置：

1. **不写空实现**（不写「永远返回 ok」的假探测 —— 那是最坏的一种：它会在依赖真的不可用时给出假的信心）。
2. 不引入任何 SDK 依赖，不新增配置项，不新增测试栈实例。
3. 把各自的检查方式写进 §6.3 的表格与 §13.2 的契约条款，作为**接入时的强制对照表**。
4. `infrastructure/future_contracts.py` 中对应的 `ResourceContract.rules` 在实施本阶段时**追加一条**「健康检查条款」，与本文档 §13.2 一致（同一处文本，避免两处漂移）。

---

## 7. 健康状态管理

### 7.1 进程阶段状态机

```
        create_app()
             │
             ▼
      ┌─────────────┐   lifespan 进入 / 资源建立中
      │ INITIALIZING│──────────────────────────┐
      └─────────────┘                          │ 资源建立失败
             │ 资源全部建立成功                   ▼
             ▼                            ┌───────────┐
      ┌─────────────┐                    │  FAILED   │（lifespan 抛错，进程退出）
      │   SERVING   │                    └───────────┘
      └─────────────┘
             │ lifespan finally 进入
             ▼
      ┌─────────────┐
      │  DRAINING   │  释放资源中
      └─────────────┘
             │ 释放完成
             ▼
      ┌─────────────┐
      │   STOPPED   │  资源全部 RELEASED
      └─────────────┘
```

| 阶段 | liveness | readiness | 说明 |
|---|---|---|---|
| `INITIALIZING` | 200 | **503** | 应用还没装配完 —— 接流量必然失败。**修正 P2** |
| `SERVING` | 200 | 取决于关键依赖探测 | 正常运行 |
| `DRAINING` | 200 | **503** | 正在释放资源 —— 摘流量，但**不重启**（进程还在正常响应） |
| `STOPPED` | 200 | **503** | 资源已全部释放 —— 生命周期结束，等待进程退出 |
| `FAILED` | — | — | lifespan 抛错，进程退出中，探针不再有意义的窗口 |

**为什么 liveness 在 `DRAINING` / `STOPPED` 仍返回 200**：进程仍在正常响应 HTTP，编排系统若在此刻重启它只会打断优雅停机。liveness 的语义是「进程死了没」，不是「该不该继续跑」—— 后者是 readiness 的事。

**阶段归属**：与 `ResourceManager` 同属「进程生命周期编排」关注点，因此放在**基础设施层生命周期模块**（与 `ManagedResource` / `ResourceState` 同模块），而不是新建一层。Application 层在 lifespan 中推进阶段。

### 7.2 依赖探测状态

| 状态 | 含义 | 触发条件 |
|---|---|---|
| `ok` | 探测成功 | 组件正常响应 |
| `failed` | 探测失败 | 超时 / 连接被拒 / 认证失败 / DNS 失败 / 其他（归一化原因区分） |
| `skipped` | 未探测 | 该依赖**未启用**（未配置连接串），或进程不在 `SERVING` 阶段 |

**`skipped` 与 `failed` 必须区分**：前者是「部署形态」，后者是「故障」。把未配置误报成失败，会让开发 / 测试环境整天显示红色。

### 7.3 缓存与并发合并

| 机制 | 规则 |
|---|---|
| **结果缓存** | 每次成功**或失败**的探测结果都按 TTL 缓存（默认 5.0 秒，可配置）。缓存期内复用同一结果 —— 远端往返频率从「每请求」降到「每 TTL」 |
| **失败也缓存** | 故障期间探测不反复打远端 —— 避免健康检查放大故障面的压力 |
| **并发合并** | 同一依赖的并发探测**合并为一次**实际执行；后来的请求等待并复用同一结果（single-flight） |
| **缓存失效触发** | 采用**拉取式**（下一个请求触发重探测），不引入后台定时任务 —— 不新增线程 / 定时器，无额外资源面 |
| **过期后的行为** | 缓存过期后的第一个请求承担一次真实探测的延迟；该延迟有超时边界，不会无限挂起 |
| **阶段联动** | 进程不在 `SERVING` 时**不执行任何探测**（资源可能已释放），直接返回 `skipped` |

### 7.4 资源初始化失败 vs 运行期间连接异常

这是两类**性质不同**的故障，处置必须分开：

| 场景 | 触发点 | 进程命运 | 就绪表现 | 诊断出口 |
|---|---|---|---|---|
| **资源初始化失败** | lifespan 内 `start_all()` 抛错（如连接串非法、引擎构造失败） | 进程**退出**（`ResourceManager` 已逆序释放已建立资源） | 进程不再服务，探针无意义 | 启动日志（异常栈，带 traceback） |
| **运行期间连接异常** | 数据库 / Redis 在进程运行期间挂掉 | 进程**存活** | 关键依赖探测 `failed` → readiness **503**；可选依赖 → readiness 仍 200，`optional` 分区显示失败 | 探测结果（归一化原因，不含连接信息） |

**关键依赖的「可用性退化」不改变进程命运** —— 进程活着、只是不能接业务流量，由 readiness 表达、由编排系统摘流。这与 liveness 的边界纪律一致。

---

## 8. HTTP 接口设计

### 8.1 端点清单

| 端点 | 状态码 | 语义 | 外部依赖 |
|---|---|---|---|
| `GET /health/live` | **恒 200** | 进程存活 + 阶段 | 零 |
| `GET /health/ready` | **200** 就绪 / **503** 不就绪 | 能否接流量 + 各依赖状态 | 关键依赖的缓存后探测 |
| `GET /healthz` | 恒 200 | liveness 弃用别名（ADR-0021 D1） | 零 |
| `GET /readyz` | 200 / 503 | readiness 弃用别名 | 同上 |

**兼容性**：别名**保留**（ADR-0021 D1 已确立，且可能已有编排配置在用）；新增编排配置一律用规范路径。

**不新增端点**：依赖探测结果随 readiness 响应返回，不另开 `/health/dependencies` —— 少一个暴露面、少一处要维护的契约。

### 8.2 响应结构

**`GET /health/live`**

```json
{
  "status": "alive",
  "app": "enterprise-agent",
  "version": "0.1.0",
  "phase": "SERVING"
}
```

**`GET /health/ready`（就绪，200）**

```json
{
  "status": "ready",
  "environment": "production",
  "phase": "SERVING",
  "checks": [
    {"name": "configuration", "status": "ok"},
    {"name": "database", "status": "ok", "critical": true, "latency_ms": 3}
  ],
  "optional": [
    {"name": "redis", "status": "ok", "critical": false, "latency_ms": 1}
  ]
}
```

**`GET /health/ready`（不就绪，503）**

```json
{
  "status": "not_ready",
  "environment": "production",
  "phase": "SERVING",
  "checks": [
    {"name": "configuration", "status": "ok"},
    {"name": "database", "status": "failed", "critical": true, "reason": "connection_refused", "latency_ms": 12}
  ],
  "optional": [
    {"name": "redis", "status": "failed", "critical": false, "reason": "timeout", "latency_ms": 2000}
  ]
}
```

### 8.3 字段契约

| 字段 | 必现 | 取值 | 说明 |
|---|---|---|---|
| `status` | 是 | `ready` / `not_ready` | 保留既有取值 |
| `environment` | 是 | `development` / `testing` / `production` | 保留既有字段 |
| `phase` | 是 | 见 §7.1 | **新增**：进程阶段 |
| `checks` | 是 | 数组 | **判定项** —— 参与就绪判定的检查；每项含 `name` / `status` / `critical` / `latency_ms`，失败项附 `reason`（`configuration` 项**只含** `name` / `status`，见 §8.2 示例） |
| `optional` | 是 | 数组 | **非判定项** —— 可选依赖的状态；每项含 `name` / `status` / `critical` / `latency_ms`，失败项附 `reason` |
| `name` | 是 | 字符串 | 依赖标识：`configuration` / `database` / `redis`（与资源 `name` 对齐） |
| `status`（项） | 是 | `ok` / `failed` / `skipped` | 项级状态 |
| `critical` | 是 | 布尔 | 是否关键依赖；`checks` 内的探测项恒为 `true`（`configuration` 项不含此字段） |
| `reason` | 失败时是 | 归一化原因枚举 | **不含自由文本** |
| `latency_ms` | 是 | 整数 | 探测耗时；`skipped` 时为 `0` |

**分区纪律（落实 ADR-0024 D7 的实质）**：

- `checks` —— **只放影响判定的项**。出现在这里的每一项都参与 200 / 503 判定。
  **判定 = 「该项不得为 `failed`」** —— `skipped`（依赖未启用 / 进程不在
  `SERVING`）**参与判定但不阻断**：未启用是部署形态，不是故障（§5.1）。
- `optional` —— **只放不影响判定的项**，与 `checks` **物理隔离**，不混列。
- `configuration` 项保留在 `checks`（配置不可用 = 装配异常 = 不就绪）。
- `optional` 恒存在（可为空数组）—— 响应形状稳定，前端不必判空。
- `configuration` 项的 `status` **恒为 `ok`** —— 它**不是探测结果**，
  只是一条「配置已加载」的占位说明：配置层面的硬伤（缺生产库连接串等）
  在**启动期**就被 `Settings` 校验拦下，进程根本起不来，
  不存在「运行期 configuration 项失败」这种状态。

### 8.4 敏感信息边界（**硬约束**）

健康检查响应**绝不**包含：

- 数据库 / Redis 连接串（含口令）、用户名、密码、Token、API Key；
- 主机名、IP、端口、库名、桶名；
- 异常原文、异常堆栈、内部文件路径；
- `Settings.redacted()` 之外的任何配置内容。

**实现纪律**：

- 响应只由**受控枚举与固定结构**拼装 —— 没有任何一处把异常对象 `str()` 之后放进响应。
- 失败原因一律取自归一化原因枚举。
- `latency_ms` 是唯一来自运行期的数值，不含定位信息。

**日志纪律**：

- 探测失败时**不记录异常原文**（异常原文含 host / user）—— 只记录：依赖名、归一化原因、异常**类型名**、阶段、request_id。
- 异常原文只在**启动期**（配置 / 装配异常）记录 —— 那一类异常不来自外部探测，且已经过既有脱敏路径。

**测试锁定**：响应体全文断言不含 `password` / `secret` / `token` / `postgresql://` / `redis://` / `api_key` / `@` / 异常类全名等特征串（既有 `tests/unit/test_health_endpoints.py` 已有同类断言，实施时扩展）。

### 8.5 与既有响应契约的差异（**实施时必须同步更新既有断言**）

| 差异 | 影响 |
|---|---|
| 顶层新增 `phase` | `tests/integration/api/test_readiness_resource_state.py::test_就绪响应结构与既有契约一致`（断言顶层键集合恰好为 `{status, environment, checks}`）**会失败** → 实施时更新该断言 |
| 顶层新增 `optional` | 同上 |
| 检查项新增 `critical` / `latency_ms` | 同文件「检查项结构」断言（恰好 `{name, status}`）**会失败** → 实施时更新 |
| readiness 判定纳入关键依赖连通性 | `test_外部依赖不可达时就绪判定不变` 的前提（Redis 不可达）**仍然成立**（Redis 是可选依赖）→ **无需改动**；但需**新增**一条「关键依赖不可达 → 503」的用例 |
| 「未完成初始化 → 503」 | `tests/unit/test_health_endpoints.py::test_就绪探针返回就绪状态` 用的 `app` 夹具**未进入 lifespan**（`tests/conftest.py` 的 `app` 夹具不跑 lifespan）→ 阶段为 `INITIALIZING` → 该用例**会失败** → 实施时更新（改为进入 lifespan 后断言就绪，或断言 `INITIALIZING` 阶段下 503） |

**这些改动都是「既有断言固化了即将演进的行为」，不是回归。** 实施时逐条更新，并在工单里点名。

---

## 9. Docker Compose 集成

### 9.1 现状

| 项 | 现状 |
|---|---|
| 应用容器 | **不存在** —— `deploy/compose/compose.yaml` 与 `compose.test.yaml` **只含基础设施**，不含 API / Worker 容器（README 明示「不含任何应用进程（API / Worker 镜像属 Phase 1 之后）」） |
| 基础设施 healthcheck | 五个服务**均有** `healthcheck`（`pg_isready` / `redis-cli ping` / `rabbitmq-diagnostics ping` / `mc ready` / `etcdctl endpoint health` / Milvus `curl /healthz`），均带 `interval` / `timeout` / `retries` / `start_period` |
| `depends_on` | 仅 Milvus 使用 `condition: service_healthy` 等待 etcd 与 Milvus 专属 MinIO |
| 应用镜像 | 不存在（`deploy/docker/` 尚未落地） |

### 9.2 本阶段的 Docker 侧动作

**不新增应用容器** —— 无应用镜像、无 Dockerfile，新增一个跑不起来的 compose 服务只会制造噪音。本阶段 Docker 侧做两件**可验证**的事：

1. **固化容器健康检查约定（文档化 + 测试锁定）**：在本文档与阶段说明中写明下述约定；并新增一条**单元测试**解析 compose YAML，断言当前所有基础设施服务都定义了 `healthcheck`（防止将来新增服务漏配）。
2. **给出未来应用服务的 compose 约定（不在本阶段落地文件）**：

```yaml
services:
  api:
    # ...
    depends_on:
      postgres:
        condition: service_healthy      # 启动顺序由编排保证
      redis:
        condition: service_healthy
    healthcheck:
      # 只打 liveness —— 容器级健康检查的失败**不得**触发重启
      test: ["CMD-SHELL", "curl -fsS http://127.0.0.1:8000/health/live || exit 1"]
      interval: 10s
      timeout: 3s
      retries: 3
      start_period: 20s
    restart: unless-stopped
```

**约定要点（必须在实施时写入文档并被后续 ADR 引用）**：

| 约定 | 理由 |
|---|---|
| 容器 `healthcheck` 只用 **liveness** | 容器健康检查失败常被编排系统当作重启依据；依赖抖动不应引发重启风暴 |
| **readiness 失败 ≠ 容器重启** | readiness 失败的正确后果是**摘流量**（k8s readinessProbe / LB 摘除），不是重启进程 |
| 应用容器 `depends_on` 用 `condition: service_healthy` | 启动顺序由编排保证，不靠应用自己重试 |
| `start_period` 要留足 | 启动期阶段为 `INITIALIZING`，此时 readiness 503 是**正确**的；`start_period` 内不应判定失败 |
| 基础设施容器的 `healthcheck` 与应用的 readiness **是两回事** | 前者判「容器进程是否正常」，后者判「应用能否接业务流量」；不得互相替代 |

**特别提示（针对任务书「不要把 Readiness 失败直接等同于容器必须重启」）**：本设计中 readiness 失败 → 503 → 摘流量 → **容器继续运行**；只有 liveness 失败（进程真的不能响应）才谈得上重启。

### 9.3 compose 契约测试

新增单元测试（**不依赖 Docker 守护进程**）：解析 `deploy/compose/compose.yaml` 与 `compose.test.yaml`，断言：

- 每个服务都定义了 `healthcheck`，且含 `test` / `interval` / `timeout` / `retries`（`start_period` 对长启动服务如 Milvus 必需，一并断言）；
- 当前**不存在**应用服务（断言服务名集合不含 `api` / `agent_worker` 等）—— 锁定「compose 不含应用容器」这一现状，将来落地应用服务时该断言会被显式改写；
- 依赖顺序使用 `condition: service_healthy` 而非裸 `depends_on` 列表。

**技术选择**：解析 YAML 需要 `PyYAML`。它当前只是 `uvicorn[standard]` 的**传递依赖**，被生产依赖间接带入 —— 直接在测试里 import 传递依赖是脆弱的（上游一改就断）。因此**在 `test` 依赖组显式声明 `pyyaml`**，理由：仅测试期使用、用于对部署编排文件做静态契约校验；**生产依赖面不变**（`minimal` 策略不受影响）。

---

## 10. 测试策略

### 10.1 接缝（seams）—— 优先最高层

| 层级 | 接缝 | 用途 |
|---|---|---|
| 最高 | **ASGI 进程内调用**（`httpx.ASGITransport` + `asgi-lifespan.LifespanManager`） | 端点契约、阶段流转、响应结构、敏感信息、并发与缓存 |
| 高 | **`HealthService` + 可控替身探测** | 判定逻辑（关键失败 / 可选失败 / 跳过 / 缓存 / 并发合并 / 超时归一化） |
| 中 | **真实 PostgreSQL**（`compose.test.yaml` 临时库 / 已初始化库） | `SELECT 1` 探测的真实行为、连接池复用 |
| 中 | **真实 Redis**（`redis-test`，16379） | `PING` 探测的真实行为 |
| 低 | **compose 文件静态解析** | 编排契约（§9.3） |

**一个接缝优先**：判定逻辑与缓存合并逻辑集中在 `HealthService` 这一个对象上，端点测试与单元测试打的是同一套判定代码 —— 不出现「端点一套逻辑、单测另一套逻辑」。

### 10.2 测试矩阵

**单元层**（`tests/unit/`）

| 用例 | 关注点 |
|---|---|
| 阶段初始为 `INITIALIZING`；lifespan 进入后为 `SERVING`；关闭后为 `STOPPED` | 阶段推进 |
| 关键依赖 `failed` → readiness 判定为不就绪 | 分级生效 |
| 可选依赖 `failed` → readiness 判定仍为就绪 | 分级生效 |
| 关键依赖 `skipped`（未启用）→ 不阻断就绪 | 「必需性由配置兑现」的分工不被打乱 |
| 探测异常 → 归一化为 `failed` + 原因枚举，**不透出异常原文** | 异常归一化 |
| 探测超时 → 原因 `timeout` | 超时边界 |
| 第二次判定命中缓存（不再执行探测） | 结果缓存 |
| 失败结果同样被缓存（故障期不反复打远端） | 失败缓存 |
| 缓存过期后重新执行探测 | 缓存失效 |
| 并发 N 次判定 → 实际探测执行 1 次 | 并发合并 |
| 非 `SERVING` 阶段不执行任何探测 | 阶段联动 |
| 响应结构断言（分区、字段、可选字段的有无） | 契约 |
| 响应体不含敏感特征串 | 信息暴露边界 |
| compose YAML 契约（§9.3） | 编排契约 |

**集成层（ASGI，进程内）**（`tests/integration/api/`）

| 用例 | 关注点 |
|---|---|
| 进入 lifespan 后 `/health/live` 200 且 `phase == SERVING` | 端到端阶段 |
| 未进入 lifespan 的应用 → `/health/ready` **503**、`phase == INITIALIZING` | **修正 P2** |
| lifespan 退出后 → `/health/ready` 503、`phase == STOPPED` | 关闭态 |
| 关键依赖真实**可达** → **200**、`status == "ready"`，`checks` 中该项 `ok` | 真实正常路径（验收 A6） |
| 关键依赖真实不可达 → 503 且 `checks` 中该项 `failed` + 有 `reason` | 真实故障路径 |
| 可选依赖真实不可达 → **200**，`optional` 中该项 `failed` | 真实降级路径 |
| 别名 `/healthz` `/readyz` 与规范路径语义一致 | 兼容性 |
| 并发打 `/health/ready` → 远端往返次数不随并发线性增长 | 并发合并（端到端） |
| 响应全文不含敏感特征串 | 信息暴露边界 |

**集成层（真实基础设施）**（`tests/integration/database/` 与 `tests/integration/redis/`）

| 用例 | 关注点 |
|---|---|
| PostgreSQL 探测对真实库成功，`latency_ms` 合理 | 真实协议行为 |
| PostgreSQL 探测使用**同一个连接池**（探测前后连接数不增长） | 客户端复用 |
| Redis 探测对真实实例成功 | 真实协议行为 |
| 探测期间不产生业务数据（无写入痕迹） | 只读约束 |

**Mock 纪律**（对齐 `enterprise-backend-testing` §4）：

- **禁止 mock** PostgreSQL / Redis 的行为 —— 相关用例一律打真实实例（`compose.test.yaml` 已提供独立 PG 与 Redis）。
- **允许替身**：`HealthService` 层面的**替身探测对象**（实现 `DependencyProbe` 协议的自定义 fake，用于制造「失败 / 超时 / 慢响应」这些**真实实例难以稳定复现**的场景）。替身只替换**本系统自己的协议实现**，不 mock 外部系统行为 —— 与 Fake LLM Adapter 同一性质。
- **时间**不 `sleep` 等待：超时路径用可控的替身探测直接构造「永不完成」的协程，由 `asyncio.timeout` 判定。

### 10.3 改动 → 必跑测试集

| 改动 | 必跑 |
|---|---|
| 探测契约 / 判定逻辑 | `tests/unit/test_health_probes.py`（新增）+ 既有 `tests/unit/test_health_endpoints.py` |
| 探针端点 / 响应结构 | `tests/unit/test_health_endpoints.py` + `tests/integration/api/test_readiness_resource_state.py` + `tests/integration/api/test_health_contract.py`（新增） |
| 具体探测实现（PG / Redis） | 对应 `tests/integration/database/` / `tests/integration/redis/` 新增用例 |
| 生命周期阶段 | `tests/integration/api/` 新增用例 + `tests/unit/test_lifespan.py` |
| 配置项新增 | `tests/unit/test_config_consistency.py` + `tests/unit/test_settings.py` |
| 编排契约 | 新增 compose 契约用例 |

**全量回归**（`tests/unit` + `tests/integration`）只在发布前或改动面跨模块时跑，并先说明代价。

### 10.4 先例

- ASGI 进程内调用封装：`tests/_support/asgi.py`（`asgi_client`）—— 探针测试直接复用。
- 生命周期进出：`asgi-lifespan.LifespanManager`（`tests/integration/api/test_readiness_resource_state.py` 已用）。
- 真实 Redis 实例：`tests/integration/redis/conftest.py`（逐用例 key 前缀、`SCAN` 清理）。
- 真实 PG 实例：`tests/integration/database/orm_fixtures.py`（会话级独立临时库）。
- 中文标识符 + 「用例名即断言意图」的写法（`CLAUDE.md` / ruff per-file-ignores）。

---

## 11. 验收标准

### 11.1 Liveness

- [ ] A1 `/health/live` 在**任何**依赖状态下返回 **200**（含数据库与 Redis 均不可达时）。
- [ ] A2 `/health/live` 响应含 `phase`，取值覆盖 `INITIALIZING` / `SERVING` / `DRAINING` / `STOPPED`。
- [ ] A3 `/health/live` **不触发任何外部 IO**（用例断言探测执行次数为 0）。
- [ ] A4 `/healthz` 与 `/health/live` 语义一致。

### 11.2 Readiness

- [ ] A5 应用**未完成初始化**时 `/health/ready` 返回 **503**（`phase == INITIALIALIZING`）。
- [ ] A6 应用**运行中**且关键依赖全部正常时返回 **200**、`status == "ready"`。
- [ ] A7 应用**关闭后**返回 **503**（`phase == STOPPED`）。
- [ ] A8 **单个关键依赖**探测失败 → **503**，且 `checks` 中该项 `status == "failed"` 且带 `reason`。
- [ ] A9 **可选依赖**探测失败 → 仍 **200**，`optional` 中该项 `status == "failed"`，`checks` 不含该项。
- [ ] A10 关键依赖**未启用**（未配置）→ 不阻断就绪（`skipped`）。
- [ ] A11 探测**超时** → 该项 `failed` + `reason == "timeout"`，整体不抛异常、不返回 500。
- [ ] A12 `checks` 与 `optional` **物理隔离**：`checks` 内每一项都参与判定；`optional` 内每一项都不参与。
- [ ] A13 弃用别名 `/readyz` 与 `/health/ready` 语义与状态码一致。

### 11.3 探测实现

- [ ] A14 PostgreSQL 探测复用 `DatabaseResource` 的**同一连接池**（探测前后服务端连接数不增长）。
- [ ] A15 PostgreSQL 探测只执行 `SELECT 1` 一类只读语句，**不产生任何写入**。
- [ ] A16 Redis 探测复用 `RedisResource` 已有客户端与 `ping()`，**不新建客户端 / 连接池**。
- [ ] A17 所有探测均有**超时边界**（默认 2.0 秒，可配置）。
- [ ] A18 探测异常**归一化**为原因枚举；响应与日志中**均无**异常原文。
- [ ] A19 未接入组件（RabbitMQ / Milvus / MinIO）**不存在**任何假实现（不返回恒 ok 的空探测）。

### 11.4 缓存与并发

- [ ] A20 探测结果被缓存：TTL 内的重复判定**不再**执行探测。
- [ ] A21 **失败结果同样被缓存**（故障期不反复打远端）。
- [ ] A22 缓存过期后重新执行探测（拉取式，无后台定时任务）。
- [ ] A23 并发 N 次判定 → 实际探测执行**恰好 1 次**。
- [ ] A24 进程不在 `SERVING` 阶段时**不执行任何探测**。

### 11.5 信息暴露边界

- [ ] A25 就绪 / 存活响应**不含**：连接串、口令、用户名、Token、API Key、主机地址、端口、库名、桶名、异常原文、堆栈。
- [ ] A26 探测失败时日志**不含**异常原文，只含依赖名、归一化原因、异常类型名、阶段、request_id。
- [ ] A27 现有敏感信息断言用例扩展后仍然通过。

### 11.6 Docker / 编排

- [ ] A28 compose 契约测试通过：所有服务都有 `healthcheck`（含 `test` / `interval` / `timeout` / `retries` / `start_period`）。
- [ ] A29 容器健康检查**只用 liveness** 的约定已写入文档，且明确「readiness 失败 ≠ 容器重启」。
- [ ] A30 应用容器 `depends_on` 用 `condition: service_healthy` 的约定已写入文档。

### 11.7 工程纪律

- [ ] A31 未新增任何**生产**第三方依赖（`pyyaml` 仅进 `test` 组）。
- [ ] A32 新增配置项走 `Settings` 唯一入口，且 `backend/.env.example` **双向**同步（配置一致性测试通过）。
- [ ] A33 架构守卫通过：Redis SDK 只出现在 `infrastructure/redis/`；`infrastructure/health/` 不反向依赖业务层；无 `create_all`；无硬编码连接池参数。
- [ ] A34 mypy strict 与 ruff 全部通过。
- [ ] A35 既有受影响的探针断言已按 §8.5 逐条更新（不留「已知失败」）。
- [ ] A36 ADR-0025 已创建，ADR-0024 与 Phase 0.6-01 的相关段落已同步修订说明。

### 11.8 测试执行报告要求

- 报告中**必须**写明实际执行的测试命令与结果。
- **未跑的项必须写「未跑」**，不得写成「通过」（`CLAUDE.md` §6.4）。

---

## 12. 明确不在本次范围内的内容

| # | 不在范围 | 理由 |
|---|---|---|
| 1 | Prometheus 指标体系 | 本阶段是健康检查，不是指标平台 |
| 2 | Grafana 监控面板 | 同上 |
| 3 | OpenTelemetry / Jaeger / Tempo | 分布式追踪属生产化阶段（Phase 7） |
| 4 | 分布式链路追踪 | 同上 |
| 5 | 告警通知系统 | 告警渠道属部署侧与 Phase 6/7 |
| 6 | 自动故障恢复 | 健康检查只**报告**状态，不驱动恢复动作 |
| 7 | 自动重启 / 熔断系统 | 重启是编排系统的动作（依据 liveness）；熔断属运行期可靠性体系（Phase 7） |
| 8 | Agent Runtime | 与本阶段无关 |
| 9 | 业务级监控与审计 | 业务审计属 Runtime / 审批体系 |
| 10 | RabbitMQ / Milvus / MinIO 的**可运行探测实现** | 无客户端、无 SDK 依赖、无配置项、无测试实例 —— 只产出契约条款 |
| 11 | 引入 `aio-pika` / `pymilvus` / `minio` 依赖 | 违反 minimal 生产依赖策略与「不擅自增加第三方依赖」 |
| 12 | 应用容器 / Dockerfile / `deploy/docker/` 编排 | 无应用镜像；本阶段只固化约定并做编排契约测试 |
| 13 | 业务 API 的健康 / 就绪语义 | 业务接口的 503 语义由既有 `deps` 契约承担 |
| 14 | 探测结果持久化与趋势 | 见 §13.7 |
| 15 | 深就绪（业务数据新鲜度、队列积压） | 见 §13.7 |
| 16 | 修改数据库表结构 | 本阶段无表结构变更 |
| 17 | 认证与租户上下文的探针化 | 探针在版本前缀之外、面向编排系统，不做鉴权（沿用现状） |

---

## 13. 实施决策清单

### 13.1 模块与接口

**新增（Infrastructure 层）**

| 模块 | 职责 |
|---|---|
| `infrastructure/health/`（契约与编排） | `DependencyProbe` 协议、`ProbeResult`、归一化原因枚举、**TTL 缓存 + 并发合并**、探测结果聚合与就绪判定（`HealthService`） |
| `infrastructure/database/health.py` | PostgreSQL 探测实现（复用 `DatabaseResource` 的 `AsyncEngine`） |
| `infrastructure/redis/health.py` | Redis 探测实现（复用 `RedisResource.ping()`） |

**新增（Application 层）**

| 模块 | 职责 |
|---|---|
| `application/api/routers/health.py`（改造） | 端点响应映射（把 `HealthService` 的结果转成 HTTP JSON）；**不写判定逻辑** |
| `application/api/deps.py`（扩展） | `get_health_service` 访问器 |

**修改**

| 模块 | 改动 |
|---|---|
| `infrastructure/lifecycle.py` | 新增进程阶段枚举与推进接口（与 `ResourceManager` 同模块） |
| `application/api/app.py` | lifespan 中推进阶段；装配 `HealthService` 并挂 `app.state` |
| `infrastructure/config/settings.py` | 新增配置项（见 §13.4） |
| `backend/.env.example` | 同步新增配置项（配置一致性测试双向守护） |
| `infrastructure/future_contracts.py` | 三条未来资源的 `rules` 追加健康检查条款 |

**关键分层纪律**

- `infrastructure/health/` **不得** import `redis` / `sqlalchemy` 等受限 SDK —— 规则五的 SDK 归属表按**顶层包名**匹配，Redis SDK 只能在 `infrastructure/redis/`（ADR-0024 D5-5）。因此探测实现**必须**放在各自的基础设施子包里，`infrastructure/health/` 只放**与 SDK 无关**的契约与编排。
- `infrastructure/health/` 只引用**自己包内**的探测实现与各子包的**实现类**，不引用 SDK 类型。
- `infrastructure/health/` **不得**反向依赖 `application` / `runtime` / `harness`（规则二）。
- Application 层**不**写判定逻辑，只做「服务结果 → HTTP」的映射。

### 13.2 健康检查契约条款（写入 `future_contracts`）

每条未来资源的 `rules` 追加（措辞与 §6.3 表格一致）：

- RabbitMQ：健康检查复用**进程级已有连接**判断可用性，必要时 passive 声明已知 exchange / queue；**不新建连接**；有超时；失败归一化为原因枚举。
- Milvus：健康检查执行**只读元数据读取**（如 `list_collections()`）；**不写入**；有超时。
- MinIO：健康检查执行**只读元数据读取**（如 `list_buckets()`）；**不写入**；有超时。
- 通用：探测**不新建客户端 / 连接池**；探测结果按 TTL 缓存；**并发合并**；失败也缓存。

### 13.3 ADR

| ADR | 内容 | 时机 |
|---|---|---|
| **ADR-0025（新增）** | 健康检查三层模型与依赖分级；对 ADR-0024 D7 与 Phase 0.6-01 §5.4 的**显式修订**（readiness 纳入关键依赖连通性探测；Redis 检查项以独立分区呈现且不参与判定）；探测契约、缓存与并发合并口径 | 实施阶段创建 |
| ADR-0024（修订） | D7 段落追加「已由 ADR-0025 修订」指引，保留原表述以便追溯 | 实施阶段 |
| Phase 0.6-01（修订） | §5.4「readiness 零远端 IO」段落追加修订说明 | 实施阶段 |

**不新增其他 ADR。**

### 13.4 配置项

| 配置项 | 默认值 | 用途 |
|---|---|---|
| `EA_HEALTH_PROBE_TIMEOUT_SECONDS` | `2.0` | 单次探测的超时边界 |
| `EA_HEALTH_PROBE_CACHE_TTL_SECONDS` | `5.0` | 探测结果缓存 TTL |

- 走既有 `Settings` 唯一入口（`EA_` 前缀、环境变量优先、空串视为未设置），**不新增配置读取途径**（规则七）。
- 同步 `backend/.env.example`（配置一致性测试**双向**断言，漏一处即失败）。
- **不新增依赖**（规则八：连接池 / 超时类参数不得硬编码在业务代码里）。

### 13.5 装配与生命周期

- `create_app` 的 lifespan 内：`INITIALIZING` → 建立资源 → 装配 `HealthService`（注入 PostgreSQL / Redis 探测实现）→ 挂 `app.state` → `SERVING` → `yield` → `DRAINING` → 释放资源 → `STOPPED`。
- 资源建立失败 → 阶段 `FAILED`，异常继续上抛（沿用 Phase 0.6-01 §7.4 的「启动失败即释放、异常上抛」）。
- `HealthService` 在资源释放后不再执行探测（阶段判定短路）—— 避免对已释放连接池发起探测。

### 13.6 错误契约

- 探测内部异常**不冒泡**到 HTTP 层 —— 归一化为 `ProbeResult`。
- 就绪探针自身失败（`HealthService` 不可用等装配异常）→ 落到既有统一错误边界（500 + 错误信封），**不返回 503** —— 503 表示「依赖不可用」，500 表示「应用缺陷」，两者不可混同（与 `deps` 的分界一致）。

### 13.7 明确不做

- 不做「深就绪」（deep readiness）—— 不做业务表数据新鲜度、不做队列积压量、不做下游系统业务校验。
- 不做依赖探测的**独立端点**。
- 不做探测结果的历史 / 趋势存储。
- 不做依赖自动重启 / 自动重连 —— 由基础设施客户端自身的连接池语义承担。
- 不为 Redis 探测引入独立连接。

---

## 14. 交付物清单（实施阶段）

| 类别 | 内容 |
|---|---|
| 规格 | 本文档（实施后追加「实施结果（回写）」小节） |
| ADR | ADR-0025（新增）；ADR-0024 修订；Phase 0.6-01 §5.4 修订说明 |
| 生产代码 | `infrastructure/health/`（新）、`infrastructure/database/health.py`（新）、`infrastructure/redis/health.py`（新）、`infrastructure/lifecycle.py`（阶段）、`application/api/routers/health.py`（改造）、`application/api/deps.py`（扩展）、`application/api/app.py`（装配）、`infrastructure/config/settings.py`（配置项）、`infrastructure/future_contracts.py`（条款） |
| 测试 | `tests/unit/test_health_probes.py`（新）、`tests/unit/test_compose_healthchecks.py`（新）、`tests/integration/api/test_health_contract.py`（新）、`tests/integration/database/` + `tests/integration/redis/` 探测用例（新）、既有探针断言更新 |
| 配置模板 | `backend/.env.example` 增两项 |
| 依赖 | `pyyaml` 进 `test` 依赖组（仅测试期） |

---

## 15. Further Notes

- **为什么 readiness 的顶层响应要带 `phase`**：编排系统通常只看状态码，但人在排障时看的是响应体；`phase` 让「没起来」「在停」「库挂了」三种 503 在**一眼之内**可区分 —— 这三种情况的处置动作完全不同。
- **为什么可选依赖单独放 `optional` 而不是塞进 `checks`**：ADR-0024 D7 已经担心过「永远不影响判定的项会让人误以为它在起作用」。物理隔离比「加个字段说明它不影响判定」更可靠 —— 它从**结构**上杜绝了误读，而不是靠文档提醒。
- **为什么探测失败不记录异常原文**：SQLAlchemy / psycopg / redis-py 的异常消息普遍带 host、user、库名，甚至连接串片段。健康检查是**高频**且**响应体常被日志与前端消费**的路径 —— 在这里保留原文，等于开了一条稳定的凭据泄露通道。归一化原因（`connection_refused` 之类）已经足够定位问题类型。
- **为什么失败也要缓存**：健康检查的失败往往成簇发生（依赖挂掉 → 每次探针都失败 → 每次都打远端）。不缓存失败，等于用健康检查给故障依赖做持续压测 —— **探针放大故障**，是最反直觉也最常见的自伤方式。
- **为什么探测放 Infrastructure 层而不是 Application 层**：探测要拿到基础设施客户端；按基线的分层，客户端归基础设施层所有。契约与判定逻辑一并放基础设施层，可以保证「协议定义方 = 协议实现方」—— 与 Phase 0.6-01 的立场一致。
- **对既有测试的影响已被显式列出**（§8.5）—— 这些断言固化的是即将演进的行为，不是回归缺陷。实施时逐条更新并在新用例中补上对应的新行为断言，避免出现「改断言但没补覆盖」。
- **后续可能的演进**（不在本阶段）：就绪判定引入「连续失败 N 次才摘流」的迟滞窗口（防抖）；探测结果接入指标体系（Phase 7）；应用容器落地后把 `depends_on` 与 `healthcheck` 约定写进 `deploy/docker/`。

---

## 16. 实施结果（回写）

> 回写时间：2026-12-04。本节记录**实际落地**的内容、**实际执行**的测试命令与结果，
> 以及与规格的偏差。**未跑的测试项写「未跑」** —— 不写成「通过」。

### 16.1 实际落地的模块

| 类别 | 落地内容 |
|---|---|
| 新增（Infrastructure） | `infrastructure/health/contracts.py`（`DependencyProbe` 协议 / `ProbeResult` / `ProbeStatus` / `ProbeReason` 七值枚举 / `classify_reason` 归一化）、`infrastructure/health/execution.py`（`run_bounded` 超时 + 归一化唯一实现、`execute_probe` 薄封装、`is_probe_skipped` 前置判定谓词）、`infrastructure/health/service.py`（`HealthService`：TTL 缓存 + 并发合并 + 判定与分区 + 两层超时）、`infrastructure/health/__init__.py` |
| 新增（探测实现） | `infrastructure/database/health.py`（`DatabaseProbe`，只读 `SELECT 1`，复用 `DatabaseResource.engine`）、`infrastructure/redis/health.py`（`RedisProbe`，复用 `RedisResource.ping()`） |
| 修改 | `infrastructure/lifecycle.py`（新增 `ProcessPhase` 枚举与 `ProcessPhaseTracker`）、`infrastructure/config/settings.py`（新增 2 项配置）、`infrastructure/future_contracts.py`（三类未来资源的健康检查条款 + 通用条款）、`application/api/app.py`（阶段推进 + `HealthService` 装配）、`application/api/deps.py`（`get_phase_tracker` / `get_current_phase` / `get_health_service`）、`application/api/routers/health.py`（响应映射重写） |
| 配置模板 | `backend/.env.example` 增 `EA_HEALTH_PROBE_TIMEOUT_SECONDS=2.0`、`EA_HEALTH_PROBE_CACHE_TTL_SECONDS=5.0` |
| 依赖 | `pyyaml` 进 **test 依赖组**（仅测试期）；**生产依赖面不变** |

### 16.2 实际执行的测试命令与结果

> **2026-12-04 验收修复轮**重跑（修复项：H1 ~ H3 / M1 ~ M7 / L1 ~ L14）。
>
> **2026-12-04 复审修复轮**重跑（修复项：Spec 高危 1 ~ 3 / Spec 中危 4 ~ 8 /
> Standards 硬 1 ~ 2 / Standards 判断题 4 条）。**单元层跑全量**（`tests/unit`
> 本身耗时以秒计），**集成层只跑与本次改动直接相关的最小充分测试集**，
> 未跑全量集成 —— 逐条列明如下。

**本轮（复审修复轮）实际执行的命令与结果**

```bash
cd backend && uv run pytest tests/unit -q --no-cov
# → 847 passed, 4 skipped（4 skipped 为 ORM CHECK 约束的已知豁免，非失败）

cd backend && uv run pytest tests/integration/api \
    tests/integration/database/test_database_probe.py \
    tests/integration/redis/test_redis_probe.py -q --no-cov
# → 65 passed

cd backend && uv run pytest tests/integration/lifecycle -q --no-cov
# → 18 passed

cd backend && uv run pytest tests/unit/test_health_probes.py \
    tests/unit/test_health_endpoints.py \
    tests/unit/test_probe_execution.py \
    tests/unit/test_architecture_imports.py -q --no-cov
# → 118 passed

cd backend && uv run ruff check .   # → All checks passed!
cd backend && uv run mypy           # → Success: no issues found in 163 source files
```

**本轮改动对应的新增 / 改写用例**

| 文件 | 例数 | 覆盖点 |
|---|---|---|
| `tests/unit/test_health_probes.py` | 21（新增 4） | 内核兜底超时（探测违反契约时兜住）、探测自带超时时由探测实现给出原因、失败日志含 `request_id`、无请求上下文时不写空 `request_id` |
| `tests/unit/test_health_endpoints.py` | 12（新增 2） | HTTP 层 `DRAINING` 阶段（存活 200 / 就绪 503 + `phase`）、关键依赖全部正常 → 200 |
| `tests/unit/test_probe_execution.py` | 6（新增 2） | `run_bounded` 原样透传探测结果、有界执行超时归一化 |
| `tests/integration/api/test_health_contract.py` | 7（新增 1） | **关键依赖真实可达 → 就绪 200**（验收 A6，打真实测试库） |
| `tests/unit/test_architecture_imports.py` | 79 | 规则九的开关**无默认值**（必须显式传） |

**本轮未跑**：`tests/integration` 全量（只跑了 `tests/integration/api`、两个探测
文件与 `tests/integration/lifecycle` —— 本轮改动虽**涉及**
`infrastructure/database/health.py` 与 `infrastructure/redis/health.py`，
但这两个文件对应的**探测集成用例**
（`tests/integration/database/test_database_probe.py` 与
`tests/integration/redis/test_redis_probe.py`）**已跑**；
未跑的是与本轮改动**无关**的 ORM / 数据库夹具路径）；
端到端（e2e）与压测（load）用例 —— 本阶段无对应资产，也未做性能基线采集。

**上一轮（验收修复轮）实际执行的命令与结果**

```bash
cd backend && uv run pytest tests/unit -q --no-cov
# → 839 passed, 4 skipped
```

```bash
cd backend && uv run pytest tests/integration -q --no-cov
# → 1158 passed, 3 skipped（3 skipped 为破坏性脚本的授权保护，非失败）
```

**本阶段新增 / 改写的用例（逐个文件单独跑过）**

| 文件 | 结果 |
|---|---|
| `tests/unit/test_health_probes.py`（新） | 通过 |
| `tests/unit/test_probe_execution.py`（新，4 例 —— `execute_probe` 的超时 / 归一化入口） | 通过 |
| `tests/unit/test_lifecycle_phase.py`（新，8 例） | 通过 |
| `tests/unit/test_health_endpoints.py`（改写） | 通过 |
| `tests/unit/test_compose_healthchecks.py`（新，10 例） | 通过 |
| `tests/unit/test_future_resource_contracts.py`（改写，16 例） | 通过 |
| `tests/unit/test_architecture_imports.py`（改写，79 例 —— 新增**规则九**：生产标识符禁中文） | 通过 |
| `tests/unit/test_config_consistency.py`（改写，18 例 —— 新增「模板取值 == 模型默认值」） | 通过 |
| `tests/unit/test_settings.py`（改写，61 例 —— 新增健康检查两项配置的默认值 / 覆盖 / 留空） | 通过 |
| `tests/integration/api/test_readiness_resource_state.py`（改写，6 例） | 通过 |
| `tests/integration/api/test_health_contract.py`（新，6 例） | 通过 |
| `tests/integration/database/test_database_probe.py`（新，5 例 —— 含「真实不可达」） | 通过 |
| `tests/integration/redis/test_redis_probe.py`（新，5 例 —— 含「真实不可达」） | 通过 |

### 16.3 与规格的偏差（逐条）

| # | 偏差 | 原因 |
|---|---|---|
| 1 | `configuration` 项的响应形状按 §8.2 的 **JSON 示例**实现（只有 `name` / `status`），未按 §8.3「必现」表补 `critical` / `latency_ms` | §8.2 与 §8.3 在此处**自相矛盾**；以示例为准。实现上用 `CheckItem.kind`（枚举 `CheckKind.CONFIGURATION` / `CheckKind.PROBE`）让响应映射**按数据拼装**，而不是按名字硬编码 —— 两种口径切换只需改一处 |
| 2 | 就绪响应中 `checks` 含**状态为 `skipped` 的关键依赖**（如未配置数据库时的 `database`） | 与票据拆分时的裁决一致（§5 裁决表第 1 条）：`skipped` **参与判定但不阻断** |
| 3 | 关闭期**不调用** `HealthService.unbind()`，而是靠**阶段门控**短路探测 | 阶段不在 `SERVING` 时所有探测项直接返回 `skipped`，对已释放的连接池**不会**发起探测；保持响应形状稳定。`unbind()` 仍保留并有单测覆盖 |
| 4 | **超时边界的归属**：超时边界落在**探测实现内部**（`asyncio.timeout` 包裹整次探测），判定内核**另有更宽的兜底超时** | **修订原偏差**（原表述为「`HealthService` 唯一持超时、探测实现不套超时」）—— 该表述与 §6.3 正文及票据 T05 / T06 §5「超时用 `asyncio.timeout()` 包裹整次探测」**矛盾**。以票据与 §6.3 为准：只有探测实现自己知道超时后如何收尾（SQLAlchemy 的 `async with engine.connect()` 退出路径回滚并归还连接）。判定内核保留两层兜底：①**兜底超时**（值 = 探测超时 × `KERNEL_FALLBACK_TIMEOUT_FACTOR = 2.0`，**严格宽于**探测超时），探测实现**违反契约**（没有自带超时）时就绪请求最坏情况是「超时失败」而非**无限期挂住**；②**异常兜底归一化**，探测实现抛出原始异常时一律归一化，绝不外抛。**两层同值会互相掩盖**（失败原因可能从 `timeout` 退化成 `unknown`），因此兜底必须**严格宽于**探测超时。公共入口 `health/execution.run_bounded()` 是「超时 + 归一化」的**唯一实现**（探测实现与判定内核的兜底层共用同一入口）；`execute_probe()` 是它面向探测实现的一层薄封装 |
| 5 | psycopg 3.3.9 的 C 实现在建连失败时**丢失原始 `OSError`**（只剩消息文本） | 因此 `classify_reason` 增加**封闭签名表**作为兜底层（只产出枚举值，原文不进响应也不进日志）。实测「连接被拒」判为 `connection_refused`。**该兜底层按消息文本匹配**，与票据 T05 / T06 §5「不靠异常消息文本匹配」的**字面**表述冲突 —— 已在票面同步修订口径为「异常链与错误码为主路径，封闭签名表为兜底」，两处一致 |
| 6 | 生产代码标识符一律**英文**（项目 `ruff` 配置只对 `tests/**` 豁免中文标识符） | 首版实现用了中文标识符，`ruff check` 判 N801/N802/N803/N806 违规，已整体改写为英文标识符（注释与文档字符串仍为中文）。**并新增架构守卫规则九**（生产代码标识符含中文即判失败）—— `ruff` 的命名规则**不覆盖模块级常量**（如 `_ALLOWED_PHASE_TRANSITIONS` 这类中文模块级变量），只靠 ruff 守不住 |
| 7 | `mypy` 对 `yaml` 模块关闭「缺桩」告警（`pyproject.toml` 的 mypy override） | 不为一个 import 引入 `types-PyYAML` 桩包；解析结果形状由用例自身断言守护 |
| 8 | `ProbeResult` 增加 `error_type` 字段（**票面 T04 §7「`ProbeResult` 三字段」口径**之外增一个字段） | 失败日志必须含**异常类型名**（§8.4），而判定内核拿不到异常原文 —— 由探测实现把**类型名**随结果回传。该字段**只用于日志**，不进响应、不参与判定。**归因更正**：此前写作「§6.2 原为三字段」，但 §6.2 的契约形状**已包含** `error_type`；真正的原始口径在**票面 T04 §7**（「`ProbeResult` 三字段与原因枚举取值与规格一致」） |
| 9 | 组件专属异常分类器（`sqlalchemy.exc.TimeoutError` / `redis.exceptions.TimeoutError`） | 二者**都不是**内置 `TimeoutError` 的子类，通用规则按类型判不出 `timeout` —— 必须在各自探测实现内按类型补判（`sqlalchemy.exc.TimeoutError` → `timeout`，`redis.exceptions.AuthenticationError` → `authentication_failed`） |
| 10 | **执行入口从契约模块迁出**：`execute_probe` 与 `is_probe_skipped` 住在 `infrastructure/health/execution.py`，不与 `contracts.py` 同文件 | 契约（协议 / 枚举 / 结果 / 归一化规则）与**执行**（超时包裹 / 前置判定）是两种变化原因 —— 同文件时改契约会顺手改执行逻辑。`contracts.py` 只放「契约」，`execution.py` 只放「执行」。**无对外行为变化**。**修订**：原名 `skipped_result_if_unavailable` 返回 `ProbeResult | None`，「可用 → None」这一分支无法从名字读出 —— 改为谓词 `is_probe_skipped(...) -> bool`，判定语义与分支都由名字直接读出 |
| 11 | **判定内核新增 `probe_timeout_seconds` 必填参数**，`HealthService` 构造时必须显式给出探测超时 | 兜底超时由探测超时**推算**（乘 `KERNEL_FALLBACK_TIMEOUT_FACTOR`），内核必须知道探测超时才能保证兜底**严格宽于**它 —— 两者同源、无第二处配置项 |
| 12 | 失败日志**显式写入** `request_id`，不只依赖日志过滤器补写 | 过滤器（`RequestIdFilter`）只挂在**根 Handler** 上（进程启动时配置），探针日志的采集方未必经过它 —— 显式写入才能保证「这条日志自带 `request_id`」（§8.4 / 验收 A26） |
| 13 | **范围蔓延留痕**：新增架构守卫**规则九**（生产标识符禁中文），并连带把 `shared/exceptions/logging_markers.py` 的模块级常量 `_标记属性名` 改名为 `_LOGGED_MARKER_ATTR` | 规则九的**扫描面覆盖整个生产源码树** —— 一旦启用，规则九扫到的不止本阶段新增的文件，Phase 0.5E-01 遗留的中文模块级常量同样被判失败。**该常量必须改名**才能让守卫在真实源码树上绿灯。两处都在**规格 §13 之外**，故在此显式留痕（**不新增 ADR**：规则九是既有项目纪律「生产代码标识符一律英文」的机械落地，ADR-0020 / ADR-0021 已确立该纪律）。**归因更正**：该常量改名实际发生在**上一提交 `ff140a4`**，本轮 diff 不含该文件 —— 此前记作「本轮改动」不准确 |
| 14 | **「超时 + 归一化」抽成单一入口 `run_bounded()`**：探测实现自己的超时边界与判定内核的兜底超时**共用同一段代码** | 两处原本各自实现 `asyncio.timeout` → `TimeoutError` → `FAILED/TIMEOUT` + `latency_ms` 的同一形状 —— 形状重复意味着两条路径可能**各自漂移**（改一处忘了另一处）。抽出后：探测侧走 `execute_probe()`（薄封装），内核侧直接走 `run_bounded()`。**语义有一处明确差异**：内核兜底在探测实现**抛异常**时补测耗时，而探测实现**正常返回**时**原样透传**它自测的耗时（探测实现最清楚自己的耗时该怎么算）。**无对外行为变化** |

### 16.4 未落地（明确不在本阶段）

- RabbitMQ / Milvus / MinIO 的**可运行探测实现** —— 只落地了 `future_contracts` 的**契约条款**；
- 应用容器与 Dockerfile（`deploy/docker/`）、应用侧 compose 服务；
- 深就绪（业务表新鲜度 / 队列积压 / 下游业务校验）；
- 探测结果的独立端点、历史 / 趋势存储；
- 依赖自动重启 / 自动重连、熔断、告警；
- Prometheus / Grafana / OpenTelemetry 等指标与追踪体系；
- 连续失败 N 次才摘流的**迟滞窗口**。
