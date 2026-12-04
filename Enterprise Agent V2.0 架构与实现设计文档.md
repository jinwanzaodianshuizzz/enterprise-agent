# Enterprise Agent V2.0 架构与实现设计文档

- **项目名称：** Enterprise Agent
- **架构版本：** V2.0
- **架构定位：** 固定单 Agent + LangGraph + 自研 Agent Engine / Harness + 企业级 Agent Runtime
- **部署模式：** 企业私有化部署 + 外部模型 API（Hybrid）
- **并发目标：** 多租户、多用户、多会话，支持 Worker 横向扩展，初期面向 100～1000 用户规模
- **开发模式：** 模块化单体 + 独立 Worker / Scheduler 进程
- **核心原则：** 核心组件优先采用开源技术，业务能力模块化，执行过程可恢复、可观测、可审计，避免过度设计

---

## 一、项目定位与核心设计原则

### 1.1 项目定位

Enterprise Agent 是一个面向企业内部员工及外部企业客户的通用智能助手应用。

通过统一的自然语言交互入口，连接企业内部 OA、ERP、CRM、财务、资金管理、工单管理及企业知识库等系统，为用户提供：

1. 企业制度、业务流程及知识问答。
2. 企业业务数据查询。
3. 多业务系统信息查询与汇总。
4. 业务流程辅助办理。
5. 业务操作指令生成与执行。
6. 多步骤任务规划与执行。
7. 企业文档检索、分析与总结。
8. 基于企业权限体系的安全业务操作。

系统不是一个允许用户自由创建、编排和管理多个 Agent 的 Agent Platform，而是一个具有统一执行引擎、统一权限控制和统一运行时的 Enterprise Agent Application。

### 1.2 固定单 Agent 架构

整个系统只有一个固定的 Enterprise Agent。

通过 LangGraph 构建固定 Graph，通过配置驱动 Agent 的运行行为。

允许配置：

- LLM Provider、Model、Temperature、Token 限制。
- System Prompt 和任务路由 Prompt。
- 工具定义、工具启用状态和授权范围。
- 知识库关联及检索参数。
- 上下文管理策略。
- Token 预算和并发限制。
- 高风险操作及审批策略。
- 超时、重试及错误处理策略。

上述配置均用于调整同一个 Agent 的运行行为，不代表创建新的 Agent。

固定单 Agent 不意味着 Graph 内部只有一个 Node，也不限制未来增加受控 Skills、Memory、MCP 工具或其他扩展能力。

### 1.3 核心架构原则

**原则一：Agent 与 Runtime 分离**

Agent 负责智能执行和任务决策，Runtime 负责任务生命周期、并发调度、状态持久化、Worker 管理和执行恢复。

**原则二：Graph 与 Harness 分离**

LangGraph 负责图执行，Agent Engine 负责统一执行入口，Harness 负责组织 Agent 所需的上下文、模型、工具、知识检索和安全治理能力。

**原则三：工具定义与工具执行分离**

Tool Registry 负责工具定义、发现和注册，Tool Executor 负责权限校验、审批、幂等、执行和审计。

**原则四：对话状态与业务任务状态分离**

Session、Task、Run 分别管理会话、用户任务和实际执行尝试，不允许将所有状态混合在 LangGraph State 中。

**原则五：模型不拥有最终权限**

LLM 只负责理解和生成工具调用意图，实际工具执行必须经过服务端权限、租户策略、审批和业务系统权限校验。

**原则六：模块化单体优先**

第一阶段不拆分大量微服务，通过模块边界、接口抽象和独立进程实现未来平滑拆分。

**原则七：持久化优先**

PostgreSQL 是 Runtime 核心状态事实来源，Redis 不作为任务、审批、消息历史和 Checkpoint 的唯一持久化存储。

### 1.4 架构边界

第一阶段不实现：

- 多 Agent 创建、注册和管理平台。
- Agent Registry、Agent Factory、Agent Version。
- 任意 Python 代码执行和动态 Subagent。
- 复杂浏览器自动化。
- 完整 Skills Sandbox。
- 复杂知识图谱。
- 大规模微服务拆分。
- 非必要的 Elasticsearch、独立 Reranker、额外消息队列和缓存系统。

---

## 二、整体架构设计

### 2.1 五层架构

系统采用五层架构：

1. Application Layer：应用接入层。
2. Agent Harness Layer：Agent 能力与执行层。
3. Agent Runtime Layer：Agent 运行时层。
4. Integration Layer：外部系统集成层。
5. Infrastructure Layer：基础设施层。

各层职责清晰，通过定义明确的接口进行依赖。

### 2.2 整体架构图

```mermaid
flowchart TB
    subgraph A["Application Layer"]
        API["FastAPI API Gateway"]
        AUTH["Authentication / Tenant Context"]
        SSE["SSE Gateway"]
        ADMIN["Admin Configuration API"]
    end

    subgraph H["Agent Harness Layer"]
        ENGINE["Enterprise Agent Engine"]
        GRAPH["LangGraph Executor"]
        CTX["Context Manager"]
        MID["Middleware Engine"]
        REG["Tool Registry"]
        EXEC["Tool Executor"]
        KNOW["Knowledge Retriever"]
        MODEL["Model Manager"]
        APPROVAL["Approval Manager"]
        SKILL["Skills Manager - Future"]
        MEMORY["Memory Manager - Future"]
    end

    subgraph R["Agent Runtime Layer"]
        SESSION["Session Manager"]
        TASK["Task Manager"]
        RUN["Run Manager"]
        EVENT["Event Manager"]
        CHECK["Checkpoint Coordinator"]
        PORTS["Runtime Ports"]
        SCHED["Scheduler"]
        LEASE["Lease / Heartbeat / Recovery"]
        POOL["Worker Pool Manager"]
    end

    subgraph W["Worker Pools"]
        AW["Agent Worker"]
        TW["Tool Worker"]
        RW["RAG Worker"]
        MW["Maintenance Worker"]
    end

    subgraph I["Integration Layer"]
        REST["REST Adapter"]
        MCP["MCP Adapter"]
        LLM["LLM Adapter"]
        EMB["Embedding Adapter"]
        MILVUS["Milvus Adapter"]
        STORAGE["Object Storage Adapter"]
        CRED["Credential Resolver"]
    end

    subgraph INF["Infrastructure Layer"]
        PG["PostgreSQL"]
        REDIS["Redis"]
        MQ["RabbitMQ"]
        MV["Milvus"]
        MINIO["MinIO / S3"]
        LF["Langfuse"]
    end

    API --> AUTH
    API --> SESSION
    API --> TASK
    ADMIN --> PG
    SSE --> EVENT

    TASK --> MQ
    MQ --> POOL
    POOL --> AW
    POOL --> TW
    POOL --> RW
    POOL --> MW

    AW --> ENGINE
    ENGINE --> GRAPH
    ENGINE --> CTX
    ENGINE --> MID
    ENGINE --> REG
    ENGINE --> EXEC
    ENGINE --> KNOW
    ENGINE --> MODEL
    ENGINE --> APPROVAL

    EXEC --> REG
    EXEC --> REST
    EXEC --> MCP
    EXEC --> CRED

    KNOW --> MILVUS
    KNOW --> EMB

    ENGINE --> PORTS
    PORTS --> CHECK
    PORTS --> EVENT

    SESSION --> PG
    TASK --> PG
    RUN --> PG
    EVENT --> PG
    CHECK --> PG

    EVENT --> REDIS
    SCHED --> PG
    SCHED --> MQ
    LEASE --> REDIS
    POOL --> MQ

    REST --> CRED
    MCP --> CRED
    LLM --> CRED

    PG --> LF
    ENGINE --> LF
    INF --> PG
    INF --> REDIS
    INF --> MQ
    INF --> MV
    INF --> MINIO
```

说明：

