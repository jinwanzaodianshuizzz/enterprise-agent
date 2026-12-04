# Enterprise Agent V2.0

## 1. 项目定位

Enterprise Agent 是面向**企业内部员工及外部企业客户**的通用智能助手应用。

通过统一的自然语言入口，连接企业 OA、ERP、CRM、财务、资金管理、工单系统及企业知识库。

**这不是多 Agent 开发平台。** 系统只有一个固定的 Enterprise Agent，由配置驱动其运行行为，不提供 Agent 创建、注册、编排、管理能力。

核心能力：企业制度与知识问答、业务数据查询、多系统信息汇总、业务流程辅助办理、操作指令生成执行、多步骤任务规划、企业文档检索分析、基于企业权限体系的安全操作。

设计基线文档：`Enterprise Agent V2.0 架构与实现设计文档.md`（仓库根目录）。该文档继续作为正式架构基线，**不得移动、删除或重命名**；本文件是其工程规范的补充细化，二者冲突时以架构基线文档为准并显式提出。

## 2. 核心技术栈

| 模块 | 技术 |
|---|---|
| 语言 | Python 3.11+ |
| API | FastAPI |
| Agent 编排 | LangGraph |
| LLM 集成 | LangChain |
| 数据校验 | Pydantic |
| ORM | SQLAlchemy Async |
| 主数据库 | PostgreSQL |
| Checkpointer | LangGraph Postgres Checkpointer |
| 消息队列 | RabbitMQ |
| 缓存 | Redis |
| 向量数据库 | Milvus |
| Embedding | Ollama + Qwen3-Embedding |
| Sparse 检索 | Milvus BM25 Function |
| 排序融合 | RRF |
| 文档解析 | MinerU |
| 对象存储 | MinIO / S3（可选本地存储 Provider） |
| 工具协议 | REST + MCP |
| 可观测性 | Langfuse（+ 生产化阶段 Prometheus / Grafana） |
| 前端 | Vue 3 + TypeScript + Element Plus |
| 部署 | Docker Compose |

第一阶段不引入：独立 Reranker、Elasticsearch、额外消息队列/缓存系统、Kubernetes、多 Agent 平台、任意 Python 代码执行、浏览器自动化、复杂知识图谱、大规模微服务拆分。

## 3. 分层架构

五层架构，依赖方向自上而下，禁止跨层访问内部实现。

```
Application Layer      API Gateway / Authentication / Tenant Context / SSE Gateway / Admin API
      ↓
Agent Harness Layer    Agent Engine / LangGraph Executor / Context / Middleware / Tool Registry+Executor / Knowledge / Approval
      ↓
Agent Runtime Layer    Session / Task / Run / Event / Checkpoint Coordinator / Scheduler / Lease / Worker Pool
      ↓
Integration Layer      REST / MCP / LLM / Embedding / Milvus / Storage / Credential
      ↓
Infrastructure Layer   PostgreSQL / Redis / RabbitMQ / Milvus / MinIO / Langfuse
```

各层边界：

- **Application Layer**：所有外部请求接入。Web 前端、Python SDK、外部业务系统统一经 Application Service 访问核心能力。不允许不同入口重复实现 Session、Task、权限规则。
- **Agent Harness Layer**：智能执行层。负责 LangGraph Executor 图执行、上下文构建与压缩、模型调用与路由、工具发现与执行、知识检索、审批控制、Middleware 横切治理。**不负责** HTTP 接入、登录认证、Session 持久化、Task 调度、Worker 生命周期、RabbitMQ 消费管理。
- **Agent Runtime Layer**：可靠运行层。负责任务生命周期、并发调度、状态持久化、Worker 管理、执行恢复。**不参与 LLM 推理逻辑，不实现业务工具。** Harness 与 Runtime 之间通过 `runtime/ports/` 的窄接口交互，详见 §5.9。
- **Integration Layer**：屏蔽外部协议和 SDK 差异。禁止在业务 Node 中直接创建不同供应商的 SDK 客户端。
- **Infrastructure Layer**：基础设施访问。

**Agent Worker 是跨层边界上的宿主进程**，不属于任何单一层：它承担 Runtime 相关职责（任务领取、Lease、Heartbeat、状态更新、ACK），并在内部装配并调用 Harness 的 Agent Engine。Agent Engine 的执行逻辑属于 Harness。**不得把 Worker 与 Harness 的组合关系描述成 Runtime 反向依赖 Harness。** 详见 §5.9。

## 4. 核心架构约束

以下为不可违反的红线。

1. **Agent Engine 与 Runtime 分离**：Agent 负责智能执行与任务决策；Runtime 负责任务生命周期、并发调度、状态持久化、Worker 管理、执行恢复。Engine 不直接更新 Task 状态、不直接 ACK RabbitMQ 消息。
2. **LangGraph Executor 与 Harness 分离**：LangGraph 只负责图执行；Harness 负责组织上下文、模型、工具、知识检索、安全治理。统一称 `LangGraph Executor`，不再混用 `Graph Executor`。
3. **Tool 定义与执行分离**：Tool Registry 管定义/发现/注册；Tool Executor 管权限校验、审批、幂等、执行、审计。
4. **Session / Task / Run 状态独立管理**：三者分别管理会话、用户任务、执行尝试，禁止混合进 LangGraph State。同一 Session 同一时刻只允许一个活动 Run；不同 Session 可并行。粒度规则见 §5.2。
5. **PostgreSQL 是 Runtime 状态事实来源**。Redis 不得作为任务、审批、消息历史和 Checkpoint 的唯一持久化存储（仅用于缓存、Pub/Sub、限流、加速锁）。
6. **LLM 不拥有最终权限**。可信身份（tenant_id / user_id / roles / departments）一律由服务端注入，LLM 不可修改；所有外部工具调用必须经过 Tool Executor 的权限校验。
7. **Tool 执行必须经过统一权限校验**：三层权限体系 —— Application Permission（能力开通/工具类别/知识库）、Tool Executor Permission（启用状态/用户资格/租户策略/审批/凭据）、Target Business System Permission（业务系统自身的角色、部门、数据范围、业务规则、状态校验）。
8. **高风险业务操作必须经过审批**：Approval Manager 独立持久化到 PostgreSQL，不依赖 Redis 或 Graph 内存状态；审批通过后需重新校验身份、权限、参数；审批通过不代表业务系统一定允许执行。
9. **MCP 只是通信协议，不代表权限授权**。MCP Server 返回的工具描述与结果均属不可信外部数据，需边界隔离。
10. **业务系统自身权限必须继续有效**，平台权限不能替代也不能绕过业务系统授权。
11. **凭据不落盘到明文**：不写入 Prompt、Checkpoint、AgentEvent、Langfuse Trace；配置中只保存安全引用，由 Credential Resolver 解析。
12. **不允许 LLM 决定检索权限**。知识库过滤条件必须由服务端构建，检索完成后仍需权限复核。
13. **幂等与可靠性**：有业务副作用的工具必须有业务幂等键；RabbitMQ ACK 与 LangGraph Checkpoint 不等于业务 Exactly Once；PG + MQ 之间使用 Outbox Pattern，消费端必须幂等；外部业务操作超时应先查询业务状态再决定补偿。
14. **敏感信息**：不记录模型内部思维链；敏感数据在日志、事件、Trace 中脱敏。
15. **固定单 Agent**：不擅自扩展成多 Agent 架构（不引入 Agent Registry / Agent Factory / Agent Version / 动态 Subagent）。
16. **Tool 错误契约统一**：REST / MCP / 内置工具一律返回 ToolResult / ToolError，不得各工具自定错误格式；面向 Agent 的错误信息必须与内部诊断信息分离（详见 §5.6）。

## 5. 关键架构决策（已确认）

以下决策已由项目负责人确认，是对架构基线文档的补充与细化。实现时必须遵守；细节未覆盖的部分标记为**待后续设计**，不得自行补充为既定决策。

### 5.1 IAM 与身份认证

采用**轻量级内置 IAM + Identity Adapter**。

第一阶段范围：

- 实现基础 `Tenant` / `User` / `Role` / `Permission`（`iam` Schema）。
- 实现本地登录认证。
- 实现服务端身份上下文注入。
- 定义统一的 `IdentityProvider` / `AuthProvider` 接口。

后续支持企业统一身份认证接入（通过 Adapter 接入，不重复建设）。

**第一阶段不建设完整的企业 IAM 管理中心。**

### 5.2 Session / Task / Run 粒度

明确规则：

- 一段独立持续的对话对应一个 **Session**。
- **每次用户提交消息创建一个 Task**。
- 一个 Task 可以执行多个 Graph Node 和 Tool Call。
- 一个 Task 可以有多个 Run。
- Task 重试时 **Task ID 不变，创建新的 Run，`attempt` 递增**。
- 同一个 Session 同一时间最多只能有一个活动 Run。
- 不同 Session 可以并行执行。

