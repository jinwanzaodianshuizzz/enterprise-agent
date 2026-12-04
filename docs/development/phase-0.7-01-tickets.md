# Phase 0.7-01 · Ticket 拆分索引与票面

> 本页是 **Phase 0.7-01（应用健康检查与基础设施就绪状态管理）** 的票据拆分结果，
> 由 **Phase 0.7-02（票据拆分任务）** 产出。
>
> - **唯一需求依据** 是
>   [`phase-0.7-01-health-check-and-readiness.md`](./phase-0.7-01-health-check-and-readiness.md)
>   （下称「规格」）。**不引入规格未定义的功能**。
> - 内部编号 `EA-0701-Txx` 用于代码注释与提交信息追溯。
> - **本阶段不新增 GitHub Issue**（父票与子票待项目负责人确认后再开）——
>   本页**同时承载票面全文**，票面可直接进入 TDD，不依赖外部系统。
> - **架构决策**：规格 §13.3 要求新增 **ADR-0025**，并修订 ADR-0024 D7 与
>   Phase 0.6-01 §5.4 —— 由 **T01** 落地，**不静默覆盖**既有 ADR。

---

## 一、票一览

| 内部编号 | 标题 | 阻塞于（Blocked by） | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-0701-T01` | 决策留痕：ADR-0025 新建 + ADR-0024 D7 修订 + Phase 0.6-01 §5.4 修订说明 + 未来资源健康检查契约条款 | 无（可立即开始） | 文档 + 契约 | ✅ 已完成 |
| `EA-0701-T02` | 进程阶段状态机（`ProcessPhase` 枚举 + 实例级阶段持有者与推进接口） | T01 | Infrastructure | ✅ 已完成 |
| `EA-0701-T03` | 配置项扩展（探测超时 / 缓存 TTL + `.env.example` 双向同步） | 无（可立即开始） | Infrastructure / 配置 | ✅ 已完成 |
| `EA-0701-T04` | 健康检查契约与判定内核（协议 / 结果 / 原因枚举 / TTL 缓存 / 并发合并 / `HealthService` 判定与分区） | T02、T03 | Infrastructure | ✅ 已完成 |
| `EA-0701-T05` | PostgreSQL 探测实现（复用 `DatabaseResource` 引擎，只读 `SELECT 1`） | T04 | Infrastructure | ✅ 已完成 |
| `EA-0701-T06` | Redis 探测实现（复用 `RedisResource.ping()`） | T04 | Infrastructure | ✅ 已完成 |
| `EA-0701-T07` | 接入层装配与 HTTP 响应契约（lifespan 阶段推进、`HealthService` 装配、依赖访问器、`phase`/`checks`/`optional` 响应、别名一致） | T02、T04、T05、T06 | Application | ✅ 已完成 |
| `EA-0701-T08` | 探针端到端与真实依赖集成测试 + 既有探针断言更新 | T07 | 测试 | ✅ 已完成 |
| `EA-0701-T09` | 编排契约测试与容器健康检查约定（`pyyaml` 进 test 组、compose 契约用例、约定写入文档） | 无（可立即开始） | 测试 + 文档 | ✅ 已完成 |
| `EA-0701-T10` | 阶段文档与索引同步（规格回写、`CLAUDE.md` §7、票据索引） | T01 ~ T09 全部 | 文档 | ✅ 已完成 |

**不新增**：Prometheus / Grafana / OpenTelemetry 等可观测性体系、RabbitMQ / Milvus / MinIO
的可运行探测实现、Agent Runtime、应用容器与 Dockerfile、业务表结构变更（规格 §12）。

---

## 二、阻塞图与推荐实施顺序

```text
T01 决策留痕 ──┬─→ T02 阶段状态机 ─┐
               │                    ├─→ T04 判定内核 ─┬─→ T05 PG 探测 ─┐
T03 配置项 ────┴────────────────────┘                 │                ├─→ T07 装配与 HTTP 契约 ─→ T08 集成测试 ─┐
                                        └─→ T06 Redis 探测 ───────────┘                                          │
                                                                                                                ├─→ T10 文档同步
