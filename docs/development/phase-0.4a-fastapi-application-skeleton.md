# Phase 0.4A — FastAPI 应用骨架

- **状态**：已定案；**已由 Phase 0.4B 实施**（2026-12-03）。实施期暴露的补充裁决见 [ADR-0021](</docs/adr/0021-fastapi-skeleton-supplementary-decisions.md>)
- **日期**：2026-12-02
- **关联 ADR**：[ADR-0020](</docs/adr/0020-fastapi-application-skeleton.md>)、[ADR-0021](</docs/adr/0021-fastapi-skeleton-supplementary-decisions.md>)
- **前序阶段**：Phase 0.2A（工程目录初始化）、Phase 0.2B（依赖分组 / SQL 脚本 / 测试基础设施）、Phase 0.3（本地基础设施栈）
- **后继阶段**：Phase 1（工程基础与核心 Agent）

## Problem Statement

后端工程当前**没有任何可执行代码**。七个分层包（`application` / `harness` / `runtime` / `integration` / `infrastructure` / `shared`）与五个应用入口目录（`api` / `agent_worker` / `tool_worker` / `rag_worker` / `scheduler`）都只有 `__init__.py` 的中文 docstring —— 分层职责与边界已在代码里以文档形式固化，但**尚无一行逻辑**。

与此同时：

- `backend/pyproject.toml` 的生产依赖只有 `uuid6`，FastAPI / uvicorn / pydantic / pydantic-settings **均未引入**。
- 基线 §十八 第 1885 行要求的 `backend/.env.example` **不存在**；仓库内只有 `deploy/compose/.env.example`，那是**基础设施栈**（PG / Redis / RabbitMQ / MinIO / Milvus）的口令与端口，与应用进程配置是两回事。
- 测试侧的基础设施已经很完整：`backend/tests/_support/asgi.py` 已封装进程内 ASGI 调用（`httpx.AsyncClient` + `httpx.ASGITransport`），`backend/tests/conftest.py` 已预留 `make_asgi_client` 工厂并在 docstring 中写明「FastAPI 应用落地后，只需补一个 `app` 夹具，本工厂的用法不需要改动」—— 但那个夹具至今不存在。

后果是：Phase 1 的第一条纵向闭环（登录 → Session → Task → Agent 执行 → SSE）缺少落地起点。**应用接入层是所有外部请求的唯一入口**，它的契约（URL 形态、错误形态、配置来源、生命周期边界）一旦写进代码结构，事后改动成本高。

同时存在两个具体的风险，需要在写第一行代码前排除：

1. **启动期连接外部依赖的诱惑**。如果 lifespan 在启动时连 PostgreSQL，那么「PG 挂了 → API 也起不来」，基础设施故障会被放大成接入层故障；且 unit 层用例会因依赖外部服务而无法独立运行。
2. **契约混淆**。`CLAUDE.md` §5.6 的 `ToolResult` / `ToolError` 是**工具调用**契约（面向 Agent），与 HTTP 接入层面向前端 / 外部调用方的错误形态若混用，§5.6 要求的「面向 Agent 的安全错误信息与内部诊断信息分离」在 HTTP 侧就会失效。

## Solution

在**不触碰 Agent Runtime / Harness、不新增数据库表、不改 DDL**的前提下，建立 FastAPI 应用骨架：

- 引入四个依赖（fastapi / uvicorn[standard] / pydantic / pydantic-settings），锁入 `uv.lock`。
- 建立应用工厂 `create_app()` 与 ASGI 入口 `backend/apps/api/main.py`（两者分离：入口负责进程组装，工厂是可测试的纯函数）。
- 建立 Application Layer 的最小可用能力：统一异常处理 + 错误信封、request_id 中间件、访问日志、CORS、健康探针。
- 建立进程级配置（`Settings`）与日志初始化。
- **lifespan 不建立任何外部连接** —— 只做「加载配置 + 配置日志」，外部资源一律按需连接。
- 补齐测试侧的 `app` 夹具与 5 个 unit 用例。

接入契约（URL 前缀、错误信封、配置分层、测试形态等 14 项）已由 [ADR-0020](</docs/adr/0020-fastapi-application-skeleton.md>) 裁决锁定，本阶段文档只负责落地。

## User Stories

