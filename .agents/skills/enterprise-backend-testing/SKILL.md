---
name: enterprise-backend-testing
description: Enterprise Agent V2.0 的企业级后端测试规范。覆盖测试分层与 pytest 标记体系、测试依赖与工具链、Mock 纪律白名单、测试数据隔离与 Factory、Fake LLM Adapter、PostgreSQL/Redis/RabbitMQ/Milvus/MinIO 集成测试、跨切面专项测试（状态机与并发幂等 / 图执行与 Interrupt-Resume / 权限租户隔离与审批安全 / ToolResult 契约 / 故障注入与恢复 / RAG 检索与权限过滤）、改动类型到必跑测试集的映射、CI 门禁与覆盖率、失败诊断取证与测试报告规范。当任务涉及编写或评审后端测试、搭建测试基础设施、决定本次该跑哪些测试、定位测试失败、设置 CI 门禁与覆盖率时使用。
---

# 企业级后端测试规范

本 Skill 把架构基线第九章（Runtime 生命周期）、第十章（Knowledge Pipeline）、第十一章（Event Manager）、第十二章（配置快照）、第十三章（数据库架构）、第十四章（可靠性与一致性）、第十六章（可观测性）与 `AGENTS.md` §6.4 的已确认决策，转化为**可执行的测试工程规范**：测试怎么分层、用什么依赖、什么能 mock、数据怎么隔离、各类专项怎么测、改动后该跑哪些、失败了怎么查。

**它不是架构决策文档。** 层级归属、依赖方向、技术选型的裁决权属于 `enterprise-architecture` 与架构基线文档；本 Skill 只在其约束下给出测试层做法。

**它是伞形 Skill。** 只负责**跨切面**的测试策略与测试基础设施。各业务域的专项必测清单归各自的专项 Skill（见 §3），本 Skill **不重复**这些清单，只做交叉索引。

## 权威来源与阅读顺序

冲突时按此顺序裁决：

1. `Enterprise Agent V2.0 架构与实现设计文档.md`（仓库根目录）—— 正式架构基线
2. `AGENTS.md`（仓库根目录）—— 工程规范与已确认决策
3. `docs/architecture/agent-harness-runtime-boundary.md` —— Harness / Runtime 边界补充
4. `docs/adr/` —— 架构决策记录
5. 本 Skill —— 第四层参考。与上述任一来源冲突时以上述为准，并**显式报告冲突**，不在本 Skill 内自行改写架构决策。

开始测试任务前，先读基线相关章节（§9 Runtime 生命周期、§9.5 / §9.6 Lease 与恢复、§10.4 检索流程、§11.2 事件持久化、§13.7 关键数据库约束、§14 可靠性、§16 可观测性、Phase 1～7 验收标准）与 `AGENTS.md` §4 红线、§5.6 错误契约、§6.3 开发规范、§6.4 测试规范。**不必通读全文。**

## 1. 适用范围与不做什么

**做**：

- 测试分层、目录与 pytest marker 体系
- 测试依赖与工具链的授权范围
- Mock 纪律与替身规范
- 测试数据隔离、造数与清理规范
- 各基础设施的集成测试策略
- 跨切面专项测试策略（跨层的同一类风险横跨多个模块，需要统一策略）
- CI 门禁、覆盖率、回归与最小充分测试集
- 测试失败的定位、取证与报告规范

**不做**：

- **不重复**各专项 Skill 的模块级必测清单 —— 见 §3 交叉索引
- **不定义业务逻辑的测试期望** —— 断言什么由被测模块的规格决定，不在本 Skill 拍板
- **不引入新的第三方依赖** —— 见 §5
- **不改数据库表结构** —— 变更走版本化 SQL 脚本（基线 §13.8）
- **不新增架构决策** —— 架构未定项一律标记待确认

## 2. 测试分层与标记体系

### 2.1 目录（沿用基线 §18，不修改）

```text
backend/tests/
├── unit/          # 纯逻辑，无外部依赖，无 I/O
├── integration/   # 依赖真实基础设施（PG / Redis / RabbitMQ / Milvus / MinIO）
├── e2e/           # 完整业务链路（API → Worker → Graph → 外部依赖 → SSE）
└── load/          # 负载与并发场景
```

目录回答**"代码放哪"**，marker 回答**"这次跑什么"**。两者正交，不合并。

### 2.2 Marker：两个正交轴（六个 marker）

在 `backend/pyproject.toml` 的 `[tool.pytest.ini_options] markers` 中注册六个 marker。它们分属**两个正交的轴**，不可混为一谈：

**轴一 · 层标记（决定目录与 CI 执行阶段）**

| Marker | 含义 | 外部依赖 | CI 阶段 |
|---|---|---|---|
| `unit` | 纯逻辑单测 | 无 | ② 无依赖阶段 |
| `integration` | 真实基础设施集成 | **有**（compose 起服务） | ③ 依赖阶段 |
| `e2e` | 完整业务链路 | **有**（全部真实依赖 + Fake LLM） | ④ e2e 阶段 |
| `load` | 负载与并发压测 | **有** | ⑤ load 阶段（不阻塞 PR） |

**轴二 · 类别标记（可与任一层标记叠加，表示该用例的关注点）**

| Marker | 含义 | 可叠加的层 |
|---|---|---|
| `contract` | 对外契约（`ToolResult` / `ToolError` / `AgentEvent` 等） | `unit` / `integration` |
| `security` | 权限 / 租户隔离 / 审批绕过 / 身份伪造 / 凭据脱敏 | `unit` / `integration` |

**关键约定**：

- **一个用例必须且只能带一个层标记**（`unit` / `integration` / `e2e` / `load` 之一）。
- **类别标记可叠加零个或多个**，用于**筛选关注点**（如"只跑安全用例"）。
- **`security` 不是层，不绑定到单一测试层**：
  - 纯逻辑的权限判定测试（如策略函数、参数范围收窄判断）→ 标 `unit` + `security`，落在 **② 无依赖阶段**；
  - 需要真实 PostgreSQL 的数据面隔离测试（如跨租户读写被拒、事件与审计记录的 `tenant_id` 约束）→ 标 `integration` + `security`，落在 **③ 依赖阶段**。
- **CI 阶段由层标记决定，不由类别标记决定** —— 这与 §12.1 的阶段划分严格对应。
- `load` 与层标记同属轴一但语义正交：它验证**并发与吞吐**，不是功能正确性。

**筛选用法**：

| 目的 | 表达式 |
|---|---|
| 跑某层全部 | `pytest -m unit` / `-m integration` / `-m e2e` / `-m load` |
| 只跑某类关注点（跨层） | `pytest -m contract` / `pytest -m security` |
| 跑某层中的某类关注点 | `pytest -m "integration and security"` |

### 2.3 分层边界判定

问三个问题决定一个用例放哪层：

1. **它需要真实外部依赖才能有意义吗？** 否 → `unit`；是 → 继续问 2。
2. **它需要跨进程 / 跨队列 / 真实中间件才能暴露问题吗？** 否 → `integration`；是 → 继续问 3。
3. **它验证的是"用户视角的一条完整业务路径"吗？** 是 → `e2e`；否 → `integration`。

定层之后再叠加类别标记（`contract` / `security`），**类别标记不改变层**。

`load` 是正交维度：它验证的是**并发与吞吐**，不是功能正确性。

### 2.4 常见错位（要主动纠正）

| 现象 | 问题 | 纠正 |
|---|---|---|
| 在 `unit` 里用 `TestClient` 打接口 | 接口测试是 `integration` 或 `e2e` 范畴 | 移到对应层 |
| 在 `unit` 里 mock 数据库会话 | mock 掉的是要测的约束行为 | 改用 `integration` + 真实 PG |
| 在 `integration` 里断言"用户能拿到完整回答" | 那是链路语义，属 `e2e` | 只断言本层负责的事实 |
| `e2e` 里逐个断言中间表字段 | `e2e` 是链路视角 | 中间态断言下沉到 `integration` |

## 3. 与已有专项 Skill 的分工（交叉索引）

**本 Skill 不复制下表的清单**，只说明"哪个 Skill 的必测项归哪层、本 Skill 提供什么通用规则"。

| 专项 Skill | 负责的模块级必测清单 | 本 Skill 为其提供的通用规则 |
|---|---|---|
| `agent-runtime-development` | Session / Task / Run 状态机、Lease、Heartbeat、Fencing Token、Checkpoint 引用、Event、Scheduler | §9.1 状态机与并发幂等、§9.5 故障注入、§8 基础设施策略 |
| `enterprise-tool-security` | 三层权限、审批、幂等、凭据、审计、MCP 不可信数据 | §9.3 安全矩阵、§9.4 契约测试、§9.9 配置快照隔离、§4 Mock 纪律 |
| `enterprise-rag-development` | 文档处理、Chunk、Embedding、Milvus 混合检索、RRF、知识权限过滤 | §8 Milvus 策略、§9.6 RAG 功能测试、§9.7 检索效果评测 |
| `enterprise-architecture` | 架构边界与依赖方向的**架构级**验证（import 方向、跨层访问、端口边界） | §9.8 架构约束测试 |

