# Phase 0.5B — 数据库访问基础层

- **状态**：已完成（2026-12-03）
- **关联 ADR**：[ADR-0022](</docs/adr/0022-database-access-foundation.md>)
  （同时关闭 [ADR-0021](</docs/adr/0021-fastapi-skeleton-supplementary-decisions.md>) D7 的挂账项 Q1 / Q3）
- **前序阶段**：Phase 0.4B（FastAPI 应用骨架实施）
- **后继阶段**：Phase 0.5C（异步数据库测试夹具 / ORM 元数据守卫 / request_id 贯穿日志）、Phase 1

## Problem Statement

Phase 0.4B 之后，进程与数据库之间**没有任何通路**：没有驱动、没有引擎、没有会话，
没有事务边界，也没有任何一处代码能建立连接。Phase 1 要接入 Runtime 的
Task / Run / Event 状态表（PostgreSQL 是状态事实来源，`CLAUDE.md` §4 红线 5），
这条通路必须先立起来。

同时挂账着两项不能由实现者默认决定的选型（ADR-0021 D7）：

| # | 事项 | 裁决时点 |
|---|---|---|
| Q1 | PostgreSQL 驱动：`asyncpg` vs `psycopg[binary]` 3 async | Phase 1 接入 DB 前 |
| Q3 | 目标 PostgreSQL 版本（PG 18 有原生 `uuid7()`，影响 `uuid6` 是否保留） | Phase 1 接入 DB 前 |

Phase 0.5A 的现状分析还给出一条更实际的判断：**当前缺的不是 ORM 模型，而是通路本身**。
Phase 1 真正触碰的表只是 `iam.tenant` / `iam.user` / `runtime.*` 等少数几张，
一次性铺 42 张表的 ORM 模型集是最容易被写大、却最难维护的东西。

## Solution

在**不触碰 Runtime / Harness、不新增数据库表、不改 DDL**的前提下，建立数据库访问基础层：

1. **依赖**：`sqlalchemy[asyncio]>=2.0,<2.1` 与 `psycopg[binary]>=3.2` 升为生产依赖；
   `asgi-lifespan>=2.1` 进测试依赖组（执行 ADR-0020 D12 的既定升级触发条件）。
2. **`infrastructure/database/`**：异步引擎、会话工厂、显式事务边界、连接池资源。
3. **连接池生命周期**：登记进 `application/api/lifespan.py` 已有的 `ManagedResource` 协议，
   进程退出时释放；**启动期不主动建连**（惰性连接池）。
4. **配置**：`Settings` 新增 `EA_DATABASE_URL`（`SecretStr` 承载）+ 连接池参数；
   `.env.example` 新增数据库段。
5. **UUIDv7**：兑现 `uuid6` 生产依赖，`shared/utils/ids.py` 提供唯一入口 `new_uuid7()`。

具体契约由 [ADR-0022](</docs/adr/0022-database-access-foundation.md>) 裁决锁定，
本阶段文档只负责落地。

## User Stories

1. As a 后续开发者, I want 有异步引擎与会话工厂的单一入口, so that 后续接 Runtime 状态表时不必各自造连接
2. As a 后续开发者, I want 连接串方言自动规范化, so that 我在 `EA_DATABASE_URL` 里写标准的 `postgresql://` 就能跑
3. As a 后续开发者, I want 写路径有显式事务边界, so that 我一眼能看出「这段逻辑会不会写库」
4. As a 后续开发者, I want 读路径用独立的只读会话, so that 「顺手改了个字段被顺手提交」不可能发生
5. As a 部署负责人, I want 连接串整体按机密承载, so that 日志与异常里不会出现明文口令
6. As a 部署负责人, I want 生产环境缺连接串时进程直接拒绝启动, so that 错误在部署阶段而不是第一次查询时暴露
7. As a 运维负责人, I want 数据库挂了不会让 API 进程起不来, so that 基础设施故障不被放大成接入层故障
8. As a 后续开发者, I want 主键统一用 UUIDv7 且有唯一生成入口, so that ID 顺序即创建顺序, 不用再各自 import `uuid6`
9. As a 后续开发者, I want 本阶段不引入 ORM 模型集, so that 不会一次写 42 张没人用的表映射
10. As a 测试开发者, I want 单元层用例完全不依赖数据库, so that `pytest -m unit` 在没有 compose 栈的环境下也能全绿

## 交付物

| 文件 | 作用 |
|---|---|
| `backend/src/enterprise_agent/infrastructure/database/engine.py` | 引擎创建、方言规范化、会话工厂 |
| `backend/src/enterprise_agent/infrastructure/database/session.py` | `transaction()` / `read_session()` 事务边界 |
| `backend/src/enterprise_agent/infrastructure/database/resource.py` | 连接池资源（`ManagedResource` 实现） |
| `backend/src/enterprise_agent/shared/utils/ids.py` | UUIDv7 唯一生成入口 |
| `backend/src/enterprise_agent/infrastructure/config/settings.py` | DB 连接配置（`SecretStr` + 连接池参数） |
| `backend/src/enterprise_agent/application/api/lifespan.py` | 登记数据库资源 |
| `backend/tests/unit/test_database_engine.py` | 连接串 / 引擎 / 资源生命周期单元用例 |
| `backend/tests/unit/test_ids.py` | UUIDv7 形态与单调性用例 |
| `backend/tests/integration/database/test_async_access.py` | 真实库读写 / 提交 / 回滚 / 只读不落库用例 |

## 验收标准

- [x] `uv run pytest tests/unit -q` 全绿（110 个用例）。
- [x] `uv run pytest tests/integration -q` 全绿（1016 通过，3 个破坏性脚本用例按既有护栏跳过）。
- [x] `uv run ruff check .` 与 `uv run mypy` 无告警。
- [x] 真实 PostgreSQL 上跑通：连接 → 写事务提交 → 换会话可读 → 异常回滚 → 只读会话不落库。
- [x] 连接串口令在 `repr` / JSON 序列化 / 脱敏输出中均不出现明文。
- [x] 未配置 `EA_DATABASE_URL` 时应用照常启动（开发 / 测试环境无需数据库）。

## 明确不做

- 42 张表的完整 ORM 模型集（随对应模块按需映射）。
- Alembic、`create_all`、任何 DDL 变更。
- Redis / RabbitMQ / Milvus / MinIO 客户端。
- 业务实体、Repository、IAM 逻辑。
- `docs/database/database-design.md` 的改动、RLS、软删除、数据迁移。
- 就绪探针纳入数据库检查（探针契约见 `docs/api/http-error-envelope.md`，
  纳入时机属于 Phase 1 业务路由接入时）。
