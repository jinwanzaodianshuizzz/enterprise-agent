# Phase 0.5C-01 · ORM 映射基线、Repository 与数据库测试守卫

- **状态**：**已实施**（Phase 0.5C-01，2026-12-03）—— 落地范围见
  [ADR-0023](</docs/adr/0023-orm-mapping-and-repository.md>) 与
  [工单拆分索引](./phase-0.5c-01-tickets.md)；本规格保留原决策文本，
  实施中的偏离与细化记在本规格的「实施细化」小节。
- **关联 ADR**：[ADR-0023](</docs/adr/0023-orm-mapping-and-repository.md>)、[ADR-0022](</docs/adr/0022-database-access-foundation.md>)、[ADR-0015](</docs/adr/0015-database-cross-cutting-conventions.md>)、[ADR-0016](</docs/adr/0016-iam-schema-design.md>)、[ADR-0019](</docs/adr/0019-runtime-schema-design.md>)、[ADR-0006](</docs/adr/0006-alembic-migration-policy.md>)
- **前序阶段**：Phase 0.5B（数据库访问基础层，已完成）
- **后继阶段**：Phase 1（Runtime 状态表接入）

---

## Problem Statement

Phase 0.5B 交付了「进程能连库」的通路：异步引擎、会话工厂、`transaction()` / `read_session()` 双事务边界、连接池生命周期、UUIDv7 生成入口。但**通路尽头是空的** —— 42 张表无任何 ORM 映射，业务代码若要读写 `runtime.agent_task`，只能手写裸 SQL 字符串，既无类型约束也无统一查询入口。

由此产生四个具体缺口：

| # | 缺口 | 具体表现 |
|---|---|---|
| 1 | **无 ORM 映射** | `scripts/sql/V0001__initial_schema.sql` 已落 41 张表（`app.skill_definition` 有意延后），但 `backend/src/enterprise_agent/` 下零映射。Phase 1 接入 Task / Run / Event 时无路可走 |
| 2 | **业务层无数据访问入口** | `transaction()` 需要 `async_sessionmaker` 参数，而这个 factory 目前只有 `DatabaseResource` 持有；Application / Runtime 侧既没有依赖注入入口，也没有 Worker 侧的装配路径 |
| 3 | **Repository 形态未定** | 「业务层内建 Repository」还是「基础设施层集中仓储」尚未裁决，直接影响后续 41 张表的组织方式与跨层依赖方向 |
| 4 | **数据库测试夹具只到 psycopg 同步层** | `tests/integration/database/` 现有夹具全部是裸 `psycopg.connect` + psql 建库，**没有** SQLAlchemy Async 引擎 / 会话级夹具；ORM 用例无法复用，且每用例建库跑 `init_db.sql` 的开销随用例数线性增长 |

同时存在一处**守卫盲区**：`tests/integration/database/test_schema_structure.py` 校验的是「设计文档 ↔ 实际数据库」，**没有**校验「ORM 映射 ↔ 实际数据库」。ORM 映射一旦写错（列名拼错、类型不符、约束遗漏），DDL 正确也会在运行期才暴露。

Phase 0.5C-01 关闭上述四个缺口，并**不**触碰 Phase 1 的业务逻辑。

---

## Solution

在已落地的数据库访问基础层之上，补齐「映射 → 访问入口 → 守卫」三段闭环：

1. **ORM 映射基线** —— 建立声明式基类、公共列 Mixin、跨 Schema 引用约定与**显式约束命名**规则；
2. **首批模型映射** —— 只映射 Phase 1 核心链路真正触碰的 13 张表（Runtime 8 张 + IAM 2 张 + 配置域 3 张），其余 28 张表随对应模块接入逐张补（延续 ADR-0022 D6「只映射实际被业务触碰的表」）；
3. **业务层内建 Repository** —— Repository 落在拥有该表业务语义的那一层，**方法签名接收外部传入的 `AsyncSession`**，事务边界由调用方划定，从而支持「写 Task + 写 Outbox 同事务」（红线 13）；
4. **会话注入入口** —— Application 层（FastAPI 依赖注入）与 Worker 进程（组合层装配）各自获得取得会话工厂的路径；
5. **数据库测试守卫** —— 新增「ORM 映射 ↔ 实际数据库」一致性守卫（集成层 + `database` 类别），并新增 SQLAlchemy Async 引擎级夹具：独立库为主、回滚快路径为辅。

**贯穿全篇的三条不可让步的约束**：

- **不引入新的生产依赖** —— SQLAlchemy Async 与 psycopg 3 已在 ADR-0022 D2 落地，本阶段零新增；
- **不用 `create_all`、不引 Alembic** —— 表结构变更仍只走版本化 SQL 脚本（ADR-0006、CLAUDE.md §6.2）；
- **不改连接池生命周期与事务边界的既有语义** —— 本阶段只复用，不重定义。

---

## User Stories

