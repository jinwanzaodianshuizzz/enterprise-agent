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
5. **PostgreSQL 是 Runtime 状态事实来源**。Redis 不得作为任务、审批、消息历史和 Checkpoint 的唯一持久化存储（仅用于缓存、Pub/Sub、限流、加速锁）。Redis **不纳入 readiness 判定**、**绝不影响 liveness**（可选依赖，见 ADR-0025 D4）。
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
- Markdown 消息渲染
- 基础错误展示

**收敛口径** —— 「SSE 流式接收」与「中断生成」**两项后置 Phase 2 切片 C**
（流式与可观测），Phase 1.3 只做**同步请求-响应**的最小聊天前端
（与 ADR-0027 D2 的 Phase 1 验收裁剪一致）。

**技术选型与状态边界**见
[ADR-0040](docs/adr/0040-phase-1.3-minimal-chat-frontend-stack-and-state.md)
（`vue-router` / 原生 `fetch` / `markdown-it` 且 `html: false` /
不引 `pinia` / 令牌落 `sessionStorage` / 标题前端派生 / 消息列表回源重拉）；
实施进度以 [`docs/development/README.md`](docs/development/README.md) 台账为准。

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

**ADR 粒度阶梯**（ADR-0031 D1 ~ D3，与 §7 职责边界同一把尺子）：

| 内容形态 | 归属 |
|---|---|
| 架构决策、契约、选型**及理由** | `docs/adr/`（一份 ADR = **一个**决策主题） |
| 结论清单（逐表裁决项、取值集合） | 专题文档（如 `docs/database/database-design.md` 的裁决项汇总） |
| 实施期记录（落地顺序、装配写法、实测行为、偏差回填） | `docs/development/`（阶段规格 / 验收审计） |

- **条款编号按文档隔离** —— `D<n>` 只在定义它的那份文档内有效；
- **ADR 内条款编号必须连续** —— `D1 ~ Dn` 不得有缺号；
- **跨文档引用必须带限定符** —— 写 `ADR-0023 D12` 或「规格 D9」，
  裸写 `D<n>` 只允许指向本 ADR 内已定义的条款。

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
| `ExecutionContext` | 可信业务执行上下文 | `tenant_id`、`user_id`、`session_id`、`task_id`、`run_id`、`thread_id`、`roles`、`permissions`、`request_id`、`conversation_metadata` |

> **`thread_id` 是 Phase 2.0c 切片 C 的显式扩展** —— Checkpointer 接入后，
> 图执行**必须**带 `configurable.thread_id`；它的来源是
> `runtime.agent_session.thread_id`（会话级）。它与 `session_id` / `task_id` /
> `run_id` **同源同理由**（先有字段、后有生产者），属 ADR-0031 纪律下的
> **就地修订**，不是「将来也许用得上」的空位。
| `ConfigSnapshot` | 本次执行使用的不可变配置快照 | 本次执行所需的模型、Prompt、Tool 等配置引用及配置内容 |
| `RuntimeExecutionContext` | 运行时标识 | `task_id`、`run_id`、`attempt`、`fencing_token` |

约束：

- 身份信息由服务端认证和授权流程注入，**不信任前端或 LLM 自行提供的身份信息**。
- **不传递 ORM 对象、数据库 Session 或完整用户实体**。
- Tenant 配额、并发限制、速率限制由 Runtime 负责，**不放入 `ExecutionContext`**。
- 执行期间**不得因后台配置更新而自动切换快照**。
- **请求上下文只承载请求关联信息**：`RequestContext` 的字段集合恰为
  `request_id` / `method` / `path` / `client_host`，**不承载**请求头、请求体、
  query string、Cookie、用户身份、租户 —— 身份一律走 `ExecutionContext` 注入。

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
- **架构守卫十二条规则**（`backend/tests/unit/test_architecture_imports.py`，基于 `ast` 静态判定，
  **新增模块必须同时满足**）：① 业务包不得直连驱动 · ② 基础设施不得反向依赖业务层 ·
  ③ 禁止 `create_all` / `drop_all` · ④ 动态导入必须显式登记 · ⑤ SDK 归属唯一
  （SDK 归属表为单一来源，新增 SDK **必须先登记**）· ⑥ `shared/` 不得越层依赖 ·
  ⑦ 禁止直读环境变量（配置入口唯一）· ⑧ 连接池参数不得硬编码 ·
  ⑨ 生产代码标识符一律英文 · ⑩ 版本化 SQL 脚本**不得出现** Checkpointer
  内部表名（`checkpoints` / `checkpoint_blobs` / `checkpoint_writes`）·
  ⑪ `harness/` 下**不得** import 事件仓储（事件只经 `EventPort` 发布）·
  ⑫ `runtime/` 下**不得** import `harness` 或 `langgraph`
  （Runtime 不反向依赖 Harness，也不参与 LLM 推理逻辑）。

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