**规则**：写测试时，先查本 Skill 定"怎么测、放哪层、用什么替身"，再查对应专项 Skill 定"测什么"。

## 4. Mock 纪律（白名单式）

Mock 是最容易掩盖缺陷的手段 —— **把要测的东西一起 mock 掉**，用例就永远绿。

### 4.1 白名单：只允许 mock 外部不可控边界

| 可 mock | 说明 |
|---|---|
| **LLM / Embedding** | 用 §7 的 Fake LLM Adapter，不用 `mock.patch` 打桩底层 HTTP |
| **MCP Server** | 工具描述与返回值是**不可信外部数据**（基线 §15.4），本来就该按外部数据构造 |
| **目标业务系统**（OA / ERP / 财务 / CRM） | 本项目不实现这些系统，只能构造 |
| **外部 HTTP**（第三方 API、webhook） | 同上 |
| **时间** | **必须**注入可控时钟，不得 `sleep` 等真实超时 |

### 4.2 黑名单：这些**必须**真实

| 禁 mock | 原因 |
|---|---|
| PostgreSQL 的事务与约束行为 | 原子条件更新、唯一约束、`FOR UPDATE SKIP LOCKED` 本身就是被测对象（基线 §13.7） |
| Redis 的 Pub/Sub | SSE 断线重连依赖其通知语义（基线 §11.3） |
| RabbitMQ 的 ACK / NACK / requeue / 死信 | 消费端幂等与死信策略是必测路径（基线 §14.1） |
| LangGraph Checkpointer | Graph State 实际持久化归它（基线 §5.3） |
| **权限与审批的真实判定链** | mock 掉权限校验函数，等于没测权限 |

### 4.3 反例（评审时直接打回）

```python
# ✗ 把被测对象本身 mock 掉了 —— 断言永远通过
mock_executor.check_permission.return_value = True

# ✗ 用 mock 掩盖"业务系统是否真的拒绝"的判定
mock_rest_adapter.post.return_value = {"status": "ok"}   # 而规则要求业务系统二次拒绝

# ✗ 用 sleep 等 Lease 过期
time.sleep(lease_ttl + 1)          # → 改为注入时钟
```

### 4.4 替身的层次

优先级：**注入真实实现 > 注入 Ports 层的可编程替身 > mock.patch 具体方法**。

`mock.patch` 只在"要测的逻辑就在这个方法内部、且该方法没有可注入的边界"时使用。

## 5. 测试依赖与工具链

依赖分**三类**管理：**已确认**、**明确不采用**、**尚未确认需审批**。三类都不得混用 —— 未确认的一律不得出现在 `backend/pyproject.toml` 的 dev 依赖里。

### 5.1 已确认依赖

| 依赖 | 用途 | 说明 |
|---|---|---|
| `pytest` | 测试框架 | 基线 §18 + `AGENTS.md` §11 |
| `pytest-asyncio` | 异步测试 | 项目全链路 async |
| `pytest-cov` | 覆盖率采集与报告 | 覆盖率**只报告不设阈值**（见 §12） |
| **httpx 家族异步客户端** | 进程内 ASGI 接口测试 | 形态已确认（见 §5.5）；**具体包名随锁定的 starlette / fastapi 版本确定**，工程初始化时落定 |

> **落地状态提示（Phase 0.2B-08B 更新）**：以上依赖属于**已确认清单**。仓库的 **dev 依赖组已落地**（`backend/pyproject.toml` 的 `[dependency-groups]`：test 组 = pytest / pytest-asyncio / pytest-cov / httpx；integration 组 = psycopg[binary]；dev 组 = ruff / mypy + 汇总前两组）。
>
> - **httpx 家族异步客户端已引入**：`httpx>=0.29` 已在 `test` 组落地并锁入 `backend/uv.lock`（当前解析版本 0.29.0）。已实测确认 `httpx.ASGITransport` 与 `httpx.AsyncClient` 均可用 → §5.5 的「进程内 ASGI 调用」形态在依赖层面**已就绪**。
> - **starlette / fastapi 尚未引入**：FastAPI 版本未锁定，故尚无任何可测的 ASGI 应用。Phase 1 锁定版本时**必须**按 §5.5 第三列复核具体包名与 API 形态，并把复核结论写回本节。
> - `backend/src/enterprise_agent/` 下的业务代码尚未落地，当前只有分层包骨架 —— 因此覆盖率报告暂无有意义的数据点（见 §12.2）。

### 5.2 明确不采用的方案

| 方案 | 不采用的理由 |
|---|---|
| `testcontainers` | 集成测试依赖由**专用 docker compose 编排**提供（基线 §17.1 本就规划 Docker Compose），无需再引入容器编排库 |
| `locust` / `k6` 等压测工具 | 负载测试用**自写 asyncio 脚本**（§12.1 阶段⑤） |
| `factory_boy` | **自建轻量 Factory**（§6.3），避免与 SQLAlchemy Async 事务 fixture 的适配成本 |
| `fakeredis` | Redis Pub/Sub 语义是 SSE 断线重连的必测路径，替身会掩盖真实行为（§4.2） |
| `freezegun` | 时间**注入可控时钟**即可，不需冻结库（§4.1） |
| `pytest-xdist` | 暂不并行；独立隔离域已预留并行能力（§6.5） |
| 契约测试框架（Pact 等） | 自建集中式契约套件即可（§9.4） |

### 5.3 尚未确认、引入前需审批的依赖

以下**默认不引入**。确需引入时，走 `AGENTS.md` §6.1 的四问：**必要性 / 替代方案 / 成本 / 影响范围**，**等待确认后再动手**：

- 静态架构检查的 lint 插件（§9.8；AST 方案不需要）
- 任何覆盖率报告的可视化服务
- 任何录制 / 回放工具（LLM 交互录制）
- 任何分布式追踪的测试端 SDK
- 其余任何此前未列出的测试专用第三方包

**审批前不得写入依赖声明，也不得在测试代码里 `import` 它们。**

### 5.4 集成测试的依赖编排

- 在 `deploy/compose/` 下提供**测试专用编排**（与开发环境隔离：独立端口、独立数据卷、测试专用凭据）。
- 启动流程：**先起服务 → 等待健康检查通过 → 再跑测试**。不得依赖固定 `sleep`。
- 测试结束后清理数据卷；**失败时保留现场**（见 §11.2）。
- 测试连接串通过环境变量注入，**不硬编码在代码或测试里**。

### 5.5 HTTP 测试客户端的依赖事实（避免错误表述）

**前置说明（重要）**：本工程目前**尚未锁定** FastAPI / Starlette 版本，依赖也未安装。下表是**查阅公开发布版本源码得到的观察**，用于避免写下错误的依赖断言，**不是**本工程环境中的验证结论 —— 下表所有**带版本号的描述都必须在工程初始化时按实际锁定版本复核**，复核前不得据此断言具体包名或 API 形态。**本 Skill 不预先钉死包名。**

| 观察（按公开发布版本源码） | 影响 | 是否需按锁定版本复核 |
|---|---|---|
| `fastapi.testclient` 是 `starlette.testclient.TestClient` 的**再导出** | 不要假设 `fastapi.testclient` 下还有额外的异步客户端 | 是 |
| `starlette.testclient` **只提供同步 `TestClient`**（基于 httpx 家族的 `Client`） | **没有**框架自带的异步测试客户端；异步进程内测试须自行组合 | 是 |
| `starlette.testclient` 在运行时需要 httpx 家族客户端，**具体包名随 starlette 版本变化** —— 观察到的 starlette 1.10 优先 `httpx2`（找不到时回退 `httpx` 并给出弃用告警），更早版本直接依赖 `httpx` | **不能**笼统断言"httpx 是硬依赖"对所有版本都成立；**包名与版本须按工程实际锁定版本确定** | 是（**版本号尤其需要复核**） |
| `httpx.AsyncClient` + `httpx.ASGITransport(app=app)` 是进程内 ASGI 调用的组合方式 | 进程内接口测试按此形态实现 | 是（包名随客户端包确定） |
| 观察到的 httpx 0.29 已移除 `client(app=...)` 快捷方式；该快捷方式历史上也只支持 WSGI | ASGI 调用**必须显式传 `transport=ASGITransport(app=app)`**，并设置 `base_url` | 是（**版本号尤其需要复核**） |

**结论**：

