# ADR-0020：FastAPI 应用骨架的接入契约与配置分层

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：Phase 0.4A 应用骨架现状分析（只读分析，结论见 [Phase 0.4A 阶段文档](../development/phase-0.4a-fastapi-application-skeleton.md)）
- **修订**：D1（探针路径）由 [ADR-0021](0021-fastapi-skeleton-supplementary-decisions.md) D1 修订；
  D2（错误信封 `details` 字段）由 ADR-0021 D2 扩展 —— **原文一律保留**，
  就地追加修订指引（修订指引由 [ADR-0027](0027-phase-numbering-mapping-and-phase1-acceptance-trim.md) D3 补记）
- **裁决人**：项目负责人
- **需要用户确认**：是 —— 已于 2026-12-02 逐条确认，全部采纳建议方案

## 问题

Phase 1 需要以 FastAPI 作为外部接入层，但后端工程当前**没有任何可执行代码**：七个分层包与五个应用入口目录都只有 `__init__.py` 的 docstring，`backend/pyproject.toml` 的生产依赖只有 `uuid6`，FastAPI / uvicorn / pydantic / pydantic-settings 均未引入。`backend/.env.example`（基线 §十八 第 1885 行要求）也不存在。

即将写入第一批真实代码，需要先裁决一组「写进代码结构后改动成本高」的接入契约问题：

1. **API 版本前缀与健康探针路径** —— 基线 §2.3 只列出 Application Layer 的模块清单，未规定 URL 形态。
2. **HTTP 错误信封与 `ToolResult` / `ToolError` 的关系** —— `CLAUDE.md` §5.6 只规定了**工具调用**的错误契约，未规定 HTTP 接入层面向前端 / 外部调用方的错误形态；两者若混用，会让 Agent 侧语义与前端侧语义纠缠。
3. **进程级配置（Settings）的归属层** —— 基线 `CLAUDE.md` §3 规定五层依赖方向自上而下。五个 Worker 进程都要读同一份进程配置，若把 Settings 放进 `application/`，Worker 就会反向依赖 Application Layer。
4. **进程配置与 Agent 运行时配置的边界** —— `CLAUDE.md` §5.4 的「配置管理」指 `app.agent_config` / `config_snapshot` 等数据库表（PostgreSQL 事实来源），与进程启动参数（端口、数据库地址、日志级别、CORS 白名单）是两套东西，命名上必须区分。
5. **测试客户端形态与 lifespan 覆盖方式** —— `.claude/skills/enterprise-backend-testing/SKILL.md` §5.5 已定「进程内 ASGI 调用、只用 httpx 家族客户端」，但该节同时要求「锁定 FastAPI 版本时必须复核具体包名与 API 形态，并把复核结论写回本节」，且 `httpx.ASGITransport` 不触发 lifespan 事件，lifespan 的覆盖方式需要定。

这些都不属于「实现细节」，但都会固化进目录结构、路由契约与测试基础设施。

## 正式基线位置

- §2.3 Application Layer（第 247–265 行）—— 六个模块：API Gateway / Authentication / Tenant Context / SSE Gateway / Admin API / Application Service
- §十七 部署架构 §17.1（第 1740–1762 行）—— 第一阶段部署进程含 FastAPI API
- §十八 推荐项目目录结构（第 1804–1922 行）—— `backend/apps/api/`、`backend/src/enterprise_agent/application/{api,services,dto}/`、`backend/.env.example`（第 1885 行）
- §十九 分阶段开发计划 Phase 1（第 1928–1953 行）—— FastAPI 属 Phase 1 开发内容

## CLAUDE.md 位置

- §3 分层架构 —— 五层依赖方向自上而下，禁止跨层访问内部实现
- §4 红线第 6 条 —— LLM 不拥有最终权限；可信身份由服务端注入
- §4 红线第 11、14 条 —— 凭据不落盘明文；敏感信息脱敏、不记录模型思维链
- §5.6 Tool 错误标准化（第 173–186 行）—— 统一错误分类枚举
- §6.1 通用 —— 不允许在 API 层直接编写 Agent 业务逻辑
- §6.4 测试规范 —— 只跑与本次改动直接相关的最小充分测试集

## 决策

### 一、架构级决策

**D1 —— API 版本前缀与探针路径**

业务 API 统一挂 `/api/v1` 前缀；健康探针为 `/healthz`（存活）与 `/readyz`（就绪），**不放在版本前缀之下**。