1. As a Phase 1 开发者, I want Runtime 核心状态表有现成的 ORM 映射, so that 我接 Task / Run / Event 时不必手写裸 SQL
2. As a Phase 1 开发者, I want 映射只覆盖我真正会碰的表, so that 我不用面对 41 张从未使用的模型类
3. As a Phase 1 开发者, I want 新表接入时有一条明确的「加一张映射」的路径, so that 逐张补齐时不需要每次重新设计约定
4. As a Phase 1 开发者, I want 声明式基类统一处理 `created_at` / `updated_at` / `created_by`, so that 我不用在每张表上重复声明公共列
5. As a Phase 1 开发者, I want 跨 Schema 外键在 ORM 里可直接声明, so that `runtime.agent_task` → `iam.user` / `app.config_snapshot` 不需要手工拼 join
6. As a Phase 1 开发者, I want 枚举字段用 Python 侧常量 + 数据库 CHECK 双重表达, so that 值域只有一处事实来源
7. As a Phase 1 开发者, I want Repository 方法接收外部传入的会话, so that 我能把多个 Repository 的写操作放进同一个事务
8. As a Phase 1 开发者, I want Repository 方法不自己开事务, so that 事务边界永远只有一处说了算
9. As a Phase 1 开发者, I want Repository 抛出的异常是业务可识别的, so that 调用方能区分「找不到」与「数据库故障」
10. As a Phase 1 开发者, I want Repository 不用直接返回裸 ORM 对象给上层, so that 领域对象不被 ORM 状态污染
11. As a Phase 1 开发者, I want 会话工厂能从应用装配层拿到, so that API 路由与 Worker 进程都能用同一套获取方式
12. As a 部署负责人, I want 生产环境缺少数据库配置时进程仍然拒绝启动, so that 既有行为不被本阶段破坏
13. As a 部署负责人, I want 数据库连接池的生命周期语义完全不变, so that 本阶段不会引入新的启动期故障放大
14. As a 测试开发者, I want 有 SQLAlchemy Async 引擎级夹具, so that ORM 用例不必每次自己建引擎
15. As a 测试开发者, I want 有一个「每用例独立临时库」的 ORM 夹具, so that 写库用例之间互不影响
16. As a 测试开发者, I want 有一个「会话级共享库 + 用例级事务回滚」的快路径, so that 纯 CRUD 用例不必为每个用例付一次建库成本
17. As a 测试开发者, I want 快路径的用例也保证用例之间零污染, so that 快不是以牺牲隔离为代价
18. As a 测试开发者, I want 两种隔离机制在夹具命名上就能区分, so that 我不会用错夹具导致用例互相串数据
19. As a 测试开发者, I want ORM 用例失败时同样保留现场, so that 排查缺陷时能看到真实的库内容
20. As a 测试开发者, I want 有「ORM 映射 ↔ 实际数据库」的一致性守卫, so that 映射写错在 CI 就暴露而不是运行期
21. As a 测试开发者, I want 守卫逐列比对类型、可空、默认值, so that 「类型写错导致查询行为异常」这类缺陷被拦住
22. As a 测试开发者, I want 守卫比对约束名与约束语义, so that ORM 声明的约束与 DDL 真正落地的一致
23. As a 测试开发者, I want 守卫能反向拦截「ORM 映射了 DDL 中不存在的表」, so that 拼错的表名不会静默通过
24. As a 测试开发者, I want 守卫不因为「DDL 有而 ORM 未映射」而失败, so that 分批映射的中间状态是可接受的
25. As a 架构评审者, I want 有一个自动化检查确认业务层没有直接 import psycopg, so that 「业务模块不直接依赖底层存储 SDK」这条红线可验证
26. As a 架构评审者, I want 架构守卫明确豁免 SQLAlchemy 的 ORM 基线用法, so that 合规的 ORM 映射不会被误判为违规
27. As a 架构评审者, I want ORM 映射与 Repository 落在业务层而不是基础设施层, so that 依赖方向保持自上而下
28. As a 架构评审者, I want 基础设施层不被业务语义污染, so that `infrastructure/database/` 保持纯粹的技术能力
29. As a 后续开发者, I want 本阶段不引入 Alembic 或 `create_all`, so that 表结构变更仍只有一条路径
30. As a 后续开发者, I want 阶段文档写清楚「ORM 模型 ≠ DDL，DDL 仍是事实来源」, so that 我不会误以为改映射等于改表结构

---

## Implementation Decisions

### D1 · 现状盘点：已落地与缺口

**已落地（Phase 0.5B / ADR-0022，本阶段直接复用，不重定义）**：

| 能力 | 位置 |
|---|---|
| 异步引擎 + 方言规范化（`postgresql+psycopg`） | `infrastructure/database/engine.py` |
| 会话工厂（`expire_on_commit=False`） | `infrastructure/database/engine.py` |
| `transaction()` / `read_session()` 事务边界 | `infrastructure/database/session.py` |
| 连接池资源（`start` 不建连 / `stop` 幂等 `dispose`） | `infrastructure/database/resource.py` |
| `EA_DATABASE_URL`（`SecretStr`）+ 5 项池参数 | `infrastructure/config/settings.py` |
| lifespan 登记与逆序释放 | `application/api/lifespan.py` |
| UUIDv7 唯一入口 `new_uuid7()` | `shared/utils/ids.py` |

**本阶段要补的缺口**：ORM 映射基线与首批模型、业务层 Repository、Application / Worker 侧会话获取路径、SQLAlchemy Async 引擎级测试夹具、ORM ↔ DDL 一致性守卫。

### D2 · 分层落位：ORM 基线在基础设施层，模型与 Repository 在业务层

**裁决：Repository 与其 ORM 模型落在「拥有该表业务语义的那一层」**（用户已确认）。依赖方向因此保持自上而下：业务层 → 基础设施层。

| 内容 | 归属 | 理由 |
|---|---|---|
| 声明式 `Base`、公共列 Mixin、约束命名辅助 | `infrastructure/database/` | 纯技术能力，不含任何业务语义；各业务层共用 |
| `runtime.*` 表的 ORM 模型 + Repository | Runtime 层（`runtime/` 下对应子包） | Task / Run / Event 的业务语义属 Runtime |
| `iam.tenant` / `iam.user` 的 ORM 模型 + Repository | Application 层（`application/` 下 IAM 子包） | 基线 §3 明确 Application Layer 负责 Authentication 与 Tenant Context；IAM 业务语义随之落在 Application 层 |
| `app.*` / `approval.*` / `knowledge.*` 表 | **本阶段不映射** | 无对应业务模块，随模块落地逐张补 |

**明确禁止**（防未来漂移）：

- 不得在 `infrastructure/database/` 下建「集中式仓储」——那会让基础设施层反向依赖 Runtime / IAM 的领域语义，直接触犯 CLAUDE.md §3「依赖方向自上而下」。
- 不得因为「暂时没地方放」就把业务模型塞进 `infrastructure/database/`。