**测试基础设施约定**（写测试时必须遵守）：

- **Marker 两轴正交**：层标记 `unit` / `integration` / `e2e` / `load`（一个用例有且只有一个）+ 类别标记 `contract` / `security` / `slow` / `database`（可零到多个叠加）。
- **配置唯一入口**：`backend/tests/settings.py` —— 只读 `EA_TEST_*` 前缀变量，**不读** `DATABASE_URL` 等通用变量。
- **PostgreSQL 隔离**：会话级独立临时库 + 逐用例事务回滚；失败用例（含 setup 阶段失败）保留现场并输出脱敏清理命令。护栏判定逻辑在 `backend/tests/integration/database/safety.py`（纯函数，有单元测试覆盖）。
- **Redis 隔离**：`compose.test.yaml` 的独立 `redis-test` 实例（tmpfs、独立一次性口令）；**逐用例独立 key 前缀**，清理一律用 **`SCAN`** 迭代（**不用 `KEYS`** —— 会阻塞主线程）；失败用例**保留**现场并输出脱敏清理命令。夹具在 `backend/tests/integration/redis/conftest.py`。**不引入 `fakeredis`、不 mock Redis**。
- **异步支持**：pytest-asyncio `strict` 模式 + function 级 event loop 作用域；异步夹具须用 `pytest_asyncio.fixture`。
- **ASGI 测试能力**：`backend/tests/_support/asgi.py` 提供 `httpx.AsyncClient` + `ASGITransport` 的进程内调用封装。**不使用 `fastapi.testclient.TestClient`** —— starlette 1.10 起 `TestClient` 依赖 `httpx2`，与本仓库锁定的 `httpx` 家族分叉。
- **覆盖率**：统计范围限 `src/enterprise_agent`；**不设阈值**（尚无真实基线）。

## 7. 项目结构与当前状态

本节只承载**常青的目录结构**与**当前状态快照**。
**阶段实施记录不在本节** —— 各阶段的模块清单、测试资产、未落地清单一律落
`docs/development/`（权威副本），本节只留一行式指针。

判定准则见 [ADR-0030](docs/adr/0030-claude-md-section-7-boundary.md) D1：
**跨阶段长期有效的约束**留 `CLAUDE.md`；**某个特定阶段的实施记录**不留在本节。

### 7.1 目录结构

```text
enterprise-agent/
├── backend/                     后端工程（Python，见 ADR-0013）
│   ├── pyproject.toml
│   ├── .env.example             应用进程配置模板（EA_* 前缀；不加载 .env 文件）
│   ├── apps/          api / agent_worker / tool_worker / rag_worker / scheduler / maintenance_worker
│   ├── src/enterprise_agent/
│   │   ├── application/  api / services / dto
│   │   ├── harness/      engine / graph / state / context / middleware / models / tools / knowledge / approval / skills / memory
│   │   ├── runtime/      ports / session / task / run / worker / scheduler / lease / recovery / checkpoint / event / messaging / outbox
│   │   ├── integration/  llm / embedding / rest / mcp / milvus / storage / credential
│   │   ├── infrastructure/ config / database / redis / rabbitmq / logging / observability / redaction
│   │   └── shared/       enums / exceptions / schemas / utils
│   └── tests/         unit / integration / e2e / load
├── frontend/        Vue 3 + TypeScript + Element Plus（Phase 1 最小聊天前端；聊天功能见阶段台账，SSE 与中断属 Phase 2 切片 C）
├── scripts/         init_db.sql / seed_data.py / startup/
├── deploy/          docker / compose / nginx
└── docs/            architecture / adr / development / database / api / agents
```