示例：

```
Session A
├── Task 001：查询付款记录
│   └── Run 001
├── Task 002：筛选失败记录
│   └── Run 001
└── Task 003：统计失败金额
    ├── Run 001
    └── Run 002（重试）
```

### 5.3 Checkpoint 管理

**保留 `runtime.execution_checkpoint_ref` 表。** 职责边界：

- LangGraph Postgres Checkpointer 负责实际 Graph State 的持久化。
- `execution_checkpoint_ref` 负责记录 **Run 与 Checkpoint 的关联信息及执行元数据**。
- **不重复保存 Graph State。**
- **不直接修改 LangGraph Checkpointer 内部表结构。**
- 由 Runtime 的 **Checkpoint Coordinator** 负责引用维护、查询与恢复协调。
- **Worker 不直接操作 `execution_checkpoint_ref`**，只通过 Runtime 受控接口间接生效。
- Checkpointer 已写入但引用缺失时，由 Runtime 恢复流程**修复引用**；引用存在但 Checkpointer 实际状态不存在时，由 Runtime 恢复流程**识别并处理**。
- 恢复时**以 Checkpointer 中实际可用的状态为准**，允许修复引用元数据。

### 5.4 配置管理

运行时配置以 **PostgreSQL 为事实来源**，采用以下表（与基线 §13.3 一致，共 12 张，见 ADR-0005）：

`app.agent_config`、`app.config_revision`、`app.config_snapshot`、`app.model_provider`、`app.model_config`、`app.prompt_template`、`app.tool_definition`、`app.tool_revision`、`app.tool_permission`、`app.skill_definition`、`app.knowledge_base`、`app.knowledge_permission`

规则：

- 配置发布后生成**不可变 Config Snapshot**。
- 运行中的 Task **不因后台配置修改而自动切换配置**。
- **YAML 仅用于初始化默认配置**，不作为运行时配置的唯一来源。
- Prompt 模板支持 `language` 字段和默认语言回退。
- 凭据只保存安全引用，不保存明文 API Key。

### 5.5 审批体系

- 审批人**复用 IAM 用户和角色体系**，不独立建设审批身份系统。
- 审批策略支持：租户维度、风险等级、审批角色、指定审批用户、审批超时时间。
- 默认审批有效期 **24 小时**，且**必须可配置**（见 ADR-0008）。
- 审批后必须**重新校验身份、权限和业务参数**。

前端节奏：

- Phase 1 **不开发审批 UI**。
- Phase 4 实现**最小审批待办页面**。
- Phase 6 整合到管理后台。

### 5.6 Tool 错误标准化

REST、MCP、内置工具统一使用 **ToolResult / ToolError** 契约。

`ToolResult` 至少包含：`success`、`data`、`error`、`metadata`。

`ToolError` 至少包含：`code`、`category`、`message`、`retryable`、`details`。

统一错误分类（枚举）：

`VALIDATION_ERROR` / `AUTHENTICATION_ERROR` / `PERMISSION_DENIED` / `APPROVAL_REQUIRED` / `RESOURCE_NOT_FOUND` / `RATE_LIMITED` / `TIMEOUT` / `UPSTREAM_ERROR` / `INTERNAL_ERROR`

约束：

- 工具错误需**区分面向 Agent 的安全错误信息与内部诊断信息**。
- **不得将密钥、敏感请求头和内部堆栈直接返回给 LLM。**
- 重试策略**必须考虑工具的幂等性**。

### 5.7 前端开发范围

Phase 1 **增加最小可用聊天前端**（Vue 3 + TypeScript + Element Plus），第一阶段只实现：

- 登录
- 会话列表
- 新建会话
- 消息发送
- SSE 流式接收
- Markdown 消息渲染
- 中断生成
- 基础错误展示

Phase 1 **不开发完整管理后台**；完整管理后台仍属 Phase 6。

### 5.8 文档管理原则

- 现有《Enterprise Agent V2.0 架构与实现设计文档》（`Enterprise Agent V2.0 架构与实现设计文档.md`，仓库根目录）继续作为正式架构基线，**暂不移动、删除或重命名**。
- 后续文档分工：

| 目录 | 职责 |
|---|---|
| `docs/architecture` | 整体架构及模块设计 |
| `docs/adr` | 架构决策记录 |
| `docs/development` | 开发计划和验收标准 |
| `docs/database` | 数据库设计文档 |
| `docs/api` | 对外 API 契约文档 |
| `docs/agents` | Skills 工作流配置 |

- 本次**不要求补齐全部 ADR**，只需遵循上述分工原则。

### 5.9 AgentEngine 执行契约与 Engine → Runtime 边界

**Runtime Ports**

- Runtime 窄接口统一定义在 `backend/src/enterprise_agent/runtime/ports/`，由 **Runtime 提供实现**。
- **Harness 依赖 Runtime Ports**，不允许 Runtime 反向依赖 Harness。
- `shared/` 只放真正跨层通用的基础类型，**不作为所有 Protocol 的默认存放位置**。
- **Worker 在组合层完成 Runtime 与 Harness 的依赖注入**。

**AgentEngine 执行契约**

统一区分三个对象，不得混用：

| 对象 | 含义 | 第一阶段字段 |
|---|---|---|
| `ExecutionContext` | 可信业务执行上下文 | `tenant_id`、`user_id`、`session_id`、`task_id`、`run_id`、`roles`、`permissions`、`request_id`、`conversation_metadata` |
| `ConfigSnapshot` | 本次执行使用的不可变配置快照 | 本次执行所需的模型、Prompt、Tool 等配置引用及配置内容 |
| `RuntimeExecutionContext` | 运行时标识 | `task_id`、`run_id`、`attempt`、`fencing_token` |

约束：

- 身份信息由服务端认证和授权流程注入，**不信任前端或 LLM 自行提供的身份信息**。
- **不传递 ORM 对象、数据库 Session 或完整用户实体**。
- Tenant 配额、并发限制、速率限制由 Runtime 负责，**不放入 `ExecutionContext`**。
- 执行期间**不得因后台配置更新而自动切换快照**。

**Fencing Token**

- Runtime 负责 `fencing_token` 的**生成、管理、续租和校验**。
- Harness 只**携带并传递** `fencing_token`，不管理 Lease 和 Heartbeat。
- Runtime 提供的事件发布、Checkpoint 等受控接口在必要时**校验 `fencing_token`**。
- **过期 Worker 不得继续写入 Runtime 状态或产生有效的执行副作用。**

**Checkpoint**

职责划分详见 §5.3。

**Agent Worker 定位**

- Agent Worker 是**跨层边界上的宿主进程**：承担 Runtime 相关职责（任务领取、Lease、Heartbeat、状态更新、ACK），并在内部装配并调用 Harness 的 Agent Engine。
- Agent Engine 和 LangGraph Executor 的业务执行逻辑属于 Harness。
- **不得把 Worker 与 Harness 的组合关系描述成 Runtime 反向依赖 Harness。**

---

## 6. 工程开发规范

### 6.1 通用

- 遵循 SOLID 与清晰的模块边界；不为了抽象而抽象，不为预留扩展提前实现不需要的复杂功能。
- 优先采用成熟、开源、可维护的技术；不随意更换已确定的核心技术栈；不随意增加第三方依赖（新增依赖需说明理由与替代方案）。
- 跨层只通过明确接口交互，不跨层直接访问其他模块内部实现。
- **不允许在 API 层直接编写 Agent 业务逻辑**；API 层只做校验、鉴权、编排调用与响应转换。
- **不允许 Worker 绕过 Runtime 直接修改业务状态**；所有状态变化经统一状态转换服务。
- 禁止在业务代码中硬编码模型厂商 SDK、向量库客户端或 HTTP 客户端，统一走 Integration Layer Adapter。
- 代码注释默认中文，跟随所在模块既有风格。
- 所有新增模块必须提供明确接口、异常处理和测试。

### 6.2 数据库

- Schema 划分：`iam` / `app` / `runtime` / `approval` / `knowledge`。LangGraph Checkpointer 使用独立 Schema 或独立数据库连接配置，**不直接修改 Checkpointer 内部表结构**。
- `iam`：轻量内置身份表（`tenant` / `user` / `role` / `permission` / `user_role` / `role_permission` / `user_department`），详见 §5.1。
- `app`：配置事实来源（`agent_config` / `config_revision` / `config_snapshot` / `model_config` / `prompt_template` / `tool_definition` 等），详见 §5.4。
- `runtime.execution_checkpoint_ref`：只存 Run 与 Checkpoint 的关联及执行元数据，**不存 Graph State**，详见 §5.3。
- 变更通过**版本化 SQL 脚本**管理（`scripts/init_db.sql` 及后续版本化脚本）。
- **不使用 SQLAlchemy `create_all` 修改已有数据库表结构**；生产环境禁止自动建表与未审查的删表/改字段。
- **开发阶段不使用 Alembic 或其他迁移框架**；Alembic 的引入需单独决策，不作为默认路径（见 ADR-0006）。
- 关键约束：`(task_id, attempt)` 唯一、`(task_id, seq)` 唯一、`thread_id` 唯一、Worker Lease 使用 fencing_token、审批请求必须关联 Task/Run/Tool Call、工具执行记录带业务幂等键、Outbox 事件有唯一事件 ID、租户业务数据带 tenant_id。
- 多租户隔离后续可引入 PostgreSQL RLS 强化。

