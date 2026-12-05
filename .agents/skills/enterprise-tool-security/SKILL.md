---
name: enterprise-tool-security
description: Enterprise Agent V2.0 中工具系统与工具安全的开发规范。覆盖 Tool Definition、Tool Registry、Tool Executor、REST/MCP Adapter、Credential Resolver、审批协作、幂等可靠性、ToolResult/ToolError 契约与审计可观测性。当任务涉及新增或修改工具、接入企业 REST/MCP 接口、工具权限与租户隔离、凭据管理、审批流、工具幂等与错误处理、工具调用审计时使用。
---

# 企业工具系统与安全开发规范

本 Skill 把架构基线第五章（Tool Registry 与 Tool Executor）、第六章（Approval Manager）、第十五章（Integration Layer）与 `AGENTS.md` §5.6 的已确认决策，转化为**可执行的工具开发规范**。

**它不是架构决策文档。** 层级归属、依赖方向、技术选型的裁决权属于 `enterprise-architecture` 与架构基线文档；本 Skill 只在其约束下给出实现层做法。

## 权威来源与阅读顺序

冲突时按此顺序裁决：

1. `Enterprise Agent V2.0 架构与实现设计文档.md`（仓库根目录）—— 正式架构基线
2. `AGENTS.md`（仓库根目录）—— 工程规范与已确认决策
3. `docs/architecture/agent-harness-runtime-boundary.md` —— Harness / Runtime 边界补充
4. `docs/adr/` —— 架构决策记录

本 Skill 是**第四层参考**。与上述任一来源冲突时以上述为准，并**显式报告冲突**，不在本 Skill 内自行改写架构决策。

开始工具相关任务前，先读基线 §5（工具系统）、§6（审批）、§5.4（三层权限）、§5.6（工具安全与幂等）、§5.7（工具错误契约）、§9.3（Worker Pool）、§13.2 / §13.3 / §13.4 / §13.5（Schema）、§14.2（外部业务操作可靠性）、§15.3 / §15.4 / §15.5（REST / MCP / Credential）、§16.1（Langfuse），以及 `AGENTS.md` §4 红线第 6 / 7 / 9 / 10 / 11 / 12 / 13 / 16 条。

## 工具系统整体职责划分

基线 §5.1 把工具系统拆成五部分，**不得合并或职责漂移**：

| 组件 | 职责 | 归属层 | 模块位置（基线 §18） |
|---|---|---|---|
| **Tool Definition** | 工具是什么（元数据、JSON Schema、风险等级、策略） | Harness | `harness/tools/definitions/` |
| **Tool Registry** | 工具的注册、发现、筛选、启停、版本 | Harness | `harness/tools/registry/` |
| **Tool Executor** | 工具的**唯一执行入口**：校验、权限、审批、凭据、执行、幂等、审计 | Harness | `harness/tools/executor/` |
| **Tool Adapter** | 与外部协议的适配（REST / MCP / 内置 / 知识库 / 异步） | Harness | `harness/tools/adapters/`；其中 REST / MCP / Credential 的**实际实现**归 Integration Layer（`integration/rest/`、`integration/mcp/`、`integration/credential/`，基线 §15.3–§15.5） |
| **Tool Audit** | 工具调用记录与安全事件 | 审计的**产生**在 Harness（由 Executor 触发）；**持久化**按表归属走 Runtime 受控接口 | 产生于 `harness/tools/executor/`；持久化走 Runtime 受控接口（`runtime/ports/`） |

> **分层归属（基线 §5.1 已明确）**：Tool Adapter 分两层落地 —— **适配点**（工具调用形态到协议调用的转换、结果标准化）在 Harness 层 `harness/tools/adapters/`；**协议客户端与凭据解析**（REST / MCP / Credential Resolver）在 Integration Layer（`integration/rest/`、`integration/mcp/`、`integration/credential/`）。内置 / 知识库 / 异步适配点同样落在 `harness/tools/adapters/`。

**执行链路唯一性**：所有工具调用**必须**经 Tool Executor。**不存在旁路**——不允许 MCP 直接调用、不允许模型代码直接发起 HTTP、不允许 Runtime 代替 Executor 执行工具。

**与 Runtime 的边界**：

- Tool Executor 属于 **Harness**。**Runtime 不实现工具业务逻辑**，不直接执行工具调用。
- 工具执行的**副作用留痕**通过 Runtime 侧受控能力实现（执行记录、审计、事件），由 Harness 经 Runtime Ports 提交，**不由 Harness 直接写 Runtime 表**。
- 长耗时 / 需要独立重试的工具**进入 Tool Worker Pool**（基线 §5.5）；Tool Worker Pool 属 **Runtime Worker Pool**（基线 §9.3，独立队列 `tool.queue`，进程入口 `backend/apps/tool_worker`）。但其**发起与权限校验仍在 Tool Executor**，Worker 只负责执行阶段的隔离与重试。
- 工具调用若需要审批并中断恢复，涉及 `Task` / `Run` 状态变更的部分**归 Runtime**，Harness 只经 Ports 提请，不自行改状态。

## 模块开发规范

### 1. Tool Definition（工具定义）