1. As a 后续开发者, I want 有 `create_app()` 应用工厂与 `apps/api/main.py` ASGI 入口, so that 我能立刻起一个可访问的服务而不用先理解装配顺序
2. As a 后续开发者, I want 应用工厂接受可选的 `settings` 覆盖参数, so that 测试可以注入配置而不必改动进程级环境变量
3. As a 后续开发者, I want `/healthz` 与 `/readyz` 两个探针端点, so that 编排系统能区分「进程死了」与「依赖不可用」
4. As a 后续开发者, I want 探针端点不挂任何依赖注入, so that 数据库故障时 `/healthz` 仍然成功（liveness 与 readiness 不退化成一个）
5. As a 后续开发者, I want 业务路由统一挂在 `/api/v1` 前缀下, so that 后续 Admin API、SDK 接入有明确的版本边界
6. As a 前端开发者, I want 错误响应有统一信封且含 `request_id`, so that 用户报障时我可以直接定位到服务端日志
7. As a 后续开发者, I want 所有异常经统一处理器转成错误信封, so that 路由里不需要写 try/except
8. As a 安全负责人, I want 生产模式下错误响应不包含堆栈与内部细节, so that 内部诊断信息不外泄（`CLAUDE.md` §4 红线 14）
9. As a 后续开发者, I want request_id 在请求入口生成并贯穿日志, so that 后续 Runtime 的 `ExecutionContext.request_id` 与 Trace 有现成的串联点
10. As a 部署负责人, I want 应用配置通过 `EA_*` 环境变量注入, so that 同一份镜像能在不同环境运行
11. As a 部署负责人, I want 有 `backend/.env.example` 模板, so that 我知道需要配哪些变量而不必读代码
12. As a 部署负责人, I want CORS 白名单由配置驱动且生产禁止通配, so that 我不会在生产环境误开 `*` + credentials
13. As a 后续开发者, I want `Settings` 在 `infrastructure/config/` 而不是 `application/`, so that Worker 进程不必反向依赖 Application Layer
14. As a 后续开发者, I want 进程配置与 `app.config_*` 表的 Agent 运行时配置严格区分, so that 我不会把两者混为一谈
15. As a 后续开发者, I want 进程配置不依赖 `.env` 文件加载库, so that 不为一个便利性引入新的第三方依赖
16. As a 测试开发者, I want 沿用已有的进程内 ASGI 调用封装, so that 我不需要再引入 `TestClient` 这套另一形态的客户端
17. As a 测试开发者, I want 有 session 作用域的 `app` 夹具, so that 应用只装配一次且配置可注入
18. As a 测试开发者, I want lifespan 有独立用例覆盖, so that 「httpx 不触发 lifespan」这个坑不会被漏掉
19. As a 测试开发者, I want 本阶段用例不依赖任何外部服务, so that `pytest -m unit` 在没有 compose 栈的环境下也能全绿
20. As a 项目负责人, I want 本阶段不触碰 Runtime / Harness / 数据库, so that 骨架建设不会滑向业务实现

## Implementation Decisions

### 应用工厂与入口分离

```
backend/apps/api/main.py          ← ASGI 入口（进程侧）：uvicorn enterprise_agent.application.api.main:app
    └─ from enterprise_agent.application.api.app import create_app
       app = create_app()
```

`apps/` 是**组合层**（与 `agent_worker` 等入口同语义：进程在这里组装依赖）。应用工厂本身是纯函数，可被测试直接调用、可被不同配置实例化。

### 目录结构（新增部分）

```text
backend/
├── .env.example                                    ← 新建（基线 §十八 第 1885 行要求）
├── apps/api/main.py                                ← 新建 ASGI 入口
├── src/enterprise_agent/
│   ├── application/
│   │   └── api/                                    ← 新建
│   │       ├── __init__.py
│   │       ├── app.py                              # create_app() + lifespan
│   │       ├── deps.py                             # Depends 依赖（本阶段最小集）
│   │       ├── errors.py                           # 异常 → 错误信封 + 未预期异常边界
│   │       ├── exceptions.py                       # HTTP 业务语义异常（状态码在此层）
│   │       ├── middleware.py                       # request_id / 访问日志
│   │       └── routers/
│   │           ├── __init__.py                     # 路由聚合
│   │           ├── health.py                       # /healthz /readyz
│   │           └── v1/.gitkeep                     # 业务路由挂载点（空）
│   ├── infrastructure/
│   │   ├── config/                                 ← 新建
│   │   │   ├── __init__.py
│   │   │   └── settings.py                         # Settings（EA_* 前缀）
│   │   └── logging/                                ← 新建
│   │       ├── __init__.py
│   │       └── setup.py
│   └── shared/exceptions/__init__.py               ← 新建：跨层异常基类
└── tests/
    ├── conftest.py                                 ← 修改：加 app 夹具
    └── unit/
        ├── test_app_factory.py                     ← 新建
        ├── test_health_endpoints.py                ← 新建
        ├── test_error_handling.py                  ← 新建
        ├── test_settings.py                        ← 新建
        └── test_lifespan.py                        ← 新建
```