- SSE Gateway 属于 Application Layer 的接入能力。
- Event Manager 属于 Runtime，负责事件持久化、序号管理和事件读取。
- Agent Engine 属于 Harness 的统一执行入口。
- Worker 只负责承载 Runtime 分配的执行任务。
- Agent Harness 不负责 HTTP 接入、用户登录和任务调度。
- Integration Layer 屏蔽外部协议和 SDK 差异。
- **Agent Worker 是跨层边界上的宿主进程**：在 Worker 内部完成 Runtime 与 Harness 的依赖注入（组合），再调用 Agent Engine。图中 `AW --> ENGINE` 表示宿主进程的装配调用，**不表示 Runtime 层反向依赖 Harness 层**。
- **Runtime Ports 是 Harness 与 Runtime 之间的唯一依赖通道**：窄接口统一定义在 `backend/src/enterprise_agent/runtime/ports/`，由 Runtime 提供实现；Harness 只依赖接口，不依赖 Runtime 内部实现。图中 `ENGINE --> PORTS --> CHECK / EVENT` 表示该方向。
- Runtime 内部模块之间、Runtime 与 Harness 之间的直接跨层 `import` 均不允许。

### 2.3 Application Layer

负责所有外部请求接入。

核心模块：

| 模块 | 职责 |
|---|---|
| API Gateway | HTTP API、请求校验、统一异常处理 |
| Authentication | 登录认证、JWT 校验 |
| Tenant Context | 租户身份和可信用户上下文注入 |
| SSE Gateway | 流式推送、断线重连、事件补发 |
| Admin API | Agent 配置、工具、知识库、模型管理 |
| Application Service | 统一业务应用服务入口 |

Web 前端、Python SDK 和外部业务系统均通过 Application Service 访问核心业务能力。

不允许不同入口重复实现 Session、Task、权限等业务规则。

### 2.4 Agent Harness Layer

这是系统的核心智能执行层。

负责：

- Agent 执行入口。
- LangGraph Graph 构建和执行。
- 上下文构建与压缩。
- 模型调用和模型路由。
- 工具发现和执行。
- 知识库检索。
- 审批控制。
- Middleware 横切治理。
- Agent 执行事件转换。

不负责：

- HTTP 请求接入。
- 登录和租户认证。
- Session 持久化管理。
- Task 调度。
- Worker 生命周期管理。
- RabbitMQ 消费管理。

### 2.5 Agent Runtime Layer

负责 Agent 任务的可靠运行。

核心模块：

- Session Manager。
- Task Manager。
- Run Manager。
- Worker Pool Manager。
- Scheduler。
- Lease Manager。
- Heartbeat Manager。
- Recovery Manager。
- Checkpoint Coordinator。
- Event Manager。
- Concurrency Limiter。

Runtime 不参与 LLM 的具体推理逻辑，也不直接实现业务工具。

### 2.6 Integration Layer

统一封装外部协议和基础设施访问。

| Adapter | 职责 |
|---|---|
| REST Adapter | 对接企业已有 REST API |
| MCP Adapter | 对接企业 MCP Server |
| LLM Adapter | 统一模型调用接口 |
| Embedding Adapter | 统一 Embedding 调用接口 |
| Milvus Adapter | 向量数据库访问 |
| Object Storage Adapter | MinIO / S3 / 本地存储 文件访问 |
| Credential Resolver | 安全凭据解析 |

不强制所有业务系统改造成 MCP Server。

已有 REST API 直接通过 REST Adapter 接入，支持 MCP 的系统通过 MCP Adapter 接入。

---

## 三、Agent Engine 与 Harness 详细设计

### 3.1 Agent Engine 定位

Agent Engine 是固定 Enterprise Agent 的统一执行入口。

它负责将配置、上下文、模型、工具、知识检索和安全治理能力装配起来，驱动 LangGraph 完成一次 Agent 执行。

Agent Engine 依赖三类上下文对象，三者职责不同，不得混用：

| 对象 | 含义 | 第一阶段字段 |
|---|---|---|
| `ExecutionContext` | 可信业务执行上下文 | `tenant_id`、`user_id`、`session_id`、`task_id`、`run_id`、`roles`、`permissions`、`request_id`、`conversation_metadata` |
| `ConfigSnapshot` | 不可变配置快照 | 本次执行所需的模型、Prompt、Tool 等配置引用及配置内容 |
| `RuntimeExecutionContext` | 运行时标识 | `task_id`、`run_id`、`attempt`、`fencing_token` |

建议接口：

```python
class AgentEngine:

    async def initialize(
        self,
        config_snapshot: ConfigSnapshot,
        runtime_context: RuntimeExecutionContext
    ) -> None:
        """绑定本次执行的不可变配置快照与运行时标识。"""

    async def execute(
        self,
        execution_context: ExecutionContext,
        runtime_context: RuntimeExecutionContext
    ) -> None:
        """执行一次 Agent 运行。"""

    async def resume(
        self,
        execution_context: ExecutionContext,
        runtime_context: RuntimeExecutionContext,
        resume_command: ResumeCommand
    ) -> None:
        """从审批通过、人工干预等恢复点继续执行。"""

    async def cancel(
        self,
        execution_context: ExecutionContext,
        runtime_context: RuntimeExecutionContext
    ) -> None:
        """响应取消请求，停止当前执行。"""
```

上下文对象约束：

- `ExecutionContext` 中的身份信息由服务端认证与授权流程注入，**不信任前端或 LLM 自行提供的身份信息**。
- `ExecutionContext` **不传递 ORM 对象、数据库 Session 或完整用户实体**，只传递执行所需的标量与轻量结构。
- Tenant 配额、并发限制、速率限制由 Runtime 负责，**不放入 `ExecutionContext`**。
- `ConfigSnapshot` 在执行期间**不得因后台配置更新而自动切换**。
- `RuntimeExecutionContext` 中的 `fencing_token` 由 Harness **携带并传递**，Harness 不管理 Lease 与 Heartbeat，也不自行校验 Fencing Token。

Agent Engine 不直接负责 Task 状态更新和 RabbitMQ ACK。

这些工作属于 Runtime Worker 的职责。

### 3.2 LangGraph Executor

第一版采用固定 LangGraph Graph。

主流程：

```mermaid
flowchart TD
    START([Start]) --> LOAD[Load Trusted Context]
    LOAD --> INTENT[Intent Recognition]
    INTENT --> ROUTE{Intent Routing}

    ROUTE --> CHAT[General Conversation]
    ROUTE --> RAG[Knowledge Retrieval]
    ROUTE --> TOOL[Business Tool]
    ROUTE --> COMPLEX[Complex Task]

    CHAT --> FORMAT[Response Formatting]
    RAG --> FORMAT
    TOOL --> FORMAT
    COMPLEX --> PLAN[Task Planning]

    PLAN --> EXEC[Tool / RAG Execution]
    EXEC --> CHECK{Need Continue?}

    CHECK -->|Yes| PLAN
    CHECK -->|No| FORMAT

    FORMAT --> SAFETY[Output Safety Check]
    SAFETY --> END([End])
```

LangGraph Executor 允许多轮工具调用和条件路由。

必须设置：

- 最大 LangGraph Executor 迭代次数。
- 最大工具调用次数。
- 单次模型调用超时。
- 总任务执行超时。
- 最大上下文 Token。
- 最大工具结果长度。

意图不明确时，允许通过澄清节点向用户收集必要参数。

涉及高风险操作时，不允许模型绕过 Approval Manager 直接执行。

### 3.3 EnterpriseAgentState

统一定义 Graph State。

建议结构：

```python
class EnterpriseAgentState(TypedDict):

    # Execution Identity
    session_id: str
    task_id: str
    run_id: str
    thread_id: str

    # Trusted Context
    tenant_id: str
    user_id: str
    roles: list[str]
    departments: list[str]

    # Conversation
    messages: list
    conversation_summary: str

    # Intent
    intent: str
    intent_confidence: float
    user_query: str

    # RAG
    retrieved_documents: list
    retrieval_metadata: dict

    # Tool
    tool_calls: list
    tool_results: list

    # Approval
    approval_status: str
    approval_request_id: str

    # Execution
    iteration_count: int
    execution_status: str

    # Result
    final_answer: str
    error: dict
```

设计约束：

1. State 不保存无限增长的全量业务数据。
2. 大体积工具结果保存引用或摘要。
3. tenant_id、user_id、roles 由服务端注入。
4. LLM 不能修改可信身份字段。
5. 敏感凭据不允许进入 State。
6. 关键业务参数应保存在结构化 Task Context 中。
7. State 中的数据必须考虑 Checkpoint 和 Trace 的敏感信息风险。

### 3.4 Middleware Engine

参考可组合 Middleware 的设计，将 Agent 执行过程中的横切能力抽象为独立中间件。

