# Phase 2.0e · Ticket 拆分索引与票面

> 本页是 **Phase 2.0e（切片 E · 接入层与配置发布）** 的票据拆分结果。
>
> - **唯一需求依据** 是
>   [`phase-2.0e-access-and-config-publication.md`](./phase-2.0e-access-and-config-publication.md)（下称「规格」）。
>   **不引入规格未定义的功能**；规格未覆盖处的分叉点已在 §一逐条裁决并落到对应票。
> - 内部编号 `EA-2E0-Txx` 用于代码注释与提交信息追溯。
> - **本阶段不新增 GitHub Issue**（沿用第二代承载方式，见 `docs/development/README.md` §三）。
> - 决策留痕：[ADR-0041](../adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md)
>   （切片归属与前置条件，已 Accepted）+ [ADR-0038](../adr/0038-task-idempotency-key-source.md)
>   （幂等键来源契约）+ [ADR-0035](../adr/0035-task-level-idempotency-key.md)（服务端幂等键），
>   由 **T07** 落地回填，**不静默覆盖**既有 ADR。

---

## 一、票一览

| 内部编号 | 标题 | 阻塞于（Blocked by） | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-2E0-T01` | 配置快照**只读**仓储（`application/config/repository.py`） | 无（可立即开始） | Application · 配置域 | ✅ 已实施 |
| `EA-2E0-T02` | seed 脚本发布配置三级链（GLOBAL config + 租户级 snapshot） | T01（需复用只读仓储的判存在逻辑） | 运维脚本 | ✅ 已实施 |
| `EA-2E0-T03` | `Idempotency-Key` 解析件（`application/api/idempotency.py`） | 无（可立即开始） | Application · API | ✅ 已实施 |
| `EA-2E0-T04` | Task 创建端点（路由 + 编排服务 + API 装配） | T01、T03 | Application | ✅ 已实施 |
| `EA-2E0-T05` | Worker 回写 assistant 消息（带 `task_id` / `run_id`） | 无（可立即开始） | 组合层 · Runtime | ✅ 已实施 |
| `EA-2E0-T06` | 端到端集成测试（接入层 → Outbox → MQ → Worker → 消息带 `task_id`） | T04、T05 | 测试 | ✅ 已实施 |
| `EA-2E0-T07` | 文档回填（台账 / 根 README / R3 指针 / `CLAUDE.md` / 规格） | T01 ~ T06 全部 | 文档 | ✅ 已实施 |

> **不单独占票的三项**（规格已明确，避免票据冗余）：
> - **配置仓储的「只读」约束**随 **T01** 落地 —— 它不是一项独立功能，而是那个文件的
>   **形状约束**（不得出现写方法）；拆票反而会让人以为「写方法是别的票的事」；
> - **端点的响应形态、错误码、状态码映射**随 **T04** 落地 —— 它们是**同一个契约面**
>   （规格 §7），拆成两票只会制造「契约与实现分处两地」的机会；
> - **`runtime/message/manager.py` 的 docstring 口径修订**随 **T05** 落地 ——
>   那是同一次改动的一部分（口径不修，代码与文档会当场打架）。

> **跨切片依赖提醒** —— **T01 ~ T05 全部可在切片 C 开工前完成**：
> 切片 C 依赖的是本切片交付的**异步入口**与**带 `task_id` 的助手消息**，
> 二者分别由 T04 与 T05 产出。

---

## 二、阻塞图与推荐实施顺序

```text
   T01（配置只读仓储）      T03（幂等键解析件）      T05（Worker 回写消息）
          │                        │                        │
          ▼                        │                        │
   T02（seed 三级链）               │                        │
          │                        │                        │
          └──────────┬─────────────┴───────────┬────────────┘
                     ▼                         ▼
              T04（Task 创建端点）        （无依赖）
                     │
                     └──────────┬────────────┘
                                ▼
                     T06（端到端集成测试）
                                │
                                ▼
                     T07（文档回填）