**职责**：描述工具是什么、接受什么参数、有什么风险、用什么策略执行。**只描述，不执行。**

基线 §5.2 建议字段：

```python
class ToolDefinition:
    name: str
    description: str
    input_schema: dict
    tool_type: str          # Built-in / REST / MCP / Knowledge / Async
    risk_level: str         # LOW / MEDIUM / HIGH / CRITICAL
    enabled: bool
    approval_required: bool
    timeout_seconds: int
    retry_policy: dict
    adapter_type: str
    adapter_config: dict
```

- **输入参数校验**：以 `input_schema`（JSON Schema）为唯一契约，校验发生在 **Tool Executor**。Schema 与 `description` 必须一致；`description` 会进入 Prompt，**不得包含凭据、内部地址、权限判断细节**。
- **输出结构规范**：工具输出须可被标准化为 `ToolResult`；**输出体积必须有上限**（基线 §5.3 执行流程含"输出长度控制"；上限值由 Harness 执行外壳策略给出，见 `AGENTS.md` §6.3）。
- **风险等级**：沿用基线 §6.2 已确认的四级（`LOW` / `MEDIUM` / `HIGH` / `CRITICAL`）及其处理方式，**不另起一套**。级别与 `approval_required` 的关系见待确认问题。
- **工具版本管理**：基线 §13.3 有 `app.tool_definition` 与 `app.tool_revision`。**运行中的 Task 使用配置快照中的工具版本，不因后台修改自动切换**（`AGENTS.md` §6.3）。
- **硬约束**：`adapter_config` **不允许直接保存明文凭据**，只保存安全引用（基线 §5.2）。

### 2. Tool Registry（工具注册）

**职责**：工具注册与注销、元数据管理、名称唯一性校验、JSON Schema 管理、分类与标签、启用状态、版本与配置修订记录、能力发现、**基于服务端可信上下文的候选工具筛选**（基线 §5.2 表述为"当前用户可用工具筛选"，实现上收敛为候选集，见下）。

- **注册 ≠ 执行**：Registry **不直接执行外部业务操作**（基线 §5.2 首句）。
- **发现与筛选**：向 LLM 暴露的工具列表必须经过**基于服务端可信上下文的候选工具筛选**，筛选依据**服务端提供的可信上下文**，**不得由 LLM 指定或扩充**。该筛选产出的是**候选集**，**不是授权结论**——最终授权在 Tool Executor（见下）。
- **筛选依据与边界（关键）**：
  - Registry **可以**依据以下三项做筛选：工具的**启用状态**、**固定 Agent 工具绑定**、以及**服务端提供的候选范围**。
  - **Registry 的筛选不构成最终授权**，只是"候选集收敛"，**不等于**"该用户有权调用"。
  - **Tool Executor 是最终、权威的工具权限校验入口**（基线 §5.3 执行链把租户权限校验、用户工具权限校验放在 Executor 内）。
  - **每一次实际执行都必须重新校验可信身份与权限**——不因为 Registry 此前筛过、或工具已在 Prompt 中暴露，就跳过 Executor 的校验。
- **启停**：`enabled` 为工具级开关（基线 §5.2 字段）。**普通配置变更**与**紧急安全停用**必须区分：
  - **普通配置变更**：走配置发布 → 生成不可变 Config Snapshot → 新 Task 使用新版本（基线 §12.2）。运行中的 Task **不因后台配置修改而自动切换**（`AGENTS.md` §5.4 / §6.3），此为**已确认原则，不改**。
  - **启用状态的判断依据**：在普通配置变更路径下，工具的启用状态**按当前 Task 持有的 Config Snapshot 中的定义判断**，不按后台最新配置判断。
  - **执行中不得覆盖当前快照**：**不允许在执行过程中擅自读取最新配置去覆盖或修正当前 Task 持有的快照**。若需换用新快照，须走基线 §12.2 明确的重试策略（默认沿用原 Task 快照，仅在明确允许时才使用新快照）。
  - **紧急安全停用**：架构基线**未定义**独立的实时停用开关、其生效时机与对在途 Task 的影响，**不得自行新增实现**（不新增数据库字段、不新增配置模型、不私设"即时生效"语义）。该机制**标记为待确认**。
  - 在当前快照中处于停用状态的工具**不得**被该 Task 调用执行；**历史审计记录不受影响**。
- **工具配置快照**：工具定义进入 `app.config_snapshot`（`AGENTS.md` §5.4），**配置发布后不可变**；执行期间不因后台配置更新而切换工具版本，**也不得以"读取最新配置"为由绕过快照**。
- **与审批、权限的分工**：Registry 只回答"这个工具存在吗、快照中的启用状态是什么、参数契约是什么、是否在候选范围内"；**"这个用户能不能用"由 Tool Executor 判定**（权限校验不在 Registry）。

### 3. Tool Executor（工具执行器）

**唯一执行入口**。基线 §5.3 的执行顺序（实现时按此序，不得跳步）：