后端工程位于 `backend/`，包根为 `backend/src/enterprise_agent/`，导入路径仍为 `enterprise_agent.*`。

`apps/` 下 **三个目录已有进程入口**：`agent_worker`（Phase 2.0b 切片 B ·
`EA-2B0-T07`：消费循环 + 内嵌 Outbox 投递器 + 心跳）、
`scheduler`（Phase 2.0d 切片 D · `EA-2D0-T08`：周期触发恢复判定，
**Database only**）、`maintenance_worker`（Phase 2.0d 切片 D · `EA-2D0-T09`：
消费恢复请求 → 执行恢复动作 + 内嵌 Outbox 投递器 + 失联 Worker 标记 +
缺口检测，对应基线 §9.3 的 Maintenance Worker Pool，见 ADR-0012）；
`tool_worker` / `rag_worker` 两个目录**目前只有 docstring** ——
其余 Worker 进程入口属 Phase 2。

`skills/` 与 `memory/` 第一阶段只定义接口，不实现全部功能。

### 7.2 现状快照

以下四组是**当前值**，会随阶段推进更新 —— 是快照，不是长期规范。

**配置项清单**（**当前 67 项** —— Phase 0.5F-01 落地 27 项，Phase 0.7-01 新增
`EA_HEALTH_PROBE_TIMEOUT_SECONDS` 与 `EA_HEALTH_PROBE_CACHE_TTL_SECONDS`，
Phase 1.0 新增 10 项 `EA_MODEL_*` / `EA_AGENT_*` / `EA_DEV_IDENTITY_*`，
Phase 1.1 新增 5 项 `EA_AUTH_*`，
Phase 2.0b 切片 B 新增 13 项 `EA_RABBITMQ_*`（8 项）/ `EA_WORKER_*`（5 项），
Phase 2.0c 切片 C 新增 3 项 `EA_CHECKPOINTER_POOL_*`（2 项）/ `EA_SSE_KEEPALIVE_SECONDS`，
Phase 2.0d 切片 D 新增 7 项 `EA_MAINTENANCE_*`（3 项）/ `EA_RECOVERY_MAX_ATTEMPTS` /
`EA_OUTBOX_RETRY_*`（2 项）/ `EA_OUTBOX_MAX_PUBLISH_ATTEMPTS`）：
`EA_ENVIRONMENT`、`EA_ALLOW_REMOTE_HOSTS`、
`EA_APP_NAME`、`EA_APP_VERSION`、`EA_HOST`、`EA_PORT`、`EA_API_PREFIX`、
`EA_HEALTH_PREFIX`、`EA_LOG_LEVEL`、`EA_LOG_JSON`、`EA_CORS_ORIGINS`、
`EA_CORS_ALLOW_CREDENTIALS`、`EA_ENABLE_OPENAPI_DOCS`、`EA_REQUEST_ID_HEADER`、
`EA_ACCEPT_INCOMING_REQUEST_ID`、`EA_MAX_REQUEST_ID_LENGTH`、`EA_DATABASE_URL`、
`EA_DATABASE_POOL_SIZE`、`EA_DATABASE_MAX_OVERFLOW`、`EA_DATABASE_POOL_TIMEOUT`、
`EA_DATABASE_POOL_RECYCLE`、`EA_DATABASE_CONNECT_TIMEOUT`、`EA_REDIS_URL`、
`EA_REDIS_MAX_CONNECTIONS`、`EA_REDIS_SOCKET_CONNECT_TIMEOUT`、
`EA_REDIS_SOCKET_TIMEOUT`、`EA_REDIS_HEALTH_CHECK_INTERVAL`、
`EA_RABBITMQ_URL`、`EA_RABBITMQ_EXCHANGE`、`EA_RABBITMQ_QUEUE`、
`EA_RABBITMQ_DEAD_LETTER_EXCHANGE`、`EA_RABBITMQ_DEAD_LETTER_QUEUE`、
`EA_RABBITMQ_PREFETCH`、`EA_RABBITMQ_PUBLISH_TIMEOUT_SECONDS`、
`EA_RABBITMQ_HEARTBEAT_SECONDS`、
`EA_WORKER_POOL_TYPE`、`EA_WORKER_INSTANCE_ID`、`EA_WORKER_MAX_CONCURRENCY`、
`EA_WORKER_LEASE_TTL_SECONDS`、`EA_WORKER_HEARTBEAT_INTERVAL_SECONDS`、
`EA_HEALTH_PROBE_TIMEOUT_SECONDS`、`EA_HEALTH_PROBE_CACHE_TTL_SECONDS`、
`EA_MODEL_BASE_URL`、`EA_MODEL_NAME`、`EA_MODEL_API_KEY`、`EA_MODEL_TIMEOUT_SECONDS`、
`EA_AGENT_MAX_ITERATIONS`、`EA_AGENT_EXECUTION_TIMEOUT_SECONDS`、
`EA_AGENT_MAX_QUERY_LENGTH`、`EA_DEV_IDENTITY_TENANT_ID`、`EA_DEV_IDENTITY_USER_ID`、
`EA_DEV_IDENTITY_ROLES`、`EA_AUTH_TOKEN_SECRET`、`EA_AUTH_TOKEN_TTL_SECONDS`、
`EA_AUTH_TOKEN_ISSUER`、`EA_AUTH_PASSWORD_HASH_ITERATIONS`、
`EA_AUTH_PASSWORD_MIN_LENGTH`、`EA_CHECKPOINTER_POOL_MIN_SIZE`、
`EA_CHECKPOINTER_POOL_MAX_SIZE`、`EA_SSE_KEEPALIVE_SECONDS`、
`EA_MAINTENANCE_QUEUE`、`EA_MAINTENANCE_DEAD_LETTER_QUEUE`、
`EA_MAINTENANCE_SCAN_INTERVAL_SECONDS`、`EA_RECOVERY_MAX_ATTEMPTS`、
`EA_OUTBOX_RETRY_BASE_SECONDS`、`EA_OUTBOX_RETRY_MAX_SECONDS`、
`EA_OUTBOX_MAX_PUBLISH_ATTEMPTS`。

