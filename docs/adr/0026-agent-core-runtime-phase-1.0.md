# ADR-0026：Agent 核心执行运行时（Phase 1.0）落位与阶段性裁剪

- **状态**：Accepted
- **日期**：2026-12-04
- **来源**：Phase 1.0 规格
  （[phase-1.0-agent-runtime-core.md](../development/phase-1.0-agent-runtime-core.md)）
  §4.1、§13.1 ~ §13.5、§18.3
- **关联**：[ADR-0025](0025-health-check-readiness-model.md)（健康检查三层模型与依赖分级）、
  [ADR-0024](0024-redis-client-foundation.md)（Redis 客户端与基础访问能力）、
  [ADR-0022](0022-database-access-foundation.md)（数据库访问基础层）、
  [ADR-0020](0020-fastapi-application-skeleton.md)（FastAPI 应用骨架）
- **裁决人**：项目负责人

## 问题

Phase 0.x 落地后，工程有了完整的**基础设施底座**（FastAPI 骨架、PostgreSQL
访问层、Redis 客户端、统一请求上下文、进程级配置、资源生命周期、三层健康模型），
**底座之上什么都没有**：

- `harness/` 与 `integration/` 只有包骨架 —— 没有 LangGraph 集成，
  没有 Agent Engine，没有模型调用通路；
- `runtime/` 下有 8 张表的 ORM 映射与 Repository，但那是**可靠运行层**的地基 ——
  它假设上面已经有一个**可被调用的 Agent 执行入口**。**那个入口不存在**。

于是有三件事没有答案：

1. **「Agent 的执行入口在哪」** —— 基线 §3.1 给的是「建议接口」，
   不是已落地的契约。谁来实现 `execute`？`ExecutionContext` / `ConfigSnapshot` /
   `RuntimeExecutionContext` 三个对象谁定义、谁构造、谁消费？
2. **「一次执行长什么样」** —— LangGraph 依赖怎么进？图在什么时候构建、编译？
   State 里该放什么、不该放什么？
3. **「第一行能跑通的代码从哪开始」** —— 没有端点、没有可调用的 Python 接口、
   没有最小可验证的路径。

Phase 1.0 交付的正是这个**缺失的骨架**。但它的落地要面对四类**已有的**约束：

- 阶段名「Agent Runtime Core」与基线术语「Agent Runtime Layer」**字面接近**
  但**所指不同** —— 后者专指 Session / Task / Run / Worker / Lease / Event /
  Checkpoint Coordinator / Scheduler；
- `CLAUDE.md` §5.9 已确认 `ExecutionContext` / `ConfigSnapshot` /
  `RuntimeExecutionContext` 三个对象的**第一阶段字段集**，
  但本阶段**没有**其中两个的任何生产者；
- 本阶段**明确排除** Session 持久化、Task 异步任务、SSE、Tool Registry、
  MCP、RAG、Checkpointer、LLM Gateway —— 于是「一次执行」只能是**同步**的；
- 新增第三方依赖必须**先登记**架构守卫的 SDK 归属表，
  而该表的设计前提是「底层存储驱动有唯一合法归属」。

因此本 ADR **不新增架构**，只把四类**阶段性偏离**显式留痕 ——
让后来者知道「哪些是本阶段故意没做的」「将来在哪里补齐」，
而不必重新推断。

## 决策

### D1 —— 阶段落位：全部落在 Harness 层，`runtime/` 零改动

| 项 | 裁决 |
|---|---|
| 阶段名 | 保留 **Phase 1.0 — Agent 核心执行运行时**（对外沟通用名不变） |
| 代码落位 | **Agent Harness Layer** —— `harness/` 与 `integration/`（外加 `application/` 的接入与服务层、`shared/` 的跨层数据契约） |
| **不落位** | **不进入 `runtime/`** —— Session / Task / Run / Worker / Lease / Event / Checkpoint Coordinator 全部属 Phase 2 及之后 |