```

| 轮次 | 票 | 说明 |
|---|---|---|
| 1 | T01、T03、T05 | 三票**互不依赖**，可并行 —— T05 不依赖 T04（Worker 侧改动独立于接入层） |
| 2 | T02、T04 | T02 依赖 T01（复用判存在逻辑）；T04 依赖 T01（读快照）与 T03（解析幂等键） |
| 3 | T06 | 端到端集成测试 —— 依赖 T04 与 T05 都已落地 |
| 4 | T07 | 文档回填 —— **切片 E 收官** |

### 本轮实施的分叉点裁决（2026-12-07）

规格 §1 ~ §18 已把行为**全部裁死**。实施期仍会遇到三类分叉点，预先裁决如下：

| # | 分叉点 | 裁决 |
|---|---|---|
| J1 | **配置的读路径与写路径要不要合票？** | **不合** —— T01 只读、T02 写。两者纪律**相反**（生产代码不写配置表），混在一票里实施者极可能顺手在仓储里加 `create_snapshot()`，当场推翻 ADR-0041 D2（规格 D16 / D17，验收项 A10） |
| J2 | **端点要不要复刻 `sessions.py` 的「路由内编排」形态？** | **不复刻** —— 本端点要开一个事务并跨三个 Manager，编排写在路由里会让「路由层不许写业务逻辑」（CLAUDE.md §6.1）失守，且幂等分支无处放单元测试（规格 §6.3） |
| J3 | **幂等命中时要不要落第二条 user 消息？** | **不落** —— 幂等命中的语义是「同一次提交」，落第二条消息会让消息历史里出现重复的提问（规格 D8） |

---

## 三、票面

### EA-2E0-T01：配置快照**只读**仓储

**1. 实施目标**

给接入层一条**只读**的路径去解析「本租户已发布的配置快照」，
让 Task 创建端点能拿到一个**不可变配置版本**的标识 —— 并把「生产代码不写配置表」
这条纪律**固化在文件的形状里**。

**2. 当前代码现状**

- `backend/src/enterprise_agent/application/config/` 下**只有 `models.py`** ——
  `AgentConfig` / `ConfigRevision` / `ConfigSnapshot` 三个 ORM 模型 +
  `ConfigScope` / `ConfigType` / `ConfigStatus` 三个枚举，**无 repository / service / API**；
- `application/orm_registry.py` 已登记这三张表（**只做 ORM 导入登记**，不是数据访问）；
- `app.config_snapshot` 的 DDL 在 `scripts/sql/V0001__initial_schema.sql:317`：
  `tenant_id` **NOT NULL**，唯一约束 `(config_id, revision_id, tenant_id)`，
  另有索引 `idx_config_snapshot_tenant_id_created_at (tenant_id, created_at DESC)`；
- `app.agent_config` 的 DDL 在同文件 `:173`：`tenant_id` **可空**（NULL = GLOBAL），
  配成对部分唯一索引；
- 现有 Repository 的既有纪律（`runtime/message/repository.py` 等）：
  **接收外部传入的 `AsyncSession`、不开事务、不吞异常、不返回裸 ORM 对象**。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/application/config/repository.py`
- 修改：`backend/src/enterprise_agent/application/config/__init__.py`（导出符号）
- 新增测试：`backend/tests/unit/test_config_snapshot_repository.py`

**4. 前置依赖** —— 无。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **落位** | `application/config/repository.py` —— **配置域属 Application 层**，不是 Runtime 层（规格 §4.4）。Runtime 不该读 `app.*` 表 |
| **方法集** | `find_published_for_tenant(session, tenant_id) -> ConfigSnapshotRecord \| None` —— **只此一个读方法** |
| **选取规则** | 该租户**已发布**（`status='PUBLISHED'`）的快照中 **`config_version` 最大**的那条；**不按 `published_at` 排序**（同批发布时可能相同，排序不稳定）（规格 D18） |
| **返回值** | 领域值对象（frozen dataclass），**不返回裸 ORM 对象**；至少含 `id` / `tenant_id` / `config_id` / `revision_id` / `config_version` / `content_hash` |
| **只读** | **不得**出现 `create` / `update` / `delete` / `publish` / `upsert` 之类的方法或写操作 —— 规格 D16 / D17，验收项 **A10** 做**源码级断言** |
| **事务** | **不开事务、不提交** —— 外部传入 `AsyncSession`（沿用既有 Repository 纪律） |
| **ORM 复用** | 复用 `application/config/models.py` 的既有模型，**不改模型定义**（不改列、不加索引、不动 DDL） |
| **不碰** | 不加 `service.py`（本切片不需要配置写入服务）；不改 `application/orm_registry.py`（模型已登记） |

**6. 测试要求**

- 单元：同一租户存在多条已发布快照 → 返回 **`config_version` 最大**的那条；
- 单元：只有 `DRAFT` / `ARCHIVED` 状态的快照 → 返回 `None`；
- 单元：**零快照** → 返回 `None`；
- 单元：返回值的 `id` 与库里那行的 `id` **逐字相等**；
- 单元（**源码级**）：`application/config/` 下**不存在**任何写方法 —— 遍历模块成员断言
  （验收项 A10）；
- 单元（**源码级**）：`application/config/` 下**不出现** `session.add` / `session.execute(update` /
  `session.delete` 等写操作调用。

**7. 验收标准**

- [x] `application/config/repository.py` 存在，且**只有**一个读方法；
- [x] 选取规则为「本租户已发布 + `config_version` 最大」；
- [x] 返回**领域值对象**，不返回裸 ORM 对象；
- [x] **零写方法**（源码级断言通过）；
- [x] `application/config/models.py` **零改动**；`scripts/sql/` **零新增脚本**。

---

### EA-2E0-T02：seed 脚本发布配置三级链

**1. 实施目标**

让**运维/种子路径**发布出「一条 GLOBAL `agent_config` + 一条 GLOBAL `config_revision`
+ 每个租户一条 `config_snapshot`」的三级链 ——
**这是 Task 创建端点能建出 Task 行的硬前提**（`agent_task.config_snapshot_id` NOT NULL + FK）。

**2. 当前代码现状**

- `scripts/seed_data.py`（182 行）**只种 `iam.*`**：
  默认租户（`EA_SEED_TENANT_CODE`）→ 系统角色 `tenant_admin` → 管理员用户 → `iam.user_role` 授权；
- 脚本**已幂等**（按 `iam.tenant.code` / `(tenant_id, username)` 判存在）；
- 脚本**完全不涉及** `app.*` 任何表 —— 全仓 `app.*` 三张表的**唯一写入方是测试夹具**；
- `scripts/init_db.sql` **不含任何种子数据**（文件末尾第 3 条已明写）；
- `scripts/sql/` 下的 `INSERT INTO` **只有一处**（`V0002__runtime_data_layer.sql:88`，属 `runtime` 表）；
- `Settings` 已提供 `EA_MODEL_NAME` / `EA_AGENT_MAX_ITERATIONS` /
  `EA_AGENT_EXECUTION_TIMEOUT_SECONDS` 等既有配置项。

