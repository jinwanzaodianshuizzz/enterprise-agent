# Phase 1.2 · Session 最小持久化与消息落库

**阶段定位**：基线 Phase 1（工程基础与核心 Agent）的第 **3** 个实施子阶段。
Phase 1.0 交付了「同步执行一次 Agent 交互」，Phase 1.1 交付了「登录与令牌」，
本阶段交付**会话与消息的持久化** —— 让「登录后建立会话」这条基线验收
（基线 §十九 Phase 1 验收第 1 条）真正落地，并为 Phase 1.3 的最小聊天前端
提供数据来源。

**边界**（ADR-0027 D2 裁决，本阶段**只做「建立并持久化会话」**）：

| | Phase 1.2 | 归属 |
|---|---|---|
| 建立 `runtime.agent_session` 行 | ✅ | 本阶段 |
| `thread_id` ↔ `session_id` 一一对应 | ✅ | 本阶段 |
| 消息历史 `runtime.agent_message` 落库 | ✅ | 本阶段（ADR-0039 D2 扩展） |
| `session_lock` 互斥 | ❌ | Phase 2 切片 A |
| Session Manager 状态机 | ❌ | Phase 2 切片 A |
| Task / Run 生命周期 | ❌ | Phase 2 切片 A / B |

**依赖**：Phase 1.1（IAM 登录与令牌）—— 身份必须可注入，否则无法确定
会话归属的租户与创建者。

---

## 一、模块落点

| 模块 | 路径 | 职责 |
|---|---|---|
| 消息 ORM | `runtime/message/models.py` | `runtime.agent_message` 表映射 + `MessageRole` 枚举 |
| 消息仓储 | `runtime/message/repository.py` | 追加消息、按会话列消息、分配 `seq` |
| 消息编排 | `runtime/message/manager.py` | 消息写入的**领域编排**（`seq` 分配 + 落库） |
| 会话仓储扩展 | `runtime/session/repository.py` | 增「按租户列会话」「按 id 取会话」 |
| 会话服务 | `application/services/session_service.py` | 应用层编排：建会话、列会话、发消息（落库 + 执行） |
| 会话路由 | `application/api/routers/v1/sessions.py` | `POST /sessions` / `GET /sessions` / `GET /sessions/{id}/messages` / `POST /sessions/{id}/messages` |

**消息数据层落 Runtime 层**（`runtime/`）—— 消息是 Runtime 状态的一部分
（基线 §13.4 `runtime.agent_message`），与 `runtime.agent_session` 同域。
**服务层落 Application 层** —— 「发消息 = 落库 + 调 Agent」是跨
Runtime 与 Harness 的编排，Application 层是唯一合法的汇合点
（`CLAUDE.md` §3）。

---

## 二、`thread_id` ↔ `session_id` 一一对应（基线 §13.7 / ADR-0019 一）

`runtime.agent_session` 有**两个** UUID 列：`id`（主键）与 `thread_id`
（`UNIQUE NOT NULL`）。一一对应指的是**两个不同的 UUID 值**，不是同一个值
写两遍：

| | `id` | `thread_id` |
|---|---|---|
| 语义 | 会话行的**主键** | LangGraph Checkpointer 的**会话标识** |
| 谁生成 | 业务层（应用层） | 业务层（应用层） |
| 约束 | 主键 | `UNIQUE NOT NULL`（ADR-0007 / 基线 §13.7） |
| 取值 | 任意 UUID | 任意 UUID，**不得等于** `id` |

**为什么必须不同值** —— `thread_id` 是**对外暴露**的标识：
Phase 2 切片 C 接入 Checkpointer 后，它是 LangGraph 的 thread key，
会出现在 Checkpointer 存储、事件流与恢复扫描的键空间里。
若与 `id` 同值，则「会话主键」与「图执行命名空间」被永久绑死 ——
而这两者在领域上本就不同（一个会话可以有多次执行、多次恢复）。
ADR-0019 一已裁决「`thread_id` 独立列」。

