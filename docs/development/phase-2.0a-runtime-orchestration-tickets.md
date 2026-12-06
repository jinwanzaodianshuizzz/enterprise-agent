# Phase 2.0a · Ticket 拆分索引与票面

> 本页是 **Phase 2.0a（Runtime 编排内核）** 的票据拆分结果。
>
> - **唯一需求依据** 是
>   [`phase-2.0a-runtime-orchestration.md`](./phase-2.0a-runtime-orchestration.md)（下称「规格」）。
>   **不引入规格未定义的功能**；规格未覆盖处的分叉点已在 §五逐条**确认裁决**并落到对应票。
> - 内部编号 `EA-2A0-Txx` 用于代码注释与提交信息追溯。
> - **本阶段不新增 GitHub Issue**（沿用第二代承载方式，见 `docs/development/README.md` §三）——
>   本页**同时承载票面全文**，票面可直接进入 TDD，不依赖外部系统。
> - 决策留痕：[ADR-0032](../adr/0032-runtime-orchestration-state-and-concurrency-contract.md)，
>   由 **T09** 落地，**不静默覆盖**既有 ADR。

---

## 一、票一览

| 内部编号 | 标题 | 阻塞于（Blocked by） | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-2A0-T01` | 多 `AsyncSession` 并发测试夹具 | 无（可立即开始） | 测试 | ✅ 已实施 |
| `EA-2A0-T02` | Runtime 领域异常（`runtime/errors.py`） | 无（可立即开始） | Runtime | ✅ 已实施 |
| `EA-2A0-T03` | Task / Run 状态机（迁移表 + 状态转换服务） | T02 | Runtime | ✅ 已实施 |
| `EA-2A0-T04` | `runtime.session_lock` ORM 映射与 Repository | T01 | Runtime | ✅ 已实施 |
| `EA-2A0-T05` | `RuntimeExecutionContext` 落地 `shared/` | 无（可立即开始） | 跨层基础类型 | ✅ 已实施 |
| `EA-2A0-T06` | Session / Task / Run 三个 Manager | T03、T04、T05 | Runtime | ✅ 已实施 |
| `EA-2A0-T07` | Runtime Ports 协议与 DTO | 无（可立即开始） | Runtime | ✅ 已实施 |
| `EA-2A0-T08` | Checkpoint Coordinator（引用维护与查询） | T07 | Runtime | ✅ 已实施（2026-12-06） |
| `EA-2A0-T09` | 文档回填（ADR-0032 / `CLAUDE.md` §7.2 / 台账 / ADR-0029 勘误） | T01 ~ T08 全部 | 文档 | ✅ 已实施（2026-12-06） |

> **不新增票的三项**（规格已明确，避免票据冗余）：
> - `EventPort` 只有协议、无实现体 → 随 **T07** 落地，不单独占票；
> - `apps/assembly.py` 的 Runtime 装配入口 → 随 **T06** 落地（Manager 产出后才有东西可装配）；
> - `application/orm_registry.py` 登记 `session_lock` → 随 **T04** 落地。

---

## 二、阻塞图与推荐实施顺序

```text
        T01（并发夹具）        T02（errors）        T05（RuntimeExecutionContext）
              │                     │                        │
              ▼                     ▼                        │
          T04（session_lock）      T03（状态机）               │
              │                     │                        │
              └────────────┬────────┴────────────────────────┘
                           ▼
                    T06（三个 Manager）
                           │
        T07（Ports 协议）───┤   （T07 无前置依赖，可并行）
                           │
                           ▼
                    T08（Checkpoint Coordinator）
                           │
                           ▼
                    T09（文档回填）
```

| 轮次 | 票 | 说明 |
|---|---|---|
| 1 | T01、T02、T05、T07 | 四票**互不依赖**，可并行 |
| 2 | T03、T04 | 状态机与锁仓储；T03 依赖 T02 的异常类型 |
| 3 | T06 | 三个 Manager —— 本切片的主票，依赖面最宽 |
| 4 | T08 | Coordinator 依赖 Ports 协议（T07） |
| 5 | T09 | 文档回填，最后做 |

**关键路径**：`T02 → T03 → T06 → T09`。

---

## 三、规格章节 ↔ Ticket 映射

| 规格章节 | 覆盖票 |
|---|---|
| §2.4 可复用原子原语清单 | T09（勘误）、T09（清单重锚） |
| §4.4 分层落位 | T02、T05、T07、T08 |
| §7 状态机设计 | T03 |
| §8 Session 互斥与 `session_lock` | T04、T06 |
| §9 Manager 设计 | T02、T06 |
| §10 幂等设计 | T06 |
| §11 Runtime Ports 设计 | T07、T08 |
| §12 RuntimeExecutionContext | T05 |
| §13 Checkpoint Coordinator | T08 |
| §14 实施决策清单 | 全票 |
| §15 测试策略与验收标准 | T01 ~ T09 |

### 验收项覆盖核对（规格 §15.2）

| 验收项 | 覆盖票 |
|---|---|
| A1 | T07 |
| A2 | T07 |
| A3 | T04、T07、T08 |
| A4 | T06 |
| A5 | T06 |
| A6 | T06 |
| A7 | T03 |
| A8 | T03 |
| A9 | T02、T03 |
| A10 | T03 |
| A11 | T04 |
| A12 | T04、T09 |
| A13 | T01、T04、T06 |
| A14 | T01、T04、T06 |
| A15 | T04、T06 |
| A16 | T04、T06 |
| A17 | T04、T06 |
| A18 | T06 |
| A19 | T01、T06 |
| A20 | T08 |
| A21 | T05 |
| A22 | T06 |
| A23 | T01 |
| A24 | 全票 |
| A25 | T09 |
| A26 | T09 |

---

## 四、票面

### EA-2A0-T01：多 `AsyncSession` 并发测试夹具

**1. 实施目标**

让「并发断言」在本仓库里**第一次成为可能** —— 现有 runtime 集成测试的并发断言全是
「单 session 顺序调用两次模拟竞争」（如 `claim_queued` 连调两次断言第二次返回 `False`），
那种写法**证伪不了竞态**。

规格 §14 D18 要求：并发断言必须用**两个独立 `AsyncSession`**（各自从连接池取到独立连接）
真实并发，**禁止**单 session 顺序调用模拟。

**2. 当前代码现状**

- `backend/tests/integration/database/orm_fixtures.py` 提供 `db_engine`（**用例级**创建、
  `NullPool`）与 `db_session`（外层事务 + savepoint）。
- `db_session` 是**单个** session，且外层事务永不提交 —— **不适合并发断言**：
  两个 session 若共享同一个外层事务，天然串行。
- 唯一的多连接先例是 `backend/tests/integration/database/test_sequence.py` 的
  「并发取值不重复」：用 `threading.Barrier` + `ThreadPoolExecutor` + 每线程独立
  `psycopg.connect(..., autocommit=True)`，**同步阻塞**范式。

**3. 修改文件或模块范围**

- 新增：`backend/tests/integration/database/concurrent_fixtures.py`
  （**独立文件**，不并入 `orm_fixtures.py` —— 后者的夹具都是**用例级单 session**，
  并发夹具是**会话级多 session**，生命周期不同，混在一起会让人误用）
- 修改：`backend/tests/integration/database/__init__.py`（导出并发夹具）

**4. 前置依赖**

无。

**5. 具体实施要求**

- 提供一个**用例级**的 `AsyncEngine`（`NullPool`，供并发用例各自取独立连接）——
  **不得**复用 `db_engine` 的用例级生命周期，**也不得**复用会话级 `test_database`：

  > **裁决修正（2026-12-05）**：本票初稿写「会话级 `AsyncEngine`」，同时又要求
  > 「清理依赖用例级独立临时库」—— 二者矛盾。**会话级 `test_database` 是全测试共享的**，
  > 两个并发 session 的显式 `commit` 会污染其他用例。
  > **正确口径**：并发夹具基于既有的 `initialized_database` 夹具
  > （用例级建库 + 跑 `init_db.sql` + 用完销毁）构造**用例级** `NullPool` 引擎，
  > 再由该引擎派生两个互相独立的 `async_sessionmaker`。
  > 既有 `standalone_session_factory`（`orm_fixtures.py`）是同一思路的先例 —— **对齐它，
  > 不另造一套生命周期**。

- 提供一个 `concurrent_sessions` 夹具，产出**两个及以上互相独立的 `AsyncSession`**，
  每个 session 从引擎各自取连接，**不共享外层事务**；
- **跨包引用的完整依赖链**（T01 实施期发现，记录以免后续切片踩坑）：
  `concurrent_sessions` → `concurrent_engine` → `initialized_database` →
  `create_database` / `admin_connection` / `admin_target_guard` / `psql_binary`，
  而后四个定义在 `tests/integration/database/conftest.py` ——
  **只有本包内的用例能直接拿到**。
  **本切片（T04 / T06）的并发测试落在本包内**（既有 runtime 仓储集成测试
  同在此处），**不需要**跨包重新导出。
  但**后续切片若把 runtime 集成测试另立包**，其 conftest 必须把这些**一并重新导出**
  —— 漏掉 `admin_target_guard` 会让安全护栏在跨包场景**静默失效**；
- 夹具**不自动回滚**：并发用例要验证「提交后另一方看得见」，
  需要显式 `commit`；清理依赖用例级独立临时库（`initialized_database` 路径），
  **不得**用 `KEYS` 式的全库清理；
- 遵守既有安全护栏：库名前缀 `ea_test_` + `CREATED_DATABASES` 白名单双重校验
  （`tests/integration/database/safety.py`），失败用例**保留现场**并输出脱敏清理命令。

**6. 测试要求**

- 夹具自身要有一个**自测用例**：两个独立 session 在真并发下互不可见对方的未提交写入，
  提交后可见 —— 证明「确实是两个连接、确实并发」，而不是又一种顺序模拟；
- 该自测用例带 `integration` + `database` 标记；
- **自测用例必须显式体现提交时序**（见 §六「并发时序纪律」）：PostgreSQL 的
  **唯一索引冲突是「阻塞等待」而非「立即报错」** —— 后到者会等前一个事务
  提交 / 回滚才拿到结果。「提交后另一方看得见」这一断言**必须先 `commit` 再观察**，
  否则读到的仍是旧快照。

**7. 验收标准**

- [ ] 存在并发夹具，能产出 ≥ 2 个互相独立的 `AsyncSession`，各持独立连接。
- [ ] 夹具自测用例证明「未提交写入互不可见、提交后可见」，
      且**显式体现提交时序**（先 `commit` 再观察）。
- [ ] 夹具基于**用例级独立临时库**（`initialized_database`），
      **未**复用会话级共享 `test_database`。
- [ ] 夹具遵守既有库安全护栏，失败时保留现场并输出脱敏清理命令。
- [ ] 无单 session 顺序调用式的「假并发」断言。

---

### EA-2A0-T02：Runtime 领域异常（`runtime/errors.py`）

**1. 实施目标**

给「非法状态迁移」与「锁被他人持有」两件事各一个**稳定、可分支判断**的异常类型，
而不是让调用方去解析错误消息文本。

规格 §9.5 裁决：两个异常都继承 `shared.exceptions.EnterpriseAgentError`，
`category` 取 `VALIDATION_ERROR`，细分语义由 `code` 承载。

**2. 当前代码现状**

- `backend/src/enterprise_agent/shared/exceptions/__init__.py` 只有
  `EnterpriseAgentError` 与 `ResourceNotFoundError` 两个类。
- `ErrorCategory`（`shared/enums/`）共 9 个值，**没有** `CONFLICT` ——
  规格已裁决**不增枚举值**（CLAUDE.md §5.6 的统一错误分类是共享契约）。
- `runtime/` 下**无** `errors.py`，Runtime 层目前不产生任何领域异常。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/errors.py`