建议包括：

| Middleware | 职责 |
|---|---|
| Identity Middleware | 注入可信用户身份 |
| Tenant Middleware | 租户上下文 |
| Context Middleware | 上下文构建 |
| Model Middleware | 模型配置与调用治理 |
| Token Middleware | Token 预算 |
| Timeout Middleware | 超时控制 |
| Retry Middleware | 可重试异常处理 |
| Trace Middleware | Trace 上下文 |
| Safety Middleware | 输入输出安全检查 |
| Error Middleware | 异常转换和统一处理 |

中间件不负责替代 Tool Executor 的最终权限判断。

---

## 四、Context Manager 上下文管理体系

### 4.1 设计目标

借鉴 WeKnora 的 Context Compaction 思路，将上下文管理从简单的历史消息读取升级为完整的 Context Engineering。

### 4.2 模块拆分

| 模块 | 职责 |
|---|---|
| Context Builder | 构建当前模型上下文 |
| Token Estimator | 估算 Token 使用量 |
| Context Policy | 上下文预算策略 |
| Context Compressor | 历史对话摘要压缩 |
| Message Pruner | 清理冗余消息和工具结果 |
| Context Selector | 选择相关历史信息 |
| Context Store | 上下文数据持久化与读取 |

### 4.3 上下文分层

建议分为：

1. System Context：固定 Agent 系统提示词。
2. Runtime Context：Task、Run、可信身份等运行信息。
3. User Context：用户偏好和业务范围。
4. Session Context：当前会话摘要和历史消息。
5. Knowledge Context：当前任务检索到的文档。
6. Tool Context：当前任务工具执行结果。
7. Task Context：当前任务结构化参数和执行进度。

### 4.4 Context 构建流程

```text
校验 Session 归属
        |
加载可信 User Context
        |
加载 Task Context
        |
加载 Session History
        |
加载 LangGraph Checkpoint
        |
Context Selector
        |
Token Estimator
        |
是否超过 Token Budget
        |
   +----+----+
   |         |
   否        是
   |         |
   |    Context Compressor
   |    Message Pruner
   |         |
   +----+----+
        |
  Context Builder
        |
  生成最终上下文
        |
  LangGraph Execution
```

### 4.5 压缩规则

- System Prompt 永远保留。
- 可信身份信息不能被摘要替代。
- 最近 N 轮对话优先保留完整消息。
- 较早对话可以压缩成摘要。
- 已完成工具调用的中间输出可以清理。
- 当前任务必要参数必须结构化保留。
- 正在审批或执行中的任务不能丢失关键状态。
- 压缩后的上下文需要保留消息来源和必要引用。

第一阶段实现 Token Estimator、Context Builder、Message Pruner 和基础 Context Compressor。

---

## 五、Tool Registry 与 Tool Executor

### 5.1 工具系统整体设计

借鉴 WeKnora ToolRegistry 的设计，将工具系统拆分为：

1. Tool Definition。
2. Tool Registry。
3. Tool Executor。
4. Tool Adapter。
5. Tool Audit。

**分层归属**：Tool Definition / Tool Registry / Tool Executor 属 **Harness 层**；Tool Audit 的**产生**在 Harness，**持久化**经 Runtime 受控接口。Tool Adapter 分两层落地 —— **适配点**（工具调用形态到协议调用的转换、结果标准化）位于 Harness 层 `harness/tools/adapters/`（§18）；**协议客户端与凭据解析**（REST / MCP / Credential Resolver）位于 Integration Layer（`integration/rest/`、`integration/mcp/`、`integration/credential/`，§2.6 / §15）。

### 5.2 Tool Registry

负责工具定义和发现，不直接执行外部业务操作。

核心职责：

- 工具注册和注销。
- 工具元数据管理。
- 工具名称唯一性校验。
- JSON Schema 管理。
- 工具分类和标签。
- 工具启用状态。
- 工具版本和配置修订记录。
- 工具能力发现。
- 当前用户可用工具筛选。

建议工具定义：

```python
class ToolDefinition:

    name: str
    description: str

    input_schema: dict

    tool_type: str
    risk_level: str

    enabled: bool
    approval_required: bool

    timeout_seconds: int
    retry_policy: dict

    adapter_type: str
    adapter_config: dict
```

工具定义中的 adapter_config 不允许直接保存明文凭据。

### 5.3 Tool Executor

所有工具必须统一经过 Tool Executor。

执行流程：

```text
LLM Tool Call
      |
Tool Registry 查询
      |
工具启用状态检查
      |
固定 Agent 工具绑定校验
      |
JSON Schema 参数校验
      |
加载 Trusted UserContext
      |
租户权限校验
      |
用户工具权限校验
      |
风险等级判断
      |
是否需要审批
      |
安全凭据解析
      |
REST / MCP / Built-in 调用
      |
结果标准化
      |
输出长度控制
      |
执行记录与审计记录
      |
返回 Graph
```

### 5.4 三层权限体系

**第一层：Application Permission**

- 用户是否允许使用 Enterprise Agent。
- 租户是否开通对应能力。
- 是否允许访问指定知识库。
- 是否允许使用指定工具类别。

**第二层：Tool Executor Permission**

- 工具是否启用。
- 用户是否具有工具使用资格。
- 是否符合租户工具策略。
- 是否需要人工审批。
- 凭据是否有效。

**第三层：Target Business System Permission**

- OA、ERP、财务等系统再次验证用户身份。
- 角色权限。
- 部门和组织范围。
- 数据访问范围。
- 业务规则。
- 操作状态。

MCP 只是工具通信协议，不代表调用者具有业务权限。

### 5.5 工具类型

| 类型 | 用途 |
|---|---|
| Built-in Tool | 内置计算、日期、格式转换等 |
| REST Tool | 调用企业现有 REST API |
| MCP Tool | 调用 MCP Server 暴露的工具 |
| Knowledge Tool | 知识库检索 |
| Async Tool | 长耗时、独立异步业务操作 |

普通短时工具直接由 Tool Executor 调用。

需要独立执行、长时间等待或独立重试的工具才进入 Tool Worker Pool。

### 5.6 工具安全与幂等

所有具有业务副作用的工具必须具备：

- 业务幂等键。
- 参数完整性校验。
- 超时控制。
- 重试策略。
- 外部业务状态查询。
- 执行结果确认。
- 操作审计。
- 敏感参数脱敏。

不能将 RabbitMQ 的消息 ACK 或 LangGraph Checkpoint 当作业务 Exactly Once 的保证。

### 5.7 工具错误契约

REST、MCP、内置工具统一使用 **ToolResult / ToolError** 契约，**不得各工具自定错误格式**（见 ADR-0010）。

**ToolResult** 至少包含：

| 字段 | 说明 |
|---|---|
| `success` | 是否执行成功 |
| `data` | 成功时的业务数据 |
| `error` | 失败时的 ToolError 对象；成功时为空 |
| `metadata` | 附加信息（耗时、调用 ID、外部系统响应标识等） |

**ToolError** 至少包含：

| 字段 | 说明 |
|---|---|
| `code` | 错误码 |
| `category` | 错误分类，取值见下表 |
| `message` | **面向 Agent 的**安全错误信息 |
| `retryable` | 是否可重试 |
| `details` | 内部诊断信息（**不返回给 LLM**） |

**统一错误分类（枚举）**：

`VALIDATION_ERROR` / `AUTHENTICATION_ERROR` / `PERMISSION_DENIED` / `APPROVAL_REQUIRED` / `RESOURCE_NOT_FOUND` / `RATE_LIMITED` / `TIMEOUT` / `UPSTREAM_ERROR` / `INTERNAL_ERROR`

约束：

- 工具错误需**区分面向 Agent 的安全错误信息与内部诊断信息**。
- **不得将密钥、敏感请求头和内部堆栈直接返回给 LLM。**
- 重试策略**必须考虑工具的幂等性**。

---

## 六、Approval Manager 审批体系

### 6.1 模块定位

Approval Manager 负责 Agent 高风险操作的人机协同和审批状态管理。

审批必须独立于 Redis 和单次 Graph 内存状态，持久化到 PostgreSQL。

### 6.2 风险等级

