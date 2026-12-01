# Agent Harness 与 Agent Runtime 边界说明

> **定位**：本文是《Enterprise Agent V2.0 架构与实现设计文档》的**补充说明**，用于细化 Harness 层与 Runtime 层之间的职责边界、依赖方向与上下文契约。
>
> **效力**：本文不得创造与正式架构基线冲突的新设计。若本文与基线冲突，以 `Enterprise Agent V2.0 架构与实现设计文档.md` 为准，并应回头修正本文。
>
> 对应的基线章节：§2.2 整体架构图、§2.4 Agent Harness Layer、§2.5 Agent Runtime Layer、§3.1 Agent Engine、§3.2 LangGraph Executor、§5.3 Checkpoint 管理、§9 Runtime 生命周期、§9.4 Worker 执行流程。

---

## 1. Harness 与 Runtime 的职责边界

### 1.1 一句话区分

- **Agent Harness = 智能执行层**：决定"做什么、怎么做"。
- **Agent Runtime = 可靠运行层**：决定"在哪跑、跑多久、失败了怎么办"。

### 1.2 职责对照

| 维度 | Agent Harness | Agent Runtime |
|---|---|---|
| 核心职责 | 图执行、上下文构建与压缩、模型调用与路由、工具发现与执行、知识检索、审批控制、Middleware 横切治理 | 任务生命周期、并发调度、状态持久化、Worker 管理、执行恢复 |
| 关键模块 | Agent Engine、LangGraph Executor、Context Manager、Middleware Engine、Model Manager、Tool Registry / Tool Executor、Knowledge Retriever、Approval Manager | Session Manager、Task Manager、Run Manager、Worker Pool Manager、Scheduler、Lease / Heartbeat / Recovery、Checkpoint Coordinator、Event Manager、Concurrency Limiter |
| 状态事实来源 | 无。Harness 不拥有业务状态 | PostgreSQL |
| 是否参与 LLM 推理 | 是 | **否** |
| 是否实现业务工具 | 是（经 Tool Executor） | **否** |
| 是否管理消息队列 | 否 | 是（消费、ACK、重投、死信） |
| 是否管理 Worker 生命周期 | 否 | 是 |

### 1.3 边界判定问法

- 需要知道"用户是谁"吗？→ 身份由 Application Layer 注入，Harness / Runtime 消费可信上下文。
- 需要做业务操作吗？→ Harness（Tool Executor 调用），不是 Runtime。
- 需要调用外部系统吗？→ Harness 发起，Integration Layer 适配。
- 需要改任务状态吗？→ Runtime，且必须经统一状态转换服务。

---

## 2. Agent Engine 与 LangGraph Executor 的职责关系

### 2.1 关系

```
Agent Engine（Harness 执行入口 / 装配器）
      │  装配并调用
      ▼
LangGraph Executor（纯图编排）
      │  节点内经依赖注入使用
      ▼
Context / Model / Tool Registry+Executor / Knowledge / Approval / Middleware
```

### 2.2 Agent Engine 负责

- 固定 Enterprise Agent 的统一执行入口：`initialize` / `execute` / `resume` / `cancel`。
- 装配 ConfigSnapshot、ExecutionContext、RuntimeExecutionContext 与各能力模块。
- 管理执行外壳上限：最大迭代次数、最大工具调用次数、单次模型调用超时、总任务执行超时、最大上下文 Token、最大工具结果长度。
- 向 Runtime 提交 Checkpoint 引用与 AgentEvent（经 Runtime Ports）。

### 2.3 Agent Engine 不负责

- 更新 Task / Run 状态、RabbitMQ ACK、Lease / Heartbeat / Worker 生命周期（属 Runtime Worker）。
- 自行决定 Task 状态迁移、重试与恢复调度（属 Runtime）。
- 直接访问 PostgreSQL / Redis / RabbitMQ 客户端（属 Infrastructure 与 Runtime）。

### 2.4 LangGraph Executor 负责

- 固定图（LangGraph Graph）的节点、边与条件路由：Load Trusted Context → Intent Recognition → Intent Routing → Chat / RAG / Tool / Complex Task → Task Planning → Tool & RAG Execution → Response Formatting → Output Safety Check。
- 在节点间传递 `EnterpriseAgentState`。
- 承载 LangGraph Postgres Checkpointer 的 Graph State 持久化。
- 多轮工具调用循环与"是否继续"判定。

### 2.5 LangGraph Executor 不负责