```text
LLM Tool Call
  → Tool Registry 查询（工具存在？）
  → 工具启用状态检查
  → 固定 Agent 工具绑定校验
  → JSON Schema 参数校验
  → 加载 Trusted UserContext
  → 租户权限校验（Application Permission）
  → 用户工具权限校验（Tool Executor Permission）
  → 风险等级判断
  → 是否需要审批
  → 安全凭据解析（Credential Resolver）
  → REST / MCP / Built-in 调用（经 Adapter）
  → 结果标准化（ToolResult / ToolError）
  → 输出长度控制
  → 执行记录与审计记录
  → 返回 Graph
```

关键约束：

- **最终授权入口**：Tool Executor 是**最终、权威**的工具权限校验入口。Registry 的筛选、工具已在 Prompt 中暴露、同一会话此前成功调用过——**都不构成授权**，一律不得据此跳过 Executor 的校验。
- **启用状态取自当前快照**：执行时的工具启用状态同样**以当前 Task 持有的 Config Snapshot 为准**，不因读取后台最新配置而改变。
- **每次执行都重新校验**：每一次实际执行都基于**当次的可信上下文**重新校验身份与权限，不复用上一次调用的判定结论。
- **参数校验**在权限校验之前，失败即返回 `VALIDATION_ERROR`，**不进入任何下游调用**。
- **权限校验**必须使用**服务端注入的可信身份**，不使用模型输出中的任何身份字段。
- **凭据解析**在最后、真正调用之前进行，且**不把凭据回传给模型**。
- **执行超时**：按工具定义 `timeout_seconds`，超时返回 `TIMEOUT`；**超时 ≠ 失败**，有副作用的工具进入"结果待确认"处理（见 §8）。
- **重试**：由 `retry_policy` 驱动，且**必须考虑工具幂等性**（`AGENTS.md` §5.6）。无幂等保证的工具**不得自动重试**。
- **幂等控制**：有业务副作用的工具**必须**具备业务幂等键（基线 §5.6）；幂等键的生成规则**待确认**。
- **执行结果标准化**：所有路径（成功、业务错误、协议错误、异常）**一律**返回 `ToolResult` / `ToolError`，不得各工具自定格式（`AGENTS.md` §4 红线 16）。

#### Tool Worker 执行边界（长耗时异步工具）

基线 §5.5：普通短时工具由 Tool Executor 直接调用；**需要独立执行、长时间等待或独立重试**的工具才进入 Tool Worker Pool。Tool Worker Pool 属 **Runtime Worker Pool**（基线 §9.3，独立队列 `tool.queue`，进程入口 `backend/apps/tool_worker`）。

- **不得绕过 Tool Executor**：Tool Worker **不能**直接接收模型请求或自行发起工具调用；**只执行已经通过统一执行入口完成校验与授权**的工具任务。
- **任务载荷**：执行任务须关联**原始 Tool Call、Task、Run 与可信执行上下文**，使 Worker 侧的执行结果可回溯到授权依据。
- **重试**：Worker 侧重试**沿用原业务幂等键**，不得为重试生成新的业务幂等键。
- **结果契约**：Worker 的执行结果**同样遵循** `ToolResult` / `ToolError` 统一契约。
- **边界不变**：Tool Worker 与 Agent Runtime 的既定架构边界**不得因本节改变**——工具调度的**发起与授权**在 Harness 的 Tool Executor，Worker 负责执行阶段的隔离、并发与重试。

### 4. 企业级权限安全

**三层权限体系，缺一不可**（基线 §5.4）：

| 层 | 判定内容 | 判定方 |
|---|---|---|
| **Application Permission** | 用户是否允许使用 Enterprise Agent；租户是否开通该能力；是否允许访问指定知识库；是否允许使用指定工具类别 | Tool Executor |
| **Tool Executor Permission** | 工具是否启用；用户是否具有工具使用资格；是否符合租户工具策略；是否需要人工审批；凭据是否有效 | Tool Executor |
| **Target Business System Permission** | 业务系统再次验证身份；角色权限；部门与组织范围；数据访问范围；业务规则；操作状态 | 目标业务系统 |

**身份可信性红线**：

- 可信身份（`tenant_id` / `user_id` / `roles` / `permissions`）**一律由服务端注入**，LLM 不可修改（`AGENTS.md` §4 红线 6）。
- **不允许 LLM 自行决定或伪造用户身份**：模型输出中出现的身份、租户、角色字段**一律视为不可信输入**，不得用于任何授权判断。
- **防止通过修改工具参数绕过权限**：参数**只能收窄**调用范围，不能扩大。工具实现需对关键参数做**服务端侧范围校验**（如部门、账号、数据范围），不信任模型传入的范围字段。
- **目标业务系统权限必须继续有效**：平台权限**不能替代也不能绕过**业务系统授权（`AGENTS.md` §4 红线 10）。
- **业务系统自身授权不因平台侧已放行而跳过**。

### 5. REST / MCP 集成

**REST Adapter**（基线 §15.3，模块位置 `integration/rest/`）负责：HTTP 请求封装、超时、重试、连接池、认证信息注入、请求签名、错误码标准化、请求响应脱敏。

**MCP Adapter**（基线 §15.4，模块位置 `integration/mcp/`）负责：MCP Client 生命周期、MCP Server 连接、Tool Discovery、Schema 转换、工具调用、超时、错误处理、连接状态管理。

**协议与权限分离（关键红线）**：