- **形态已确认**：接口测试走**进程内 ASGI 调用**（不起 uvicorn、不占端口），异步用例用异步客户端 + `ASGITransport`。
- **包名待落定**：具体客户端包（`httpx` 或其后续包）由**工程初始化时锁定的 starlette / fastapi 版本**决定 —— 该项列入 §17 待确认。
- 无论最终锁定哪个包，**都不得再额外引入第二个 HTTP 客户端库**。
- 工程初始化时**必须做一次版本复核**：按锁定的 FastAPI / Starlette / 客户端包版本，核对上表第三列标为"是"的行，并把复核结论写回本节。**未复核前，不得在测试代码或依赖声明中把某个具体包名当作既定事实。**

#### 5.5.1 版本复核结论（Phase 0.4B 落地，已回写）

锁定版本（`backend/uv.lock`）：**fastapi 0.165.0 / starlette 1.10.0 / httpx 0.29.0 / pydantic 2.14.4**。

| 上表待复核项 | 复核结论 |
|---|---|
| `fastapi.testclient` 是 `starlette.testclient.TestClient` 的再导出 | ✅ 仍然成立。**本工程不使用它**（ADR-0020 D11），改用 `httpx.AsyncClient` + `httpx.ASGITransport` |
| `starlette.testclient` 只提供同步 `TestClient`，无框架自带异步客户端 | ✅ 仍然成立 |
| starlette 1.10 的 httpx 包名分叉 | ✅ **实测确认**：starlette 1.10.0 的 `testclient` 优先 `import httpx2`，找不到时回退 `httpx` 并给出 `StarletteDeprecationWarning: Using 'httpx' with 'starlette.testclient' is deprecated; install 'httpx2' instead.`。**这正是本工程不使用 `TestClient` 的理由之一** —— `httpx2` 与已锁定的 `httpx` 属于不同包 |
| `httpx.AsyncClient` + `httpx.ASGITransport(app=app)` 组合 | ✅ httpx 0.29.0 中 `ASGITransport(app=..., raise_app_exceptions=True, root_path='', client=...)` 形态与上表一致；`base_url` 仍为必填 |
| httpx 0.29 已移除 `client(app=...)` 快捷方式 | ✅ 仍然成立，`backend/tests/_support/asgi.py` 显式传 `transport=` |

**补充结论**：

- **包名已落定**：进程内 ASGI 调用使用 **`httpx`**（已锁定 0.29.0），不引入第二个 HTTP 客户端库。
- **`raise_app_exceptions` 是必须掌握的开关**：httpx 0.29 的 `ASGITransport` 默认 `raise_app_exceptions=True`，此时应用内部异常会**直接抛给客户端**；断言「异常已被统一处理器转成 500 响应」时必须显式置 `False`。`backend/tests/_support/asgi.py` 已暴露该参数（默认 `True`，保持「失败不伪装成通过」的既有纪律）。
- **fastapi 0.165 的路由结构变化**：`app.routes` 中被 `include_router` 挂载的路由是包装对象（`_IncludedRouter`），**不再有扁平的 `route.path`**。断言路由清单应走 `app.openapi()["paths"]`，不要遍历 `app.routes` 取 `path` —— 否则会把测试绑死在框架实现细节上。

## 6. 测试数据规范

### 6.1 隔离策略：每测试独立隔离域 + 会话级回滚

- 每个测试（默认按测试类粒度）在**独立的隔离域**中运行。隔离域按基础设施选择，**强度从高到低**：
  - PostgreSQL：**独立数据库**（首选，见下方「落地现状」）> 独立 Schema > 独立连接 + 事务回滚；
  - Redis / RabbitMQ / Milvus / 对象存储：见 §6.2。
- 事务级操作用**嵌套事务 / 保存点回滚**，使同一测试内的写入可撤销。
- **跨租户隔离测试**必须在**两个真实租户**之间进行，且两个隔离域同时存在（否则无法验证"看不到"）。
- **不使用 SQLite 代替 PostgreSQL** —— 事务语义、原子条件更新、`SKIP LOCKED`、部分索引在 SQLite 上行为不同，测了等于没测。

> **落地现状（Phase 0.2B-08B）**：`backend/tests/integration/database/` 采用**独立数据库 + 逐用例事务回滚** —— 会话级建一个 `ea_test_<随机>` 临时库（用真实入口脚本 `scripts/init_db.sql` 初始化），每个用例独占一个连接、用例结束统一回滚。选独立库而非独立 Schema 的原因：DDL 场景（建表 / 约束 / 部分索引 / 序列）需要**真实的库级隔离**，独立 Schema 在部分场景下仍会共享 catalog 与连接池状态。

#### 隔离域 Fixture 的生命周期（成功清理 / 失败保留）

| 测试结果 | 隔离域处理 | 理由 |
|---|---|---|
| **成功** | 正常删除 | 不留垃圾，避免长期堆积 |
| **失败** | **保留，不删除** | 现场是排查并发 / 幂等 / 恢复类缺陷的唯一证据（§11.2） |
| **失败后被跳过 / 中断** | **保留，不删除** | 同样属于"未跑完"，现场仍有价值 |
| **被显式标记为保留** | 保留 | 供人工比对 |

**硬约束**：

- **不得无条件删除失败测试的隔离域** —— 删除必须以"测试成功"为前提。**setup 阶段失败（fixture 自身抛错）同样算失败**，必须保留 —— 恰恰是最需要留痕的场景。
- 保留时**必须输出可操作的定位信息**：隔离域名、测试节点 ID、以及清理命令。清理命令中的**口令必须脱敏**（会进 CI 日志）。
- **不得在测试启动时自动清理上一轮遗留的隔离域** —— 那是失败现场的销毁。需要清理时用**显式命令**手动执行。
- 清理动作本身必须**幂等**（隔离域已不存在时不算失败）。

**为什么不用"共享库 + 显式清理"**：清理不彻底会串数据，且失败后现场已被破坏；独立隔离域让"失败即保留现场"成为可能（§6.1 上表、§11.2），也让测试天然可并行（§6.5）。

#### 危险操作的护栏（防止误伤开发库 / 生产库）

测试套件会建库、删库、执行破坏性脚本 —— **必须**有以下护栏：

- **目标实例断言**：默认只允许连接**本机**的测试实例；指向远端必须显式设置授权环境变量（如 `EA_TEST_ALLOW_NONLOCAL_ADMIN=1`），否则**直接失败**而不是跳过 —— 跳过等于用"没跑"掩盖问题。
- **破坏性脚本授权**：在非本机实例上执行破坏性脚本需要**额外的**显式授权（如 `EA_TEST_ALLOW_DESTRUCTIVE=1`）。
- **只删自己建的隔离域**：删除前校验隔离域名称带固定前缀（如 `ea_test_`）—— **不得**删除任何非测试隔离域。
- **脚本自身守卫**：破坏性 SQL 脚本内部必须自带受保护库（`postgres` / `template0` / `template1`）守卫；守卫用例用单事务执行，即使守卫失效也随事务回滚。

### 6.2 Redis / RabbitMQ / Milvus / MinIO 的隔离

| 依赖 | 隔离方式 |
|---|---|
| Redis | **每测试独立 key 前缀**（前缀含测试唯一 ID），测试后按前缀清理；**Pub/Sub 频道名同样带前缀** |
| RabbitMQ | **每测试（或每测试类）独立 Queue 名称**；测试后删除队列。**不共用生产队列名** |
| Milvus | **每测试独立 Collection**，测试后删除。**不得在共享 Collection 上做过滤测试**（会掩盖过滤条件失效） |
| MinIO / Local Storage | **每测试独立 Bucket / 根目录**；Local Provider 的根目录必须落在测试专用临时目录内 |

### 6.3 Factory（自建轻量，不引第三方）

在 `backend/tests/` 下按业务表组织构造器：

- 每个 Factory 负责：**默认值、必填字段、业务幂等键、`tenant_id` 默认隔离**
- 支持**多态数据**：一次调用能产出不同租户 / 角色 / 部门 / 状态的变体，避免用例里重复手写 ORM 对象
- **不引入 ORM 之外的抽象** —— Factory 只调用真实 ORM 构造函数，不做"内存版模型"，避免测试模型与真实 Schema 分叉
- Schema 变更时，**只有 Factory 需要改**，用例不用逐个改

### 6.4 测试数据中的敏感信息

- 测试数据中**不得出现真实凭据、真实员工信息、真实业务数据**。使用明显虚构的样例（如 `tenant_test_a`、账号 `test_user_01`）。
- 构造"敏感"场景时用**明显可辨识的哨兵值**（如 `SENTINEL_SECRET_xxx`），便于断言"它没有出现在 X 里"。
- `enterprise-tool-security` §6 的凭据测试（跨租户不可取用、过期处理、日志/事件/Trace/Prompt 中无明文凭据）依赖这种哨兵值。

### 6.5 并行

当前**串行执行**。因为已采用每测试独立隔离域 / 独立 Queue / 独立 Collection，隔离性已为将来并行留好口子；引入并行执行器时**不需要重写隔离逻辑**。

