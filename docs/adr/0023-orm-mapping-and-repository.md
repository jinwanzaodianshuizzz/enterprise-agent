# ADR-0023：ORM 映射基线、业务层 Repository 与数据库测试守卫

- **状态**：Accepted
- **日期**：2026-12-03
- **来源**：Phase 0.5C-01 规格
  （[phase-0.5c-01-orm-mapping-and-repository.md](../development/phase-0.5c-01-orm-mapping-and-repository.md)）
  D2 / D3 / D6 / D10 / D12 / D13 六项裁决；工单 #17 ~ #26
- **关联**：[ADR-0022](0022-database-access-foundation.md)（数据库访问基础层）、
  [ADR-0015](0015-database-cross-cutting-conventions.md)（数据库横切规范）、
  [ADR-0006](0006-alembic-migration-policy.md)（不引入迁移框架）、
  [ADR-0019](0019-runtime-schema-design.md)（`runtime` Schema 设计）、
  [ADR-0016](0016-iam-schema-design.md)（`iam` Schema 设计）
- **裁决人**：项目负责人

## 问题

Phase 0.5B 交付了数据库**通路**（引擎、会话、事务边界、连接池），但没有**结构**：
没有任何一张业务表被映射，也没有任何一处业务代码能读写 Runtime 的状态表。
Phase 1 要接入 Task / Run / Event（PostgreSQL 是 Runtime 状态事实来源，
`CLAUDE.md` §4 红线 5），这一步必须先落地。

落地时会遇到六个「不写下来就会被后来者重新发明」的问题：

| # | 问题 | 不裁决的后果 |
|---|---|---|
| D2 | ORM 基线与业务模型的**分层落位** | 模型被塞进 `infrastructure/database/`，基础设施层反向依赖业务语义 |
| D3 | 约束**如何命名** | ORM 声明的约束名与 DDL 对不上，一致性守卫永远报差异 |
| D6 | Repository 的**事务与错误契约** | Repository 自己开事务 → Outbox 的同事务原子性失效 |
| D10 | 架构守卫的**适用范围** | 守卫把合规的 ORM 用法（业务包 import `sqlalchemy`）误判成违规 |
| D12 | 测试夹具的**隔离机制** | 用例之间互相污染，测试结果不可信 |
| D13 | ORM ↔ DDL 的**一致性判定口径** | 映射与表结构悄悄漂移，直到生产环境才暴露 |

## 决策

### D2 —— ORM 基线在基础设施层，模型与 Repository 在**拥有该表业务语义的那一层**

- **声明式 `Base`、公共列 Mixin、约束命名辅助** → `infrastructure/database/`。
  这是纯技术能力，不含任何业务语义，各业务层共用。
- **`runtime.*` 表的 ORM 模型 + Repository** → Runtime 层
  （`runtime/<子包>/models.py` + `repository.py`）。Task / Run / Event 的业务语义属 Runtime。
- **`iam.tenant` / `iam.user` 的 ORM 模型 + Repository** → Application 层
  （`application/iam/`）。基线 §3 明确 Application Layer 负责 Authentication 与
  Tenant Context，IAM 的业务语义随之落在 Application 层。
- **`app.agent_config` / `app.config_revision` / `app.config_snapshot`
  的 ORM 模型** → Application 层（`application/config/`）。配置域属
  Application 层（配置中心在 Phase 6 整合，但配置**事实来源**是应用层能力）。
  这三张表**必须**首批映射 —— `runtime.agent_task.config_snapshot_id` 与
  `runtime.agent_run.config_snapshot_id` 外键指向 `app.config_snapshot`，
  不映射则元数据解析必然失败（实测 `NoReferencedTableError`）。
- **`approval.*` / `knowledge.*` 表与其余 `app.*` / `runtime.*` 表** →
  本阶段**不映射**，随对应业务模块落地逐张补
  （延续 ADR-0022 D6「随对应模块接入逐张补」的意图）。

**明确禁止**（防未来漂移）：

- 不得在 `infrastructure/database/` 下建「集中式仓储」——
  那会让基础设施层反向依赖 Runtime / IAM 的领域语义，直接触犯 `CLAUDE.md` §3
  「依赖方向自上而下」。
