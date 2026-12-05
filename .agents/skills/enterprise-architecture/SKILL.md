---
name: enterprise-architecture
description: 在 Enterprise Agent V2.0 开发过程中提供架构指导和架构一致性检查。负责分析模块归属、职责边界、依赖方向、技术选型及架构变更风险，确保新功能符合项目既定架构。当任务涉及新增模块、跨层改动、工具接入、知识库/审批/运行时能力扩展、数据库模型变更，或需要判断代码该放在哪一层时使用。
---

# Enterprise Agent 架构指导

Enterprise Agent V2.0 是一个**固定单 Agent**的企业级智能助手，不是多 Agent 开发平台。本 Skill 的职责是在开发过程中守住既定架构：判断功能该放在哪一层、模块边界是否被跨越、技术选型是否被擅自更换、架构变更是否已获授权。

**权威来源**（冲突时以此顺序为准）：

1. `Enterprise Agent V2.0 架构与实现设计文档.md`（仓库根目录）—— 正式架构基线
2. `AGENTS.md`（仓库根目录）—— 工程规范与已确认决策的补充细化
3. `docs/architecture/agent-harness-runtime-boundary.md` —— Harness 与 Runtime 边界补充说明（与基线冲突时以基线为准）
4. `docs/adr/` —— 架构决策记录

读取与当前工作相关的章节即可，不必通读。

## 使用原则

1. **先理解现有架构，再给建议。** 不清楚现状就先读代码和文档，不要基于猜测设计。
2. **优先复用现有模块，不重复造轮子。** 提出新模块前，先确认现有模块不能承载。
3. **优先简单、清晰、可维护。** 不为了"企业级"而过度抽象，不为预留扩展提前实现不需要的能力。
4. **不把推测写成已确认设计。** 文档没规定的内容，标记为**待确认**并说明理由，不当作既定架构推进。
5. **发现架构冲突时明确指出**，不要自行绕过或悄悄改写。
6. **不代替用户做重大架构决策。** 架构变更是用户的决定，不是你的。

## 五层架构

依赖方向自上而下，禁止跨层访问内部实现。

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

各层的"不负责"清单同样重要：

- **Application Layer**：所有外部请求接入。Web 前端、Python SDK、外部业务系统统一经 Application Service 访问核心能力。**不负责** Agent 核心业务逻辑。
- **Agent Harness Layer**：智能执行层 —— LangGraph Executor 图执行、上下文构建与压缩、模型调用与路由、工具发现与执行、知识检索、审批控制、Middleware 横切治理。**不负责** HTTP 接入、登录认证、Session 持久化、Task 调度、Worker 生命周期、RabbitMQ 消费管理。
- **Agent Runtime Layer**：可靠运行层 —— 任务生命周期、并发调度、状态持久化、Worker 管理、执行恢复。**不参与** LLM 推理逻辑，**不实现**业务工具。
- **Integration Layer**：屏蔽外部协议和 SDK 差异。**不在业务 Node 中直接创建供应商 SDK 客户端。**
- **Infrastructure Layer**：基础设施访问。

**Agent Worker 是跨层边界上的宿主进程**，不属于任何单一层：它承担 Runtime 相关职责（任务领取、Lease、Heartbeat、状态更新、ACK），并在内部装配并调用 Harness 的 Agent Engine。Agent Engine 的执行逻辑属于 Harness；**不得把 Worker 与 Harness 的组合关系描述成 Runtime 反向依赖 Harness。**

判断归属时的常见问法：

- 这个逻辑需要知道"用户是谁"吗？→ 身份由 Application Layer 注入，Harness/Runtime 消费可信上下文。
- 这个逻辑要做业务操作吗？→ 属于 Harness（Tool Executor 调用），不是 Runtime。
- 这个逻辑要调用外部系统吗？→ 属于 Harness 发起，Integration Layer 适配。
- 这个逻辑要改任务状态吗？→ 属于 Runtime，且必须经统一状态转换服务。

## 工程目录结构

目标目录结构以基线 §18 为准，`AGENTS.md` §7 为工程化补充；后端工程位于 `backend/`，**包根 `backend/src/enterprise_agent/`，导入路径仍是 `enterprise_agent.*`**（ADR-0013）。