## 7. Fake LLM Adapter

### 7.1 为什么需要

Harness 全部测试都要过模型调用。若直接调真实模型，测试**不确定、慢、贵、需要凭据**，无法作为 CI 门禁。

### 7.2 形态：可编程替身

- 放在 **Integration Layer**，与 LLM Adapter 同级，实现同一接口 —— 业务代码**不知道**自己跑在替身上。
- **按脚本返回**：预设的文本回复、预设的 tool_call 序列（工具名 + 参数）。
- **可断言**：调用次数、调用顺序、传入的消息内容、模型配置。
- **确定性**：相同脚本 → 相同输出。
- **默认行为要显式**：未命中脚本时**显式失败**，不得返回空回复或随机内容（静默兜底会让测试"通过"但没测到东西）。

### 7.3 归属待确认

Fake LLM Adapter 究竟是 **Integration Layer 的正式实现**（进 `backend/src/enterprise_agent/`，算生产代码）还是**仅 `backend/tests/` 内的替身**（不进生产包）—— 尚未确认，见 §17。**在确认前，实现时选择影响面较小的做法（放在 `backend/tests/` 内），不要自行在生产包中新增实现。**

### 7.4 真实模型的定位

真实模型调用**只作为可选冒烟**：默认跳过，用 marker 或环境变量显式开启。**不得进入 PR 门禁**（凭据、稳定性、成本三重原因）。

## 8. 各基础设施的测试策略

| 依赖 | 测试什么 | 关键用例 |
|---|---|---|
| **PostgreSQL** | 事务边界、唯一约束、原子条件更新、`FOR UPDATE SKIP LOCKED`、Schema 隔离 | `(task_id, attempt)` 唯一；`(task_id, seq)` 唯一；`WHERE fencing_token = :current` 过期写入受影响行数为 0；并发抢占同一 Task 只有一个 Run 胜出 |
| **Redis** | Pub/Sub 通知、缓存失效 | 通知可达；**Redis 丢失通知后 SSE 仍能从 PG 补发**（基线 §11.3）；**Redis 不得被当作状态事实来源** |
| **RabbitMQ** | 消费、ACK / NACK / requeue / 死信、重复投递 | 重复投递不重复建 Run、不重复执行；不可重试失败进死信而非无限 requeue |
| **Milvus** | Dense + Sparse 双路召回、Hybrid Search + RRF、过滤条件、写入幂等 | 删除后不可召回；**写后可见性延迟**需显式处理（不允许假设"写完即可见"）；BM25 输入文本存在（否则 Sparse 无数据） |
| **MinIO / Local Storage** | Provider 行为一致、路径穿越防护、原子写、幂等写删 | Local Provider 拒绝 `..` / 绝对路径 / 符号链接逃逸；写临时文件再 rename |
| **LangGraph Postgres Checkpointer** | Graph State 实际持久化、Interrupt / Resume | 见 §9.2 |

### 8.1 Postgres Schema 应用的待确认点

基线 §13.8 禁用 Alembic、要求手工版本化 SQL 脚本。那么**测试环境的 Schema 如何应用到最新版本**（跑全部版本脚本 / 只跑 `scripts/init_db.sql` / 手工维护一份测试专用 DDL）—— **待确认**，见 §15。在确认前，按"版本化脚本顺序执行"实现，且**不得**用 `create_all` 绕过。

### 8.2 Checkpointer 测试隔离的待确认点

基线 §5.3 硬约束：**不直接修改 LangGraph Checkpointer 内部表结构**。那么测试之间如何隔离 Checkpointer 的数据（独立 Schema？独立数据库？测试后清理？）—— **待确认**，见 §15。**不得**为图方便去改 Checkpointer 的表。

## 9. 跨切面专项测试策略

### 9.1 状态机与并发幂等（Runtime）

| 测试对象 | 必测 |
|---|---|
| Task 状态机 | **每条合法迁移 + 每条非法迁移**（非法迁移应抛明确异常，而非静默生效） |
| Run 状态机 | 同上；`attempt` 递增且 Task ID 不变 |
| Session 锁 | 同一 Session 同时最多一个活动 Run；不同 Session 可并行 |
| 幂等 | 重复消息不重复建 Run、不重复执行 |
| 并发抢占 | 同一 Task 只有一个 Run 胜出 |
| 多租户 | 所有读写路径带 `tenant_id`；跨租户读写**全部**被拒 |

**并发用例的实现方式**：用 `asyncio.gather` / 任务组制造真并发，不用"顺序调用两次"假装并发。

### 9.2 图执行与 Interrupt / Resume

**分层**（依据基线 §5.3 的两个职责，不可混淆）：

| 层 | 用什么 | 测什么 |
|---|---|---|
| `unit` | LangGraph **InMemorySaver** | 节点路由、条件边、多轮工具循环、迭代上限、State 字段流转 |
| `integration` | LangGraph **PostgresSaver** | Graph State 实际持久化；Interrupt 后 Resume 能恢复；State 变化落库 |

**Checkpoint 引用的三种情形**（基线 §5.3 / 边界文档 §7）必须各有集成用例：

| 情形 | 期望 |
|---|---|
| Checkpointer 已写入，引用记录缺失 | Runtime 恢复流程**修复引用** |
| 引用存在，Checkpointer 实际状态不存在 | Runtime 恢复流程**识别并处理**（**不得据此宣称可恢复**） |
| 两者一致 | 以 Checkpointer 状态继续恢复 |

**断言纪律**：Graph State 与 Checkpoint 引用**分别断言**。引用表里**不得**出现 Graph State 内容。

### 9.3 安全矩阵：权限 / 租户隔离 / 审批 / 幂等 / 凭据

**集中化**：把跨层的同类攻击面收进一张**安全测试矩阵**（统一 `security` 类别标记、统一命名前缀，便于批量运行与审计）。矩阵条目：

| 类别 | 必测 | 层 |
|---|---|---|
| 越权 | 未授权工具无法调用；跨租户调用被拒；越权尝试可检索、可归因到租户与用户 | `unit`（判定逻辑）+ `integration`（数据面） |
| 参数篡改 | 参数**只能收窄**范围不能扩大；模型传入的范围字段不被采信；篡改后仍走服务端侧范围校验 | `unit` |
| 身份伪造 | 模型输出中的 `tenant_id` / `user_id` / `roles` **不被采信**；一律使用服务端注入的可信身份 | `unit` |
| 审批绕过 | 审批前参数冻结；审批后参数被改即拒绝执行并要求重新审批；恢复时重新校验身份、权限、参数 | `unit`（判定）+ `integration`（持久化） |
| 凭据 | 过期凭据明确报错不静默回退；**Prompt / Checkpoint / AgentEvent / Langfuse Trace / 普通日志 / 工具结果中无明文凭据**（用哨兵值断言） | `unit` |
| 凭据（跨租户） | 跨租户不可取用 | `integration`（需真实 PG 读取凭据记录） |
| 业务系统授权 | 平台放行**不等于**业务系统放行；第三层权限被验证仍然生效 | `unit` + `integration` |
| MCP 不可信数据 | MCP 返回的工具描述不影响启用状态、权限判定、风险等级；不可信结果不直接进 Prompt | `unit` |
| 租户隔离（数据面） | PG 行、对象存储 Key、Milvus 标量字段、事件、审计记录全部带 `tenant_id` | `integration`（需真实 PG / Milvus） |

**"层"列的含义**：安全用例**跨层分布** —— 不依赖外部依赖的归 `unit`（落 ② 无依赖阶段），需要真实 PostgreSQL / Milvus 的归 `integration`（落 ③ 依赖阶段）。**`security` 是叠加在层标记之上的类别标记，不替代层标记**（§2.2）。

**边界纪律**：安全测试**不 mock** 权限判定链（§4.2）。

### 9.4 契约测试：`ToolResult` / `ToolError`

**集中式契约套件**：参数化遍历 **Tool Registry 中所有已注册工具**，逐个断言：

| 断言 | 基准 |
|---|---|
| 返回形状为 `ToolResult` / `ToolError` | `AGENTS.md` §5.6 |
| `ToolResult` 含 `success` / `data` / `error` / `metadata` | 同上 |
| `ToolError` 含 `code` / `category` / `message` / `retryable` / `details` | 同上 |
| `category` 取值在九个枚举内 | `VALIDATION_ERROR` / `AUTHENTICATION_ERROR` / `PERMISSION_DENIED` / `APPROVAL_REQUIRED` / `RESOURCE_NOT_FOUND` / `RATE_LIMITED` / `TIMEOUT` / `UPSTREAM_ERROR` / `INTERNAL_ERROR` |
| `message` **不含**密钥、敏感请求头、内部堆栈 | `AGENTS.md` §5.6 |
| `details` **不原样回传给模型** | 同上 |
| `retryable` 如实标注（不得一律 `true`） | 同上 |