> **依据说明**：`CLAUDE.md` §3 与 `enterprise-architecture` 技能均规定 Infrastructure Layer 只承担「基础设施访问」。本裁决与 ADR-0022 D6「不建立集中 ORM 模型集」的意图一致 —— ADR-0022 反对的是「一次写 42 张没人用的模型」，不是反对映射本身。

### D3 · 约束必须显式命名，不依赖 SQLAlchemy 自动命名约定

DDL 中的约束名有固定形态（实测自 `scripts/sql/V0001__initial_schema.sql`）：

| 类别 | DDL 实际形态 | 样例 |
|---|---|---|
| 主键 | `<表名>_pkey` | `agent_task_pkey` |
| 外键 | `<表名>_<列名>_fkey` | `agent_task_tenant_id_fkey` |
| CHECK | `<表名>_<列名>_check` | `agent_task_status_check` |
| 唯一 | `<表名>_<列1>_<列2>_key`（复合） | `agent_event_task_id_seq_key` |

单列唯一为 `<表名>_<列名>_key`（如 `tenant_code_key`），复合唯一为 `<表名>_<列1>_<列2>_key`。**两者无法用同一个 `naming_convention` 模板表达**（复合列数量不定）。

**裁决：ORM 侧对所有约束显式给出 `name=`**，不依赖 `MetaData.naming_convention` 自动生成。理由：

1. 名称必须与 DDL **逐字相同**，否则一致性守卫永远报差异；
2. 复合唯一约束的列数不定，模板化不可行；
3. 显式命名让「ORM 声明的约束」在代码里可读，评审时不必反推模板。

**表名与 Schema**：ORM 表名只写表名本身（`agent_task`），Schema 通过 `metadata.schema` 或逐表 `schema=` 指定（`runtime` / `iam` / `app` / `approval` / `knowledge`）。跨 Schema 外键用字符串形式引用（如 `"iam.user.id"`），**不产生跨包 import**。

### D4 · 公共列与特殊列的处理

- `created_at` / `updated_at`：`timestamptz NOT NULL DEFAULT now()`。ORM 侧 `server_default=func.now()`；`updated_at` 用 `onupdate=func.now()` 生成 `SET updated_at = now()`（**不使用数据库触发器**，延续 ADR-0015 默认项 1）。
- `created_by`：`uuid` 可空，引用 `iam.user(id)`。首张映射表若其 DDL 无此列，则不映射。（DDL 中**共 18 张表**含该列；首批 13 张里占 **5 张**：`iam.user` / `runtime.agent_session` / `app.agent_config` / `app.config_revision` / `app.config_snapshot`。外键约束名按宿主表生成 —— `<宿主表>_created_by_fkey`。）
- `fencing_token`（`runtime.worker_lease` / `runtime.session_lock`）：DDL **无 `DEFAULT`**，序列 `runtime.fencing_token_seq` 由写入方在插入前显式 `nextval` 取值。**ORM 侧不得设 `server_default`**，取值由业务层显式取得 —— 这与 ADR-0015 三一致，也是「全局单调递增、无读-改-写竞争」的前提。
- 主键 `id`：`uuid NOT NULL` 无默认值，**应用层生成 UUIDv7**（ADR-0015 一）。ORM 侧用 Python 侧 `default=new_uuid7`（可调用默认值），**不用 `server_default`**。
- `input` 等 `jsonb` 列：使用 PostgreSQL 专用 `JSONB` 类型，不退化为通用 `JSON`。
- 状态类字段：`text` + `CHECK`。ORM 侧类型与 DDL 对齐 —— DDL 里状态列是 **`text`（无长度限定）**，故 ORM 侧用 `Text`（不是 `String(n)`），否则 D13 的「类型与真实库一致」守卫必然失败。取值域用**模块内的 Python 常量 / `StrEnum`**表达，`CheckConstraint` 与 DDL 的取值清单逐字一致。

### D5 · 首批映射表集（13 张）

延续 ADR-0022 D6「只映射实际被业务触碰的表」，本阶段映射 Phase 1 核心链路真正触碰的表：

| Schema | 表 | 归属层 |
|---|---|---|
| `iam` | `tenant` | Application（IAM） |
| `iam` | `user` | Application（IAM） |
| `runtime` | `agent_session` | Runtime |
| `runtime` | `agent_task` | Runtime |
| `runtime` | `agent_run` | Runtime |
| `runtime` | `agent_event` | Runtime |
| `runtime` | `worker` | Runtime |
| `runtime` | `worker_lease` | Runtime |
| `runtime` | `execution_checkpoint_ref` | Runtime |
| `runtime` | `outbox_event` | Runtime |
| `app` | `agent_config` | Application（配置域） |
| `app` | `config_revision` | Application（配置域） |
| `app` | `config_snapshot` | Application（配置域） |

**追加 3 张 `app.*` 表的原因（实测结论，非偏好）**：`runtime.agent_task.config_snapshot_id`
外键指向 `app.config_snapshot(id)`，`runtime.agent_run.config_revision_id` 外键指向
`app.config_revision(id)`。ORM 用**字符串形式**引用外键（跨模块不产生 import），
但目标表**必须在同一 `MetaData` 中已注册** —— 否则元数据解析必然抛
`NoReferencedTableError`。`app.config_snapshot` / `app.config_revision` 各自又外键指向
`app.agent_config(id)`，故这 3 张**全部必需**：只映射 2 张无法解析元数据。

**归属层说明**：`app.*` 是配置域的表，归属 **Application 层**（与 `application/iam` 同层）
—— 配置由应用层定义与消费（§5.4），Runtime 层只**引用**快照 / 修订，不拥有配置语义。

**明确不映射**：`app.*` 中其余 8 张、`approval.*`、`knowledge.*`、其余 `runtime` 表（`agent_message` / `agent_task_context` / `session_lock` / `tool_execution`）—— 随对应模块接入逐张补。

### D6 · Repository 契约

**裁决：Repository 方法接收外部传入的 `AsyncSession`，自身不开事务、不提交。**