```text
backend/
├── apps/                            进程入口（组合层）
│   ├── api/                         FastAPI API / SSE Gateway
│   ├── agent_worker/                Agent Worker（Runtime 职责 + 装配调用 Harness）
│   ├── tool_worker/                 Tool Worker（长耗时异步工具）
│   ├── rag_worker/                  RAG Worker（解析 / Embedding / 索引）
│   ├── scheduler/                   Scheduler
│   └── maintenance_worker/          Maintenance Worker Pool（Phase 2，ADR-0012）
├── src/enterprise_agent/
│   ├── application/                 Application Layer
│   │   ├── api/  services/  dto/
│   ├── harness/                     Agent Harness Layer
│   │   ├── engine/  graph/  state/  context/  middleware/  models/
│   │   ├── tools/{definitions,registry,executor,adapters}/
│   │   └── knowledge/  approval/  skills/  memory/
│   ├── runtime/                     Agent Runtime Layer
│   │   ├── ports/                   Harness ↔ Runtime 唯一依赖通道（窄接口，Runtime 定义）
│   │   └── session/ task/ run/ worker/ scheduler/ lease/ recovery/ checkpoint/ event/
│   ├── integration/                 Integration Layer
│   │   └── llm/ embedding/ rest/ mcp/ milvus/ storage/ credential/
│   ├── infrastructure/              Infrastructure Layer
│   │   └── database/ redis/ rabbitmq/ logging/ observability/
│   └── shared/                      真正跨层通用的基础类型
│       └── enums/ exceptions/ schemas/ utils/
└── tests/{unit,integration,e2e,load}/
scripts/        init_db.sql / seed_data.py / startup/     # 版本化 SQL，不引入 Alembic（ADR-0006）
deploy/         docker/ compose/ nginx/
frontend/       Vue 3 + TypeScript + Element Plus（Phase 1 最小聊天前端）
docs/           architecture/ adr/ development/ database/ api/ agents/
```

目录使用约束：

- **新建模块先定位层，再定位目录**；不得把 Harness 逻辑放进 `runtime/`、不得把 Runtime 逻辑放进 `harness/`。
- **`runtime/ports/` 是 Harness 与 Runtime 之间的唯一依赖通道**，窄接口由 Runtime 定义、Runtime 提供实现、Harness 只依赖接口。
- **`shared/` 不是 Protocol 堆放处**，只放真正跨层通用的基础类型。
- **Skills / Memory 第一阶段只定义接口**，不要求实现全部功能。
- 目录尚未落地不代表路径写错：目标路径以上述结构为准；**不得**因为目录还没建就把代码写进别的层或别的包。

## Harness 与 Runtime 边界（已确认决策）

以下五条为**已确认**的架构决策，实现与评审时直接按此执行，不得自行改动。

### 1. Engine → Runtime 接口归属（Runtime Ports）

- **Runtime 窄接口统一定义在 `backend/src/enterprise_agent/runtime/ports/`。**
- **Runtime 负责提供接口实现**；**Harness 依赖 Runtime Ports**，只依赖接口不依赖实现细节。
- **Runtime 不允许反向依赖 Harness 的具体实现。**
- **`shared/` 只放真正跨层通用的基础类型，不作为所有 Protocol 的默认存放位置。**
- **Worker 在组合层完成 Runtime 与 Harness 的依赖注入。**

推论：Runtime 层模块不得 `import` Engine / LangGraph Executor / Tool Executor 等 Harness 实现类来做业务判断。只有 Worker 进程作为宿主装配并调用 `AgentEngine.execute()` 这一入口，Worker 之外的 Runtime 模块不指挥 Graph 走向。

### 2. Checkpoint 一致性