- 不得因为「暂时没地方放」就把业务模型塞进 `infrastructure/database/`。

> **依据说明**：`CLAUDE.md` §3 与 `enterprise-architecture` 技能均规定
> Infrastructure Layer 只承担「基础设施访问」。ADR-0022 D6 反对的是
> 「一次写 42 张没人用的模型」，**不是**反对映射本身 —— 本 ADR 是对
> D6「随对应模块接入逐张补」的**首次落地**。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| 全部模型集中在 `infrastructure/database/models.py` | 基础设施层反向依赖业务语义，触犯 §3；且与 ADR-0022 D6「不建模型全集」的意图背道而驰 |
| 每个业务层各持一份 `MetaData` / `Base` | 跨 Schema 字符串外键（`"iam.user.id"`）将无处解析，`flush` 抛 `NoReferencedTableError` |
| ORM 模型放到 `shared/` | `shared/` 只放跨层通用的**基础类型**；ORM 模型有明确业务归属，放进 `shared/` 会让归属永久含混 |

### D3 —— 约束必须**显式命名**，不依赖 SQLAlchemy 自动命名约定

DDL 中的约束名有固定形态（实测自 `scripts/sql/V0001__initial_schema.sql`）：

| 类别 | DDL 实际形态 | 样例 |
|---|---|---|
| 主键 | `<表名>_pkey` | `agent_task_pkey` |
| 外键 | `<表名>_<列名>_fkey` | `agent_task_tenant_id_fkey` |
| CHECK | `<表名>_<列名>_check` | `agent_task_status_check` |
| 唯一（单列） | `<表名>_<列名>_key` | `tenant_code_key` |
| 唯一（复合） | `<表名>_<列1>_<列2>_key` | `agent_event_task_id_seq_key` |

**单列唯一与复合唯一无法用同一个 `naming_convention` 模板表达**（复合列数量不定）。

因此裁决：**ORM 侧对所有约束显式给出 `name=`**，不依赖
`MetaData.naming_convention` 自动生成。理由：

1. 名称必须与 DDL **逐字相同**，否则一致性守卫永远报差异；
2. 复合唯一约束的列数不定，模板化不可行；
3. 显式命名让「ORM 声明的约束」在代码里直接可读，评审时不必反推模板。

**表名与 Schema**：ORM 表名只写表名本身（`agent_task`），Schema 通过逐表
`schema=` 指定（`runtime` / `iam` / `app` / `approval` / `knowledge`）。
跨 Schema 外键用**字符串形式**引用（如 `"iam.user.id"`），**不产生跨包 import**。

**全部业务表共享同一份 `MetaData`**（基础设施层 `Base` 持有）。
这是字符串外键成立的前提：**每个外键目标表都必须已登记在同一份 `MetaData` 中**，
否则 `flush` 会抛 `NoReferencedTableError`。首批 13 张表因此构成一个
**闭合的外键引用集合** —— 见「实施口径」第 2 条。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| 用 `MetaData.naming_convention` 模板自动生成约束名 | 单列唯一（`<表名>_<列名>_key`）与复合唯一（`<表名>_<列1>_<列2>_key`）无法用同一模板表达（复合列数不定）；且自动生成的名称与 DDL 逐字一致性无法保证 |
| 约束名不比对，只比对列集合与类型 | 约束名是 DDL 与 ORM 之间的**唯一标识**；不比对则拼错无人察觉，一致性守卫形同虚设 |
| 跨 Schema 外键用**对象引用**（`ForeignKey(Tenant.id)`） | 产生跨包 import —— Runtime 层依赖 Application 层，方向反转，触犯 §3 |

### D6 —— Repository 接收外部传入的会话，自身不开事务、不提交

Repository 方法接收外部传入的 `AsyncSession`，**自身不开事务、不提交**。

理由是红线 13（Outbox Pattern）与「同事务写入」要求：Runtime 写
`agent_task` 状态与写 `outbox_event` 必须在**同一个事务**内。若 Repository
自己开事务，这两笔写就落在两个事务里，Outbox 的原子性保证失效。

由此得到 Repository 的四条硬约定：

1. **不调用 `commit()` / `rollback()`** —— 事务边界由调用方用
   `transaction()` / `read_session()` 划定；