**理由**：基线 §2.4 / §3.1 / §3.2 与
[agent-harness-runtime-boundary.md](../architecture/agent-harness-runtime-boundary.md)
§1.2 / §2.4 已明确「LangGraph Executor / Agent Engine / Agent State」
属 Agent Harness Layer；`CLAUDE.md` §4 红线 1、2 要求
「Engine 与 Runtime 分离」「LangGraph Executor 与 Harness 分离」。
把图与 Engine 放进 `runtime/` 会**直接违反红线**。

**术语纪律**：本规格一律使用「Harness（智能执行层）」与
「Runtime（可靠运行层）」两个精确术语；「核心执行运行时」**仅作为阶段名**出现。

**替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 把 LangGraph 图与 Engine 放进 `runtime/` | 字面贴合阶段名，但**直接违反红线 1、2** —— 且 Runtime 层明确「不参与 LLM 推理逻辑」，图的节点恰恰全是推理逻辑 |
| 新建「Core」顶层包 | 在五层架构之外再加一层，依赖方向无处安放；本阶段的内容**全部**能落进既有分层 |
| 把 Agent State 放进 `shared/` | State 是**图内流转数据**（`TypedDict` + LangGraph reducer），不是跨层通用基础类型；`shared/` 只放纯数据契约 |
| `ExecutionContext` 放进 `runtime/` | 它被 Application **写**、被 Harness **读**、将来被 Runtime **写** —— 是真正的跨层件，`shared/` 才是它的位置 |

### D2 —— 上下文对象的阶段性裁剪：保留三个恒 `None` 的 ID，不定义两个空壳

| 对象 | `CLAUDE.md` §5.9 | Phase 1.0 | 补齐时机 |
|---|---|---|---|
| `ExecutionContext` | 第一阶段字段集 | ✅ 定义于 `shared/execution_context.py`；`session_id` / `task_id` / `run_id` **恒为 `None`** | Phase 2 填充三个 ID |
| `ConfigSnapshot` | 第一阶段字段集 | ❌ **不定义** | Phase 6 配置中心落地 |
| `RuntimeExecutionContext` | 第一阶段字段集 | ❌ **不定义** | Phase 2 Runtime 落地 |

**为什么保留三个恒 `None` 的字段**：直接删掉会与已确认的 `CLAUDE.md` §5.9
字段集冲突。但本阶段没有 Session / Task / Run 的持久化，
这三个标识符**没有生产者** —— 因此**保留字段、类型为 `Optional`、
本阶段恒为 `None`**，并在契约文档与代码注释中写明
「本阶段无持久化来源，Phase 2 由 Runtime 侧填充，调用方签名不变」。

**为什么不先定义后填充**：空壳**比缺失更危险**。定义两个恒为空的
`ConfigSnapshot` / `RuntimeExecutionContext`，后续实现者会误以为它们已就绪。
`ConfigSnapshot` 在本阶段没有任何生产者（`app.config_snapshot` 无发布流程），
`RuntimeExecutionContext` 的四个字段本阶段全部无来源。

**为什么不违反 §5.9**：§5.9 描述的是「第一阶段」（整个 Phase 1，含 Session /
Task / 前端）的**最终字段集**；本阶段是 Phase 1 的**第一个可交付切片**，
上述裁剪是**子集关系**，Phase 2 / Phase 6 补齐后即与 §5.9 完全一致。

**替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 删掉三个 ID 字段 | 与已确认的 §5.9 字段集冲突；将来补回会**破坏调用方签名**（这正是 §5.9 承诺要避免的） |
| 定义空的 `ConfigSnapshot` / `RuntimeExecutionContext` | 空壳比缺失更危险 —— 会让人误以为已就绪 |
| 用 `request_id` 顶替 `session_id` | **破坏边界** —— Session 归 Runtime；用 `request_id` 顶替会让「一次会话」与「一次请求」混为一谈 |
| 把三个 ID 放进 `conversation_metadata` | 绕过了类型层面的可见性 —— 那正是 §5.9 保留它们的意义 |