**4. 前置依赖**

无。

**5. 具体实施要求**

- 新增两个异常类，均继承 `EnterpriseAgentError`：

  | 类 | `code` | `category` |
  |---|---|---|
  | `InvalidStateTransitionError` | `INVALID_STATE_TRANSITION` | `VALIDATION_ERROR` |
  | `SessionLockedError` | `SESSION_LOCKED` | `VALIDATION_ERROR` |

- `InvalidStateTransitionError` 至少携带：`from_status`、`to_status`、`entity_type`
  （`"task"` / `"run"`），便于诊断；
- `SessionLockedError` 至少携带：`session_id`、`holder`（当前持有者标识，可空）；
- **不引入新的 `ErrorCategory`**；
- 异常消息**面向调用方安全** —— 不得包含数据库连接串、内部路径、堆栈；
  诊断细节走 `details`（`EnterpriseAgentError` 既有契约，只进日志）；
- `runtime/errors.py` **不得** import `harness` 任何模块。

**6. 测试要求**

- 单元测试：两个异常的 `code` / `category` / `details` 契约；
- 单元测试：消息中不出现堆栈 / 连接串（可用断言或脱敏器行为间接验证）。

**7. 验收标准**

- [ ] `runtime/errors.py` 存在，两个异常类的 `code` / `category` 与规格 §9.5 一致。
- [ ] `ErrorCategory` 枚举**未新增**成员。
- [ ] 两个异常均携带规格要求的诊断字段。
- [ ] `runtime/errors.py` 零 `harness` import。

---

### EA-2A0-T03：Task / Run 状态机（迁移表 + 状态转换服务）

**1. 实施目标**

给 Task 与 Run 的状态变更一个**唯一收口点**，让「非法迁移」从静默生效变成明确失败。

规格 §7 与 ADR-0032 D1 / D2 裁决：状态机是**纯逻辑模块**（无数据库访问），
持有该域的合法迁移表，非法迁移抛 `InvalidStateTransitionError`。

**2. 当前代码现状**

- `runtime/task/repository.py::update_status` 与 `runtime/run/repository.py::update_status`
  都是**行级条件更新**（`WHERE status = from_status` + 受影响行数判定）——
  防并发覆盖，**不防非法迁移**。
- 全仓**没有任何迁移表**，`runtime/` 下**零** `status_machine` 模块。
- `TaskStatus`（8 值）与 `RunStatus`（7 值）枚举已在
  `runtime/task/models.py` / `runtime/run/models.py` 定义。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/task/status_machine.py`
- 新增：`backend/src/enterprise_agent/runtime/run/status_machine.py`

**4. 前置依赖**

T02（异常类型）。

**5. 具体实施要求**

- 每个模块导出**一张迁移表**（`from → frozenset(of to)`）与**一个断言函数**；
- 迁移表内容**逐条**与规格 §7.2 / §7.3 一致，**不得增删任何一条边**；
- 断言函数签名用**枚举**（`TaskStatus` / `RunStatus`），不用裸字符串；
- 断言函数**只抛异常** —— 不返回布尔、不记日志、不碰数据库；
- 模块**零 IO**（不 import sqlalchemy、不持有 `AsyncSession`）；
- 终态的允许集合必须是**空集**（`frozenset()`），不得省略该键。

**6. 测试要求**

- 单元测试（**参数化穷举**）：`TaskStatus × TaskStatus` 的**全部 64 种组合**
  （Run 为 7×7 = 49 种），逐一断言「合法则通过、非法则抛
  `InvalidStateTransitionError`」；
- **真相源必须是规格 §7.2 / §7.3 的表格，不是迁移表本身**：

  > **裁决修正（2026-12-05）**：本票初稿写「期望表**由迁移表本身导出**」——
  > 那是**同义反复**：期望值从被测实现导出，测试**永远绿**，
  > 迁移表改错一条边也测不出来（违反 `/tdd` 的 tautological 反模式）。
  > **正确口径**：测试内**独立硬编码**规格 §7.2 / §7.3 的合法边集合
  > （作为「规格抄本」常量），与实现的迁移表做**双向相等断言**
  > —— 既查「实现多了一条边」，也查「实现少了一条边」。
  > 抄本本身是**手写**的（照规格 §7.2 / §7.3 逐条抄），**不 import 迁移表**。
  > 代价是「两份真相」确实存在 —— 但正确方向是「规格抄本 vs 实现」，
  > 而不是「实现 vs 实现」。

- 单元测试：Task 三个终态、Run 四个终态的出边集合**均为空**；
- 单元测试：断言函数**不返回**任何值（返回 `None`）。

**7. 验收标准**

- [ ] 两个 `status_machine.py` 存在，迁移表与规格 §7.2 / §7.3 逐条一致。
- [ ] 穷举测试覆盖 Task 64 种、Run 49 种组合，无遗漏。
- [ ] 非法组合抛 `InvalidStateTransitionError`。
- [ ] 两个模块零数据库依赖（AST 断言无 sqlalchemy import）。

---

### EA-2A0-T04：`runtime.session_lock` ORM 映射与 Repository

**1. 实施目标**

把 `runtime.session_lock` 从「DDL 里的一张表」变成**有 ORM、有 Repository、可被并发正确使用**的
Session 互斥机制。

规格 §8.1 ~ §8.4 裁决：靠部分唯一索引冲突获取锁、过期锁可抢占且换 `fencing_token`、
释放幂等且校验持有者。

**2. 当前代码现状**

- DDL 已建：`scripts/sql/V0001__initial_schema.sql` 的 `runtime.session_lock`
  （含 `uq_session_lock_session_id_where_released_is_null` 与
  `idx_session_lock_expires_at_where_released_is_null`、4 条 FK 索引）。
- **无 ORM 映射**：`application/orm_registry.py` 的 13 张表清单不含它；
  `runtime/` 下无相关模块。
- **无 Repository**：`backend/src/` 全仓 `session_lock` 零命中。
- 既有集成测试 `tests/integration/database/test_unique_constraints.py`
  已用**catalog 驱动的行工厂**验证过该部分唯一索引（不经 ORM）。
- `fencing_token` 在本表**可空、无 DEFAULT**（与 `worker_lease` 的 NOT NULL 不同）。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/session/lock_repository.py`
  （规格 §8.1 已裁决：**独立文件**，不并入 `session/repository.py`）