### 6.3 Agent 开发规范

- LangGraph Executor：只负责图编排与 Graph State 的 Checkpoint 持久化。
- Agent Harness：负责上下文（Context Builder / Token Estimator / Compressor / Pruner）、Middleware、模型路由、工具调用、知识检索、审批接入。
- Agent Runtime：负责任务生命周期、调度、Worker Pool、Lease/Heartbeat/Fencing Token、Recovery、Event Manager、Checkpoint 引用管理、Scheduler。
- LangGraph Executor 必须设置上限：最大迭代次数、最大工具调用次数、单次模型调用超时、总任务执行超时、最大上下文 Token、最大工具结果长度。
- 工具必须通过统一 **Tool Registry** 注册（元数据、JSON Schema、启用状态、风险等级、授权范围）；**Tool Executor** 统一处理权限、审批、凭证解析、幂等、超时、审计。
- 不允许执行任意 Python 代码、不允许动态加载不可信代码、不允许 Skill 拥有独立权限。
- 工具类型仅限：Built-in / REST / MCP / Knowledge / Async（长耗时异步工具进 Tool Worker Pool）。
- 配置快照不可变：Task 创建时确定本次执行使用的配置版本，Run 执行期间不因后台配置修改而切换；每次 Run 记录实际使用的配置修订。

### 6.4 测试规范

- 核心业务逻辑采用 **TDD**。
- 优先编写单元测试；数据库、Redis、RabbitMQ 等基础设施需要集成测试。
- Runtime 必须覆盖并发、幂等、故障恢复场景。
- 权限与审批必须覆盖安全测试（越权、参数篡改、审批绕过、身份伪造）。
- 提交前必须执行与本次改动直接相关的最小充分测试集；改动面大、跨模块或发布前才跑全量，且需先说明代价。
- 报告中未实际执行的测试必须写明"未跑"，不得写成"通过"。

## 7. 项目结构（规划）

```text
enterprise-agent/
├── backend/                     后端工程（Python，见 ADR-0013）
│   ├── pyproject.toml
│   ├── .env.example             应用进程配置模板（EA_* 前缀；不加载 .env 文件）
│   ├── apps/          api / agent_worker / tool_worker / rag_worker / scheduler / maintenance_worker
│   ├── src/enterprise_agent/
│   │   ├── application/  api / services / dto
│   │   ├── harness/      engine / graph / state / context / middleware / models / tools / knowledge / approval / skills / memory
│   │   ├── runtime/      ports / session / task / run / worker / scheduler / lease / recovery / checkpoint / event
│   │   ├── integration/  llm / embedding / rest / mcp / milvus / storage / credential
│   │   ├── infrastructure/ config / database / redis / rabbitmq / logging / observability / redaction
│   │   └── shared/       enums / exceptions / schemas / utils
│   └── tests/         unit / integration / e2e / load
├── frontend/        Vue 3 + TypeScript + Element Plus（Phase 1 最小聊天前端）
├── scripts/         init_db.sql / seed_data.py / startup/
├── deploy/          docker / compose / nginx
└── docs/            architecture / adr / development / database / api / agents
```

后端工程位于 `backend/`，包根为 `backend/src/enterprise_agent/`，导入路径仍为 `enterprise_agent.*`。
`maintenance_worker` 入口对应基线 §9.3 的 Maintenance Worker Pool，Phase 2 创建（见 ADR-0012）。

**Phase 0.4B 已落地（FastAPI 应用骨架）**：`application/api/`（应用工厂、错误信封、
中间件、健康探针）、`infrastructure/config/`（进程级 `Settings`）、
`infrastructure/logging/`（统一日志）、`shared/enums/` 与 `shared/exceptions/`
（统一错误分类与异常基类）。**lifespan 不建立任何外部连接** —— 外部资源一律按需连接。
探针规范路径：`/health/live` 与 `/health/ready`（`/healthz`、`/readyz` 为弃用别名，
见 ADR-0021 D1）。HTTP 错误信封契约见 [`docs/api/http-error-envelope.md`](docs/api/http-error-envelope.md)
（信封含可选 `details` 字段，ADR-0021 D2）。

**Phase 0.5B 已落地（数据库访问基础层）**：`infrastructure/database/`（异步引擎、
会话工厂、显式事务边界、连接池资源）、`shared/utils/`（UUIDv7 唯一入口 `new_uuid7()`）。
连接池登记在 lifespan 上但**启动期不主动建连**（惰性）；生产环境缺 `EA_DATABASE_URL`
直接拒绝启动。写路径走 `transaction()`，读路径走 `read_session()`（**绝不隐式提交**）。
本阶段**不建 ORM 模型集** —— 只映射业务实际触碰的表（见 ADR-0022）。

**Phase 0.5C-01 已落地（ORM 映射基线、业务层 Repository 与数据库测试守卫）**：
`infrastructure/database/orm.py`（声明式 `Base`、公共列 Mixin、约束显式命名辅助）、
首批 13 张表的 ORM 模型（`runtime/` 8 张 + `application/iam/` 2 张 + `application/config/` 3 张）、
业务层 Repository（`runtime/<子包>/repository.py`、`application/iam/repository.py`）、
`application/orm_registry.py`（**显式导入清单**式的模型装配入口）、
`application/api/deps.py`（`get_session_factory` 只交出会话工厂、**不开会话**）、
`apps/assembly.py`（组合层装配辅助 `DatabaseSessionProvider`）。
**约束显式命名**（不依赖 `naming_convention`）；**全部业务表共享同一份 `MetaData`**，
跨 Schema 外键用字符串形式声明。Repository **不开事务、不提交、不吞异常、不返回 ORM 对象**；
并发写走条件更新并断言受影响行数。测试资产：`tests/integration/database/orm_fixtures.py`
（快路径 `db_engine`/`db_session` + 独立库 `initialized_database`）、
`orm_guard.py`（ORM ↔ DDL 混合比对守卫）、`tests/unit/test_orm_guard.py`、
`tests/unit/test_architecture_imports.py`（**基于 `ast`** 的架构守卫：
驱动直连 / 层级违规 / `create_all` / Alembic / 动态导入白名单）、
`tests/unit/test_repository_contract.py`（**基于 `ast`** 的仓储契约守卫：
无 `commit()`/`rollback()`、不吞异常、返回注解不得是 ORM 模型、不持有连接）。
**未落地**（DDL 41 张，**ORM 只映射 13 张**，未映射 28 张）：
`approval.*` 4 张、`knowledge.*` 7 张、`app.*` 8 张（`model_provider` /
`tool_definition` / `model_config` / `prompt_template` / `tool_revision` /
`knowledge_base` / `knowledge_permission` / `tool_permission` —— `app.*` **并非全部落地**）、
`iam.*` 5 张（`permission` / `role` / `role_permission` / `user_role` / `user_department`）、
`runtime.*` 4 张（`agent_message` / `agent_task_context` / **`session_lock`** /
`tool_execution` —— 其中 `session_lock` 是 Session 互斥的关键表，**Phase 2 前需补**）；
另：Worker 进程入口（`apps/agent_worker/` 等，仅有 docstring）、
RabbitMQ / Milvus 客户端。
表结构变更的唯一路径仍是**版本化 SQL 脚本**（ADR-0006 / ADR-0023 D13）。