**生成方**：应用层用 `new_uuid7()`（UUIDv7，全仓唯一生成入口，
`shared/utils/ids.py`）**生成两次** —— 一次给 `id`，一次给 `thread_id`。
数据层**不生成** —— `SessionRepository.create()` 的 `thread_id` 是
**必填参数**（既有契约），仓储不做「若为空则替我造一个」的隐式行为。

---

## 三、消息落库

### 3.1 表映射（`runtime.agent_message`）

DDL 已存在（`scripts/sql/V0001__initial_schema.sql`），
本阶段**只补 ORM 映射**，不改 DDL。

| 列 | ORM 类型 | 备注 |
|---|---|---|
| `id` | `Uuid` | 主键 |
| `tenant_id` | `Uuid` | → `iam.tenant.id` |
| `session_id` | `Uuid` | → `runtime.agent_session.id` |
| `task_id` | `Uuid` | **可空** —— 见 §3.3 |
| `run_id` | `Uuid` | **可空** —— 见 §3.3 |
| `seq` | `Integer` | Session 内单调递增 |
| `role` | `Text` | `user` / `assistant` / `system` / `tool` |
| `content` | `Text` | 消息正文 |
| `metadata` | `JSONB` | 可空 |
| `created_at` | `DateTime(tz)` | 无 `updated_at`（消息只追加） |

**两个属性名冲突**（declarative 保留名）：

* `metadata` 是 declarative 的保留属性 → ORM 属性名取 `message_metadata`，
  **列名保持** `metadata`（与 `execution_checkpoint_ref.checkpoint_metadata`
  同一手法）；
* `role` 在 Python 侧不是保留字，但为与枚举语义对齐，ORM 属性名取
  `role`，直接用 `Text` 列 —— **不引入 StrEnum 映射**，
  取值域由 `CheckConstraint` 表达（DDL 已有 `agent_message_role_check`）。

### 3.2 `seq` 分配

`seq` 在 **Session 内**单调递增，唯一约束 `(session_id, seq)`（ADR-0019 R2）。

**分配方式**：`MessageRepository.next_seq()` 取 `max(seq) + 1`。
**并发安全**：本阶段**不含** Session 并发约束（ADR-0027 D2），
但 `(session_id, seq)` 唯一约束在数据库层兜底 —— 并发写撞唯一约束
⇒ 事务失败回滚，**不产生错序数据**。本阶段不做重试。

### 3.3 `task_id` / `run_id` 为何可空（ADR-0039 D3）

ADR-0019 R3 裁决「助手消息必须有 `task_id`，由应用层保证」。
**本阶段不满足该裁决**，理由是硬约束冲突：

`runtime.agent_task.config_snapshot_id` 是 `NOT NULL`，外键指向
`app.config_snapshot`；而 Phase 1.0 的模型配置来自**环境变量**
（`EA_MODEL_*`），PG 里**没有任何配置数据**，也没有创建
`config_snapshot` 的代码路径。要建 Task 行，就得先建
`agent_config` → `config_revision` → `config_snapshot` 三级链 ——
那是**配置中心**（Phase 6）的能力，不是「Session 最小持久化」的。

**裁决**（ADR-0039 D3）：本阶段消息的 `task_id` / `run_id` **一律为 NULL**，
R3 自 **Phase 2 切片 B**（Task 真正产生时）起生效。这是对 R3 的**显式推迟**，
不是默默违反 —— 修订留痕写在 ADR-0019 的「修订」段。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| 造一条 `config_snapshot` 挂上 | 配置链的三级写入是 Phase 6 配置中心的职责；且 `config_snapshot` 语义是「已发布的不可变配置版本」—— 为一次聊天伪造一个「发布版本」是撒谎 |
| 建 Task 行但 `task_id` 留空 | Task 表没有「空壳」形态（`input` / `config_snapshot_id` 均 `NOT NULL`）—— 建不出半截行 |
| 让 `agent_task.config_snapshot_id` 可空 | 改 DDL 破坏基线 §13.7 与 ADR-0015 的既定设计，且为 Phase 1 的便利改动基线约束 —— 代价远大于收益 |