- 修改：`backend/src/enterprise_agent/runtime/session/models.py`
  （新增 `SessionLock` 模型）
- 修改：`backend/src/enterprise_agent/application/orm_registry.py`（登记第 14 张表）

**4. 前置依赖**

T01（并发夹具，供本票的并发断言使用）。

**5. 具体实施要求**

- ORM 模型**逐字**对齐 DDL：列名、类型、可空性、默认值、约束名
  （`session_lock_pkey` / `session_lock_tenant_id_fkey` / `session_lock_session_id_fkey` /
  `session_lock_task_id_fkey` / `session_lock_run_id_fkey`）、两个索引；
  **`fencing_token` 可空**（DDL 原样）；
- Repository 至少提供：
  - `acquire(...)` —— 插入锁；撞唯一索引 → 捕获 `IntegrityError` →
    尝试**抢占过期锁**（条件 UPDATE `WHERE session_id=? AND released_at IS NULL AND expires_at < now()`，
    同时更新持有者、`acquired_at`、`expires_at` 并写入**新的 `fencing_token`**）；仍失败 → 抛 `SessionLockedError`；
  - `renew(...)` —— 条件更新延长 `expires_at`；
  - `release(...)` —— 条件更新置 `released_at`，**条件含持有者匹配**；
    受影响行数为 0 **不报错**（幂等）；
  - `find_active(session_id)` —— 查询当前活动锁；
- **`fencing_token` 取值**必须走 `next_fencing_token`（`SELECT nextval('runtime.fencing_token_seq')`），
  **不得**自造序列；
- **明确禁止**「先查后写」获取路径 —— 代码审查项；
- Repository **不开事务**（沿用 ADR-0023 D3 口径）；
- **两个索引必须以 `Index` 声明**（不是 `UniqueConstraint`）：

  > **裁决修正（2026-12-05）**：本表的部分唯一索引是
  > `CREATE UNIQUE INDEX ... WHERE released_at IS NULL` ——
  > SQLAlchemy 侧必须写 `Index(..., unique=True,
  > postgresql_where=text("released_at IS NULL"))`；
  > **误写为 `UniqueConstraint` 会被 ORM 守护判为「多余唯一约束」**。
  > 另：既有 `orm_guard.py` **只比对 `表.constraints` 里的 `UniqueConstraint`，
  > 完全不比对 `Index`** —— 也就是说**本表的两个索引不在守护覆盖内**，
  > 守护全绿**不等于**索引声明正确。

- **索引比对是本票的独立验收义务**（不得依赖 ORM 守护）：
  必须另写一条断言，把 catalog 的 `pg_indexes` 里本表的两个索引
  （名称 / 唯一性 / 列 / `WHERE` 谓词）与 ORM 的 `Index` 声明**逐项比对**。

**6. 测试要求**

- 集成测试：ORM ↔ DDL 逐字一致（既有 `orm_guard` 自动纳入，本表进入 `EXPECTED_TABLES`）；
- 集成测试（**真并发**，用 T01 夹具）：同一 Session 并发获取 → 只有一条活动锁，
  其余抛 `SessionLockedError`；
- 集成测试：过期锁可被抢占，**抢占方拿到不同的 `fencing_token`**；
- 集成测试：未过期锁抢不到；
- 集成测试：释放后可再次获取；**重复释放幂等不报错**；
- 集成测试：**旧持有者不能释放已被抢占的锁**；
- 集成测试（**跨租户**）：抢占路径的条件 UPDATE **必须**带 ``tenant_id`` 条件 ——
  锁已过期时，漏掉该条件会让**乙租户抢走甲租户的锁**（跨租户越权）。
  **注意**：该用例必须让被抢的锁**已过期** —— 未过期时抢占条件
  ``expires_at < now()`` 本就不成立，去掉 ``tenant_id`` 条件也照样失败，
  用例就测不出东西；
- **并发用例必须显式设计提交时序**（见 §六「并发时序纪律」）：

  > **裁决修正（2026-12-05）**：PostgreSQL 的**唯一索引冲突是「阻塞等待」
  > 而非「立即报错」** —— 后到的 `INSERT` 会等前一个事务**提交 / 回滚**才拿到结果。
  > 因此「两个并发 acquire 只成功一个」这一断言**必须**让**成功方先 `commit`**，
  > 失败方才会真正撞到唯一索引并抛错；否则失败方会**一直阻塞**，
  > 用例挂死到超时（表现为「测试很慢」而非「测试失败」）。
  > 抢占路径（§8.4 的条件 UPDATE）同理。

- **索引声明的独立比对用例**（对应 §五「修改文件或模块范围」新增的义务）：
  比对 catalog `pg_indexes` 与 ORM `Index` 声明的名称 / 唯一性 / 列 / `WHERE` 谓词。

**7. 验收标准**

- [ ] `session_lock` 进入 ORM 覆盖清单（13 → 14 张表），ORM ↔ DDL 守护通过。
- [ ] 两个索引以 `Index` 声明，且**独立比对用例**验证名称 / 唯一性 / 列 / `WHERE` 谓词
      （ORM 守护**不覆盖** `Index`，不得以其全绿代替）。
- [ ] 获取路径**无**「先查后写」。
- [ ] 过期锁可抢占且 `fencing_token` 已更换。
- [ ] 释放幂等且校验持有者。
- [ ] 全部并发断言使用 T01 夹具的两个独立 `AsyncSession`，
      且**显式设计提交时序**（成功方先 `commit`）。

---

### EA-2A0-T05：`RuntimeExecutionContext` 落地 `shared/`

**1. 实施目标**

把 CLAUDE.md §5.9 已定的第四个上下文对象**落地成代码**，让后续切片不必各自定义运行时标识。

规格 §12 裁决：落 `shared/runtime_execution_context.py`，字段集**恰为四个**，
frozen dataclass，ID 用 `str`。

**2. 当前代码现状**

- `RuntimeExecutionContext` **不存在**（全仓零命中）。
- CLAUDE.md §5.9 已定字段集：`task_id` / `run_id` / `attempt` / `fencing_token`。
- `shared/execution_context.py` 已存在，其 `ExecutionContext` 是 `frozen=True` dataclass，
  ID 一律用 `str` —— **本票沿用同一表达方式**（跨层不泄漏 ORM 类型）。