2. **不捕获并吞掉异常** —— 异常向上传播，由 `transaction()` 触发回滚；
3. **不返回 ORM 对象给上层** —— 返回领域值对象 / DTO，或返回明确的可选值
   （`None` 表示不存在）；
4. **不直接持有连接** —— 只用传入的会话。

**方法签名的两种形态**（按是否需要显式区分「不存在」）：

- 返回可选值：`find_by_id(session, entity_id) -> Entity | None`
- 不存在即业务错误：`get_by_id(session, entity_id) -> Entity`
  （不存在时抛 `ResourceNotFoundError`）

**并发写场景**（如抢占 Task）必须走**条件更新**
（`UPDATE ... WHERE status = 'QUEUED'`）并断言**受影响行数** ——
不得「先查后写」再判断，这是 ADR-0015 / 基线 §13.7 的既有要求。

**这四条由 AST 级静态守卫强制**（`tests/unit/test_repository_contract.py`）：
行为测试能证明「某条路径下写入不可见」，却**证明不了**「源码里没有第二处
`commit()`」—— 新写一个方法顺手调了 `session.commit()`，既有行为测试
可能仍然全绿（若那条路径没被覆盖）。静态守卫覆盖**全部方法**，
包括尚未被测到的。守卫与 `tests/unit/test_architecture_imports.py`
（分层 / 驱动直连）是**两类不同的红线**，故独立成文件。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| Repository 内部用 `async with session.begin()` 自开事务 | 「写 Task 状态」与「写 Outbox 事件」会落在**两个事务**里，红线 13 的 Outbox 原子性保证失效 |
| Repository 内部 `commit()`，由调用方管回滚 | 同上；且把事务边界藏进数据访问层，调用方无法判断「这段代码会不会写库」 |
| Repository 返回 ORM 对象，由上层自行转换 | 违反「不返回裸 ORM 对象」；ORM 对象与会话生命周期绑定，跨层传递会把会话状态泄漏到上层 |
| 「先查后写再判断」替代条件更新 | 检查与写入之间存在竞态窗口 —— 两个 Worker 可能同时读到 `QUEUED` 并都判定成功 |

### D10 —— 架构守卫的范围：**驱动直连**与**层级违规**，ORM 基线用法**不误伤**

`enterprise-backend-testing` §9.8 的架构约束包含「业务包不得 import 底层存储 SDK」。

**裁决：SQLAlchemy 的 ORM 基线用法不属于该禁令的「底层存储 SDK」。**
依据：`CLAUDE.md` §2 表格明确把 **ORM = SQLAlchemy Async** 列为已确定技术栈，
ORM 是工程内的一等公民，不是被封装的外部 SDK。

因此：

| 规则 | 判定 |
|---|---|
| 业务包（`runtime/**` / `application/**` / `harness/**`）import `psycopg` / `psycopg2` / `asyncpg` | **禁止** —— 驱动直连绕过 ORM 与事务边界 |
| 业务包 import `sqlalchemy`（`select` / `AsyncSession` / 类型） | **允许** —— ORM 基线的正常用法 |
| `infrastructure/database/` import `psycopg` | **允许** —— 间接经 SQLAlchemy 驱动，无需直连 |
| `infrastructure/**` import 任何业务层模块 | **禁止** —— 基础设施层不得反向依赖业务语义 |

**判定必须基于 `ast` 解析，不是文本扫描**（`enterprise-backend-testing` §9.8
明确禁止文本 grep）：本仓库注释与文档字符串全是中文，经常正当地提到
`psycopg` / `create_all`（例如解释「为什么不用 create_all」），文本扫描会
把这些说明判成违规，守卫就会被绕开或被人为放宽。

**`TYPE_CHECKING` 块中的 import 同样计入** —— 那只是把违规推迟到类型检查期。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| 把 `sqlalchemy` 也列为业务包禁用项 | 与 `CLAUDE.md` §2「ORM = SQLAlchemy Async」直接冲突；ORM 是工程内的一等公民，不是被封装的外部 SDK |
| 用**文本 grep** 判定 import | 本仓库注释与文档字符串全是中文，经常正当地提到 `psycopg` / `create_all` —— 文本扫描会把说明判成违规，守卫随即被人为放宽而失效（`enterprise-backend-testing` §9.8 明确禁止） |
| 引入 lint 插件（如 `import-linter`）实现 | 超出本阶段依赖策略（ADR-0023 D9「零新增依赖」）；标准库 `ast` 已足够表达全部四条规则 |
| `TYPE_CHECKING` 块内的 import 不计入 | 那只是把违规推迟到类型检查期，运行期一样会被执行 |