### 3.4 `role` 取值映射

DDL 的 `role` 取值域是 `user` / `assistant` / `system` / `tool`。
ADR-0019 R1 裁决「应用层负责与 LangGraph 的 `human` / `ai` / `tool` /
`system` 映射」。本阶段**只产出两种**：

| 业务事件 | `role` |
|---|---|
| 用户提交的问题 | `user` |
| Agent 的答复 | `assistant` |

`system` / `tool` 本阶段**不产出** —— 图内消息不落库
（`enterprise_agent.state` 的 `messages` 是**进程内** reducer 累积字段）。

---

## 四、应用层编排

### 4.1 建会话

```
POST /api/v1/sessions
```

**请求体**：**空**（无 body）。请求体里**没有**任何身份字段
（`CLAUDE.md` §4 红线 6）—— 租户与创建者由**服务端解析的身份**注入。

**成功（201）**：`{session_id, thread_id, created_at}`。

**身份**：与 `POST /agent/execute` 同一套 —— Bearer 令牌优先，
无令牌回退开发态身份（ADR-0037 D6）。

### 4.2 列会话

```
GET /api/v1/sessions?limit=50&offset=0
```

**成功（200）**：`{items: [{session_id, thread_id, title, created_at, updated_at}], total}`。

**归属过滤**：只返回**当前身份可见**的会话 ——
`tenant_id` 匹配**且**（`created_by` 为 NULL **或**等于当前用户）。
`created_by` 可空是 DDL 事实（`created_by` 列可空），故 NULL 行对同租户可见。

**排序**：按 `updated_at` **倒序**（最近活跃在前）。
`updated_at` 在**追加消息时刷新** —— 否则「最近说过话的会话」排不到前面。

**分页**：`limit` 默认 50、上限 200；`offset` 默认 0。
**上界必须有** —— 无上限的列表端点会被一张大表拖垮。

### 4.3 取消息历史

```
GET /api/v1/sessions/{session_id}/messages
```

**成功（200）**：`{items: [{message_id, role, content, seq, created_at}], total}`。
按 `seq` 升序。

**会话不存在或不属于当前身份** ⇒ **404**（不泄露「存在但无权看」）。

### 4.4 发消息（落库 + 执行）

```
POST /api/v1/sessions/{session_id}/messages
{ "content": "..." }
```

**这是本阶段的核心端点** —— 它把「消息落库」与「Agent 执行」串成一次
请求-响应（基线 §十九 Phase 1 验收第 5 条：前端完成端到端同步链路）。

**执行顺序**（顺序有讲究）：

```
1. 校验会话归属（不存在 / 不属于当前身份 ⇒ 404）
2. 落库 user 消息（seq = n）
3. 执行 Agent（同步，复用 Phase 1.0 的 AgentEngine + AgentService）
4. 落库 assistant 消息（seq = n+1）
5. 返回 {message_id, answer, model, usage?}
```

**为什么 user 消息先落库**：执行可能失败（模型超时 / 上游 5xx）。
若先执行后落库，失败时这次提问**完全不留痕** —— 用户重试后
历史里也看不到自己问过什么。**先落 user 消息**让失败也留下记录，
符合「PostgreSQL 是事实来源」（`CLAUDE.md` §4 红线 5）。

**执行失败时**：user 消息**已落库**，assistant 消息**不落**，
端点返回**统一错误信封**（状态码沿用 Phase 1.0 的模型错误码）。
前端据此展示错误 + 保留用户消息。

**幂等**：本阶段**不接** `Idempotency-Key`（ADR-0038 裁决其落点是
「未来的 Task 创建端点」，而本阶段**不创建 Task**）。
重复提交 ⇒ 重复落库、重复执行。

### 4.5 错误契约