- Phase 1.0 规格 §13.3 D3 已明确 `RuntimeExecutionContext` 属 Phase 2。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/shared/runtime_execution_context.py`

**4. 前置依赖**

无。

**5. 具体实施要求**

- 字段集**恰为四个**，多一个即与 CLAUDE.md §5.9 冲突：

  | 字段 | 类型 | 说明 |
  |---|---|---|
  | `task_id` | `str` | 任务标识 |
  | `run_id` | `str` | 执行尝试标识 |
  | `attempt` | `int` | 第几次尝试（从 1 起） |
  | `fencing_token` | `int` | 当前执行权令牌 |

- `frozen=True` 的 dataclass（与 `ExecutionContext` 同规）；
- **不得**新增 `tenant_id` / `user_id` / `roles` / `permissions` —— 身份属 `ExecutionContext`；
- **不得**承载 ORM 对象 / `AsyncSession` / 凭据；
- **不得**承载配额 / 并发数 / 速率限制（CLAUDE.md §5.9 明令禁止）；
- 本票**只定义类型**，不装配、不填充 —— 四个字段在切片 A 全部无生产者（规格 §12.3）；
- **`shared/` 不得越层依赖**（架构守卫规则六）—— 本模块零 framework import。

**6. 测试要求**

- 单元测试：字段集**恰为四个**（用 `dataclasses.fields` 断言集合相等）；
- 单元测试：不可变（赋值抛 `FrozenInstanceError`）；
- 单元测试：类型注解与规格一致。

**7. 验收标准**

- [ ] `RuntimeExecutionContext` 存在，字段集恰为规格 §12.2 的四个。
- [ ] `frozen=True`，ID 为 `str`。
- [ ] 无 ORM / Session / 凭据 / 配额字段。
- [ ] 架构守卫规则六通过（`shared/` 零越层依赖）。

---

### EA-2A0-T06：Session / Task / Run 三个 Manager

**1. 实施目标**

把数据层原子原语**编排成有语义的领域操作** —— 建立会话、持锁、建任务、推进状态、
**幂等**建 Run。这是切片 A 的主票。

规格 §9.1 定了方法集，§10 定了幂等语义，§9.3 定了事务边界。

**2. 当前代码现状**

- `runtime/` 下**零 Manager** —— 只有 `models.py` + `repository.py` 两种角色。
- `RunRepository.create` docstring 明写「`(task_id, attempt)` 唯一由**数据库**保证 ——
  **不做预检**」；重复插入直接撞约束抛 `IntegrityError`。
- `RunRepository.update_status` **不带 `tenant_id` 条件**（与 Task 的口径不一致）——
  Manager 层必须自行校验租户归属。
- `EventRepository.next_seq` 是读-改-写（**本切片不碰**，随切片 C 处理）。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/session/manager.py`
- 新增：`backend/src/enterprise_agent/runtime/task/manager.py`
- 新增：`backend/src/enterprise_agent/runtime/run/manager.py`
- 修改：`backend/apps/assembly.py`（新增 Runtime 组件装配入口）

**4. 前置依赖**

T03（状态机）、T04（锁仓储）、T05（`RuntimeExecutionContext`）。

**5. 具体实施要求**

**方法集**（与规格 §9.1 一致，不得增删）：

- `SessionManager`：`create_session` / `find_by_thread_id` / `acquire_session_lock` /
  `renew_session_lock` / `release_session_lock`
- `TaskManager`：`create_task` / `list_by_session` / `claim_task` / `transition_task`
- `RunManager`：`ensure_run` / `list_by_task` / `transition_run` / `mark_lost`

**事务边界**：三个 Manager **均不开事务** —— 接收外部传入的 `AsyncSession`，
**代码中不得出现** `begin()` / `commit()` / `rollback()`。

**状态推进**：`transition_task` / `transition_run` **必须**先经状态机校验合法前驱，
再调用仓储的条件更新；条件更新受影响行数为 0 → 抛 `InvalidStateTransitionError`
（并发导致状态已变）。

**幂等创建**（`ensure_run`）：
- 先查 `(task_id, attempt)` → 命中直接返回既有 Run；
- 未命中 → 插入；撞唯一约束 → **再查一次并返回既有 Run**（**不是抛错**）；
- 该语义是「重复消息不重复创建 Run」的切片 A 落点（规格 §10）。

**租户校验**：`transition_run` / `mark_lost` 在调用仓储前必须校验实体的 `tenant_id`
与调用方一致（因 `RunRepository.update_status` 不带 `tenant_id` 条件）。

**`create_task` 的预留位**：
- 签名**预留** Task 业务幂等键参数位（默认 `None`）与消息契约参数位 ——
  **当前实现忽略并注明「Task 业务幂等键待独立裁决」**（规格 §10.3）；
- **不得**因此新增数据库列（§14 D2）。

**不写 Outbox**：三个 Manager **均不得**调用 `OutboxRepository.append`

> ⚠️ **该条已被切片 B 第 3 轮修订**（2026-12-06 · 票据 `EA-2B0-T11` · 裁决 D14）——
> **只有生产者侧** `TaskManager` 写 Outbox；`SessionManager` / `RunManager`
> **仍不得**调用 `OutboxRepository.append`。
> 实施记录见
> [`phase-2.0b-runtime-message-and-execution-tickets.md`](./phase-2.0b-runtime-message-and-execution-tickets.md)
> 「一·五·四 · 第 3 轮实施记录」。
（消息契约属切片 B，ADR-0029 §D4）。

**装配**：`apps/assembly.py` 提供产出四个 Runtime 组件
（`SessionManager` / `TaskManager` / `RunManager` / `CheckpointCoordinator`）
的入口；**本票只装配前三个**（Coordinator 在 T08）。

**6. 测试要求**

- 单元测试：方法集与规格 §9.1 一致（签名检查）；
- 单元测试：Manager 源码**无** `begin` / `commit` / `rollback` 调用；
- 单元测试：Manager 源码**无** `OutboxRepository` 引用；
- 集成测试：Manager 调用**未提交**的会话后，仓储层能观察到写入（证明未自开事务）；
- 集成测试（**真并发**，T01 夹具）：并发 `ensure_run` 只产生一条 Run，且两次返回**同一个 `id`**；
- 集成测试（**真并发**，T01 夹具）：同 Session 并发建 Task 路径 → 只一个活动锁；
- **并发用例必须显式设计提交时序**（见 §六「并发时序纪律」）：
  `ensure_run` 的「撞唯一约束 → 再查一次读回」在真并发下依赖
  **先到者已提交** —— 否则后到者的 `INSERT` 会**阻塞等待**而非立刻报错，
  用例会挂死到超时。断言「两次返回同一个 `id`」必须在**两次都拿到结果之后**做。
- 集成测试：`transition_*` 遇非法迁移抛 `InvalidStateTransitionError`；
- 集成测试：跨租户 `transition_run` 被拒。

**实施期发现（2026-12-06 · 记入票面以免后续切片重蹈）**：

1. **并发用例必须设「同步插入点」** —— 不设时，两个协程常呈
   「甲先查→甲插入→甲提交→乙再查（已命中）」的**顺序**时序，
   **后到者的 INSERT 根本没发生**，「撞约束读回」这条路径**一次都没跑到** ——
   把 SAVEPOINT 去掉测试**照样全绿**。那正是本票据要防的「假并发」。
   **正确做法**：注入一个在真正 INSERT 前 `await asyncio.Barrier(2)` 的仓储，
   强制两个协程同时发起 INSERT。
2. **并发用例的数据必须在并发夹具自己的库里造** ——
   ``concurrent_sessions`` 走**用例级独立临时库**，与 ``db_session`` 的
   会话级共享库**不是同一个库**；用 ``db_session`` 造的数据在并发库里
   不存在（外键直接失败）。