### D12 —— 数据库测试夹具：**两种隔离机制并存，命名严格区分**

| 夹具 | 隔离机制 | 适用 |
|---|---|---|
| `db_engine` / `db_session` | 会话级共享**已初始化库** + 用例级外层事务回滚 | 纯 CRUD / 状态迁移 / 条件更新 |
| `initialized_database` | 每用例一份独立库（建库 → 跑 `init_db.sql` → 用完销毁） | DDL / 约束行为 / 跨 Schema FK |

**快路径的具体机制**：用例拿到的是**外层事务**上的一个连接，ORM 会话以
`join_transaction_mode="create_savepoint"` 绑定到它 —— 于是
`session.commit()` 只**释放 savepoint**，不提交外层事务；用例结束外层事务回滚
→ 全部写入撤销，用例之间零污染。

> **实现修正（相对规格原案）**：规格设想「会话级共享 `AsyncEngine`」。
> 实施中确认 **引擎必须按用例创建、用例结束即 `dispose`** ——
> SQLAlchemy 的连接池在 psycopg 异步下与创建它的 event loop 绑定，而本工程的
> event loop 作用域是**用例级**（`pyproject.toml` 的
> `asyncio_default_*_loop_scope`）。会话级引擎会把上一用例的连接池带进下一个
> 用例的 loop。因此「共享」的是**已初始化的数据库**（会话级），引擎本身按用例创建。
> **隔离策略本身未改变**，只调整了共享粒度。

**savepoint 组合已验证可用**（规格要求的落地前最小验证）——
SQLAlchemy ≥ 2.0 且 psycopg 3 支持 savepoint，无需退回「显式清理目标表」分支。

**独立库路径沿用既有实现**（Phase 0.2B-08B），不重写。

**两种夹具不得混用**：一个用例只用一个夹具。

**隔离与现场保留（两者共同遵守）**：成功 → 正常清理；失败（含 setup 阶段失败）
→ **保留现场**并输出库名与脱敏清理命令。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| 只保留「每用例一份独立库」一种机制 | 每用例建库 + 跑 `init_db.sql` 的开销大，CRUD 类用例跑批会被拖垮；两种机制的适用面本就不同 |
| 只保留「共享库 + 用例级事务回滚」一种机制 | 涉及 DDL、部分索引、真实约束行为的用例无法在未提交的外层事务里验证；且真实提交语义（`transaction()` 正常退出后可见）**无法**在此路径验证 |
| 会话级共享 `AsyncEngine`（规格原案） | psycopg 异步下连接池与创建它的 event loop 绑定，而本工程 event loop 作用域是用例级 —— 会话级引擎会把上一用例的连接池带进下一个用例的 loop |
| 引入 `testcontainers` / `factory_boy` | 违反 D9「零新增依赖」与 `enterprise-backend-testing` §5.2 的明确不采用 |

### D13 —— ORM ↔ DDL 一致性守卫：**混合比对口径**（名逐字 + 域语义）

新增集成测试，逐表逐列比对 **ORM `MetaData`** 与**真实数据库 catalog**。

**逐字比对**（不归一化）：约束名、列名、列集合、主键列集合、唯一约束的列集合
与名称、CHECK 约束名。D3 显式命名的全部意义就是让名称与 DDL 逐字相同，
名称拼错必须被抓到。

**语义归一化比对**：CHECK 取值域、列类型、外键目标与 `ON DELETE` 行为、
服务端默认值、可空性。