T09 编排契约测试与容器约定 ──────────────────────────────────────────────────────────────────────────────────────┘
```

**可立即开始**：`T01`、`T03`、`T09`（三者互不阻塞，可并行）。
**收敛点**：`T04` —— 判定内核是所有探测实现与接入层装配的共同前置。
**关键路径**：`T01 → T02 → T04 → T05/T06 → T07 → T08 → T10`。

### 推荐实施顺序

| 轮次 | 票 | 说明 |
|---|---|---|
| 1 | **T01** | 决策先落纸。规格 §5.2 明确本阶段**偏离** ADR-0024 D7 与 Phase 0.6-01 §5.4 —— 不先留痕，后续代码就没有「被允许改」的依据 |
| 1 | **T03**、**T09** | 与 T01 无依赖，可并行。T03 是纯配置增量；T09 是纯新增守护测试 |
| 2 | **T02** | 阶段状态机是就绪判定三条款之一（阶段必须是 `SERVING`），且要被 T07 的 lifespan 推进 |
| 3 | **T04** | 判定内核。**建议先写单元测试再实现**（规格 §10.1：一个接缝优先 —— 端点与单测打同一套判定代码） |
| 4 | **T05**、**T06** | 两个探测实现互不阻塞，可并行。各自带真实依赖集成用例 |
| 5 | **T07** | 接入层装配与响应契约。**本票会打破既有探针断言** —— 允许暂红，但不得留「已知失败」 |
| 6 | **T08** | 端到端与真实依赖集成测试 + 既有断言逐条更新（不留「已知失败」，规格 A35） |
| 7 | **T10** | 文档收尾 |

> **建议先做 T01 与 T09 的理由**：T01 是「允许改什么」的授权来源；T09 是纯新增守护，
> 越早落地，后续每张票的改动都自动被守护覆盖。

---

## 三、规格章节 ↔ Ticket 映射

| 规格章节 | 覆盖票 |
|---|---|
| §4 Liveness 设计 | T02、T04、T07、T08 |
| §5 Readiness 设计（三条款判定 / 依赖分级 / 判定矩阵） | T01、T04、T07 |
| §6.1 统一探测契约 | T04 |
| §6.2 契约形状与归一化原因枚举 | T04 |
| §6.3 组件差异化检查手段（PG / Redis） | T05、T06 |
| §6.4 未接入组件处置 | T01、T04（无假实现） |
| §7.1 进程阶段状态机 | T02、T07 |
| §7.2 依赖探测状态三态 | T04 |
| §7.3 缓存与并发合并 | T03、T04 |
| §7.4 初始化失败 vs 运行期异常 | T02、T07 |
| §8.1 端点清单 | T07 |
| §8.2 响应结构 | T07 |
| §8.3 字段契约与分区纪律 | T04、T07 |
| §8.4 敏感信息边界 | T04、T05、T06、T07、T08 |
| §8.5 既有响应契约差异 | T07、T08 |
| §9 Docker Compose 集成 | T09 |
| §10 测试策略与矩阵 | T04、T05、T06、T07、T08、T09 |
| §11 验收标准 A1~A36 | 见下表 |
| §12 不在范围内的内容 | 全票（硬约束） |
| §13.1 模块与接口 | T02、T04、T05、T06、T07 |
| §13.2 健康检查契约条款 | T01 |
| §13.3 ADR | T01 |
| §13.4 配置项 | T03 |
| §13.5 装配与生命周期 | T02、T07 |
| §13.6 错误契约 | T07 |
| §13.7 明确不做 | 全票（硬约束） |

### 验收项覆盖核对（规格 §11）

| 验收项 | 覆盖票 |
|---|---|
| A1 liveness 恒 200 | T07、T08 |
| A2 liveness 含 `phase` | T02、T07 |
| A3 liveness 零外部 IO | T04、T07、T08 |
| A4 `/healthz` 与 `/health/live` 一致 | T07 |
| A5 未初始化 → 503 | T07、T08 |
| A6 运行中且关键依赖正常 → 200 | T07、T08 |
| A7 关闭后 → 503 | T02、T08 |
| A8 关键依赖失败 → 503 + `reason` | T04、T07、T08 |
| A9 可选依赖失败 → 仍 200 + `optional` 分区 | T04、T07、T08 |
| A10 关键依赖未启用 → `skipped` 不阻断 | T04、T05、T08 |
| A11 探测超时 → `failed` + `timeout`，不 500 | T04、T05、T06、T08 |
| A12 `checks` / `optional` 物理隔离 | T04、T07、T08 |
| A13 `/readyz` 与 `/health/ready` 一致 | T07 |
| A14 PG 复用同一连接池 | T05、T08 |
| A15 PG 只读、无写入 | T05、T08 |
| A16 Redis 复用已有客户端与 `ping()` | T06、T08 |
| A17 探测有超时边界（可配置） | T03、T04、T05、T06 |
| A18 异常归一化，响应与日志无异常原文 | T04、T05、T06、T08 |
| A19 未接入组件无假实现 | T01、T04、T08 |
| A20 结果被缓存 | T04 |
| A21 失败结果同样被缓存 | T04 |
| A22 缓存过期后重新探测 | T04 |
| A23 并发 N 次 → 恰好 1 次实际探测 | T04、T08 |
| A24 非 `SERVING` 阶段不探测 | T04、T07 |
| A25 响应不含敏感信息 | T07、T08 |
| A26 探测失败日志不含异常原文 | T04、T05、T06、T08 |
| A27 既有敏感断言扩展后仍通过 | T08 |
| A28 compose 契约测试通过 | T09 |
| A29 容器健康检查只用 liveness 的约定已入文档 | T09 |
| A30 `depends_on: condition: service_healthy` 约定已入文档 | T09 |
| A31 未新增生产依赖（`pyyaml` 仅 test 组） | T09 |
| A32 配置走 `Settings` 唯一入口 + `.env.example` 双向同步 | T03 |
| A33 架构守卫通过 | T04、T05、T06 |
| A34 mypy strict 与 ruff 通过 | 每票 |
| A35 既有受影响的探针断言已逐条更新 | T07、T08 |
| A36 ADR-0025 已创建，既有 ADR 已同步修订 | T01 |

---

## 四、票面

### EA-0701-T01：决策留痕（ADR-0025 + 既有 ADR 修订 + 未来资源契约条款）

**1. 实施目标**

把本阶段对既有决策的**显式修订**落成正式留痕，并给未接入组件留下**接入时的强制对照表** ——
让后续开发者不必重新发明「怎么探、超时多少、要不要新建连接」。

**2. 当前代码现状**

- `docs/adr/` 最新编号为 `0024-redis-client-foundation.md`；**ADR-0025 号段空闲**
  （曾预留的 #53「ADR-0025《统一配置管理》」已明确作废，见该 Issue 评论）。
- ADR-0024 **D7** 现行表述：「readiness **不新增 Redis 检查项，判定逻辑零改动**」「零远端 IO」——
  与本阶段立场**冲突**，必须修订而不能静默覆盖。
- `docs/development/phase-0.6-01-infrastructure-lifecycle.md` **§5.4** 表述
  「readiness 判定零远端 IO」—— 同样需要修订说明。
- `backend/src/enterprise_agent/infrastructure/future_contracts.py`：
  `FUTURE_RESOURCE_CONTRACTS` 已登记 rabbitmq / milvus / minio 三条契约，
  每条带 `rules` 文本元组，**尚无健康检查条款**。

**3. 修改文件或模块范围**

- 新增：`docs/adr/0025-health-check-readiness-model.md`
- 修改：`docs/adr/README.md`（索引补录）
- 修改：`docs/adr/0024-redis-client-foundation.md`（D7 追加「已由 ADR-0025 修订」指引，**保留原表述**以便追溯）
- 修改：`docs/development/phase-0.6-01-infrastructure-lifecycle.md`（§5.4 追加修订说明）
- 修改：`backend/src/enterprise_agent/infrastructure/future_contracts.py`（三条契约 `rules` 追加健康检查条款）
- 修改：`backend/tests/unit/test_future_resource_contracts.py`（条款断言）

**4. 前置依赖**

无。

**5. 具体实施要求**

- ADR-0025 必须覆盖：三层健康模型（liveness / readiness / dependency probe）、
  依赖分级（critical / optional 及其基线依据）、readiness 三条款判定公式、
  `checks` / `optional` 分区纪律、探测契约七条工程要求、TTL 缓存 + 并发合并口径、
  **对 ADR-0024 D7 与 Phase 0.6-01 §5.4 的显式修订说明**。
- 每项决策必须写明**替代方案与否决理由**（沿用 ADR-0014 体例）。
- ADR-0024 D7 的修订采用**追加指引**方式，**不删除原文**。
- `future_contracts` 三条 `rules` 追加的条款措辞**必须与规格 §6.3 表格一致**（同一处文本，避免两处漂移）：
  - rabbitmq：复用**进程级已有连接**判断可用性，必要时对已知 exchange / queue 做 passive 声明；**不新建连接**；有超时；失败归一化为原因枚举。
  - milvus：只读元数据读取（如 `list_collections()`）；**不写入**；有超时。
  - minio：只读元数据读取（如 `list_buckets()`）；**不写入**；有超时。
  - 通用（追加到三条）：探测**不新建客户端 / 连接池**；结果按 TTL 缓存；**并发合并**；**失败也缓存**。
- **不新增第二个 ADR**，**不引入** rabbitmq / milvus / minio 的任何 SDK、配置项或测试栈实例。

**6. 测试要求**

- `tests/unit/test_future_resource_contracts.py` 增加断言：三条契约的 `rules`
  均含健康检查关键条款（不新建连接 / 只读 / 超时 / TTL 缓存 / 并发合并 / 失败也缓存），
  且**不得**出现「新建连接」「写入」类放行表述。
- 守护性质：新增将来接入的客户端时，条款缺失即失败。

**7. 验收标准**

- [ ] `docs/adr/0025-health-check-readiness-model.md` 存在，覆盖上述全部决策点与替代方案。
- [ ] `docs/adr/README.md` 索引已补录。
- [ ] ADR-0024 D7 保留原文并追加修订指引；Phase 0.6-01 §5.4 追加修订说明。
- [ ] `future_contracts.py` 三条契约条款已追加，措辞与规格 §6.3 一致。
- [ ] `tests/unit/test_future_resource_contracts.py` 通过。
- [ ] 仓库内**无** rabbitmq / milvus / minio 的探测实现、SDK 依赖或配置项。

---

### EA-0701-T02：进程阶段状态机

**1. 实施目标**

让「这个进程处在哪个阶段」成为**可查询的事实**，而不是靠翻日志推断 ——
并且这个事实**不因后台配置更新而改变**、**不跨实例串味**。

**2. 当前代码现状**

- `backend/src/enterprise_agent/infrastructure/lifecycle.py` 现有 `ResourceState`
  三态（`DISABLED` / `ACTIVE` / `RELEASED`）与 `ManagedResource` 协议、`ResourceManager` 编排器。
  **无任何进程阶段概念** —— 现状里「启动窗口」「优雅停机」「已关闭」在探针上完全不可区分。
- `application/api/routers/health.py` 的 liveness 响应只有 `status` / `app` / `version`。
- 规格 §7.1 要求阶段归属**基础设施层生命周期模块**（与 `ManagedResource` / `ResourceState` 同模块），
  Application 层在 lifespan 中推进阶段。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/infrastructure/lifecycle.py`