**Phase 0.5D-01 已落地（Redis 客户端与基础访问能力）**：
`infrastructure/redis/client.py`（URL 解析、连接池与客户端创建）、
`infrastructure/redis/resource.py`（`RedisResource`，与 `DatabaseResource` 同构）、
`application/api/deps.py`（`get_redis_resource` /
`get_redis_client`）、`app.state.redis`。
**（Phase 0.6-01 起，`build_resources()` / `find_redis_resource()` 已随编排器
下沉到 `infrastructure/resource_sets.py`，`application/api/lifespan.py` 已删除。）**
配置项：`EA_REDIS_URL`（`SecretStr`，**留空 = 未启用**）+
`EA_REDIS_MAX_CONNECTIONS` / `EA_REDIS_SOCKET_CONNECT_TIMEOUT` /
`EA_REDIS_SOCKET_TIMEOUT` / `EA_REDIS_HEALTH_CHECK_INTERVAL`。
**惰性连接**（构造不建 TCP 连接）；**Redis 不是事实来源** —— 生产环境
**不强制**配置；**Redis 不纳入 readiness 判定，绝不影响 liveness**。
访问面**只有**原生 `redis.asyncio.Redis` 客户端与 `ping()` —— 不封装
Key-Value 读写、不建缓存框架。Redis SDK 的 import **只允许**出现在
`infrastructure/redis/**`（架构守卫**规则五**按顶层包名前缀匹配，覆盖
**全部**被扫描位置：业务包 / `shared/` / 其它基础设施子包 / 组合层）；
业务层需要标注客户端类型时**经基础设施层**引用。**依赖不可用落 503**
（`DependencyUnavailableError`）而非 500 —— Redis 生产不强制配置，
「未启用」是部署形态而非代码缺陷。测试资产：`compose.test.yaml` 的
`redis-test` 实例（tmpfs、端口 16379、独立一次性口令）、
`tests/integration/redis/`（逐用例 key 前缀、`SCAN` 清理、失败留痕）。
**未落地**：Redis 的任何业务语义（缓存策略 / Pub/Sub 封装 / Stream / 限流）、
RabbitMQ / Milvus / MinIO 客户端。详见 ADR-0024。

**Phase 0.5E-01 已落地（统一请求上下文与中间件）**：
`shared/request_context.py`（`RequestContext` 冻结数据类 + `ContextVar` 持有者；
字段集合是契约，恰为 `request_id` / `method` / `path` / `client_host`，**不承载**
请求头 / 请求体 / query string / Cookie / 用户身份 / 租户）、`shared/exceptions/logging_markers.py`
（异常「已被应用层记录」跨层标记）、`infrastructure/logging/request_id.py`
（`RequestIdFilter`：记录**缺** `request_id` 时补写当前上下文，**不覆盖**既有
`extra=` 显式值，无上下文时**不写空值**）、`infrastructure/logging/already_logged.py`
（`AlreadyLoggedExceptionFilter`：丢弃应用层已记录过的那条 uvicorn 重复异常记录，
**未经过错误边界的异常照常保留**）、`application/api/middleware.py`
（`RequestContextMiddleware` 建立 / 双写 / 清理上下文 —— `scope["state"]` 与
`ContextVar` 同源同值；ID 生成切 `new_uuid7()`；非法 / 超长 / **含空白**上游 ID
**整体丢弃并替换**且**不回显** —— 含任何空白都算非法，**不裁剪后沿用**）、
`application/api/errors.py`（校验失败日志改用既有字段级明细，
**不回显用户原值**；未预期异常记录后打「已记录」标记并**照旧上抛**）。
**不变量**：中间件注册顺序与职责边界不变；响应头 `X-Request-ID`、CORS
`expose_headers`、上游合规 ID 沿用行为不变；`deps.get_request_id` 与错误信封
`request_id` 语义不变；无新增依赖 / 配置项 / 表结构变更。
**不落地**：认证与租户上下文、独立 Trace ID、SSE 请求上下文、限流与审计
（属 Phase 1+）。本阶段**不新增 ADR**（与 ADR-0015 / 0020 / 0021 方向一致）。
**测试资产**：`tests/unit/test_request_context.py`（上下文载体 / 中间件 /
Filter 纯逻辑）、`tests/integration/api/test_request_context.py`（进程内 ASGI
端到端契约）、`tests/integration/api/test_uvicorn_real_server.py`（**真实 uvicorn
进程**下验收异常去重 —— 起真实端口，`port=0` 由 OS 分配）、
`tests/integration/api/test_middleware_contracts.py`（中间件注册顺序 / 访问日志
不含 query string / 不采信代理头）。
**遗留观察**（Phase 1+，无守护）：健康探针请求同样产生访问日志（噪声）；
`AccessLogMiddleware` 不记录响应体大小。
阶段规格与票面见 `docs/development/phase-0.5e-01-request-context-and-middleware.md`
与 `docs/development/phase-0.5e-01-tickets.md`。

**Phase 0.5F-01 已落地（统一配置管理与环境配置规范）**：
`infrastructure/config/settings.py`（`Settings` —— 进程级配置**唯一入口**，
**本阶段落地 27 个字段**（Phase 0.7-01 增至 29 —— 新增两项健康检查配置；
**Phase 1.0 再增至 39** —— 新增 10 项模型与 Agent 执行参数，**当前总数 39**），
变量名 `EA_<字段名大写>`；**不读 `.env`**、**不按环境加载配置文件**；
三段优先级：构造参数 > 环境变量 > 默认值，空串视为「未设置」）、
`infrastructure/redaction.py`（**类型驱动**的脱敏契约：机密类型字段自动受保护，
掩码形态 `***`，无法安全脱敏时返回安全占位符 `<无法脱敏的连接串>`；
判定原语 `is_secret_annotation` / `is_secret_field` / `is_secret_path` **公开**）、
`infrastructure/config/settings.py` 的**模型级规则框架**（`MODEL_LEVEL_RULES`
纯函数 + `_FieldView` 只读视图 —— 规则可在**原始输入**与**已校验实例**两种来源下求值，
从而在 `mode="wrap"` 校验器内把字段级与模型级错误**合并成一条** `ValidationError`；
依赖字段自身已出错的规则**跳过**，避免自相矛盾的两条提示）、
`apps/api/main.py`（组合层把**应用对象**交给 uvicorn，**不再以字符串目标二次导入**
应用模块 —— 后者会在导入期再构造一份配置，导致「监听地址」与 `app.state.settings`
不是同一份对象）、
`application/api/app.py`（**lifespan 启动期**输出**脱敏配置摘要**
`extra={"config": settings.redacted()}` —— 39 字段全量、机密项为 `***`；
容器部署与本地调试**两条路径共用**该 lifespan，每进程一次 —— 排障不必去猜环境变量）。
**配置项清单**（**当前 39 项** —— Phase 0.5F-01 落地 27 项，Phase 0.7-01 新增
`EA_HEALTH_PROBE_TIMEOUT_SECONDS` 与 `EA_HEALTH_PROBE_CACHE_TTL_SECONDS`，
Phase 1.0 新增 10 项 `EA_MODEL_*` / `EA_AGENT_*` / `EA_DEV_IDENTITY_*`）：
`EA_ENVIRONMENT`、`EA_ALLOW_REMOTE_HOSTS`、
`EA_APP_NAME`、`EA_APP_VERSION`、`EA_HOST`、`EA_PORT`、`EA_API_PREFIX`、
`EA_HEALTH_PREFIX`、`EA_LOG_LEVEL`、`EA_LOG_JSON`、`EA_CORS_ORIGINS`、
`EA_CORS_ALLOW_CREDENTIALS`、`EA_ENABLE_OPENAPI_DOCS`、`EA_REQUEST_ID_HEADER`、
`EA_ACCEPT_INCOMING_REQUEST_ID`、`EA_MAX_REQUEST_ID_LENGTH`、`EA_DATABASE_URL`、
`EA_DATABASE_POOL_SIZE`、`EA_DATABASE_MAX_OVERFLOW`、`EA_DATABASE_POOL_TIMEOUT`、
`EA_DATABASE_POOL_RECYCLE`、`EA_DATABASE_CONNECT_TIMEOUT`、`EA_REDIS_URL`、
`EA_REDIS_MAX_CONNECTIONS`、`EA_REDIS_SOCKET_CONNECT_TIMEOUT`、
`EA_REDIS_SOCKET_TIMEOUT`、`EA_REDIS_HEALTH_CHECK_INTERVAL`、
`EA_HEALTH_PROBE_TIMEOUT_SECONDS`、`EA_HEALTH_PROBE_CACHE_TTL_SECONDS`、
`EA_MODEL_BASE_URL`、`EA_MODEL_NAME`、`EA_MODEL_API_KEY`、`EA_MODEL_TIMEOUT_SECONDS`、
`EA_AGENT_MAX_ITERATIONS`、`EA_AGENT_EXECUTION_TIMEOUT_SECONDS`、
`EA_AGENT_MAX_QUERY_LENGTH`、`EA_DEV_IDENTITY_TENANT_ID`、`EA_DEV_IDENTITY_USER_ID`、
`EA_DEV_IDENTITY_ROLES`。
**环境矩阵摘要**（三环境 = dev / testing / production）：
`testing` **默认只允许连本机地址**（`127.0.0.1` / `localhost` / `::1`），
非本机需在 `EA_ALLOW_REMOTE_HOSTS` 中**显式列出**（空 = 不放行任何主机）；
`production` **必须**配置 `EA_DATABASE_URL`，**禁止** `EA_CORS_ORIGINS=*` 与
`EA_CORS_ALLOW_CREDENTIALS=true` 同时出现，**禁止**显式开启 OpenAPI 文档。
**连接串格式校验**（构造期即失败，**不校验可达性**）：数据库连接串校验
**方言 / scheme / host / port / db** 五项，Redis 连接串经 `parse_redis_url`
校验同口径（协议 / 主机 / 端口 / 库号 / 拒绝 query 串）。
**配置一致性守护**：`tests/unit/test_config_consistency.py`（模板 ↔ 模型**双向**对齐；
**逐个**机密字段断言「可打印视图 / repr / 校验异常」三种形态均无明文；
加载与优先级契约）、`tests/unit/test_architecture_imports.py` **规则七**
（`ast` 静态判定：**除 `infrastructure/config/**` 外，生产代码
（`src/` + `apps/`）不得直读环境变量**
—— 按**名字绑定**识别 `os.environ` / `os.getenv` / `environ[...]` /
`from os import environ` / `from os import getenv` / `import os as o` 等形态；
测试侧的 `tests/settings.py` 是**合法的测试配置入口**，不在判定范围）。
**不落地**：运行时配置中心 / 配置快照固化 / 热更新 / Vault 集成（属 Phase 1+ 与
Phase 6）；RabbitMQ / Milvus / MinIO 的应用侧配置项（随各自客户端落地）；
`EA_ALLOW_REMOTE_HOSTS` 仍按 host **精确匹配**（CIDR / 网段粒度**仍挂账**）。
本阶段**不新增 ADR 文件**（D1 / D3 / D5 / D6 均为 ADR-0020 / 0021 / 0022 / 0024
的具体化补齐）；**ADR-0024 已修订** D5-3 —— 错误重建路径改为
`_redacted_details()` / `_aggregate_validation_error()`，模型级规则搬出
pydantic 校验器集中求值，错误消息补「（环境变量 `EA_XXX`）」。
**测试资产**：`tests/unit/test_settings.py`（错误可定位 / 多错聚合 / 环境矩阵 /
两条启动期护栏 / 导入期失败）、`tests/unit/test_app_factory.py`（进程内**单一**
配置实例）、`tests/unit/test_config_consistency.py`（配置一致性守护）。
阶段规格与票面见 `docs/development/phase-0.5f-01-configuration-management.md`
与 `docs/development/phase-0.5f-01-tickets.md`。