| 情形 | 状态码 | `code` |
|---|---|---|
| 会话不存在 / 不属于当前身份 | 404 | `RESOURCE_NOT_FOUND` |
| `content` 缺失或为空白 | 400 | `VALIDATION_ERROR` |
| `content` 超长 | 422 | `VALIDATION_ERROR` |
| 身份未装配 | 503 | `DEPENDENCY_UNAVAILABLE` |
| 模型未配置 | 503 | `DEPENDENCY_UNAVAILABLE` |
| 模型上游失败 | 502 | `MODEL_UPSTREAM_ERROR` |
| 模型超时 | 504 | `MODEL_TIMEOUT` |
| 模型限流 | 429 | `MODEL_RATE_LIMITED` |

**沿用既有错误码，不新增** —— Phase 1.0 的模型错误码与
`docs/api/http-error-envelope.md` 已固化。

---

## 五、`ExecutionContext` 的 `session_id`

**本阶段仍不填** `ExecutionContext.session_id`。

理由：`shared/execution_context.py` 的「三个 ID 恒为 `None`」是
**契约级不变式**（`__post_init__` 主动丢弃并记 warning），
而本阶段的会话 ID 在**应用层**已可用 —— 但**图的执行上下文**里
`session_id` / `task_id` / `run_id` / `thread_id` 被**刻意排除**
（`harness/state/agent_state.py` 明写「Phase 2」）。

放开它需要同时改三处：`ExecutionContext` 的不变式、`agent_state` 的
排除清单、以及 ADR-0026 D2 的裁决。而本阶段**没有任何消费方** ——
Checkpointer 接入是 Phase 2 切片 C 的事。

**裁决**：本阶段**保持不变**，会话 ID 只在**应用层与数据层**流转。
Phase 2 切片 C 接 Checkpointer 时一并放开 —— 届时由 Runtime 侧填充，
`CLAUDE.md` §5.9 的字段集不变。

---

## 六、测试映射

| 改动 | 必跑测试集 |
|---|---|
| 消息 ORM | `tests/unit/test_orm_models.py`（映射表数 17 → **18**）+ `tests/integration/database/test_orm_consistency.py`（`EXPECTED_TABLES` 增 `runtime.agent_message`；「未映射表清单」断言改为不含 `agent_message`） |
| 消息仓储 | `tests/integration/database/test_runtime_repositories_core.py`（扩） |
| 消息编排 | `tests/unit/test_runtime_managers.py`（扩） |
| 会话仓储扩展 | `tests/integration/database/test_runtime_repositories_core.py`（扩） |
| 会话服务 | `tests/unit/test_session_service.py`（**新**） |
| 会话端点 | `tests/integration/api/test_session_endpoint.py`（**新**） |
| 架构守卫 | `tests/unit/test_architecture_imports.py`（全量） |
| 文档一致性 | `tests/unit/test_docs_consistency.py`（全量） |

**本阶段不跑**：全量回归、e2e、load（改动面限于 runtime 数据层 +
application 层，无跨模块改动）。

---

## 七、验收标准

1. `POST /sessions` ⇒ **201** + `session_id` / `thread_id`；
2. 建出的会话行 `thread_id ≠ id`，且 `thread_id` 全局唯一；
3. `GET /sessions` 只返回当前身份可见的会话，按 `updated_at` 倒序，
   `limit` 超过 200 ⇒ **422**；
4. `POST /sessions/{id}/messages` ⇒ user 消息与 assistant 消息**各一条**落库，
   `seq` 连续递增（n / n+1）；
5. 执行失败时 ⇒ user 消息**已落库**、assistant 消息**未落**、
   响应为**统一错误信封**；
6. 访问他人会话的 `/messages` ⇒ **404**；
7. `content` 为空白 ⇒ **400**；超长 ⇒ **422**；
8. 同一会话并发追加消息 ⇒ `seq` 不重复（唯一约束兜底）；
9. `agent_message` 的 `task_id` / `run_id` 本阶段**恒为 NULL**；
10. ORM ↔ DDL 一致性守卫全绿（映射表数 **18**）。