理由是红线 13（Outbox Pattern）与「同事务写入」要求：Runtime 写 `agent_task` 状态与写 `outbox_event` 必须在**同一个事务**内。若 Repository 自己开事务，这两笔写就落在两个事务里，Outbox 的原子性保证失效。

由此得到 Repository 的四条硬约定：

1. **不调用 `commit()` / `rollback()`** —— 事务边界由调用方用 `transaction()` / `read_session()` 划定；
2. **不捕获并吞掉异常** —— 异常向上传播，由 `transaction()` 触发回滚；
3. **不返回 ORM 对象给上层** —— 返回领域值对象 / DTO，或返回明确的可选值（`None` 表示不存在）；
4. **不直接持有连接** —— 只用传入的会话。

**方法签名的两种形态**（按是否需要显式区分「不存在」）：

- 返回可选值：`find_by_id(session, entity_id) -> Entity | None`
- 不存在即业务错误：`get_by_id(session, entity_id) -> Entity`（不存在时抛业务异常）

**并发写场景**（如抢占 Task）必须走**条件更新**（`UPDATE ... WHERE status = 'QUEUED'`）并断言受影响行数 —— 不得「先查后写」再判断，这是 ADR-0015 / 基线 §13.7 的既有要求。

### D7 · 会话获取路径（两个入口，一个语义）

`async_sessionmaker` 由 `DatabaseResource` 持有。本阶段打通两条取得路径，**不新增第三种**：

| 入口 | 路径 | 说明 |
|---|---|---|
| Application（FastAPI） | `application/api/deps.py` 增加依赖：取出 `DatabaseResource` → 暴露 `session_factory`；业务路由在服务层用 `transaction()` / `read_session()` 开启会话 | 依赖注入只负责「取到值」，**不做鉴权判定**（延续 `deps.py` 既有边界） |
| Worker / 组合层 | `apps/` 下各进程入口装配 `DatabaseResource` 并在进程退出时释放；Runtime 模块通过构造注入取得会话工厂 | Worker 是跨层边界上的宿主进程，装配发生在此处（CLAUDE.md §5.9） |

**约束**：`ExecutionContext` / `RuntimeExecutionContext` **不携带**会话或 ORM 对象（CLAUDE.md §5.9）；会话只作为方法参数在调用链上流动，不进任何跨层契约对象。

### D8 · 连接池生命周期与事务管理：复用，不重定义

本阶段**不改动**下列既有语义（ADR-0022 D3 / D4）：

- 连接池登记在 lifespan，`start()` 只建引擎对象、**不建立连接**（惰性），`stop()` 幂等 `dispose`；
- 生产环境缺 `EA_DATABASE_URL` 直接拒绝启动；
- 写路径 `transaction()` 提交 / 回滚，读路径 `read_session()` **绝不提交**、退出即回滚；
- 连接串整体 `SecretStr` 承载，异常与日志中只出现掩码。

本阶段仅**新增**：Repository 遵守事务边界；新增的映射与夹具不得绕过 `transaction()` / `read_session()` 直接持有会话。

### D9 · 依赖调整建议：**零新增**

| 依赖 | 结论 |
|---|---|
| `sqlalchemy[asyncio]` | 已为生产依赖（ADR-0022 D2），本阶段复用 |
| `psycopg[binary]` | 已为生产依赖；**业务层不得直接 import**（见 D10） |
| `asgi-lifespan` | 已在 test 组，本阶段复用 |
| Alembic | **不引入**（ADR-0006） |
| `factory_boy` / `testcontainers` / `pytest-xdist` | **不引入**（`enterprise-backend-testing` §5.2 明确不采用） |

新增测试能力全部用**标准库 + 已有依赖**实现（`ast`、SQLAlchemy 自带 `Inspector`）。

### D10 · 架构守卫的适用范围（避免误伤合规 ORM 用法）

`enterprise-backend-testing` §9.8 的架构约束包含「业务包不得 import 底层存储 SDK（PostgreSQL / Redis / RabbitMQ / Milvus / 对象存储 / 模型 SDK）」。

**裁决：SQLAlchemy 的 ORM 基线用法不属于该禁令的「底层存储 SDK」。** 依据：CLAUDE.md §2 表格明确把 **ORM = SQLAlchemy Async** 列为已确定技术栈，ORM 是工程内的一等公民，不是被封装的外部 SDK。

因此：

- **禁止**：业务包 import `psycopg`（或 `psycopg2` / `asyncpg`）—— 驱动直连绕过 ORM 与事务边界；
- **允许**：业务包 import `sqlalchemy`（`select` / `AsyncSession` / 类型）—— 这是 ORM 基线的正常用法；
- **允许**：`infrastructure/database/` import `psycopg`（间接经 SQLAlchemy 驱动，无需直连）；
- **禁止**：`infrastructure/database/` import 任何业务层模块 —— 基础设施层不得反向依赖业务语义。

这四条应写入架构守卫的**显式白名单与违规清单**，用 `ast` 解析判定（`enterprise-backend-testing` §9.8 明确禁止文本 grep）。

### D11 · 推荐目录结构（模块级）

```text
backend/src/enterprise_agent/
├── infrastructure/database/
│   ├── engine.py            # 已落地，不改
│   ├── session.py           # 已落地，不改
│   ├── resource.py          # 已落地，不改
│   └── orm.py               # 新增：声明式 Base、公共列 Mixin、约束命名辅助
├── runtime/
│   ├── task/                # 新增：agent_task 模型 + Repository
│   ├── run/                 # 新增：agent_run 模型 + Repository
│   ├── event/               # 新增：agent_event 模型 + Repository
│   ├── worker/              # 新增：worker / worker_lease 模型 + Repository
│   ├── checkpoint/          # 新增：execution_checkpoint_ref 模型 + Repository
│   ├── outbox/              # 新增：outbox_event 模型 + Repository
│   └── session/             # 新增：agent_session 模型 + Repository
└── application/
    └── iam/                 # 新增：iam.tenant / iam.user 模型 + Repository
```

测试侧：