**Phase 0.6-01 已落地（基础设施资源生命周期管理）**：
`infrastructure/lifecycle.py`（`ManagedResource` 协议 + `ResourceState`
三态 `DISABLED`/`ACTIVE`/`RELEASED` + `ResourceManager` 编排器 ——
**由应用层下沉**，`application/api/lifespan.py` 已删除，应用层只保留
FastAPI 装配职责）、`infrastructure/resource_sets.py`
（**唯一构建入口** `build_resources(role, settings)`；`api` = PG + Redis、
`worker` = 只含 PG，**Worker 不顺带建 Redis**）、
`infrastructure/future_contracts.py`（RabbitMQ / Milvus / MinIO 三类
**未来资源接入契约** —— 只定义不实现，**不引入 SDK 依赖**）。
**装配顺序**：按角色取资源 → `start_all()` **成功后才挂** `app.state` →
关闭时逆序 `stop` 并**清空** `app.state.database` / `app.state.redis`
（**保留** `app.state.resources` 编排器登记 —— 依赖注入据此区分
「已释放」503 与「从未装配」500）。
**依赖注入语义**：`DISABLED` / `RELEASED` 统一 **503**
（`DEPENDENCY_UNAVAILABLE`）且**理由文本可区分**；装配异常落 500；
错误信息**不含**堆栈、连接串、口令。
**就绪探针**：反映**资源状态**（内存态，**零远端 IO** —— 沿用
ADR-0024 D7 立场）；**未启用**的可选资源**不**作为不就绪的硬条件；
只有**失败**的资源出现在 `checks` 里；liveness 恒定成功。
**架构守卫**：`tests/unit/test_architecture_imports.py` 规则五**数据化**
为 **SDK 归属表**（越位 import 与未登记 SDK 均判失败），预留条目
**由未来资源契约派生**（单一来源，二者一一对应由断言守住）；
规则八「连接池参数不得硬编码」。
**测试资产**：`tests/unit/test_lifespan.py`（扩展）、
`tests/unit/test_future_resource_contracts.py`（未来契约 + 依赖/配置项
清单未变断言）、`tests/integration/api/test_resource_dependency.py`
（503 语义与理由可区分）、`tests/integration/api/test_readiness_resource_state.py`
（就绪反映状态）、`tests/integration/lifecycle/`（**真实** PG + **真实** Redis：
lifespan 启停、服务端连接数归零、多实例隔离 —— 释放断言查**服务端**
`pg_stat_activity` / `connected_clients`，不只看标志位）。
**未落地**：RabbitMQ / Milvus / MinIO 客户端与其依赖、配置项、测试栈实例；
Redis 业务语义（缓存 / Pub/Sub / Stream / 限流）；Worker 进程入口
（属 Phase 2 —— 届时只需新增角色构建函数，不改编排器）。
本阶段**不新增 ADR**（均为 ADR-0020 / 0021 / 0022 / 0024 的具体化补齐）。
阶段规格与票面见 `docs/development/phase-0.6-01-infrastructure-lifecycle.md`
与 `docs/development/phase-0.6-01-tickets.md`。

**Phase 0.7-01 已落地（应用健康检查与基础设施就绪状态管理）**：
三层健康模型 —— **liveness**（`/health/live`，**恒 200**、**零外部 IO**、
**零依赖注入**，只带 `phase`）、**readiness**（`/health/ready`，200 / 503）、
**依赖探测**（**不是独立端点**，结果随 readiness 响应分区返回）。
**就绪判定三条款**（同时成立才就绪）：阶段 `== SERVING` ∧ 关键依赖探测
**无 `failed`** ∧ 关键资源**无 `RELEASED`**；**「未启用」= `skipped`**，
**不阻断**就绪（与 Phase 0.6-01 §5.4 的 `DISABLED` 豁免一致）。
**进程阶段状态机**（`infrastructure/lifecycle.py` 的 `ProcessPhase` +
`ProcessPhaseTracker`，与 `ResourceManager` 同模块）：
`INITIALIZING → SERVING → DRAINING → STOPPED`，启动失败 → `FAILED`
（**终态**）；阶段**单向**，非法迁移**记警告并保持原状态**。
**判定项与非判定项物理隔离**：响应顶层恒为
`{status, environment, phase, checks, optional}` —— `checks`（判定项，
每项参与判定）∥ `optional`（可选依赖，**不参与**判定）；`configuration`
项沿用 `{name, status}` 形状。
**依赖分级是代码里的显式声明**（每个探测自带 `critical: bool`）：
PostgreSQL **关键**（失败 → 503 摘流）、Redis **可选**（失败 → 仍 200，
结果落 `optional`）。
**探测契约**（`infrastructure/health/contracts.py`，**与 SDK 无关**）：
`DependencyProbe` 协议（`name` / `critical` / `async check()`）、
`ProbeResult`（`ok` / `failed` / `skipped`）、失败原因**归一化为七值枚举**
（`timeout` / `connection_refused` / `connection_reset` /
`authentication_failed` / `dns_failure` / `not_ready` / `unknown`）——
**异常原文既不进响应也不进日志**（只记依赖名 + 归一化原因 + 异常类型名）。
**归一化主路径是异常链与错误码**（按异常**类型**判定），驱动丢失结构化
信息时按**封闭签名表**兜底（只产出枚举值）。
**执行入口与契约分开住**：`infrastructure/health/execution.py`
（`run_bounded` = 超时 + 归一化的**唯一实现**，`execute_probe` 是它面向
探测实现的薄封装；`is_probe_skipped` = 两个探测实现共用的前置判定谓词）。
**缓存与并发合并**（`HealthService`）：**成功与失败都按 TTL 缓存**
（`EA_HEALTH_PROBE_CACHE_TTL_SECONDS`，默认 5.0 秒）、同一依赖的并发探测
**合并为一次**（**在途任务表 + `asyncio.shield`** —— 与 TTL 缓存**解耦**，
TTL=0 时合并依然成立）、**拉取式失效**（不引入后台
定时任务）、**阶段门控**（非 `SERVING` 时不执行任何探测）。
**超时边界分两层**（`EA_HEALTH_PROBE_TIMEOUT_SECONDS`，默认 2.0 秒）：
①**探测实现内部**的 `asyncio.timeout`（主，走 `health/execution.execute_probe()`）；
②**判定内核的兜底超时** = 探测超时 × `KERNEL_FALLBACK_TIMEOUT_FACTOR`
（2.0，**严格宽于**①）—— 只在探测实现**违反契约**时兜住，避免就绪请求挂死；
两层同值会互相掩盖，故兜底必须更宽。两层走**同一段代码**（`run_bounded`），
行为不会漂移；判定内核另保留**异常兜底归一化**。
**失败日志只记一处**（判定内核），含依赖名 / 归一化原因 / 异常类型名 /
阶段 / `request_id`（**显式写入**，不只依赖日志过滤器），**不含异常原文**。
**探测实现复用 Phase 0.6 的已有资源**（**不新建客户端 / 连接池**）：
`infrastructure/database/health.py`（只读 `SELECT 1`，复用
`DatabaseResource.engine`）、`infrastructure/redis/health.py`（复用
`RedisResource.ping()`）。
**分层纪律**：`infrastructure/health/` **不得 import 受限 SDK**
（规则五按顶层包名匹配）—— 具体探测实现**必须**放各自子包；
Application 层**不写判定逻辑**，只做「服务结果 → HTTP JSON」的映射。
**架构守卫新增规则九**：**生产代码标识符一律英文**（AST 判定，含
模块级常量）—— `ruff` 的命名规则不覆盖模块级变量，只靠 ruff 守不住。
规则的开关**无默认值**（`扫描目录(..., 检查标识符=...)` 必须显式传）——
默认 `False` 会让真实源码树哨兵一旦忘传就**静默失效**。
**错误契约**：探测内部异常**不冒泡**（归一化为 `ProbeResult`）；
就绪探针**自身**故障 → **500 错误信封**（503 = 依赖不可用，
500 = 应用缺陷，**不可混同**）。
**容器健康 ≠ 应用就绪**：容器 healthcheck **只用 liveness**；
**readiness 失败只摘流量、不触发重启**；`depends_on` 用
`condition: service_healthy`。
**本阶段新增 ADR-0025**（健康检查三层模型与依赖分级），并**显式修订**
ADR-0024 D7 与 Phase 0.6-01 §5.4（readiness 由「零远端 IO」改为
「关键依赖连通性探测 + 阶段门控」；Redis 检查项改为**独立分区**呈现，
**仍不参与**判定）—— 既有原文一律保留，只追加修订指引。
**未落地**：RabbitMQ / Milvus / MinIO 的**可运行探测实现**（只落了
`future_contracts` 的契约条款）、应用容器与 Dockerfile、深就绪、探测独立
端点与历史存储、迟滞窗口（连续失败 N 次才摘流）、Prometheus / Grafana /
OpenTelemetry 等指标体系。测试资产：`tests/unit/test_health_probes.py`、
`tests/unit/test_lifecycle_phase.py`、`tests/unit/test_compose_healthchecks.py`、
`tests/integration/api/test_health_contract.py`、
`tests/integration/database/test_database_probe.py`、
`tests/integration/redis/test_redis_probe.py`（`pyyaml` 仅进 **test 依赖组**，
**生产依赖面不变**）。
阶段规格与票面见 `docs/development/phase-0.7-01-health-check-and-readiness.md`
与 `docs/development/phase-0.7-01-tickets.md`。