### D3 —— 依赖引入与 SDK 归属登记口径

| 依赖 | 处置 | 理由 |
|---|---|---|
| `langgraph`（+ `langchain-core`） | **新增为生产依赖**（`>=1.2,<2.0`） | 基线已定技术栈；基线 §19 Phase 1 明确包含 LangGraph |
| `httpx` | **从 test 组提升为生产依赖**（版本约束 `>=0.29` 不变） | Integration 层模型实现要发 HTTP 请求；`httpx2` 是 `langsmith` 的依赖、与 `httpx` **不同发行包名**，可共存 |
| `openai` / `langchain-openai` | **不引入** | 只需 OpenAI-compatible 的一种报文形态；厂商 SDK 体积大，且会把厂商类型渗进 Integration 层接口 |
| `httpx2` | **不直接使用** | 随 `langsmith` 传递引入；我们不 import 它，因此不需登记 |

**SDK 归属表登记口径**：`langgraph` / `langchain_core` / `httpx` 登记为
**通用库**（无唯一归属路径），与 `fastapi` / `sqlalchemy` 同类处理。

**理由**：归属表的「唯一合法归属」是为**底层存储驱动**设计的强约束
（Redis SDK 只能落在 `infrastructure/redis/`，防止绕过脱敏连接池）。
图框架与 HTTP 客户端不具备该风险 —— 强行限定唯一路径只会逼出无谓的转换层。
它们的类型（`StateGraph` / `add_messages` reducer / `AsyncClient`）
天然跨 `harness/state`、`harness/graph`、`integration/llm` 使用。

**依赖边界的落地方式**：**图框架的执行细节**（构图、编译、`ainvoke`、
`recursion_limit`、`GraphRecursionError`）集中在
`harness/graph/builder.py` 与 `harness/graph/executor.py`；
**`harness/engine/` 零 langgraph import** —— 这条纪律由
`tests/unit/test_agent_engine.py` 的 AST 断言守住。
`harness/state/` 与 `harness/graph/nodes.py` 只用到 `add_messages` reducer
与运行时上下文读取这两处**纯类型**用途。

**LangSmith 追踪未启用**：`langsmith` 随 `langgraph` 传递引入，
默认不向外发送数据；本阶段**未**启用任何追踪开关，生产代码也不得
直读环境变量设置 `LANGCHAIN_TRACING_V2` / `LANGCHAIN_ENDPOINT`
（架构守卫规则七）。

**替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 引入 `openai` SDK | 只需一种报文形态；厂商类型会渗进 Integration 层接口，且依赖面明显变大 |
| 引入 `langchain-openai` | 同上；且它会带入模型路由 / 工具绑定的抽象，本阶段用不到 |
| 把 `langgraph` 限定唯一归属（如只许 `harness/graph/`） | `harness/state/` 需要 `add_messages` reducer、`harness/graph/nodes.py` 需要运行时上下文读取 —— 强限只会逼出无谓的转换层 |
| 直接用 `httpx2` | 它是 `langsmith` 的依赖，不是我们声明的依赖；直接 import 传递依赖是脆弱的（上游一改就断） |

### D4 —— 「API 进程内同步执行」是刻意的临时形态

| 项 | 内容 |
|---|---|
| 决策 | 本阶段 Agent 执行发生在 **API 进程内、请求同步完成**。没有 MQ、没有 Worker、没有 Task 记录 |
| 理由 | 本阶段范围明确排除 Task 异步系统与 RabbitMQ。要在没有这些的前提下跑通一次执行，只有同步这一条路 |
| **迁移承诺** | Phase 2 落地后，调用方从「API 服务层」换成「Agent Worker」，**`AgentEngine.execute()` 的签名、返回类型、异常语义全部不变**。构图与编译的位置也从 API 进程迁到 Worker 进程（Worker 内部装配 Harness，`CLAUDE.md` §5.9） |
| 副作用（已知且接受） | 一次模型调用会占用一个 API 请求连接与工作线程；模型慢 → API 慢。**生产部署前必须完成 Phase 2** |
| 不做的事 | **不为了「像生产」而提前引入 MQ 或 Task 表** —— 那会引入无法回滚的半成品状态机 |