- **LangGraph Postgres Checkpointer** 负责 Graph State 的实际持久化。
- **Runtime Checkpoint Coordinator** 负责 Checkpoint 引用记录的实际持久化、查询和恢复协调。
- **Harness 通过 Runtime Ports 发起 Checkpoint 引用关联或更新请求**，不直接操作 Runtime 数据表，也不直接持久化 Graph State。
- **`execution_checkpoint_ref` 只记录引用和关联元数据**，不重复保存 Graph State，也不修改 Checkpointer 内部表结构。
- **Worker 不直接操作 `execution_checkpoint_ref`。**
- **Checkpointer 已写入但引用记录缺失时，Runtime 恢复流程负责修复。**
- **引用存在但 Checkpointer 实际状态不存在时，Runtime 恢复流程负责识别并处理。**
- **Checkpoint 实际状态以 Checkpointer 为准。**

推论：Checkpoint 有两种且不可混淆 —— Graph State（Checkpointer 所有）与 Checkpoint 引用（Runtime Checkpoint Coordinator 所有）。Harness 通过 Runtime Ports 发起引用关联或更新请求，由 Runtime Checkpoint Coordinator 负责引用记录的实际持久化、查询和恢复协调；Harness 不得直接操作 Runtime 数据表，也不得直接持久化 Graph State。

### 3. AgentEngine 执行契约

统一区分三个对象，**不得混用**：

| 对象 | 含义 | 第一阶段字段 |
|---|---|---|
| `ExecutionContext` | 可信业务执行上下文 | `tenant_id`、`user_id`、`session_id`、`task_id`、`run_id`、`roles`、`permissions`、`request_id`、`conversation_metadata` |
| `ConfigSnapshot` | 本次执行使用的不可变配置快照 | 本次执行所需的模型、Prompt、Tool 等配置引用及配置内容 |
| `RuntimeExecutionContext` | 运行时标识 | `task_id`、`run_id`、`attempt`、`fencing_token` |

约束：

- 身份信息由服务端认证和授权流程注入，**不信任前端或 LLM 自行提供的身份信息**。
- **不传递 ORM 对象、数据库 Session 或完整用户实体。**
- Tenant 配额、并发限制、速率限制由 Runtime 负责，**不放入 `ExecutionContext`**。
- 执行期间**不得因后台配置更新而自动切换快照**。

Fencing Token：

- **Runtime 负责 `fencing_token` 的生成、管理、续租和校验。**
- **Harness 只携带并传递 `fencing_token`，不管理 Lease 和 Heartbeat。**
- Runtime 提供的事件发布、Checkpoint 等受控接口**必须在必要时校验 `fencing_token`**。
- **过期 Worker 不得继续写入 Runtime 状态或产生有效的执行副作用。**

推论：Engine 侧签名中出现 `task_id` / `run_id` / `attempt` / `fencing_token` 时，走 `RuntimeExecutionContext`；可信身份走 `ExecutionContext`；配置走 `ConfigSnapshot`。三者不得塞进同一个宽 dict。

### 4. 命名统一

- **统一使用 `LangGraph Executor`**。**禁止将其简称为 `Graph Executor`**。代码、文档、图示统一使用 `LangGraph Executor`。架构基线文档 §3.2 已同步为 `LangGraph Executor`。

### 5. Agent Worker 定位

- **Agent Worker 是跨层边界上的宿主进程。**
- Worker 负责 **Runtime 相关职责**：任务领取、Lease、Heartbeat、状态更新、ACK。
- Worker **内部装配并调用 Harness 的 Agent Engine**。
- **Agent Engine 的执行逻辑属于 Harness。**
- **不得将 Worker 与 Harness 的组合关系描述成 Runtime 反向依赖 Harness。** 组合发生在 Worker 进程内，不改变分层依赖方向（Runtime 层仍不依赖 Harness 层实现）。

### 允许与禁止的依赖方向

**允许**：

| 依赖 | 说明 |
|---|---|
| Agent Engine → LangGraph Executor | 同层内向下，Engine 是执行入口与装配器 |
| LangGraph Executor → Harness 其他模块 | 经依赖注入与显式接口进入节点，不直接 import 实现类 |
| Agent Engine → Runtime Ports（`runtime/ports/`）→ Checkpoint Coordinator / Event Manager | 跨层向下，只依赖窄接口；经 Ports 发起引用关联/更新请求与事件发布，由 Runtime 侧完成实际持久化，不写 Graph State |
| Runtime Worker → AgentEngine.execute() | Worker 在跨层边界上**装配并调用** Harness 的执行入口；**不构成 Runtime 层反向依赖 Harness 层** |