**Phase 1.0 已落地（Agent 核心执行运行时 · ADR-0026）**：

**阶段落位**：本阶段全部生产代码落在 **Agent Harness Layer**
（`harness/` / `integration/`）与应用层（`application/`）与共享层（`shared/`）；
**`runtime/` 目录零改动**。阶段名「Agent Runtime Core」与基线术语
「Agent Runtime Layer」**字面相近但所指不同** —— 后者专指 Session / Task /
Run / Worker / Lease / Event / Checkpoint Coordinator / Scheduler。
本规格一律使用「Harness（智能执行层）」与「Runtime（可靠运行层）」。

**新增模块**：

| 模块 | 位置 | 职责 |
|---|---|---|
| 执行上下文 | `shared/execution_context.py` | `ExecutionContext` —— 不可变的可信身份 + 请求关联信息 |
| Agent State | `harness/state/agent_state.py` | `EnterpriseAgentState`（**恰六个字段**）与 `read_run_metadata` |
| 图窄接口 | `harness/graph/contracts.py` | `GraphRunner` 协议（**只有 `compile` / `invoke`**） |
| 图节点 | `harness/graph/nodes.py` | `load_context` / `generate` / `format_answer` 三个**纯函数式**异步节点 |
| 图构建 | `harness/graph/builder.py` | 节点与边的**唯一集中定义处** |
| LangGraph Executor | `harness/graph/executor.py` | 编译、执行、迭代上限、`GraphRecursionError` 翻译 |
| Agent Engine | `harness/engine/agent_engine.py` | 编排一次执行；**零** langgraph import |
| 执行上限 / 异常 | `harness/engine/limits.py` / `errors.py` | 上限注入、校验与超时异常 |
| 内置文案常量 | `harness/prompts.py` | 内置最小 system prompt + 答复兜底文案（**唯一一份定义**，图节点与 Engine 共用） |
| LLM 契约 | `integration/llm/contracts.py` | `ChatModel` 协议（**只有 `generate`**）+ 响应类型 |
| LLM 实现 | `integration/llm/openai_compatible.py` | OpenAI-compatible `/chat/completions`；**惰性**建连、错误归一化 |
| LLM 错误 | `integration/llm/errors.py` | 模型侧错误 → 九类统一分类的**唯一出口** |
| 身份提供方 | `application/iam/identity.py` | `IdentityProvider` 协议 + 静态开发态实现 |
| Agent 服务 | `application/services/agent_service.py` | 身份 → 上下文 → Engine → 响应 |
| HTTP 端点 | `application/api/routers/v1/agent.py` | `POST {EA_API_PREFIX}/agent/execute` |

**新增端点**：`POST /api/v1/agent/execute` —— 同步执行一次 Agent 交互。
请求体只有 `query`（必填）与 `metadata`（可选）——**没有任何身份字段**
（多余字段一律**忽略**）。成功返回 `{request_id, answer, model, usage?}`，
`usage` 为 ``None`` 时**省略该字段**。失败统一走既有错误信封：
422（参数缺失 / 类型错 / 超长）、400（`query` 空白串 / 迭代超限）、
503（身份提供方未装配 / 模型接入参数未配置）、502 / 504 / 429（上游）、
500（其它）。

**新增配置项 10 个**（配置面 29 → **39** 项）：
`EA_MODEL_BASE_URL`、`EA_MODEL_NAME`、`EA_MODEL_API_KEY`（**机密**，
`SecretStr`）、`EA_MODEL_TIMEOUT_SECONDS`、`EA_AGENT_MAX_ITERATIONS`、
`EA_AGENT_EXECUTION_TIMEOUT_SECONDS`、`EA_AGENT_MAX_QUERY_LENGTH`、
`EA_DEV_IDENTITY_TENANT_ID`、`EA_DEV_IDENTITY_USER_ID`、
`EA_DEV_IDENTITY_ROLES`。**新增启动期护栏**：production 环境**禁止**配置
开发态身份（拒绝启动）。

**依赖变更**：新增生产依赖 `langgraph`（锁定 1.2.25）与 `langchain-core`
（锁定 1.9.0）；`httpx` 从 test 组**提升为生产依赖**（版本约束 `>=0.29` 不变）。
**不引入** `openai` / `langchain-openai` / `httpx2`。三者已登记进架构守卫的
**SDK 归属表**（通用库，无唯一归属路径）。**LangSmith 追踪未启用**。

**测试资产**：`tests/unit/test_langgraph_contract.py`（框架行为基线）、
`test_execution_context.py`、`test_agent_state.py`、`test_llm_contracts.py`、
`test_openai_compatible.py`、`test_graph_nodes.py`、
`test_graph_runner_contract.py`、`test_graph_builder.py`、
`test_agent_graph_contract.py`、`test_agent_engine.py`、`test_identity.py`、
`test_agent_service.py`、`test_agent_assembly.py`；
`tests/integration/api/test_agent_endpoint.py`、`test_agent_e2e.py`、
`test_agent_security.py`；替身集中在 `tests/_support/fakes.py`
（**只在测试包内**，不进生产包）。

**明确未落地**（规格 §15 / ADR-0026）：Session 持久化、Task 异步任务、
SSE 流式响应、Tool Registry 与工具权限体系、MCP 接入、RAG 检索与知识库、
Checkpointer 持久化、模型供应商管理与 LLM Gateway、意图识别与条件路由、
上下文构建 / Token 预算 / 压缩、Middleware Engine、配置快照发布流程、
IAM 登录与令牌签发、多 Agent 协作、Human-in-the-loop。

**已知代价**（ADR-0026 D4）：执行发生在 **API 进程内、请求同步完成** ——
一次模型调用占用一个 API 请求连接与工作线程。**Phase 2 落地后调用方从
API 服务层换成 Agent Worker，`AgentEngine.execute()` 的签名、返回类型、
异常语义全部不变**。API Key 暂以 `SecretStr` 环境变量承载
（Credential Resolver 属 Phase 4）。