- 新增测试：`backend/tests/unit/test_lifecycle_phase.py`

**4. 前置依赖**

- `EA-0701-T01`（阶段语义与 ADR-0025 一致后才动代码）。

**5. 具体实施要求**

- 在 `infrastructure/lifecycle.py` 新增 `ProcessPhase` 枚举，取值**恰为**五个：
  `INITIALIZING` / `SERVING` / `DRAINING` / `STOPPED` / `FAILED`。
- 新增**实例级**阶段持有者（不引入模块级全局单例）：
  - 初始值 `INITIALIZING`；
  - 提供推进接口（`mark_serving()` / `mark_draining()` / `mark_stopped()` / `mark_failed()`
    或等价的一组显式方法）；
  - 提供只读查询属性。
  **必须实例级**：同一测试进程内会多次 `create_app()`，模块级全局会让实例之间互相污染。
- **单向前进**语义：阶段推进**只允许**沿 `INITIALIZING → SERVING → DRAINING → STOPPED`
  方向前进；`FAILED` 只在启动失败路径出现。**禁止回退**（防止释放过程中的异常把阶段写回 `SERVING`）。
- **零外部 IO**：阶段查询不得触发任何连接或命令（与 `ResourceState` 同一纪律，规格 §3.3）。
- 阶段**不依赖配置**、**不依赖外部依赖状态** —— 它表达的是「生命周期走到哪一步」。
- **不引入**后台线程、定时器或任何异步任务。

**6. 测试要求**

`tests/unit/test_lifecycle_phase.py`（层标记 `unit`）：

- 初始状态为 `INITIALIZING`；
- 推进到 `SERVING` 后查询为 `SERVING`；
- `SERVING → DRAINING → STOPPED` 依次推进后查询正确；
- **回退被拒**：对 `STOPPED` 再次推进到 `SERVING` 不改变状态（断言具体行为，不猜实现）；
- 两个实例互不影响（实例级语义的守护断言）；
- 阶段查询**不触发远端 IO**（构造时不连接任何外部服务即可断言）。

**7. 验收标准**

- [ ] `ProcessPhase` 五态齐全且取值与规格 §7.1 一致。
- [ ] 阶段持有者为**实例级**，多实例互不污染。
- [ ] 阶段单调前进，不可回退。
- [ ] 阶段查询零远端 IO。
- [ ] 单元测试全绿；`ruff` / `mypy` 通过。

---

### EA-0701-T03：配置项扩展（探测超时 / 缓存 TTL）

**1. 实施目标**

让探测的**超时边界**与**缓存 TTL** 成为**进程级配置**，而不是硬编码在代码里 ——
使「探针不把 API 线程拖住」「探针不成为压力源」这两条承诺可按部署形态调节。

**2. 当前代码现状**

- `backend/src/enterprise_agent/infrastructure/config/settings.py`：27 个字段，
  变量名 `EA_<字段名大写>`，**唯一配置入口**（架构守卫规则七：除
  `infrastructure/config/` 外，生产代码不得直读环境变量）。
- `backend/.env.example`：与 `Settings` **双向**对齐，由
  `tests/unit/test_config_consistency.py` 守护。