| 风险等级 | 示例 | 处理方式 |
|---|---|---|
| LOW | 查询业务数据 | 直接执行 |
| MEDIUM | 生成报表、创建草稿 | 按租户策略执行 |
| HIGH | 提交审批、业务数据修改 | 确认或审批 |
| CRITICAL | 付款、转账、删除重要数据 | 强制审批及业务系统最终授权 |

### 6.3 审批执行流程

```text
Agent 生成工具调用
       |
Tool Executor
       |
Risk Policy
       |
Approval Required?
       |
       +---- No ----> Execute
       |
       +---- Yes
              |
       创建 Approval Request
              |
       Graph Interrupt
              |
       Task WAITING_APPROVAL
              |
       用户或审批人处理
              |
       审批结果持久化
              |
       Scheduler / Resume
              |
       重新校验身份、权限、参数
              |
       执行业务工具
              |
       记录审计结果
```

### 6.4 审批约束

- 审批请求必须关联 Task、Run 和 Tool Call。
- 审批人身份由服务端认证。
- 审批请求有有效期：**默认 24 小时，且必须可配置**（见 ADR-0008）。超时判定有确定时刻，不允许"暂定"式约定。
- 参数变更后必须重新审批。
- 审批后重新校验业务权限。
- 审批通过不代表业务系统一定允许执行。
- 拒绝、超时、取消均需要持久化。
- 通过 LangGraph interrupt / Command 恢复执行。

---

## 七、Tool Skills 扩展体系

### 7.1 设计目标

借鉴 WeKnora 的 Skills 和 Progressive Disclosure 思想，为固定 Enterprise Agent 增加可组合的业务技能。

Skills 是业务知识和操作流程的组织方式，不是新的 Agent。

### 7.2 Skill 分层加载

Level 1：Skill Metadata。

启动时加载轻量信息：

```yaml
name: payment-query
description: 查询企业付款指令及执行状态
```

Level 2：Skill Instructions。

确定需要该 Skill 后加载：

- 业务流程。
- 参数要求。
- 操作步骤。
- 风险注意事项。
- 可使用工具。

Level 3：Skill Resources。

执行时按需加载：

- 业务模板。
- API 参考文档。
- 示例。
- 相关知识资料。

### 7.3 第一阶段实现边界

第一版只支持说明型 Skills。

不支持：

- 任意 Python 脚本执行。
- 动态加载不可信代码。
- 无限制的工具权限。
- 任意修改 Agent Graph。

Skill 本身不拥有权限，实际工具调用仍然必须经过 Tool Executor。

---

## 八、Memory 长期记忆体系

### 8.1 设计原则

借鉴 WeKnora 的 Memory 设计，但不将长期记忆作为第一阶段的核心功能。

区分：

| 记忆类型 | 内容 | 生命周期 |
|---|---|---|
| Session Memory | 当前会话信息 | 会话生命周期 |
| User Memory | 用户偏好、确认过的习惯 | 长期 |
| Enterprise Memory | 租户范围内可复用的信息 | 长期 |

### 8.2 与 RAG 的区别

RAG 知识库保存企业文档和权威业务知识。

Memory 保存从交互中提取的、有明确来源和适用范围的用户偏好、事实和历史任务信息。

二者不能混用。

### 8.3 安全约束

- 用户记忆必须按 user_id 隔离。
- 企业记忆必须按 tenant_id 隔离。
- 记忆召回必须经过权限检查。
- 不将密码、密钥等敏感凭据写入 Memory。
- 不将未经确认的模型推测作为确定事实保存。
- 支持记忆有效期和用户删除机制。

第一版只实现 Session Context，预留 Memory Provider 接口。

---

## 九、Agent Runtime 生命周期与任务执行

### 9.1 Session、Task、Run 三层模型

**Session**

用户的一段持续对话，对应一个 LangGraph thread_id。

一个 Session 可以产生多个 Task。

**Task**

用户提交的一次业务任务，具有完整生命周期。

建议状态：

- QUEUED
- RUNNING
- WAITING_APPROVAL
- RETRYING
- SUCCEEDED
- FAILED
- CANCEL_REQUESTED
- CANCELLED

**Run**

Task 的一次实际执行尝试。

每次重试 Task ID 不变，创建新的 Run，attempt 递增。

建议状态：

- PENDING
- RUNNING
- WAITING_APPROVAL
- SUCCEEDED
- FAILED
- CANCELLED
- LOST

### 9.2 Session 并发约束

同一个 Session 同一时刻只允许一个活动 Run。

不同 Session 可以并行执行。

Session 执行锁由 PostgreSQL 持久化锁记录或可靠的协调机制管理。

不能只依赖 Redis Lock 实现最终并发安全。

### 9.3 Worker Pool

借鉴 WeKnora 的任务队列隔离思想。

第一阶段划分四类 Worker Pool：

| Worker Pool | 职责 |
|---|---|
| Agent Worker Pool | LangGraph Agent 执行 |
| Tool Worker Pool | 长耗时异步工具执行 |
| RAG Worker Pool | 文档解析、Embedding、索引 |
| Maintenance Worker Pool | 任务恢复、超时检测、数据清理 |

每个 Pool 通过独立 RabbitMQ Queue 进行任务分发。

```text
RabbitMQ
    |
    +-- agent.queue
    |      |
    |      +-- Agent Worker Pool
    |
    +-- tool.queue
    |      |
    |      +-- Tool Worker Pool
    |
    +-- rag.queue
    |      |
    |      +-- RAG Worker Pool
    |
    +-- maintenance.queue
           |
           +-- Maintenance Worker
```

各 Pool 支持独立配置：

- Worker 数量。
- 最大并发数。
- Prefetch。
- 超时。
- 重试次数。
- 消息死信策略。

第一阶段可以使用独立进程部署，不需要拆成微服务。

### 9.4 Worker 执行流程

```text
RabbitMQ Consumer
       |
获取 Task Message
       |
查询 PostgreSQL Task
       |
校验 Task 状态
       |
获取 Session Lock
       |
获取 Worker Lease
       |
创建 / 恢复 Run
       |
加载 Config Snapshot
       |
初始化 Agent Engine
       |
执行 LangGraph Executor
       |
Heartbeat
       |
保存 Graph State
       |  （LangGraph Postgres Checkpointer）
维护 Checkpoint 引用
       |  （Runtime Checkpoint Coordinator）
       |
持久化 Agent Event
       |  （Runtime Event Manager）
       |
更新 Run / Task 状态
       |
释放 Lease / Lock
       |
RabbitMQ ACK
```

责任归属说明：

- **Graph State 的实际持久化**由 LangGraph Postgres Checkpointer 负责。
- **Checkpoint 引用关系**（Run 与 Checkpoint 的关联与执行元数据）由 Runtime Checkpoint Coordinator 负责维护、查询与恢复协调。
- `execution_checkpoint_ref` **只记录引用与关联元数据，不重复保存 Graph State**。
- **Worker 不直接操作 `execution_checkpoint_ref`**，只通过 Runtime 提供的受控接口间接生效。
- Checkpointer 已写入但引用记录缺失时，由 **Runtime 恢复流程修复引用**；引用存在但 Checkpointer 实际状态不存在时，由 **Runtime 恢复流程识别并处理**。
- **Checkpoint 实际状态一律以 Checkpointer 为准**。

### 9.5 Lease、Heartbeat 和 Fencing Token

Lease 用于标识 Worker 在一段时间内持有执行权。

Heartbeat 定期续约。

Fencing Token 用于阻止失效 Worker 恢复后继续写入。

每次获取执行权时分配递增的 fencing_token。

所有关键状态写入必须校验当前 token，避免旧 Worker 覆盖新 Worker 的执行结果。

建议使用 PostgreSQL 原子条件更新保证关键写入的最终一致性。

### 9.6 故障恢复

Scheduler 定期检查：

- RUNNING Task 是否超时。
- Worker Heartbeat 是否过期。
- Lease 是否失效。
- Run 是否异常中断。
- RabbitMQ 是否存在未确认消息。
- Task 是否需要恢复。

恢复策略：

1. 确认旧 Worker 已失去执行权。
2. 通过 Fencing Token 阻止旧 Worker 写入。
3. 查询最近 Checkpoint。
4. 检查是否存在未完成的外部业务操作。
5. 判断当前 Run 是否可以恢复。
6. 无法恢复时创建新的 Run。
7. 对外部业务操作先执行状态查询和幂等检查。
8. 更新 Task 状态并重新投递。

