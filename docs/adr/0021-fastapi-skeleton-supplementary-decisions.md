# ADR-0021：FastAPI 应用骨架实施期的补充裁决

- **状态**：Accepted
- **日期**：2026-12-03
- **来源**：Phase 0.4B 实施汇报「未解决问题」清单（7 项），项目负责人 2026-12-03 裁决「均按建议方案处理」
- **关联**：[ADR-0020](0020-fastapi-application-skeleton.md)（本 ADR 修订其 D1 的路径措辞）、[Phase 0.4A 阶段文档](../development/phase-0.4a-fastapi-application-skeleton.md)
- **裁决人**：项目负责人

## 问题

Phase 0.4B 落地了 FastAPI 应用骨架，实现过程中出现 7 个**不能靠实现细节回避**的待决点。
它们不都属于「实现细节」—— 一旦固化进目录结构、HTTP 契约与依赖清单，事后改动成本高，
因此需要显式裁决，而不是由实现者默认决定（`CLAUDE.md` §8：改动若与既有 ADR 冲突，
必须显式提出，不得静默覆盖）。

其中最关键的一条：**探针路径与 ADR-0020 D1 冲突**。ADR-0020 锁定 `/healthz` 与
`/readyz`，而 Phase 0.4B 任务书要求 `/health/live` 与 `/health/ready`。
实现阶段采用了「两者都实现」的折中 —— 这在工程上可接受，但它把一个**未决分歧**
固化成了代码，必须在本 ADR 中收敛为明确契约。

## 决策

### D1 —— 探针路径收敛：规范路径为 `/health/live` 与 `/health/ready`

- **规范路径**：`GET /health/live`（存活）、`GET /health/ready`（就绪）。
- **兼容别名**：`/healthz`、`/readyz` 继续可用，但**不进 OpenAPI**（`include_in_schema=False`），
  并在代码与文档中标注为**弃用别名**。
- **修订 ADR-0020 D1**：其「探针为 `/healthz` 与 `/readyz`」的表述修订为
  「探针在版本前缀之外，**规范路径为 `/health/live` 与 `/health/ready`**，
  `/healthz` 与 `/readyz` 作为弃用别名保留」。
- **不变的部分**：探针**不在** `/api/v1` 版本前缀之下 —— 这条 ADR-0020 D1 的
  核心意图（探针不随业务版本变动而失效）继续有效。

理由：Phase 0.4B 任务书是时间上更晚、粒度更细的直接指令；路径语义
（live / ready）比 healthz / readyz 更清晰地表达「存活」与「就绪」的分工，
也更贴合编排系统的通行术语。别名保留是为了不破坏可能已存在的编排配置，
但它们**不是**规范契约，后续接入真实部署编排时统一改用规范路径。

### D2 —— 错误信封增加**可选** `details` 字段

信封的四个**必需**字段不变（ADR-0020 D2）：`code` / `category` / `message` / `request_id`。
新增一个**可选**字段 `details`：

| 场景 | `details` 内容 | 是否返回 |
|---|---|---|
| 请求参数校验失败（422） | 字段级明细（字段路径、错误类型、提示文案） | **始终返回** —— 属于面向调用方的信息，前端需要它定位是哪个字段出错 |
| 业务异常 | 业务诊断明细（由异常自带） | **仅非生产环境**返回；生产环境恒省略 |
| 框架级 HTTP 异常 / 未知异常 | — | 不返回 |

约束：

* `details` **只承载面向调用方的安全信息**。堆栈、凭据、内部路径一律不进 `details`
  （`CLAUDE.md` §4 红线 14、§5.6）；
* 字段是**可选的** —— 现有调用方按四个必需字段解析即可，不受扩展影响；
* `Settings.include_error_details` 从「预留属性」改为**实际接线**：
  生产环境恒为 `False`。

理由：前端要能展示「哪个字段不合法」，字段级校验信息天然属于调用方视角，
不是内部诊断信息。把它塞进「一律不返回」会让 422 失去可用性；
而业务异常里的内部细节仍需按环境区分暴露。

### D3 —— 接受 `python-dotenv` 作为传递依赖，但**不启用** `.env` 加载

- `pydantic-settings` 自身依赖 `python-dotenv`（当前解析版本 1.2.4），随其一同安装。
  这是**传递依赖**，不新增显式依赖声明。
