# Phase 1.2 · Session 最小持久化与消息落库 —— 票据

规格：[`phase-1.2-session-persistence.md`](./phase-1.2-session-persistence.md)
决策：[ADR-0039](../adr/0039-phase-1.2-session-persistence-and-message-persistence.md)

## 一、票一览

| 内部编号 | 标题 | 阻塞于 | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-1120-T01` | 消息 ORM 映射（`runtime.agent_message`） | 无 | Runtime | ⬜ 未开始 |
| `EA-1120-T02` | 消息仓储（追加 / 列会话消息 / 分配 `seq`） | T01 | Runtime | ⬜ 未开始 |
| `EA-1120-T03` | 消息编排器（`MessageManager`） | T02 | Runtime | ⬜ 未开始 |
| `EA-1120-T04` | 会话仓储扩展（按租户列会话 / 按 id 取会话） | 无 | Runtime | ⬜ 未开始 |
| `EA-1120-T05` | 会话服务（建会话 / 列会话 / 取历史 / 发消息） | T03、T04 | Application | ⬜ 未开始 |
| `EA-1120-T06` | 会话路由（4 个端点） | T05 | Application | ⬜ 未开始 |
| `EA-1120-T07` | 应用装配（把会话服务挂上应用状态） | T05、T06 | Application | ⬜ 未开始 |
| `EA-1120-T08` | 文档回填（ADR / 台账 / `CLAUDE.md` / 数据库设计文档） | T01 ~ T07 | 文档 | ⬜ 未开始 |

## 二、阻塞图

```text
T01 ──► T02 ──► T03 ─┐
                      ├──► T05 ──► T06 ──► T07 ──► T08
T04 ─────────────────┘
```

---

### EA-1120-T01：消息 ORM 映射

新建 `runtime/message/` 子包（`__init__.py` + `models.py`），
映射 `runtime.agent_message`（规格 §3.1）。

**要点**：

* `metadata` 列 → ORM 属性名 `message_metadata`（列名不变）；
* `role` 用 `Text` + `CheckConstraint`（DDL 已有 `agent_message_role_check`），
  取值域 `user` / `assistant` / `system` / `tool`，**顺序与 DDL 一致**；
* 唯一约束 `(session_id, seq)` → `agent_message_session_id_seq_key`；
* 外键 4 个（`tenant_id` / `session_id` / `task_id` / `run_id`），
  命名走 `foreign_key_name()`；
* **无 `updated_at`**（消息只追加）→ 混 `CreatedAtMixin` 而非 `TimestampedMixin`；
* 登记进 `application/orm_registry.py`（17 → **18** 张）。

**必跑**：`tests/unit/test_orm_models.py`、
`tests/integration/database/test_orm_consistency.py`、
`tests/unit/test_architecture_imports.py`

---

### EA-1120-T02：消息仓储

新建 `runtime/message/repository.py`（规格 §3.2）。

**方法**：

* `append(session, *, tenant_id, session_id, role, content, task_id=None, run_id=None, metadata=None)` → `MessageRecord`；
* `list_by_session(session, session_id)` → `list[MessageRecord]`（按 `seq` 升序）；
* `next_seq(session, session_id)` → `int`（`max(seq) + 1`）；
* `count_by_session(session, session_id)` → `int`。

**契约**：接收外部传入的 `AsyncSession`、不开事务、不吞异常、
**不返回裸 ORM 对象**（返回 `MessageRecord` 值对象）。

**必跑**：`tests/integration/database/test_runtime_repositories_core.py`（扩）

---

### EA-1120-T03：消息编排器

新建 `runtime/message/manager.py`。

**`MessageManager.append_message()`** —— 编排「分配 `seq` + 落库」：
取 `next_seq` → 调仓储 `append`。**不开事务**（事务边界由调用方划定）。

**必跑**：`tests/unit/test_runtime_managers.py`（扩）

---

### EA-1120-T04：会话仓储扩展

`runtime/session/repository.py` 增两个方法（规格 §4.2）：

* `list_by_tenant(session, *, tenant_id, user_id, limit, offset)` →
  `list[SessionRecord]` + 总数 —— **归属过滤**：`tenant_id` 匹配
  **且**（`created_by` 为 NULL **或**等于 `user_id`）；
  排序 `updated_at` **倒序**；
* `find_by_id_with_tenant(session, *, session_id, tenant_id)` →
  `SessionRecord | None` —— 归属校验用（`created_by` 允许为 NULL）。

`SessionManager` 同步增对应的编排方法。

**必跑**：`tests/integration/database/test_runtime_repositories_core.py`（扩）、
`tests/unit/test_runtime_managers.py`（扩）

---

### EA-1120-T05：会话服务

新建 `application/services/session_service.py`（规格 §四）。

**方法**：

* `create_session(identity)` → 建会话行（`id` 与 `thread_id` **各生成一个** UUIDv7）；
* `list_sessions(identity, *, limit, offset)` → 列表；
* `list_messages(identity, session_id)` → 消息历史；
* `send_message(identity, session_id, content, *, request_id)` →
  落 user 消息 → 执行 Agent → 落 assistant 消息。

**要点**：

* 事务边界在**服务层**划定（`transaction()` / `read_session()`）；
* 执行 Agent **在事务之外** —— 模型调用可能耗时数十秒，
  不能持有数据库事务；
* user 消息与 assistant 消息是**两次独立事务**（执行夹在中间）；
* `content` 空白 ⇒ **400**；超长 ⇒ **422**（上限复用
  `EA_AGENT_MAX_QUERY_LENGTH`，不新增配置项）；
* 会话不属于当前身份 ⇒ **404**。

**必跑**：`tests/unit/test_session_service.py`（**新**）

---

### EA-1120-T06：会话路由

新建 `application/api/routers/v1/sessions.py`，4 个端点（规格 §四）：

| 方法 | 路径 | 成功码 |
|---|---|---|
| `POST` | `/sessions` | 201 |
| `GET` | `/sessions` | 200 |
| `GET` | `/sessions/{session_id}/messages` | 200 |
| `POST` | `/sessions/{session_id}/messages` | 200 |

**请求体不含任何身份字段**；路由只做校验 → 取依赖 → 调服务 → 转响应。

**必跑**：`tests/integration/api/test_session_endpoint.py`（**新**）

---

### EA-1120-T07：应用装配

`application/api/app.py` 的 lifespan 把会话服务挂上 `app.state`；
`application/api/deps.py` 增取用依赖。注册路由到 `v1/__init__.py`。

**必跑**：`tests/integration/api/test_session_endpoint.py`、
`tests/unit/test_app_factory.py`

---

### EA-1120-T08：文档回填

* 新增 `docs/adr/0039-phase-1.2-session-persistence-and-message-persistence.md`；
* `docs/adr/README.md` 索引登记；
* ADR-0027 D2 与 ADR-0019 R3 的**修订段**（显式推迟 / 扩展）；
* `docs/development/README.md` 台账（Phase 1.2 状态）；
* 根 `README.md` 阶段表；
* `CLAUDE.md` §7.2（ORM 映射 17 → **18** 张；对外端点增会话相关）；
* `CLAUDE.md` §5.7（前端功能 8 项 → **6 项**，与 ADR-0027 D2 收敛口径一致）；
* `docs/database/database-design.md`（ORM 覆盖表数、`agent_message` 映射登记）。

**必跑**：`tests/unit/test_docs_consistency.py`（全量）