**禁止**：

| 禁止行为 | 触犯 |
|---|---|
| Runtime 模块依赖 Harness 具体实现 | 依赖方向自上而下 |
| Harness 直接 import Runtime 内部实现模块（应走 Runtime Ports） | Engine → Runtime 接口由 Runtime 定义 |
| 把所有 Protocol 统一堆到 `shared/` | `shared/` 只放真正跨层通用的基础类型 |
| Engine / Executor 直接改 Task / Run 状态、直接 ACK MQ、直接获取 Lease | Engine 与 Runtime 分离；Worker 不绕过 Runtime 改状态 |
| Engine / Executor 直接访问 PG / Redis / MQ 客户端 | 业务模块不直接依赖底层存储 SDK |
| Session / Task / Run 状态混入 LangGraph State | 对话状态与业务任务状态分离 |
| LangGraph Executor 内自行做权限校验、审批判断、凭据解析 | Tool Executor 统一收口；模型不拥有最终权限 |
| Harness 自行管理 Lease / Heartbeat / Worker 状态或校验 Fencing Token | Fencing Token 校验责任属于 Runtime |
| Worker 直接操作 `execution_checkpoint_ref` | Checkpoint 引用由 Runtime Checkpoint Coordinator 维护 |
| Harness 直接写 `execution_checkpoint_ref` 或直接持久化 Graph State | 引用持久化归 Runtime Checkpoint Coordinator；Graph State 归 Checkpointer；Harness 只经 Runtime Ports 发起请求 |

## 模块边界检查清单

逐条核对，任何一条不满足即为架构违规：

- [ ] **Agent Engine 与 Agent Runtime 分离** —— Engine 负责智能执行与任务决策；Runtime 负责任务生命周期、并发调度、状态持久化、Worker 管理、执行恢复。Engine 不直接更新 Task 状态、不直接 ACK RabbitMQ 消息。
- [ ] **LangGraph Executor 与 Harness 分离** —— LangGraph 只做图编排与 Graph State 持久化（经 LangGraph Postgres Checkpointer）；上下文、Middleware、模型路由、工具调用、知识检索由 Harness 组织。（统一称 `LangGraph Executor`，禁止简称为 `Graph Executor`。）
- [ ] **Engine → Runtime 接口由 Runtime 定义** —— 窄接口在 `backend/src/enterprise_agent/runtime/ports/`；Runtime 提供实现；Harness 只依赖接口；Runtime 不反向依赖 Harness；组合发生在 Worker；`shared/` 不作为 Protocol 默认存放位置。
- [ ] **Checkpoint 职责不重叠** —— Checkpointer 负责 Graph State 的实际持久化；Runtime Checkpoint Coordinator 负责引用记录的实际持久化、查询和恢复协调；Harness 只经 Runtime Ports 发起引用关联/更新请求，不直接操作 Runtime 数据表，也不直接持久化 Graph State；`execution_checkpoint_ref` 不重复存 Graph State；Worker 不直接操作该表；恢复以 Checkpointer 实际可用状态为准，引用缺失由 Runtime 修复、引用悬空由 Runtime 识别处理。
- [ ] **执行契约三对象分离** —— `ExecutionContext`（`tenant_id` / `user_id` / `session_id` / `task_id` / `run_id` / `roles` / `permissions` / `request_id` / `conversation_metadata`）/ `ConfigSnapshot`（不可变配置快照）/ `RuntimeExecutionContext`（`task_id` / `run_id` / `attempt` / `fencing_token`）不混用；不传 ORM 对象、DB Session、完整用户实体；配额与限流不进 `ExecutionContext`。
- [ ] **Fencing Token 校验在 Runtime** —— Runtime 负责生成、管理、续租、校验；Harness 只携带传递；过期 Worker 不得写入 Runtime 状态或产生有效副作用。
- [ ] **Tool Definition / Registry 与 Tool Executor 分离** —— Registry 管定义、发现、注册（元数据、JSON Schema、启用状态、风险等级、授权范围）；Executor 管权限校验、审批、凭证解析、幂等、超时、审计。Registry 不执行外部业务操作。
- [ ] **Session / Task / Run 生命周期独立** —— 三者分别管理会话、用户任务、执行尝试，禁止混合进 LangGraph State。
- [ ] **Application Layer 不直接实现 Agent 核心业务逻辑** —— API 层只做校验、鉴权、编排调用与响应转换。
- [ ] **Worker 不绕过 Runtime 直接修改业务状态** —— 所有状态变化经统一状态转换服务。Agent Worker 是跨层宿主，只组合两层，不含业务判断。
- [ ] **业务模块不直接依赖底层存储 SDK** —— 不在业务代码中直接创建 HTTP 客户端、向量库客户端、模型 SDK 客户端，统一走 Integration Layer Adapter。
- [ ] **Integration Layer 负责隔离外部系统差异** —— 协议差异、SDK 差异、认证注入、超时重试、错误码标准化都在此收敛。