```text
backend/tests/
├── integration/database/
│   ├── conftest.py          # 扩展：SQLAlchemy Async 引擎 / 会话夹具
│   └── test_orm_consistency.py   # 新增：ORM ↔ 实际库 一致性守卫
└── unit/
    └── test_architecture_imports.py  # 新增/扩展：驱动直连与层级违规的 ast 判定
```

> 命名遵循各层既有风格（`runtime/` 下按业务聚合分子包，与基线 §18 的 `session/ task/ run/ worker/ checkpoint/ event/` 划分对齐）。

### D12 · 数据库测试夹具设计

**两种隔离机制并存，命名上严格区分**（用户已确认）：

#### 快路径 —— `db_engine` / `db_session`（会话级共享库 + 用例级事务回滚）

- 会话级共享一个已初始化的临时库（现有 `test_database` 夹具）；
- 用例级取得一个连接，在其上开启**外层事务**；
- ORM 会话绑定该连接，并采用 **savepoint 模式**（`join_transaction_mode="create_savepoint"`），使 `session.commit()` 只释放 savepoint 而**不提交外层事务**；
- 用例结束，外层事务回滚 → 数据全部撤销，用例之间零污染；
- **适用**：纯 CRUD / 状态迁移 / 条件更新等**不涉及 DDL、不依赖跨用例可见性**的用例。

**实施约束**：savepoint 模式要求 SQLAlchemy ≥ 2.0 且驱动支持 savepoint。落地时**必须先跑一条最小验证用例**确认该组合在 `psycopg` 异步下可用；若不可用，退回「会话级共享库 + 每用例显式清理目标表」并在文档记录 —— **不得**因此改动已定的隔离策略。

> **结论（已验证）**：savepoint 组合在 psycopg 3 异步下**可用**，
> **未触发**退回分支。落地时另发现一处必须修正的细节 ——
> **引擎必须按用例创建、用例结束即 `dispose`**，不能会话级共享：
> SQLAlchemy 连接池在 psycopg 异步下与创建它的 event loop 绑定，
> 而本工程 event loop 作用域是**用例级**。共享的是**已初始化的数据库**，
> 隔离策略本身未变。详见
> [ADR-0023](</docs/adr/0023-orm-mapping-and-repository.md>) D12。

#### 独立库路径 —— `initialized_database`（现有，每用例一份）

- 沿用现有实现：建库 → 跑 `init_db.sql` → 用完销毁；
- **适用**：涉及 DDL、约束行为、部分索引、跨 Schema FK、或需要「真实初始结构」的用例。

#### 隔离与现场保留（两者共同遵守）

- 成功 → 正常清理；失败（含 setup 阶段失败）→ **保留现场**并输出库名与脱敏清理命令（`enterprise-backend-testing` §6.1 / §11.2）；
- 快路径的回滚是**结构性的**（外层事务回滚），不存在残留；独立库路径失败时保留库；
- 两种夹具**不得混用**：一个用例只用一个夹具。

### D13 · ORM ↔ DDL 一致性守卫

新增集成测试，逐表逐列比对 **ORM `MetaData`** 与 **真实数据库 catalog**：

**正向断言（ORM 声明的必须与库里一致）**：

- 表存在，且 Schema 归属正确；
- 列集合**完全一致**（不多不少、顺序不敏感）；
- 每列的**类型**一致（`uuid` ↔ `Uuid`/`UUID`、`timestamptz` ↔ `DateTime(timezone=True)`、`jsonb` ↔ `JSONB`、`text` ↔ `Text`、`varchar(n)` ↔ `String(n)`、`int` ↔ `Integer`、`bigint` ↔ `BigInteger`、`boolean` ↔ `Boolean`）；
- 每列的**可空性**一致；
- 每列的**服务端默认值**一致（`now()` ↔ `func.now()`；`fencing_token` 与主键 `id` 两侧均为「无默认」）；
- **主键**列集合一致；
- **外键**的目标表 / 目标列 / 删除行为（`RESTRICT`）一致；
- **唯一约束**的列集合与**约束名**一致；
- **CHECK 约束**的取值域与**约束名**一致。

**反向断言（只拦一侧）**：

- ORM 映射了 DDL 中**不存在**的表 / 列 / 约束 → **失败**（拼错必须暴露）。

**明确不做的反向断言**：

- 「DDL 有而 ORM 未映射」的表 **不失败** —— 分批映射的中间状态是合法的。只在守卫输出中按需列出未映射表清单（供人工对照，不作为失败条件）。

### D14 · 文档同步

- 本规格落定后新增 ADR（编号接续现有序列），记录 D2 / D3 / D6 / D10 / D12 / D13 六项裁决；
- `CLAUDE.md` 的「Phase 0.5B 已落地」段落追加 Phase 0.5C-01 的落地说明；
- `docs/database/database-design.md` 追加一节说明「ORM 模型 ≠ DDL，DDL 仍是事实来源」，避免后续开发者误以为改映射等于改表结构。

---


## 实施细化（Phase 0.5C-01）

以下七项是既有裁决的**实施细化**，**不是新的架构决策**，因此不新增 ADR 编号
（ADR-0014 编号约定）。它们此前记在 ADR-0023 的「实施口径」小节，
按 ADR-0031 D1 的判据归本规格 —— **本节是这七项的唯一权威位置**。

（ADR-0014 编号约定）。

### 1. 守卫的**混合比对口径**

一致性守卫采用「**约束名逐字 + 取值域 / 类型语义归一化**」的混合口径
（见 D6）。归一化规则**独立单测** —— 守卫的正确性不能由守卫自己证明：
归一化函数若是错的，守卫会「一致地报错」。因此归一化函数是**纯函数**，
由 `tests/unit/test_orm_guard.py` 单独覆盖。

### 2. 模型装配入口采用**显式导入清单**

基础设施层只提供 `Base` / `MetaData`，**不负责**发现业务模型模块 ——
基础设施层不能知道业务模块的存在。

因此新增 `application/orm_registry.py` 作为**装配入口**，以
**显式 import 清单**登记首批 13 张表：