阶段规格与票面见 `docs/development/phase-1.0-agent-runtime-core.md`
与 `docs/development/phase-1.0-agent-runtime-core-tickets.md`；
决策留痕见 `docs/adr/0026-agent-core-runtime-phase-1.0.md`。

**ADR-0027 已落地（阶段编号映射与 Phase 1 验收裁剪 · 纯文档）**：
确立「**基线 Phase 1 ~ 7 是架构级里程碑**、实施子阶段是其切片」的口径；
**映射表与实施进度台账**落在 `docs/development/README.md`（唯一台账），
基线 §十九 只留里程碑定义与指针，**不记录仓库进度**。
**基线 Phase 1 拆为四个子阶段**：1.0（✅ 已落地）/ 1.1（IAM 登录与令牌）/
1.2（Session 最小持久化）/ 1.3（最小聊天前端 6 项，走同步请求-响应）。
**「SSE 流式接收」与「生成中断」后置 Phase 2** —— SSE Gateway / Event Manager
与 Run 取消本就属 Runtime，Phase 1 客观上无可流之事件、无可取消之 Run；
**不为这两项另造临时 SSE 实现**（ADR-0003 的决策本身保留，功能范围 8 → 6 项）。
同时补齐三处**单向追溯缺口**：ADR-0020 的 D1 / D2 修订指针、ADR-0021 D7 挂账项
Q1 / Q3 的关闭回指、ADR-0015 ↔ ADR-0022 关于 UUIDv7 / `uuid6` 的交叉引用。
**不落地**：本轮**不引入任何运行时代码、配置项、表结构、依赖**；
`CLAUDE.md` §7 膨胀、ADR 粒度漂移、缺 CI 三项**已识别但未裁决**，各自单独立项。
（其中「缺 CI」已由随后的 ADR-0028 落地。）

**ADR-0028 已落地（CI 门禁流水线与文档一致性守护）**：
新增 `.github/workflows/ci.yml` —— **仓库首次具备 CI 门禁**，
五段按测试 Skill §12.1 落地（① lint/typecheck · ② `pytest -m unit` ·
③ `pytest -m integration` · ④ e2e 仅 main/手动 · ⑤ load 仅手动、**永不阻塞 PR**）。
**③ 段复用仓库自己的 `deploy/compose/compose.test.yaml`**（不另写 service 容器）——
镜像版本、端口、口令与本地**同一份声明**，且 CI 顺带验证部署编排本身可用；
compose 起不来**必须明确失败**，不得静默跳过集成测试。
CI 环境：显式装 **postgresql-client-16**（`init_db.sql` 依赖 `\ir` 等 psql 元命令，
不依赖 runner 预装版本）+ 显式设 `EA_TEST_ADMIN_DATABASE_URL` / `EA_TEST_REDIS_URL`
并置 `EA_TEST_REQUIRE_EXPLICIT_ADMIN_URL=1`（CI 禁止依赖本机默认值）；
失败时上传 compose 日志为 artifact（保留现场）。
新增 `tests/unit/test_docs_consistency.py` —— **文档一致性守护**（四条规则：
ADR 索引 ↔ 文件一一对应 / 阶段文档 ↔ 台账无孤儿 / 配置项清单 ↔ `Settings` 字段名
双向一致 / 根 README 阶段表 ↔ 台账状态一致），
把「配置清单 29 vs 39」「README 停在未开始」这类**无任何运行期信号**的漂移
变成会失败的用例；每条规则都经**变异测试**证明真能抓到漂移。
**修复 `destructive_allowed` 夹具返回值缺陷** —— 原夹具声明 `-> None` 却未返回
判定结果，值恒为假，三个破坏性脚本守卫用例**在本机也永远被跳过**；
修复后集成段从「1196 通过 + 3 跳过」变为「**1199 通过 + 0 跳过**」。
**不落地**：不设覆盖率阈值（无真实基线）；④⑤ 两段当前**零用例**，
按退出码 5 显式输出 `::notice::`（**不静默跳过**——「没跑」与「跑过」必须可区分）。
**CI 已在 GitHub Actions 上真实运行**（PR #77 + main 分支）：③ 段**首次失败**于
psql 版本断言（runner 预装 psql **18.7**，而断言要求 16 —— 根因是
`/usr/bin/psql` 的 alternatives 软链优先命中预装版本，装了 PG16 也用不上）；
④ e2e 段在 **main 分支**首次失败（GitHub Actions 默认 shell 是 `bash -e`，
**强制 errexit**，使「先执行、再取 `$?`」的写法失效 —— 改用
`rc=0` + `cmd || rc=$?` 并显式声明 `shell: bash`）。
两处修复后 CI 全绿，③ 段真实跑出 **1199 passed / 0 跳过**。
**教训**：**CI 配置类改动不能只靠本地模拟** —— 本地五段全模拟跑通，
真实 runner 仍两次首次失败。本地能验证「命令存在」「断言逻辑正确」，
**验证不了** runner 的镜像内容、预装工具版本、软链与 alternatives 机制、
**默认 shell 的 errexit 行为**。
CI 配置的**首次真实运行结果本身就是验证的一部分**（`CLAUDE.md` §6.4）。
**凡要处理非零退出码的脚本，一律用 `cmd || rc=$?`，不用 `cmd; rc=$?`**。

`skills/` 与 `memory/` 第一阶段只定义接口，不实现全部功能。

**Phase 2 已规划（ADR-0029）**：基线 Phase 2 的 14 项开发内容切成**四个可独立验收
的切片** —— **A 编排内核**（Ports + Session/Task/Run Manager + `session_lock`
+ Checkpoint Coordinator，**无外部依赖**，可闭环基线 3 条验收）→
**B 消息与执行**（RabbitMQ + Outbox Publisher + Agent Worker + Lease/Heartbeat/Fencing）
→ **C 流式与可观测**（Event Manager + SSE Gateway + Checkpointer + 前端 SSE/中断）
→ **D 故障恢复**（Scheduler + Maintenance Worker）。
两项技术选型已定：**Outbox 消息契约用 pydantic 模型定义**（现状是
`payload` 收裸 dict、`event_type` 是自由 Text —— 有存储无契约）；
**Checkpointer 接受上游自带池**（装独立包 `langgraph-checkpoint-postgres`）。
切片规划、技术事实与待决事项见 `docs/development/README.md`（唯一台账）。

核心链路优先级：
用户认证 → Session → Task → Outbox → RabbitMQ → Worker → Agent Engine → LangGraph → Checkpoint → AgentEvent → SSE。

## 8. 领域文档

- `Enterprise Agent V2.0 架构与实现设计文档.md` —— 正式架构基线，位于仓库根目录，**不移动、不删除、不重命名**。
- `GLOSSARY.md`（根目录）—— 领域词汇表，命名统一使用其中定义。**尚未创建**，按需由 `/domain-modeling` 流程建立。
- `docs/architecture/` —— 整体架构与模块设计。已建立 `agent-harness-runtime-boundary.md`（Harness 与 Runtime 边界补充说明，与基线冲突时以基线为准）。
- `docs/adr/` —— 架构决策记录。**已创建**，后续 ADR 按需增加。改动若与既有 ADR 冲突，必须显式提出，不得静默覆盖。
- `docs/development/` —— 开发计划与验收标准。**已创建**，后续开发计划按需增加。
- `docs/database/`、`docs/api/` —— 数据库设计文档与对外 API 契约文档，按实际文档内容需要时创建。
- `docs/agents/` —— Skills 工作流配置（issue tracker、triage labels、domain docs 约定），已存在。

## 9. Skills 使用规范

项目使用 Matt Pocock Skills（已安装在全局 `~/.claude/skills`）。按任务性质选择合适工作流：

| Skill | 适用 |
|---|---|
| `/grill-me` | 压力测试一个想法或方案 |
| `/grill-with-docs` | 结合仓库文档做深入拷问与领域建模 |
| `/to-spec` | 把讨论产出转成规格 |
| `/to-tickets` | 规格拆成可执行工单 |
| `/tdd` | 以测试驱动方式实现功能或修复缺陷 |
| `/implement` | 实现工单 |
| `/implement-spec` | 按规格实现 |
| `/code-review` | 代码审查 |
| `/diagnosing-bugs` | 系统性定位 Bug 根因 |
| `/handoff` | 交接上下文 |

**不要为形式给每个简单任务强制跑完整工作流。** 简单修改直接做；只有在需求本身含糊、涉及架构决策、或用户明确要求时才启动对应工作流。

Issue 统一记录在 GitHub Issues（`jinwanzaodianshuizzz/enterprise-agent`，通过 `gh` CLI 操作），标签使用 `needs-triage` / `needs-info` / `ready-for-agent` / `ready-for-human` / `wontfix`。详见 `docs/agents/`。