**替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 本阶段就引入 MQ + Worker | 引入**无法回滚的半成品状态机**：Task 状态机、ACK 语义、幂等键、Outbox 全都还没有经过设计评审 |
| 本阶段就接 Checkpointer | 没有引用表维护、没有 Session 归属 —— 会产生**无法回收、无法追溯**的状态，比不接更糟 |
| 把 Engine 写成「可被 Worker 调用」的形态但本阶段不接 Worker | 已经是这个形态（构造注入 + 稳定签名）；额外抽象没有产出 |

### D5 —— 四处已确认裁决（规格留白处的分叉点）

以下四处**规格未定义或表述存在张力**。**已由项目负责人于 2026-12-04
逐条确认**，本 ADR 一并留痕。

#### D5-1 —— 模型接入参数未配置时，进程**能**启动

- **裁决**：**进程能启动**。启动期构图**不依赖模型连通性**（构图不需要真的调模型）
  → 构图与编译照常在启动期完成；端点在执行时因模型未配置而返回 **503**
  （与「身份提供方未装配」同语义、**理由可区分**）。
  **不做**「未配模型即拒绝启动」—— 那会让开发环境不配模型就起不来进程。
- **替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 未配模型 → 拒绝启动 | 开发环境不配模型就起不来进程；「模型不可用」是**部署形态**，不是配置错误 |
| 未配模型 → 端点返回 500 | 500 是「服务端内部错误」；模型未配置是部署形态，落 500 会让运维从「查堆栈」开始，而实际只需看一眼 `EA_MODEL_BASE_URL` |
| 未配模型 → 端点返回 502 | 502 是「上游返回了失败结果」；而此时**根本没有发出请求** |

#### D5-2 —— 模型名与单次调用超时**由构造期注入节点**

- **裁决**：节点持有 `model_name` / `timeout_seconds`（**构造期注入**），
  `ChatModel.generate` 仍按协议接收这两个参数；
  **Engine 不感知模型参数**（保持规格 §10.1 的构造签名不变）。
- **规格张力**：§10.3 说「上限由 Engine 统一管理」，§10.1 的
  `AgentEngine.__init__` 却**没有**模型参数。
- **裁决的收敛**：§10.3 的「Engine 统一管理」解释为
  「Engine 统一管理**执行**上限（迭代 / 总超时）」——
  **模型参数**（模型名、单次调用超时）不属于执行预算。
- **替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| Engine 持有模型名与超时并传给节点 | 违反规格 §10.1 的构造签名；且 Engine 会因此感知模型参数 —— 与「模型参数属节点构造期」的分层相悖 |
| 模型名与超时只放在 `Settings`，节点现读 | 节点**不得**读全局配置（架构守卫规则七）；且「装配期定一次，运行期不漂移」的要求会被破坏 |

#### D5-3 —— `metadata` 的键长与条目数上限**固定为常量**

- **裁决**：条目数 ≤ **32**、键长 ≤ **64**、值长 ≤ **512**；
  **不新增配置项**（固定常量，写在请求模型的校验里）。
- **理由**：规格 §11.2 只说「键长与条目数有上限」但未给数值。
  `metadata` 是调用方自带的**轻量**上下文，上限的意图是
  「别拿它当数据通道」，而不是「精确控制体量」——
  为此增加三个配置项会让配置面无谓膨胀。
- **替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 三个上限各配一个 `EA_*` 配置项 | 配置面无谓膨胀（39 → 42 项）；这些值没有任何部署形态需要调整 |
| 不设上限 | `metadata` 会被当成数据通道 —— 它**只透传**，不参与任何语义 |

#### D5-4 —— 请求体携带多余字段时**忽略**

- **裁决**：**忽略**（pydantic `extra="ignore"`）——
  请求体携带 `tenant_id` / `user_id` / `roles` 等字段**不报错、也不生效**。