### 权限与安全边界

- **LLM 不拥有最终权限**。第一阶段可信身份字段以已确认的 `ExecutionContext` 契约为准，包括 `tenant_id`、`user_id`、`roles`、`permissions` 等，一律服务端注入，LLM 不可修改。部门信息等扩展身份属性，只有在业务确有需要且经过架构确认后才能引入，必须由服务端可信身份体系提供，不得由前端或 LLM 自行提供。
- **三层权限体系**缺一不可：Application Permission（能力开通 / 工具类别 / 知识库）→ Tool Executor Permission（启用状态 / 用户资格 / 租户策略 / 审批 / 凭据）→ Target Business System Permission（业务系统自身的角色、部门、数据范围、业务规则、状态）。
- **MCP 只是通信协议，不代表权限授权**；MCP Server 返回的工具描述与结果均属不可信外部数据。
- **业务系统自身权限必须继续有效**，平台权限不能替代也不能绕过。
- **高风险操作必须经审批**，审批后重新校验身份、权限、参数。
- **凭据不落明文**：不写入 Prompt、Checkpoint、AgentEvent、Langfuse Trace；配置只存安全引用。
- **不允许 LLM 决定检索权限**；知识库过滤条件服务端构建，检索后仍需权限复核。
- **不记录模型内部思维链**；敏感数据脱敏。

## 技术选型约束

已确定的技术栈，不得擅自替换：

| 类别 | 技术 |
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
| Agent 执行 | 自研 Agent Engine（固定单 Agent） |
| 技能扩展 | 自研 Skills Manager（渐进式业务能力加载） |
| 可观测性 | Langfuse（生产化阶段 Prometheus + Grafana） |
| 前端 | Vue 3 + TypeScript + Element Plus |
| UI | Element Plus（聊天前端与管理端共用组件） |
| 部署 | Docker Compose |
| 代理 | Nginx（API 与 SSE 反向代理） |

**不得擅自引入**：Elasticsearch 或其他搜索引擎、Milvus 之外的向量数据库、额外消息队列或缓存系统、Kubernetes、新 Agent 框架、独立 Reranker、多 Agent 平台设施。

确实需要引入新技术时，**先停下**，向用户说明四件事，**等待确认后再动手**：

1. **必要性** —— 现有技术栈为什么做不到
2. **替代方案** —— 有没有不引入新依赖的解法，对比优劣
3. **成本** —— 运维复杂度、部署依赖、学习成本、依赖冲突
4. **影响范围** —— 触及哪些模块、是否动摇架构边界

## 架构设计工作流

用户提出新功能或模块开发任务时，按以下五步推进。

### 第一步：理解需求

- 阅读相关模块代码和架构文档的相关章节。
- 确认功能所属架构层。
- 确认涉及哪些模块、哪些数据表、哪些外部依赖。

### 第二步：分析边界

- 明确每个模块的职责。
- 明确模块对外接口（签名与语义）。
- 明确依赖方向，画出调用链。
- **检查是否存在跨层调用** —— 逐条比对上面的边界清单。
- **检查是否存在重复实现** —— 与已有模块重复的逻辑要合并，不要另起一套。

### 第三步：输出设计建议