**环境矩阵摘要**（三环境 = dev / testing / production）：
`testing` **默认只允许连本机地址**（`127.0.0.1` / `localhost` / `::1`），
非本机需在 `EA_ALLOW_REMOTE_HOSTS` 中**显式列出**（空 = 不放行任何主机）；
`production` **必须**配置 `EA_DATABASE_URL`，**禁止** `EA_CORS_ORIGINS=*` 与
`EA_CORS_ALLOW_CREDENTIALS=true` 同时出现，**禁止**显式开启 OpenAPI 文档。

**ORM 覆盖口径**：`scripts/init_db.sql` 落库 **42 张表**（DDL 设计 43 张，
`app.skill_definition` 有意延后至 Phase 4），**ORM 只映射 18 张**
（`runtime/` 11 张 + `application/iam/` 4 张 + `application/config/` 3 张）。
其余 24 张按需映射 —— **`runtime.session_lock`**（Session 互斥的关键表）
已随 Phase 2 切片 A 补齐，`runtime.execution_checkpoint_run_ref`
（Checkpoint 引用与 Run 解耦的关联表）随 Phase 2.0 前置补齐，
`iam.role` / `iam.user_role` 随 Phase 1.1（读取用户角色）补齐，
`runtime.agent_message` 随 Phase 1.2（消息落库）补齐。
逐表口径见
[`docs/database/database-design.md`](docs/database/database-design.md)。