3. **`Repository.find_by_id` 基座存在潜伏 bug** —— 共享基座的
   ``find_by_id`` 用 ``session.get(model, id)``（默认形态），UPDATE 之后
   返回的是**过期实例**（服务端默认值列 ``updated_at`` 过期），
   DTO 转换触发惰性加载 → **``MissingGreenlet``**。
   触发需**三个条件同时成立**：① 先 ``find_by_id`` 一次（把实例加载进
   identity map）；② 再 UPDATE 且**中间不 commit**；③ 读的是**服务端默认值列**。
   Manager 层状态推进（读当前 → 条件更新 → 再读）**正是这个形状**。
   **已修复**（基座改用 ``populate_existing=True``）并补回归哨兵
   ``tests/integration/database/test_repository_base_find_by_id.py``。

**7. 验收标准**

- [ ] 三个 Manager 存在，方法集与规格 §9.1 一致。
- [ ] 零 `begin` / `commit` / `rollback`。
- [ ] 零 Outbox 写入。
- [ ] 状态推进全部经状态机校验。
- [ ] `ensure_run` 顺序与并发下均只产一条 Run，返回既有 Run 而非抛错。
- [ ] `create_task` 预留位存在，但**无**数据库列变更。
- [ ] `apps/assembly.py` 能装配出前三个 Manager。

---

### EA-2A0-T07：Runtime Ports 协议与 DTO

**1. 实施目标**

把 `runtime/ports/` 从**只有 docstring 的空壳**变成**有协议、有 DTO**的跨层通道 ——
这是「Harness ↔ Runtime 只能经 Ports 单向交互」这条架构规则**唯一的承载物**。

规格 §11 裁决：范围**恰为** `CheckpointRefPort` + `EventPort`（边界文档 §3.4 已定，不增不减）；
签名用 **ports 层独立 DTO**，不暴露 Runtime 内部 `*Record`，不用裸 dict。

**2. 当前代码现状**

- `runtime/ports/__init__.py` **只有 docstring**，零个 Protocol、零行代码。
- `harness/` 对 `runtime.*` **零 import** —— 依赖方向尚未建立。
- 边界文档 §3.4 定的第一阶段覆盖范围：Checkpoint 引用维护与查询、AgentEvent 发布。
- 既有 Repository 返回 runtime 内部 `*Record`（如 `CheckpointRefRecord`）。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/ports/checkpoint_port.py`
- 新增：`backend/src/enterprise_agent/runtime/ports/event_port.py`
- 修改：`backend/src/enterprise_agent/runtime/ports/__init__.py`（导出两个协议与 DTO）

**4. 前置依赖**

无（可与 T01 ~ T05 并行）。

**5. 具体实施要求**

**文件按主题拆分**（边界文档 §3.4「按需在 `runtime/ports/` 内按主题拆分文件」）。

**`CheckpointRefPort`**：

```text
register_reference(task_id, run_id, thread_id, checkpoint_id, checkpoint_ns, metadata) -> CheckpointRefInfo
list_by_run(run_id) -> Sequence[CheckpointRefInfo]
find_by_checkpoint(thread_id, checkpoint_id) -> CheckpointRefInfo | None
```

**`EventPort`**：

```text
publish(task_id, event_type, payload, run_id=None) -> EventInfo
```

- **`publish` 不暴露 `seq` 参数** —— `seq` 分配权收在实现方一处（规格 §11.3）；
- `EventPort` 本切片**只定义协议，不实现**（Event Manager 属切片 C，ADR-0029 §D1）。

**DTO**（frozen dataclass，落 `runtime/ports/` 内）：

| DTO | 字段 |
|---|---|
| `CheckpointRefInfo` | `id` / `task_id` / `run_id` / `thread_id` / `checkpoint_id` / `checkpoint_ns` / `metadata` |
| `EventInfo` | `id` / `task_id` / `run_id` / `seq` / `event_type` / `created_at` |

- Protocol 签名**只用**这些 DTO + 标量；**不得**出现 `*Record`；
- **不得**用裸 `dict` 表达结构化返回值；
- DTO 不可变（`frozen=True`）。

**边界纪律**：
- `runtime/ports/` **零** `import harness`（边界文档 §3.3「无循环」）；
- `runtime/ports/` **不得** import Runtime 实现模块（`runtime.session` / `runtime.task` 等）——
  协议与实现分离，实现方反过来实现协议；
- Ports **不得**放进 `shared/`（CLAUDE.md §5.9）。

**签名不得承载租户身份与执行权令牌**（规格 §11.3.1）：

- `tenant_id` / `session_id` **不得**出现在 Protocol 签名里 ——
  DDL 里两列均 NOT NULL，但它们**由 Runtime 实现方从 `task_id` 反查**
  （`agent_task` 已有 `tenant_id` 与 `session_id`）。
  **理由**：CLAUDE.md §4 红线 6「可信身份由服务端注入，LLM 不可修改」——
  租户身份一旦成为调用方可填的字段，跨租户写入只需填错一个值；
  **由数据反查**则把租户归属钉死在数据本身，调用方无从干预。
- `fencing_token` **不得**出现在 Protocol 签名里 ——
  CLAUDE.md §5.9 的「必要时校验」由**实现方**判定最准
  （Checkpoint Coordinator 与 Event Manager 手里有 `RuntimeExecutionContext`）。

**6. 测试要求**

- 单元测试：Protocol 的方法签名与规格 §11.3 一致；
- 单元测试：签名中**不出现** `Record` 类型（AST 或注解检查）；
- 单元测试：DTO 为 frozen；
- 单元测试（架构）：`runtime/ports/` 零 `harness` import、零 Runtime 实现模块 import；
- 单元测试（架构）：Protocol 签名中**不出现** `tenant_id` / `session_id` /
  `fencing_token` 参数（规格 §11.3.1 的反向断言 —— 防止后续切片顺手加进来）。

**7. 验收标准**

- [ ] 两个主题文件存在，各自定义对应 Protocol。
- [ ] 两个 DTO 存在且不可变，字段与规格 §11.4 一致。
- [ ] Protocol 签名无 `*Record`、无裸 dict 返回。
- [ ] `EventPort.publish` 无 `seq` 参数。
- [ ] Protocol 签名无 `tenant_id` / `session_id` / `fencing_token` 参数。
- [ ] `runtime/ports/` 零 `harness` import、零实现模块 import。

---

### EA-2A0-T08：Checkpoint Coordinator（引用维护与查询）

**1. 实施目标**

把 Run ↔ Checkpoint 的**引用关系**收进一个受控组件，使调用方不必直接摸
`runtime.execution_checkpoint_ref`。

规格 §13 裁决：本切片做到**引用维护 + 查询**；**恢复协调挂账切片 C**（需要读
Checkpointer 实际状态，而 Checkpointer 是切片 C 才引入的）。

**2. 当前代码现状**

- `runtime/checkpoint/repository.py` 的 `CheckpointRefRepository` 已有 3 个方法
  （`create` / `list_by_run` / `find_by_checkpoint`），返回 `CheckpointRefRecord`。
- `runtime/checkpoint/` 下**无** Coordinator。
- `runtime.execution_checkpoint_ref` 的 ORM 模型**已存在**（Phase 0.5C-01），
  **不含**任何承载 Graph State 的列。
- `harness/graph/executor.py` 明确「不接 Checkpointer」，`harness` 与 Checkpointer
  **零代码接触**。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/runtime/checkpoint/coordinator.py`
- **实施期回填（2026-12-06，实际改动清单）**：
  - 新增：`backend/src/enterprise_agent/runtime/scopes.py`（会话作用域类型的中立落位）、
    `backend/tests/unit/test_checkpoint_coordinator.py`、
    `backend/tests/integration/database/test_checkpoint_coordinator.py`；
  - 修改：`backend/src/enterprise_agent/runtime/ports/checkpoint_port.py`
    （通道的失败契约 `CheckpointReferenceError` / `CheckpointReferenceReason`）、
    `backend/src/enterprise_agent/runtime/errors.py`（落位判据补一句说明）、
    `backend/apps/assembly.py`
    （四组件装配 + 会话作用域注入）、`backend/src/enterprise_agent/runtime/checkpoint/__init__.py`
    （包边界说明）、`backend/tests/unit/test_runtime_managers.py`
    （装配断言由三个组件改为四个）。

**4. 前置依赖**

T07（`CheckpointRefPort` 协议）。

**5. 具体实施要求**

