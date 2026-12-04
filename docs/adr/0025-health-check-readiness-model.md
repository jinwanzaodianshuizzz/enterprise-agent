# ADR-0025：健康检查三层模型与依赖分级

- **状态**：Accepted
- **日期**：2026-12-04
- **修订**：2026-12-04 —— **Phase 0.7-01 验收修复**：**D5 的超时边界归属澄清** ——
  超时边界落在**探测实现内部**（`asyncio.timeout` 包裹整次探测，
  公共入口 `health/contracts.execute_probe()`），判定内核不再套第二层超时，
  只保留异常兜底归一化；**D5 的契约形状增补 `error_type`**
  （异常**类型名**，只用于日志，绝不进响应）。
- **来源**：Phase 0.7-01 规格
  （[phase-0.7-01-health-check-and-readiness.md](../development/phase-0.7-01-health-check-and-readiness.md)）
  §4 ~ §9、§13
- **关联**：[ADR-0024](0024-redis-client-foundation.md)（Redis 客户端与基础访问能力 ——
  本 ADR **修订其 D7**）、[ADR-0022](0022-database-access-foundation.md)（数据库访问基础层）、
  [ADR-0020](0020-fastapi-application-skeleton.md)（FastAPI 应用骨架）、
  [ADR-0021](0021-fastapi-skeleton-supplementary-decisions.md)（探针路径收敛与错误信封）
- **裁决人**：项目负责人

## 问题

Phase 0.6-01 落地后，工程有了完整的资源生命周期（`ManagedResource` /
`ResourceManager` / `ResourceState`），健康探针却仍是 Phase 0.4B 的骨架形态：

- `/health/live` 恒 200，零依赖注入 —— **正确**，不需要改；
- `/health/ready` 只反映**内存态的资源状态**（`ACTIVE` / `DISABLED` / `RELEASED`），
  **零远端 IO**；
- **没有任何单个外部依赖的状态**出现在响应里。

这套做法在当时是对的：readiness 回答「进程现在能不能用」，而「依赖挂了怎么办」
被推给 `deps` 访问器翻译成 503（请求进来才失败）。

但它漏掉了编排系统真正需要的那一格信息：**「要不要放新流量进来」**。

| 缺口 | 后果 |
|---|---|
| readiness 不做连通性探测 | 数据库在运行期宕机后，readiness **仍然 200** —— 编排系统认为进程健康，继续往一个「写不进库」的进程打流量，直到请求级错误暴露问题 |
| 依赖状态不可见 | 排障的人必须去翻日志才能知道「库挂了但应用还活着」这个状态 |
| 关键 / 可选依赖没有显式声明 | 「Redis 挂了要不要摘流」每次都要重新讨论一遍 |
| 阶段不可见 | 「没起来」「在停」「库挂了」三种 503 在响应里长得一模一样，处置动作完全不同 |

同时，Phase 0.6-01 §5.4 与 ADR-0024 D7 都**明确写过**「readiness 零远端 IO」，
且给出了理由（探针每次都做往返，会把外部依赖的延迟引入每一次健康检查；
在 k8s 语境下依赖不可用的正确表达是请求返回 503，不是容器不健康）。

这不是一个可以静默推翻的立场 —— 它有当时的推理，也有真实的顾虑。
因此本 ADR **不覆盖**既有决策，而是**显式修订**它，并给出消解顾虑的工程手段。

## 决策

### D1 —— 三层健康模型

| 层 | 语义 | 判定 | 外部依赖 | 失败后果 |
|---|---|---|---|---|
| **Liveness** `/health/live` | 进程本身是否还活着、还能正常响应 HTTP | **恒定成功** | **零** | 编排系统重启进程 |
| **Readiness** `/health/ready` | 现在能不能接业务流量 | 阶段 + 关键依赖探测 + 关键资源状态 | 关键依赖的**缓存后**只读探测 | 编排系统摘流量（**不重启**） |
| **Dependency Probe** | 每个外部依赖各自的状态 | 逐依赖独立 | 按组件特性的轻量只读操作 | 参与 readiness 判定（仅 critical） |

**边界纪律**：

- liveness **绝不**引入任何外部依赖判定（ADR-0024 D7 的立场**完全保留**）；
- readiness **不做**业务级健康检查（不查业务表、不跑业务查询）；
- 依赖探测**不是第四个端点** —— 结果作为 readiness 响应的**一个分区**随行返回，
  不新增暴露面；
- **外部依赖的故障只可能让 readiness 变红，永远不会让 liveness 变红。**

### D2 —— 进程阶段状态机