**注册即受测**：新工具注册进 Registry 后**自动**进入契约套件的遍历范围 —— 契约套件从 Registry 取工具清单，不维护手写清单（手写清单必然漏）。

`AgentEvent` 的事件类型取值同样用契约套件锁定（基线 §11.1 的 17 个类型）。

**层的划分**：契约套件的**结构与分类断言**（形状、枚举取值、`message` 无敏感信息）属于 `unit` + `contract`；若某工具的契约断言需要真实外部系统响应（REST / MCP Adapter 的错误码标准化），该条归 `integration` + `contract`（落 ③ 阶段）。

### 9.5 故障注入与恢复

**进程内为主**：注入点包括 —— 可注入时钟、注入异常、重复投递同一消息、模拟心跳过期、模拟 Lease 过期。

**e2e 层保留少量真进程 kill**：只覆盖**进程内无法等价复现**的窗口，即"处理成功但 ACK 前崩溃"。

**故障窗口清单**（对齐基线 §9.6 与 `agent-runtime-development`，逐条要有用例）：

| 窗口 | 期望行为 |
|---|---|
| 写库成功、发消息失败 | Outbox 补偿，重投不产生重复副作用 |
| 消息已发、处理中崩溃 | 重投 + **消费端幂等**，不重复建 Run、不重复执行 |
| Lease 过期瞬间旧 Worker 仍在写 | **Fencing Token 拦截**，受影响行数为 0，返回明确失败语义（不静默忽略） |
| Checkpointer 写入成功、引用写入失败 | 恢复流程**修复引用** |
| Task 已置终态、消息仍在队列 | 消费端识别终态并**安全 ACK**，不重跑 |
| 外部业务调用超时 | **先查询业务状态**，不盲目重发（基线 §14.2） |
| 审批等待中 Worker 崩溃 | 审批请求与参数快照持久化，恢复后可续 |

**时效纪律**：所有超时相关用例**必须**用注入时钟，**不得** `sleep` 等真实 TTL。

### 9.6 RAG 功能测试（检索与权限过滤）

**本节全部属于"功能测试"** —— 验证检索链路的行为是否**正确**，而不是效果是否**够好**。功能测试**必须写、必须跑**，不因评测集未建立而跳过（见 §9.7）。

| 测试对象 | 必测 |
|---|---|
| 混合检索 | Dense + Sparse 双路命中；Hybrid Search + RRF 融合生效；**不是加权分数相加**（基线 §10.4） |
| 检索参数 | Dense TopK 50 / BM25 TopK 50 / RRF k 60 / Fusion TopK 20 / 最终上下文 5～10 —— **来自配置**，断言"装配值"而非硬编码期望 |
| BM25 输入 | Collection 中存在 BM25 输入原文字段（否则 Sparse 无数据） |
| 过滤条件 | 过滤由**服务端可信上下文**构建；**LLM 指定范围不被采信**；前端传入 `kb_id` 不扩大范围 |
| 二次权限复核 | 未授权 Chunk 被剔除；剔除发生在 **Context Assembly 之前**；未授权内容**不进入** Prompt / State / Checkpoint / AgentEvent / Trace / 日志 |

**隔离要求**：过滤测试在**独立 Collection** 上做（§6.2），避免共享 Collection 掩盖过滤条件失效。

#### 生命周期与数据一致性：只断言结果性不变量

文档生命周期相关的测试，**只断言"可观察到的最终结果"**，**不预设清理机制、重试机制与清理时机**：

| 可断言的不变量 | 含义 |
|---|---|
| **失效数据不可返回** | 文档删除 / 版本失效后，其 Chunk 与向量**不可被检索命中** |
| **PG 与 Milvus 状态一致** | 两边对"哪些 Chunk 有效"的判断一致；不得出现 PG 判无效而 Milvus 仍可召回 |
| **无孤儿数据** | 不存在"Milvus 有向量而 PG 无对应 Chunk 行"的记录 |
| **旧版本不可召回** | 重新索引 / 新版本生效后，旧版本的 Chunk 与向量不可被检索命中 |
| **可追溯性** | 命中片段能回溯到文档与版本标识（基线 Phase 5 验收） |

**明确不预设的实现细节**（属于 `enterprise-rag-development` 的实现决策，测试 Skill 不得擅自确定）：

- 清理的**触发方式**（同步删除 / 异步清理任务 / Maintenance Worker 扫描）与**清理时机**
- 清理的**重试次数、退避策略与失败兜底**
- `DELETED` 的**软删 / 硬删语义**与**保留期**
- 逻辑删除与物理清理的**分离方式**与批量策略

> 这些均由 `enterprise-rag-development` 的最终确认结果为准（其 §11.1 / §11.3 及其待确认第 12 / 14 项）。**若实现机制变更导致断言方式需要调整**（例如清理从同步改为异步后，"删除后立即不可召回"需要改为"等待清理完成后不可召回"），**先与该 Skill 确认语义再改断言**，不得由测试单方面放宽。

### 9.7 RAG 检索效果评测（与功能测试严格区分）

**§9.6 是功能测试，§9.7 是效果评测 —— 两者不是一回事，不可互相替代。**

| 维度 | 功能测试（§9.6） | 效果评测（本节） |
|---|---|---|
| 回答的问题 | 检索链路**行为是否正确** | 检索**质量是否达标** |
| 指标 | 断言式（命中 / 未命中 / 被剔除 / 一致） | Recall@K / MRR / NDCG 等统计指标 |
| 数据依赖 | 构造的小规模确定性数据集 | **真实企业问题集 + 标注** |
| 当前可执行性 | **可执行、必须执行** | **评测集未建立 → 未跑** |

**机制先行**：定义评测集格式、指标计算（Recall@K / MRR / NDCG）与**可配置**的断言阈值。

**评测数据待确认**：基线 §10.4 要求"真实企业问题集"，但评测集的构建方式与标注规范**基线未定义**（与 `enterprise-rag-development` 待确认第 32 / 33 项同源）。**不得**自行编造一份评测集并把它当验收线。见 §17。

**两条硬纪律**：

1. **评测集未建立，不得成为跳过 RAG 功能测试的理由** —— §9.6 照常执行、照常作为门禁；§9.7 如实标注"未跑"及原因。
2. **功能测试通过 ≠ 检索效果达标** —— 不得用功能测试全绿来宣称检索质量已满足要求。

**变更纪律**：调整 TopK / RRF k / BM25 分词配置后，用**同一评测集**对比指标并记录结果再决定是否落地（基线 §10.4）。

### 9.8 架构约束测试

架构约束**可以被测试**，不只靠评审：

| 约束 | 判定规则（按模块路径，不按文本） |
|---|---|
| Runtime 模块不 import Harness 实现 | `enterprise_agent.runtime.**` 不得 import `enterprise_agent.harness.**` |
| Harness 不 import Runtime 内部实现（只走 Ports） | `enterprise_agent.harness.**` 不得 import `enterprise_agent.runtime.**` 中除 `runtime.ports` 外的模块 |
| Ports 不 import Harness | `enterprise_agent.runtime.ports.**` 不得 import `enterprise_agent.harness.**` |
| 所有 Protocol 不堆在 `shared/` | `enterprise_agent.shared.**` 中不得定义 Protocol / ABC（按类定义的基类判定，见下方 (b)） |
| 业务模块不直接创建底层 SDK 客户端 | 业务包不得 import 底层存储 SDK（PostgreSQL / Redis / RabbitMQ / Milvus / 对象存储 / 模型 SDK） |
| 不用 `create_all`、不引 Alembic | 源码与依赖声明中不得出现相应调用 / 依赖 |

**实现方式：AST 解析，不用字符串扫描。**

**（a）Import 依赖检查**

- 用 Python 标准库 `ast` 解析模块，得到**真实**的 import 关系（`import x` / `from x import y` / `from x.y import z`），再按**模块路径前缀**判定是否违规。
- **禁止简单文本 grep**：会误判 —— 注释里的 import、字符串字面量里的模块名、`__all__` 列表、同名子串（`runtime_extra` 命中 `runtime`）、文档字符串中的示例代码。
- **动态导入要显式登记**：静态分析看不到 `importlib.import_module(...)` 与 `getattr` 动态取模块。**这些位置必须在用例的显式白名单中列出**，让"静态分析看不到"变成"已登记、可评审"，**不得**以"扫描不到就算过"的方式掩盖。
- **`TYPE_CHECKING` 块中的 import 同样计入** —— 架构边界不因类型检查期而豁免（类型期耦合同样会造成分层渗透）。若某处确需豁免，**必须走确认流程**并在用例中显式登记理由，不得静默放行。
- **不引入 lint 插件**：本项用标准库 `ast` 自写即可，不新增依赖（§5.3）。是否改用现成 lint 插件属待确认项，见 §17。