**前端依赖现状**：`vue@3.5.47` / `vue-router@4.6.5` / `element-plus@2.14.9` /
`markdown-it@15.0.3`（生产）+ `vite@8.4.1` / `vitest@5.1.2` / `jsdom@31.0.1` /
`typescript@5.9.3` / `vue-tsc@3.4.0`（开发）。**精确版本，无 `^` / `~`**。
**不引** `axios` / `pinia` / `@vue/test-utils` —— 理由见 ADR-0040。
**前端测试**：`npm test`（vitest，纯逻辑用例；**无组件快照**）。

**依赖现状**：生产依赖为 `uuid6` / `fastapi` / `uvicorn[standard]` / `pydantic` /
`pydantic-settings` / `sqlalchemy[asyncio]` / `psycopg[binary]` / `redis` /
`aio-pika`（锁 `>=9,<11`）/ `langgraph`（锁 1.2.25）/ `langchain-core`（锁 1.9.0）/
`httpx`（版本约束 `>=0.29`）。
**尚未引入**：`langfuse` / `pymilvus` / `minio` —— 随各自模块接入逐个落地。

**当前对外端点**（九个）：

* `POST {EA_API_PREFIX}/agent/execute` —— 同步执行一次 Agent 交互，
  请求体只有 `query`（必填）与 `metadata`（可选），**不含任何身份字段**；
* `POST {EA_API_PREFIX}/auth/login` —— 本地登录并签发令牌，
  请求体只有 `tenant_code` / `username` / `password`
  （**租户编码必填** —— 用户名只在租户内唯一）；
* `POST {EA_API_PREFIX}/sessions` —— 建立会话并落库（**201**）；
* `GET {EA_API_PREFIX}/sessions` —— 列出当前身份可见的会话（按最近活跃倒序）；
* `GET {EA_API_PREFIX}/sessions/{session_id}/messages` —— 取消息历史（按 `seq` 升序）；
* `POST {EA_API_PREFIX}/sessions/{session_id}/messages` —— 发消息
  （落 user 消息 → 同步执行 → 落 assistant 消息）；
* `POST {EA_API_PREFIX}/sessions/{session_id}/tasks` —— **创建任务**
  （Phase 2.0e：返回 **202** + `{request_id, task_id, session_id, status}`；
  同事务落「user 消息 + Task + Outbox 事件」；执行在 Worker 侧，
  assistant 消息**带** `task_id` / `run_id`）；
* `GET {EA_API_PREFIX}/sessions/{session_id}/tasks/{task_id}/events` ——
  **订阅任务事件流**（Phase 2.0c 切片 C：`text/event-stream`；
  `id:` = `seq`、`event:` = 事件类型；支持 `Last-Event-ID` 断线重连补发；
  不可见 → **404**）；
* `POST {EA_API_PREFIX}/sessions/{session_id}/tasks/{task_id}/cancel` ——
  **取消任务**（Phase 2.0c 切片 C：返回 **202** + `{request_id, task_id,
  session_id, status}`；**幂等**；不可见 → **404**）。

**会话相关端点一律不含身份字段** —— 租户与创建者由**服务端解析的身份**注入
（与 `POST /agent/execute` 同一纪律）。

**两条消息链路并存** —— `POST /sessions/{id}/messages`（**同步**）的 assistant
消息 `task_id` / `run_id` **恒为 `NULL`**；`POST /sessions/{id}/tasks`
（**异步**，经 Worker 执行）的 assistant 消息**必带** `task_id` / `run_id`
（R3 生效；ADR-0041 D4）。

**切片 C 的两个新端点只认 Bearer 头** —— **不用** `?token=` 传令牌
（令牌进 URL → 进 Nginx access log → 泄漏；ADR-0042 D14）。

错误契约见 [`docs/api/http-error-envelope.md`](docs/api/http-error-envelope.md)。

### 7.3 已落地阶段索引

**实施进度以 [`docs/development/README.md`](docs/development/README.md) 台账为唯一来源**
（ADR-0027 D1）—— 本表只是指针，不复述实施内容。