- **不采用** `importlib` 扫描式自动发现：自动发现让「哪些表被映射了」变成
  运行时事实，评审时看不到、误删一个 import 就静默少登记一张表。
- 显式清单让「映射了哪些表」**可评审、可 diff**。
- 放在 **Application 层**（而非基础设施层）：Application 层是业务表的
  **全集持有者**，向下依赖 Runtime 是合法方向；反之不成立。

**代价**（如实记录）：首批 13 张表构成**闭合的外键引用集合**，因此这份清单
必须**整组登记** —— 只导入要用的那一个模型模块**不够**，因为跨 Schema 字符串
外键的目标表必须已登记在同一份 `MetaData` 中，否则 `flush` 抛
`NoReferencedTableError`。后续每新增一张表都要往清单里加一行。

### 3. Worker 侧只提供**组合层装配辅助**，不新建进程入口

`apps/assembly.py` 提供 `DatabaseSessionProvider`：把
「装配 `DatabaseResource` → 取得会话工厂 → 进程退出时释放」抽成**可复用单元**，
供未来各 Worker 进程入口直接调用。

- **为什么在组合层**：Worker 是**跨层边界上的宿主进程**（`CLAUDE.md` §5.9），
  装配**发生在组合层**，Runtime 与 Harness 都不感知「连接池从哪来」。
- **本阶段不提供调用它的进程入口** —— `apps/agent_worker/` 等入口属 Phase 1
  「Agent Worker 是宿主进程」的落地范围。此处只提供可复用的装配能力。
- **会话只作为方法参数在调用链上流动**：会话工厂经**构造注入**交给 Runtime 侧，
  不进入 `ExecutionContext` / `RuntimeExecutionContext` 等跨层契约对象。

### 4. **夹具先于 Repository** 的落地顺序

规格给出的顺序理由（原文）：守卫依赖模型与夹具；Repository 依赖模型；
夹具的快路径验证若失败会触发 D5 的退回分支，必须在 Repository 大量落地
**之前**确认。

实施口径：**T03（夹具）→ T04（一致性守卫）→ T05 ~ T07（Repository）**。
Repository 大量落地前，快路径的 savepoint 组合已先行验证通过。

### 5. 拆出 `CreatedAtMixin` —— **工单原文与 DDL 事实冲突的裁决**

工单 #18 第 8 条原文：「DDL 无 `updated_at` 的 6 张表**只混**
`CommonColumnsMixin`」。但 DDL 事实是：**首批 13 张表全部有 `created_at`** ——
只混 `CommonColumnsMixin` 会**缺 `created_at` 列**，与工单自己要求的
「列集合完全一致」（D6）直接冲突。

**裁决**：把 `created_at` 从 `CommonColumnsMixin` 里**拆出来**，
单独成为 `CreatedAtMixin`；`TimestampedMixin` 继承它并追加 `updated_at`。
那 6 张没有 `updated_at` 的表（事件、租约、Checkpoint 引用、Outbox 事件、
配置修订、配置快照）改为混 `CommonColumnsMixin + CreatedAtMixin`。

**理由**：「有创建时间」是全部业务表的共性，「有更新时间」才是可选项 ——
按 DDL 事实分成两个 Mixin，而不是按工单原文硬套一个。

### 6. **租户作用域是查询条件，不是可选参数**

面向**用户 / Task** 这类带 `tenant_id` 的业务对象的写入口
（`UserRepository.update_status` / `record_login`、
`TaskRepository.claim_queued` / `update_status`）**强制带 `tenant_id`**，
并把它写进 `UPDATE ... WHERE` 条件。

**理由**：CLAUDE.md §6.2「租户业务数据带 `tenant_id`」要求租户隔离
**在数据层强制执行**，而不是依赖调用方自觉 —— 少传一个参数就跨租户写，
正是这类守卫要挡住的事。

**例外**：按**全局唯一 id** 更新的平台内部对象（Run、Outbox 事件、
Worker 租约、Checkpoint 引用）**不强制** `tenant_id` ——
它们的 id 本身全局唯一，租户作用域由上游 Session / Task 链路保证；
强行加参数只会制造无意义的调用负担。

### 7. Repository 基类与几处**边界口径**

| 项 | 裁决 | 理由 |
|---|---|---|
| **通用 `Repository[M, D]` 基类**落位 `infrastructure/database/repository.py` | **采纳** | 它只提供「按主键取一条 / 不存在抛 `ResourceNotFoundError` / 受影响行数」这类**不含业务语义**的技术骨架；具体表的转换函数与查询条件由业务仓储自带 | 
| **`fencing_token` 取号（`next_fencing_token`）放在 Worker 仓储** | **采纳** | DDL 事实：`fencing_token` **无 `server_default`**，只能显式取号；序列取号是**数据访问**，放业务层会让业务层直接写 SQL，反而破坏分层 |
| **`renew` / `release` / `heartbeat` 只做条件更新** | **采纳** | 本阶段只提供**数据访问**：带 `fencing_token` 校验的 `UPDATE` + 受影响行数判定。**租约是否过期、失联如何判定**属 Lease / Heartbeat 业务逻辑，留给 Phase 2 的 Runtime 实现 |
| **`EventRepository.next_seq` 是读-改-写** | **保留并标注** | 事件序号语义是「同一 Task 的事件由单一写入方顺序追加」；并发场景由 `(task_id, seq)` 唯一约束**兜底失败**，而不是靠读-改-写保证 —— 方法 docstring 已写明该前提 |
| **两层各有 `ResourceNotFoundError`** | **保留** | `shared/` 的那份**不带协议概念**（跨层业务异常，Repository 的 `get_by_id` 抛出）；`application/api/` 的那份**带 HTTP 状态码**（错误信封用）。两者 docstring 互相标注，**不得混用** |
| **`standalone_session_factory` 第三个测试夹具** | **保留** | 快路径（共享库 + savepoint）、独立库路径之外，另需一个**能跨事务边界**的会话工厂（测 Outbox 原子性：先独立提交前置数据，再在单独事务里观察回滚）。命名按「独立于快慢路径的独立会话」取 |