**3. 修改文件或模块范围**

- 修改：`scripts/seed_data.py`
- 新增测试：`backend/tests/integration/database/test_seed_config_snapshot.py`

**4. 前置依赖** —— T01（复用只读仓储的判存在查询，避免判存在逻辑写两遍）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **写路径** | **只在本脚本里写配置表** —— 生产代码**一行不写**（规格 D16） |
| **① GLOBAL `agent_config`** | `tenant_id = NULL`（GLOBAL）、`config_type='AGENT_RUNTIME'`、`status='PUBLISHED'`、`scope=GLOBAL`；判存在 = `tenant_id IS NULL AND config_type='AGENT_RUNTIME'` |
| **② GLOBAL `config_revision`** | 挂在 ① 上，`revision_no=1`、`status='PUBLISHED'`、`config_content` **非空**；判存在 = `(config_id, revision_no=1)` |
| **③ 租户级 `config_snapshot`** | `tenant_id = <该租户>`、`config_id` / `revision_id` 指向 ①②、`config_version=1`、`published_at` 已设；判存在 = `(config_id, revision_id, tenant_id)` |
| **形态** | 「**每个它创建的租户**一条 snapshot」 —— 当前脚本只处理一个租户，故实际为一条；**形态**按可扩展写 |
| **`config_content`** | `{"model_name": <EA_MODEL_NAME>, "max_iterations": <EA_AGENT_MAX_ITERATIONS>, "execution_timeout_seconds": <EA_AGENT_EXECUTION_TIMEOUT_SECONDS>}` |
| **禁写字段** | **绝不**含 `EA_MODEL_API_KEY`（凭据不落盘，CLAUDE.md §4 红线 11）；**绝不**含 `base_url`（规格 §9.3） |
| **幂等** | 三级链**各自**判存在；已存在则**跳过**（**不覆盖**既有行） |
| **顺序** | 必须在**租户创建之后**执行（snapshot 的 `tenant_id` 有 FK → `iam.tenant`） |
| **事务** | 沿用脚本现有的 `transaction(factory)` 包裹；**不新增**连接、不新增配置项 |
| **不碰** | 不改 `scripts/init_db.sql`、不改 `scripts/sql/` 下的任何脚本、**不改 DDL**（规格 D22 / 验收项 A12） |
| **输出** | 沿用脚本现有风格 `print(...)` 汇报创建/跳过 |

**6. 测试要求**

- 集成：seed 执行后 → `app.agent_config` 有一条 GLOBAL 行（`tenant_id IS NULL`）、
  `app.config_revision` 有一条 `revision_no=1` 的行、
  `app.config_snapshot` 有一条**该租户**的 `config_version=1` 的行；
- 集成：seed **重复执行** → 三张表的行数**不变**（幂等）；
- 集成：`config_content` 里**不含** API Key / `base_url`（断言键集合与值）；
- 集成：三级链的**外键自洽** —— snapshot 的 `config_id` / `revision_id` 指向真实存在的行；
- 集成：seed 在**空库**上跑得通（不依赖 `iam.*` 之外的任何前置）。

**7. 验收标准**

- [x] seed 执行后三级链齐备，且 `agent_config.tenant_id IS NULL`；
- [x] 重复执行**幂等**（行数不变）；
- [x] `config_content` **不含**凭据与 `base_url`；
- [x] 脚本**未新增**任何 `EA_*` 配置项（仍 57 项）；
- [x] `scripts/sql/` **零新增脚本**，`V0001 ~ V0003` **零变更**；
- [x] 脚本**不新增**数据库连接、不改既有 `iam.*` 行为。

---

### EA-2E0-T03：`Idempotency-Key` 解析件

**1. 实施目标**

交付 ADR-0038 契约的**读取点** —— 从 HTTP 请求头解出**一个**幂等键或 `None`，
让 Task 创建端点能把重复提交收敛成同一个 Task。

**2. 当前代码现状**

- 全仓（`backend/src/` / `backend/apps/` / `frontend/src/`）**零命中** `Idempotency-Key` ——
  **解析件不存在**；
- ADR-0038 D7「只裁决、不实现无人调用的解析件」的**前提在本切片落地时失效**
  （ADR-0041 D3）—— 解析件**必须**实现；
- `TaskManager.create_task` 的 `idempotency_key` 参数**已实现**（ADR-0035），
  但**无任何生产调用方**传入；
- `runtime/errors.py` 的 `TaskIdempotencyConflictError`：
  `code="TASK_IDEMPOTENCY_CONFLICT"`，`category=VALIDATION_ERROR`；
- `application/api/exceptions.py` 的 `ValidationError`：
  `code = ErrorCategory.VALIDATION_ERROR.value`，状态码由分类映射为 **400**；