- `tests/unit/test_settings.py` 覆盖错误可定位 / 多错聚合 / 环境矩阵。
- **无**任何健康检查相关配置项。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/infrastructure/config/settings.py`
- 修改：`backend/.env.example`
- 修改：`backend/tests/settings.py`（`build_app_settings()` 显式给值）
- 修改：`backend/tests/unit/test_config_consistency.py`、`backend/tests/unit/test_settings.py`

**4. 前置依赖**

无。

**5. 具体实施要求**

- 新增**恰好两个**配置项（规格 §13.4）：

  | 字段 | 环境变量 | 默认值 | 用途 |
  |---|---|---|---|
  | `health_probe_timeout_seconds` | `EA_HEALTH_PROBE_TIMEOUT_SECONDS` | `2.0` | 单次探测的超时边界 |
  | `health_probe_cache_ttl_seconds` | `EA_HEALTH_PROBE_CACHE_TTL_SECONDS` | `5.0` | 探测结果缓存 TTL |

- 走既有 `Settings` 唯一入口（构造参数 > 环境变量 > 默认值，**空串视为未设置**）。
- **不新增**任何其他配置读取途径（规则七）；**不硬编码**超时 / TTL 于业务代码（规则八）。
- `backend/.env.example` **双向**同步 —— 模板与模型任一侧漏改即测试失败。
- `tests/settings.py` 的 `build_app_settings()` 对两个新字段**显式给值**（确定性优先于默认）。
- **不新增**生产依赖；两个配置项**不得**是机密项。

**6. 测试要求**

- `tests/unit/test_config_consistency.py`：模板 ↔ 模型双向对齐仍然通过。
- `tests/unit/test_settings.py`：新增两例 —— 默认值生效（`2.0` / `5.0`）；
  环境变量覆盖生效；空串视为未设置（回落到默认值）。
- **不新增**本票专属测试文件 —— 沿用既有配置测试资产即可。

**7. 验收标准**

- [ ] 两个配置项按 `EA_` 前缀命名，默认值与规格一致。
- [ ] `.env.example` 双向同步，配置一致性测试通过。
- [ ] 生产代码无新的环境变量直读；连接池 / 超时类参数无硬编码。
- [ ] `ruff` / `mypy` 通过。

---

### EA-0701-T04：健康检查契约与判定内核

**1. 实施目标**

产出**唯一一套**判定代码：依赖探测协议、归一化结果、TTL 缓存、并发合并、
就绪判定与响应分区 —— 端点与单元测试打的是**同一套**逻辑（规格 §10.1「一个接缝优先」）。

**2. 当前代码现状**

- `backend/src/enterprise_agent/infrastructure/` 下现有：`lifecycle.py`、`resource_sets.py`、
  `future_contracts.py`、`redaction.py`、`config/`、`database/`、`redis/`、`logging/`。
  **无 `health/` 包**。
- 现有就绪判定在 `application/api/routers/health.py` 的 `_build_dependency_checks()` 里：
  **只看内存态资源状态，零远端 IO**，失败项才进 `checks`，每项只有 `name` / `status`。
- 架构守卫规则五（SDK 归属唯一，**数据化**）已生效：`redis` SDK 只允许出现在
  `infrastructure/redis/`；未登记的第三方 SDK 导入同样判失败。
- 架构守卫规则二：`infrastructure/**` 不得 import `application` / `runtime` / `harness`。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/infrastructure/health/`（建议 `contracts.py` 契约 +
  `service.py` 编排；具体文件切分由实施者决定，但**必须**在包内）
- 新增测试：`backend/tests/unit/test_health_probes.py`
- 可能修改：`backend/tests/unit/test_architecture_imports.py`（若需为 `infrastructure/health/`
  增加「不得 import 受限 SDK」的显式断言）

**4. 前置依赖**

- `EA-0701-T02`（阶段语义）、`EA-0701-T03`（超时 / TTL 取值来源）。

**5. 具体实施要求**

**契约（Infrastructure 层，与 SDK 无关）**

- `DependencyProbe` **Protocol**（规格 §6.2 要求是协议而非鸭子类型）：
  - `name -> str`（与资源 `name` 对齐，如 `database` / `redis`）；
  - `critical -> bool`；
  - `async check() -> ProbeResult`。
- `ProbeResult`：`status`（`ok` / `failed` / `skipped`）、`reason`（**仅 `failed` 时有值**）、
  `latency_ms`（`int`；`skipped` 时为 `0`）、`error_type`（异常**类型名**，**仅 `failed` 时有值**；
  只进日志，绝不进响应）。
  **（修订追加，2026-12-04 复审修复轮）** 原文只列三字段 —— 实施时增补 `error_type`
  （第四个字段）。失败日志必须含异常**类型名**，而判定内核拿不到异常原文，
  只能在归一化的那一刻把类型名一起记下来。详见规格 §16.3 偏差 #8。
- **归一化原因枚举**（**有限集合，不含任何自由文本**）：
  `timeout` / `connection_refused` / `connection_reset` / `authentication_failed` /
  `dns_failure` / `not_ready` / `unknown`。
- `ProbeStatus`（三态）与 `ProbeReason`（枚举）**独立** —— `skipped` 不是失败原因。

**判定与编排（`HealthService`）**

- 就绪判定 = 三条款**同时**成立（规格 §5.1）：
  1. 进程阶段 `== SERVING`；
  2. 所有**关键**依赖的探测结果 `!= failed`；
  3. 所有**关键资源**状态 `!= RELEASED`。
- 分区纪律（规格 §8.3）：
  - `checks` = **判定项** = `configuration` + **全部关键依赖探测项**（含 `skipped`）——
    每一项都参与 200 / 503 判定；
  - `optional` = **非判定项** = **全部可选依赖探测项** —— 每一项都**不**参与判定；
  - 两区**物理隔离**，不混列。
- 关键 / 可选由探测实现**自带** `critical` 声明，**不隐式推断**。

**缓存与并发合并**

- 结果缓存：成功**与失败**都按 TTL 缓存（TTL 取自配置项）。
- 并发合并（single-flight）：同一依赖的并发探测**合并为一次**实际执行，
  后到的请求等待并复用同一结果。
- **拉取式**失效：过期后由下一个请求触发重探测 —— **不引入**后台定时任务 / 线程。
- 阶段联动：进程**不在 `SERVING`** 时**不执行任何探测**，全部返回 `skipped`。

**超时边界分两层**

- **探测实现自己的超时边界**（第一层，主）—— 由 `execute_probe()` 用
  `asyncio.timeout()` 包裹**整次探测**；只有探测实现知道超时后该如何释放资源。
- **判定内核的兜底超时**（第二层，宽）—— 值 = 探测超时 ×
  `KERNEL_FALLBACK_TIMEOUT_FACTOR`（2.0），**严格宽于**第一层。
  **（修订追加，2026-12-04 复审修复轮）** 原文只要求「探测有超时」；
  实施时补上内核兜底层 —— 探测实现**违反契约**（没有自带超时）时，
  就绪请求最坏情况是「超时失败」，而不是**无限期挂死**。
  两层**同值会互相掩盖**（失败原因从 `timeout` 退化成 `unknown`），
  故兜底必须**严格更宽**。
- `HealthService` 构造参数 `probe_timeout_seconds` **必填**（与各探测实现的
  配置值同源）—— 内核据此推算兜底超时，不得依赖默认值隐式推导。

**异常与日志纪律**

- 探测内部异常**一律归一化**为原因枚举，**不向外抛原始异常**。
- 探测失败日志**只含**：依赖名、归一化原因、异常**类型名**、阶段、request_id；
  **不含异常原文**（原文含 host / user / 库名）。
- **不把任何异常对象 `str()` 后放进响应或日志**。

**分层纪律（硬约束）**

- `infrastructure/health/` **不得** import `redis` / `sqlalchemy` 等 SDK
  （规则五按顶层包名匹配；Redis SDK 只能在 `infrastructure/redis/`）。
- `infrastructure/health/` **不得**反向依赖 `application` / `runtime` / `harness`（规则二）。
- **不得**出现 `infrastructure/health/` ↔ `infrastructure/database/` 的循环导入：
  - 契约（Protocol / 结果 / 枚举）放 `infrastructure/health/`；
  - **PG / Redis 的 SDK 异常归一化**放在各自子包（`infrastructure/database/health.py` /
    `infrastructure/redis/health.py`），把 SDK 异常映射到共享的原因枚举；
  - `HealthService` **只接受注入的探测对象**，**不 import** 具体实现类；
  - 具体实现的**装配**在接入层完成（见 T07）。

**6. 测试要求**

`tests/unit/test_health_probes.py`（层标记 `unit`，类别 `contract`）覆盖：

- 关键依赖 `failed` → 判定不就绪；
- 可选依赖 `failed` → 判定**仍就绪**；
- 关键依赖 `skipped`（未启用）→ **不阻断**就绪；
- 探测异常 → 归一化为 `failed` + 原因枚举，**结果中不含异常原文**；
- 探测超时 → 原因 `timeout`；
- 第二次判定命中缓存（探测执行次数不增加）；
- **失败结果同样被缓存**（故障期不反复打远端）；
- 缓存过期后重新执行探测；
- 并发 N 次判定 → 实际探测执行**恰好 1 次**；
- 非 `SERVING` 阶段 → **不执行任何探测**；
- 分区纪律：`checks` 内每项都参与判定、`optional` 内每项都不参与。

**Mock 纪律**（`enterprise-backend-testing` §4）：

- 允许**替身**探测对象（实现 `DependencyProbe` 协议的自定义 fake，制造失败 / 超时 / 慢响应）；
- **禁止 mock** PostgreSQL / Redis 行为 —— 那些走真实实例（T05 / T06 / T08）。
- **不 `sleep`**：超时路径用「永不完成」的替身协程，由 `asyncio.timeout` 判定。

**7. 验收标准**

- [ ] 契约为 Protocol；`ProbeResult` 三字段与原因枚举取值与规格一致。
  **（修订追加，2026-12-04 复审修复轮）** 实施时 `ProbeResult` **增补第四个字段**
  `error_type`（异常**类型名**，只用于日志，绝不进响应）—— 失败日志必须含
  异常类型名，而判定内核拿不到异常原文。详见规格 §16.3 偏差 #8。
- [ ] 判定三条款、`checks` / `optional` 分区纪律按规格实现。
- [ ] TTL 缓存、失败缓存、并发合并（恰好 1 次）、拉取式失效均通过单测。
- [ ] 非 `SERVING` 阶段零探测。
- [ ] `infrastructure/health/` 无 SDK import、无反向依赖、无循环导入（架构守卫通过）。
- [ ] 响应 / 日志中无异常原文。
- [ ] `ruff` / `mypy` 通过。

---

### EA-0701-T05：PostgreSQL 探测实现

**1. 实施目标**

让「PostgreSQL 现在能不能连上」成为**可判定的事实**，且探测本身**不新建连接池、
不写业务数据、不产生新资源面**。

**2. 当前代码现状**

- `backend/src/enterprise_agent/infrastructure/database/resource.py`：`DatabaseResource`
  持有 `AsyncEngine`（`pool_pre_ping=True`）与 `session_factory`，`name == "database"`，
  `state` 三态，`configured` 属性，`redacted_url()`。
- `backend/src/enterprise_agent/infrastructure/database/engine.py`：
  `create_engine(settings)` / `create_session_factory(engine)`；连接池参数全部来自 `Settings`
  （架构守卫规则八：连接池参数不得硬编码）。
- **无任何探测实现**；当前对数据库的连通性判断**只存在于**就绪探针的内存态资源状态。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/infrastructure/database/health.py`
- 新增测试：`backend/tests/integration/database/`（探测用例文件）

**4. 前置依赖**

- `EA-0701-T04`。

**5. 具体实施要求**

- 探测实现**显式实现** `DependencyProbe` 协议：`name == "database"`、**`critical == True`**、
  `async check() -> ProbeResult`。
- **复用** `DatabaseResource` 已持有的 `AsyncEngine` —— **同一连接池**，
  **不新建引擎、不新建池**（规格 §6.3 与架构守卫规则八）。
- 只执行单条只读语句 `SELECT 1`（或等价的最简只读语句），
  **不触碰任何业务表**，**不产生任何写入**。
- 超时用 `asyncio.timeout()` 包裹**整次探测**，超时归一化为原因 `timeout`。
- **未启用**（资源 `DISABLED` / `configured == False`）→ 返回 `skipped`，
  **不是** `failed`（未配置是部署形态，不是故障）。
- 异常归一化在本模块内完成（此处可 import `sqlalchemy`），
  映射到共享原因枚举：`timeout` / `connection_refused` / `connection_reset` /
  `authentication_failed` / `dns_failure` / `not_ready` / `unknown`。
  **映射依据异常链与错误码**，不靠异常消息文本匹配。
  **（修订追加，2026-12-04 复审修复轮）** 上句「不靠异常消息文本匹配」
  指的是**主路径**；当驱动把底层异常转成字符串、结构化信息已丢失时
  （psycopg 的 C 实现即如此），按**封闭签名表**兜底 —— 只产出枚举值，
  原文既不进响应也不进日志。详见规格 §16.3 偏差 #5。
- 失败日志只记：依赖名、归一化原因、异常**类型名**、阶段、request_id；
  **不记异常原文**（SQLAlchemy / psycopg 的异常消息含 host 与 user）。
- **不得**为探测单独配置连接池参数。

**6. 测试要求**

`tests/integration/database/`（层标记 `integration`，类别 `contract`）：

- 对**真实** PostgreSQL 探测成功，`latency_ms` 为合理整数；
- 探测**复用同一连接池**：探测前后查询服务端 `pg_stat_activity` 的**连接数不增长**；
- 探测**只读**：探测前后目标库**无新增写入痕迹**（业务表计数不变）；
- 指向**关闭端口**时探测返回 `failed` + `connection_refused`（或实际归一化原因），
  **不抛异常**；
- 超时路径：可控替身 + `asyncio.timeout` 判定为 `timeout`。

**7. 验收标准**

- [ ] 探测复用 `DatabaseResource` 同一引擎，服务端连接数不增长。
- [ ] 只执行只读语句，无写入痕迹。
- [ ] 超时 / 连接失败均归一化为原因枚举，**无异常原文外泄**。
- [ ] 未启用时返回 `skipped`。
- [ ] 集成用例通过；`ruff` / `mypy` 通过。

---

### EA-0701-T06：Redis 探测实现

**1. 实施目标**

让「Redis 现在能不能 PING 通」成为**可判定的事实**，且**不出现第二套 Redis 入口**。

**2. 当前代码现状**

- `backend/src/enterprise_agent/infrastructure/redis/resource.py`：`RedisResource`
  持有原生 `redis.asyncio.Redis` 客户端与 `RedactedConnectionPool`，
  `name == "redis"`，**已有 `async ping() -> bool`**（未启用时抛 `RuntimeError`），
  `configured` 属性，`redacted_url()`。
- `backend/src/enterprise_agent/infrastructure/redis/client.py`：
  `create_redis_client(settings)` / `RedactedConnectionPool`。
- **无任何探测实现**。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/infrastructure/redis/health.py`
- 新增测试：`backend/tests/integration/redis/`（探测用例文件）

**4. 前置依赖**

- `EA-0701-T04`。

**5. 具体实施要求**

- 探测实现**显式实现** `DependencyProbe` 协议：`name == "redis"`、**`critical == False`**
  （基线 §13.4：Redis 非事实来源，生产不强制配置）、
  `async check() -> ProbeResult`。
- **复用** `RedisResource` 的现有客户端与**已有的 `ping()`** ——
  **不新建客户端、不新建连接池**（规格 §6.3；ADR-0024 D5-5：Redis 访问始终收口在基础设施层）。
- **未启用**（`configured == False`）→ 返回 `skipped`（**不是** `failed`）。
- 超时用 `asyncio.timeout()` 包裹整次探测 → 归一化为 `timeout`。
- 异常归一化在本模块内完成（此处可 import `redis`），映射到共享原因枚举。
  **映射依据异常链与错误码**；只有驱动把底层异常转成字符串、
  结构化信息已丢失时，才按**封闭签名表**兜底（只产出枚举值）。
  **（修订追加，2026-12-04 复审修复轮）** 同 T05 §5：主路径不靠消息文本，
  封闭签名表只作兜底层。
- 失败日志只记：依赖名、归一化原因、异常**类型名**、阶段、request_id；**不记异常原文**
  （redis-py 异常消息含 host / 口令片段）。
- Redis 探测**不得**读写任何键。

**6. 测试要求**

`tests/integration/redis/`（层标记 `integration`，类别 `contract`）：

- 对**真实** `redis-test` 实例探测成功（`PING`）；
- 指向**关闭端口**时返回 `failed` + 归一化原因，**不抛异常**；
- 超时路径归一化为 `timeout`；
- **未启用**（无 `EA_REDIS_URL`）时返回 `skipped`。

**7. 验收标准**

- [ ] 复用已有客户端与 `ping()`，无第二个 Redis 入口。
- [ ] 未启用 → `skipped`；失败 → `failed` + 原因枚举；无异常原文外泄。
- [ ] 集成用例通过；`ruff` / `mypy` 通过。

---

### EA-0701-T07：接入层装配与 HTTP 响应契约

**1. 实施目标**

把判定内核接到 HTTP 上：`/health/live` 恒 200 且带 `phase`；
`/health/ready` 按三条款判定，返回 `phase` + `checks` + `optional`；
别名与规范路径**语义完全一致**。

**2. 当前代码现状**

- `backend/src/enterprise_agent/application/api/routers/health.py`：
  - liveness 返回 `{"status": "alive", "app": ..., "version": ...}`，**无 `phase`**，
    刻意不注入配置、不访问外部依赖；
  - readiness 依赖 `get_settings(request)` 与 `_collect_resources(request)`，
    判定**零远端 IO**，返回 `{"status", "environment", "checks"}`，
    `checks` 每项只有 `name` / `status`，**失败项才出现**；
  - 别名路由 `/healthz` / `/readyz` 通过直接 `await liveness(request)` /
    `await readiness(request, response)` 复用 —— **保持这一复用方式**。
- `backend/src/enterprise_agent/application/api/deps.py`：
  `get_settings` / `get_database_resource` / `get_redis_resource` / `get_redis_client` /
  `get_session_factory`；**只交出值，不做鉴权判定**。
- `backend/src/enterprise_agent/application/api/app.py`：
  lifespan 内 `configure_logging` → `build_resources(ProcessRole.API, resolved)` →
  `manager.start_all()` → 挂 `app.state.resources` / `app.state.database` / `app.state.redis`
  → `yield` → `manager.stop_all()` → 清空 `app.state.database` / `app.state.redis`
  （**编排器登记保留**）。
- **无** `get_health_service` 访问器；**无**阶段推进调用。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/application/api/app.py`
- 修改：`backend/src/enterprise_agent/application/api/deps.py`
- 修改：`backend/src/enterprise_agent/application/api/routers/health.py`
- 修改：`backend/tests/unit/test_health_endpoints.py`（既有断言更新）
- 修改：`backend/tests/integration/api/test_readiness_resource_state.py`（既有断言更新）

**4. 前置依赖**

- `EA-0701-T02`、`EA-0701-T04`、`EA-0701-T05`、`EA-0701-T06`。

**5. 具体实施要求**

**lifespan 装配与阶段推进（规格 §13.5）**

顺序必须是：`INITIALIZING` → 建立资源 → **装配 `HealthService`**（注入 PG / Redis 探测实现）
→ 挂 `app.state` → `SERVING` → `yield` → `DRAINING` → 释放资源 → `STOPPED`。

- 资源建立失败 → 阶段 `FAILED`，异常**继续上抛**（沿用 Phase 0.6-01 §7.4：
  启动失败即逆序释放、异常上抛）。
- `HealthService` 挂 `app.state`（**可被测试替换** —— A3「liveness 零外部 IO」需要
  用计数替身证明探测执行次数为 0）。

**依赖访问器**

- `deps.py` 新增 `get_health_service(request)`，从 `app.state` 取出；
  **未装配**时抛 `RuntimeError`（装配异常 = 500），与既有 `_resolve_resource` 口径一致。

**端点响应**

`GET /health/live`（恒 200）：

```json
{"status": "alive", "app": "...", "version": "...", "phase": "SERVING"}
```

- **零外部 IO**、不注入配置；**不触发任何探测**。
- `phase` 取自阶段持有者。

`GET /health/ready`（200 / 503）：

```json
{
  "status": "ready",
  "environment": "production",
  "phase": "SERVING",
  "checks": [{"name": "configuration", "status": "ok"},
             {"name": "database", "status": "ok", "critical": true, "latency_ms": 3}],
  "optional": [{"name": "redis", "status": "ok", "critical": false, "latency_ms": 1}]
}
```

- **字段契约**（规格 §8.3）：
  - 顶层：`status` / `environment` / `phase` / `checks` / `optional` —— **五个字段恒现**；
  - `checks` 内项：`name` / `status` 必现；关键依赖项另带 `critical`（恒 `true`）与
    `latency_ms`；`failed` 项附 `reason`；
  - `optional` 内项：`name` / `status` / `critical`（恒 `false`）与 `latency_ms`；
    `failed` 项附 `reason`；
  - `configuration` 项沿用既有 `{name, status}` 形状（**不带** `critical` / `latency_ms`）；
  - `reason` **仅** `failed` 时出现，取值**只来自归一化原因枚举**。
- `optional` **恒存在**（可为空数组）—— 响应形状稳定。
- **就绪探针自身失败**（`HealthService` 不可用等**装配异常**）→ 落既有统一错误边界
  （500 + 错误信封），**不返回 503**（503 = 依赖不可用，500 = 应用缺陷，规格 §13.6）。
- 别名 `/healthz` / `/readyz` 与规范路径**语义与状态码完全一致**（沿用现有直接复用方式）。

**敏感信息边界（硬约束）**

- 响应**只由受控枚举与固定结构**拼装；**没有任何一处**把异常对象 `str()` 后放进响应。
- 响应**绝不**包含：连接串 / 口令 / 用户名 / Token / API Key / 主机名 / IP / 端口 /
  库名 / 桶名 / 异常原文 / 堆栈 / 内部文件路径。
- `latency_ms` 是唯一来自运行期的数值。

**既有断言更新（规格 §8.5，本票负责「改到绿」，T08 负责「补齐新覆盖」）**

`tests/unit/test_health_endpoints.py`：

- `test_就绪探针返回就绪状态` —— `app` 夹具**不跑 lifespan** → 阶段为 `INITIALIZING`
  → 就绪 **503**。改为「未进入 lifespan → 503 且 `phase == INITIALIZING`」。
- `test_探针不依赖任何外部服务` —— 同因，liveness 仍 200，readiness 改为 503；
  用例名与断言同步调整（不再断言 readiness 200）。
- `test_兼容别名路径可用` —— `/readyz` 在未进入 lifespan 时为 **503**；
  断言改为「别名与规范路径**状态码与结构一致**」。

`tests/integration/api/test_readiness_resource_state.py`：

- `test_就绪响应结构与既有契约一致` —— 顶层键集合由 `{status, environment, checks}`
  改为 `{status, environment, phase, checks, optional}`；项结构按新契约改。
- `test_未启用的可选资源不影响就绪` —— `checks` 的项名断言由恰好 `["configuration"]`
  改为「`configuration` 在 `checks` 中；`redis` 出现在 `optional` 且为 `skipped`」。
- `test_资源被释放后就绪探针报告不就绪` —— `redis` 释放后落在 **`optional`** 分区
  （不再进 `checks`）；就绪不就绪的理由改为**阶段**（`STOPPED`）与关键项状态。
- `test_外部依赖不可达时就绪判定不变` —— 前提**仍成立**（Redis 是可选依赖），
  但断言需按新响应结构改写。
- `test_存活探针在资源不可用时仍成功` —— 仍 200，可追加 `phase` 断言。

**6. 测试要求**

- 本票**不要求全绿**：允许既有断言暂红，但**必须逐条列出「改了什么、为什么」**。
- 允许**替身** `HealthService`（实现协议的自定义 fake）用于制造失败 / 超时场景；
  **禁止 mock** PostgreSQL / Redis 的行为。
- `ruff` / `mypy` 必须通过。
- **必须**实际运行并**如实报告**：`tests/unit/test_health_endpoints.py`、
  `tests/integration/api/test_readiness_resource_state.py`、
  `tests/unit/test_architecture_imports.py`、`tests/unit/test_config_consistency.py`。
  未跑的项写「未跑」，不得写成「通过」。

**7. 验收标准**

- [ ] lifespan 阶段推进顺序正确；启动失败 → `FAILED` 且异常上抛。
- [ ] liveness 恒 200、含 `phase`、**零探测**。
- [ ] readiness 三条款判定生效，响应含五个顶层字段，`checks` / `optional` 物理隔离。
- [ ] 别名与规范路径语义与状态码一致。
- [ ] 探针自身故障 → 500 错误信封（不是 503）。
- [ ] 响应不含任何敏感信息（含异常原文）。
- [ ] 既有探针断言**逐条更新**，不留「已知失败」。
- [ ] `ruff` / `mypy` 通过。

---

### EA-0701-T08：探针端到端与真实依赖集成测试

**1. 实施目标**

用**真实** PostgreSQL / Redis 与**进程内 ASGI** 调用，把三层模型的关键路径一次验完 ——
阶段流转、关键依赖故障摘流、可选依赖故障降级、并发合并、敏感信息边界。

**2. 当前代码现状**

- `backend/tests/_support/asgi.py`：`asgi_client(app)` —— httpx + `ASGITransport`，
  **进程内调用，不起 uvicorn、不占端口**。
- `backend/tests/integration/api/test_readiness_resource_state.py` 已用
  `asgi_lifespan.LifespanManager` 做 lifespan 进出 —— **本阶段沿用**。
- `backend/tests/integration/database/`：会话级独立临时库 + 逐用例事务回滚；
  `backend/tests/integration/redis/`：独立 `redis-test` 实例（16379）+ 逐用例 key 前缀。
- `tests/unit/test_architecture_imports.py`：规则一/二/五/七/八。
- 既有 `tests/integration/api/test_resource_dependency.py`：依赖不可用 → 503 语义。

**3. 修改文件或模块范围**

- 新增：`backend/tests/integration/api/test_health_contract.py`
- 可能修改：`backend/tests/integration/database/`、`backend/tests/integration/redis/`
  （探测集成用例的补充）
- 修改：`backend/tests/unit/test_health_endpoints.py`（补齐新覆盖）

**4. 前置依赖**

- `EA-0701-T07`。

**5. 具体实施要求**

- **端到端用例**（`tests/integration/api/test_health_contract.py`，层标记 `integration`，
  类别 `contract`）：
  - 进入 lifespan 后 `/health/live` 200 且 `phase == "SERVING"`；
  - **未进入 lifespan** 的应用 → `/health/ready` **503**、`phase == "INITIALIZING"`；
  - lifespan 退出后 → `/health/ready` **503**、`phase == "STOPPED"`；
  - **关键依赖真实可达**（数据库指向**真实测试库**）→ **200**、`status == "ready"`，
    `checks` 中该项 `ok`（验收 A6）；
    **（修订追加，2026-12-04 复审修复轮）** 原文只列了**不可达**路径 ——
    「全部正常」这一路在 HTTP 层**只由替身内核**覆盖过，真实依赖正常时的
    端到端行为**没有用例**。补一条打**真实测试库**的用例。
  - **关键依赖真实不可达**（数据库指向关闭端口）→ 503，`checks` 中该项 `failed` 且带 `reason`；
  - **可选依赖真实不可达**（Redis 指向关闭端口）→ **200**，`optional` 中该项 `failed`，
    且 `checks` **不含**该项；
  - 别名 `/healthz` / `/readyz` 与规范路径语义一致；
  - **并发**打 `/health/ready` → 远端往返次数**不随并发线性增长**；
  - 响应**全文**不含敏感特征串（连接串、口令、主机、异常类名等）。
- **真实依赖用例**：
  - PG 探测对真实库成功，`latency_ms` 合理；探测前后**服务端连接数不增长**；
  - Redis 探测对真实实例成功；
  - 探测期间**不产生业务数据**（无写入痕迹）。
- **单测补齐**（`tests/unit/test_health_endpoints.py`）：
  - liveness **不触发任何外部 IO** —— 替换 `app.state` 上的 `HealthService` 为计数替身，
    断言探测执行次数**为 0**（规格 A3）；
  - 响应体**不含**敏感特征串（连接既有断言并扩展）。
- **Mock 纪律**：外部系统**一律真实实例**；替身只替换**本系统自己的协议实现**；
  **不 `sleep`** 等待。

**6. 测试要求**

- 跑法：`cd backend && uv run pytest tests/integration/api -q`、
  `uv run pytest tests/integration/database -q`、`uv run pytest tests/integration/redis -q`、
  `uv run pytest tests/unit -q`。
- **必须如实报告实际执行的命令与结果**；未跑的项写「未跑」。
- 集成测试需要 `deploy/compose/compose.test.yaml` 的 PG（15432）与 Redis（16379）实例在跑。

**7. 验收标准**

- [ ] 阶段三态（`INITIALIZING` / `SERVING` / `STOPPED`）端到端验证通过。
- [ ] 关键依赖不可达 → 503 + `reason`；可选依赖不可达 → 200 + `optional` 分区。
- [ ] 并发探针不放大远端往返。
- [ ] PG 探测前后服务端连接数不增长；探测无写入痕迹。
- [ ] 响应全文不含敏感特征串；liveness 探测执行次数为 0。
- [ ] `ruff` / `mypy` 通过。

---

### EA-0701-T09：编排契约测试与容器健康检查约定

**1. 实施目标**

把「容器级健康检查只打 liveness、readiness 失败 ≠ 容器重启、启动顺序由编排保证」
这三条约定**固化下来并可被测试锁定**，同时防止将来新增基础设施服务**漏配** `healthcheck`。

**2. 当前代码现状**

- `deploy/compose/compose.yaml`（开发栈）：7 个服务
  （`postgres` / `redis` / `rabbitmq` / `minio` / `milvus-etcd` / `milvus-minio` / `milvus`），
  **每个都有 `healthcheck`**，含 `test` / `interval` / `timeout` / `retries` / `start_period`。
- `deploy/compose/compose.test.yaml`（测试栈）：2 个服务（`postgres-test` / `redis-test`），
  **都有 `healthcheck`**，含 `test` / `interval` / `timeout` / `retries`，
  **但缺 `start_period`**。
- `depends_on` 仅 `milvus` 使用 `condition: service_healthy`。
- **无任何应用容器**（`deploy/compose/README.md` 明示「只负责基础设施，不含任何应用进程」）。
- `pyyaml` 目前**只是 `uvicorn[standard]` 的传递依赖**（环境中已可见 `yaml 6.0.4`），
  **未在依赖声明中显式登记** —— 直接 import 传递依赖是脆弱的。

**3. 修改文件或模块范围**

- 修改：`backend/pyproject.toml`（`test` 依赖组显式声明 `pyyaml`）
- 新增：`backend/tests/unit/test_compose_healthchecks.py`
- 修改：`deploy/compose/compose.test.yaml`（补 `start_period`，见裁决）
- 修改：`deploy/compose/README.md`（写入容器健康检查约定）
- 修改：`backend/uv.lock`（`uv lock` 重新解析）

**4. 前置依赖**

无。

**5. 具体实施要求**

**依赖**

- 在 `[dependency-groups].test` 中**显式**声明 `pyyaml`（版本约束跟随当前锁定版本）。
- **生产依赖面不变**（规格 §9.3 / A31）。

**compose 契约用例**（`tests/unit/test_compose_healthchecks.py`，层标记 `unit`）：

- 解析 `deploy/compose/compose.yaml` 与 `deploy/compose/compose.test.yaml`；
- 断言**每个服务都定义了 `healthcheck`**，且含 `test` / `interval` / `timeout` / `retries` /
  `start_period`；
- 断言**当前不存在应用服务**（服务名集合不含 `api` / `agent_worker` / `tool_worker` 等）——
  锁定「compose 不含应用容器」这一现状，将来落地应用服务时**显式改写**该断言；
- 断言依赖顺序使用 `condition: service_healthy` 而非裸 `depends_on` 列表
  （对**确有** `depends_on` 的服务断言；无 `depends_on` 的服务**不要求**）。
- **不依赖 Docker 守护进程** —— 纯静态 YAML 解析。

**裁决：测试栈缺 `start_period`**

规格 §9.3 要求 `start_period` 一并断言，而 `compose.test.yaml` 两个服务缺该字段。
**裁决**：**补齐** `compose.test.yaml` 两个服务的 `start_period`，
使「所有服务 healthcheck 五字段齐全」成为**单一断言**（避免按文件分叉的例外规则）。
`compose.test.yaml` 是**测试栈专用**编排，补 `start_period` 不影响生产编排。

**容器健康检查约定（写入 `deploy/compose/README.md`）**

必须写明（规格 §9.2）：

| 约定 | 理由 |
|---|---|
| 容器 `healthcheck` **只用 liveness** | 容器健康检查失败常被编排系统当作重启依据；依赖抖动不应引发重启风暴 |
| **readiness 失败 ≠ 容器重启** | readiness 失败的正确后果是**摘流量**（k8s readinessProbe / LB 摘除），不是重启进程 |
| 应用容器 `depends_on` 用 `condition: service_healthy` | 启动顺序由编排保证，不靠应用自己重试 |
| `start_period` 要留足 | 启动期阶段为 `INITIALIZING`，此时 readiness 503 是**正确**的 |
| 基础设施容器的 `healthcheck` 与应用的 readiness **是两回事** | 前者判「容器进程是否正常」，后者判「应用能否接业务流量」；不得互相替代 |

**不落地**：应用容器、Dockerfile、`deploy/docker/` 编排、镜像。
`deploy/compose/compose.yaml` **不新增**任何应用服务。

**6. 测试要求**

- `tests/unit/test_compose_healthchecks.py` 全绿。
- `uv lock --check` 通过（依赖声明与锁文件一致）。
- `uv run ruff check . && uv run mypy` 通过。
- **不跑** compose 集成测试（本票不依赖 Docker 守护进程）。

**7. 验收标准**

- [ ] `pyyaml` 在 `test` 组显式声明；生产依赖未变；`uv.lock` 已更新且 `--check` 通过。
- [ ] 两个 compose 文件的**每个服务**都有五字段齐全的 `healthcheck`。
- [ ] 「compose 不含应用服务」断言存在。
- [ ] 容器健康检查约定已写入 `deploy/compose/README.md`，含「readiness 失败 ≠ 容器重启」。
- [ ] `depends_on: condition: service_healthy` 约定已写入文档。
- [ ] `ruff` / `mypy` 通过。

---

### EA-0701-T10：阶段文档与索引同步

**1. 实施目标**

让仓库里的**阶段描述**与**实际实现**一致 —— 规格回写、`CLAUDE.md` §7 落地描述、
票据索引 —— 避免下一阶段读到过时的健康检查口径。

**2. 当前代码现状**

- `docs/development/phase-0.7-01-health-check-and-readiness.md` 状态为「**待实施**」，
  **无**「实施结果（回写）」小节。
- `CLAUDE.md` §7 的阶段落地描述**尚无** Phase 0.7-01 条目
  （最新条目为 Phase 0.6-01）。
- `docs/adr/README.md` 的 ADR 索引由 T01 更新。
- 仓库既有惯例：规格文档末尾追加「实施结果（回写）」小节（见 Phase 0.6-01 文档）。

**3. 修改文件或模块范围**

- 修改：`docs/development/phase-0.7-01-health-check-and-readiness.md`（追加「实施结果（回写）」）
- 修改：`CLAUDE.md`（§7 追加 Phase 0.7-01 落地描述）
- 修改：`docs/development/phase-0.7-01-tickets.md`（本文件：补「实现状态」列的实际进度）
- 可能修改：`docs/architecture/agent-harness-runtime-boundary.md`（**仅当**实现与该文件冲突时才动）

**4. 前置依赖**

- `EA-0701-T01` ~ `EA-0701-T09` 全部完成。

**5. 具体实施要求**

- 规格文档追加「实施结果（回写）」小节：实际落地的模块、**实际执行的测试命令与结果**
  （**未跑的项写「未跑」**，不得写成「通过」）、与规格的偏差说明（如有）。
- `CLAUDE.md` §7 追加 Phase 0.7-01 条目，沿用既有写法：落地模块清单、
  测试资产清单、**未落地**清单（RabbitMQ / Milvus / MinIO 探测、应用容器、
  指标体系等）、本阶段**新增 ADR** 说明。
- 本页补齐各票「实现状态」列（实际进度，与 Issue 的 open/closed 状态独立）。
- **不新增**重复文档、不新增审计报告。

**6. 测试要求**

- 不适用（本票不写代码）。**必须**核对回写内容与实际测试报告一致。

**7. 验收标准**

- [ ] 规格文档有「实施结果（回写）」小节，测试结论与实际执行一致。
- [ ] `CLAUDE.md` §7 含 Phase 0.7-01 落地描述与未落地清单。
- [ ] 本页票据状态与实际进度一致。
- [ ] 报告中未跑的测试项明确写「未跑」。

---

## 五、待确认裁决（规格留白处）

规格未逐字覆盖的三处，本拆分已按工程判断取定；**若项目负责人另有意见，改这一处即可，
不必重排票面**。

| # | 留白点 | 本拆分取定 | 理由 |
|---|---|---|---|
| 1 | `checks` 分区是否包含 **状态为 `skipped` 的关键依赖** | **包含** —— `checks` = `configuration` + 全部关键依赖探测项（含 `skipped`）；`optional` = 全部可选依赖探测项 | 「`checks` 内每一项都参与判定」与「`skipped` 不阻断就绪」并不冲突：`skipped` 项**参与判定且不阻断**。若改为不出现，排障时将看不出「这个依赖压根没启用」 |
| 2 | `compose.test.yaml` 两个服务缺 `start_period`，与规格 §9.3「一并断言」冲突 | **补齐** `start_period`，保持「五字段齐全」的单一断言 | 避免按文件分叉的例外规则；测试栈编排改动不影响生产栈 |
| 3 | 未进入 lifespan 的应用，阶段持有者是否存在于 `app.state` | **存在且为 `INITIALIZING`** —— 阶段持有者在 `create_app()` 时即创建并挂载，lifespan 只负责推进 | 否则未进入 lifespan 时无 `phase` 可报，规格 A5（`phase == INITIALIZING`）无法满足 |

---

## 六、全票通用约束

- **规格是唯一需求依据** —— 不增加规格未定义的功能。
- **不重复实现 Phase 0.6-01 已有能力**（资源生命周期、三态语义、角色化资源集合、
  未来资源契约）—— 本阶段只**新增**探测与判定，不改资源管理语义。
- **不擅自增加第三方依赖** —— `pyyaml` 仅进 `test` 组（T09）。
- **不引入** Prometheus / Grafana / OpenTelemetry 等可观测性体系。
- **不提前实现 Agent Runtime**。
- **不新增**大量 ADR / 审计报告 / 重复文档 —— 只新增 ADR-0025（T01）。
- **不修改数据库表结构**。
- 每票结束前必须执行**与本次改动直接相关**的最小充分测试集，
  并**如实报告实际跑了什么、结果如何**（`CLAUDE.md` §6.4）。
- 全部票完成后才允许跑全量回归，且**跑之前先说明代价**。