- 上下文构建、压缩、剪枝（Context Manager）。
- 模型路由与调用（Model Manager）。
- 权限校验、审批、凭据解析、幂等、审计（Tool Executor）。
- 知识库权限过滤条件构建与检索后权限复核（Knowledge Retriever）。
- Middleware 横切治理（Middleware Engine）。
- Task 状态更新、RabbitMQ ACK。
- **不得把 Session / Task / Run 的生命周期状态混入 Graph State**。

### 2.6 判定准则

> LangGraph Executor 只回答"下一步走哪个节点"，不回答"这个节点要做什么业务"。

---

## 3. Runtime Ports 的归属、接口方向与依赖规则

### 3.1 归属

- 窄接口统一定义在 **`backend/src/enterprise_agent/runtime/ports/`**。
- **Runtime 负责提供接口实现。**
- `shared/` 只放真正跨层通用的基础类型（枚举、异常、通用 Schema），**不作为所有 Protocol 的默认存放位置**。

### 3.2 接口方向

```
Harness (Agent Engine 等)
        │  仅依赖抽象（Protocol / ABC）
        ▼
Runtime Ports  (backend/src/enterprise_agent/runtime/ports/)
        │  由 Runtime 提供实现
        ▼
Runtime 内部实现（Checkpoint Coordinator / Event Manager / ...）
```

- Harness **只依赖接口**，不依赖 Runtime 内部实现类。
- Runtime **不允许反向依赖 Harness 的具体实现**。
- Runtime 与 Harness 的**组合发生在 Worker（组合层）**，不发生在任一层内部。

### 3.3 依赖规则

| 规则 | 说明 |
|---|---|
| 单一通道 | Harness ↔ Runtime 的交互一律经 Runtime Ports，不允许旁路 |
| 单向 | Harness → Ports → Runtime，Runtime 不回引 Harness 实现 |
| 窄接口 | Ports 只暴露 Harness 真正需要的能力，不暴露 Runtime 内部数据结构 |
| 无循环 | Ports 不得 import Harness；Harness 不得 import Runtime 实现模块 |
| 组合在 Worker | 具体实现的注入由 Worker 完成，不在 Harness 或 Runtime 内部互相装配 |

### 3.4 第一阶段 Ports 覆盖范围

- Checkpoint 引用维护与查询（供 Harness 提交 Checkpoint 引用）。
- AgentEvent 发布（供 Harness 上报执行事件）。
- 其它 Harness 执行所需的受控运行时能力，按需在 `runtime/ports/` 内按主题拆分文件。

---

## 4. Agent Worker 的宿主进程定位

### 4.1 定位

**Agent Worker 是跨层边界上的宿主进程**，不属于任何单一层。

### 4.2 职责划分

| 归属 | 职责 |
|---|---|
| **Runtime 职责**（Worker 承担） | 任务领取、Session Lock、Lease 获取与续租、Heartbeat、创建 / 恢复 Run、加载 ConfigSnapshot、状态更新、RabbitMQ ACK |
| **Harness 职责**（Worker 内部装配调用） | Agent Engine 与 LangGraph Executor 的业务执行逻辑 |
| **组合层职责**（Worker 承担） | Runtime Ports 实现与 Harness 组件的依赖注入 |

### 4.3 关键澄清

- **Worker 内部装配并调用 Harness 的 Agent Engine。**
- **Agent Engine 和 LangGraph Executor 的业务执行逻辑属于 Harness。**
- **Worker 不代表 Runtime 对 Harness 形成反向依赖。** `Worker → Engine` 是宿主进程内的组合调用，Runtime 层仍不依赖 Harness 层实现。

### 4.4 典型执行链

```
RabbitMQ Consumer
  → 领取 Task / 校验状态 / 取 Session Lock / 取 Lease(+fencing_token)
  → 创建或恢复 Run / 加载 ConfigSnapshot
  → 装配 Agent Engine（注入 Runtime Ports 实现）
  → Engine.execute(execution_context, runtime_context)
      → LangGraph Executor 执行图
      → 经 Ports 提交 Checkpoint 引用、发布 AgentEvent
  → 更新 Run / Task 状态 → 释放 Lease / Lock → RabbitMQ ACK
```

---

## 5. ExecutionContext、ConfigSnapshot、RuntimeExecutionContext

三者职责不同，**不得混用**，也不得塞进同一个宽 dict。

### 5.1 ExecutionContext —— 可信业务执行上下文

| 字段 | 说明 |
|---|---|
| `tenant_id` | 租户标识，服务端注入 |
| `user_id` | 用户标识，服务端注入 |
| `session_id` | 会话标识 |
| `task_id` | 任务标识 |
| `run_id` | 运行标识 |
| `roles` | 用户角色集合 |
| `permissions` | 已授予的权限集合 |
| `request_id` | 请求追踪标识 |
| `conversation_metadata` | 会话级附加元数据（如会话来源、客户端信息） |