- `CheckpointCoordinator` **实现** `CheckpointRefPort`；
- 只做三件事：①ports DTO ↔ 仓储 Record 的转换**收在一处**；②校验 `thread_id` 与
  `agent_session.thread_id` 的一致性（`task_id → session_id → agent_session.thread_id`
  链路）；③提供受控入口；
- **租户归属由 `task_id` 反查，不接受调用方传入**（规格 §11.3.1）：

  > `runtime.execution_checkpoint_ref.tenant_id` 在 DDL 里是 **NOT NULL**，
  > 而 `CheckpointRefPort` 签名**不含** `tenant_id` ——
  > Coordinator 必须由 `task_id` 查 `runtime.agent_task` 取得其 `tenant_id`（与
  > `session_id`）后落库。**理由**：CLAUDE.md §4 红线 6「可信身份由服务端注入，
  > LLM 不可修改」—— 租户身份若成为调用方可填的字段，填错即跨租户写入；
  > **由数据反查**把租户归属钉死在数据本身，调用方无从干预。
  > **本切片不校验 `fencing_token`** —— 切片 A 没有 Worker 与 Lease，
  > `fencing_token` 无生产者（规格 §12.3）；校验随切片 B 的执行权接入落地。

- **本切片不校验 Checkpointer 侧是否真有该 checkpoint**（需 Checkpointer，切片 C）；
- **不得**在 `runtime/checkpoint/` 下引入任何 Checkpointer 依赖
  （`langgraph-checkpoint-postgres` 本切片**不引入**）；
- **不得**新增任何承载 Graph State 的字段；
- Coordinator **不开事务**；
- **实施期加固（2026-12-06）**：登记时**同时校验 `run_id` 属于该 Task 且与其
  同租户** —— 外键只保证「这个 run 存在」，不保证「属于这个 task」；不校验
  的话落库行的租户取自 task、`run_id` 却可能指向别的租户，
  「租户归属钉死在数据本身」只钉了一半；
- **实施期加固（2026-12-06）**：重复登记撞 `(thread_id, checkpoint_id)` 唯一
  约束时，翻译成通道的领域异常（`reason = DUPLICATE_REFERENCE`），
  **不得**让裸 `IntegrityError` 穿出 Ports 边界；**其它**完整性故障
  （外键违规等）原样抛出，不掩盖真实故障。
  —— **本条已被下条取代**（同一日二次加固，项目负责人裁决）。
- **实施期加固（2026-12-06 · 二次 · code-review Spec 轴提出，项目负责人裁决）**：
  登记**幂等** —— 同一 `(thread_id, checkpoint_id)` 重复登记**返回既有行**，
  不抛异常。
  **完整规则以 [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)
  D3 修订为准**（幂等键 = 既有唯一约束不新增列 / 两级保护：先查 + SAVEPOINT
  内插入撞约束读回 / 读回的行必须同 Task 同 Run 否则 `DUPLICATE_REFERENCE` /
  读不回则翻译成 `DUPLICATE_REFERENCE`、裸 `IntegrityError` 不穿出通道 /
  首次写入优先），本页只留实施记录。

**6. 测试要求**

- 集成测试：登记引用后可按 `run_id` 列出、按 `(thread_id, checkpoint_id)` 查到；
- 集成测试：`thread_id` 与 `agent_session.thread_id` **不一致**时**拒绝登记**；
- 集成测试：**租户归属由 `task_id` 反查** —— 登记后断言落库行的 `tenant_id`
  **等于该 Task 的租户**，且 Coordinator 的入参里**没有** `tenant_id`；
- 单元测试：Coordinator 源码**零** Checkpointer 相关 import；
- 单元测试：DTO ↔ Record 转换字段无遗漏（逐字段断言）。

**7. 验收标准**

- [x] `CheckpointCoordinator` 实现 `CheckpointRefPort`。
- [x] 引用登记与查询可用。
- [x] `thread_id` 不一致时拒绝登记。
- [x] `tenant_id` / `session_id` 由 `task_id` 反查得出，**不接受调用方传入**。
- [x] 零 Checkpointer 依赖、零 Graph State 字段。
- [x] **实施期加固**：`run_id` 不属于该 Task（或不同租户）时拒绝登记
  （外键只保证「run 存在」，不保证「run 属于这个 task」）。
- [x] **实施期加固**：重复登记撞唯一约束 → 领域异常（`DUPLICATE_REFERENCE`），
  裸 `IntegrityError` 不穿出 Ports 边界（ADR-0033 D3）。
  —— **已被下一条取代**。
- [x] **实施期加固（二次）**：登记**幂等** —— 重复登记返回**既有行**，
  表里只落一行（ADR-0033 D3 修订）；同一幂等键指向**另一个**执行尝试
  → 领域异常（`DUPLICATE_REFERENCE`）；撞唯一约束却读不回既有行 → 同样
  翻译成领域异常（**裸 `IntegrityError` 不穿出 Ports 边界**）；
  撞**其它**完整性故障（外键违规等）→ 原样重抛。

**8. 实施口径补记（2026-12-06 · 实施期追加）**

票据与规格 §13 都**没有**回答一个实现期必然遇到的问题：
**`CheckpointRefPort` 的签名里没有数据库会话，Coordinator 的会话从哪来？**

* **约束回顾** —— 边界文档 §5.1「跨层上下文**不传递数据库 Session**」；
  Ports 是 Harness ↔ Runtime 的唯一通道，而 Harness 手里没有会话
  （会话属 Worker 进程）。三个 Manager 之所以能「接收外部传入的
  `AsyncSession`」，是因为它们**只被 Worker（Runtime 侧）调用**；
  而 `CheckpointCoordinator` 是**被 Harness 经 Ports 调用**的。
* **取定** —— Coordinator **构造时注入两个「会话作用域」**
  （`write_scope` / `read_scope`），作用域是一个
  `Callable[[], AbstractAsyncContextManager[AsyncSession]]`；
  **组合层**（`apps/assembly.py`）用基础设施层的 `transaction()` /
  `read_session()` 构造这两个作用域并注入。
* **为什么读写两个作用域** —— ADR-0022 D4：读路径**结构上就没有提交能力**
  （`read_session` 绝不隐式提交）。一个作用域会让读路径也跑在写事务里。
* **为什么协调器自己不调 `begin` / `commit`** —— 事务边界由**注入方**决定，
  与三个 Manager「不开事务」的纪律同源；协调器源码里**零**事务控制调用
  （单元测试以 AST 断言守护）。
  —— **例外（2026-12-06 二次加固）**：幂等登记用 `session.begin_nested()`
  开 **SAVEPOINT**，它开的是**保存点**不是事务边界（外层事务仍由注入方
  划定）；单元测试的 AST 断言**只禁** `begin` / `commit` / `rollback`。
* **落点** —— **已进 ADR-0033 D1**（2026-12-06 复审判定：ADR-0031 D1 的三条
  必要条件**齐备** —— 对所有未来的 Ports 实现都成立、无上下文令人意外、
  存在真实权衡，且改动要动所有 Ports 实现与装配层，不属「可逆的实现细节」）：
  [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)。
  本页与切片 A 规格 §13.5 保留**实施记录**。
* **失败契约的落位（复审追加）** —— `CheckpointReferenceError` **不放在**
  `runtime/errors.py`，而放在**通道自己的模块**
  `runtime/ports/checkpoint_port.py`：它会**穿过 Ports 边界**向上传播，
  Harness 要按 `reason` 分支就得 import 得到它 ——
  `runtime/errors.py` 是 Runtime **实现模块**，Harness import 它即违反
  边界文档 §3.3。判别字段 `reason` **枚举化**（`CheckpointReferenceReason`），
  与 `InvalidStateTransitionError` 的 `entity_type` 同一口径。
  见 [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md) D2。