- `application/api/deps.py` 的 `__all__` 有 14 项 —— 新增依赖须登记。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/application/api/idempotency.py`
- 新增测试：`backend/tests/unit/test_idempotency_key.py`

**4. 前置依赖** —— 无。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **落位** | `application/api/idempotency.py` —— HTTP 头解析属**接入层**；**不在** `runtime/task/`（Runtime 不该认识 HTTP），**不**做成 `deps.py` 的 FastAPI 依赖（规格 §8.2） |
| **签名** | `parse_idempotency_key(raw: str \| None) -> uuid.UUID \| None` |
| **缺失 / 空串 / 纯空白** | → `None`（**不去重**） |
| **合法 UUID** | → `uuid.UUID` |
| **非法格式** | → 抛 `ValidationError`（→ **400** `VALIDATION_ERROR`） |
| **长度 > 64** | → 抛 `ValidationError`（→ **400** `VALIDATION_ERROR`） |
| **限长** | **64** 字符（ADR-0038 D4） |
| **不做内容派生** | **绝不**拿 `query` 的哈希当键（ADR-0038 D1） |
| **不进上下文** | **绝不**写入 `ExecutionContext` / `RequestContext`（CLAUDE.md §5.9 字段集显式固定） |
| **错误 details** | 建议 `details={"reason": "invalid_idempotency_key"}`（规格 §7.6） |
| **不碰** | 不改 `runtime/task/manager.py` 的幂等语义；不改 `application/api/deps.py` 的既有依赖 |

**6. 测试要求**

- 单元：`None` → `None`；`""` → `None`；`"   "` → `None`；
- 单元：合法 UUID（含大写、带连字符的标准形态）→ 解析成功；
- 单元：非法格式（`"abc"`、`"12345"`、带空格）→ 抛 `ValidationError`；
- 单元：长度 65 的字符串 → 抛 `ValidationError`；长度 64 → 通过（若非 UUID 则因格式抛错）；
- 单元（源码级）：`idempotency.py` **不 import** `ExecutionContext` / `RequestContext`；
- 单元：异常经接入层的异常翻译后，HTTP 状态码为 **400**、`code` 为 `VALIDATION_ERROR`。

**7. 验收标准**

- [x] `parse_idempotency_key` 存在，行为覆盖上表全部分支；
- [x] 非法输入产出 **400 `VALIDATION_ERROR`**；
- [x] **零**内容派生；**零**上下文写入；
- [x] 模块**不 import** `runtime.*` 的上下文类型。

---

### EA-2E0-T04：Task 创建端点

**1. 实施目标**

交付规格 §7 的**完整对外契约** —— `POST /api/v1/sessions/{session_id}/tasks`：
校验、鉴权、解析幂等键、解析配置快照，在**一个事务**里落「user 消息 + Task + Outbox 事件」，
返回 **202 + `task_id`**。

**2. 当前代码现状**

- `application/api/routers/v1/` 下只有 `agent.py` / `auth.py` / `sessions.py` ——
  **全仓无 `POST .../tasks`**；
- `TaskManager.create_task` **至今无生产调用方**（只有测试）——
  签名：`create_task(session, *, tenant_id, session_id, user_id, input_payload, config_snapshot_id, idempotency_key=None, message_contract=None)`；
- `application/api/app.py` 的 lifespan **未装配** `task_manager` / `session_manager` ——
  `app.state` 上只有 `settings` / `phase_tracker` / `health_service` / `resources` /
  `database` / `redis` / `agent_engine` / `identity_provider` / `auth_service` /
  `chat_model` / `session_service`；
- `application/api/deps.py` 的 `__all__` 有 14 项，含 `get_session_factory` /
  `get_identity_provider` / `get_bearer_token` / `get_session_service` 等**只取值、不鉴权**的依赖；
- `application/api/errors.py` 的错误信封与 `exceptions.py` 的分类 → 状态码映射**已就绪**
  （`VALIDATION_ERROR` → 400、`RESOURCE_NOT_FOUND` → 404、`DEPENDENCY_UNAVAILABLE` → 503）；
- `apps/assembly.py` 的 `assemble_runtime_components(session_factory)` **已存在**，
  返回 `RuntimeComponents(session_manager, task_manager, run_manager, checkpoint_coordinator)`；
- `runtime/session/manager.py` 的 `SessionManager.find_visible` **已存在**；
- `runtime/message/manager.py` 的 `MessageManager.append_message` **已支持**
  `task_id` / `run_id` 参数；
- `POST /agent/execute` 的长度校验用 `settings.agent_max_query_length` —— 复用同一口径。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/application/api/routers/v1/tasks.py`
- 新增：`backend/src/enterprise_agent/application/services/task_service.py`
- 修改：`backend/src/enterprise_agent/application/api/routers/v1/__init__.py`（挂载路由）
- 修改：`backend/src/enterprise_agent/application/api/app.py`（装配 `runtime_components` 与 `task_service`）
- 修改：`backend/src/enterprise_agent/application/api/deps.py`（新增 `get_task_service`）
- 新增测试：`backend/tests/unit/test_task_service.py`、
  `backend/tests/integration/api/test_task_endpoint.py`