- **MCP 只是工具通信协议，不代表调用者具有业务权限**（基线 §5.4 末句）。
- **MCP Server 返回的工具描述与结果均属不可信外部数据**，需边界隔离（基线 §15.4、`AGENTS.md` §4 红线 9）。不可信描述**不得**影响工具启用状态、权限判定或风险等级；不可信结果**不得**直接进入 Prompt 而不做转换与限长。
- **不允许 MCP 绕过统一 Tool Executor**：MCP 工具与 REST 工具走**同一条** Executor 链路，MCP Adapter 只是执行阶段的协议适配器。
- **MCP Server 身份认证**：连接级认证（连接 MCP Server 用的凭据）与**调用级身份传递**（代表哪个用户发起业务操作）是两件事，**不得用连接凭据冒充用户身份**。
- **调用级身份传递**：向业务系统传递用户身份的方式**待确认**（见待确认问题）。
- **超时、重试、连接管理**由 Adapter 负责，业务模块不直接创建 HTTP / MCP 客户端（`AGENTS.md` §6.1）。

### 6. Credential Resolver（凭据解析）

**职责**：根据**安全凭据引用**获取实际凭据（基线 §15.5，模块位置 `integration/credential/`）；支持后续接入企业 Vault、云密钥管理或私有化密钥管理系统。

- **凭据只存引用**：配置、工具定义、Prompt 中**只保存安全引用**，由 Credential Resolver 解析（`AGENTS.md` §4 红线 11）。
- **禁止明文凭据进入**：Prompt、Checkpoint、AgentEvent、Langfuse Trace、**普通日志**（基线 §15.5 + `AGENTS.md` §4 红线 11）。**日志脱敏**同样属于硬约束。
- **归属与隔离（修订）**：
  - 每份凭据必须有**明确的归属主体、租户边界和使用范围**，取用时必须校验当前可信上下文对该凭据的可见性。
  - **凭据类型是多样的**，至少需能区分：**用户级**（个人 API Key）、**租户级**（企业应用凭据）、**企业服务账号**（系统集成账号）等。**不得默认所有凭据都必须绑定个人用户**——服务账号类凭据在很多场景下才是正确形态。
  - **跨租户访问一律禁止**（保留不变）。
  - **具体的隔离模型、各类型的授权规则与选择依据尚未确认**，标记为待确认（见待确认问题），**不得自行设计凭据表结构或绑定语义**。
- **刷新与过期**：凭据可能过期（API Key 轮换、OAuth2 Token 有效期）。失效凭据返回明确错误分类，**不得回退到明文配置或静默使用旧值**。
- **解析时机**：在真正发起外部调用前解析，解析结果**只在调用生命周期内驻留**，不写入任何持久化结构。
- **凭据存储与 Resolver 的具体实现方式待确认**（见待确认问题）。

### 7. Approval Manager 协作

**审批位置**：审批判定发生在 **Tool Executor 内**（基线 §5.3 流程 + §6.3），**不在 Runtime、也不在 Tool Registry**。Approval Manager 模块位于 **Harness 层 `harness/approval/`**（基线 §18）。

**基线 §6.3 审批流程**（实现按此序）：

```text
Agent 生成工具调用 → Tool Executor → Risk Policy → 需审批?
  → No：执行
  → Yes：创建 Approval Request → Graph Interrupt → Task WAITING_APPROVAL
          → 用户/审批人处理 → 审批结果持久化 → Scheduler/Resume
          → 重新校验身份、权限、参数 → 执行业务工具 → 记录审计结果
```

其中 **Task / Run 状态变更由 Runtime 执行**，Harness 只经 Runtime Ports 提请，不自行改状态（`AGENTS.md` §4 红线 1、§5.9）。

**硬约束**（基线 §6.4 + `AGENTS.md` §5.5）：

- 审批请求**必须关联 Task、Run 和 Tool Call**。
- 审批人身份**由服务端认证**，复用 IAM 用户与角色体系，**不独立建设审批身份系统**。
- 审批请求**有有效期**：**默认 24 小时，且必须可配置**（基线 §6.4、`AGENTS.md` §5.5、ADR-0008）。
- **审批状态独立持久化到 PostgreSQL**：落 `approval` Schema（基线 §13.5）—— `approval.approval_request`、`approval.approval_record`、`approval.approval_policy`、`approval.approval_event`；**不依赖 Redis 或单次 Graph 内存状态**（`AGENTS.md` §4 红线 8）。
- **审批前参数冻结**：提交审批的参数快照必须持久化，审批对象与该快照绑定。
- **参数变更后必须重新审批**。
- **恢复执行时重新校验身份、权限和参数**——审批通过**不代表**可以直接执行。
- **审批通过不代表业务系统一定允许执行**（业务系统权限第三层仍生效）。
- 拒绝、超时、取消**均需持久化**。
- 通过 LangGraph interrupt / Command 恢复执行。

**防止审批后参数被篡改**：审批记录保存参数指纹/快照；恢复执行时比对当前参数与审批快照，**不一致则拒绝执行并要求重新审批**。

### 8. 幂等与可靠性