readiness 的第一条判定是「阶段 == `SERVING`」。阶段与 `ResourceManager` 同属
「进程生命周期编排」关注点，因此**放在基础设施层生命周期模块**（与 `ManagedResource` /
`ResourceState` 同模块），而不是新建一层；Application 层在 lifespan 中推进阶段。

```
INITIALIZING ──资源建立成功──> SERVING ──lifespan finally──> DRAINING ──释放完成──> STOPPED
       │                                                                                
       └──资源建立失败──> FAILED（lifespan 抛错，进程退出）
```

| 阶段 | liveness | readiness | 含义 |
|---|---|---|---|
| `INITIALIZING` | 200 | **503** | 应用还没装配完 —— 接流量必然失败 |
| `SERVING` | 200 | 取决于关键依赖探测 | 正常运行 |
| `DRAINING` | 200 | **503** | 正在释放资源 —— 摘流量，但**不重启** |
| `STOPPED` | 200 | **503** | 资源已全部释放 —— 生命周期结束 |
| `FAILED` | — | — | lifespan 抛错，进程退出中，探针不再有意义 |

**liveness 在 `DRAINING` / `STOPPED` 仍返回 200**：进程仍在正常响应 HTTP，
编排系统此刻重启它只会打断优雅停机。liveness 判的是「进程死了没」，
不是「该不该继续跑」。

**阶段迁移是单向的**：不允许从 `STOPPED` 回退到 `SERVING`；非法迁移**记警告并保持原状态**，
不抛异常（探针路径不应因为一次误调用而 500）。

### D3 —— readiness 判定公式

```
ready = (进程阶段 == SERVING)
    AND (所有关键依赖的探测结果 != failed)
    AND (所有关键资源的状态 != RELEASED)
```

| 条款 | 理由 |
|---|---|
| 阶段必须是 `SERVING` | 启动期资源还没建好、关闭期资源正在释放 —— 这两个阶段接流量都必然失败 |
| 关键依赖不得 `failed` | 关键依赖不可用时，提供核心服务的链路是断的 |
| 关键资源不得已释放 | 资源已释放 = 生命周期结束，比「连不上」更严重 |

**「未启用」不等于「失败」**：关键依赖未配置（部署形态）→ 探测结果 `skipped` →
**不阻断就绪**（与 Phase 0.6-01 §5.4「`DISABLED` 被豁免」一致）。
「是否必需」由启动期配置校验兑现，「此刻是否可用」由探测兑现 —— 两者不重叠。

### D4 —— 依赖分级是**代码里的显式声明**

每个探测实现自带 `critical: bool`；readiness 响应的两个分区由它**派生**，
而不是靠名字推断。

| 依赖 | 级别 | 依据 | 探测失败时 |
|---|---|---|---|
| PostgreSQL | **关键** | 基线 §13：Runtime 状态事实来源 | readiness → **503**，流量被摘 |
| Redis | **可选** | 基线 §13.4：缓存 / Pub/Sub / 限流 / 协调，非事实来源，生产不强制配置 | readiness 仍 **200**，结果列在 `optional` 分区 |
| RabbitMQ | 未来：API 可选 / Worker 关键 | 订阅型资源，消费进程必须连通才能工作 | 待接入时按角色定级 |
| Milvus | 未来：API 可选 / RAG Worker 关键 | 仅知识检索链路依赖 | 待接入时按角色定级 |
| MinIO | 未来：API 可选 / RAG Worker 关键 | 仅文档原件存储依赖 | 待接入时按角色定级 |

**响应分区是物理隔离**：判定项在 `checks`，非判定项在 `optional`，两者**不混列**。
这是对 ADR-0024 D7 中「响应体里出现一个永远不影响判定的项，只会让人误以为它在起作用」
这一顾虑的正面回应 —— 用**结构**杜绝误读，而不是靠文档提醒。

### D5 —— 探测契约

所有探测实现遵循同一套**行为**要求（执行手段按组件差异化）：

| 要求 | 约束 |
|---|---|
| **只读** | 绝不执行业务写入，不产生业务副作用 |
| **轻量** | 单次往返、单条最简语句；不扫描、不列举大量对象 |
| **有超时** | 单次探测有独立超时边界（`EA_HEALTH_PROBE_TIMEOUT_SECONDS`，默认 2.0 秒）；**超时边界在探测实现内部**（`asyncio.timeout` 包裹整次探测），判定内核不套第二层超时，只保留异常兜底归一化 |
| **复用客户端** | **不得**新建客户端 / 新建连接池；一律走 Phase 0.6 已有的资源对象 |
| **异常归一化** | 内部异常一律转为**枚举原因**，不外抛原始异常、不透出异常原文 |
| **结果可缓存** | 按 TTL 缓存（成功与失败都缓存） |
| **并发可合并** | 同一依赖的并发探测合并为一次实际执行（single-flight） |