- **连带影响**：安全场景 #19 因此表现为「字段被忽略，服务端身份不受影响」；
  携带身份字段的请求**不会**得到 422。
- **替代方案与否决理由**：

| 方案 | 不采纳的理由 |
|---|---|
| 拒绝（`extra="forbid"`） | 携带身份字段会得到 422 —— 但那会让客户端**误以为身份字段是被支持的**，反而更容易被误用；而且任何前端的额外字段都会导致请求失败 |
| 接受并**生效** | 直接违反「身份绝不由客户端提供」（`CLAUDE.md` §4 红线 6） |

## 实施期偏差与追溯

规格 §「实施后的偏差回填」列出实施期发现的六条偏差。本节是它们的**留痕** ——
规格声明「已在 ADR-0026 中留痕」，此处即该声明的落点。

| # | 偏差 | 处置 |
|---|---|---|
| 1 | §2.3 的「同步节点在 `ainvoke()` 下抛 `TypeError`」不成立 —— 实测 `langgraph==1.2.25` 会卸载到线程池、`ainvoke()` 正常返回 | 约束**保留**（节点仍须 `async def`），但**实测描述**改写；由 `tests/unit/test_langgraph_contract.py` 断言**实测行为** |
| 2 | §10.2 的 `model` / `usage` / `finish_reason` 无处安放 —— State 字段集恰为六个（验收 A5） | 三项**不新增 State 字段**，改随 assistant 消息的 `response_metadata` 携带，由 `harness/state/agent_state.py::read_run_metadata` 读出 |
| 3 | §7.3 的「Executor 是唯一 import `langgraph` 的 Harness 模块」与 §13.2 D2「`add_messages` reducer 天然跨 `harness/state`、`harness/graph` 使用」存在张力 | 口径改为：图框架的**执行细节**集中在 `harness/graph/builder.py` 与 `harness/graph/executor.py`；**`harness/engine/` 零 langgraph import**（这条纪律才是「Engine 可用假 Runner 测」的前提，由测试守住）；`harness/state/` 与 `harness/graph/nodes.py` 只用到 reducer、运行时上下文读取与**运行期配置读取**（`get_config`）三处纯类型用途 —— 节点不含任何图框架的**编排**逻辑 |
| 4 | §11.2 的 `query` 长度上限在协议层设静态上限会让「把上限调大」不生效 | 长度校验移到路由层，**上限取自配置项** `EA_AGENT_MAX_QUERY_LENGTH`；失败仍产出 422 信封 |
| 5 | §11.3 的「`query` 空白串 → 400」在服务层与 Engine 各有一份 | **两处都保留**：服务层那份是接入层契约（面对「执行入口」，不应依赖被调用方的内部实现），Engine 那份是纵深防御。两处抛同一异常类型 |
| 6 | §10.1 的 `AgentEngine.__init__` 保留 `chat_model` 参数，但 Engine 本阶段不直接调用它 | 保留该参数是为了让 Engine 的依赖集**完整**（将来接模型路由 / 工具时不必改构造签名）。模型调用收敛在 `generate` 节点 |

**后续补记（模块级验收审计后）**：