基线 §5.6：所有具有业务副作用的工具**必须**具备业务幂等键、参数完整性校验、超时控制、重试策略、外部业务状态查询、执行结果确认、操作审计、敏感参数脱敏。

**两个层次的幂等必须分开看（关键）**：

| 层次 | 含义 | 能保证什么 | 不能保证什么 |
|---|---|---|---|
| **平台侧幂等控制** | Tool Executor 生成的幂等键 + 平台自身的去重记录 | 平台**自身**不重复发起同一次工具调用 | **不能**等同于下游业务 Exactly Once |
| **下游业务幂等** | 目标业务系统对同一业务操作的去重能力 | 下游不重复产生业务副作用 | 依赖下游系统实际支持；平台无法单方面保证 |

- **平台生成幂等键 ≠ 下游 Exactly Once**。平台幂等键只有在**被传递到下游且下游据此去重**时，才产生业务层面的防重复效果。
- 平台侧幂等键的**生成规则与作用域待确认**（见待确认问题）。

**超时后的不确定执行结果**：

- HTTP 超时**不等于**执行失败。按基线 §14.2 六步处理：生成业务幂等键 → 持久化操作请求 → 调用业务系统 → 超时后**查询业务状态** → 根据业务系统返回判断成功与否 → 必要时补偿或人工处理。
- **不能简单地因为 HTTP 超时就重新提交付款**（基线 §14.2）。

**重试安全性**：

- 自动重试**仅**允许用于具备幂等保证的工具；无幂等保证的工具超时后**只能查询状态**，不得重发。
- 重试必须携带**同一业务幂等键**。
- **下游不支持幂等、且无法可靠查询业务状态时**：**不得自动重试**可能产生副作用的操作。必须**停止自动推进**，进入**人工确认**或其他**经用户确认的安全处理路径**（不重复提交、显式告警、等待人工裁决）。该统一处理路径的具体形式**待确认**（见待确认问题），**不得自行实现**。

**下游业务系统幂等**：工具需向下游传递幂等键；若下游不支持幂等，工具**必须**在调用前显式暴露这一事实，使上层能选择"不自动重试 + 人工确认"路径。

**不支持幂等的工具如何处理**：具体策略（拒绝执行 / 降级为人工确认 / 强制走异步 Task）**待确认**。

**其他红线**：

- RabbitMQ 的消息 ACK 与 LangGraph Checkpoint **都不能**当作业务 Exactly Once 的保证（基线 §5.6）。
- 工具调用失败后的补偿逻辑**不得**绕过业务系统权限。

### 9. ToolResult / ToolError 统一契约

**已确认契约**（基线 §5.7、`AGENTS.md` §5.6、ADR-0010），不得另起一套：

```python
class ToolResult:
    success: bool
    data: Any
    error: ToolError | None
    metadata: dict

class ToolError:
    code: str
    category: str
    message: str        # 面向 Agent 的安全信息
    retryable: bool
    details: dict       # 内部诊断信息
```

**统一错误分类枚举**（基线 §5.7、`AGENTS.md` §5.6、ADR-0010，已确认）：

`VALIDATION_ERROR` / `AUTHENTICATION_ERROR` / `PERMISSION_DENIED` / `APPROVAL_REQUIRED` / `RESOURCE_NOT_FOUND` / `RATE_LIMITED` / `TIMEOUT` / `UPSTREAM_ERROR` / `INTERNAL_ERROR`

约束：

- **面向 Agent 的错误信息与内部诊断信息必须分离**：`message` 给模型看，**不得包含密钥、敏感请求头、内部堆栈**；诊断细节放 `details`，且 `details` **不得**原样回传给模型。
- **所有**工具（REST / MCP / 内置）返回同一契约。
- `retryable` 与 `category` 共同决定上层重试行为，必须**如实标注**，不得一律 `true`。

### 10. 审计与可观测性

**执行记录**：基线 §13.4 有 `runtime.tool_execution`；基线 §5.6 要求"操作审计"。

**职责归属（三条，不混淆）**：

- **Harness 负责产生工具执行审计信息**——工具名与版本、调用参数（脱敏后）、执行结果、耗时、错误分类、幂等键、审批关联等，由 Tool Executor 在执行过程中生成。
- **Harness 不直接写 Runtime 表**——审计记录经 Runtime 提供的受控接口提交（与 `agent-runtime-development` Skill 中"Harness 不直接写 Runtime 表"的约束一致）。
- **Runtime 不负责工具业务审计逻辑**——Runtime 只提供受控的持久化通道与 Runtime 侧状态一致性，**不解释工具语义、不做工具风险判定**。

**持久化接口**：`runtime.tool_execution` 的写入接口**必须与已确认的 Runtime Ports 边界一致**（Runtime Ports 目录 `backend/src/enterprise_agent/runtime/ports/`；Runtime 定义窄接口、Runtime 提供实现、Harness 只依赖接口）。

> **接口归属待确认**：是否需要**独立的 Tool Execution Audit Port**，还是复用已有的通用 Runtime 事件 / 记录通道，**尚未确认**。**不得自行新增接口、表或字段**——按待确认处理，实施前由用户决策。