下表混合了两类条目：**有阶段编号的实施子阶段**（对应 `docs/development/` 的阶段文档）
与 **纯文档裁决**（ADR-0027 ~ 0031 —— 它们修订或规划阶段体系与文档机制，
本身不构成实施子阶段，阶段号一栏记 `—`）。
**ADR-0032 / ADR-0033 不属后一类** —— 它们是 Phase 2.0a 的**决策型** ADR，
随该子阶段一起落地，故列在 Phase 2.0a 行。

| 阶段 | 内容 | 权威文档 |
|---|---|---|
| Phase 0.2A | 仓库整理与脚手架 | [ADR-0001](docs/adr/0001-baseline-claude-conflicts.md) · [ADR-0002](docs/adr/0002-docs-directory-layout.md) |
| Phase 0.2B | Python 依赖分析（07A） | `docs/development/phase-0.2b-07a-python-dependency-analysis.md` |
| Phase 0.3 | 本地基础设施栈 | `deploy/compose/` |
| Phase 0.4B | FastAPI 应用骨架 | [ADR-0020](docs/adr/0020-fastapi-application-skeleton.md) · [ADR-0021](docs/adr/0021-fastapi-skeleton-supplementary-decisions.md) |
| Phase 0.5B | 数据库访问基础层 | [ADR-0022](docs/adr/0022-database-access-foundation.md) |
| Phase 0.5C-01 | ORM 映射基线与 Repository | [ADR-0023](docs/adr/0023-orm-mapping-and-repository.md) |
| Phase 0.5D-01 | Redis 客户端与基础访问能力 | [ADR-0024](docs/adr/0024-redis-client-foundation.md) |
| Phase 0.5E-01 | 统一请求上下文与中间件 | `docs/development/phase-0.5e-01-request-context-and-middleware.md` |
| Phase 0.5F-01 | 统一配置管理 | `docs/development/phase-0.5f-01-configuration-management.md` |
| Phase 0.6-01 | 基础设施资源生命周期 | `docs/development/phase-0.6-01-infrastructure-lifecycle.md` |
| Phase 0.7-01 | 健康检查与就绪状态 | [ADR-0025](docs/adr/0025-health-check-readiness-model.md) |
| Phase 1.0 | Agent 核心执行运行时 | [ADR-0026](docs/adr/0026-agent-core-runtime-phase-1.0.md) |
| Phase 1.1 | IAM 登录与令牌 | [`docs/development/phase-1.1-iam-login-and-tokens.md`](docs/development/phase-1.1-iam-login-and-tokens.md) · [ADR-0037](docs/adr/0037-local-authentication-and-token-contract.md) |
| Phase 1.2 | Session 与消息持久化 | [`docs/development/phase-1.2-session-persistence.md`](docs/development/phase-1.2-session-persistence.md) · [ADR-0039](docs/adr/0039-phase-1.2-session-persistence-and-message-persistence.md) |
| Phase 2.0a | Phase 2 切片 A（Runtime 编排内核） | [`docs/development/phase-2.0a-runtime-orchestration.md`](docs/development/phase-2.0a-runtime-orchestration.md) · [ADR-0032](docs/adr/0032-runtime-orchestration-state-and-concurrency-contract.md) · [ADR-0033](docs/adr/0033-runtime-ports-session-and-error-contract.md) |
| Phase 2.0b | Phase 2 切片 B（消息与执行） | [`docs/development/phase-2.0b-runtime-message-and-execution.md`](docs/development/phase-2.0b-runtime-message-and-execution.md) · [ADR-0034](docs/adr/0034-runtime-messaging-contract-and-queue-topology.md) |
| Phase 2.0e | Phase 2 切片 E（接入层与配置发布） | [`docs/development/phase-2.0e-access-and-config-publication.md`](docs/development/phase-2.0e-access-and-config-publication.md) · [ADR-0041](docs/adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) |
| Phase 2.0c | Phase 2 切片 C（流式与可观测）—— **✅ 已落地**（2026-12-07） | [`docs/development/phase-2.0c-streaming-and-observability.md`](docs/development/phase-2.0c-streaming-and-observability.md) · [ADR-0042](docs/adr/0042-phase-2-slice-c-streaming-and-observability.md) |
| Phase 2.0d | Phase 2 切片 D（故障恢复）—— **✅ 已落地**（2026-12-08） | [`docs/development/phase-2.0d-fault-recovery.md`](docs/development/phase-2.0d-fault-recovery.md) · [ADR-0044](docs/adr/0044-fault-recovery-contract.md) · [ADR-0045](docs/adr/0045-outbox-delivery-reliability.md) |
| — | 阶段编号映射与 Phase 1 验收裁剪 | [ADR-0027](docs/adr/0027-phase-numbering-mapping-and-phase1-acceptance-trim.md) |
| — | CI 门禁与文档一致性守护 | [ADR-0028](docs/adr/0028-ci-gate-and-doc-consistency-guard.md) |
| — | Phase 2 切片规划与技术选型 | [ADR-0029](docs/adr/0029-phase-2-slicing-and-key-choices.md) |
| — | `CLAUDE.md` §7 职责边界 | [ADR-0030](docs/adr/0030-claude-md-section-7-boundary.md) |
| — | ADR 粒度阶梯与存量回溯重构 | [ADR-0031](docs/adr/0031-adr-granularity-ladder-and-retrofit.md) |