## Testing Decisions

### 测什么：只测外部可观察行为

好的测试断言「外部行为」：连接是否建立、事务是否提交/回滚、数据是否可见、约束是否生效、映射是否与真实库一致。**不测实现细节** —— 不断言 SQLAlchemy 内部调用序列，不断言私有方法被调用过。

### 各模块的测试归属

| 模块 | 层 | 类别标记 | 测什么 |
|---|---|---|---|
| ORM 映射基线 | `unit` | — | 公共列默认值与 `onupdate` 配置、UUIDv7 默认值生成、约束名拼写、枚举取值域与 DDL 一致（**静态断言**） |
| ORM 模型（首批 13 张） | `integration` | `database` | 表名 / Schema / 列 / 类型 / 可空 / 默认 / 约束 与真实库逐项一致（D13） |
| Repository | `integration` | `database` | 读写正确、条件更新的受影响行数、找不到时的行为、不自行提交（外层事务回滚后数据不可见） |
| 事务边界协作 | `integration` | `database` | Repository 写入在 `transaction()` 正常退出后可见；在 `read_session()` 中不可见 |
| Outbox 同事务 | `integration` | `database` | 写 Task 状态与写 Outbox 事件在同一事务内 —— 后者失败时前者一并回滚 |
| 会话获取路径 | `integration` | — | API 依赖与 Worker 装配均能取得可用会话工厂；未配置连接串时的既有行为不变 |
| 夹具自身 | `integration` | `database` | 快路径回滚后用例间零污染；独立库路径失败保留现场 |
| 架构守卫 | `unit` | — | 业务包 import `psycopg` 失败；`infrastructure` import 业务层失败；合规 `sqlalchemy` 用法不误伤 |

### Mock 纪律

**不 mock**（`enterprise-backend-testing` §4.2 黑名单）：

- **PostgreSQL 的事务与约束行为** —— 唯一约束、条件更新、FK `RESTRICT`、CHECK 取值域本身就是被测对象；
- **不得用 SQLite 替代 PostgreSQL** —— 事务语义、部分索引、`SKIP LOCKED` 行为不同，测了等于没测。

**可以 mock**：无。本阶段所有数据库相关断言都在真实 PostgreSQL 上做。

**替身层次**：ORM 映射的一致性用「真实库 + SQLAlchemy `Inspector` 反射」比对，**不** mock 掉 catalog 读取。

### 先例（Prior Art）

| 已有资产 | 复用途径 |
|---|---|
| `tests/integration/database/test_schema_structure.py` | 「逐表逐列核对」的方法论直接复用（该文件已实现「设计文档 ↔ 实际库」比对，守卫是同构扩展） |
| `tests/integration/database/catalog.py` | 反射 / 查询工具可直接扩展为承载 ORM 比对 |
| `tests/integration/database/safety.py` | 护栏判定逻辑（纯函数，有单测）继续复用 |
| `tests/integration/database/conftest.py` 的 `initialized_database` / `test_database` | 独立库路径直接复用，不重写 |
| `tests/unit/test_database_engine.py` | 连接串规范化 / 池参数 / 资源生命周期的单测先例 |

### 与 Phase 0.5B 的最小充分测试集

本阶段改动落在 **数据库层 + 业务层模型**。按 `enterprise-backend-testing` §10 映射表：

- 必跑：`pytest -m unit`（含新增架构守卫与 ORM 静态断言）；
- 必跑：`pytest -m integration -m database`（新守卫 + Repository + 夹具自测）；
- 必跑：`pytest tests/integration/api`（会话获取路径接入依赖注入后，API 契约不受影响）；
- **不跑**：全量 e2e / load（本阶段无对应资产）；不跑与本次改动无关的检索、工具、审批域用例。

---

## Out of Scope

以下内容**本阶段明确不做**：

**范围外（业务）**：

- Redis 客户端与缓存业务；
- RabbitMQ、Milvus、MinIO、Langfuse 客户端；
- Session Manager / Task Manager / Run Manager 的**业务实现**（本阶段只提供它们将要使用的模型与 Repository）；
- Agent Runtime 的状态机、Lease / Heartbeat / Fencing Token 的**业务逻辑**（本阶段只映射 `worker_lease` 表，不实现租约逻辑）；
- LangGraph Executor、Checkpoint Coordinator 的实现（本阶段只映射 `execution_checkpoint_ref` 表）；
- Tool Registry / Tool Executor、RAG、审批业务逻辑；
- `app.*` / `approval.*` / `knowledge.*` 表的 ORM 映射；
- Phase 1 的任何业务 CRUD 场景；
- `runtime.agent_message` / `agent_task_context` / `session_lock` / `tool_execution` 的映射。

**范围外（技术）**：

- Alembic 或任何迁移框架的引入；
- `create_all` / `drop_all` 的任何使用；
- 表结构变更、DDL 脚本新增、索引调整；
- 分布式事务、两阶段提交；
- 连接池语义调整、池参数默认值调整、`echo=True` 之类的 SQL 回显开关；
- `request_id` 贯穿日志的链路设计；
- 就绪探针纳入数据库连通性探测（属 Phase 1）；
- 覆盖率阈值设定（当前无真实基线，只报告不设阈值）。

---

## Further Notes

### 实施顺序

> 下面是**实施步骤**（8 步）。对应的 **10 张票**（内部编号 `EA-05C01-T01`~`T10` ↔
> GitHub Issue #17~#26）及其依赖边，见
> [`phase-0.5c-01-tickets.md`](./phase-0.5c-01-tickets.md) —— 票面内容以 GitHub Issue 为准。