**（b）`shared/` 下 Protocol / ABC 类定义的 AST 检查**

约束"所有 Protocol 不堆在 `shared/`"必须能被自动判定，而不是靠人读代码。判定方式同样是 **AST**，不用文本扫描：

- 遍历模块 AST 的 `ClassDef` 节点，读取其 **`bases`（基类列表）**，识别继承自以下基类的类定义：
  - `typing.Protocol` / `typing_extensions.Protocol`
  - `abc.ABC` / `collections.abc.ABC`
- 命中即判定为违规（在 `enterprise_agent.shared.**` 下的模块中出现即失败），并报出**文件路径 + 类名 + 基类来源**。
- **只看基类继承，不看注解**：普通类在注解里写 `x: SomeProtocol` **不算**违规；方法体内出现 `Protocol` 字样也不算。
- **同样禁止文本 grep**：会误判 —— docstring 里的示例代码、注释、以及只在注解里提到 `Protocol` 的普通类。
- **别名与间接继承**：若某处在 `shared/` 下用 `from typing import Protocol as P` 再 `class X(P)`，AST 层面基类是 `Name` 而非 `Attribute`，需**结合该文件的 import 绑定**解析别名后再判定；**间接继承**（`class X(SharedBase)`，而 `SharedBase` 在别处继承 `Protocol`）属**跨模块继承链**，本检查**不追踪**，记为**已知盲区**并在用例中显式说明，不静默放行。
- 该检查**不依赖运行时**，与 (a) 同属 `unit` 层的静态用例。
- **不引入第三方依赖**：全部用标准库 `ast` 实现（不新增依赖，§5.3）。是否改用现成 lint 插件属待确认项，见 §17。

这类检查**不依赖运行时**，属于 `unit` 层的**静态**用例，**必须**在 PR 门禁里跑 —— 它们是"架构红线"的自动化守卫。

### 9.9 Tool 配置快照与运行中 Task 的隔离（Tool 域）

与 `enterprise-tool-security` §2（Registry / 工具启停）保持一致。

**已确认的可断言原则**（基线 §12.2、`AGENTS.md` §5.4 / §6.3）：

| 原则 | 可测断言 |
|---|---|
| 配置快照不可变 | 快照生成后内容不被修改 |
| Task 创建时确定配置版本 | Task 持有的快照在其生命周期内**固定** |
| **运行中的 Task 不因后台配置修改而自动切换** | 发布新快照后，运行中 Task 使用的模型 / Prompt / 工具定义 / 启用状态**均不变化** |
| 工具启用状态取自**当前 Task 持有的快照** | 执行时读取的是快照中的启用状态，**不是后台最新配置** |
| 每次 Run 记录实际使用的配置修订 | Run 可追溯到其实际使用的配置修订 |
| 重试策略 | **默认沿用原 Task 快照**；仅在明确允许时才使用新快照（基线 §12.2） |

**普通配置发布 vs 紧急安全停用 —— 两者不可混谈**：

| 路径 | 已确认行为 | 测试断言 |
|---|---|---|
| **普通配置发布** | 走"配置发布 → 生成不可变 Config Snapshot → 新 Task 生效"；运行中 Task **不切换** | 上表全部断言 |
| **紧急安全停用** | **架构基线未定义**该机制、生效时机及其对在途 Task 的影响 | **不写断言** —— 见下 |

> **紧急安全停用**：架构基线**未定义**独立的实时停用开关，其生效时机与对在途 Task 的影响**尚未确认**（与 `enterprise-tool-security` 待确认第 15 项同源）。**测试 Skill 不得自行决定它对正在运行的 Task 是否立即生效、是否覆盖快照中的启用状态**，也**不得**据此写死任何断言。该项标记为待确认（§17），确认前只断言**已确认的普通配置发布路径**。

## 10. 改动类型 → 必跑测试集映射表

这是本 Skill 落地"最小充分测试集"的核心：**改了哪里，就跑哪里**。

**表中 `unit` / `integration` / `e2e` 是层标记**（决定 CI 阶段），`contract` / `security` 是**叠加的类别标记**（决定关注点）；一个用例按 §2.2 只能带一个层标记。

| 改动位置 | 必跑 |
|---|---|
| Tool Executor 权限校验 | `unit` + `security`（越权 / 参数篡改 / 身份伪造，纯逻辑判定）+ `unit` + `contract`（错误分类）+ `integration` + `security`（多租户数据面隔离） |
| Tool Definition / Registry | `unit` + `contract` + 工具快照与启用状态用例（§9.9） |
| Tool Adapter（REST / MCP） | `integration` + `contract`（错误码标准化、超时）+ `integration` + `security`（MCP 不可信数据） |
| Credential Resolver | `unit` + `security`（过期、哨兵值不外泄）+ `integration` + `security`（跨租户不可取用，需真实 PG） |
| Approval Manager | `unit` + `security`（参数冻结 / 篡改拒绝 / 恢复重校验）+ `integration`（拒绝 / 超时 / 取消持久化） |
| **配置发布 / Config Snapshot** | `unit` + `integration`（§9.9 全部已确认断言：快照不可变、运行中 Task 不切换、启用状态取自快照、重试沿用原快照） |
| Task / Run / Session 状态机 | `unit`（全部合法 + 非法迁移）+ `integration`（并发、幂等、终态聚合） |
| Lease / Heartbeat / Fencing Token | `integration`（过期写入被拒、续租失败即失去执行权） |
| Checkpoint Coordinator / 引用 | `integration`（引用缺失修复 / 悬空识别 / Resume 定位） |
| Event Manager / SSE | `integration`（`seq` 单调 + 唯一约束、断线补发不丢不重） |
| Scheduler / Recovery | `integration`（多 Scheduler 不重复恢复、超时任务恢复） |
| Outbox / 消息投递 | `integration`（同事务写入、补偿重投无重复副作用） |
| LangGraph 节点 / 路由 / State 结构 | `unit`（InMemorySaver）+ `integration`（PostgresSaver 持久化与 Resume） |
| Context Builder / Compressor / Pruner / Token | `unit`（纯逻辑） |
| Middleware | `unit` |
| 检索 / RRF / Milvus 适配 | `integration`（混合检索、过滤、幂等写、可见性延迟 —— §9.6 功能测试） |
| **RAG 检索参数 / 分词配置调整** | `integration`（§9.6 功能测试全量）+ `integration`（§9.7 评测 —— **评测集未建立时如实标注"未跑"**） |
| Embedding Adapter | `integration`（维度校验、批量部分失败不写入） |
| Object Storage Provider | `integration`（路径穿越、原子写、幂等、两 Provider 行为一致） |
| API 层 / Application Service | `integration`（进程内 ASGI 调用，见 §5.5）+ `integration` + `security`（鉴权、租户上下文注入） |
| 依赖升级 / `backend/pyproject.toml` 变更 | `unit` + `integration` **全量** |
| 数据库结构变更（版本化 SQL） | `integration` **全量** + 相关域用例 |
| 架构边界调整 | §9.8 静态检查 **全量** |

**未在上表出现的改动类型**：先按"改了哪一层"就近取该层用例；若确实无法归类，**跑该层全量**并说明理由。

**明确不触发的场景**：仅改文档、注释、README → 不跑后端测试。

## 11. 失败诊断与取证

### 11.1 失败报告纪律（硬约束）

`AGENTS.md` §6.4：**未实际执行的测试必须写"未跑"，不得写成"通过"。**

报告必须包含三部分：

1. **实际跑了什么** —— 命令 + 范围（哪些 marker / 哪些文件 / 多少条）
2. **结果如何** —— 通过 / 失败（失败给断言与堆栈要点）/ 跳过（给原因）
3. **没跑什么** —— 明确列出未跑的用例段及原因

**不允许**："测试全部通过"（当未全量执行时）、"覆盖充分"（无依据）、把跳过当通过。

### 11.2 取证保留

失败时**保留现场**，不自动清理：

| 保留物 | 用途 |
|---|---|
| 该测试的独立 PG Schema（**不删除**） | 直接查 Task / Run / Event / 审批 / Outbox 的实际行 |
| 相关 `agent_event` dump | 还原执行时间线与 `seq` 分配 |
| 失败测试的日志 | 定位异常上下文 |
| 测试使用的注入时钟当前值 / 脚本 | 复现时保持一致 |

**清理策略**（与 §6.1 的 Fixture 生命周期一致）：

- **不得无条件删除失败测试的 Schema** —— 删除以"测试成功"为前提。
- 保留时**必须输出** 隔离域名、测试节点 ID 与清理命令（**口令脱敏**），便于人工接管。
- **不得在下次测试启动时自动清空上一轮的失败现场**；清理只通过**显式命令**执行，且该命令**幂等**。
- 其他依赖的隔离资源（Redis 前缀、RabbitMQ Queue、Milvus Collection、对象存储 Bucket）同样遵循"失败即保留"，并在报告中列出去清理入口。