- 推荐模块结构（放哪个包、叫什么）。
- 推荐接口设计（方法签名、参数、返回、异常）。
- 说明关键数据流（从入口到落库的完整链路）。
- 说明异常处理与安全要求。
- **明确标注尚未确认的架构决策** —— 不要把自己的假设写成既定设计。

### 第四步：实现前检查

- 涉及**核心架构、数据库模型或跨模块协作**的任务，先完成 Spec（可配合 `/to-spec`）。
- 简单且边界明确的任务不强制创建 Spec，直接做。
- **不允许在架构尚未确认时直接大规模实现** —— 先对齐再落地。

### 第五步：实现后检查

- [ ] 代码是否符合架构约束。
- [ ] 模块职责是否清晰，有没有职责外的东西混进来。
- [ ] 是否引入了不必要的抽象。
- [ ] 是否擅自增加了第三方依赖。
- [ ] 测试是否覆盖关键边界（尤其权限、审批、幂等、并发、故障恢复）。
- [ ] 新增模块是否提供了明确接口、异常处理和测试。

## 架构变更管理

遇到以下情况，**必须暂停并向用户确认**，不得自行推进：

- 修改已经确定的核心技术选型。
- 调整五层架构。
- 合并或拆分核心模块。
- 修改 Session / Task / Run 的核心生命周期。
- 改变 PostgreSQL、Redis、RabbitMQ 的职责划分。
- 引入新的基础设施。
- 改变权限、审批和安全边界。

对于已确定的架构决策，**不得自行推翻**。发现实现与既定架构冲突时：

1. 明确指出冲突点（文件、位置、与哪条决策冲突）。
2. 给出可选路径及其代价。
3. 由用户决定，不要自行绕过。

文档没有明确规定的内容，可以提出建议，但必须标记为**待确认**，不能当作既定架构。

## 架构文档维护

架构相关变更发生后，按变更性质同步检查下列位置（目录分工见 `AGENTS.md` §5.8）：

| 目录 | 职责 | 何时同步 |
|---|---|---|
| `AGENTS.md`（仓库根目录） | 工程规范与已确认决策 | 红线、命名、依赖方向变更 |
| `Enterprise Agent V2.0 架构与实现设计文档.md`（仓库根目录） | 正式架构基线 | **仅在用户确认后**修改；文件不移动、不删除、不重命名 |
| `docs/architecture/` | 整体架构及模块设计 | 模块划分、边界说明变更 |
| `docs/adr/` | 架构决策记录 | 任何新的架构决策；与既有 ADR 冲突须显式提出 |
| `docs/development/` | 开发计划与验收标准 | Phase 划分、验收口径变更 |
| `docs/database/` | 数据库设计文档 | 表结构与约束变更（按需创建） |
| `docs/api/` | 对外 API 契约文档 | 接口契约变更（按需创建） |

**没有经过用户确认，不要擅自修改正式架构基线**（`Enterprise Agent V2.0 架构与实现设计文档.md`）。

对于新的重要架构决策，建议形成 ADR，记录：**背景 / 决策 / 替代方案 / 影响**。

数据库变更走**版本化 SQL 脚本**；禁止用 SQLAlchemy `create_all` 修改已有表结构；不擅自引入 Alembic。

## 与 Matt Pocock Skills 的配合

本 Skill 负责架构约束，**不替代** Matt Pocock Skills。两者叠加使用：

| 场景 | 使用方式 |
|---|---|
| 需求不清晰 | `/grill-me` |
| 基于文档澄清需求 | `/grill-with-docs` |
| 形成技术规格 | `/to-spec` |
| 拆分开发任务 | `/to-tickets` |
| 测试驱动开发 | `/tdd` |
| 执行实现 | `/implement` 或 `/implement-spec` |
| 代码评审 | `/code-review` |

在涉及架构的任务中，**优先应用 enterprise-architecture 的约束**：可以先用 `/grill-me` 或 `/to-spec` 澄清需求，但设计结论必须过一遍本 Skill 的边界清单和技术选型约束。

## 快速自查

交付前问自己四个问题：

1. 这个改动落在哪一层？依赖方向对吗？
2. 有没有跨层调用或重复实现？
3. 有没有引入新的依赖或基础设施？
4. 架构文档没有规定的地方，我是不是标了"待确认"？