`application/services/`、`application/dto/` 属基线 §十八 既定结构，但本阶段**不创建空壳** —— 基线 §十九 前言明确「不建议先把所有模块的空壳全部建立」。

`shared/exceptions/` 只放**跨层异常基类**。认证失败、权限拒绝等业务异常属 Application 层语义，应留在 `application/` 内，不上浮到 `shared/`（`CLAUDE.md` §5.9）。
→ 实现落在 `application/api/exceptions.py`（`HttpBusinessError` 及其子类，状态码只在这一层出现）；`shared/exceptions/` 只保留协议无关的 `EnterpriseAgentError`。

### 中间件与异常处理顺序

Starlette 中间件为**后进先出**（`add_middleware` 越晚越外层），目标顺序：

```
外层  RequestContextMiddleware（生成 / 透传 request_id）
      AccessLogMiddleware（结构化访问日志 + 耗时）
      CORSMiddleware
      UnhandledExceptionMiddleware（未预期异常 → 统一 500 信封）
内层  路由 → 异常处理器
```

**未预期异常（500）由错误边界中间件产出，不由 FastAPI 的 `Exception` 处理器产出** ——
后者挂在整栈最外层的 `ServerErrorMiddleware` 上，其响应不经过 CORS 与请求上下文中间件，
会丢掉 CORS 头与 `X-Request-ID`（跨域调用方读不到错误信封）。错误边界位于 CORS 内侧，
自己产出信封并直接发送；异常在发出响应后继续上抛（服务器仍记录它，
测试客户端的 `raise_app_exceptions=True` 语义不变，见 ADR-0021 D5）。

异常处理器**统一注册在应用层**，产出统一错误信封：

```json
{ "error": { "code": "...", "category": "...", "message": "...", "request_id": "..." } }
```

错误码复用 `CLAUDE.md` §5.6 的统一分类枚举；结构与 `ToolError` **不同**（ADR-0020 D2）。

### 生命周期资源策略

**核心原则：lifespan 不建立任何外部连接。**

三条理由都成立：基础设施故障会被放大成接入层故障；unit 层用例会因此依赖外部服务；本阶段根本没有对应客户端依赖。

| 资源 | 本阶段 | 后续阶段 | 策略 |
|---|---|---|---|
| 日志 | ✅ lifespan 内配置 | 一直 | 进程内资源 |
| Settings | ✅ lifespan 内加载 | 一直 | 进程内资源 |
| PostgreSQL | ❌ | Phase 1 | 连接池在 lifespan 内建、关闭时 dispose |
| Redis | ❌ | Phase 2 | SSE 广播 / 限流，按需连接 |
| RabbitMQ | ❌ | Phase 2 | **API 进程不消费消息**；Outbox Pattern 下 API 只写 `outbox` 表，不需要 AMQP 连接 |
| Milvus | ❌ | Phase 5 | RAG Worker 主用；API 侧按需连接 |
| MinIO | ❌ | Phase 5 | RAG Worker 主用；API 侧按需连接 |

后续引入外部资源时用 `AsyncExitStack` 统一管理「建立 → 使用 → 释放」，避免 lifespan 里堆条件分支。

### 探针分级

| 端点 | 检查内容 | 失败语义 |
|---|---|---|
| `/healthz` | 进程存活，**不挂任何依赖注入** | 失败 = 容器应重启 |
| `/readyz` | 已配置的关键依赖可达 | 失败 = 不接流量，但不必重启 |

本阶段 `/readyz` 只做「配置已加载」级检查，不做 PG / Redis 探测（尚无客户端）。

### 开发 / 生产差异

| 维度 | 开发 | 生产 |
|---|---|---|
| OpenAPI 文档 | 开启 | 关闭 |
| CORS | 允许 `http://localhost:5173` | 显式白名单，禁止 `*` + credentials |
| 异常堆栈 | 返回便于调试 | 不返回，只进日志 |
| 日志级别 | DEBUG / 文本 | INFO / JSON |