LangGraph Checkpointer 只负责 Graph 状态持久化，不保证外部业务操作 Exactly Once。

---

## 十、Knowledge Pipeline 与 RAG 架构

### 10.1 技术选型

- 文档解析：MinerU。
- 文件存储：MinIO / S3；统一 ObjectStorageProvider 接口，支持本地存储 Provider（可选，用于无 MinIO 的开发与轻量私有化部署）。
- 元数据：PostgreSQL。
- Embedding：Ollama + Qwen3-Embedding。
- 向量数据库：Milvus。
- Sparse 检索：Milvus BM25 Function。
- 混合检索：Milvus Hybrid Search。
- 排序融合：RRF。
- 独立 Reranker：第一阶段不引入。

### 10.2 知识库处理 Pipeline

借鉴 WeKnora 的文档处理和知识富化思路。

```mermaid
flowchart TD
    A["Document Upload"] --> B["File Validation"]
    B --> C["MinIO Storage"]
    C --> D["MinerU Parser"]
    D --> E["Document Cleaner"]
    E --> F["Chunking Engine"]
    F --> G["Metadata Enrichment"]
    G --> H["Embedding Engine"]
    H --> I["Milvus Indexing"]
    I --> J["Knowledge Evaluator"]
    J --> K["Publish Knowledge"]
```

核心模块：

| 模块 | 职责 |
|---|---|
| Document Ingestion | 文档上传、校验 |
| Document Parser | MinerU 解析 |
| Document Cleaner | 文本清洗 |
| Chunking Engine | 文档切片 |
| Metadata Enrichment | 摘要、标签、关键词 |
| Embedding Engine | Dense 向量生成 |
| Indexing Engine | Dense / Sparse 索引 |
| Knowledge Evaluator | 检索质量评估 |
| Document Version Manager | 文档版本管理 |

### 10.3 文档生命周期

文档状态：

- UPLOADED
- PARSING
- PARSED
- CHUNKING
- EMBEDDING
- INDEXING
- PUBLISHED
- FAILED
- DELETED

支持：

- 文档版本管理。
- Chunk 版本追踪。
- 增量索引。
- 索引失败重试。
- 文档删除联动。
- 重新解析。
- 知识库发布和下线。

### 10.4 Hybrid Search

使用 Milvus 同时承载 Dense 和 Sparse 检索。

Dense：

Ollama + Qwen3-Embedding。

Sparse：

Milvus BM25 Function，将原始文本转换成 Sparse Vector。

检索流程：

```text
User Query
    |
Query Preprocessing
    |
    +---- Dense Search
    |
    +---- BM25 Sparse Search
    |
    +---- RRF Fusion
    |
    +---- Top K Results
    |
Permission Recheck
    |
Context Assembly
    |
LLM Generation
```

初始实验参数：

| 参数 | 初始值 |
|---|---|
| Dense Top K | 50 |
| BM25 Top K | 50 |
| RRF k | 60 |
| Fusion Top K | 20 |
| 最终上下文 Top K | 5～10 |

具体参数需要根据真实企业问题集进行评估。

重点指标：

- Recall@K
- MRR
- NDCG
- Retrieval Latency
- Answer Grounding
- Citation Accuracy

第一阶段不引入独立 Cross-Encoder Reranker。

### 10.5 多租户和权限隔离

所有知识库检索必须使用服务端构建的过滤条件。

过滤依据：

- tenant_id
- user_id
- role
- department
- knowledge_base_id
- document_access_policy

不允许 LLM 决定检索权限。

检索完成后仍然需要执行权限复核。

### 10.6 RAG 与 Agent 执行路径分离

同一个 Enterprise Agent 根据任务复杂度选择不同路径。

| 场景 | 执行路径 |
|---|---|
| 普通知识问答 | 轻量 RAG Pipeline |
| 简单业务查询 | Tool Pipeline |
| 复杂跨系统任务 | LangGraph Agent Loop |
| 业务操作 | LangGraph + Tool Executor + Approval |

这是执行路径的不同，不代表存在多个 Agent。

---

## 十一、SSE Event Manager

### 11.1 统一 AgentEvent

LangGraph 原始事件通过 Event Projector 转换成统一 AgentEvent。

事件类型：

- TASK_CREATED
- TASK_STARTED
- TASK_COMPLETED
- TASK_FAILED
- TASK_CANCELLED
- EXECUTION_PROGRESS
- LLM_STARTED
- LLM_COMPLETED
- RETRIEVAL_STARTED
- RETRIEVAL_COMPLETED
- TOOL_STARTED
- TOOL_COMPLETED
- APPROVAL_REQUIRED
- APPROVAL_COMPLETED
- MESSAGE_DELTA
- MESSAGE_COMPLETED
- ERROR

不向用户暴露模型内部思维链。

### 11.2 事件持久化

PostgreSQL 是事件事实来源。

建议表：

runtime.agent_event

关键字段：

- id
- tenant_id
- session_id
- task_id
- run_id
- seq
- event_type
- payload
- created_at

唯一约束：

(task_id, seq)

每个 Task 内 seq 单调递增。

Token 增量允许批量推送，不需要逐 Token 写入数据库。

### 11.3 SSE 断线重连

```text
Agent Worker
     |
Event Projector
     |
PostgreSQL agent_event
     |
Redis Pub/Sub
     |
SSE Gateway
     |
Browser
```

客户端携带 Last-Event-ID。

SSE Gateway 根据 seq 从 PostgreSQL 补发缺失事件，再继续接收 Redis 通知。

Redis Pub/Sub 只负责通知，不负责保存事件。

---

## 十二、配置管理体系

### 12.1 配置范围

支持：

- Global Configuration。
- Tenant Configuration。
- Agent Runtime Configuration。
- Model Configuration。
- Prompt Configuration。
- Tool Configuration。
- Knowledge Configuration。
- Context Policy。
- Risk Policy。
- Concurrency Policy。

### 12.2 配置快照

Task 创建时确定本次执行所使用的配置版本。

配置发布生成不可变 Config Snapshot。

Run 执行过程中不因为后台配置修改而自动切换配置。

重试策略需要明确：

- 默认沿用原 Task 配置快照。
- 只有明确允许时才使用新的配置快照。
- 每次 Run 记录实际使用的配置修订。

配置记录：

- config_id
- tenant_id
- config_type
- config_version
- config_content
- status
- created_by
- created_at
- published_at

凭据只保存安全引用，不存储明文 API Key。

---

## 十三、数据库架构设计

### 13.1 数据库选型

PostgreSQL + SQLAlchemy Async。

Schema 划分：

- iam
- app
- runtime
- approval
- knowledge

LangGraph Checkpointer 使用独立管理的 Schema（由 LangGraph Checkpointer 自行创建），或独立数据库连接配置。

不直接修改 Checkpointer 内部表结构。本仓库的 `scripts/init_db.sql` 不创建、不修改 Checkpointer 的任何表。

### 13.2 IAM Schema

| 表名 | 职责 |
|---|---|
| iam.tenant | 租户信息 |
| iam.user | 用户信息 |
| iam.role | 角色 |
| iam.permission | 权限定义 |
| iam.user_role | 用户角色关联 |
| iam.role_permission | 角色权限关联 |
| iam.user_department | 用户部门范围 |

如果企业已有统一身份认证和权限系统，优先通过 Adapter 接入，不重复建设完整 IAM。

### 13.3 APP Schema

| 表名 | 职责 |
|---|---|
| app.agent_config | Agent 配置 |
| app.config_revision | 配置修订 |
| app.config_snapshot | 不可变配置快照 |
| app.model_provider | 模型供应商 |
| app.model_config | 模型配置 |
| app.prompt_template | Prompt 模板 |
| app.tool_definition | 工具定义 |
| app.tool_revision | 工具修订 |
| app.tool_permission | 工具授权 |
| app.skill_definition | Skill 定义，后续 |
| app.knowledge_base | 知识库 |
| app.knowledge_permission | 知识库授权 |

`app.prompt_template` 字段级说明（见 ADR-0009）：