| # | 偏差 | 处置 |
|---|---|---|
| 7 | §10.1 的 `prompt` 构造参数**曾是死参数** —— 装配层把它喂给 Engine 的同时又喂给图构建器，Engine 那份从未被读取，「可注入覆盖」静默失效 | **不再死参数**：Engine 每次执行经 `configurable` 通道下发 system prompt（`harness/graph/contracts.py::SYSTEM_PROMPT_CONFIG_KEY`），**运行期覆盖优先于构图期默认值**。同时把两份文案常量合并到 `harness/prompts.py`（唯一一份定义） |
| 8 | §13.8 D8#1 的「节点必须 `async def`」之外，本阶段新增一条约束：**system prompt 走运行期通道**，故节点需能读取执行期配置 | 节点用 `langgraph.config.get_config()` 读取 `configurable`；不在图执行中（节点独立调用测试）时**捕获 `RuntimeError` 并回退**到构图期默认值 |
| 9 | §7.4 的迭代上限只约束了「不小于 1」，但本图**最少需要 4**（节点数 + 1）—— 配得过小会让**每个请求**都立刻超限，且被误报为「调用方请简化请求」 | 下界**上移到图拓扑**（`harness/graph/builder.py::MIN_RECURSION_LIMIT`），由**装配层在启动期校验**：配置不足 → **启动失败**，而不是让进程带着一个「所有请求都 400」的炸点跑起来 |
| 10 | §12.1 的「模型调用失败的统一出口」漏了 `httpx.InvalidURL` —— 它**不是** `TransportError` 的子类，畸形 `base_url` 会穿过 Integration 层逃逸成 500 | Integration 层**显式捕获**并归一化为 `LLMUpstreamError`（`reason=invalid_base_url`）→ 502，保持「模型调用失败的统一出口」 |
| 11 | §12.4 的日志纪律只记「诊断明细走 debug」，运维在 INFO 级别**无法区分 401 / 429 / 500** | Integration 层在**上游失败**时记一条 **warning**，只带归一化 `reason` 与 `status_code` —— **不记报文、不记 URL、不记 API Key** |

## 影响

- **代码落位**：新增生产代码落在 `harness/`、`integration/`、`application/`、
  `shared/`；**`runtime/` 目录零改动**。
- **新增端点**：`POST {EA_API_PREFIX}/agent/execute` —— 同步执行一次 Agent 交互。
- **新增配置项 10 个**：`EA_MODEL_BASE_URL` / `EA_MODEL_NAME` /
  `EA_MODEL_API_KEY` / `EA_MODEL_TIMEOUT_SECONDS` /
  `EA_AGENT_MAX_ITERATIONS` / `EA_AGENT_EXECUTION_TIMEOUT_SECONDS` /
  `EA_AGENT_MAX_QUERY_LENGTH` / `EA_DEV_IDENTITY_TENANT_ID` /
  `EA_DEV_IDENTITY_USER_ID` / `EA_DEV_IDENTITY_ROLES`。
  **配置面从 29 项增至 39 项**。
- **新增生产依赖**：`langgraph` / `langchain-core` / `httpx`。
- **新增护栏**：production 环境**禁止**配置开发态身份（拒绝启动）。
- **明确不做**（规格 §15）：Session 持久化、Task 异步任务、SSE 流式响应、
  Tool Registry 与工具权限体系、MCP 接入、RAG 检索与知识库、
  复杂多 Agent 协作、Human-in-the-loop、Checkpointer 持久化、
  模型供应商管理及 LLM Gateway、意图识别与条件路由、
  上下文构建 / Token 预算 / 压缩 / 剪枝、Middleware Engine、
  配置快照发布流程、IAM 登录与令牌签发。
- **已知代价**：同步执行占用 API 请求连接与工作线程；
  API Key 暂以 `SecretStr` 环境变量承载（Credential Resolver 属 Phase 4）。
- **本 ADR 不推进 Phase 2**：只交付 Agent 核心执行运行时。

## 替代方案

见 D1 ~ D5 各节内的「替代方案与否决理由」表格。

## 来源与追溯

- 规格：[Phase 1.0 规格](../development/phase-1.0-agent-runtime-core.md)
  §4（术语澄清与分层落位）、§7（LangGraph 集成设计）、§9（执行上下文设计）、
  §10（基础执行能力）、§11（HTTP 接入契约）、§12（异常处理与资源管理）、
  §13（实施决策清单 D1 ~ D8）、§15（不在范围内的内容）、§18（Further Notes）。
- 工单：`docs/development/phase-1.0-agent-runtime-core-tickets.md`
  （EA-1000-T01 ~ T15）。
- 相关文档：`docs/architecture/agent-harness-runtime-boundary.md` §1 ~ §3。