**契约形状**（Protocol，非鸭子类型）：

```
DependencyProbe:
    name      -> str      # 稳定标识，与资源 name 对齐
    critical  -> bool     # 是否关键依赖
    async check() -> ProbeResult

ProbeResult:
    status    -> ok | failed | skipped
    reason    -> 归一化原因枚举 | None
    latency_ms -> int
    error_type -> str | None   # 异常**类型名**；只用于日志，绝不进响应
```

**归一化原因枚举**（固定集合，不自由文本）：
`timeout` / `connection_refused` / `connection_reset` / `authentication_failed` /
`dns_failure` / `not_ready` / `unknown`。

**`skipped` 与 `failed` 必须区分**：前者是「部署形态」，后者是「故障」。
把未配置误报成失败，会让开发 / 测试环境整天显示红色。

### D6 —— 缓存与并发合并

| 机制 | 规则 |
|---|---|
| **结果缓存** | 每次成功**或失败**的探测结果都按 TTL 缓存（`EA_HEALTH_PROBE_CACHE_TTL_SECONDS`，默认 5.0 秒） |
| **失败也缓存** | 故障期间探测不反复打远端 —— 健康检查不应放大故障面的压力 |
| **并发合并** | 同一依赖的并发探测**合并为一次**实际执行；后来的请求等待并复用同一结果 |
| **缓存失效** | **拉取式** —— 下一个请求触发重探测；不引入后台定时任务（不新增线程 / 定时器） |
| **阶段联动** | 进程不在 `SERVING` 时**不执行任何探测**（资源可能已释放），直接返回 `skipped` |

**这一组机制同时消解了 Phase 0.6-01 §5.4 与 ADR-0024 D7 的核心顾虑**：
「每次往返引入延迟」的前提是「每请求一次往返」；TTL 缓存把远端往返频率从
「每请求」降到「每 TTL」，前提已不成立。

### D7 —— 对既有决策的**显式修订**

| 既有立场 | 本 ADR 的处理 | 理由 |
|---|---|---|
| liveness 绝不受外部依赖影响（ADR-0024 D7） | **完全保留** | 无异议 |
| readiness 零远端 IO（Phase 0.6-01 §5.4） | **修订** | 「请求返回 503」解决的是**已进来的请求**怎么办，解决不了**要不要放新流量进来**。摘流是编排系统的动作，它需要 readiness 给出否定答案 |
| 「每次往返引入延迟」的顾虑 | **以工程手段消解** | TTL 缓存 + 并发合并（D6） |
| Redis 不新增检查项、判定零改动（ADR-0024 D7） | **实质保留 + 字面修订** | Redis 的定位（缓存 / Pub/Sub / 限流 / 协调，非事实来源，生产不强制配置）没变；变的是「完全不出现」→「出现但明确不影响判定」，且放在独立分区 |
| readiness 不单列「永远不影响判定的项」 | **遵守** | 用 `optional` 分区物理隔离消解该顾虑 |

**既有文档的原文一律保留**，只追加修订指引 —— ADR-0024 D7 与 Phase 0.6-01 §5.4
均已追加「已由 ADR-0025 修订」的说明段，便于追溯。

### D8 —— 敏感信息边界（硬约束）

- 响应**只由受控枚举与固定结构**拼装；**没有任何一处**把异常对象 `str()` 后放进响应。
- 响应**绝不**包含：连接串 / 口令 / 用户名 / Token / API Key / 主机名 / IP / 端口 /
  库名 / 桶名 / 异常原文 / 堆栈 / 内部文件路径。
- `latency_ms` 是唯一来自运行期的数值。
- **理由**：SQLAlchemy / psycopg / redis-py 的异常消息普遍带 host、user、库名，
  甚至连接串片段。健康检查是**高频**且**响应体常被日志与前端消费**的路径 ——
  在这里保留原文，等于开了一条稳定的凭据泄露通道。

### D9 —— 错误契约

- 探测内部异常**不冒泡**到 HTTP 层 —— 归一化为 `ProbeResult`。
- 就绪探针**自身**失败（`HealthService` 不可用等装配异常）→ 落到既有统一错误边界
  （500 + 错误信封），**不返回 503** —— 503 表示「依赖不可用」，
  500 表示「应用缺陷」，两者不可混同（与 `deps` 的分界一致）。