- `SettingsConfigDict(env_file=None)` 明确关闭 `.env` 加载（ADR-0020 D6 的**行为目标**
  已达成）：应用**只读环境变量**，`.env` 文件不会被读取。
- 补充一条回归测试：在工作目录放置 `.env` 文件并设置 `EA_PORT`，断言 `Settings()`
  **不受影响**。

理由：ADR-0020 D6 的立意是「不为便利性引入一个直接依赖，且行为上不加载 `.env`」。
传递依赖无法回避（除非弃用 `pydantic-settings`），但**行为**才是契约 ——
不加载 `.env` 已由配置项与回归测试双重保证。

### D4 —— 路由清单断言走 `app.openapi()["paths"]`

fastapi 0.165 对被 `include_router` 挂载的路由采用包装对象（`_IncludedRouter`），
`app.routes` 不再提供扁平的 `route.path`。断言路由清单**必须**走
`app.openapi()["paths"]`，不得遍历 `app.routes` 取 `path`。

配套：`include_in_schema=False` 的别名路由不出现在 OpenAPI 中 —— 对别名路由的断言
走 HTTP 调用（`/healthz` 返回 200），不走 OpenAPI。

### D5 —— `httpx.ASGITransport(raise_app_exceptions=...)` 显式暴露

`backend/tests/_support/asgi.py` 的 `build_asgi_client` / `asgi_client` 增加
`raise_app_exceptions` 参数，**默认 `True`**（应用异常直接抛给客户端 ——
「失败不伪装成通过」的既有纪律不变）。

断言「异常已被统一处理器转成 500 响应」时必须显式置 `False`：
httpx 0.29 的 `ASGITransport` 默认会把应用内部异常抛给客户端，
只有置 `False` 时才返回应用自己产出的响应体。

### D6 —— 应用入口双形态（订正 Phase 0.4A 文档的路径写法）

| 形态 | 位置 | 用途 |
|---|---|---|
| ASGI 应用对象 | `backend/src/enterprise_agent/application/api/main.py` → `enterprise_agent.application.api.main:app` | 容器部署、uvicorn / gunicorn 加载目标（在 `src/` 内，**可打包**） |
| 进程入口 | `backend/apps/api/main.py` → `python -m apps.api.main` | 组合层：读配置 → 配日志 → 启 uvicorn（`apps/` 是基线 §十八 既定的进程目录） |

Phase 0.4A 阶段文档中「`uvicorn enterprise_agent.application.api.main:app`」与
「`backend/apps/api/main.py`」被写在一行，容易被误读为同一路径 —— 此处订正。

### D7 —— 挂账项（不在本阶段裁决）

以下两项与本阶段无关，**在本阶段继续挂账**，由 Phase 1 接入 PostgreSQL 之前单独裁决。

> **修订（2026-12-04 · ADR-0027 D3）**：Q1 与 Q3 **均已关闭**，裁决方为
> [ADR-0022](0022-database-access-foundation.md) D1 / D2 —— Q3（目标 PG 版本）由
> ADR-0022 D1 裁决为 **PG 16**；Q1（驱动选型）由 ADR-0022 D2 裁决为
> **`psycopg[binary]` 3 async**。原文保留以便追溯，下表「状态」列标注当前结果。

| # | 事项 | 裁决时点 | 状态 |
|---|---|---|---|
| Q1 | PostgreSQL 驱动：`asyncpg` vs `psycopg[binary]` 3 async | Phase 1 接入 DB 前 | ✅ 已关闭 —— ADR-0022 D2：选 `psycopg[binary]` 3 async |
| Q3 | 目标 PostgreSQL 版本（PG 18 有原生 `uuid7()`，影响 `uuid6` 是否保留） | Phase 1 接入 DB 前 | ✅ 已关闭 —— ADR-0022 D1：目标 **PG 16**，`uuid6` 依赖保留并收敛为 `new_uuid7()` |

## 影响

- 探针路径有唯一规范契约，别名明确标记为弃用 —— 编排配置与文档不会再出现两套说法。
- 错误信封向后兼容地扩展了一个可选字段，422 校验信息对前端可用，生产环境仍不外泄内部细节。
- `python-dotenv` 的存在不再是「说一套做一套」：行为由配置项 + 回归测试双重保证。
- fastapi 0.165 的路由结构变化已写入 SKILL §5.5.1，后续开发者不会踩同一个坑。
- 本 ADR 只解决实施期暴露的契约问题，**不推进 Phase 1**。