约束：

- 身份信息由**服务端认证与授权流程注入**；**不信任前端或 LLM 自行提供的身份信息**。
- **不传递 ORM 对象、数据库 Session 或完整用户实体**，只传递执行所需的标量与轻量结构。
- **Tenant 配额、并发限制、速率限制由 Runtime 负责**，不放入 `ExecutionContext`。
- 不得携带凭据明文。

### 5.2 ConfigSnapshot —— 不可变配置快照

- 表示**本次执行**使用的配置快照，包含本次执行所需的模型、Prompt、Tool 等配置引用及配置内容。
- 配置发布后生成，**执行期间不得因后台配置更新而自动切换**。
- 运行中的 Task 不因后台配置修改而切换配置；每次 Run 记录实际使用的配置修订。
- 具体表结构见基线 §12 配置管理体系。

### 5.3 RuntimeExecutionContext —— 运行时标识

| 字段 | 说明 |
|---|---|
| `task_id` | 任务标识 |
| `run_id` | 运行标识 |
| `attempt` | 执行尝试序号，重试时递增 |
| `fencing_token` | 执行权令牌，用于阻止失效 Worker 写入 |

约束：

- Runtime 负责 `fencing_token` 的生成、管理、续租和校验。
- Harness **只携带并传递** `fencing_token`，不管理 Lease 与 Heartbeat。
- 不含业务语义数据。

### 5.4 契约示例

基线 §3.1 给出的接口形态：

```python
class AgentEngine:

    async def initialize(
        self,
        config_snapshot: ConfigSnapshot,
        runtime_context: RuntimeExecutionContext
    ) -> None: ...

    async def execute(
        self,
        execution_context: ExecutionContext,
        runtime_context: RuntimeExecutionContext
    ) -> None: ...

    async def resume(
        self,
        execution_context: ExecutionContext,
        runtime_context: RuntimeExecutionContext,
        resume_command: ResumeCommand
    ) -> None: ...

    async def cancel(
        self,
        execution_context: ExecutionContext,
        runtime_context: RuntimeExecutionContext
    ) -> None: ...
```

---

## 6. Fencing Token 的传递与校验责任

| 环节 | 责任方 | 说明 |
|---|---|---|
| 生成 | Runtime | 每次获取执行权时分配递增的 `fencing_token` |
| 管理与续租 | Runtime | Lease Manager / Heartbeat Manager 负责 |
| 传递 | Harness | 由 `RuntimeExecutionContext` 携带并原样传递，不解释、不重算 |
| 校验 | Runtime | 事件发布、Checkpoint 引用等受控接口在必要时校验 token |
| 效果 | Runtime | **过期 Worker 不得继续写入 Runtime 状态或产生有效的执行副作用** |

实现约定：

- 关键状态写入使用 PostgreSQL 原子条件更新（携带 token 比对）保证最终一致性。
- Harness 侧**不实现** token 校验逻辑，也不做 Lease 续租。
- 校验失败应返回明确失败语义，不静默降级为"忽略写入"。

---

## 7. Checkpoint 的持久化、引用维护与恢复机制

### 7.1 三方职责

| 角色 | 归属 | 职责 |
|---|---|---|
| LangGraph Postgres Checkpointer | Integration / Infrastructure 性质 | Graph State 的**实际持久化** |
| Runtime Checkpoint Coordinator | Runtime | Checkpoint **引用关联、查询与恢复协调** |
| `runtime.execution_checkpoint_ref` | Runtime Schema | **只记录引用和关联元数据**，不重复保存 Graph State |

### 7.2 硬约束

- **不重复保存 Graph State。**
- **不直接修改 LangGraph Checkpointer 内部表结构。**
- **Worker 不直接操作 `execution_checkpoint_ref`**，只通过 Runtime 提供的受控接口间接生效。
- **Checkpoint 实际状态一律以 Checkpointer 为准。**

### 7.3 恢复协调规则

| 情形 | 处理 |
|---|---|
| Checkpointer 已写入，但引用记录缺失 | **Runtime 恢复流程负责修复引用** |
| 引用存在，但 Checkpointer 实际状态不存在 | **Runtime 恢复流程负责识别并处理**（不得据此宣称可恢复） |
| 两者一致 | 以 Checkpointer 状态继续恢复 |

恢复流程还须遵守基线 §9.6：先确认旧 Worker 已失去执行权、用 Fencing Token 阻止旧 Worker 写入、查询最近 Checkpoint、检查未完成的外部业务操作，再决定恢复当前 Run 还是创建新 Run。