## 10. 开发流程

分阶段纵向闭环推进（详见 `Enterprise Agent V2.0 架构与实现设计文档.md` 第十九章）：

Phase 1 工程基础与核心 Agent（含最小聊天前端）→ Phase 2 Runtime 与异步执行 → Phase 3 Agent Harness 完善 → Phase 4 企业 Tool 系统（含最小审批待办页面）→ Phase 5 企业知识库与 RAG → Phase 6 管理端与配置中心（整合审批）→ Phase 7 生产化与性能优化。

要求：**先打通核心执行闭环，再逐步增加扩展能力。**

## 11. 常用命令

```bash
# 安装依赖（Phase 0.2B-07B 已落地 PEP 735 依赖分组）
cd backend && uv sync --group dev       # 完整开发环境（ruff + mypy + test + integration 组）
cd backend && uv sync --all-groups      # 同步全部依赖组
cd backend && uv sync --only-group test # 仅测试组（不含生产依赖）
cd backend && uv sync --no-dev          # 仅生产依赖（无开发依赖组）

# 依赖锁文件维护
cd backend && uv lock                   # 重新解析并更新 uv.lock
cd backend && uv lock --check           # 校验 uv.lock 与 pyproject.toml 一致
cd backend && uv tree --group dev       # 查看依赖组树

# 本地启动 API（Phase 0.4B 已落地 FastAPI 应用骨架）
cd backend && uv run uvicorn enterprise_agent.application.api.main:app --reload
# 进程入口（组合层，等价于上面的 ASGI 目标）
cd backend && uv run python -m apps.api.main

# ---- 本地基础设施栈（Phase 0.3B 已落地）----
# PostgreSQL / Redis / RabbitMQ / MinIO / Milvus（含 etcd 与 Milvus 专属 MinIO）
# 首次使用：cp deploy/compose/.env.example deploy/compose/.env 并替换其中所有口令
# 端口、卷、ARM64 兼容性说明见 deploy/compose/README.md

docker compose -f deploy/compose/compose.yaml up -d            # 启动全部基础设施
docker compose -f deploy/compose/compose.yaml ps               # 查看容器状态
docker compose -f deploy/compose/compose.yaml ps --format 'table {{.Service}}\t{{.Status}}'   # 检查服务健康状态
docker compose -f deploy/compose/compose.yaml logs -f milvus   # 查看指定服务日志
docker compose -f deploy/compose/compose.yaml restart redis    # 重启指定服务
docker compose -f deploy/compose/compose.yaml down             # 停止（保留数据卷）
docker compose -f deploy/compose/compose.yaml config --quiet   # 校验配置语法（不启动）

# ⚠ 不要给 down 加 -v —— 会删除命名卷（数据库/向量/文档原件不可恢复）。
#   开发期重置数据库结构用（同样走容器内 psql）：
#     docker compose -f deploy/compose/compose.yaml exec -T postgres \
#       psql -U enterprise_agent -d enterprise_agent -f /scripts/dev_reset_db.sql

# ---- 测试（Phase 0.2B-08B 已落地测试基础设施）----

# 运行全部单元测试（无外部依赖）
cd backend && uv run pytest tests/unit -q

# 运行全部集成测试（需要先起独立测试实例）
docker compose -f deploy/compose/compose.test.yaml up -d
cd backend && uv run pytest tests/integration -q

# 运行数据库集成测试
cd backend && uv run pytest tests/integration/database -q

# 运行 Redis 集成测试（需要 compose.test.yaml 的 redis-test 实例，本机 16379）
cd backend && uv run pytest tests/integration/redis -q

# 运行应用骨架契约测试（进程内 ASGI 调用，不依赖外部服务）
cd backend && uv run pytest tests/integration/api -q

# 运行异步测试（按 marker 筛选异步用例；层标记与类别标记两轴正交）
cd backend && uv run pytest tests/unit -m unit -q
cd backend && uv run pytest -m "integration and database" -q

# 按层 / 类别筛选（层标记唯一，类别标记可叠加）
cd backend && uv run pytest -m unit -q           # ② 无依赖阶段
cd backend && uv run pytest -m integration -q   # ③ 依赖阶段
cd backend && uv run pytest -m "unit and security" -q

# 覆盖率报告（终端 + XML）
cd backend && uv run pytest tests/unit --cov=enterprise_agent --cov-report=term-missing
cd backend && uv run pytest --cov=enterprise_agent --cov-report=xml

# 静态检查（ruff 检查生产 + 测试代码；mypy 同样）
cd backend && uv run ruff check . && uv run mypy

# 初始化数据库（Phase 0.2B 已落地 SQL 脚本）
# ⚠ 唯一推荐入口：用**容器内自带的 psql**（与 PG16 服务端同镜像同版本）。
#   scripts/ 已只读挂载到 postgres 容器（/scripts）。
#   宿主机 psql 版本不确定（本机是 PG12 的 psql），且非 psql 执行器
#   会静默跳过 \ir 引入的版本化脚本 —— 一律走容器入口。
docker compose -f deploy/compose/compose.yaml exec -T postgres \
  psql -U enterprise_agent -d enterprise_agent -f /scripts/init_db.sql
```

（后端工程位于 `backend/`，依赖管理使用 uv，导入路径为 `enterprise_agent.*`。依赖分组为 **test / integration / dev**（dev 通过 `include-group` 汇总 test 与 integration）。生产依赖现状：`uuid6` + `fastapi` / `uvicorn[standard]` / `pydantic` / `pydantic-settings`（Phase 0.4B 落地）+ `sqlalchemy[asyncio]` / `psycopg[binary]`（Phase 0.5B 落地）+ `redis`（Phase 0.5D-01 落地）+ `langgraph` / `langchain-core`（Phase 1.0 落地，锁定 `langgraph==1.2.25` / `langchain-core==1.9.0`）+ `httpx`（Phase 1.0 由 test 组提升为生产依赖，版本约束 `>=0.29` 不变），其余（aio-pika / langfuse / pymilvus / minio）按模块接入逐个落地。当前 **依赖分组、SQL 脚本、数据库测试设施、FastAPI 应用骨架、数据库访问基础层、Redis 客户端、统一请求上下文/中间件、统一配置管理与基础设施资源生命周期管理已落地**；**Harness 层（Agent Engine / LangGraph Executor / 图节点）与 Agent 业务路由（`POST /api/v1/agent/execute`）已落地（Phase 1.0）**，**Runtime 层（Session / Task / Run / Worker / Lease / Checkpoint）仍未落地（属 Phase 2）**。`scripts/init_db.sql` 依赖 psql 的 `\ir` 元命令，只能用 psql 执行 —— **统一走容器内 psql**（见 §11 命令块）。`backend/.python-version` 固定 Python 3.11.15，`backend/uv.lock` 纳入版本控制。）

**测试基础设施现状（Phase 0.2B-08B）**

* **Marker 两轴正交**：层标记 `unit` / `integration` / `e2e` / `load`（一个用例有且只有一个）+ 类别标记 `contract` / `security` / `slow` / `database`（可零到多个叠加）。
* **配置唯一入口**：`backend/tests/settings.py` —— 只读 `EA_TEST_*` 前缀变量，**不读** `DATABASE_URL` 等通用变量。
* **PostgreSQL 隔离**：会话级独立临时库 + 逐用例事务回滚；失败用例（含 setup 阶段失败）保留现场并输出脱敏清理命令。护栏判定逻辑在 `backend/tests/integration/database/safety.py`（纯函数，有单元测试覆盖）。
* **Redis 隔离**：`compose.test.yaml` 的独立 `redis-test` 实例（tmpfs、端口 16379、独立一次性口令）；**逐用例独立 key 前缀** `ea_test:<唯一 ID>:`，清理一律用 **`SCAN`** 迭代（**不用 `KEYS`** —— 会阻塞主线程）；失败用例（含 setup 阶段失败）**保留**现场并输出脱敏清理命令。夹具在 `backend/tests/integration/redis/conftest.py`。**不引入 `fakeredis`、不 mock Redis**。
* **异步支持**：pytest-asyncio `strict` 模式 + function 级 event loop 作用域；异步夹具须用 `pytest_asyncio.fixture`。
* **ASGI 测试能力**：`backend/tests/_support/asgi.py` 提供 `httpx.AsyncClient` + `ASGITransport` 的进程内调用封装；Phase 0.4B 已补 `app` 夹具（session 作用域，注入测试专用配置）。**不使用 `fastapi.testclient.TestClient`** —— starlette 1.10 起 `TestClient` 依赖 `httpx2`，与本仓库锁定的 `httpx` 家族分叉（见 SKILL §5.5 复核结论）。
* **覆盖率**：统计范围限 `src/enterprise_agent`，当前无业务代码故无数据点；**不设阈值**（待有真实基线后再定）。