- **关联维度**：工具执行记录必须关联 **用户、租户、Session、Task、Run**，以及工具名与版本、幂等键、审批记录（若经过审批）。工具执行记录带**业务幂等键**（`AGENTS.md` §6.2）。
- **请求参数脱敏**：审计与日志中的参数必须脱敏（基线 §5.6 "敏感参数脱敏"）；脱敏**在写入前**完成。
- **执行结果记录**：记录结果、耗时、错误分类、是否重试。
- **审批记录**：`approval.approval_request` / `approval.approval_record` 持久化拒绝、超时、取消（基线 §6.4）。
- **安全事件追踪**：越权尝试、参数越界、凭据失效、审批参数不一致等**安全信号**需可检索、可归因到租户与用户。
- **Langfuse 协作**（基线 §16.1）：记录 Tool 执行耗时等 Trace；**凭据不得进入 Trace**（基线 §15.5）。**不记录模型内部思维链**（`AGENTS.md` §4 红线 14）。

## 企业级安全工程规范

1. 优先使用 Matt Pocock Skills 既有工作流（`/grill-me`、`/to-spec`、`/to-tickets`、`/tdd`、`/implement`、`/code-review`、`/diagnosing-bugs`），不重复实现已有能力。
2. **先阅读文档，再分析架构边界**；动手前确认功能属于 Tool Definition / Registry / Executor / Adapter / Audit 中的哪一层。
3. **明确三者职责边界**：Definition 描述、Registry 发现、Executor 执行——**不得互相代劳**（Registry 不执行、Executor 不做发现、Definition 不含策略执行逻辑）。
4. **不允许 Runtime 直接实现 Harness 的工具业务逻辑**；工具业务逻辑与权限判定属 Harness 的 Tool Executor。
5. **不允许 LLM 自行决定最终权限**（`AGENTS.md` §4 红线 6）。
6. **不允许 MCP 绕过统一 Tool Executor**。
7. **不允许工具直接访问不属于自身权限范围的业务资源**；参数只能收窄范围，不能扩大。
8. **不允许未经确认修改架构基线、`AGENTS.md` 或数据库结构**——数据库变更走版本化 SQL 脚本，不擅自引入 Alembic。
9. **不允许擅自引入新的第三方依赖**；确需引入时先说明必要性、替代方案、成本、影响范围，等待确认。
10. **对未明确的设计问题标记为待确认**，不得自行拍板，也不得把假设写成既定设计。
11. 敏感数据处理贯穿全部代码路径：**凭据、密钥、敏感请求头、内部堆栈**不得进入 Prompt、Checkpoint、AgentEvent、Langfuse Trace 与普通日志。
12. 工具执行**必须有测试覆盖**：权限绕过、参数篡改、审批绕过、身份伪造、幂等与超时恢复（`AGENTS.md` §6.4）。
13. 核心业务逻辑 **TDD**；提交前跑**与本次改动直接相关的最小充分测试集**；未跑的用例**如实写"未跑"**。
14. 不为"看起来完整"跑全量回归；跑之前先说明代价并征询。
15. **不允许把 Registry 的筛选结果当作授权结论**——筛选只收敛候选集，授权判定在 Tool Executor，且每次执行都重新校验。
16. **不允许把平台侧幂等当作下游 Exactly Once**——平台幂等键必须在下游被真正用于去重时才产生业务防重复效果。
17. **不允许未经确认就新增紧急停用开关、审计接口、表或字段**；相关设计标记待确认并交由用户决策。

## 开发工作流（按序执行）

1. **读基线与 `AGENTS.md`** —— 定位 §5 / §5.4 / §5.6 / §5.7 / §6 / §9.3 / §13 / §14.2 / §15 / §16.1。
2. **归类组件** —— 本次改动属于 Definition / Registry / Executor / Adapter / Audit 中的哪几部分。
3. **检查现有实现** —— 是否已有可复用的 Adapter、Schema 校验、错误映射、脱敏器；确认 Ports 边界。
4. **梳理调用链路** —— 从 LLM Tool Call 到 Adapter 到下游的完整路径，标出每一处校验点。
5. **定义接口与数据模型** —— 工具定义字段、Schema、错误映射、审计记录字段。
6. **编写测试用例** —— 先失败测试；覆盖权限、参数篡改、审批、幂等、超时、脱敏。
7. **实现最小可用功能** —— 不超出本任务范围，不预留无用抽象。
8. **执行测试** —— 最小充分测试集优先；未跑如实标注。
9. **安全自查** —— 对照本文末尾清单逐条过，重点是身份可信性、参数不可扩大、凭据不落盘。
10. **执行代码审查** —— 用 `/code-review`。
11. **更新开发文档** —— 架构相关变更同步 `AGENTS.md` / `docs/architecture/` / `docs/adr/`。

## 测试规范

**必测类型**：