**4. 前置依赖** —— T01（读快照）、T03（解析幂等键）。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **路径** | `POST {EA_API_PREFIX}/sessions/{session_id}/tasks`（规格 D1） |
| **响应** | **202** + `{request_id, task_id, session_id, status}`；`status` 新建时为 `"QUEUED"`（规格 D2） |
| **请求体** | `{query: str, metadata?: dict}` —— 与 `POST /agent/execute` 同构（规格 D14） |
| **身份** | 由 `IdentityProvider.current_identity` 从 `Bearer` 令牌解析；**请求体与路径都不含身份字段** |
| **校验** | `query` 非空非纯空白；长度 ≤ `EA_AGENT_MAX_QUERY_LENGTH`；超限/为空 → **400 `VALIDATION_ERROR`**（规格 D13，**不用 422**） |
| **幂等键** | 从 `Idempotency-Key` 请求头取，经 **T03** 的解析件；**显式参数**下传（规格 D6） |
| **会话可见性** | 经 `SessionManager.find_visible`；不可见 → **404 `RESOURCE_NOT_FOUND`**（规格 D10） |
| **快照解析** | 经 T01 的只读仓储取本租户已发布的最新快照；**无** → **503 `DEPENDENCY_UNAVAILABLE`**，`details.reason="config_snapshot_not_published"`（规格 D11） |
| **事务** | **一个事务**：`append_message(role="user", task_id=<新 Task id>, run_id=NULL)` + `create_task(...)`（后者**同事务**登记 Outbox 事件）（规格 D4） |
| **事务边界位置** | **在 service 层**，**不在路由层**（分叉点 J2）；Runtime Manager **不开事务**（既有纪律） |
| **幂等命中** | `create_task` 返回既有 Task → **不落第二条 user 消息**、**不登记第二条事件**、返回 **202 + 同一个 `task_id`**（规格 D8、分叉点 J3） |
| **冲突** | `TaskIdempotencyConflictError` → **400 `TASK_IDEMPOTENCY_CONFLICT`**（规格 D9） |
| **user 消息的 `run_id`** | **NULL** —— Run 尚未创建（规格 §10.4） |
| **`metadata`** | 只进 `input_payload`；**不**填进 user 消息的 `message_metadata`（避免同一份数据落两处） |
| **并发排队** | **不限制**同一会话的并发 `QUEUED` Task（规格 D12） |
| **装配** | `app.state` 增 `runtime_components` 与 `task_service`；新增 `get_task_service` 依赖，取不到 → **503** |
| **API 进程** | **仍然不连 RabbitMQ** —— `build_resources(ProcessRole.API, ...)` 不变（切片 B D15） |
| **不碰** | 不改 `POST /agent/execute`、不改 `POST /sessions/{id}/messages`、不改 `runtime/task/manager.py`、不改 DDL、**不新增配置项** |

**6. 测试要求**

- 单元（service）：正常路径 → 落一条 user 消息 + 建 Task + 登记 Outbox 事件；
- 单元（service）：**幂等命中** → **不落第二条 user 消息**、**不登记第二条事件**、返回同一个 `task_id`；
- 单元（service）：会话不可见 → 抛 404 语义的异常；
- 单元（service）：无快照 → 抛 503 语义的异常，`details.reason` 正确；
- 集成（database）：三行**同生共死** —— 事务回滚则三行都不落；
- 集成（database）：幂等键唯一约束在**并发**下只产生一个 Task；
- 契约：202 响应体字段齐全、命名与既有端点一致；
- 契约：各类错误 → 400 / 404 / 503 + 统一错误信封 + `request_id` 回传；
- 契约：**请求体带身份字段被忽略**（不得影响身份来源）。

**7. 验收标准**

- [x] `POST {prefix}/sessions/{id}/tasks` 存在，返回 **202**；
- [x] 响应体为 `{request_id, task_id, session_id, status}`；
- [x] user 消息 + Task + Outbox 事件**同事务**；
- [x] 幂等命中**不产生**第二条消息与第二条事件，返回**同一个 `task_id`**；
- [x] 会话不可见 → **404**；无快照 → **503**（`reason` 正确）；超长/空 `query` → **400**；
- [x] **既有两个端点零改动**（同步路径的 assistant 消息 `task_id` 仍恒为 `NULL`，验收项 A11）；
- [x] API 进程**未新增** MQ 连接；配置项仍 **57** 项；**零** DDL 变更。

---

### EA-2E0-T05：Worker 回写 assistant 消息

**1. 实施目标**

让 Worker 执行完成后**落一条 assistant 消息并带上 `task_id` / `run_id`** ——
这是 **R3 生效**的唯一落点，也是切片 E 验收链的最后一环。

**2. 当前代码现状**

- `backend/apps/agent_worker/consumer.py` 的 `TaskDispatchHandler._write_back` 现状：
  校验租约有效 → 同一事务内 `transition_run` + `transition_task` —— **一条消息都不落**；
- 该模块的 import 列表**不含** `runtime.message.manager`；
- `TaskDispatchHandler.__init__` 的参数：
  `tasks` / `task_manager` / `run_manager` / `lease_manager` / `executor` /
  `write_scope` / `read_scope` / `options` / `roles`；
- `_execute_and_write_back` 里 `await self._executor.execute(context, query)`
  的返回值（答复文本）**当前被丢弃** —— `_write_back` 只收 `succeeded` 与 `error`；
- `runtime/message/manager.py` 的 `append_message` **已支持** `task_id` / `run_id`；
- `runtime/message/manager.py` 的 docstring 写着「`task_id`: 归属的 Task ——
  **本阶段恒为 `None`**（ADR-0039 D3）」—— **该口径在本切片后失效**；
- `apps/assembly.py` 的 `assemble_worker_components` 构造 `TaskDispatchHandler` ——
  需要新增注入 `MessageManager`。