**正向断言（ORM 声明的必须与库里一致）**：表存在且 Schema 归属正确；
列集合完全一致（不多不少、顺序不敏感）；每列类型一致
（`uuid` ↔ `Uuid`/`UUID`、`timestamptz` ↔ `DateTime(timezone=True)`、
`jsonb` ↔ `JSONB`、`text` ↔ `Text`、`varchar(n)` ↔ `String(n)`、
`int` ↔ `Integer`、`bigint` ↔ `BigInteger`、`boolean` ↔ `Boolean`）；
可空性一致；服务端默认值一致（`now()` ↔ `func.now()`；`fencing_token` 与主键
`id` 两侧均为「无默认」）；主键列集合一致；外键的目标表 / 目标列 / 删除行为
（`RESTRICT`）一致；唯一约束的列集合与约束名一致；CHECK 约束的取值域与约束名一致。

**反向断言（只拦一侧）**：ORM 映射了 DDL 中**不存在**的表 / 列 / 约束 → **失败**
（拼错必须暴露）。

**明确不做的反向断言**：「DDL 有而 ORM 未映射」的表 **不失败** ——
分批映射的中间状态是合法的。只在守卫输出中按需列出未映射表清单
（供人工对照，不作为失败条件）。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| 全部按**逐字**比对（含类型、CHECK 取值域） | PG 的类型文本与 SQLAlchemy 的类型表示法体系不同（`uuid` ↔ `Uuid`、`timestamptz` ↔ `DateTime(timezone=True)`、`varchar(n)` ↔ `String(n)`），逐字比对会产生大量**假差异**，守卫会被噪声淹没 |
| 全部按**归一化**比对（含约束名） | 约束名逐字比对正是 D3 显式命名的意义所在 —— 归一化后名字拼错无人察觉 |
| 双向断言（「DDL 有而 ORM 未映射」也失败） | 分批映射的中间状态是合法的（首批只映射 13 / 42 张），双向断言会让守卫在分批推进期间永远红 |
| 只比对列集合与类型，不比约束 | 外键目标、`ON DELETE` 行为、CHECK 取值域是业务语义的一部分，漏比对等于放弃守卫 |

## Phase 0.5C-01 实施口径

以下七项是既有裁决的**实施细化**，**不是新的架构决策**，因此不新增 ADR 编号
（ADR-0014 编号约定）。

### 1. 守卫的**混合比对口径**

一致性守卫采用「**约束名逐字 + 取值域 / 类型语义归一化**」的混合口径
（见 D13）。归一化规则**独立单测** —— 守卫的正确性不能由守卫自己证明：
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
夹具的快路径验证若失败会触发 D12 的退回分支，必须在 Repository 大量落地
**之前**确认。

实施口径：**T03（夹具）→ T04（一致性守卫）→ T05 ~ T07（Repository）**。
Repository 大量落地前，快路径的 savepoint 组合已先行验证通过。

### 5. 拆出 `CreatedAtMixin` —— **工单原文与 DDL 事实冲突的裁决**

工单 #18 第 8 条原文：「DDL 无 `updated_at` 的 6 张表**只混**
`CommonColumnsMixin`」。但 DDL 事实是：**首批 13 张表全部有 `created_at`** ——
只混 `CommonColumnsMixin` 会**缺 `created_at` 列**，与工单自己要求的
「列集合完全一致」（D13）直接冲突。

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

## 影响

- Phase 1 接入 Runtime 状态表时，只需要「在 Repository 之上写业务逻辑」，
  不需要重新设计映射、事务边界或测试隔离。
- 表结构与 ORM 映射的漂移在**测试期**就被抓到，而不是在生产环境。
- 架构红线（驱动直连、层级反向依赖）从「写在文档里」变成**CI 可判定**。
- 依赖清单**零新增**（D9）：全部新增测试能力用标准库（`ast`、SQLAlchemy 自带
  `Inspector`）与既有依赖实现。
- **新增一张表需三处改动**：写 DDL 脚本 + 写 ORM 模型 + 在
  `application/orm_registry.py` 的清单里加一行 —— 漏第三处会在 `flush` 时
  抛 `NoReferencedTableError`（**失败而非静默**，但会中断首次使用）。
- **未落地**（本 ADR 不推进）：`approval.*` / `knowledge.*` 表的映射与其余
  29 张表、Redis / RabbitMQ / Milvus / MinIO 客户端、Agent Worker 进程入口。
- 本 ADR **不修改**正式架构基线文档（`Enterprise Agent V2.0 架构与实现设计文档.md`）。