### 依赖

```toml
dependencies = [
    "uuid6>=2024.7.10",
    "fastapi>=0.115,<1.0",
    "uvicorn[standard]>=0.30",
    "pydantic>=2.9,<3",
    "pydantic-settings>=2.5,<3",
]
```

- `pydantic` 显式声明（虽为 fastapi 的传递依赖）：依赖分析已警告 pymilvus 的 pydantic v1 兼容层冲突，需显式控版本。
- `sqlalchemy` / `redis` / `aio-pika` / `langgraph` / `langchain-core` / `langfuse` / `pymilvus` / `minio` **本阶段一律不加**（ADR-0020 D9）。
- `httpx>=0.29` 已在 `test` 组，**无需变更**。

## Testing Decisions

### 客户端形态

沿用 `backend/tests/_support/asgi.py` 的进程内 ASGI 调用，**不使用 `fastapi.testclient.TestClient`**：

```python
async with asgi_client(app) as client:
    response = await client.get("/healthz")
```

依据 `.claude/skills/enterprise-backend-testing/SKILL.md` §5.5 已定的形态。

### `app` 夹具

在 `backend/tests/conftest.py` 增加 session 作用域夹具，返回用**测试专用 Settings** 构造的应用：

- session 作用域 —— 应用只装配一次，避免重复装配
- 注入测试专用 Settings —— 不读真实环境变量，避免测试受本机 `.env` 污染（与 `tests/settings.py`「集中读配置、不各自兜底」的既有纪律一致）
- 现有 `make_asgi_client` 工厂**无需改动**（其 docstring 已预告这一点）

### lifespan 覆盖

**`httpx.ASGITransport` 不触发 ASGI lifespan 事件**，`TestClient` 才触发。因此 lifespan 必须单独测。

本阶段方案：直接进入 starlette 的 lifespan 上下文 `app.router.lifespan_context(app)`，**零新增依赖**。

取舍说明：`app.router.lifespan_context` 是 starlette 内部属性而非官方公开 API，需在代码注释中标注；等 lifespan 开始承载真实资源释放（Phase 1 接入 PostgreSQL 后），升格为 `asgi-lifespan` 包（ADR-0020 D12）。

### 用例与 marker

| 用例文件 | marker | 理由 |
|---|---|---|
| `test_app_factory.py` | `unit` | 无 I/O、无外部依赖 |
| `test_health_endpoints.py` | `unit` | 进程内调用，无外部服务 |
| `test_error_handling.py` | `unit` | 同上 |
| `test_settings.py` | `unit` | 纯配置解析 |
| `test_lifespan.py` | `unit` | 本阶段 lifespan 不连外部服务 |

本阶段 API 层用例标 `unit`（ADR-0020 D13）。接入 PG 与鉴权后，相关用例改标 `integration` + `security`。

现有 `backend/tests/unit/test_asgi_support.py` **保留** —— 它验证的是测试支撑代码本身（用原生 ASGI 可调用对象，不依赖任何 Web 框架），与 FastAPI 引入无冲突。

### 本阶段跑什么

```bash
cd backend && uv run pytest tests/unit -q          # 含新增 5 个用例文件
cd backend && uv run ruff check . && uv run mypy   # 静态门禁（mypy 为 strict）
```

**明确不跑**：全量 `pytest tests/`（含需要 compose 栈的 `tests/integration/database`）—— 与本次改动无直接关系，且需起容器。按 `CLAUDE.md` §11 与 §6.4，报告中如实写「未跑」，不写成「通过」。

### 外部服务隔离

本阶段 API 骨架测试**不需要任何外部服务**，`pytest -m unit` 全绿不依赖 compose 栈。

后续接入 DB 后的隔离方式（供未来参考，本阶段不实施）：复用 `tests/integration/database/` 已有的「会话级临时库 + 逐用例事务回滚」设施；Redis / RabbitMQ 需新增 `integration` 组依赖与专用夹具，届时再定。**绝不**在 unit 层用真实连接「顺手验证一下」。

## Out of Scope

明确不做，理由逐条：