**3. 修改文件或模块范围**

- 修改：`backend/apps/agent_worker/consumer.py`
- 修改：`backend/apps/assembly.py`（注入 `MessageManager`）
- 修改：`backend/src/enterprise_agent/runtime/message/manager.py`（**仅 docstring** 口径修订）
- 新增测试：`backend/tests/integration/rabbitmq/test_task_dispatch_flow.py`
- 修改测试：`backend/tests/unit/test_agent_worker_contract.py`

**4. 前置依赖** —— 无。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **答复文本** | `_execute_and_write_back` 必须把 `executor.execute(...)` 的返回值**传下去**（当前被丢弃） |
| **落库时机** | **执行成功后立刻落**，且**在转终态之前**（规格 D19） |
| **原子性** | assistant 消息与 `transition_run` / `transition_task` 在**同一事务**内（`write_scope` 的**同一次** `async with` 块）（规格 §11.3） |
| **执行权** | 落消息前**同样校验租约有效** —— 失权则**整体不写**（CLAUDE.md §5.9，与现有 `_write_back` 一致） |
| **消息字段** | `role="assistant"`、`content=<答复文本>`、`task_id=<本 Task id>`、`run_id=<本 Run id>`、`seq` 由 `next_seq` 分配、`message_metadata` 不填（规格 §10.4） |
| **失败路径** | 执行**失败**时**不落** assistant 消息（只转 `FAILED` 终态） |
| **落库失败** | **不改 Task 终态** —— 仍标 `SUCCEEDED`，另记失败日志（规格 D20）；缺口留给切片 D |
| **只落一条** | 重复投递被 Run 状态机闸门挡下（既有），**不得**落两条 assistant 消息 |
| **docstring** | `runtime/message/manager.py` 的 `task_id` / `run_id` 说明**必须改** —— 不再是「恒为 `None`」，改为「经 Task 执行的助手消息**必填**；同步路径仍为 `None`（ADR-0041 D4）」 |
| **不碰** | 不改 `TaskExecutor` 协议签名（**返回文本**已足够）；不改 DDL；不新增消息类型；不改 `outbox_event` 契约 |

**6. 测试要求**

- 集成（RabbitMQ）：消息消费执行后 → `agent_message` 有一条 `role='assistant'` 的行，
  其 `task_id` 与 `run_id` **非空且分别等于**该 Task / Run 的 id；
- 集成（RabbitMQ）：同一会话里 user 消息与 assistant 消息**带同一个 `task_id`**（user 的 `run_id` 为 `NULL`）；
- 集成（RabbitMQ）：**重复投递** → 只落**一条** assistant 消息；
- 集成（RabbitMQ）：执行**失败** → **不落** assistant 消息，Task 为 `FAILED`；
- 单元：失权（租约失效）→ **不落消息、不转状态**；
- 单元：`runtime/message/manager.py` 的 docstring **不再**含「恒为 `None`」的旧口径。

**7. 验收标准**

- [x] assistant 消息**带 `task_id` 与 `run_id`**（R3 生效）；
- [x] 落消息与转终态**同事务**；
- [x] 失权**不写**（消息与状态都不写）；
- [x] 重复投递**只落一条**；
- [x] 执行失败**不落** assistant 消息；
- [x] `runtime/message/manager.py` 的 docstring 口径**已修订**；
- [x] `apps/` 下**零** `import aio_pika`（本票不新增 MQ 直连）。

---

### EA-2E0-T06：端到端集成测试

**1. 实施目标**

用一条**真链路**的测试证明切片 E 的验收口径成立：
**用户提交 → Task 落库 → Outbox → MQ → Worker 执行 → assistant 消息带 `task_id`**。

**2. 当前代码现状**

- `backend/tests/integration/rabbitmq/` 已有 `conftest.py` / `test_rabbitmq_broker.py` /
  `test_agent_worker.py` —— 切片 B 的真并发测试资产；
- `backend/tests/integration/api/` 有 16 个文件，其中 `test_session_endpoint.py` /
  `test_session_paths.py` 是新端点最直接的参照；
- `backend/tests/integration/database/` 有 `concurrent_fixtures.py`（多 `AsyncSession` 并发夹具）；
- `deploy/compose/compose.test.yaml` 已有 `postgres-test` 与 `rabbitmq-test` 两个实例；
- `backend/tests/_support/asgi.py` 提供进程内 ASGI 调用封装（**不用** `TestClient`）；
- `backend/tests/e2e/` **目前只有 `__init__.py`**（空目录）。

**3. 修改文件或模块范围**

- 新增：`backend/tests/integration/rabbitmq/test_task_dispatch_flow.py`
- 新增：`backend/tests/integration/api/test_task_endpoint.py`
- 新增：`backend/tests/integration/database/test_seed_config_snapshot.py`
- 可能新增：`backend/tests/e2e/test_task_to_answer_flow.py`（若 `e2e/` 目录的 marker 约定与
  `integration` 冲突，则**留在 `integration/rabbitmq/`**，不新开目录）