### D10 —— 编排侧的区分：容器健康 ≠ 应用就绪

- **容器 healthcheck 只用 liveness** —— 容器健康问的是「这个容器进程还活着吗」；
  用 readiness 做容器健康检查，会在数据库宕机时触发容器重启，
  而数据库宕机**不该**通过重启应用来解决（重启也连不上）。
- **readiness 失败 ≠ 容器重启** —— readiness 失败由编排系统**摘流量**表达，
  不触发重启。
- 基础设施容器的 `depends_on` 使用 `condition: service_healthy`；
  `start_period` 给出启动窗口内的失败豁免。

### D11 —— 分层落位

| 模块 | 职责 | SDK |
|---|---|---|
| `infrastructure/health/`（契约与编排） | `DependencyProbe` / `ProbeResult` / 归一化原因 / TTL 缓存 + 并发合并 / 聚合与判定（`HealthService`） | **无**（规则五：SDK 归属按顶层包名匹配） |
| `infrastructure/database/health.py` | PostgreSQL 探测（复用 `DatabaseResource` 的 `AsyncEngine`） | sqlalchemy / psycopg |
| `infrastructure/redis/health.py` | Redis 探测（复用 `RedisResource.ping()`） | redis |
| `application/api/routers/health.py` | 端点响应映射（服务结果 → HTTP JSON） | — |
| `application/api/deps.py` | `get_health_service` 等访问器 | — |

- `infrastructure/health/` **不 import** 任何受限 SDK，**不反向依赖**
  `application` / `runtime` / `harness`；
- 具体探测实现**必须**放在各自的基础设施子包里；
- **Application 层不写判定逻辑**，只做「服务结果 → HTTP」的映射。

## 影响

- `/health/live` 的对外语义**不变**（恒 200），只是响应体**新增** `phase` 字段。
- `/health/ready` 的响应结构**扩展**：顶层新增 `phase`，新增 `optional` 分区，
  判定项从 `{status, environment, checks}` 变为 `{status, environment, phase, checks, optional}`。
  **既有断言须同步更新**（规格 §8.5），不留「已知失败」。
- 弃用别名 `/healthz` / `/readyz`（ADR-0021 D1）**保留**，语义与状态码与规范路径**完全一致**。
- 新增**两个**配置项（探测超时、缓存 TTL），走 `Settings` 唯一入口，生产依赖面**不变**。
- RabbitMQ / Milvus / MinIO 三类未来资源的接入契约**追加健康检查条款** ——
  条款先行，接入当天对着抄。
- **本 ADR 不推进 Phase 2**：只交付健康检查模型与就绪判定。
- 明确**不做**：深就绪、探测独立端点、探测结果历史 / 趋势存储、
  依赖自动重启 / 自动重连（由基础设施客户端自身的连接池语义承担）。

## 替代方案

| 方案 | 不采纳的理由 |
|---|---|
| 保持 readiness 零远端 IO | 数据库运行期宕机时 readiness 仍 200 —— 编排系统继续把流量打向一个写不进库的进程 |
| 用 readiness 做容器 healthcheck | 数据库宕机触发容器重启；重启也连不上数据库，只是把「摘流」变成「反复重启」 |
| liveness 也探测依赖 | 外部依赖故障会让编排系统反复重启一个其实能服务的进程 |
| 可选依赖失败也让 readiness 503 | Redis 抖动造成无谓摘流 —— Redis 不是事实来源 |
| 可选依赖结果塞进 `checks` | 靠「加个字段说明它不影响判定」防误读不可靠；物理隔离才可靠 |
| 引入 Prometheus / Grafana / OpenTelemetry | 本阶段目标是让现有探针**语义正确**，不是引入可观测性体系；另立 ADR 决策 |
| 引入熔断 / 自动恢复 | 属于 Tool Executor 与客户端连接池语义的范畴，不在健康检查职责内 |
| 探测结果后台定时刷新 | 引入线程 / 定时器，新增资源面；拉取式失效已足够 |

## 来源与追溯

- 规格：[Phase 0.7-01 规格](../development/phase-0.7-01-health-check-and-readiness.md)
  §4（liveness）、§5（readiness）、§6（探测策略）、§7（状态管理）、
  §8（HTTP 接口）、§9（Docker Compose）、§13（实施决策清单）。
- 工单：`docs/development/phase-0.7-01-tickets.md`（EA-0701-T01 ~ T10）。
- 被本 ADR 修订的文档：ADR-0024 D7、Phase 0.6-01 §5.4。