| 类型 | 覆盖 |
|---|---|
| 单元测试 | Schema 校验、错误映射、脱敏规则、幂等键生成、风险等级判定 |
| Tool Executor 集成测试 | 完整执行链顺序、每步失败语义、超时、重试 |
| 权限安全测试 | 越权调用、参数篡改扩大范围、审批绕过、身份伪造、跨租户调用、**Registry 已筛选但 Executor 仍拒绝** |
| 审批集成测试 | 参数冻结、审批后参数被改即拒绝、恢复时重新校验、拒绝/超时/取消持久化 |
| 幂等与可靠性测试 | 重复调用不重复副作用、超时后查询状态而非重发、重试携带同一幂等键、**平台幂等未传导至下游时下游仍可能重复副作用（边界确认）**、**下游无幂等且无法查状态时不自动重试** |
| Tool Worker 集成测试 | 未授权任务不被执行、任务关联原始 Tool Call / Task / Run / 可信上下文、重试沿用原幂等键、结果符合统一契约 |
| Adapter 集成测试 | REST 错误码标准化、MCP 不可信描述与结果隔离、连接管理与超时 |
| 凭据测试 | 跨租户不可取用、过期处理、**日志 / 事件 / Trace / Prompt 中无明文凭据** |
| 契约测试 | 所有工具返回 `ToolResult` / `ToolError`；错误分类取值合法；`message` 无敏感信息 |

**要求**：

- 优先单元测试；Adapter、凭据、审批等需要集成测试。
- 使用**项目已有** Python 测试技术栈（pytest 等），**不为此引入新依赖**。
- 权限与审批必须覆盖安全测试（越权、参数篡改、审批绕过、身份伪造）（`AGENTS.md` §6.4）。
- 核心业务逻辑 TDD。

## 与其他 Skills 的协作

本 Skill **只补工具系统与工具安全的专项开发规范**，不重复实现下列 Skill 的功能：

| Skill | 关系 |
|---|---|
| `enterprise-architecture` | 架构边界、依赖方向、技术选型裁决。**工具设计结论必须过一遍它的边界清单。** |
| `agent-runtime-development` | Runtime 层专项规范。与本 Skill 的交界：**工具执行引发的 Task / Run / 事件 / 审批等待状态**归 Runtime；**工具业务逻辑与权限判定**归 Harness。 |
| `/grill-me` | 需求澄清 |
| `/grill-with-docs` | 基于文档澄清需求 |
| `/to-spec` | 产出技术规格 |
| `/to-tickets` | 拆分实施任务 |
| `/tdd` | 测试驱动开发 |
| `/implement` / `/implement-spec` | 执行实现 |
| `/code-review` | 代码审查 |
| `/diagnosing-bugs` | 故障排查 |

推荐组合：模糊需求 → `/grill-with-docs` → `/to-spec` → `/to-tickets` → 实现时用本 Skill 约束 + `/tdd` → 交付前 `/code-review`。

## 交付前自查清单

- [ ] 工具调用**唯一**经 Tool Executor，无任何旁路（尤其 MCP）。
- [ ] Registry 不执行工具；Executor 不做发现；Definition 不含策略执行逻辑。
- [ ] **Registry 的筛选未被当作授权**：Executor 是最终校验入口；每次执行都重新校验可信身份与权限。
- [ ] 工具类型限于 Built-in / REST / MCP / Knowledge / Async；长耗时工具进 Tool Worker Pool（Runtime Worker Pool，入口 `backend/apps/tool_worker`）但**权限校验仍在 Executor**。
- [ ] **Tool Worker 未绕过 Tool Executor**：只执行已授权任务；关联原始 Tool Call / Task / Run / 可信上下文；重试沿用原幂等键；结果遵循统一契约。
- [ ] 权限校验使用**服务端可信身份**；模型输出的身份/租户/角色字段**未被采信**。
- [ ] 工具参数**只能收窄**范围；关键范围字段有服务端侧校验，未信任模型传入值。
- [ ] 三层权限齐备；未因平台放行而跳过业务系统自身授权。
- [ ] 风险等级沿用 `LOW` / `MEDIUM` / `HIGH` / `CRITICAL`；审批判定在 Executor 内。
- [ ] 审批请求关联 Task / Run / Tool Call；参数已冻结；恢复时重新校验身份、权限、参数；参数变更需重新审批；审批有效期默认 24 小时且可配置。
- [ ] 有副作用的工具具备业务幂等键；超时后**查询业务状态**而非直接重发；**未把平台幂等键当作下游 Exactly Once**；下游无幂等且无法查状态时**未自动重试**。
- [ ] 所有工具返回 `ToolResult` / `ToolError`；错误分类取自已确认枚举；`message` 无敏感信息。
- [ ] 凭据只存安全引用；**Prompt / Checkpoint / AgentEvent / Langfuse Trace / 普通日志**中无明文凭据。
- [ ] 凭据有明确归属主体、租户边界与使用范围；跨租户不可取用；未默认所有凭据绑定个人用户。
- [ ] MCP 描述与结果按**不可信外部数据**处理；未影响启用状态、权限判定与风险等级。
- [ ] 审计由 Harness 产生、经 Runtime 受控接口持久化；未直接写 Runtime 表；Runtime 未承担工具业务审计逻辑。
- [ ] 未擅自新增紧急停用开关、审计接口、表或字段；相关项已标记待确认。
- [ ] 工具启用状态按**当前 Task 持有的 Config Snapshot** 判断；执行中未读取最新配置覆盖当前快照；Config Snapshot 不可变原则未被改变。
- [ ] 未在 Runtime 中实现工具业务逻辑；未直接写 Runtime 表（经 Runtime Ports）。
- [ ] 无新增第三方依赖、无未确认的数据库结构改动；未确认项已标记待确认。
- [ ] 权限 / 篡改 / 审批绕过 / 身份伪造 / 幂等 / 超时 / 脱敏测试已写并通过；未跑的如实标注。