> **修订（2026-12-03 · ADR-0021 D1）**：探针的**规范路径**为
> `/health/live`（存活）与 `/health/ready`（就绪）；`/healthz` 与 `/readyz`
> 降为**弃用别名**（继续可用，不进 OpenAPI）。
> **不变的部分**：探针**不在** `/api/v1` 版本前缀之下 —— 本条决策的核心意图继续有效。

理由：版本前缀是业务契约的一部分，未来 Admin API、Python SDK 与外部业务系统接入并存，需要明确的版本边界；探针路径不应随业务版本变动而失效，否则编排系统的探针配置需要跟着业务版本改。

**D2 —— HTTP 错误信封独立于 `ToolResult` / `ToolError`，但共享错误码枚举**

`CLAUDE.md` §5.6 的 `ToolResult` / `ToolError` 是**工具调用**契约，面向 Agent；HTTP 接入层另立**统一错误信封**，面向前端与外部调用方：

```json
{ "error": { "code": "...", "category": "...", "message": "...", "request_id": "..." } }
```

> **修订（2026-12-03 · ADR-0021 D2）**：信封新增**可选** `details` 字段
> （422 参数校验失败时返回字段级明细；生产环境对业务异常恒省略）。
> 上述四个**必需**字段不变。

两者**共用** `CLAUDE.md` §5.6 的统一错误分类枚举（`VALIDATION_ERROR` / `AUTHENTICATION_ERROR` / `PERMISSION_DENIED` / `APPROVAL_REQUIRED` / `RESOURCE_NOT_FOUND` / `RATE_LIMITED` / `TIMEOUT` / `UPSTREAM_ERROR` / `INTERNAL_ERROR`），**但不共用数据结构**。

理由：两类调用方的信息需求不同 —— 工具错误要能安全地回传给 LLM 继续推理，HTTP 错误要能给前端展示与排障。混用会让「面向 Agent 的安全错误信息与内部诊断信息分离」（§5.6）这条约束在 HTTP 侧失效。

**D3 —— 进程级配置归属 `infrastructure/config/`**

`Settings` 放在 `src/enterprise_agent/infrastructure/config/`，**不放在 `application/`**，也**不放在 `shared/`**。

理由：五个 Worker 进程与 API 进程都要读同一份进程配置。放 `application/` 会让 Worker 反向依赖 Application Layer，违反 `CLAUDE.md` §3 的依赖方向。`CLAUDE.md` §5.9 明确 `shared/` 只放「真正跨层通用的基础类型，不作为所有 Protocol 的默认存放位置」，配置读取属**基础设施访问**语义。

**D4 —— 进程配置与 Agent 运行时配置严格分离**

- **进程配置**（本 ADR 的 `Settings`）：来自环境变量，前缀 `EA_*`，存于 `infrastructure/config/`。
- **Agent 运行时配置**（`CLAUDE.md` §5.4 的 `app.agent_config` / `config_snapshot` 等表）：以 **PostgreSQL 为事实来源**，由 Config Snapshot 固化，属 `app` Schema。

两者不是同一套东西，禁止混用命名或互相替代。

### 二、工程级决策

**D5 —— 应用环境变量前缀 `EA_*`**

与测试设施已有的 `EA_TEST_*`（`backend/tests/settings.py`）天然分层：应用配置用 `EA_*`，测试专用覆盖用 `EA_TEST_*`。

**D6 —— 不引入 `.env` 文件加载依赖**

只用环境变量，由 Docker Compose / shell 注入。不引入 `python-dotenv`。

理由：`pydantic-settings` 的 `env_file` 能力依赖 `python-dotenv`；`CLAUDE.md` §6.1 要求不随意增加第三方依赖。开发便利性由 `backend/.env.example`（模板入库、真实文件 gitignore）＋ shell `source` 方案覆盖，不值得为它加一个依赖。

**D7 —— CORS 白名单由配置驱动**

开发默认允许前端 dev server（`http://localhost:5173`）；生产**禁止** `*` 与 `credentials` 并存。白名单由 `Settings` 承载。

**D8 —— 版本锁定粒度**

`pyproject.toml` 使用带上限的区间（如 `fastapi>=0.115,<1.0`、`pydantic>=2.9,<3`），具体版本由 `backend/uv.lock` 锁定并入库。

理由：`CLAUDE.md` §6.1「不随意更换已确定的核心技术栈」针对的是**选型**而非**区间写法**；`uv.lock` 入库本身就是实际的可复现版本固定手段，区间表达的是「可接受范围」。对 fastapi / pydantic 加上限，是因为这两个库的 majors 变动频繁且会牵动 starlette（见 `docs/development/phase-0.2b-07a-python-dependency-analysis.md` §四风险表）。

**D9 —— 依赖按模块逐个落地**