---

## 8. 模块依赖方向与禁止出现的循环依赖

### 8.1 允许的依赖

| 依赖 | 方向说明 |
|---|---|
| Application → Harness / Runtime | 应用接入层调用核心能力 |
| Agent Engine → LangGraph Executor | Harness 层内，Engine 为执行入口与装配器 |
| LangGraph Executor → Harness 其他模块 | 经依赖注入与显式接口进入节点 |
| Agent Engine → Runtime Ports → Runtime 实现 | 跨层向下，只依赖窄接口 |
| Runtime Worker → Agent Engine | 宿主进程内的组合调用（**非反向依赖**） |
| Harness → Integration → Infrastructure | 外部协议与基础设施访问 |

### 8.2 禁止的依赖

| 禁止行为 | 触犯的约束 |
|---|---|
| Runtime 实现模块 import Harness 实现类 | Runtime 不反向依赖 Harness |
| Harness import Runtime 内部实现模块（绕过 Ports） | Engine → Runtime 接口由 Runtime 定义 |
| Ports 模块 import Harness | 循环依赖 |
| Runtime 实现 ↔ Harness 实现 互相 import | 循环依赖 |
| 所有 Protocol 堆放在 `shared/` | `shared/` 只放真正跨层通用的基础类型 |
| Engine / Executor 直接改 Task / Run 状态、直接 ACK MQ、直接获取 Lease | Engine 与 Runtime 分离 |
| Engine / Executor 直接访问 PG / Redis / MQ 客户端 | 业务模块不直接依赖底层存储 SDK |
| Session / Task / Run 状态混入 LangGraph State | 对话状态与业务任务状态分离 |
| LangGraph Executor 内自行做权限校验、审批判断、凭据解析 | Tool Executor 统一收口 |
| Harness 自行管理 Lease / Heartbeat / Worker 状态或校验 Fencing Token | Fencing Token 校验责任属于 Runtime |

### 8.3 典型循环依赖形态（必须避免）

```
harness/engine.py  ──import──▶  runtime/checkpoint/coordinator.py
                                          │
                                          └──import──▶  harness/engine.py   # 禁止
```

正确形态：

```
harness/engine.py  ──import──▶  runtime/ports/checkpoint_port.py   (Protocol)
                                          ▲
                                          │ implements
                          runtime/checkpoint/coordinator.py
```

---

## 9. 关键架构约束与开发时自查清单

### 9.1 关键约束汇总

1. Agent Engine 与 Agent Runtime 分离。
2. LangGraph Executor 与 Harness 分离；统一称 `LangGraph Executor`。
3. Harness ↔ Runtime 只经 `runtime/ports/` 单向交互，Runtime 不反向依赖 Harness。
4. `ExecutionContext` / `ConfigSnapshot` / `RuntimeExecutionContext` 三对象分离。
5. 身份信息服务端注入，不信任前端与 LLM。
6. Fencing Token 由 Runtime 生成、管理、续租、校验；Harness 只携带传递。
7. Checkpoint 的 Graph State 与引用关系分离，引用由 Coordinator 维护，Worker 不直接操作引用表。
8. Agent Worker 是跨层宿主进程，不代表 Runtime 反向依赖 Harness。
9. Session / Task / Run 生命周期状态不进入 LangGraph State。
10. 模型不拥有最终权限；工具执行统一经 Tool Executor 权限校验。

### 9.2 开发自查清单

- [ ] 新增的 Harness → Runtime 交互，是否走的是 `runtime/ports/` 的窄接口？
- [ ] 新的 Protocol 是否被错误地放进了 `shared/`？
- [ ] Runtime 侧是否出现了对 Harness 实现的 import？
- [ ] 是否引入了 Runtime 实现 ↔ Harness 实现的互相 import？
- [ ] 传给 Engine 的三个上下文对象是否被混用或塞进宽 dict？
- [ ] `ExecutionContext` 中是否混入了 ORM 对象、DB Session、完整用户实体或凭据明文？
- [ ] 配额、并发限制、速率限制是否被错误地塞进了 `ExecutionContext`？
- [ ] Harness 是否自行校验 Fencing Token、续租 Lease 或管理 Worker 状态？
- [ ] 是否出现 Worker 直接操作 `execution_checkpoint_ref`？
- [ ] 恢复流程是否覆盖"引用缺失需修复"与"引用悬空需识别"两种情形？
- [ ] 配置快照是否可能在执行期间被后台更新切换？
- [ ] 命名是否统一使用 `LangGraph Executor`？
- [ ] 新增跨层调用是否触及权限、审批、幂等、安全边界？
