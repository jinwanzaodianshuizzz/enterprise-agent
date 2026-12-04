# ADR-0022：数据库访问基础层

- **状态**：Accepted
- **日期**：2026-12-03
- **来源**：Phase 0.5A 现状分析与方案建议（项目负责人 2026-12-03 裁决「决策项都按照推荐来」）；
  关闭 [ADR-0021](0021-fastapi-skeleton-supplementary-decisions.md) D7 的挂账项 Q1 / Q3
- **关联**：[ADR-0015](0015-database-cross-cutting-conventions.md)（数据库横切规范与 ID 策略）、
  [ADR-0020](0020-fastapi-application-skeleton.md)（D12 的 lifespan 测试方案）、
  [Phase 0.5B 阶段文档](../development/phase-0.5b-database-access-foundation.md)
- **裁决人**：项目负责人

## 问题

Phase 0.4B 落地了 FastAPI 应用骨架，但**进程与数据库之间没有任何通路**：
没有驱动、没有引擎、没有会话、没有事务边界，也没有任何一处代码能建立连接。
Phase 1 要接入 Runtime 的 Task / Run / Event 状态表（PostgreSQL 是状态事实来源，
`CLAUDE.md` §4 红线 5），因此这条通路必须先立起来。

同时有三项**不能由实现者默认决定**的挂账项：

| # | 事项 | 裁决时点 |
|---|---|---|
| Q1 | PostgreSQL 驱动：`asyncpg` vs `psycopg[binary]` 3 async | Phase 1 接入 DB 前 |
| Q3 | 目标 PostgreSQL 版本（PG 18 有原生 `uuid7()`，影响 `uuid6` 是否保留） | Phase 1 接入 DB 前 |

除挂账项外，还有四个「不写下来就会被后来者重新发明」的问题：
连接池挂在哪个生命周期上、事务边界由谁裁决、连接串与口令怎么存、
本阶段到底建多少 ORM 模型。

## 决策

### D1 —— 目标 PostgreSQL 版本：16，保留 `uuid6`

- 目标版本 **PostgreSQL 16**（本地基础设施栈与测试实例均为 16，见 `deploy/compose/`）。
- **不**采用 PG 18 的原生 `uuid7()`：PG 18 尚未成为本工程的部署基线，
  为一个尚未落地的版本引入「按数据库版本切换 ID 生成实现」的双路径是纯粹的复杂度。
- 因此 **`uuid6` 依赖保留**，并在 `shared/utils/ids.py` 收敛为唯一入口
  `new_uuid7()` —— 业务代码不得直接 import `uuid6`。

> 这同时关闭 ADR-0021 D7 的 **Q3**。
>
> **与 [ADR-0015](0015-database-cross-cutting-conventions.md) 的关系**：ADR-0015 §一
> 定的是「主键用 UUIDv7、**应用层生成**」；本条 D1 定的是「**用哪个库实现**」
> （目标 PG 16 → 保留 `uuid6` 依赖，收敛为 `new_uuid7()` 唯一入口）。
> 两者结论一致，**不构成矛盾**。

### D2 —— 驱动与方言：`psycopg[binary]` 3 + SQLAlchemy 2.0 异步方言

- 驱动：**`psycopg[binary]>=3.2`**（psycopg 3 原生异步）。
- ORM / 查询层：**`sqlalchemy[asyncio]>=2.0,<2.1`**，方言固定为
  **`postgresql+psycopg`**。
- **方言规范化**：SQLAlchemy 的 `postgresql://` 默认指向 psycopg2（同步、本工程未安装），
  运行期会报「找不到 psycopg2」。因此连接串在**建立引擎时**统一规范化为
  `postgresql+psycopg://` —— 运维在 `EA_DATABASE_URL` 里写标准的
  `postgresql://` 即可，不需要知道方言细节。
- 非 PostgreSQL 方言在**配置阶段**直接拒绝。

> 这同时关闭 ADR-0021 D7 的 **Q1**。

### D3 —— 连接池挂在 lifespan 上，但**不主动建连**

- 数据库连接池以 `ManagedResource` 的形式登记进
  **`infrastructure/resource_sets.py` 的 `build_resources()`**（资源集合的**唯一构建入口**），
  进程退出时随 lifespan 释放（`dispose`）。
- **`start()` 只建立引擎对象，不建立连接** —— SQLAlchemy 的连接池是惰性的，
  真正的 TCP 连接发生在第一次执行语句时。沿用 Phase 0.4A 的结论：
  *基础设施故障不被放大成接入层故障*（`CLAUDE.md` §8「lifespan 不建立任何外部连接」的
  核心原则在 Phase 0.5B 保留，变的只是「登记了连接池对象」）。