本阶段只引入 fastapi / uvicorn[standard] / pydantic / pydantic-settings。`sqlalchemy` / `redis` / `aio-pika` / `langgraph` / `langchain-core` / `langfuse` / `pymilvus` / `minio` **一律不加**，等对应模块真正落地时再引入（沿用 `phase-0.2b-07a` 依赖分析 §七 Q4 的既定结论）。

**D10 —— `create_app(settings: Settings | None = None)`**

应用工厂接受可选的 Settings 覆盖。`None` 时从环境变量读取。

理由：不接受覆盖参数，测试就只能靠 monkeypatch 环境变量，而环境变量是进程级全局可变状态 —— 这正是 `backend/tests/settings.py` 建立「集中读配置、不各自兜底」纪律要防的问题。

**D11 —— 测试客户端沿用进程内 ASGI 形态**

用 `httpx.AsyncClient` + `httpx.ASGITransport`（`backend/tests/_support/asgi.py` 已封装），**不使用 `fastapi.testclient.TestClient`**。

理由：`.claude/skills/enterprise-backend-testing/SKILL.md` §5.5 已定此形态，SKILL 是本仓库测试规范的现行依据。

**D12 —— lifespan 覆盖方式**

先用 starlette 的 `app.router.lifespan_context(app)` 直接进入 lifespan 上下文，**零新增依赖**；等 lifespan 承载真实资源释放（Phase 1 接入 PostgreSQL 后）再升格为 `asgi-lifespan` 包。

理由：`httpx.ASGITransport` 不触发 lifespan 事件，lifespan 必须单独测。使用 starlette 内部属性是有意的取舍 —— 需在代码注释中标注该属性非官方公开 API，并在版本锁定后复核（SKILL §5.5 的强制动作）。

**D13 —— 本阶段 API 层用例标记为 `unit`**

骨架阶段零外部依赖（无鉴权、无数据库），按 marker 定义本身（"unit: 单元测试，不依赖外部服务"）应标 `unit`。SKILL §七 映射表中「API 层 → `integration`」的语境是「需要真实基础设施与鉴权」的 API 用例；接入 PG 与鉴权后，相关用例改标 `integration` + `security`。

**D14 —— 覆盖率仍不设阈值**

本阶段继续不设 `fail_under`。等有真实业务代码后采集基线再定（沿用 `CLAUDE.md` §6.4 与现有 `pyproject.toml` 注释）。

## 落地动作

**本 ADR 通过时立即执行（文档层）**

- 新建本 ADR
- 新建 `docs/development/phase-0.4a-fastapi-application-skeleton.md`（阶段实施规格与验收标准）
- 更新 `docs/adr/README.md` 的编号清单，补入 0020

**实施阶段执行（代码层，尚未开始）**

- `backend/pyproject.toml`：按 D9 增加四个依赖；`backend/uv.lock` 重新生成并入库
- 按 Phase 0.4A 阶段文档的文件清单创建生产代码与测试
- `backend/tests/conftest.py` 增加 session 作用域 `app` 夹具
- `.gitignore` 补 `backend/.env`
- `.claude/skills/enterprise-backend-testing/SKILL.md` §5.5 回写 FastAPI / starlette 版本复核结论（**该 SKILL 自身规定的强制动作**）
- `CLAUDE.md` §7 目录树与 §11 常用命令同步；`README.md` 阶段表补 Phase 0.4A 行

**明确不执行**

- 不修改正式架构基线（本 ADR 与基线无冲突，不需要修订）
- 不新增数据库表、不改 DDL
- 不触碰 `harness` / `runtime` / `integration` 任何模块
- 不安装 `sqlalchemy` / `redis` / `aio-pika` 等后续依赖

## 影响

- Phase 1 的 HTTP 接入层有确定的契约：URL 前缀、错误信封、配置来源、测试形态，后续业务路由可直接挂载而不必再讨论基础形态。
- `ToolResult` / `ToolError` 的适用范围被明确限定在「工具调用」，HTTP 侧另立信封 —— 这消除了 §5.6 在 HTTP 层的解释歧义，但**不改变** §5.6 本身。
- `Settings` 落在 `infrastructure/`，五个 Worker 进程后续共享同一份配置读取路径，不需要在 Worker 侧另行发明。
- lifespan 覆盖方式在 D12 中是**阶段性**决策：升格 `asgi-lifespan` 的时点由「lifespan 开始承载外部资源释放」触发，不是一次性买齐。
- 本 ADR 只解决接入契约，**不推进实现**。实施按 Phase 0.4A 阶段文档的最小可行范围执行，范围外事项另行裁决。