1. **ORM 映射基线** —— 声明式 `Base`、`MetaData`（含 Schema）、公共列 Mixin、UUIDv7 默认值辅助、显式约束命名约定说明；
2. **首批模型映射（13 张）** —— 按 D5 清单逐张落地，每张附静态断言单测；
3. **业务层 Repository** —— 按 D6 契约实现，条件更新场景以「受影响行数」为准；
4. **会话获取路径** —— `application/api/deps.py` 依赖 + `apps/` 侧 Worker 装配；
5. **测试夹具扩展** —— 快路径 `db_engine` / `db_session`（先跑最小验证用例确认 savepoint 组合可用）+ 独立库路径复用；
6. **一致性守卫** —— D13 的正向 + 单向反向断言；
7. **架构守卫扩展** —— D10 的四条规则接入 `ast` 判定；
8. **文档同步** —— 新增 ADR、`CLAUDE.md` 段落、`docs/database/database-design.md` 附录。

> 顺序不可颠倒的原因：守卫（第 6 步）依赖模型（第 2 步）与夹具（第 5 步）；Repository（第 3 步）依赖模型；夹具的快路径验证（第 5 步）若失败会触发 D12 的退回分支，必须在 Repository 大量落地**之前**确认，避免返工。

### 验收标准

- [ ] 首批 13 张表全部有 ORM 映射，且**无**其他表被映射；
- [ ] 一致性守卫通过：列集合、类型、可空、默认值、主键、外键（含 `RESTRICT`）、唯一约束（含复合与名称）、CHECK 取值域 —— 与真实库**逐项**一致；
- [ ] 反向断言生效：ORM 映射一张 DDL 中不存在的表时守卫**失败**；
- [ ] 「DDL 有而 ORM 未映射」**不**导致守卫失败；
- [ ] Repository 全部方法**不调用** `commit()` / `rollback()`，且在 `read_session()` 中的写入不可见；
- [ ] 「写 Task 状态 + 写 Outbox 事件」在**同一事务**内成立：Outbox 写失败时 Task 状态一并回滚；
- [ ] 条件更新场景以受影响行数判定，不出现「先查后写再判断」；
- [ ] 快路径夹具：两个连续用例互不可见对方写入的数据；
- [ ] 独立库路径：失败用例的库被**保留**，会话结束输出脱敏清理命令；
- [ ] 架构守卫：业务包 import `psycopg` 失败、`infrastructure` import 业务层失败、合规 `sqlalchemy` 用法**不**误伤；
- [ ] 零新增生产依赖；`uv.lock` 未因本阶段变更；
- [ ] `uv run ruff check .` 与 `uv run mypy` 无告警；
- [ ] `pytest -m unit` 全绿；`pytest -m integration -m database` 全绿；`pytest tests/integration/api` 全绿；
- [ ] 未跑的部分（e2e / load / 检索 / 工具 / 审批域用例）在报告中如实标注为「未跑」。

### 冲突与遗留声明

- 本规格**不推翻**任何既有 ADR。ADR-0022 的 D2（SQLAlchemy Async 方言）、D3（惰性连接池）、D4（双事务边界）、D6（不建 42 张模型全集）全部保留；本规格是对 D6「随对应模块接入逐张补」的**首次落地**。
- 任务书原始措辞「不要假设项目必须采用 SQLAlchemy」与 ADR-0022 D2 及 `CLAUDE.md` §2 技术栈表冲突 —— 以已确认裁决为准，**仍采用 SQLAlchemy Async**（psycopg 3 作为其异步驱动，ADR-0022 D2）。
- 本规格**不修改**正式架构基线文档；如需回写，由 ADR 落地动作单独立项。
- 遗留待确认（不阻塞本阶段）：`app.*` 表的映射归属（配置域由 Harness 还是 Runtime 消费尚未裁决）、`runtime.agent_message` 等表的映射时机、IAM 与 Runtime 之外的新业务域映射归属。

### 实施结论（Phase 0.5C-01 落地后回填）

- **D12 快路径验证结论**：savepoint 组合在 psycopg 3 异步下**可用**，
  未触发「每用例显式清理目标表」的退回分支；但引擎须**按用例创建**、
  用例结束即 `dispose`（连接池与 event loop 绑定，event loop 作用域为用例级）。
  详见 ADR-0023 D5 与「实施细化」第 4 条。
- **规格与实施的三处偏离**（均已记入本规格「实施细化」，不改变裁决本身）：
  1. **守卫混合比对口径** —— 约束名逐字 + 取值域 / 类型语义归一化；
  2. **模型装配入口采用显式导入清单**（`application/orm_registry.py`），
     不采用 `importlib` 自动发现；
  3. **Worker 侧只提供组合层装配辅助**（`apps/assembly.py`），
     本阶段不新建进程入口。
- **另一处规格内部冲突的裁决**（见工单索引「裁决留痕」）：工单 #18 第 8 条
  「DDL 无 `updated_at` 的 6 张表**只混** `CommonColumnsMixin`」与 DDL 事实
  （13 张表**全部**有 `created_at`）及 D13「列集合完全一致」冲突 ——
  拆出 `CreatedAtMixin`（仅 `created_at`），`TimestampedMixin` 继承并追加
  `updated_at`。**已收录进本规格「实施细化」第 5 条。**
- **租户作用域口径**（「实施细化」第 6 条）：面向用户 / Task 的
  写入口**强制带 `tenant_id`** 并写进 `UPDATE ... WHERE` 条件；
  按全局唯一 id 更新的平台内部对象（Run / Outbox / 租约 / Checkpoint 引用）
  不强制。
- **Repository 边界口径**（「实施细化」第 7 条）：通用 `Repository[M, D]`
  基类落位基础设施层；`fencing_token` 取号在 Worker 仓储；
  `renew` / `release` / `heartbeat` **只做条件更新**（Lease 判定属 Phase 2）；
  `EventRepository.next_seq` 是读-改-写（靠 `(task_id, seq)` 唯一约束兜底）；
  两层各有 `ResourceNotFoundError`（`shared/` 无协议概念 / `application/api/` 带状态码）。
- **仍属遗留待确认**：`app.*` 表的映射归属、其余 28 张已落库表的映射时机
  （另有 `app.skill_definition` 延后至 Phase 4，既未落库也未映射）。