- ❌ **鉴权 / JWT / 登录** —— Phase 1 内容。骨架阶段留位但**不实现假鉴权中间件**（假实现比没有更容易误导）。
- ❌ **Session / Task / Message / SSE 接口** —— Phase 1 的纵向闭环内容。
- ❌ **PostgreSQL 连接池 / SQLAlchemy 模型** —— 属 Phase 1；本阶段连 `sqlalchemy` 依赖都不引入。
- ❌ **Redis / RabbitMQ / Milvus / MinIO** —— 分别属 Phase 2 / Phase 5。
- ❌ **Agent Runtime / Harness 任何代码** —— `CLAUDE.md` §4 红线：Runtime 与 Harness 分离，本阶段不越界。
- ❌ **Admin API / 审批 / 工具 / 知识库** —— Phase 4–6。
- ❌ **前端任何代码** —— Phase 1 才启动。
- ❌ **新增数据库表 / 修改 DDL** —— `scripts/init_db.sql` 与 `scripts/sql/V*.sql` 本阶段不动。
- ❌ **修改正式架构基线** —— ADR-0020 与基线无冲突，不需要修订。
- ❌ **覆盖率阈值 / CI / pre-commit** —— 按 ADR-0020 D14 继续挂账。
- ❌ **`maintenance_worker` 目录** —— ADR-0012 明确 Phase 2 才创建。

## Further Notes

### 与 ADR-0020 的关系

本阶段文档是 [ADR-0020](</docs/adr/0020-fastapi-application-skeleton.md>) 的**落地规格**，不重复其决策内容。ADR 回答「契约定成什么样」，本文件回答「怎么建、建到什么程度、怎么验收」。

### 依赖分析文档中仍挂账的事项

来自 `docs/development/phase-0.2b-07a-python-dependency-analysis.md` §七：

| # | 事项 | 状态 |
|---|---|---|
| Q1 | PostgreSQL 驱动：asyncpg vs `psycopg[binary]` 3 async | **仍挂账**。建议统一 psycopg 3 async；Phase 1 接入 DB 前必须裁决 |
| Q3 | 目标 PostgreSQL 版本（PG 18 有原生 `uuid7()`） | **仍挂账**。影响 `uuid6` 依赖是否继续保留 |
| Q4 | 是否预置生产依赖 | **已定** —— 逐模块落地（ADR-0020 D9） |

### SKILL §5.5 的强制动作

`.claude/skills/enterprise-backend-testing/SKILL.md` §5.5 明确要求：「Phase 1 锁定版本时**必须**按 §5.5 第三列复核具体包名与 API 形态，并把复核结论写回本节。」

本阶段锁定 FastAPI / starlette 版本后，**必须**回写该节。这是仓库的显式流程要求，不是可选项。

### 实施顺序建议

1. 依赖落地（`pyproject.toml` + `uv lock`）
2. `Settings` + 日志（无框架依赖，可先独立测）
3. `create_app()` + lifespan + 入口
4. 中间件 + 异常处理 + 健康探针 + CORS
5. 测试补齐（`app` 夹具 + 5 个用例文件）
6. 静态检查与单测
7. 文档同步（CLAUDE.md §7 §11 / README / SKILL §5.5 / .gitignore）

---

## 实施补记（Phase 0.4B，2026-12-03）

本阶段文档的规格已由 Phase 0.4B 落地，实测结果：单元 + 应用契约测试 **79 passed**，
ruff / mypy（strict）全绿，应用可正常启动与优雅关闭。

实施期对本文档的两处订正（已由 ADR-0021 正式裁决，不修改本文档正文）：

| 订正项 | 本文档原表述 | 实施后结论 |
|---|---|---|
| ASGI 启动目标 | 「`backend/apps/api/main.py` ← ASGI 入口（进程侧）：`uvicorn enterprise_agent.application.api.main:app`」（把文件路径与 import 路径写在一行） | **两个位置各司其职**：ASGI 应用对象在 `src/enterprise_agent/application/api/main.py`（可打包），进程入口在 `backend/apps/api/main.py`（组合层，`python -m apps.api.main`）—— ADR-0021 D6 |
| 探针路径 | `/healthz` 与 `/readyz` | **规范路径为 `/health/live` 与 `/health/ready`**；`/healthz`、`/readyz` 保留为弃用别名 —— ADR-0021 D1 |

另有两项在本阶段文档中未展开、于实施期定案：

* 错误信封增加**可选** `details` 字段（ADR-0021 D2），契约见 [`docs/api/http-error-envelope.md`](</docs/api/http-error-envelope.md>)；
* `pydantic-settings` 带入 `python-dotenv` **传递依赖**，但配置中 `env_file=None`，
  `.env` 文件不会被读取，并有回归测试守住（ADR-0021 D3）。