- **生产环境缺少 `EA_DATABASE_URL` 时直接拒绝启动** —— 缺配置属于配置错误，
  应当在启动阶段暴露，而不是等第一次查询。
- 未配置连接串时（开发 / 测试）数据库资源保持「未启用」状态，不报错、不建引擎。

> **修订**：2026-12-04 —— **Phase 0.6-01**（Issue #62～#71）**D3 补充**：
> 资源集合的构建入口由 `application/api/lifespan.py` **下沉**到
> `infrastructure/resource_sets.py` —— 集合里装的都是基础设施层的资源，
> 由基础设施层负责创建它们；接入层与组合层只负责**按进程角色挑选**并持有。
> `application/api/lifespan.py` 已删除，应用层只保留 FastAPI 装配职责。
> **决策本身（登记 `ManagedResource`、惰性建连、生产缺配置拒绝启动）不变。**

### D4 —— 事务边界显式：写走 `transaction()`，读走 `read_session()`

- **写路径**：`async with transaction(factory) as session:` —— 正常退出提交，
  异常退出回滚。提交点是显式的，调用方一眼能看出「这段逻辑会不会写库」。
- **读路径**：`async with read_session(factory) as session:` —— **绝不隐式提交**，
  会话关闭时回滚。读路径在结构上就没有提交能力，杜绝「顺手改了个字段被顺手提交」。
- 这两个上下文管理器就是本工程语境下的 Unit of Work：
  一个事务 = 一个工作单元，边界由调用方显式划定。

### D5 —— 连接串形态：单一 `EA_DATABASE_URL`，口令按机密承载

- 单一环境变量 `EA_DATABASE_URL`，**整体**用 `SecretStr` 承载 ——
  日志、异常栈、配置序列化里只会出现掩码，不会出现明文口令
  （`CLAUDE.md` §4 红线 11 / 14）。
- 连接池参数（常驻连接数、溢出上限、取连接等待秒数、连接最长存活秒数、
  建连超时秒数）单独成项，不塞进连接串。
- **不引入** `echo=True` 之类的 SQL 回显开关：SQLAlchemy 的回显会把语句与参数
  写进日志，与红线 14 冲突。

### D6 —— ORM 模型集本阶段**不**建立

- 本阶段只交付：引擎 + 会话工厂 + 事务边界 + 连接池生命周期 + 连接配置。
- **不**建立 42 张表的完整 ORM 模型集：**只映射实际被业务触碰的表**，
  随对应模块（Runtime / IAM / App 配置）的接入逐张补。
- 理由：模型集是「最容易被一次性写大、却最难维护」的东西 ——
  一次写 42 张模型，其中绝大多数没有任何代码使用，却会让每一处字段变更
  都变成跨 42 个文件的批量修改。
- 表结构变更仍然走**版本化 SQL 脚本**（`scripts/sql/V*.sql`），
  **不引入 Alembic、不使用 `create_all`**（ADR-0006）。

### D7 —— 附带裁决

| # | 事项 | 裁决 |
|---|---|---|
| D7-1 | lifespan 测试方案 | 执行 ADR-0020 D12 的既定升级触发条件：lifespan 已承载真实资源释放，从 starlette 内部的 `app.router.lifespan_context(app)` 升格为公开的 **`asgi-lifespan`** 包（测试依赖组引入 `asgi-lifespan>=2.1`） |
| D7-2 | mypy 与 pydantic 的配合 | 启用 **`pydantic.mypy`** 插件（`init_typed=False`）。否则 mypy 无法识别 `str → SecretStr` 的运行期强转，会把 `Settings(database_url="postgresql://...")` 判成类型错误 |
| D7-3 | `psycopg` 的依赖分组 | 升为**生产依赖**（异步引擎运行期需要它）；`integration` 依赖组保留给「仅测试期需要」的基础设施客户端 |

## 影响

- Phase 1 接入 Runtime 状态表时，只需要「在引擎之上加 ORM 映射与仓储」，
  不需要重写连接管理、事务边界或生命周期。
- 数据库故障不会让 API 进程起不来；而**配置**错误（缺连接串、方言写错）会在启动阶段直接暴露。
- 读路径在结构上无法提交 —— 隐式写入这一类缺陷从根上被消除。
- 依赖清单只增加 `sqlalchemy[asyncio]` 与 `psycopg[binary]` 两项生产依赖，
  Redis / RabbitMQ / Milvus / MinIO 客户端仍未引入。
- 本 ADR **不推进 Phase 1**：只交付数据库访问基础层。