* **登记幂等（复审追加 · 2026-12-06 · code-review Spec 轴提出，项目负责人裁决）**
  —— 「重复登记 → 领域异常」这条裁决被**撤销**，改为**幂等**：同一
  `(thread_id, checkpoint_id)` 重复登记**返回既有行**。理由：「登记引用」会被
  **重放**（同一次执行里，Worker 写入引用后未确认即崩溃、重投同一登记请求），
  幂等化后**重放与首次登记的返回值完全一致**，调用方不需要区分。
  - **落点** —— [ADR-0033](../adr/0033-runtime-ports-session-and-error-contract.md)
    D3 修订（撤销原否决项「登记做成幂等」，并给出完整规则）。
  - **实现手法** —— 与 `RunManager.ensure_run`（规格 §10.2）**同一手法**：
    先查 + SAVEPOINT 内插入 + 撞约束读回。
  - **失败契约收窄** —— `DUPLICATE_REFERENCE` 不再表示「重复登记」，
    只表示「同一幂等键指向了**另一个**执行尝试」或「撞了唯一约束却读不回
    既有行」；**裸 `IntegrityError` 不穿出 Ports 边界**。
  - **覆盖范围的边界** —— 幂等覆盖「**同一次执行**的重复登记」；
    **跨 Run** 复用同一个 checkpoint id（恢复走新 Run 却登记旧 Run 的
    checkpoint）属于**冲突**，仍抛 `DUPLICATE_REFERENCE` —— 该场景是否另开
    语义属**独立裁决**，本票不预设。
  - **跨 Run 复用的处置（2026-12-06 裁决）** —— 按「**调用方 bug**」处理：
    「**不得用旧 Run 的 checkpoint id 在新 Run 登记**」写成 Ports 通道的
    契约条款（`CheckpointRefPort.register_reference` 的文档契约），
    **不改数据模型**；是否「引用与 Run 解绑」等**切片 C 恢复协调**真正
    需要时再裁决（要改 DDL）。

---

### EA-2A0-T09：文档回填（ADR-0032 / `CLAUDE.md` §7.2 / 台账 / ADR-0029 勘误）

**1. 实施目标**

让**三份文档对同一批事实的表述一致**，并让切片 A 的决策有正式留痕。

规格 §14 D17 / D19 裁决：产出 1 份 ADR-0032；重新锚定「可复用原子原语」清单并**勘误**
ADR-0029 与台账里的「17 个」。

**2. 当前代码现状**

- `docs/adr/` 最新编号 `0031`，**0032 号段空闲**。
- `docs/adr/0029-phase-2-slicing-and-key-choices.md` 与 `docs/development/README.md`
  均写「已有 **17 个**数据层原子原语」—— 实测**自有 public async 方法 28 个**
  （另有基类继承的 `find_by_id` / `get_by_id` 各 8 个、模块级 `next_fencing_token` 1 个），
  **17 对不上任何口径**（规格 §2.4）。
- `CLAUDE.md` §7.2 的 ORM 覆盖口径写「ORM 只映射 **13 张**」——
  新增 `session_lock` 后应为 **14 张**。
- `docs/development/README.md` §一的阶段映射表里**没有** Phase 2.0a 行；
  §二的阶段文档清单里也没有。

**3. 修改文件或模块范围**

- 新增：`docs/adr/0032-runtime-orchestration-state-and-concurrency-contract.md`
  （**若实施期发现与本规格有偏差，按 ADR-0031 D2 的「修订块」口径追加勘误，不改写正文**）
- 修改：`docs/adr/README.md`（索引补录 `0032`）
- 修改：`docs/adr/0029-phase-2-slicing-and-key-choices.md`（**追加**修订块，勘误「17 个」）
- 修改：`docs/development/README.md`（台账：阶段映射表加 Phase 2.0a 行；
  阶段文档清单加本规格与票据；**勘误**「17 个」）
- 修改：`CLAUDE.md` §7.2（ORM 覆盖口径 13 → **14 张**）

**4. 前置依赖**

T01 ~ T08 全部。

**5. 具体实施要求**

- ADR-0032 的条款编号**连续**（`D1 ~ Dn` 不缺号），**跨文档引用带限定符**
  （写「规格 D9」而非裸写「D9」）；
- ADR-0032 **不得**含实施期段落标题（ADR-0031 D5 的规则八：
  「实施口径 / 实施期偏差 / 偏差回填 / 实施细化 / 实施记录」）；
- ADR-0029 的勘误以**追溯性修订块**追加（ADR-0031 D2：修订块留在 ADR），
  **不改写**其正文；
- 台账的「17 个」同样**勘误**而非静默改写；
- `CLAUDE.md` §7.2 只改**快照数值**（13 → 14），**不得**在 §7 追加阶段实施记录
  （ADR-0030 D4 规则五）；
- 本阶段**不**修改 `docs/adr/0001` ~ `0031` 的其他既有正文。

**6. 测试要求**

- `pytest tests/unit/test_docs_consistency.py` **全绿** —— 含 ADR 条款编号连续
  与引用可解析（规则七）、ADR 不含实施期段落（规则八）、`CLAUDE.md` §7 不含
  阶段实施记录（规则五）、§7 常青结构仍在（规则六）。

**7. 验收标准**

- [x] ADR-0032 存在，条款编号连续，跨文档引用带限定符。
- [x] `docs/adr/README.md` 索引已补录 `0032`。
- [x] ADR-0029 与台账的「17 个」**已勘误**，且真实清单与规格 §2.4 一致。
- [x] `CLAUDE.md` §7.2 的 ORM 覆盖口径为 **14 张**。
- [x] 台账阶段映射表含 Phase 2.0a 行。
- [x] `tests/unit/test_docs_consistency.py` 全绿。

**8. 实施口径补记（2026-12-06 · 实施期追加）**

* ADR-0032 与 `docs/adr/README.md` 的索引条目在**规格阶段已随 ADR 落地**
  （提交 `23e4611`）—— 本票的 T09 实施内容是**其余各处的回填**：
  台账阶段映射表（Phase 2.0a 行 + 状态「已落地」）、阶段文档清单状态、
  §五 待办表（ORM 覆盖口径行闭环）、`CLAUDE.md` §7.2（13 → **14 张**）
  与 §7.3 阶段索引表（Phase 2.0a 行）、根 README 阶段表。
* 「17 个」的勘误（ADR-0029 修订块 + 台账引注）在**规格阶段**已写入，
  本票只复核其与规格 §2.4 的口径一致（**28 个自有方法** / **29 个原子原语**）。

---

## 五、已确认裁决

规格讨论中出现的**全部 25 项分叉点**已由用户于 2026-12-05 逐条确认，汇总如下。
（无待确认留白 —— 本切片规格未留任何未裁决的分叉。）

实施前另追加 **4 项修正**（编号 26 ~ 29），来自对既有代码与测试基础设施的逐条核对 ——
详见下方「实施前修正」小节。