### 11.3 定位顺序

失败时按此顺序定位，**不要一上来就改断言**：

1. **是断言错了，还是实现错了？** —— 先看断言依据的规格来源（基线章节 / AGENTS.md / 专项 Skill）。规格没写的，**先确认再改**，不要自己拍板。
2. **是隔离串了，还是真缺陷？** —— 单独重跑该用例；再跑该测试类；再跑同层全量。**只在单跑时失败 = 隔离问题**；全量才失败 = 可能真缺陷。
3. **是环境问题吗？** —— compose 服务健康状态、版本不匹配、端口占用。
4. **是并发问题吗？** —— 用 `-p no:randomly` 之类的确定性选项固定顺序重跑；竞态用例需多次重复跑确认。
5. **修的是根因，不是症状** —— 禁止通过**放宽断言**让用例变绿。若断言确实写错，改断言并**说明依据**。

### 11.4 与既有工作流配合

| 场景 | 工具 |
|---|---|
| 测试失败要定位根因 | `/diagnosing-bugs` |
| 代码与测试一起评审 | `/code-review` |
| 按 TDD 写新功能 | `/tdd` —— **测试规范以本 Skill 为准** |

## 12. CI 门禁与覆盖率

### 12.1 流水线（GitHub Actions，五段）

**阶段由层标记决定**（§2.2）；类别标记（`contract` / `security`）**不决定阶段**，只决定关注点。

| 段 | 内容 | 层标记 | 外部依赖 | 触发 | 阻塞 PR |
|---|---|---|---|---|---|
| ① lint / typecheck | 静态检查 + 类型检查 | —— | 无 | 每次 push / PR | 是 |
| ② 无依赖阶段 | 纯逻辑用例 + 架构静态检查（§9.8） | `unit` | **无** | 每次 push / PR | 是 |
| ③ 依赖阶段 | 真实基础设施集成 | `integration` | **有**（compose 起服务） | 每次 push / PR | 是 |
| ④ e2e | 完整业务链路 | `e2e` | **有**（全部真实依赖 + Fake LLM） | main 分支 / 手动 | main 是，PR 否 |
| ⑤ load | 自写 asyncio 脚本，分档 | `load` | 有 | nightly / 手动 | **否** |

**`security` 与 `contract` 用例如何落到阶段**（解决"marker 与阶段矛盾"）：

| 用例类型 | 标记组合 | 落在哪一段 |
|---|---|---|
| 纯逻辑权限判定（策略函数、参数范围收窄、身份字段不被采信） | `unit` + `security` | **② 无依赖阶段** |
| 数据面隔离（跨租户读写被拒、事件 / 审计的 `tenant_id` 约束） | `integration` + `security` | **③ 依赖阶段** |
| 工具返回契约（`ToolResult` / `ToolError` 形状与错误分类） | `unit` + `contract`（无外部依赖时）或 `integration` + `contract`（需真实 Adapter 时） | 按其层标记落 ② 或 ③ |

**执行方式**：

**（a）按 CI 阶段执行 —— 门禁主路径**

| 阶段 | 命令 | 覆盖内容 | 前置条件 |
|---|---|---|---|
| ② 无依赖阶段 | `pytest -m unit` | 全部 unit 用例，**含**叠加 `contract` / `security` 标签的 unit 用例 | 无外部依赖 |
| ③ 依赖阶段 | `pytest -m integration` | 全部 integration 用例，**含**叠加 `contract` / `security` 标签的 integration 用例 | compose 已起且健康检查通过 |

**（b）按关注点单独执行 —— 调试 / 专项复核用，不是门禁主路径**

| 目的 | 命令 | 是否需要真实基础设施 |
|---|---|---|
| 只跑**纯逻辑**安全用例 | `pytest -m "unit and security"` | **否** —— 可在 ② 阶段直接执行 |
| 只跑**数据面隔离**安全用例 | `pytest -m "integration and security"` | **是** —— 必须先起 compose 并通过健康检查 |
| 只跑契约用例（纯逻辑部分） | `pytest -m "unit and contract"` | **否** |
| 只跑契约用例（需真实 Adapter 响应部分） | `pytest -m "integration and contract"` | **是** |
| **跨层**跑全部安全用例 | `pytest -m security` | **是** —— 见下 |

**关于 `pytest -m security`（重要）**：

- 该命令是**跨层选择器**，会**同时命中** `unit + security` 与 `integration + security` 两类用例。
- 因此**完整执行 `pytest -m security` 需要准备真实基础设施** —— 必须先起 compose 并通过健康检查，否则其中的 integration 部分会因缺少依赖而失败或被跳过。
- 若只想在**无依赖环境**下跑安全用例，**必须显式写** `pytest -m "unit and security"`，**不要**用 `pytest -m security` 代替。
- 同理，`pytest -m contract` 也是跨层命令；无依赖环境下应使用 `pytest -m "unit and contract"`。

**强制规则**：

- **load 永不阻塞 PR**（基线 §19 把压测放在 Phase 7）。
- ③ 段的 compose 失败要**明确报错**，不得静默跳过集成测试（静默跳过 = 门禁形同虚设）。
- ③ 段**必须包含**叠加了 `security` 的 integration 用例 —— 不得因它们"不是纯逻辑"而漏跑。
- 失败时**保留现场**（§11.2）并把取证产物作为 CI artifact 上传。

### 12.2 覆盖率

- 用 `pytest-cov` **采集并报告**。
- **第一阶段不设硬阈值** —— 项目当前无代码，**不存在真实基线**，此时拍数字只能是虚构。
- 先**建立基线**（记录首次报告值），随后**防止下降**。
- 覆盖率的**用途是找盲区，不是打分**。不为凑数字写无断言的用例。

### 12.3 回归

- **PR 门禁跑受影响的最小充分测试集**（§10 映射表）**+ §9.8 静态架构检查全量**。
- **main 分支跑 integration 全量 + e2e**。
- **nightly 跑 load + 检索效果评测**（评测集已就位时；未就位则如实标注"未跑"）。
- **RAG 功能测试（§9.6）不受评测集状态影响** —— 评测集未建立时，§9.6 仍按常规门禁执行；只有 §9.7 的效果评测记为"未跑"。
- **不跑"看起来完整"的全量回归** —— 跑之前先说明代价并征询（`AGENTS.md` §6.4 + 全局偏好）。

## 13. 开发工作流（按序执行）

1. **读基线与 `AGENTS.md`** —— 定位相关章节与已确认决策。
2. **确定分层与 marker** —— 这个用例属于哪一层（层标记），并决定是否叠加 `contract` / `security`（§2.2）。
3. **查对应专项 Skill** —— 测什么归专项 Skill（§3）。
4. **查 Mock 纪律** —— 哪些能替、哪些必须真实（§4）。
5. **设计数据** —— 用 Factory、确认隔离维度（§6）。
6. **写失败测试** —— 先红后绿。
7. **实现** —— 不超出本次范围。
8. **跑最小充分测试集** —— 按 §10 映射表确定范围；**如实记录跑了什么**（§11.1）。
9. **失败时按 §11.3 定位** —— 不放宽断言、不掩盖缺陷。
10. **架构红线自查** —— §9.8 静态检查必须过。
11. **代码审查** —— `/code-review`，并对照本 Skill 末尾自查清单。
12. **更新文档** —— 架构相关变更同步 `AGENTS.md` / `docs/architecture/` / `docs/adr/`。

## 14. 通用硬约束