## 尚未明确的技术问题（待确认，不得自行拍板）

以下为架构基线未规定、需在实施前由用户决策的点。**确认前按"标记待确认"处理，不写入既定设计**：

1. **工具权限模型的数据结构** —— 基线 §13.3 只列出 `app.tool_permission`（工具授权），**未定义其字段、与 `iam.permission` 的关联方式、租户策略的表达形式**。
2. **REST 与 MCP 的统一调用接口形态** —— 基线定义了各自 Adapter 职责，但**未定义 Executor 侧的统一调用契约**（参数形状、超时/重试如何统一表达）。
3. **凭据存储与 Credential Resolver 的实现方式** —— 基线 §15.5 只说明"根据安全凭据引用获取实际凭据"，**未确定存储位置、加密方式、引用格式、与企业 Vault 的接入路径**；**分层模型另见第 17 项**。
4. **工具幂等键的生成规则与作用域** —— 基线要求"必须具备业务幂等键"，**未规定生成方式（客户端提供 / 服务端派生）、作用域（单次调用 / 单任务 / 跨重试）、与业务系统幂等键的映射**；**下游不支持幂等时的处置另见第 18 项**。
5. **工具风险等级的划分标准** —— 基线 §6.2 给出四级与示例，**未给出可执行的判定规则**（按工具类型？按目标资源？按操作性质？由谁标注？）。
6. **审批与工具执行的边界** —— `approval_required`（布尔）与 `risk_level`（枚举）**存在重叠可能**；二者的优先级与冲突处理未定义；审批**粒度**（单次调用 / 整批 / 任务级）未定义。
7. **外部业务系统的身份传递机制** —— 如何把当前用户的可信身份（`user_id` / `roles` / `departments`）安全地传递给 OA / ERP / MCP Server（OAuth2 委派、签名断言、Token Exchange、透传 ID 等）**未确定**。
8. **工具调用限流与并发控制** —— 基线未定义工具级限流粒度（租户 / 用户 / 工具 / 下游系统）、并发上限与排队策略。
9. **MCP Server 的信任与准入机制** —— 哪些 MCP Server 可被登记为可信源？工具描述是否需要审核？外部 Server 变更工具定义如何被感知？
10. **不可信工具结果的过滤与降级规则** —— MCP / REST 返回内容中包含指令注入或超长文本时的**具体拦截策略**未定义。
11. **Tool Audit 的存储与查询形态** —— 基线列出 `runtime.tool_execution`，但**审计日志的保留期、脱敏字段清单、跨租户查询权限**未定义；**写入接口的归属另见第 16 项**。
12. **工具定义版本与配置快照的绑定粒度** —— 工具修订与 `app.config_snapshot` 的关系（同一工具多版本并存、Task 锁定哪一版）未细化。
13. **Knowledge Tool 的检索权限与执行器的关系** —— 知识检索属于 Harness 的 Knowledge Retriever，还是作为 Tool 经 Executor 统一调度，两者的权限校验如何分工未完全明确。
14. **Tool Skill 与工具的边界** —— 基线第七章 Tool Skills 与 Tool Definition 的职责划分细节在实施前需确认，避免与 Skill 权限（`AGENTS.md` §6.3"不允许 Skill 拥有独立权限"）冲突。
15. **工具的实时紧急停用机制** —— 架构基线**未定义**独立的实时停用开关、生效时机与对在途 Task 的影响。**普通配置变更**走不可变 Config Snapshot（基线 §12.2，已确认原则），**实时安全停用**作为待确认设计保留，**不得自行新增实现**（不新增字段 / 配置模型 / "即时生效"语义）。
16. **Tool Execution Audit Port 是否需要独立定义** —— `runtime.tool_execution` 的写入接口须与已确认的 Runtime Ports 边界一致；是**新增专用 Audit Port**还是**复用既有通用事件 / 记录通道**尚未确认，**不得自行新增接口、表或字段**。
17. **凭据的分层模型与授权规则** —— 用户级 / 租户级 / 企业服务账号级等凭据类型的划分、各类型的归属主体与使用范围、选择与授权规则、跨租户禁止的具体落地方式**均未确定**；**不得默认所有凭据绑定个人用户**，也**不得自行设计凭据表结构**。
18. **下游不支持幂等时的统一安全处理策略** —— 停止自动重试后的**具体处置路径**（人工确认的具体形态、告警与状态归属、是否复用审批体系、是否走异步 Task）尚未确认，需用户决策后统一实现。
19. **Tool Worker 的执行任务载荷与可信上下文传递方式** —— 任务载荷的字段构成、可信上下文（用户 / 租户 / 角色 / 权限）的传递与序列化方式、Worker 侧对上下文的**再校验**时机与责任划分**均未确定**；需与 `agent-runtime-development` Skill 的 Worker 上下文约定对齐后确认。