| # | 议题 | 本拆分取定 | 理由 |
|---|---|---|---|
| 1 | Manager 层位置 | `runtime/<域>/manager.py`，与 `models.py`/`repository.py` 同域并列 | 现有 `runtime/` 是按域分子包；聚合目录会劈开域内聚 |
| 2 | 切片 A 是否改 Schema | **不改**；幂等靠既有 `(task_id, attempt)` 唯一约束 | 41 张表 DDL 已定；Task 级幂等键不在基线 §13.7 正式约束清单 |
| 3 | 状态机收口方式 | 集中收口 + 集中式状态转换服务 | 「先查后写」留下竞态与静默失败 |
| 4 | Task 迁移表 | 规格 §7.2 的表（三个终态无出边） | 终态不可回，纠错走新建 |
| 5 | Run 迁移表 | 规格 §7.3 的表（含 `PENDING → LOST`） | Worker 领了 Task 未转 RUNNING 就失联的窗口需出路 |
| 6 | 状态机代码位置 | 各域 `status_machine.py`（纯逻辑，第四个文件） | 可单测、无 IO、调用方只有一个依赖点 |
| 7 | 非法迁移异常 | `runtime/errors.py::InvalidStateTransitionError` | 状态迁移是 Runtime 语义，不跨层 |
| 8 | Manager 是否开事务 | **不开**，收外部 `AsyncSession` | Outbox 与业务写入须同事务（基线 §14.1） |
| 9 | 锁获取语义 | 靠唯一索引冲突，**不做先查后写** | 先查后写有竞态窗口 |
| 10 | 过期锁处置 | **可抢占**，抢占时换新 `fencing_token` | 不可抢占则崩溃即永久卡死（维护 Worker 在切片 D） |
| 11 | 锁释放语义 | 幂等 + 校验持有者 | 防旧持有者误伤新持有者 |
| 12 | `session_lock.fencing_token` | 用（抢占时分配），与 `worker_lease` 各自独立 | 防旧持有者继续写 |
| 13 | 锁的归属 Manager | `SessionManager` | 锁的唯一键维度是 `session_id`；RunManager 是使用者 |
| 14 | `CheckpointCoordinator` 范围 | 引用维护 + 查询；恢复协调挂账切片 C | 恢复协调需读 Checkpointer 实际状态 |
| 15 | Ports 覆盖范围 | `CheckpointRefPort` + `EventPort`，不增不减 | 边界文档 §3.4 已定第一阶段范围 |
| 16 | `EventPort` 实现体 | **切片 C** | ADR-0029 §D1 把 Event Manager 划归切片 C |
| 17 | Ports 类型边界 | ports 层独立 DTO，不暴露 `*Record`、不用裸 dict | 边界文档 §3.4「不暴露 Runtime 内部数据结构」 |
| 18 | `RuntimeExecutionContext` 落位 | `shared/runtime_execution_context.py`，字段恰为四个 | 是数据类不是 Protocol，且双方都用 |
| 19 | 进程入口 / HTTP 端点 | **都不做**；装配只落 `apps/assembly.py` | Phase 1.0 规格 §13.5 D5 已否决「提前引入半成品」 |
| 20 | `ExecutionContext` 三个恒 `None` ID | **本切片不动**，warning 保留 | 该 warning 是留给「Runtime 开始注入」的信号 |
| 21 | 「重复消息不重复创建 Run」的切片 A 落点 | 下沉为 `ensure_run` 幂等接口 | 切片 A 没有 MQ；下游切片复用同一接口 |
| 22 | 并发断言范式 | 必须两个独立 `AsyncSession` 真并发 | 顺序调用证伪不了竞态 |
| 23 | 是否出 ADR | **1 份 ADR-0032**（状态与并发契约） | 满足 ADR-0031 D1 三条件；实现契约留在规格 D 清单 |
| 24 | 「17 个原子原语」 | 重新锚定真实清单（28 自有方法）+ 两处**勘误** | 事实陈述错误，副本必然漂移（ADR-0031 D2 的推论） |
| 25 | 票据承载方式 | 第二代（只在文档内，**不开 GitHub Issue**） | `docs/development/README.md` §三已定「新阶段沿用第二代方式」 |

### 实施前修正（2026-12-05 · 代码现状核对后追加）

下列 4 项是**实施前逐条核对代码与既有测试基础设施**后发现的**票据自身缺陷**，
经项目负责人确认后回写票面。原裁决**全部保留**，仅修正实施口径。

| # | 议题 | 本拆分取定 | 理由 |
|---|---|---|---|
| 26 | T03 穷举测试的**真相源** | 以**规格 §7.2 / §7.3 的表格抄本**为真相源，与迁移表做**双向相等断言**；**禁止**从迁移表导出期望 | 初稿「期望表由迁移表本身导出」是**同义反复** —— 期望从被测实现导出，测试永远绿，迁移表改错一条边也测不出（违反 `/tdd` 的 tautological 反模式） |
| 27 | T04 两个索引的**校验方式** | 必须以 `Index` 声明（**非** `UniqueConstraint`），并**另写独立比对用例**（catalog `pg_indexes` ↔ ORM `Index` 声明） | 既有 `orm_guard.py` **只比对 `UniqueConstraint`，完全不比对 `Index`** —— 部分唯一索引不在守护覆盖内，守护全绿 ≠ 索引声明正确 |
| 28 | T01 并发夹具的**生命周期** | 基于 `initialized_database`（用例级独立库）+ **用例级** `NullPool` 引擎 + 两个独立 `async_sessionmaker`；对齐既有 `standalone_session_factory` 先例 | 初稿「会话级引擎」与「用例级独立临时库」自相矛盾；会话级 `test_database` 是**全测试共享**的，并发提交会污染其他用例 |
| 29 | T01 / T04 / T06 并发用例的**提交时序** | 必须**显式设计**：成功方先 `commit`，失败方才会真正撞到约束 | PostgreSQL 的**唯一索引冲突是「阻塞等待」而非「立即报错」** —— 后到者等前一个事务提交/回滚才拿到结果；未设计时序的并发用例会**挂死到超时**（表现为「慢」而非「失败」） |

---

## 六、全票通用约束

**范围硬约束**

1. 本切片**不引入任何新依赖** —— `aio-pika`、`langgraph-checkpoint-postgres` 均不引入。
2. 本切片**不新增配置项** —— `EA_*` 清单仍为 **39 项**（`tests/unit/test_future_resource_contracts.py` 的数量断言不得改动）。
3. 本切片**不改数据库 Schema** —— 不新增列、不改约束、不改索引。
4. 本切片**不新增 HTTP 端点**、**不建进程入口**。

**分层硬约束**

5. `runtime/` **零** `import harness`；`harness/` **零** `import runtime.*`（本切片）。
6. `runtime/ports/` 零 `harness` import、零 Runtime 实现模块 import。
7. `shared/` 零越层依赖（架构守卫规则六）。
8. 跨层窄接口只在 `runtime/ports/`；**不得**把 Protocol 堆进 `shared/`。

**代码风格硬约束**

9. 生产代码标识符一律英文；注释中文，跟随所在模块既有风格。
10. **不使用** `fastapi.testclient.TestClient`；ASGI 测试用 `tests/_support/asgi.py`。
11. 异常继承 `EnterpriseAgentError`；`code` 稳定、`category` 归入既有 9 值、
    `message` 面向调用方安全、`details` 只进日志。

**依赖硬约束**

12. Manager **不开事务**；Repository 沿用 ADR-0023 D3 口径。
13. 条件更新的成败**一律**用 `affected_rows` 判定（既有唯一入口）。

**测试纪律**

14. **TDD**：核心逻辑先写红态用例。
15. 并发断言**必须**用两个独立 `AsyncSession`；**禁止**单 session 顺序调用模拟。
16. 状态机迁移表的穷举测试**以规格 §7.2 / §7.3 的表格抄本为真相源**，
    与迁移表做**双向相等断言**；**禁止**从迁移表本身导出期望值
    （同义反复，永远绿 —— 见 T03 裁决修正）。
17. Marker 两轴正交：层标记唯一（`unit` / `integration`），类别标记可叠加（`contract` / `security` / `slow` / `database`）。
18. 失败用例**保留现场**并输出脱敏清理命令。

**并发时序纪律**

19. **PostgreSQL 的唯一索引冲突是「阻塞等待」而非「立即报错」** ——
    后到的 `INSERT` 会等前一个事务**提交 / 回滚**才拿到结果。
    因此一切「两个并发操作只成功一个」的断言**必须显式设计提交时序**：
    **成功方先 `commit`**，失败方才会真正撞到约束并抛错。
    未设计时序的并发用例会**阻塞挂死到超时**，表现为「测试很慢」而非「测试失败」。
    适用：T01 自测、T04 的 `acquire` 竞争与过期锁抢占、T06 的 `ensure_run` 幂等。
20. 并发用例的「可见性」断言（提交后另一方看得见）必须**先 `commit` 再观察**，
    否则读到的是旧快照。
21. 并发夹具**不得**复用会话级 `test_database`（共享库会被并发提交污染）——
    一律基于 `initialized_database` 的用例级独立库。

**报告纪律**

22. 报告里**必须**写明实际执行的测试命令与结果。
23. **未跑的项必须写「未跑」**，不得写成「通过」（CLAUDE.md §6.4）。

**文档纪律**

24. 条款编号按文档隔离：规格的 `D<n>` **只在规格内**有效；本页引用规格条款一律写「规格 D9」，
    引用 ADR 条款一律写「ADR-0032 D4」，**不得裸写** `D<n>`。
25. ADR 内 `D<n>` 必须**连续**。
26. 副本即删除：权威副本在 `docs/development/` 或本规格的，实施记录不写进 ADR。