| 字段 | 说明 |
|---|---|
| `template_key` | Prompt 模板标识，同一模板的各语言版本共享 |
| `language` | 语言标识；为空表示该模板的**默认语言**版本。取值载体为空串（`NOT NULL DEFAULT ''`），不使用 NULL —— 以保证「默认语言版本唯一」可由唯一索引直接保证（见 ADR-0017） |
| `content` | Prompt 模板正文 |

**默认语言回退规则**（顺序不可调换）：

1. 请求指定语言存在匹配模板时，直接使用该模板。
2. 无匹配时，回退到同一 `template_key` 的默认语言模板（`language` 为空的那一条）。
3. 默认语言模板缺失时，使用租户级默认语言的模板。
4. 仍无匹配时，按**配置缺失**处理并记录错误 —— **不得静默使用任意模板**。

### 13.4 RUNTIME Schema

| 表名 | 职责 |
|---|---|
| runtime.agent_session | Session |
| runtime.agent_message | 消息历史 |
| runtime.agent_task | Task |
| runtime.agent_run | Run |
| runtime.agent_task_context | 结构化任务上下文 |
| runtime.agent_event | AgentEvent |
| runtime.worker | Worker 注册与状态 |
| runtime.worker_lease | Worker Lease |
| runtime.session_lock | Session 执行锁 |
| runtime.outbox_event | 事务发件箱 |
| runtime.tool_execution | 工具执行记录 |
| runtime.execution_checkpoint_ref | Checkpoint 引用及执行元数据 |

### 13.5 APPROVAL Schema

| 表名 | 职责 |
|---|---|
| approval.approval_request | 审批请求 |
| approval.approval_record | 审批记录 |
| approval.approval_policy | 审批策略 |
| approval.approval_event | 审批事件 |

### 13.6 KNOWLEDGE Schema

| 表名 | 职责 |
|---|---|
| knowledge.document | 文档 |
| knowledge.document_version | 文档版本 |
| knowledge.document_chunk | 文档切片 |
| knowledge.index_task | 索引任务 |
| knowledge.knowledge_pipeline_run | Pipeline 执行记录 |
| knowledge.document_tag | 文档标签 |
| knowledge.document_access | 文档访问权限 |

向量本身存放在 Milvus，不将大规模向量直接存入 PostgreSQL。

### 13.7 关键数据库约束

以下约束为**正式约束**，不再是建议：

- `(task_id, attempt)` 唯一 —— 落 `runtime.agent_run`（§9.1 Task 重试时 Task ID 不变、attempt 递增）。
- `(task_id, seq)` 唯一 —— 落 `runtime.agent_event`（§11.2 已就此作出硬性规定，本节与之统一）。
- `thread_id` 唯一 —— 落 `runtime.agent_session.thread_id`，独立列，与 `session_id` 一一对应（见 ADR-0015）。
- 租户业务数据带 `tenant_id` —— 除全局共享目录（`iam.tenant`、`iam.permission`、`app.model_provider`、`app.tool_definition`）与平台级资源（`runtime.worker`）外，**全部业务表**携带 `tenant_id`。
- Worker Lease 使用 `fencing_token` —— 由 PostgreSQL 全局序列分配，全局单调递增（见 ADR-0015）。
- 审批请求必须关联 Task、Run、Tool Call —— 三者均为 NOT NULL 外键。
- 工具执行记录需要业务幂等键 —— `(tenant_id, idempotency_key)` 唯一。
- Outbox 事件需要唯一事件 ID。

补充约束：

- 所有外键列建索引 —— PostgreSQL 不会自动为外键建索引。
- 外键级联删除统一为 `ON DELETE RESTRICT`，级联删除需求由应用层显式执行；审计类数据不随主体删除而消失。
- 「NULL 表示特殊值」的列（全局配置、全局模板、默认语言版本）采用成对的**部分唯一索引**约束，见 `docs/database/database-design.md` §2.7。

关键查询路径所需的业务索引见 `docs/database/database-design.md` 逐表设计。

### 13.8 数据库迁移策略

开发阶段不使用 Alembic 或其他迁移框架。

手工维护：

scripts/init_db.sql

后续通过版本化 SQL 脚本维护 Schema 变更。

生产环境禁止：

- 使用 Base.metadata.create_all() 自动修改已有表。
- 直接修改 LangGraph Checkpointer 内部表。
- 未经审查直接删除生产表或字段。

后续可引入 PostgreSQL RLS 强化多租户隔离。

---

## 十四、可靠性与一致性设计

### 14.1 PostgreSQL + RabbitMQ 一致性

PostgreSQL 保存真实任务状态。

RabbitMQ 只负责消息投递。

使用 Outbox Pattern：

```text
BEGIN TRANSACTION

UPDATE runtime.agent_task
SET status = 'QUEUED'

INSERT INTO runtime.outbox_event

COMMIT
       |
Outbox Publisher
       |
RabbitMQ Publish
       |
Publisher Confirm
       |
标记 Outbox 已发送
```

消费端必须实现幂等。

消息重复投递不能重复创建 Run 或重复执行已完成任务。

### 14.2 外部业务操作可靠性

对于付款、转账、审批等操作：

1. 生成业务幂等键。
2. 持久化操作请求。
3. 调用业务系统。
4. 超时后查询业务状态。
5. 根据业务系统返回结果判断是否成功。
6. 必要时进行补偿或人工处理。

不能简单地因为 HTTP 超时就重新提交付款。

### 14.3 任务取消

取消分为：

- 尚未执行：直接取消。
- 正在执行：设置 CANCEL_REQUESTED。
- 正在执行外部业务操作：查询外部业务状态，不盲目中断。
- 等待审批：取消审批请求并结束任务。

取消操作不等于外部业务副作用已经撤销。

---

## 十五、Integration Layer 详细设计

### 15.1 LLM Adapter

统一不同模型供应商接口。

支持：

- OpenAI Compatible API。
- 企业外部模型 API。
- 本地部署模型。
- 模型配置和调用超时。
- Token 统计。
- 失败重试。
- 模型限流。
- 成本统计。

不在业务 Node 中直接创建不同供应商的 SDK 客户端。

### 15.2 Embedding Adapter

统一 Embedding 接口。

第一阶段：

Ollama + Qwen3-Embedding。

要求：

- 模型名称可配置。
- Embedding 维度自动读取或启动校验。
- 文档和 Query 使用兼容的模型版本。
- 支持批量 Embedding。
- 支持超时与失败重试。
- 支持后续更换 Embedding Provider。

### 15.3 REST Adapter

负责：

- HTTP 请求封装。
- 超时。
- 重试。
- 连接池。
- 认证信息注入。
- 请求签名。
- 错误码标准化。
- 请求响应脱敏。

### 15.4 MCP Adapter

负责：

- MCP Client 生命周期。
- MCP Server 连接。
- Tool Discovery。
- Schema 转换。
- 工具调用。
- 超时。
- 错误处理。
- 连接状态管理。

MCP Server 返回的工具描述和结果均属于不可信外部数据，需要进行边界隔离。

### 15.5 Credential Resolver

负责根据安全凭据引用获取实际凭据。

支持后续接入企业 Vault、云密钥管理服务或私有化密钥管理系统。

禁止：

- 在 Prompt 中传递凭据。
- 在 Checkpoint 中保存凭据。
- 在 AgentEvent 中保存凭据。
- 在 Langfuse Trace 中保存凭据。

---

## 十六、可观测性与评估

### 16.1 Langfuse

负责：

- Agent Trace。
- Graph Node 执行记录。
- LLM 调用记录。
- Token 使用量。
- 模型成本。
- Prompt 版本。
- Tool 执行耗时。
- RAG 检索效果。
- 评估数据集。

### 16.2 Prometheus + Grafana

生产化阶段补充。

重点监控：

| 指标 | 监控内容 |
|---|---|
| API | QPS、响应延迟、错误率 |
| SSE | 活跃连接数、断连率 |
| Agent | 执行成功率、平均耗时 |
| Worker | 并发数、心跳、失败率 |
| RabbitMQ | Queue 积压、消费延迟 |
| PostgreSQL | 连接池、慢 SQL |
| Redis | 内存、命中率 |
| Milvus | 检索延迟、错误率 |
| Ollama | Embedding 延迟、请求失败率 |
| LLM | Token、成本、超时率 |

敏感数据必须脱敏。

不记录模型内部思维链。

---

## 十七、部署架构

### 17.1 第一阶段部署