**4. 前置依赖** —— T04、T05。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **链路覆盖** | HTTP 提交 → 断言 `agent_task` 落库 → 断言 `outbox_event` 落库 → 投递到 RabbitMQ → Worker 消费 → 断言 `agent_message` 有一条 assistant 行且 `task_id` 非空 |
| **幂等覆盖** | 同一个 `Idempotency-Key` 重复提交 → **一个 Task / 一条 user 消息 / 一条 Outbox 事件 / 一条 assistant 消息** |
| **隔离** | 沿用既有夹具：PostgreSQL 会话级临时库 + 逐用例事务回滚；RabbitMQ 用既有 `rabbitmq-test` 实例与**逐用例独立队列/路由键** |
| **Marker** | 层标记唯一（`integration`）；类别标记可叠加（`database` / `contract`） |
| **不 mock 关键链路** | **不 mock** Outbox Publisher、**不 mock** Worker 消费、**不 mock** `MessageManager` —— 本测试的价值就在于**打通**这几层 |
| **LLM** | Worker 的 `TaskExecutor` 用**假执行器**（返回固定文本）—— **不真调模型**（测试栈无 LLM） |
| **报告** | 测试报告中**未实际执行的段必须写明「未跑」**，不得写成「通过」 |
| **跑批** | 本票只跑**直接相关**的最小充分测试集；跑全量前**先说明代价并征询** |

**6. 测试要求**

- 端到端主链路（见上）；
- 幂等重复提交（见上）；
- 事务原子性：注入一次回滚 → 三行都不落；
- 越权：拿 A 用户的令牌提交 B 用户会话的 `session_id` → **404**；
- 无快照租户 → **503**；
- 同步路径不受影响：`POST /sessions/{id}/messages` 的 assistant 消息 `task_id` **仍为 `NULL`**（验收项 A11）。

**7. 验收标准**

- [x] 主链路测试**通过**（Task → Outbox → MQ → Worker → assistant 消息带 `task_id`）；
- [x] 幂等重复提交**只产生一份**；
- [x] 事务原子性断言**通过**；
- [x] 越权与无快照两条错误路径断言**通过**；
- [x] 同步路径的 assistant 消息 `task_id` **仍为 `NULL`**；
- [x] 测试报告如实标注**哪些跑了、哪些没跑**。

---

### EA-2E0-T07：文档回填

**1. 实施目标**

让切片 E 的落地**在文档层面可见** —— 台账、根 README、R3 的生效指针、
`CLAUDE.md` 的现状快照，**全部与代码同步**。

**2. 当前代码现状**

- `docs/development/README.md`：
  - §阶段表**已有** `Phase 2.0e` 行，状态「⬜ 待实施（2026-12-07 由 ADR-0041 D1 裁决新增）」；
  - §阶段文档清单表 —— **本规格成文时已登记** Phase 2.0e 的规格与票据两行
    （否则文档一致性守护会判「孤儿」）；T07 收官时**复核**该登记；
  - §待办工单段的第 ② 项「切片 E 规格与票据」—— **本规格成文时已标记完成**；
- 根 `README.md:110` 已有 Phase 2.0e 行，取值为「待实施」；
- `docs/database/database-design.md` §2.2 的 **R3 行**写着「该义务尚未生效」；
- `docs/adr/0019-runtime-schema-design.md` §2.2 与 `docs/adr/0039-*.md` D3
  各有一处**就地指针**，写着「生效时点 = Phase 2 切片 E」；
- `CLAUDE.md` §7.2 现状快照（配置项 57 项、ORM 覆盖口径、对外端点清单）
  **不含**新端点 —— 需补；
- `runtime/message/manager.py` 的 docstring 口径（随 T05 修订）。

**3. 修改文件或模块范围**

- 修改：`docs/development/README.md`（阶段表状态 + 阶段文档清单表 + 待办工单段）
- 修改：`README.md`（根阶段表的 Phase 2.0e 行取值）
- 修改：`docs/database/database-design.md`（§2.2 的 R3 行 —— 标注**已生效**）
- 修改：`docs/adr/0019-runtime-schema-design.md`（§2.2 就地指针 —— 标注**已生效**）
- 修改：`docs/adr/0039-phase-1.2-session-persistence-and-message-persistence.md`（D3 就地指针 —— 标注**已生效**）
- 修改：`CLAUDE.md`（§7.2 现状快照 —— 对外端点清单、ORM 覆盖口径按实情更新）
- 修改：`docs/development/phase-2.0e-access-and-config-publication.md`（§16 交付物清单、§17 实施记录回填）
- 修改：`docs/development/phase-2.0e-access-and-config-publication-tickets.md`（票面勾选 + 实施记录）

**4. 前置依赖** —— T01 ~ T06 全部。

**5. 具体实施要求**

| 项 | 要求 |
|---|---|
| **回填纪律** | ADR 一律**加就地指针**，**不静默覆盖**既有 ADR 正文（ADR-0031 的修订留痕纪律） |
| **R3 的措辞** | 标注「**已生效**（Phase 2.0e 落地）」并说明适用范围**仍是**「只约束经 Task 执行的助手消息」 |
| **台账** | §阶段表状态改为「✅ 已落地」并注明轮次与票号范围；§阶段文档清单表的 Phase 2.0e 两行（规格 + 票据）**复核**（已于规格成文时登记）；§待办工单段的第 ② 项复核 |
| **根 README** | Phase 2.0e 行取值改为「已完成」 |
| **`CLAUDE.md` §7.2** | 对外端点清单**新增** `POST {EA_API_PREFIX}/sessions/{session_id}/tasks`；ORM 覆盖口径按实情核对（`app.config_snapshot` **原本已映射**，若未新增映射则**不改**该行） |
| **配置项** | 仍 **57** 项 —— `CLAUDE.md` §7.2 的配置项清单**数字不变**，只在本票**核对**不更新 |
| **实施记录** | 按切片 A / B 的形态回填：落地差异 / 验收项核对 / 审查处置 / 遗留项 |
| **不碰** | 不改 ADR 的**正文决策**；不删任何既有历史记录；不新增 ADR（本切片**不产生**新的架构裁决 —— 全部裁决已在 ADR-0041 / ADR-0038 / ADR-0035 里） |
| **守护** | 回填后 `tests/unit/test_docs_consistency.py` **必须通过** |