**Phase 2 已规划**（ADR-0029；**2026-12-07 由 [ADR-0041](docs/adr/0041-task-creation-endpoint-and-config-snapshot-provenance.md) D1 增至五个**）：
基线 Phase 2 的 14 项开发内容切成**可独立验收的切片** —— **A 编排内核**
（Ports + Session/Task/Run Manager + `session_lock`
+ Checkpoint Coordinator，**无外部依赖**，可闭环基线 3 条验收）→
**B 消息与执行**（RabbitMQ + Outbox Publisher + Agent Worker + Lease/Heartbeat/Fencing）
→ **E 接入层与配置发布**（Task 创建端点 + 幂等键读取点 + 默认配置快照发布
+ Worker 回写 assistant 消息 + R3 生效）
→ **C 流式与可观测**（Event Manager + SSE Gateway + Checkpointer + 前端 SSE/中断）
→ **D 故障恢复**（Scheduler + Maintenance Worker）。
两项技术选型已定：**Outbox 消息契约用 pydantic 模型定义**（现状是
`payload` 收裸 dict、`event_type` 是自由 Text —— 有存储无契约）；
**Checkpointer 接受上游自带池**（装独立包 `langgraph-checkpoint-postgres`）。
切片规划、技术事实与待决事项见
[`docs/development/README.md`](docs/development/README.md)（唯一台账）。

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

### 项目专属 Skill（`.agents/skills/`）

仓库自带 5 个项目专属 Skill，**随仓库分发**（不在全局 `~/.claude/skills`）：

| Skill | 适用 |
|---|---|
| `enterprise-architecture` | 判断功能该放哪一层、模块边界与依赖方向、选型与架构变更风险 |
| `enterprise-backend-testing` | 测试分层与 marker 体系、Mock 纪律、集成测试隔离、「改动 → 必跑测试集」映射、CI 门禁 |
| `agent-runtime-development` | Session/Task/Run 状态流转、Worker Pool、Lease/Heartbeat/Fencing Token、Checkpoint 引用、Outbox、恢复扫描 |
| `enterprise-tool-security` | Tool 定义与执行分离、三层权限校验、审批协作、凭据管理、幂等与 ToolResult 契约 |
| `enterprise-rag-development` | 文档解析与切分、Embedding、Milvus 混合检索与 RRF 融合、检索权限隔离、RAG Worker |

这些 Skill 内的规范与本文冲突时，以**架构基线**与**本文**为准。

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

（后端工程位于 `backend/`，依赖管理使用 uv，导入路径为 `enterprise_agent.*`。依赖分组为 **test / integration / dev**（dev 通过 `include-group` 汇总 test 与 integration）。**依赖现状见 §7.2 现状快照**。`backend/.python-version` 固定 Python 3.11.15，`backend/uv.lock` 纳入版本控制。）