采用 Docker Compose。

部署进程：

- FastAPI API。
- Agent Worker。
- Tool Worker。
- RAG Worker。
- Scheduler。
- Maintenance Worker（对应 §9.3 Maintenance Worker Pool）。
- PostgreSQL。
- Redis。
- RabbitMQ。
- Milvus。
- Ollama。
- MinIO。
- Langfuse。
- Nginx。

### 17.2 Hybrid 部署

企业私有化环境：

- Application。
- Agent Runtime。
- Worker。
- PostgreSQL。
- Redis。
- RabbitMQ。
- Milvus。
- Ollama。
- MinIO。
- Langfuse。

外部服务：

- 大语言模型 API。
- 企业已有 OA、ERP、CRM、财务 API。
- 企业 MCP Server。

### 17.3 横向扩展

当负载增加时：

1. FastAPI 多实例。
2. SSE Gateway 多实例。
3. Agent Worker 增加实例。
4. Tool Worker 独立扩容。
5. RAG Worker 独立扩容。
6. Scheduler 单活或选主。
7. PostgreSQL 高可用。
8. RabbitMQ 集群。
9. Redis 高可用。
10. Milvus 按数据量和负载扩展。
11. Ollama Embedding 独立部署并扩展推理资源。

不提前假设必须采用 Kubernetes。

---

## 十八、推荐项目目录结构

```text
enterprise-agent/
│
├── backend/                        后端工程（Python）
│   │
│   ├── apps/
│   │   ├── api/
│   │   ├── agent_worker/
│   │   ├── tool_worker/
│   │   ├── rag_worker/
│   │   ├── scheduler/
│   │   └── maintenance_worker/     对应 §9.3 Maintenance Worker Pool
│   │
│   ├── src/
│   │   └── enterprise_agent/
│   │       │
│   │       ├── application/
│   │       │   ├── api/
│   │       │   ├── services/
│   │       │   └── dto/
│   │       │
│   │       ├── harness/
│   │       │   ├── engine/
│   │       │   ├── graph/
│   │       │   ├── state/
│   │       │   ├── context/
│   │       │   ├── middleware/
│   │       │   ├── models/
│   │       │   ├── tools/
│   │       │   │   ├── registry/
│   │       │   │   ├── executor/
│   │       │   │   ├── definitions/
│   │       │   │   └── adapters/
│   │       │   ├── knowledge/
│   │       │   ├── approval/
│   │       │   ├── skills/
│   │       │   └── memory/
│   │       │
│   │       ├── runtime/
│   │       │   ├── ports/          Harness 与 Runtime 之间的唯一依赖通道
│   │       │   ├── session/
│   │       │   ├── task/
│   │       │   ├── run/
│   │       │   ├── worker/
│   │       │   ├── scheduler/
│   │       │   ├── lease/
│   │       │   ├── recovery/
│   │       │   ├── checkpoint/
│   │       │   └── event/
│   │       │
│   │       ├── integration/
│   │       │   ├── llm/
│   │       │   ├── embedding/
│   │       │   ├── rest/
│   │       │   ├── mcp/
│   │       │   ├── milvus/
│   │       │   ├── storage/
│   │       │   └── credential/
│   │       │
│   │       ├── infrastructure/
│   │       │   ├── database/
│   │       │   ├── redis/
│   │       │   ├── rabbitmq/
│   │       │   ├── logging/
│   │       │   └── observability/
│   │       │
│   │       └── shared/
│   │           ├── enums/
│   │           ├── exceptions/
│   │           ├── schemas/
│   │           └── utils/
│   │
│   ├── tests/
│   │   ├── unit/
│   │   ├── integration/
│   │   ├── e2e/
│   │   └── load/
│   │
│   ├── pyproject.toml
│   └── .env.example
│
├── frontend/
│   └── Vue 3 + TypeScript + Element Plus
│
├── scripts/
│   ├── init_db.sql
│   ├── seed_data.py
│   └── startup/
│
├── deploy/
│   ├── docker/
│   ├── compose/
│   └── nginx/
│
├── docs/
│   ├── architecture/
│   ├── database/
│   ├── api/
│   ├── development/
│   ├── adr/
│   └── agents/
│
├── CLAUDE.md
└── README.md
```

说明：

后端工程整体位于 `backend/` 之下，包根为 `backend/src/enterprise_agent/`，**导入路径仍为 `enterprise_agent.*`**。该布局不改变模块归属与分层依赖方向（见 ADR-0013）。

`runtime/ports/` 是 Harness 与 Runtime 之间的唯一依赖通道，与 §2.2 的架构约束对应（见 ADR-0011）。

`apps/maintenance_worker/` 对应 §9.3 的 Maintenance Worker Pool 与 `maintenance.queue`，负责任务恢复、超时检测与数据清理，在 Phase 2 创建（见 ADR-0012）。

Skills 和 Memory 目录第一阶段可以只定义接口，不需要立即实现全部功能。

---

## 十九、分阶段开发计划

采用纵向闭环优先的方式，不建议先把所有模块的空壳全部建立。

> **阶段编号口径（见 ADR-0027 D1）**：本节的 **Phase 1 ~ 7** 是**架构级里程碑**，
> 定义不随实施进度增删。实施过程派生的**子阶段**（如 Phase 0.5F-01、Phase 1.0）
> 是本节某一 Phase 的**切片**，只有「实现」或「前移」两种关系。
> **基线 Phase ↔ 子阶段的映射表与实施进度**维护在
> [`docs/development/README.md`](docs/development/README.md)，
> 它是唯一的进度台账；**本节不记录仓库进度**。
>
> 注意：**基线 Phase 1 与实施子阶段「Phase 1.0」不是同一件事** ——
> 后者只是 Phase 1 的第一个切片（Agent 核心执行运行时），不含前端、不含 IAM 登录、
> 不含 Session 持久化。

### Phase 1：工程基础与核心 Agent

目标：完成固定单 Agent 的基本执行。

本 Phase 按四个子阶段实施（切片口径见 ADR-0027 D2）：

| 子阶段 | 内容 |
|---|---|
| **Phase 1.0** | Agent 核心执行运行时：LangGraph 集成 / Agent Engine / EnterpriseAgentState / 执行上下文 / LLM Adapter / 基础 Graph / 基础配置管理 / 基础 PostgreSQL 与 Redis 接入 |
| **Phase 1.1** | IAM 登录与令牌签发校验（`IdentityProvider` 的生产实现，替换开发态静态实现） |
| **Phase 1.2** | Session 最小持久化：登录后建立会话并落库，`thread_id` 与 `session_id` 一一对应（不含并发约束与 Session Manager 状态机，那属 Phase 2） |
| **Phase 1.3** | 最小可用聊天前端（Vue 3 + TypeScript + Element Plus，见 ADR-0003）：登录、会话列表、新建会话、消息发送、Markdown 消息渲染、基础错误展示 —— 走**同步请求-响应** |

开发内容：

- Python 工程初始化。
- FastAPI。
- PostgreSQL。
- SQLAlchemy Async。
- Redis。
- LangGraph。
- LLM Adapter。
- EnterpriseAgentState。
- Agent Engine。
- 基础 Graph。
- 基础配置管理。
- **最小可用聊天前端**（Vue 3 + TypeScript + Element Plus，见 ADR-0003）：登录、会话列表、新建会话、消息发送、Markdown 消息渲染、基础错误展示。

> **两项后置 Phase 2（见 ADR-0027 D2）**：**SSE 流式接收**与**生成中断**
> 不在本 Phase 交付 —— SSE Gateway 与 Event Manager 在基线里本就属 Phase 2，
> **生成中断（Run 取消）在基线 §十四 同样属 Phase 2**。
> Phase 1 客观上**无可流之事件、无可取消之 Run**。
> 这两项由 **Phase 2** 承接（前端补齐第 7、8 项功能）。
> 本 Phase **不为此另造临时 SSE 实现**。

验收：

- 可以登录并建立 Session。
- 可以提交用户问题。
- LangGraph 可以完成一次完整执行。
- 可以返回模型响应。
- 可以在聊天前端完成上述端到端链路（同步请求-响应）。

### Phase 2：Runtime 与异步执行

目标：建立可靠任务执行体系。

开发内容：