**6. 测试要求**

- 单元：`tests/unit/test_docs_consistency.py` **通过**（含「阶段文档须在台账登记」的孤儿检查、
  ADR 的 `D<n>` 连续性、`D<n>` 跨文档引用须带限定符）；
- 单元：配置项数量断言仍为 **57**；
- 人工核对：`CLAUDE.md` §7.2 的**对外端点清单**与 `application/api/routers/v1/` 的实际文件**逐条对齐**；
- 人工核对：`docs/database/database-design.md` §2.2 的 R3 行与 ADR-0019 / ADR-0039 的就地指针**三处口径一致**。

**7. 验收标准**

- [x] 台账与根 README 的 Phase 2.0e 状态**已更新**；
- [x] 台账的阶段文档清单表**已登记**切片 E 的规格与票据；
- [x] **R3 的三处口径一致**（数据库设计文档 / ADR-0019 / ADR-0039）且标注**已生效**；
- [x] `CLAUDE.md` §7.2 的对外端点清单**已更新**；
- [x] 规格 §16 / §17 与票据的实施记录**已回填**；
- [x] `tests/unit/test_docs_consistency.py` **通过**；
- [x] **未新增**任何 ADR。


---

## 四、实施记录（2026-12-07 · 第 1 轮）

> 七张票**全部实施完毕**。落地差异、验收项核对、审查处置与遗留项见
> [规格 §17](./phase-2.0e-access-and-config-publication.md)。

| 票 | 状态 | 实际落点 | 备注 |
|---|---|---|---|
| `EA-2E0-T01` | ✅ | `application/config/repository.py` | 仓储**刻意不继承** `Repository` 基座 —— 公开面必须只有**一个读方法**（A10）。「已发布」口径见规格 §17.1 L1 |
| `EA-2E0-T02` | ✅ | `scripts/seed_data.py` | 三级链判存在与 DDL 的部分唯一索引**逐字对齐**（L5）；租户级快照判存在**复用** T01 的只读仓储（L6）。脚本结构由「用户已存在即提前返回」改为「配置链**总是**执行」 |
| `EA-2E0-T03` | ✅ | `application/api/idempotency.py` | 限长 64、格式 UUID、缺失/空白 → `None`；**零内容派生、零上下文写入** |
| `EA-2E0-T04` | ✅ | `application/api/routers/v1/tasks.py` · `application/services/task_service.py` · `application/api/app.py` · `deps.py` | 事务边界在**服务层**；落库顺序「先 Task、后 user 消息」（L2）；幂等判据为「该 Task 是否已有 user 消息」（L3）。**新增** `application/runtime_components.py`（L4） |
| `EA-2E0-T05` | ✅ | `apps/agent_worker/consumer.py` · `apps/assembly.py` · `runtime/message/manager.py` | assistant 消息落 **SAVEPOINT** —— 失败只回滚消息那一段，终态照常推进（L8）；`runtime/message/models.py` 的旧口径一并修订（L9） |
| `EA-2E0-T06` | ✅ | `tests/integration/rabbitmq/test_task_dispatch_flow.py` 等 6 个测试文件 | **不 mock** Outbox Publisher / Worker 消费 / `MessageManager`；LLM 用假执行器 |
| `EA-2E0-T07` | ✅ | 台账 · 根 README · `database-design.md` §2.2 R3 · ADR-0019 / ADR-0039 就地指针 · `CLAUDE.md` §7.2 · 规格 §16 / §17 | R3 三处口径一致并标注**已生效**；**未新增**任何 ADR |

### 实际跑过的测试

| 范围 | 结果 |
|---|---|
| `tests/unit`（全量） | **1714 passed**, 7 skipped |
| `tests/integration/api` + `tests/integration/database`（全量） | **1308 passed** |
| `tests/integration/rabbitmq`（切片 E 新增文件） | **3 passed** |
| `tests/integration/rabbitmq`（全量，含既有切片 B 用例） | **10 passed**（**偶发**失败 1 例 —— 既有竞态，详见规格 §17.3 F2；把本次 Worker 改动 revert 后仍可复现） |
| `tests/integration/redis` | **21 passed**（与本切片无直接关系，随 rabbitmq 一并跑） |
| `uv run ruff check .` | **All checks passed** |
| `tests/unit/test_docs_consistency.py` | **23 passed**（T07 回填后） |

> **未跑**：全量 `pytest`（含 e2e / load 目录）—— 按 CLAUDE.md §6.4 的
> 「最小充分测试集」纪律，本切片只跑与改动直接相关的集合；
> 上述未列出的目录（`tests/e2e/`、`tests/load/`、`tests/integration/lifecycle/`）**未跑**。