1. **不允许**为了通过测试而**删除或弱化断言**；测试失败如实报告（`AGENTS.md` §6.4）。
2. **不允许**把"未跑的段"写成"通过"。
3. **不允许** mock 权限判定链、PG 约束行为、Redis Pub/Sub、RabbitMQ ACK/死信、Checkpointer（§4.2）。
4. **不允许**用 `sleep` 等真实超时 —— 一律注入时钟。
5. **不允许**用 SQLite 替代 PostgreSQL 做集成测试。
6. **不允许**在共享 Collection / 共享 Queue / 共享 Redis key 上做隔离与过滤测试。
7. **不允许**引入未审批的第三方依赖（§5.3 尚未确认清单）；已明确不采用的方案（§5.2）也不得绕道引入。
8. **不允许**用 `create_all` 改表、不擅自引入 Alembic；Schema 变更走版本化 SQL 脚本。
9. **不允许**修改 LangGraph Checkpointer 内部表结构。
10. **不允许**把真实凭据、真实员工信息、真实业务数据写进测试代码或测试数据（§6.4）。
11. **不允许**在测试中绕过 Tool Executor 直调工具，或绕过 Knowledge Retriever 直连 Milvus 做权限验证。
12. **不允许**在生产代码路径中嵌入测试断言逻辑（如把契约断言写进 Tool Executor 返回路径）。
13. **不允许**把"Registry 筛过的工具"当成授权结论 —— 契约与安全用例必须验证 Executor 仍会拒绝。
14. **核心业务逻辑 TDD**（`AGENTS.md` §6.4）。
15. **不得**把本 Skill 的待确认项写成既定设计；不得借测试之名改架构。
16. **不允许**无条件删除失败测试的 Schema / 隔离资源（§6.1、§11.2）。
17. **不允许**用简单文本扫描代替 AST 解析做架构约束判定（§9.8）；动态导入必须显式登记。
18. **不允许**以"评测集未建立"为由跳过 RAG 功能测试（§9.6）；也**不得**用功能测试通过宣称检索效果达标（§9.7）。
19. **不允许**擅自确定文档删除的清理机制、重试机制与清理时机（§9.6）；生命周期实现细节以 `enterprise-rag-development` 的最终确认为准。
20. **不允许**为"紧急安全停用"写死其对在途 Task 的行为断言（§9.9）—— 该机制尚未确认。
21. **不允许**让一个用例同时带多个层标记（§2.2）；类别标记只能叠加在层标记之上。
22. **不允许**把依赖真实 PostgreSQL 的 `security` 用例放进 ② 无依赖阶段执行（§12.1）。

## 15. 与其他 Skills 的协作

| Skill | 关系 |
|---|---|
| `enterprise-architecture` | 架构边界与依赖方向裁决。**架构约束测试（§9.8）的判定标准以它的边界清单为准**；测试设计结论必须过一遍它的边界清单。 |
| `agent-runtime-development` | Runtime 专项必测清单归它；**状态机、Lease、Fencing、Checkpoint、Event、Scheduler 的测试方法**由本 Skill 统一（§9.1、§9.2、§9.5）。 |
| `enterprise-tool-security` | 工具与安全专项必测清单归它；**Mock 纪律、契约套件、安全矩阵、配置快照隔离的组织方式**由本 Skill 统一（§4、§9.3、§9.4、§9.9）。**§9.9 与其 §2（Registry / 工具启停）保持一致。** |
| `enterprise-rag-development` | RAG 专项必测清单归它；**Milvus 集成策略、检索权限的功能测试、效果评测机制**由本 Skill 统一（§8、§9.6、§9.7）。**§9.6 的生命周期实现细节以其最终确认为准。** |
| `/tdd` | 测试驱动实现。**测试规范以本 Skill 为准**。 |
| `/code-review` | 代码审查；评审测试时对照本 Skill 自查清单。 |
| `/diagnosing-bugs` | 测试失败的根因定位（§11.3 的配套流程）。 |
| `/grill-with-docs` | 需求澄清与领域建模。 |
| `/to-spec` / `/to-tickets` | 产出规格、拆分任务。 |

推荐组合：模糊需求 → `/grill-with-docs` → `/to-spec` → `/to-tickets` → 实现时用本 Skill 约束 + `/tdd` → 交付前 `/code-review`。

## 16. 交付前自查清单

- [ ] 用例分层正确（§2.3 判定），**层标记唯一**、类别标记按需叠加（§2.2）。
- [ ] 需要真实 PG 的 `security` 用例**未被误放进** ② 无依赖阶段（§12.1）。
- [ ] **未 mock** 权限判定链 / PG 约束 / Redis Pub/Sub / RabbitMQ ACK/死信 / Checkpointer。
- [ ] Mock 只用在白名单边界内；**未用 `mock.patch` 打桩被测逻辑本身**。
- [ ] 超时相关用例**用注入时钟**，无 `sleep`。
- [ ] 每个测试在**独立隔离域 / Queue / Collection / Bucket** 中运行，隔离维度正确。
- [ ] **成功测试正常清理**；**失败测试（含 setup 阶段失败）保留现场**且输出了隔离域名与脱敏清理命令（§6.1、§11.2）。
- [ ] 数据用 **Factory** 构造；敏感信息用**哨兵值**；无真实凭据与真实业务数据。
- [ ] **未跑**的段如实写"未跑"；跑了什么、结果如何、没跑什么都写清楚。
- [ ] 契约套件**从 Registry 遍历**全部已注册工具，新工具自动受测。
- [ ] 状态机用例**覆盖了非法迁移**并断言抛异常。
- [ ] 并发用例用真并发（`asyncio.gather`），不是顺序调用假装。
- [ ] 故障窗口清单（§9.5）逐条有对应用例。
- [ ] 权限 / 篡改 / 审批绕过 / 身份伪造 / 凭据脱敏用例已写并通过。
- [ ] 未授权内容**未进入** Prompt / State / Checkpoint / AgentEvent / Trace / 日志。
- [ ] RAG **功能测试**（§9.6）已执行；效果评测（§9.7）未跑时如实标注，未以功能测试通过冒充效果达标。
- [ ] 文档生命周期用例**只断言结果性不变量**，未预设清理机制 / 时机 / 重试策略（§9.6）。
- [ ] 配置快照隔离用例（§9.9）只覆盖**已确认的普通配置发布路径**；未对紧急停用写死行为断言。
- [ ] 架构静态检查（§9.8）已跑且通过；**用 AST 解析**，动态导入**已显式登记**。
- [ ] **未引入**未审批依赖；**未用** `create_all` / Alembic；**未改** Checkpointer 表结构。
- [ ] 本次跑的测试范围与 §10 映射表一致；若超出，说明了理由。
- [ ] **未把待确认项写成既定设计**。

## 17. 尚未明确的技术问题（待确认，不得自行拍板）

以下为架构基线与本项目资料未规定、需在实施前由用户决策的点。**确认前按"标记待确认"处理，不写入既定设计**：

1. **测试环境凭据与配置来源** —— 测试专用 `.env` 的命名、加载方式、凭据是否入仓库（用占位值）均未定义。
2. **测试专用 compose 的服务集合与镜像版本锁定** —— 尤其 Milvus / MinIO 的版本；版本漂移会导致"本地过、CI 挂"。
3. **测试环境 Schema 的应用方式** —— 版本化 SQL 脚本顺序执行 / 只跑 `scripts/init_db.sql` / 维护测试专用 DDL；基线 §13.8 只禁 Alembic，未规定测试侧如何同步最新 Schema。
4. **LangGraph Checkpointer 的测试隔离方式** —— 基线 §5.3 禁改其内部表结构，测试间如何互不污染（独立 Schema / 独立库 / 测试后清理）未定义。
5. **Fake LLM Adapter 的归属** —— 做成 Integration Layer 正式实现，还是仅 `backend/tests/` 内替身（影响其是否算生产代码、是否需随生产包发布）。
6. **安全测试矩阵的组织形式** —— 已定用 `security` 类别标记 + 统一命名组织（§2.2）；**是否另建 `backend/tests/security/` 目录**（会偏离基线 §18 的四目录）仍未确认。
7. **评测集的标注规范、规模与验收阈值** —— 与 `enterprise-rag-development` 待确认第 32 / 33 项同源；**不得自行编造评测集当验收线**，也不得因此跳过 §9.6 的功能测试。
8. **覆盖率基线的记录方式与存放位置** —— 仓库文件 / CI artifact / 第三方服务；以及"防止下降"的比较基准如何存。
9. **SSE 断线重连与 `Last-Event-ID` 补发的覆盖层级** —— 已定为 `integration` 层；e2e 是否再覆盖一遍（避免重复又避免漏）。
10. **load 测试的档位与目标指标** —— 基线 §19 把 100～1000 用户规模压测放在 Phase 7；分档数值与验收线未定义。
11. **HTTP 测试客户端的具体包名与版本** —— §5.5 已定"进程内 ASGI 调用"的形态与"只用 httpx 家族客户端"的范围，但**具体包名**（`httpx` 或其后续包）取决于工程锁定的 starlette / fastapi 版本，须在工程初始化时落定。
12. **静态架构检查是否引入 lint 插件** —— §9.8 已定"用标准库 `ast` 自写、不引新依赖"；是否改用现成 lint 插件仍属待确认（走 §5.3 审批）。
13. **文档删除的清理机制 / 时机 / 重试策略** —— §9.6 已定"只断言结果性不变量"；具体实现机制由 `enterprise-rag-development` 最终确认（其待确认第 12 / 14 项），测试侧**不预设**。
14. **紧急安全停用对在途 Task 的影响** —— §9.9 已定"不写死断言"；该机制本身基线未定义（与 `enterprise-tool-security` 待确认第 15 项同源），须由用户决策。
15. **`GLOSSARY.md` 与 `docs/adr/` 是否建立** —— 仓库根目录 `GLOSSARY.md` 与 `docs/adr/` 目前**尚未创建**（`AGENTS.md` §8）；是否随本 Skill 一并建立，以及哪些测试决策值得落 ADR。