- Session Manager。
- Task Manager。
- Run Manager。
- RabbitMQ。
- Agent Worker。
- Scheduler。
- Outbox。
- Lease。
- Heartbeat。
- Fencing Token。
- LangGraph Postgres Checkpointer。
- Event Manager。
- SSE Gateway。
- **承接 Phase 1 后置的两项前端能力（见 ADR-0027 D2）**：前端 SSE 流式接收、生成中断。

验收：

- Session、Task、Run 状态正确。
- Worker 重启后可以恢复任务。
- SSE 支持断线重连。
- 重复消息不会重复创建 Run。
- 同一 Session 不会出现并行活动 Run。
- 聊天前端可观察到 SSE 流式输出与生成中断（Phase 1 后置项在此闭环）。

### Phase 3：Agent Harness 完善

目标：建立完整的 Agent 执行引擎。

开发内容：

- Middleware Engine。
- Context Builder。
- Token Estimator。
- Context Compressor。
- Message Pruner。
- Model Manager。
- Graph 条件路由。
- 多轮工具调用控制。
- 统一错误处理。

验收：

- 能够识别普通对话、知识问答和业务任务。
- 支持多轮工具调用。
- 能够主动澄清缺失参数。
- 能够压缩长会话。
- 能够限制最大执行步数。

### Phase 4：企业 Tool 系统

目标：实现可扩展的企业工具接入。

开发内容：

- Tool Definition。
- Tool Registry。
- Tool Executor。
- REST Adapter。
- MCP Adapter。
- Credential Resolver。
- Tool Permission。
- Tool Audit。
- Approval Manager。
- Tool Worker Pool。
- **最小审批待办页面**（见 ADR-0004）：待办列表、审批 / 拒绝操作、参数查看。不含审批策略配置 —— 策略配置归 Phase 6。

验收：

- 能够动态发现授权范围内的工具。
- REST 和 MCP 工具统一执行。
- 未授权工具无法调用。
- 高风险操作可以暂停、审批和恢复。
- 工具执行具有超时、幂等和审计机制。
- 能在最小审批待办页面查看待审批请求并完成审批 / 拒绝操作。

### Phase 5：企业知识库与 RAG

目标：建立完整知识库 Pipeline。

开发内容：

- 文档上传。
- MinIO。
- MinerU。
- 文档解析。
- Chunking。
- Metadata Enrichment。
- Ollama Embedding。
- Milvus。
- BM25。
- Hybrid Search。
- RRF。
- Knowledge Permission。
- 文档版本管理。
- 增量索引。
- 检索评估。

验收：

- 可以完成文档上传和索引。
- 支持 Dense + Sparse 混合检索。
- 能够根据租户和用户权限过滤。
- 能够返回可追溯的文档引用。
- 文档更新和删除能够同步更新索引。

### Phase 6：管理端与配置中心

目标：实现企业可管理的 Agent 应用。

开发内容：

- Vue 3 管理端。
- 租户管理。
- 用户和角色管理。
- 模型配置。
- Prompt 管理。
- 工具管理。
- 工具权限管理。
- 审批管理。
- 知识库管理。
- Agent 运行配置。
- 执行记录查询。

验收：

- 可以通过管理端配置固定 Agent。
- 可以管理工具和知识库。
- 可以查看任务和执行记录。
- 配置变更不会影响正在运行的 Task。

### Phase 7：生产化和性能优化

目标：满足多用户并发和企业部署要求。

开发内容：

- Prometheus。
- Grafana。
- Langfuse。
- 性能压测。
- Worker 横向扩展。
- PostgreSQL 高可用。
- RabbitMQ 高可用。
- Redis 高可用。
- 资源隔离。
- 限流。
- 熔断。
- 安全审计。
- 备份恢复。

验收：

- 完成 100～1000 用户规模的目标负载测试。
- 满足约定的并发、延迟和任务成功率指标。
- 能够检测并恢复异常 Worker。
- 能够追踪完整的 Agent 执行链路。

---

## 二十、最终技术栈

| 分类 | 技术 | 定位 |
|---|---|---|
| 开发语言 | Python 3.11+ | 核心后端 |
| Web 框架 | FastAPI | API、管理端、SSE |
| Agent 框架 | LangGraph | Graph 编排和执行 |
| LLM 集成 | LangChain | 模型与工具集成辅助 |
| Agent 执行 | 自研 Agent Engine | 固定 Agent 统一执行入口 |
| 数据校验 | Pydantic | Schema 和结构化校验 |
| ORM | SQLAlchemy Async | 异步数据库访问 |
| 数据库 | PostgreSQL | 业务与 Runtime 持久化 |
| Checkpointer | LangGraph Postgres Checkpointer | Graph 状态持久化 |
| 消息队列 | RabbitMQ | 异步任务分发 |
| 缓存 | Redis | 缓存、Pub/Sub、限流和协调 |
| 向量数据库 | Milvus | Dense + Sparse 检索 |
| Embedding | Ollama + Qwen3-Embedding | 本地向量化 |
| Sparse | Milvus BM25 Function | 关键词检索 |
| 排序融合 | RRF | 混合检索结果融合 |
| 文档解析 | MinerU | 企业文档解析 |
| 文件存储 | MinIO / S3（可选本地存储 Provider） | 原始文档与对象 |
| 工具协议 | REST + MCP | 外部业务系统接入 |
| 技能扩展 | 自研 Skills Manager | 渐进式业务能力加载 |
| 可观测性 | Langfuse | Agent Trace 和评估 |
| 监控 | Prometheus + Grafana | 生产指标监控 |
| 前端 | Vue 3 + TypeScript | 用户端和管理端 |
| UI | Element Plus | 聊天前端与管理端共用组件 |
| 部署 | Docker Compose | 第一阶段容器部署 |
| 代理 | Nginx | API 和 SSE 反向代理 |

---

## 二十一、最终架构决策总结

Enterprise Agent V2.0 的核心不是增加更多 Agent 框架，而是建立一套可靠的企业级 Agent 执行体系。

最终架构明确为：

1. **一个固定 Enterprise Agent**：统一企业智能助手入口。
2. **一个 Agent Engine**：统一组织 Agent 的初始化和执行。
3. **一套 LangGraph Graph**：完成意图识别、任务路由和多轮执行。
4. **一套 Context Engineering**：负责上下文构建、Token 预算和压缩。
5. **一套 Tool Registry + Executor**：负责工具发现、执行、权限和审计。
6. **一套 Approval Manager**：负责高风险操作的人机协同。
7. **一套 Knowledge Pipeline**：负责企业知识库完整生命周期。
8. **一套 Agent Runtime**：负责 Session、Task、Run、Worker、Scheduler 和恢复。
9. **一套 Worker Pool**：隔离不同类型的执行任务。
10. **一套 Integration Layer**：统一外部模型、REST、MCP、Embedding 和存储访问。

### 架构参考来源

- Tencent WeKnora：https://github.com/Tencent/WeKnora
- LangGraph：https://github.com/langchain-ai/langgraph
- Dify：https://github.com/langgenius/dify
- Temporal：https://github.com/temporalio/temporal

以上项目用于参考架构设计思想，不要求直接依赖其完整实现。

### Claude Code 开发约束

后续开发必须遵守：

1. 以本架构文档作为总体设计依据。
2. 不擅自引入多 Agent 架构。
3. 不随意更换已经确定的核心技术栈。
4. 不跨越模块边界直接访问其他模块内部实现。
5. 所有外部工具调用必须经过 Tool Executor。
6. 所有可信身份信息必须由服务端注入。
7. 所有任务状态变化必须经过统一状态转换服务。
8. 所有关键任务和审批状态必须持久化。
9. 不将 Redis 当作唯一持久化存储。
10. 不直接修改 LangGraph Checkpointer 内部 Schema。
11. 不在生产环境使用自动建表方式修改已有数据库。
12. 新增模块必须提供明确接口、异常处理和测试。
13. 第一阶段优先打通核心执行闭环，再逐步增加扩展能力。
14. 不为了预留扩展而提前实现不需要的复杂功能。

**核心开发优先级：**

用户认证 → Session → Task → Outbox → RabbitMQ → Worker → Agent Engine → LangGraph → Checkpoint → AgentEvent → SSE。

优先保证这一条链路完整、可靠、可恢复，再建设企业工具系统和知识库能力。