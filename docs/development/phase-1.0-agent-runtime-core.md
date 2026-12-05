# Phase 1.0 —— Agent 核心执行运行时 Spec

> 状态：**已实施**（2026-12-04）。
> 票据拆分：[phase-1.0-agent-runtime-core-tickets.md](./phase-1.0-agent-runtime-core-tickets.md)（EA-1000-T01 ~ T15）。
> 决策留痕：[ADR-0026](../adr/0026-agent-core-runtime-phase-1.0.md)。
> 关联阶段：Phase 0.4B（应用骨架）、Phase 0.5B（数据库访问基础层）、Phase 0.5D-01（Redis）、Phase 0.5E-01（请求上下文与中间件）、Phase 0.5F-01（统一配置管理）、Phase 0.6-01（基础设施资源生命周期）、Phase 0.7-01（健康检查与就绪状态）。
> 关联 ADR：ADR-0020（应用骨架）、ADR-0021（骨架补充裁决）、ADR-0022（数据库访问基础层）、ADR-0024（Redis 客户端）、ADR-0025（健康检查三层模型）；**本阶段新增 ADR-0026**（见 §13.4）。
> 基线依据：《Enterprise Agent V2.0 架构与实现设计文档》§2.4 / §2.6 / §3.1 / §3.2 / §3.3 / §15.1 / §19（Phase 1）；`docs/architecture/agent-harness-runtime-boundary.md` §1~§3。
>
> **章节索引**：§1 背景与目标 · §2 工程现状核对 · §3 用户故事 · §4 术语澄清与分层落位 · §5 模块职责与边界 · §6 核心组件与关系 · §7 LangGraph 集成设计 · §8 Agent State 设计 · §9 执行上下文设计 · §10 基础执行能力 · §11 HTTP 接入契约 · §12 异常处理与资源管理 · §13 实施决策清单 · §14 测试策略与验收标准 · §15 明确不在本阶段范围内的内容 · §16 与后续模块的依赖关系 · §17 交付物清单 · §18 Further Notes。
>
> **实施后的偏差回填**（与规格的差异，全部为**实施期发现并已显式处理**）：
>
> 1. **§2.3 的「同步节点在 `ainvoke()` 下抛 `TypeError`」在锁定版本上不成立** ——
>    实测 `langgraph==1.2.25` 会把同步节点卸载到线程池执行、`ainvoke()` 正常返回。
>    `tests/unit/test_langgraph_contract.py` 因此断言**实测行为**而非规格的旧结论；
>    本项目**仍然要求**节点写成 `async def`（项目纪律，由节点单测与
>    `tests/unit/test_agent_engine.py` 的 AST 断言守住）。
> 2. **§10.2 的 `model` / `usage` / `finish_reason` 的承载位置** ——
>    State 的字段集**恰为六个**（验收 A5），因此这三项**不新增 State 字段**，
>    而是随 assistant 消息的 `response_metadata` 携带，
>    由 `harness/state/agent_state.py::read_run_metadata` 读出。
> 3. **§7.3 的「`Executor` 是唯一 import `langgraph` 的 Harness 模块」** ——
>    与 §13.2 D2「`add_messages` reducer 天然跨 `harness/state`、`harness/graph` 使用」
>    存在张力。实施口径：**图框架的*执行细节***（构图 / 编译 / `ainvoke` /
>    `recursion_limit` / `GraphRecursionError`）集中在 `harness/graph/builder.py`
>    与 `harness/graph/executor.py`；**`harness/engine/` 零 langgraph import**
>    （这条纪律才是「Engine 可用假 Runner 测」的前提，由测试守住）；
>    `harness/state/` 与 `harness/graph/nodes.py` 只用到 reducer、运行时上下文
>    读取与**运行期配置读取**（`get_config`）这三处**纯类型**用途 —— 节点
>    不含任何图框架的**编排**逻辑（构图 / 编译 / 迭代上限 / 异常翻译）。
> 4. **§11.2 的 `query` 长度上限**在协议层**不设静态上限** ——
>    上限来自配置项 `EA_AGENT_MAX_QUERY_LENGTH`，随部署形态变化；
>    静态上限会让「把上限调大」不生效。长度校验放在路由里，
>    失败仍产出 **422** 错误信封。
> 5. **§11.3 的「`query` 空白串 → 400」**在**服务层与 Engine 各有一份** ——
>    服务层那份是**接入层契约**（面对的是「执行入口」，不应依赖被调用方的
>    内部实现），Engine 那份是**纵深防御**。两处抛同一异常类型。
> 6. **§10.1 的 `AgentEngine.__init__` 保留 `chat_model` 参数**，
>    但 Engine 本阶段**不直接调用**它（模型调用收敛在 `generate` 节点，
>    规格 §3.5 用户故事 45）。保留该参数是为了让 Engine 的依赖集**完整**：
>    将来接模型路由 / 工具时不必改构造签名。
> 7. **§10.1 的 `prompt` 构造参数原为死参数** —— 装配层把它同时喂给
>    Engine 与图构建器，而 Engine 那份**从未被读取**，「可注入覆盖」静默失效。
>    处置：**Engine 每次执行经 `configurable` 通道下发** system prompt
>    （`harness/graph/contracts.py::SYSTEM_PROMPT_CONFIG_KEY`），
>    **运行期覆盖优先于构图期默认值**；两份文案常量合并到
>    `harness/prompts.py`（**唯一一份定义**，图节点与 Engine 共用）。
> 8. **§7.4 的迭代上限只约束「不小于 1」** —— 但本图**最少需要 4**
>    （节点数 + 1），配得过小会让**每个请求**都立刻超限，且被误报为
>    「调用方请简化请求」。处置：下界**上移到图拓扑**
>    （`harness/graph/builder.py::MIN_RECURSION_LIMIT`），
>    由**装配层在启动期校验** —— 配置不足 → **启动失败**。
> 9. **§12.1 的「模型调用失败的统一出口」漏了 `httpx.InvalidURL`** ——
>    它**不是** `TransportError` 的子类，畸形 `base_url` 会穿过
>    Integration 层逃逸成 500。处置：Integration 层**显式捕获**并归一化为
>    `LLMUpstreamError`（`reason=invalid_base_url`）→ 502。
> 10. **§12.4 的日志纪律只记「诊断明细走 debug」** —— 运维在 INFO 级别
>    **无法区分 401 / 429 / 500**。处置：Integration 层在**上游失败**时记
>    一条 **warning**，只带归一化 `reason` 与 `status_code`，
>    **不记报文、不记 URL、不记 API Key**。
>
> 上述偏差均**不改变**规格的对外契约（端点请求 / 响应、错误映射、
> State 字段集、依赖边界）。**本段即这批偏差的唯一权威留痕** ——
> ADR-0026 曾另存一份「实施期偏差与追溯」，两份副本必然漂移，
> 已按 ADR-0031 D2 收敛到本处（ADR 只留决策与理由）。

---

## 1. 背景与目标

### 1.1 问题陈述（用户视角）

工程已经有一套完整的基础设施底座 —— FastAPI 应用骨架、PostgreSQL 访问层、Redis 客户端、统一请求上下文、进程级配置管理、基础设施资源生命周期、三层健康模型。但**底座之上什么都没有**：

- `backend/src/enterprise_agent/harness/` 与 `integration/` 目前**只有包骨架**（各一个 `__init__.py`）。没有 LangGraph 集成，没有 Agent Engine，没有模型调用通路。
- `runtime/` 下有 8 张表的 ORM 映射与 Repository（Session / Task / Run / Worker / Event / Checkpoint / Outbox），但那是**可靠运行层**的地基 —— 它假设上面已经有一个可被调用的 Agent 执行入口。**那个入口不存在**。
- 任何人想验证「这个 Agent 到底能不能跑一次」，现在只能靠读基线文档脑补 —— 没有可运行的最小链路，没有可断言的接口形状。

于是新接手的人（无论是人还是 agent）面临三个具体困境：

1. **「Agent 的执行入口在哪」没有答案。** 基线 §3.1 给了 `AgentEngine` 的建议接口，但那是**建议**，不是**已落地的契约**。谁来实现 `initialize` / `execute` / `resume` / `cancel`？它们之间的边界在哪？`ExecutionContext` / `ConfigSnapshot` / `RuntimeExecutionContext` 三个对象谁定义、谁构造、谁消费？没有一份文档把这些串起来，实现者只能各自发挥，最后拼不到一起。
2. **「一次执行长什么样」没有答案。** LangGraph 依赖要怎么进？图在什么时候构建、什么时候编译、编译出来的实例能不能跨请求复用？State 里该放什么、不该放什么？这些决定了后面 Session / SSE / Tool Registry 能不能接得上。**这一步定错，后面每个阶段都要返工。**
3. **「第一行能跑通的代码从哪开始」没有答案。** 没有端点、没有可调用的 Python 接口、没有最小可验证的路径 —— Phase 1 的第一个工单就卡在「无从下手」。

本阶段要交付的，正是这个**缺失的骨架**：让固定单 Agent 能够被构建、被编译、被初始化、被调用一次，并且这次调用是**可测试的、可断言的、边界清晰的**。

### 1.2 目标

1. **建立 Agent 核心执行运行时**：LangGraph 图的定义、构建、编译、初始化与执行入口，形成一条**从 HTTP 请求到模型响应**的最小闭环。
2. **定义最小可用的 Agent State**：只放当前阶段真正需要的字段，明确输入 / 内部状态 / 输出的边界，不提前引入尚未确定的业务字段。
3. **定义执行上下文契约**：可信身份（tenant / user / roles）与请求关联信息（request_id）如何从接入层传到图节点，**且不同请求之间状态严格隔离**。
4. **不重复实现认证与权限体系**：身份由服务端注入，Runtime 与 Harness 都不自行判定权限。
5. **留下合理的扩展边界**：为后续 Session、SSE、Tool Registry、Checkpointer 留出**接口形状**，而不是提前实现这些模块。

### 1.3 目标之外（本阶段不做）

见 §15。

---

## 2. 工程现状核对

> 以下全部以**当前仓库代码**为准核对过，不以基线文档的规划为准。

### 2.1 已具备且可直接复用的资产

| 资产 | 位置 | 本阶段复用点 |
|---|---|---|
| 应用工厂 | `application/api/app.py` `create_app()` | 挂载新的 v1 路由；lifespan 中装配 Agent 运行时组件 |
| 组合层入口 | `apps/api/main.py` | 进程内唯一一份 `Settings`；应用对象由组合层交给 uvicorn |
| 依赖注入 | `application/api/deps.py` | `get_request_id` / `get_settings` 已就绪；新增「取 Agent 执行入口」「取身份提供方」两个依赖 |
| 统一错误信封 | `application/api/errors.py` + `application/api/exceptions.py` | 新增的异常全部走 `EnterpriseAgentError` 家族 → 自动产出同形信封 |
| 统一错误分类 | `shared/enums` `ErrorCategory` | 九类分类不新增；模型侧错误映射到 `UPSTREAM_ERROR` / `TIMEOUT` / `RATE_LIMITED` |
| 跨层异常基类 | `shared/exceptions` `EnterpriseAgentError` | LLM 侧错误继承它，携带 `code` / `category` / `details` |
| 请求上下文 | `shared/request_context.py` | `request_id` 的唯一来源 |
| 进程配置 | `infrastructure/config/settings.py` | 新增模型接入参数与开发态身份参数；配置项命名、脱敏、校验、护栏全部复用既有机制 |
| 资源生命周期 | `infrastructure/lifecycle.py` `ManagedResource` / `ResourceManager` | 本阶段无新增基础设施资源（无 MQ / Milvus / MinIO），但「启动期建立、关闭期释放」的**时序纪律**复用 |
| 进程阶段状态机 | `infrastructure/lifecycle.py` `ProcessPhaseTracker` | 构图失败 → 启动失败；阶段推进沿用既有语义 |
| 架构守卫 | `tests/unit/test_architecture_imports.py` | 规则五 SDK 归属表需登记新依赖；规则七（禁直读环境变量）继续生效 |

### 2.2 当前**不存在**的能力（现状确认）

| 能力 | 状态 | 说明 |
|---|---|---|
| LangGraph 集成 | ❌ 无 | `langgraph` 未在依赖声明中；`harness/graph/` 目录不存在 |
| Agent Engine | ❌ 无 | `harness/engine/` 目录不存在 |
| Agent State | ❌ 无 | `harness/state/` 目录不存在 |
| 执行上下文对象 | ❌ 无 | `ExecutionContext` 未定义（`shared/` 只有 `request_context.py` 与 `exceptions/`） |
| 模型调用通路 | ❌ 无 | `integration/llm/` 目录不存在；`langchain` / `openai` 依赖未声明 |
| 身份提供方 | ❌ 无 | `application/iam/` 只有 ORM 模型与 Repository，无 `IdentityProvider` 抽象 |
| 业务路由 | 仅 1 条 | `application/api/routers/v1/__init__.py` 只有版本信息路由 |
| 配置快照 | 表已建、流程未建 | `app.config_snapshot` 有 ORM 映射，但无发布流程、无配置管理（Phase 6） |
| Checkpointer | ❌ 无 | `runtime/checkpoint/` 只有引用表 ORM（`execution_checkpoint_ref`），Graph State 持久化属 Phase 2 |
| RabbitMQ / Milvus / MinIO | ❌ 无 | 只有未来接入契约（`infrastructure/future_contracts.py`），无客户端 |

### 2.3 依赖引入的事实核对（已实机验证）

在隔离 venv 中实测 `langgraph` 的解析结果与 API 行为：

| 事实 | 结论 |
|---|---|
| 可解析版本 | `langgraph==1.2.25`（要求 Python `>=3.10`）→ 本工程 3.11.15 满足 |
| 传递依赖 | `langchain-core==1.9.0`（要求 `>=3.11,<4`）、`langgraph-checkpoint`、`langgraph-prebuilt`、`langgraph-sdk`、`langsmith==0.16.17`（要求 `>=3.11`）、`httpx2==2.17.1`、`orjson`、`xxhash`、`zstandard` 等 |
| HTTP 客户端共存 | `httpx2`（langsmith 依赖）与本仓库既有的 `httpx==0.29.0` **是不同发行包名，可共存**，互不覆盖 |
| starlette 1.10 的 `TestClient` | 依赖 `httpx2`；`httpx2` 随 `langgraph` 进入依赖树后 `TestClient` 会变得可导入 —— **但本仓库继续不使用 `TestClient`**（CLAUDE.md §11 已定），测试继续用 `httpx` 的 `ASGITransport` |
| 图构建 API | `StateGraph(S)` → `add_node` / `add_edge` / `compile()` → `ainvoke()` 可用 |
| **节点必须异步** | 同步节点函数在 `ainvoke()` 下会抛 `TypeError: No synchronous function provided to "<node>"` —— **节点函数必须写成 `async def`**（**实测以偏差回填 #1 为准**：langgraph 1.2.25 会把同步节点卸载到线程池、`ainvoke()` 正常返回，抛 `TypeError` 的旧描述不成立；本项目**仍要求**节点写成 `async def` —— 属项目纪律，由节点单测与 AST 断言守住） |
| 迭代上限 | `config={"recursion_limit": N}` 超限抛 `langgraph.errors.GraphRecursionError` |
| 节点异常传播 | 节点内抛出的异常**原样透出**（不被包装）→ 可直接由上层映射为统一错误契约 |
| 状态隔离 | 同一编译产物并发 `ainvoke()`，各请求的 `context` 与初始 state 互不干扰（实测 5 路并发） |
| 请求级上下文 | `context` 是 `ainvoke()` 的**独立关键字参数**（`config` 内不生效），节点内经 `langgraph.runtime.get_runtime().context` 读取 —— **实测确认** |
| Checkpointer | `compile(checkpointer=...)` 可不传；不传则无跨调用状态保留（本阶段据此不接） |
| 导入开销 | `import langgraph.graph` + `langchain_core.messages` ≈ 0.28s（进程级一次性，可接受） |

---

## 3. 用户故事

> 编号连续；每条形如「作为 X，我希望 Y，以便 Z」。

### 3.1 应用开发者（使用本运行时的人）

1. 作为应用开发者，我希望拿到一个**确定签名**的 Agent 执行入口，以便我不用每次都重新推断该传哪些参数。
2. 作为应用开发者，我希望执行入口只接收**可信身份 + 用户输入**两样东西，以便我不必为每次调用组装一串配置对象。
3. 作为应用开发者，我希望模型接入参数（端点、模型名、超时）在**装配期**确定一次，以便运行期不出现「这次调用用 A 模型、下次用 B 模型」的漂移。
4. 作为应用开发者，我希望调用方可以**替换**模型实现，以便我在测试里换成假模型、在生产里换成真实模型，而业务代码一行不改。
5. 作为应用开发者，我希望图的结构在**启动期**就能确定并校验，以便构图写错在启动时就暴露，而不是等第一个用户请求打进来才发现。
6. 作为应用开发者，我希望编译出来的图实例**可以跨请求复用**，以便我不必为每个请求重建图。
7. 作为应用开发者，我希望每次执行的结果是**一个明确的结构化对象**（而不是裸 dict），以便调用方能稳定地读出答案与用量。
8. 作为应用开发者，我希望执行失败时抛出**本项目统一的异常类型**，以便接入层能自动把它转成既有的错误信封，我不用再写一遍错误处理。
9. 作为应用开发者，我希望模型侧失败能被区分成「上游失败」「超时」「被限流」，以便调用方采取不同的补救动作（重试 / 降级 / 提示稍后）。
10. 作为应用开发者，我希望模型调用有**明确的上限**（单次调用超时、总执行超时），以便一个挂死的上游不会拖垮整个进程。
11. 作为应用开发者，我希望我能读到「这次执行用了哪个模型、消耗了多少 token」，以便做成本归因与容量估算。
12. 作为应用开发者，我希望 LangGraph 相关的异常（迭代超限等）也被翻译成本项目的错误分类，以便监控面板上的错误分类是有限的九类而不是几十种。
13. 作为应用开发者，我希望配置项通过**环境变量**配置而不是散落在代码里，以便不同部署形态用不同配置，且不出现第二个配置来源。
14. 作为应用开发者，我希望模型 API Key 是**机密类型**，以便它不出现在启动日志、异常文本与配置打印里。
15. 作为应用开发者，我希望新增依赖被登记进架构守卫的 SDK 归属表，以便「谁可以 import 什么」是机器可判定的，而不是靠自觉。

### 3.2 接入层开发者（FastAPI 侧）

16. 作为接入层开发者，我希望有一个**同步**的 HTTP 端点能跑一次完整 Agent 执行，以便我在没有 SSE、没有 Session 持久化的前提下先验证端到端链路。
17. 作为接入层开发者，我希望端点请求体足够小（一个问题 + 可选元数据），以便它是一个清晰的契约而不是一堆内部字段。
18. 作为接入层开发者，我希望端点响应带上 `request_id`，以便前端报错时能和服务端日志对上。
19. 作为接入层开发者，我希望端点层的业务逻辑住在**服务层**而不是路由里，以便路由保持「校验 + 编排 + 响应转换」三件事。
20. 作为接入层开发者，我希望身份通过**依赖注入**拿到，而不是在路由里读环境变量或读请求头，以便「可信身份由服务端注入」这条纪律有物理落点。
21. 作为接入层开发者，我希望身份提供方**可替换**（本阶段是开发态静态身份，将来是 IAM），以便接入层不需要为将来重写。
22. 作为接入层开发者，我希望开发态身份在**生产环境配不了**，以便生产不会误用一个写死的租户与用户跑真实业务。
23. 作为接入层开发者，我希望身份提供方缺失时端点返回**明确的 503 与理由**，而不是 500，以便运维一眼看出是「没装身份源」而不是「代码有 bug」。
24. 作为接入层开发者，我希望参数校验失败返回既有的 422 错误信封，以便前端错误处理逻辑不用为新端点写分支。
25. 作为接入层开发者，我希望模型上游挂了时端点返回 502、超时返回 504，以便调用方能区分「我的请求有问题」和「上游有问题」。
26. 作为接入层开发者，我希望新增端点不破坏现有的 `/health/live`、`/health/ready` 与版本信息路由，以便已有运维契约不受影响。

### 3.3 运行时与图节点开发者

27. 作为图节点开发者，我希望 State 是**一个明确的 TypedDict**，以便 IDE 与 mypy 能查出错字段名。
28. 作为图节点开发者，我希望 State 只包含**当前阶段真正需要的**字段，以便我不用理解一堆还不会用上的字段。
29. 作为图节点开发者，我希望「哪些字段是外部输入、哪些是节点间流转、哪些是最终输出」在类型层面就能看出来，以便我不把中间态误当成输出。
30. 作为图节点开发者，我希望可信身份字段（tenant / user / roles）在 State 里**只读**，以便模型永远改不了它。
31. 作为图节点开发者，我希望节点函数是**纯函数式的**（输入 state，输出增量），以便我能独立地测一个节点。
32. 作为图节点开发者，我希望节点是 `async def`，以便我不用再被 LangGraph 的「同步节点在异步调用下报错」坑一次。
33. 作为图节点开发者，我希望请求级上下文（request_id、身份）能通过**运行时上下文**传到节点里，以便我不把它塞进 State 造成字段污染。
34. 作为图节点开发者，我希望节点里抛出的异常**原样透出**，以便我不用研究 LangGraph 的异常包装行为。
35. 作为图节点开发者，我希望我能单独拿到**编译后的图对象**做契约测试（节点集合、边集合），以便图的形状是可断言的。
36. 作为图节点开发者，我希望图的**迭代上限**是可配置的，以便我能在测试里把它调到很小来验证超限路径。
37. 作为图节点开发者，我希望同一个图实例能被**并发**调用而不串数据，以便我不用为每个请求重建图。

### 3.4 安全与合规相关角色

38. 作为安全负责人，我希望身份信息**永远不由客户端提供**，以便客户端无法通过伪造 header 冒充其他租户。
39. 作为安全负责人，我希望 API Key **不出现在**日志、错误信息、State、图节点入参里，以便凭据不随排障信息外流。
40. 作为安全负责人，我希望模型**看不到**租户与用户标识（除非未来明确需要），以便模型侧不存在越权信息。
41. 作为安全负责人，我希望架构守卫能判定「业务代码直连底层 SDK」与「未登记的第三方 SDK」，以便依赖边界不会随时间腐化。
42. 作为安全负责人，我希望生产环境**禁止**配置开发态身份，以便生产不会以固定租户身份对外服务。
43. 作为审计方，我希望每次执行都能通过 `request_id` 串起「谁在什么时候问了什么、调了哪个模型」，以便事后可追溯。

### 3.5 后续阶段开发者（为接续者预留）

44. 作为后续阶段开发者，我希望当前阶段的执行入口**签名稳定**，以便接 Session / SSE 时不用改调用方。
45. 作为后续阶段开发者，我希望模型调用点被**收敛到一处**，以便接 Tool Registry 时知道该在哪里扩展。
46. 作为后续阶段开发者，我希望图的节点与边是**数据可枚举的**，以便将来加条件路由（意图识别）时有明确插入点。
47. 作为后续阶段开发者，我希望 State 里**没有**预留一堆空字段，以便将来按真实需要加字段而不是先占坑。
48. 作为后续阶段开发者，我希望本阶段用到的 LangGraph 机制（`context` 通道、`recursion_limit`）都是**已验证过的用法**，以便我不必重新踩坑。
49. 作为后续阶段开发者，我希望规格里写清「哪些字段**故意没有**放」，以便我不误以为是遗漏。
50. 作为后续阶段开发者，我希望规格写清「本阶段引入、但属于后续阶段兑现的阶段性裁剪」，以便我知道将来要补什么。

---

## 4. 术语澄清与分层落位

> **这是本规格最重要的一节。** 阶段名与基线术语存在表面冲突，此处一次性说清，后续全文不再混用。

### 4.1 「Agent Runtime Core」这个名字

用户为本阶段取名 **Agent Runtime Core**。在本项目的术语体系里，「Agent Runtime」有一个**已被基线定义的专有含义**：

> 基线 §2.5：**Agent Runtime Layer = 可靠运行层**，负责 Session / Task / Run / Worker Pool / Scheduler / Lease / Recovery / Checkpoint Coordinator / Event Manager / Concurrency Limiter。
> 「Runtime 不参与 LLM 的具体推理逻辑，也不直接实现业务工具。」

而本阶段交付的内容 —— **LangGraph 图的构建与执行、Agent State、Agent Engine、执行上下文** —— 在基线里全部属于 **Agent Harness Layer（智能执行层）**：

> 基线 §2.4：Agent Harness Layer 负责「Agent 执行入口 / LangGraph Graph 构建和执行 / 上下文构建与压缩 / 模型调用和模型路由 / 工具发现和执行 / 知识库检索 / 审批控制 / Middleware 横切治理 / Agent 执行事件转换」。
> 边界文档 §2.4：**LangGraph Executor 负责固定图的节点、边与条件路由**。

因此本阶段的**分层落位裁决**是：

| 项 | 裁决 |
|---|---|
| 阶段名 | 保留 **Phase 1.0 — Agent 核心执行运行时**（对外沟通用名不变） |
| 代码落位 | **Agent Harness Layer** —— `backend/src/enterprise_agent/harness/` 与 `backend/src/enterprise_agent/integration/` |
| 不落位 | **不进入 `runtime/`** —— Session / Task / Run / Worker / Lease / Event / Checkpoint Coordinator 全部属 Phase 2 及之后 |
| 理由 | 基线 §2.4 / §3.1 / §3.2 + 边界文档 §1.2 / §2.4 已明确划界；CLAUDE.md §4 红线 1、2 要求「Engine 与 Runtime 分离」「LangGraph Executor 与 Harness 分离」。把图与 Engine 放进 `runtime/` 会直接违反红线 |

**本规格后续一律使用「Harness（智能执行层）」与「Runtime（可靠运行层）」这两个精确术语**，「核心执行运行时」仅作为阶段名出现。

### 4.2 其它易混术语

| 术语 | 本规格中的确切含义 | 不是什么 |
|---|---|---|
| 「图」 | LangGraph 的 `StateGraph` 及其编译产物 | 不是 Runtime 的「执行流程编排」 |
| 「节点」 | 图中的一个处理步骤（`async def`） | 不是 Runtime 的 Worker |
| 「一次执行」 | 一次 `ainvoke` 从入到出 | 不是一次 Task / 一个 Run（本阶段无持久化） |
| 「执行上下文」 | `ExecutionContext`（可信身份 + 请求关联信息） | 不是 Runtime 的 `RuntimeExecutionContext`（本阶段不引入，见 §13.3） |
| 「模型接入参数」 | 端点、模型名、API Key 等连接级参数 | 不是 `app.*` 配置表里的运行时配置（Phase 6） |

---

## 5. 模块职责与边界

### 5.1 本阶段新增/变更的模块清单

| 模块 | 位置 | 层次 | 职责 | 本阶段状态 |
|---|---|---|---|---|
| 执行上下文 | `shared/execution_context.py` | 跨层基础类型 | `ExecutionContext` 数据契约 | 新增 |
| Agent State | `harness/state/agent_state.py` | Harness | `EnterpriseAgentState` 类型定义与输入/输出边界 | 新增 |
| 图契约 | `harness/graph/contracts.py` | Harness | `GraphRunner` 窄接口（Engine 依赖它，不依赖 LangGraph） | 新增 |
| 图构建 | `harness/graph/builder.py` | Harness | 定义节点与边，产出未编译图 | 新增 |
| LangGraph Executor | `harness/graph/executor.py` | Harness | 编译、执行、迭代上限、结果转换 | 新增 |
| 图执行异常 | `harness/graph/errors.py` | Harness | 图执行层异常（迭代超限 → 项目统一异常） | 新增 |
| 图节点 | `harness/graph/nodes.py` | Harness | 三个节点函数（纯函数式） | 新增 |
| Agent Engine | `harness/engine/agent_engine.py` | Harness | 编排 Executor + 模型调用，产出执行结果 | 新增 |
| 内置文案常量 | `harness/prompts.py` | Harness | 内置最小 system prompt + 答复兜底文案（**唯一一份定义**，两侧共用） | 新增 |
| LLM 接口 | `integration/llm/contracts.py` | Integration | `ChatModel` 协议 + `ChatResponse` / `TokenUsage` | 新增 |
| LLM 实现 | `integration/llm/openai_compatible.py` | Integration | OpenAI-compatible `/chat/completions` 实现 | 新增 |
| LLM 错误 | `integration/llm/errors.py` | Integration | 模型侧异常 → `ErrorCategory` 映射 | 新增 |
| 身份提供方 | `application/iam/identity.py` | Application | `IdentityProvider` 协议 + `AuthenticatedIdentity` | 新增 |
| 开发态身份 | `application/iam/identity.py` | Application | 静态身份实现（仅开发/测试环境装配） | 新增 |
| Agent 服务 | `application/services/agent_service.py` | Application | 编排：取身份 → 建上下文 → 调 Engine → 转换响应 | 新增 |
| 路由 | `application/api/routers/v1/agent.py` | Application | `POST /api/v1/agent/execute`（薄） | 新增 |
| 配置项 | `infrastructure/config/settings.py` | Infrastructure | 模型接入参数、开发态身份、执行上限 | 变更 |
| 依赖注入 | `application/api/deps.py` | Application | 取 Agent 执行入口、取身份提供方 | 变更 |
| 应用装配 | `application/api/app.py` | Application | 启动期构图 + 编译 + 装配 | 变更 |

### 5.2 职责边界：Harness 做什么、不做什么

**做**：

- 图的节点与边定义、编译、执行（LangGraph Executor）。
- Agent State 的形状与节点间流转。
- 单次执行的生命周期编排（输入 → 节点 → 输出）。
- 模型调用的**发起**与**结果消费**（通过 `ChatModel` 协议）。
- 执行上限的执行（迭代次数、总超时）。

**不做**（越界即违规）：

| 不做 | 归属 | 依据 |
|---|---|---|
| HTTP 接入、请求解析、响应序列化 | Application | 基线 §2.4 |
| 登录认证、令牌校验、租户判定 | Application | 基线 §2.4；CLAUDE.md §4 红线 6 |
| 权限判定、审批判断、凭据解析 | Tool Executor（Phase 4） | CLAUDE.md §4 红线 7 |
| Session / Task / Run 状态流转 | Runtime | 基线 §2.5；CLAUDE.md §4 红线 4 |
| RabbitMQ 消费与 ACK、Worker 生命周期、Lease | Runtime | 基线 §2.5 |
| Checkpoint 引用维护与恢复协调 | Runtime Checkpoint Coordinator | CLAUDE.md §5.3 |
| 事件持久化与 `seq` 分配 | Runtime Event Manager | 基线 §11 |
| 直接 `import` 厂商 SDK 并构造客户端 | Integration 独占 | 基线 §2.6；CLAUDE.md §6.1 |
| 上下文压缩、Token 预算、消息剪枝 | Context Manager（Phase 3） | 基线 §4 |
| 意图识别与条件路由 | Phase 3 | 基线 §19 Phase 3 |

### 5.3 职责边界：Runtime（可靠运行层）本阶段做什么、不做什么

本阶段 **Runtime 层代码零改动**（`runtime/` 下不新增任何模块）。这里把边界写死，避免后续阶段误解：

| 问题 | 本阶段答案 |
|---|---|
| 图在哪跑？ | 本阶段在 **API 进程内、请求同步执行**。这是刻意的临时形态（见 §13.5 D3）。 |
| 谁记账？ | 本阶段**无记账**。没有 Task、没有 Run、没有 `seq`、没有事件。执行就是执行完即弃。 |
| 谁能调它？ | 本阶段只有 **Application 层**（通过服务层）能调。 |
| Runtime 什么时候介入？ | Phase 2：Runtime 建 Task/Run → MQ 投递 → Agent Worker 领取 → Worker **装配并调用**同一个 `AgentEngine.execute()`。**Engine 的调用签名不因这次搬迁而改变**，这是本阶段「扩展边界」的核心承诺。 |

### 5.4 职责边界：Integration 层

| 做 | 不做 |
|---|---|
| 定义供应商无关的 `ChatModel` 协议 | 定义 Agent 侧的状态或图结构 |
| 实现 OpenAI-compatible 调用（HTTP、报文、超时、错误归一化） | 在实现里出现 Agent / Session / Task 概念 |
| 把上游 HTTP 失败翻译成 `ErrorCategory` | 决定「失败后要不要重试」（策略属调用方，本阶段不做重试） |
| 持有 API Key 并保证其不出现在返回值与日志里 | 把 API Key 写进 State 或图节点入参 |

---

## 6. 核心组件与关系

### 6.1 组件关系图

```text
                    ┌───────────────────────────────────────────────┐
                    │ Application Layer                              │
                    │                                               │
   HTTP 请求 ──────▶│  routers/v1/agent.py  (薄路由)                │
                    │        │                                      │
                    │        ▼                                      │
                    │  services/agent_service.py  (编排)             │
                    │        │                                      │
                    │        ├──▶ iam/identity.py (IdentityProvider) │
                    │        │        └─ StaticDevelopmentIdentity  │
                    │        │                                      │
                    │        ▼                                      │
                    │  AgentEngine  ──(harness/engine)               │
                    └────────┼──────────────────────────▲───────────┘
                             │                          │
        ┌────────────────────┴─────────┐                │
        │                              │                │
        ▼                              │                │
  ExecutionContext                      │                │
  (shared/execution_context.py)        │                │
                                       │                │
┌──────────────────────────────────────▼────────────────▼───────────┐
│ Agent Harness Layer                                              │
│                                                               │
│  harness/engine/agent_engine.py                                │
│      │  编排一次执行                                           │
│      ├──▶ harness/graph/contracts.py   GraphRunner（窄接口）    │
│      │         ▲                                                 │
│      │         │ 实现                                             │
│      │  harness/graph/executor.py  ── import langgraph ──┐      │
│      │         └──▶ harness/graph/builder.py  (节点/边)  │      │
│      │         └──▶ harness/graph/nodes.py     (节点函数)│      │
│      │                                                  │      │
│      └──▶ ChatModel（协议, integration/llm/contracts.py） │      │
│                    ▲                                     │      │
│                    │ 实现                                 │      │
│        integration/llm/openai_compatible.py ── httpx ──────┘      │
└───────────────────────────────────────────────────────────────────┘
```

### 6.2 组件职责一句话表

| 组件 | 一句话职责 | 依赖 |
|---|---|---|
| `ExecutionContext` | 一次执行的可信身份与请求关联信息（不可变） | 无（纯数据） |
| `EnterpriseAgentState` | 图内流转的数据形状 | `langchain_core` 消息类型 |
| `GraphRunner`（协议） | 「我能跑一次图并给我结果」的窄接口 | 无 |
| `LangGraphExecutor` | `GraphRunner` 的实现：编译 + 执行 + 上限 | `langgraph` |
| `GraphBuilder` | 定义节点与边，产出可编译的图 | `langgraph`、`ChatModel` |
| 节点函数 | 图内的三步处理，各自纯函数式 | `ChatModel`（经注入） |
| `AgentEngine` | 编排一次执行：建初始 state → 调 GraphRunner → 产出结果 | `GraphRunner`、`ChatModel` |
| `ChatModel`（协议） | 「我能把消息交给模型并拿回回复」的窄接口 | 无 |
| `OpenAICompatibleChatModel` | `ChatModel` 的实现 | `httpx` |
| `IdentityProvider`（协议） | 「当前请求的可信身份是谁」的窄接口 | 无 |
| `StaticDevelopmentIdentity` | 开发态固定身份实现 | `Settings` |
| `AgentService` | 应用层编排：身份 → 上下文 → Engine → 响应 | `IdentityProvider`、`AgentEngine` |

### 6.3 为什么 `GraphRunner` 协议值得存在

`AgentEngine` 需要「跑一次图」，LangGraph Executor 需要 `langgraph`。如果 Engine 直接 import Executor，则：

- Engine 的单元测试必须真的跑 LangGraph（慢、且把图结构绑死在 Engine 测试里）；
- `langgraph` 的 import 边界扩散到 `harness/engine/`。

引入一个**只有两个方法**的协议（`compile()` / `invoke()`），Engine 只依赖协议，就能：

- 用一个 20 行的假 Runner 测 Engine 的编排逻辑（输入怎么建、结果怎么转、异常怎么传）；
- 让「图」与「编排」两条变更线互不干扰。

代价是一层薄接口 —— 属于**有具体收益的最小抽象**，不是为未来预留的投机接口。本阶段到此为止：协议只声明当前用到的成员。

---

## 7. LangGraph 集成设计

### 7.1 图形状

本阶段的图是**基线 §3.2 固定主流程的最小子集**，按阶段裁剪：

```text
基线 §3.2 完整固定图（Phase 1.0 未实现部分以 ╳ 标注）
──────────────────────────────────────────────────────────────
START ──▶ Load Trusted Context ──▶ Intent Recognition ──▶ Intent Routing
            │ 本阶段实现                                      ╳ Phase 3
            ▼
         ┌──────────┬──────────┬──────────┬──────────┐
         │  Chat    │   RAG    │ Business │  Complex │
         │ 本阶段实现│   ╳      │ Tool ╳   │  ╳      │
         └──────────┴──────────┴──────────┴──────────┘
              │
              ▼
        Response Formatting ──▶ Output Safety Check ──▶ END
              │ 本阶段实现              ╳ Phase 3
```

**本阶段的实际图（三节点，固定线性，无条件边）**：

```text
START ──▶ load_context ──▶ generate ──▶ format_answer ──▶ END
```

| 节点 | 输入 | 产出 | 说明 |
|---|---|---|---|
| `load_context` | 初始 state | `messages`（首条 system + 首条 user）、可信身份字段 | 把服务端注入的身份与用户输入装配成模型消息；**模型看不到 tenant/user 标识** |
| `generate` | state | `messages` 追加一条 assistant 消息、`final_answer` | 调用 `ChatModel`；失败则抛异常，不写错误态 |
| `format_answer` | state | `final_answer` 规整（去空白、缺省兜底） | 保证输出恒为非空字符串 |

### 7.2 节点契约

- **必须是 `async def`**（实测：同步节点在 `ainvoke()` 下抛 `TypeError`）。
  （**实测以偏差回填 #1 为准**：langgraph 1.2.25 会卸载到线程池、`ainvoke()` 正常返回，抛 `TypeError` 的旧描述不成立；本项目**仍要求**节点写成 `async def` —— 属项目纪律，由节点单测与 AST 断言守住。）
- **纯函数式**：入参只有 `state`（+ 节点构造时注入的依赖），返回值只含**自己更新**的字段。
- **运行期配置读取**：节点可读取**本次执行**的配置（`langgraph.config.get_config`）——
  本阶段用于 system prompt 的运行期覆盖（见 §13.8 D8#1 补充）。这是**唯一**
  允许的「state 之外的输入」，且**不得**据此改变节点的行为分支
  （覆盖值缺失时必须回退到构造期默认值）。
- **不得持有请求级可变状态**：不得使用模块级可变容器、不得把请求数据写进闭包变量。图实例跨请求复用，节点里的任何可变状态都会造成串数据。
- **异常原样抛出**：节点内抛出的异常不被 LangGraph 包装，直接透给调用方（实测确认）。
- **节点内部不读环境变量、不读数据库、不读 Redis**（架构守卫规则一 / 规则七）。

### 7.3 构图与编译时机

| 阶段 | 动作 | 失败处理 |
|---|---|---|
| **启动期（lifespan）** | 构造 `ChatModel` 实现 → 构图 → `compile()` → 得到编译产物 | 构图/编译失败 → **启动失败**（进程起不来），错误信息不含内部路径与凭据 |
| **请求期** | 复用已编译图 → `ainvoke(initial_state, context=..., config={"recursion_limit": N})` | 节点异常 → 按 §12 映射 |

**为什么 eager compile（启动期）而不是 lazy（首次请求）**：

1. 构图写错（节点名重复、边指向不存在的节点、状态字段拼错）属于**代码缺陷**，应当在启动时暴露，而不是让第一个用户请求吃一发 500；
2. 启动期失败时 `ProcessPhase` 走 `FAILED` 终态，就绪探针不通过，编排系统不会把流量打进来 —— 与 Phase 0.7 的进程阶段状态机天然契合；
3. 编译一次、复用多次，符合 LangGraph 编译产物的预期用法（编译产物不可变、可并发调用）。

**为什么编译产物可以跨请求复用**：

- LangGraph 的编译产物（Pregel）持有的是**图结构**，不是请求数据；每次 `ainvoke` 的输入 state 与 `context` 都是独立的；
- 实测：同一编译产物 5 路并发 `ainvoke`，各请求的 `context` 与初始 state 互不干扰；
- **前提**：节点不得持有请求级可变状态（§7.2）。这条纪律是「可复用」成立的前提，必须由代码审查与节点单测共同守住。

**编译产物不持有任何外部连接**，因此**本阶段无释放语义**。将来接入 Checkpointer（Phase 2）时，释放责任归 Runtime 侧的资源生命周期，不在本阶段。

### 7.4 执行上限

CLAUDE.md §6.3 要求 LangGraph Executor 必须设置上限。本阶段能落地的与不能落地的：

| 上限 | 本阶段 | 机制 | 不可落地的原因 |
|---|---|---|---|
| 最大迭代次数 | ✅ 落地 | `config={"recursion_limit": N}`，配置项 `EA_AGENT_MAX_ITERATIONS` | — |
| 单次模型调用超时 | ✅ 落地 | `ChatModel` 实现内部的 HTTP 超时，配置项 `EA_MODEL_TIMEOUT_SECONDS` | — |
| 总任务执行超时 | ✅ 落地 | Engine 外层 `asyncio.timeout`，配置项 `EA_AGENT_EXECUTION_TIMEOUT_SECONDS` | — |
| 最大工具调用次数 | ➖ 不适用 | — | 本阶段无工具系统（Phase 4） |
| 最大工具结果长度 | ➖ 不适用 | — | 同上 |
| 最大上下文 Token | ➖ 不适用 | — | 本阶段无 Context Manager / Token Estimator（Phase 3） |

**迭代超限的翻译**：`langgraph.errors.GraphRecursionError` → 本项目的 `ErrorCategory.VALIDATION_ERROR`（语义：请求复杂度超出本阶段允许的执行预算，调用方应**简化请求后重试**，不是「稍后再试」）。这与既有约定同构 —— `application/api/exceptions.py` 已明确「业务校验失败与请求参数校验失败同属 `VALIDATION_ERROR`，前者 400、后者 422」。**不新增错误分类**（九类封闭）。

**为什么在 Phase 1.0 仍然是 400（而不是 500）**：本图的拓扑固定线性无环，
**请求复杂度本身不可能触发迭代超限** —— 超限只可能来自两处：
① 迭代上限配得过小（**已由启动期校验拦在进程之外**，
见 §13.8 D8 补充与 `harness/graph/builder.py::MIN_RECURSION_LIMIT`）；
② 调用方在 ``config`` 里**显式覆盖** ``recursion_limit`` 为更小的值
（执行器允许覆盖，见 §7.5）。②是**调用方的选择** —— 调用方自己把预算
压到跑不完这张图，报 400（业务校验失败）并提示「简化请求」仍是恰当的分类。

**换言之**：Phase 1.0 的「部署配置错误」已被移到**启动期**（不再以
每个请求 400 的形式出现），运行时剩下的 400 只对应**调用方自选的预算**。

### 7.5 状态隔离

三重隔离，共同保证「不同请求之间状态严格隔离」：

| 隔离面 | 手段 | 验证方式 |
|---|---|---|
| 图实例 | 编译产物只含结构，不含请求数据；节点无请求级可变状态 | 5 路并发 `ainvoke` 的契约测试 |
| 请求数据 | 每次 `ainvoke` 传入**全新构造**的初始 state（浅拷贝不可用，必须新建容器） | 契约测试断言两次调用的 state 互不影响 |
| 会话记忆 | **本阶段不接 Checkpointer** → 图不保留任何跨调用状态 | 契约测试：第二次调用看不到第一次的 `messages` |

**「不接 Checkpointer」是本阶段的一个明确取舍**，理由：Checkpointer 持久化属 Phase 2，且其引用维护归 Runtime 的 Checkpoint Coordinator（CLAUDE.md §5.3）。本阶段若私自接 Checkpointer，会在没有引用表维护、没有 Session 归属的情况下产生**无法回收、无法追溯**的状态 —— 比不接更糟。

---

## 8. Agent State 设计

### 8.1 字段清单

```python
class EnterpriseAgentState(TypedDict):
    # —— 可信上下文（服务端注入；只读；模型不可见）——
    tenant_id: str
    user_id: str
    roles: list[str]

    # —— 输入 ——
    query: str

    # —— 内部流转 ——
    messages: Annotated[list[BaseMessage], add_messages]

    # —— 输出 ——
    final_answer: str
```

### 8.2 字段理由与「故意不放」的字段

| 字段 | 为什么在 | 谁能写 |
|---|---|---|
| `tenant_id` / `user_id` / `roles` | 基线 §3.3 要求可信身份在 State 内且「LLM 不能修改可信身份字段」；未来工具权限校验需要它们 | 只有 `load_context` 节点写一次，之后只读 |
| `query` | 本阶段唯一的用户输入 | 只有 `load_context` 节点写 |
| `messages` | 模型对话历史；用 LangGraph 的 `add_messages` reducer，节点只管追加 | 三个节点都可追加 |
| `final_answer` | 唯一对外输出 | `generate` 写、`format_answer` 规整 |

**故意不放的字段**（基线 §3.3 的完整 State 里存在，但本阶段**没有对应能力**，提前放就是空壳）：

| 未放字段 | 何时放 |
|---|---|
| `session_id` / `task_id` / `run_id` / `thread_id` | Phase 2 —— 需要 Session/Task/Run 持久化与 Checkpointer 才有意义（§13.3 D3） |
| `conversation_summary` | Phase 3 —— 上下文压缩 |
| `intent` / `intent_confidence` | Phase 3 —— 意图识别与条件路由 |
| `retrieved_documents` / `retrieval_metadata` | Phase 5 —— RAG |
| `tool_calls` / `tool_results` | Phase 4 —— 工具系统 |
| `approval_status` / `approval_request_id` | Phase 4 —— 审批 |
| `iteration_count` | **不打算放** —— 本阶段图是固定线性三节点，无循环；迭代计数由 LangGraph 的 `recursion_limit` 在框架层管，State 里再存一份是冗余 |
| `error` | **不打算放** —— 执行失败用**异常**表达，不写进 State。一个「失败态」留在 State 里，会让「图执行成功但结果里有 error」成为可能，调用方必须到处检查 —— 那是错误处理该干的事，不是状态该干的事 |

### 8.3 类型约束

| 约束 | 规定 | 理由 |
|---|---|---|
| State 载体 | `TypedDict`（非 Pydantic 模型） | LangGraph 的原生 State 契约；且 State 是**图内流转数据**，不是外部 API 契约 |
| 消息类型 | `langchain_core.messages.BaseMessage` | LangChain 是基线已定的 LLM 集成技术栈；`add_messages` reducer 原生支持；将来工具调用的 `tool_calls` 字段直接可用 |
| 消息累积 | `Annotated[list[BaseMessage], add_messages]` | 节点只管追加，避免手工维护列表导致重复/丢失 |
| 身份字段类型 | `str` / `list[str]` | **不传 ORM 对象、不传数据库 Session、不传完整用户实体**（CLAUDE.md §5.9）；ID 用字符串表示，避免跨层泄漏 ORM 类型 |
| 必填性 | 全部字段必填（`TypedDict` 默认全 required） | 编译期即暴露「少传了字段」 |
| 可变性 | State 本身是 dict（LangGraph 要求），但**节点不得原地修改**传入的 state | 原地修改会绕过 reducer 语义，破坏可复现性 |

### 8.4 输入 / 内部 / 输出的边界

| 边界 | 契约 |
|---|---|
| **输入**（进入图的初始 state） | `{tenant_id, user_id, roles, query, messages: []}` —— 由 Engine 依据 `ExecutionContext` + 用户输入**新建**（不是复用调用方的对象） |
| **内部** | `messages` —— 只经 reducer 追加，节点之间流转 |
| **输出**（图返回的 state） | `final_answer`（对外）+ `messages`（供调用方观测完整交互） |

**State 不跨请求保留**（无 Checkpointer，见 §7.5）——「输出」是一次性的，调用方拿到即用。

---

## 9. 执行上下文设计

### 9.1 `ExecutionContext` 契约

```python
@dataclass(frozen=True)
class ExecutionContext:
    tenant_id: str
    user_id: str
    roles: tuple[str, ...]
    permissions: tuple[str, ...]
    request_id: str
    conversation_metadata: Mapping[str, Any]      # 默认空
    session_id: str | None                        # 本阶段恒为 None（见下）
    task_id: str | None                           # 本阶段恒为 None（见下）
    run_id: str | None                            # 本阶段恒为 None（见下）
```

| 字段 | 来源 | 本阶段是否填充 | 说明 |
|---|---|---|---|
| `tenant_id` / `user_id` | `IdentityProvider`（服务端注入） | ✅ | **绝不由客户端提供** |
| `roles` / `permissions` | `IdentityProvider` | ✅（开发态下为空集合） | 权限**判定**不在本阶段；这里只承载事实 |
| `request_id` | `RequestContext`（Phase 0.5E-01） | ✅ | 贯穿日志、错误信封、图节点上下文 |
| `conversation_metadata` | 服务层从请求体透传 | ✅（默认为空） | 承载调用方自带的轻量上下文；本阶段不消费语义，只透传 |
| `session_id` / `task_id` / `run_id` | — | ❌ 恒为 `None` | 见 §9.2 |

### 9.2 为什么保留三个恒为 `None` 的字段

CLAUDE.md §5.9 已确认 `ExecutionContext` 的第一阶段字段集包含 `session_id` / `task_id` / `run_id`。**直接删掉会与已确认决策冲突**；但本阶段没有 Session / Task / Run 的持久化（明确不在范围），这三个标识符**没有生产者**。

裁决：

- **保留字段，类型为 `Optional`，本阶段恒为 `None`**；
- 在契约文档与代码注释中写明「本阶段无持久化来源，恒为 None」；
- Session / Task / Run 落地后（Phase 2），这些字段由 Runtime 侧填充，**调用方签名不变**。

这既保住了已确认的字段集，又不让任何代码误以为「已经有 Session 了」。

### 9.3 为什么放在 `shared/`

`ExecutionContext` 是**被 Application 写、被 Harness 读、将被 Runtime 写**的跨层数据契约 —— 与既有的 `shared/request_context.py`（被接入层写、被基础设施层读）是同一类件：纯数据、无行为、不依赖任何具体层。

它**不是 Protocol**，因此不违反 CLAUDE.md §5.9「`shared/` 不作为所有 Protocol 的默认存放位置」。

### 9.4 请求上下文如何进入图节点

**不塞进 State**（State 里的字段会随 Checkpointer 落库，身份信息不该被无谓地持久化），而是走 LangGraph 的**运行时上下文通道**：

```text
Engine.execute(execution_context, query)
   └─▶ executor.invoke(initial_state, context=execution_context)
          └─▶ 节点内：get_runtime().context  →  ExecutionContext
```

实测要点（§2.3 已验证）：`context` 是 `ainvoke()` 的**独立关键字参数**，放在 `config` 里**不生效**；节点内须用 `langgraph.runtime.get_runtime().context` 读取。

**节点里能拿到什么**：`request_id`（用于日志）、`conversation_metadata`（供节点按需消费）。
**节点里拿不到什么**：`tenant_id` / `user_id` / `roles` 也在上下文里，但**模型消息里不含它们** —— 除非未来明确需要，模型不应看到身份标识（§3.4 用户故事 40）。

### 9.5 不在 Runtime / Harness 内重复实现认证与权限

| 职责 | 归属 | 本阶段实现 |
|---|---|---|
| 「当前请求是谁」 | Application 层 `IdentityProvider` | ✅ 静态开发态实现 |
| 「这个人能不能做 X」 | 未来的 Tool Executor 权限校验 | ❌ 不实现（本阶段无工具） |
| 租户配额、并发限制、速率限制 | Runtime | ❌ 不实现（且**不得**放进 `ExecutionContext` —— CLAUDE.md §5.9 明确禁止） |

Harness 侧对身份的态度是：**消费，不判定**。节点拿到 `tenant_id` 只是一个事实，不是授权结论。

---

## 10. 基础执行能力

### 10.1 `AgentEngine` 接口

```python
class AgentEngine:
    def __init__(
        self,
        *,
        graph_runner: GraphRunner,
        chat_model: ChatModel,
        prompt: str = DEFAULT_SYSTEM_PROMPT,
        limits: ExecutionLimits,
    ) -> None: ...

    async def execute(
        self,
        execution_context: ExecutionContext,
        query: str,
    ) -> AgentExecutionResult: ...
```

**为什么没有 `initialize` / `resume` / `cancel`**（基线 §3.1 的建议接口有这四个）：

| 方法 | 本阶段 | 理由 |
|---|---|---|
| `execute` | ✅ | 核心路径 |
| `initialize` | ❌ | 基线里它绑定「本次执行的配置快照 + 运行时标识」。本阶段无配置快照（Phase 6）、无运行时标识（Phase 2）。**装配期构造即等价**，不需要一个空的初始化步骤 |
| `resume` | ❌ | 恢复依赖 Checkpointer + Interrupt（Phase 2 / 审批 Phase 4），本阶段无恢复点 |
| `cancel` | ❌ | 取消依赖 Task 状态与 `CANCEL_REQUESTED` 语义（Runtime，Phase 2）；本阶段无 Task 可取消 |

**这是对基线 §3.1 的阶段性裁剪，不是推翻**。§3.1 的代码块标注为「建议接口」，且基线 §19 把「Runtime 与异步执行」整体放在 Phase 2。裁剪清单与补齐时机写进 §13.3。

**扩展边界承诺**：`execute()` 的签名 `(execution_context, query) -> AgentExecutionResult` 在 Phase 2 保持不变 —— Worker 只是换调用方、换调用位置。

### 10.2 `AgentExecutionResult`

```python
@dataclass(frozen=True)
class AgentExecutionResult:
    answer: str                  # 最终答复（保证非空字符串）
    model: str                   # 实际使用的模型标识
    usage: TokenUsage | None     # token 用量（上游未返回时为 None）
    finish_reason: str | None    # 上游返回的停止原因（若有）
```

**不放进结果的东西**：原始上游报文、异常堆栈、API Key、内部诊断细节 —— 诊断信息走日志（CLAUDE.md §4 红线 14）。

### 10.3 `ChatModel` 协议（Integration 层）

```python
class ChatModel(Protocol):
    async def generate(
        self,
        *,
        messages: Sequence[BaseMessage],
        model: str,
        timeout_seconds: float,
    ) -> ChatResponse: ...
```

| 决策 | 理由 |
|---|---|
| 协议由 **Integration 层定义** | 基线 §2.6：LLM Adapter 在 Integration 层；Harness 依赖 Integration 的**接口**（依赖方向自上而下） |
| 用 `BaseMessage` 而非自定义消息类型 | 与 State 的 `messages` 同源；避免一层无谓转换 |
| `model` 是**调用参数**而非构造参数 | 装配期定默认模型，调用期可覆盖 —— 为将来「模型路由」留形状，但本阶段不做路由 |
| `timeout_seconds` 是调用参数 | 上限由 Engine 统一管理，调用方不必各自设置 |
| **不做重试** | 重试策略涉及幂等与费用，属 Model Manager 范畴（Phase 3）。本阶段失败即失败，错误分类清晰 |

### 10.4 OpenAI-compatible 实现

| 项 | 规定 |
|---|---|
| 端点 | `{base_url}/chat/completions`（OpenAI-compatible），`base_url` 配置化 |
| 客户端 | `httpx.AsyncClient`（`httpx>=0.29`，从 test 组提升为生产依赖 —— 见 §13.2 D2） |
| 认证 | `Authorization: Bearer {api_key}`，Key 来自 `Settings` 的机密字段，**绝不进入返回值 / 日志 / State** |
| 超时 | 单次请求 HTTP 超时 = `timeout_seconds` |
| 错误归一化 | 见 §12.2 |
| 输出 | `ChatResponse(content, model, usage, finish_reason)` |

### 10.5 执行流程（一次 `execute` 的完整时序）

```text
1. 校验 query 非空（空白串 → ValidationError，400）
2. 构造初始 state（新建容器；不含调用方对象引用）
3. asyncio.timeout(total_timeout):
       graph_runner.invoke(state, context=execution_context,
                           config={"recursion_limit": max_iterations})
4. 从返回 state 取 final_answer（缺失/空 → 兜底为固定文案）
5. 组装 AgentExecutionResult 返回
```

**第 4 步的兜底**：图正常结束但 `final_answer` 为空是**不应该发生**的（`format_answer` 节点保证非空）。若真发生，返回一个固定的兜底文案而不是空串或抛错 —— 空答复会让下游（前端、SDK）无法区分「模型没话说」和「执行有 bug」。

---

## 11. HTTP 接入契约

### 11.1 端点

```
POST /api/v1/agent/execute
```

挂载于 `EA_API_PREFIX`（默认 `/api/v1`）之下，与既有版本信息路由同前缀。

### 11.2 请求

```json
{
  "query": "公司的年假政策是什么？",
  "metadata": {"source": "cli-smoke-test"}
}
```

| 字段 | 必填 | 约束 |
|---|---|---|
| `query` | 是 | 非空字符串；去空白后长度 ≥ 1；总长度上限（配置项 `EA_AGENT_MAX_QUERY_LENGTH`，默认 4000） |
| `metadata` | 否 | 字符串键值对字典；键长与条目数有上限；**不参与权限判定** |

**请求体里没有任何身份字段** —— 身份来自服务端。这是「可信身份由服务端注入」在协议层的体现：**客户端连表达身份的字段都没有**，从根上杜绝伪造。

### 11.3 响应

成功（200）：

```json
{
  "request_id": "0199...",
  "answer": "……",
  "model": "gpt-4o-mini",
  "usage": {"input_tokens": 42, "output_tokens": 128, "total_tokens": 170}
}
```

| 字段 | 说明 |
|---|---|
| `request_id` | 与服务端日志、错误信封中的 `request_id` 同一个值 |
| `answer` | `final_answer`，保证非空字符串 |
| `model` | 实际使用的模型标识 |
| `usage` | 上游未返回 token 统计时**省略该字段**（不返回 `null` 占位） |

失败：走既有统一错误信封（`{"error": {code, category, message, request_id, details?}}`），状态码映射沿用 `application/api/exceptions.py` 既有表格：

| 情形 | 状态码 | code | category |
|---|---|---|---|
| `query` 缺失 / 类型错 / 超长 | 422 | `VALIDATION_ERROR` | `VALIDATION_ERROR` |
| `query` 为空白串 | 400 | `VALIDATION_ERROR` | `VALIDATION_ERROR` |
| 身份提供方未装配（生产环境常态） | 503 | `DEPENDENCY_UNAVAILABLE` | `UPSTREAM_ERROR` |
| 模型上游返回失败 | 502 | `MODEL_UPSTREAM_ERROR` | `UPSTREAM_ERROR` |
| 模型调用超时 | 504 | `MODEL_TIMEOUT` | `TIMEOUT` |
| 模型被限流 | 429 | `MODEL_RATE_LIMITED` | `RATE_LIMITED` |
| 图迭代超限 | 400 | `AGENT_MAX_ITERATIONS_EXCEEDED` | `VALIDATION_ERROR` |
| 总执行超时 | 504 | `AGENT_EXECUTION_TIMEOUT` | `TIMEOUT` |
| 其它未预期异常 | 500 | `INTERNAL_ERROR` | `INTERNAL_ERROR` |

**错误信息不含**：内部路径、堆栈、API Key、上游原始报文。`details` 仅在非生产环境携带内部诊断（既有 `_details_allowed` 机制）。

**情形的优先级 —— 依赖不可用优先于入参校验**：上表按**情形**列举，
但**情形会同时发生**。FastAPI **先解析依赖、再校验请求体** ——
身份提供方未装配时（生产环境常态），依赖注入先抛 503，请求体的 422
与空白串的 400 **根本走不到**。

这是有意为之：服务在「身份提供方未装配」时**整体不可用**，此时报 503
（服务不可用）比报 422（你的参数错了）更贴近真实 —— 调用方改参数并不能
让服务变得可用。

### 11.4 服务层职责

`application/services/agent_service.py` 承担编排，路由只做「校验 → 调服务 → 转响应」：

```text
路由：
  1. 请求体校验（pydantic）
  2. 取 request_id（既有依赖）
  3. 取身份提供方（既有依赖）
  4. 取 AgentEngine（既有依赖）
  5. 调 agent_service.execute(...)  →  返回响应 dict
```

```text
服务层：
  1. 向身份提供方取可信身份
  2. 组装 ExecutionContext（tenant/user/roles/permissions/request_id/metadata）
  3. 调 AgentEngine.execute(...)
  4. 把 AgentExecutionResult 转成响应 dict
```

**路由里不出现任何 Agent 业务逻辑**（CLAUDE.md §6.1）。

---

## 12. 异常处理与资源管理

### 12.1 异常分类与落点

| 异常 | 定义位置 | 层次归属 | 说明 |
|---|---|---|---|
| `EnterpriseAgentError` | `shared/exceptions` | 跨层基类 | 既有；本阶段不修改其语义 |
| `LLMError` | `integration/llm/errors.py` | Integration | 模型调用失败的统一出口 |
| `IdentityUnavailableError` | `application/iam/identity.py` | Application | 身份提供方未装配/未返回身份 |

**模型侧错误 → 分类映射**（`integration/llm/errors.py` 实现）：

| 上游现象 | HTTP 层结果 | category | 判定依据 |
|---|---|---|---|
| 连接失败 / DNS 失败 / 5xx | 502 | `UPSTREAM_ERROR` | 传输层异常 |
| HTTP 429 | 429 | `RATE_LIMITED` | 状态码 |
| HTTP 401 / 403 | 502 | `UPSTREAM_ERROR` | **凭据失效是部署问题，不是调用方问题** → 归上游失败，不回显上游报文 |
| HTTP 4xx（其它） | 502 | `UPSTREAM_ERROR` | 同上 |
| 响应体不是合法 JSON / 缺必要字段 | 502 | `UPSTREAM_ERROR` | 上游返回了不可用结果 |
| 连接 / 读取超时 | 504 | `TIMEOUT` | 超时异常 |

**关键取舍**：**不向调用方回显上游错误原文**。上游报文可能包含提示词片段、账号信息、内部路由细节。`details`（非生产）里也只放**归一化后的原因**与 HTTP 状态码，不放原文。这与 Phase 0.7「异常原文既不进响应也不进日志」的既有纪律一致。

### 12.2 异常在层间的传播与翻译

```text
节点内抛异常
   └─▶ LangGraph 原样透出（实测）
        └─▶ Engine 不吞、不包装（除迭代超限外），原样上抛
             └─▶ 服务层不捕获业务异常
                  └─▶ 接入层统一错误边界捕获 → 错误信封
```

**只在两个点做翻译**：

1. **迭代超限**（`GraphRecursionError`）→ `VALIDATION_ERROR` / `AGENT_MAX_ITERATIONS_EXCEEDED`（§7.4）。
2. **总执行超时**（`asyncio.TimeoutError`）→ `TIMEOUT` / `AGENT_EXECUTION_TIMEOUT`。

其余异常（含模型侧 `LLMError`）**原样上抛** —— 它们已经是 `EnterpriseAgentError` 家族，接入层的既有异常处理器会自动产出同形信封。**本阶段不新增任何 HTTP 层异常类型。**

### 12.3 资源管理

| 资源 | 本阶段是否持有 | 生命周期 |
|---|---|---|
| 编译后的图 | 是（进程级单例） | 启动期建立；无外部连接，**无释放语义** |
| `httpx.AsyncClient`（模型调用） | 是 | 见下 |
| PostgreSQL / Redis 资源 | 否（本阶段不用） | 既有生命周期机制不变 |

**`httpx.AsyncClient` 的处置**：`AsyncClient` 持有连接池，必须关闭，否则连接泄漏。本阶段规定：

- 客户端由 `OpenAICompatibleChatModel` 持有（**惰性创建**：第一次调用时才建，不在启动期建连 —— 与 Phase 0.5B/0.5D 的惰性连接纪律一致）；
- 装配期把该实例登记为**受管资源**，在 lifespan 关闭期释放（`aclose()`）；
- 释放顺序遵循 Phase 0.6 的「先停接新请求 → 再释放连接」。

> **实现提示**：本阶段 `ChatModel` 协议里没有 `aclose()`（协议只声明当前用到的成员，§6.3）。释放能力通过装配层持有的具体类型实现（组合层知道具体实现），不污染协议。

### 12.4 日志纪律

| 记什么 | 不记什么 |
|---|---|
| `request_id`、节点名、模型名、耗时、token 用量、结果状态 | API Key、完整提示词、完整模型回复、内部路径、异常原文 |

- 日志中**不出现**完整 prompt 与完整回答（可能含敏感业务内容）；
- 异常按既有 `RequestIdFilter` 与「已记录」标记纪律处理，不重复记录；
- 启动期配置摘要沿用 Phase 0.5F 的脱敏视图 —— 新增的 API Key 字段必须以 `SecretStr` 承载才会被自动脱敏。

---

## 13. 实施决策清单

> 逐条列出本阶段的关键决策与理由。**与既有 ADR / CLAUDE.md 冲突之处一律显式提出，不静默覆盖。**

### 13.1 D1 — 阶段落位在 Harness 层，不在 Runtime 层

- **决策**：本阶段全部新增生产代码落在 `harness/`、`integration/`、`application/`、`shared/`；**`runtime/` 目录零改动**。
- **理由**：基线 §2.4/§3.1/§3.2 与边界文档 §1.2/§2.4 已明确「LangGraph Executor / Agent Engine / Agent State」属 Agent Harness Layer；CLAUDE.md §4 红线 1、2 要求 Engine 与 Runtime 分离、LangGraph Executor 与 Harness 分离。
- **显式提出**：阶段名「Agent Runtime Core」与基线术语「Agent Runtime Layer」字面接近但**所指不同**。§4.1 已一次性澄清，后续沟通统一使用「Harness（智能执行层）」/「Runtime（可靠运行层）」。

### 13.2 D2 — 依赖引入与 SDK 归属登记

| 依赖 | 处置 | 理由 |
|---|---|---|
| `langgraph`（+ `langchain-core`） | **新增为生产依赖** | 基线已定技术栈；基线 §19 Phase 1 明确包含 LangGraph |
| `httpx` | **从 test 组提升为生产依赖**（版本约束不变） | Integration 层 LLM 实现要用它发 HTTP 请求；`httpx2` 是 `langsmith` 的依赖、与 `httpx` 不同包名，不引入第二个 HTTP 客户端家族 |
| `openai` / `langchain-openai` | **不引入** | 只需 OpenAI-compatible 的一种报文形态；`openai` SDK 体积大且会把厂商类型渗进 Integration 层接口 |
| `httpx2` | **不直接使用** | 随 `langsmith` 传递引入；我们不 import 它，因此不需登记 |

**SDK 归属表登记**（`tests/unit/test_architecture_imports.py` 规则五的数据源）：

| SDK | 归属 | 说明 |
|---|---|---|
| `langgraph` | 通用库（任意位置，必须登记） | 其类型（`StateGraph`、`add_messages` reducer）天然跨 `harness/state`、`harness/graph` 使用 |
| `langchain_core` | 通用库 | 同上 |
| `httpx` | 通用库 | 与既有 `fastapi` / `pydantic` / `sqlalchemy` 同类处理 |

> **与既有纪律的一致性检查**：规则五的「唯一合法归属」是为**底层存储驱动**设计的强约束（Redis SDK 只能落在 `infrastructure/redis/`，防止绕过脱敏连接池）。图框架与 HTTP 客户端不具备该风险 —— 强行限定唯一路径只会逼出无谓的转换层。故登记为通用库，与 `fastapi` / `sqlalchemy` 的既有处理一致。

### 13.3 D3 — 上下文对象的阶段性裁剪

| 对象 | CLAUDE.md §5.9 | 本阶段 | 补齐时机 |
|---|---|---|---|
| `ExecutionContext` | 第一阶段字段集 | ✅ 定义于 `shared/execution_context.py`；`session_id` / `task_id` / `run_id` 本阶段恒为 `None`（无持久化来源） | Phase 2 填充三个 ID |
| `ConfigSnapshot` | 第一阶段字段集 | ❌ **不定义** | Phase 6 配置中心落地（模型 / Prompt / Tool 配置进 `app.*` 表） |
| `RuntimeExecutionContext` | 第一阶段字段集 | ❌ **不定义** | Phase 2 Runtime 落地（Task/Run/attempt/fencing_token） |

**为什么不先定义后填充**：`ConfigSnapshot` 在本阶段没有任何生产者（`app.config_snapshot` 无发布流程），`RuntimeExecutionContext` 的四个字段本阶段全部无来源。定义两个恒为空壳的对象，等于把「空壳」写进契约 —— 后续实现者会误以为它们已就绪。**空壳比缺失更危险。**

**为什么不违反 §5.9**：§5.9 描述的是「第一阶段」（整个 Phase 1，含 Session / Task / 前端）的最终字段集；本阶段是 Phase 1 的**第一个可交付切片**，上述裁剪是子集关系，Phase 2 / Phase 6 补齐后即与 §5.9 完全一致。§9.2 已说明 `ExecutionContext` 的三个可选 ID 如何保留而不造假。

### 13.4 D4 — 建议新增 ADR-0026

本阶段有三项决策值得独立留痕，建议新增 **ADR-0026《Agent 核心执行运行时（Phase 1.0）落位与阶段性裁剪》**，记录：

1. 阶段名「Agent Runtime Core」与基线「Agent Runtime Layer」的术语区分与代码落位（§4.1 / §13.1）；
2. 上下文对象的阶段性裁剪与补齐时机（§13.3）；
3. 新依赖引入与 SDK 归属登记口径（§13.2）；
4. 「API 进程内同步执行」这一临时形态及其向 Phase 2 Worker 的迁移承诺（§13.5）。

**建议在 Phase 1.0 的第一个工单里完成 ADR-0026**（沿用 Phase 0.7-01 T01 的做法：决策先留痕，再实施）。

### 13.5 D5 — 「API 进程内同步执行」是刻意的临时形态

| 项 | 内容 |
|---|---|
| 决策 | 本阶段 Agent 执行发生在 **API 进程内、请求同步完成**。没有 MQ、没有 Worker、没有 Task 记录。 |
| 理由 | 本阶段范围明确排除 Task 异步系统与 RabbitMQ（§15）。要在没有这些的前提下跑通一次执行，只有同步这一条路。 |
| 迁移承诺 | Phase 2 落地后，调用方从「API 服务层」换成「Agent Worker」，**`AgentEngine.execute()` 的签名、返回类型、异常语义全部不变**。构图与编译的位置也从 API 进程迁到 Worker 进程（Worker 内部装配 Harness，CLAUDE.md §5.9）。 |
| 副作用（已知且接受） | 一次模型调用会占用一个 API 请求连接与工作线程；模型慢 → API 慢。这是本阶段的**已知代价**，Phase 2 用异步任务体系消除。 |
| 不做的事 | **不为了「像生产」而提前引入 MQ 或 Task 表** —— 那会引入无法回滚的半成品状态机 |

### 13.6 D6 — 开发态身份提供方

| 项 | 内容 |
|---|---|
| 决策 | 引入 `IdentityProvider` 协议（Application 层）与 `StaticDevelopmentIdentity` 实现（从 `Settings` 读固定的 tenant / user / roles）。 |
| 理由 | 基线 §5.1 已确认「定义统一的 `IdentityProvider` / `AuthProvider` 接口」；本阶段需要**一个**可用的身份来源来跑通端点，而建设完整 IAM 登录（§15 排除）超出范围。协议先行，将来换实现不改调用方。 |
| 安全护栏 | `Settings` 的**模型级规则**（既有 `MODEL_LEVEL_RULES` 机制）新增一条：**production 环境禁止配置开发态身份** —— 与既有 production 护栏（必须配 `EA_DATABASE_URL`、禁止 `CORS_ORIGINS=*` 与 credentials 同现、禁止显式开 OpenAPI）同构。 |
| 生产环境表现 | 生产未装配身份提供方 → 端点返回 **503 `DEPENDENCY_UNAVAILABLE`**，理由文本明确「身份提供方未装配」。**不返回 500**（那是代码缺陷，与「部署形态」不同）。 |
| 显式声明 | 本阶段**没有生产可用的身份路径**。正式 IAM 登录与令牌校验属 Phase 1 后续切片，端点契约不变、只换身份提供方实现。 |

### 13.7 D7 — 配置项清单

新增进程级配置（全部 `EA_` 前缀，全部走既有 `Settings` 校验 / 脱敏 / 模板双向对齐机制）：

| 配置项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `EA_MODEL_BASE_URL` | `str` | 空（未配置 → 模型不可用） | OpenAI-compatible 端点前缀 |
| `EA_MODEL_NAME` | `str` | 空 | 默认模型标识 |
| `EA_MODEL_API_KEY` | `SecretStr \| None` | 未配置（`None`） | **机密**；已配置时脱敏为 `***` |
| `EA_MODEL_TIMEOUT_SECONDS` | `float` | 30.0 | 单次模型调用超时 |
| `EA_AGENT_MAX_ITERATIONS` | `int` | 10 | LangGraph `recursion_limit` |
| `EA_AGENT_EXECUTION_TIMEOUT_SECONDS` | `float` | 120.0 | 总执行超时 |
| `EA_AGENT_MAX_QUERY_LENGTH` | `int` | 4000 | `query` 长度上限 |
| `EA_DEV_IDENTITY_TENANT_ID` | `str` | 空 | 开发态租户；**production 禁止配置** |
| `EA_DEV_IDENTITY_USER_ID` | `str` | 空 | 开发态用户；**production 禁止配置** |
| `EA_DEV_IDENTITY_ROLES` | `list[str]` | 空 | 开发态角色（逗号分隔） |

**同时更新 `.env.example`**（既有 `tests/unit/test_config_consistency.py` 做模板 ↔ 模型双向对齐校验，漏改即测试失败）。

**关于「模型接入参数为什么走进程级配置而不是 `app.model_config` 表」**：`app.*` 表是**运行时配置**（模型选择、Prompt、Tool 定义）的 PostgreSQL 事实来源（CLAUDE.md §5.4），其发布与管理流程属 **Phase 6 配置中心**。本阶段的连接级参数（端点、API Key）性质上更接近「部署形态」（与 `EA_DATABASE_URL` 同类），且 Phase 1 完全没有配置发布流程可用。

> **这是一处需要显式提出的阶段性偏离**：`app.model_config` / `app.prompt_template` 的**表已存在**（ORM 已映射），但**无发布流程、无管理界面**。本阶段用进程级配置承载模型接入参数，属**临时形态**，Phase 6 落地时迁回 `app.*` 表。
> **API Key 的处置同样是临时的**：CLAUDE.md §4 红线 11 要求「配置中只保存安全引用，由 Credential Resolver 解析」。本阶段没有 Credential Resolver（属工具系统，Phase 4），故 API Key 只能作为 `SecretStr` 进程环境变量承载 —— 它**不会**出现在日志、错误、State、模型请求体之外的任何地方。**Phase 4 落地 Credential Resolver 后，模型凭据也应改走凭据引用。**

> **`EA_MODEL_API_KEY` 的类型是 `SecretStr | None`（未配置为 `None`），不是裸 `SecretStr`** —— 与既有的 `EA_DATABASE_URL` / `EA_REDIS_URL` **同构**（连接串类机密项一律「未配置 = `None`」）。差别只在**脱敏视图**：已配置时显示 `***`，未配置时显示 `None`（**不显示 `***`** —— 未配置不是机密值，掩码它反而会掩盖「Key 到底配没配」这个运维需要知道的事实）。

### 13.8 D8 — 关键实现约束速查（实施时必须遵守）

| # | 约束 | 依据 |
|---|---|---|
| 1 | 节点函数**必须** `async def` | 实测：同步节点在 `ainvoke()` 下抛 `TypeError`（**实测以偏差回填 #1 为准**：langgraph 1.2.25 会卸载到线程池、`ainvoke()` 正常返回；本项目仍要求节点写成 `async def`，属项目纪律，由节点单测与 AST 断言守住） |
| 2 | `context` 必须作为 `ainvoke()` 的**关键字参数**传入 | 实测：放在 `config` 里不生效 |
| 3 | 节点内读上下文用 `get_runtime().context` | 实测确认 |
| 4 | 节点**不得**持有请求级可变状态 | 图实例跨请求复用 |
| 5 | 初始 state **每次新建**（不浅拷贝调用方对象） | 状态隔离 |
| 6 | 节点异常**原样抛出**，不在节点里 try/except 吞掉 | 实测：不包装 |
| 7 | `ChatModel` / `GraphRunner` / `IdentityProvider` 协议**只声明当前用到的成员** | 不过度抽象 |
| 8 | 生产代码标识符**一律英文**（含模块级常量） | 架构守卫规则九 |
| 9 | 生产代码**不得直读环境变量** | 架构守卫规则七 |
| 10 | 新增依赖**先登记** SDK 归属表 | 架构守卫规则五 |
| 11 | **system prompt 走运行期通道** —— Engine 每次执行经 `configurable` 下发；节点用 `get_config()` 读取，**缺失时回退到构图期默认值** | 审计问题 #1（`prompt` 曾是死参数） |
| 12 | **迭代上限不得小于「节点数 + 1」**（本图 = 4）—— 由**装配层在启动期校验**，不足则**启动失败** | 审计问题 #3（配得过小会让每个请求都超限，且被误报为「调用方请简化请求」） |

---

## 14. 测试策略与验收标准

### 14.1 测试分层与接缝

| 层 | 接缝（seam） | 覆盖内容 |
|---|---|---|
| `unit` | `AgentEngine` + 假 `GraphRunner` + 假 `ChatModel` | 编排逻辑：初始 state 构造、结果转换、异常透传、兜底文案、超限翻译、总超时 |
| `unit` | 图构建产物 | 节点集合、边集合、条件边缺席（本期无条件边）、编译成功 |
| `unit` | 节点函数（逐个） | 纯函数式行为：消息装配、assistant 消息追加、answer 规整 |
| `unit` | `ExecutionContext` | 不可变性、默认值、metadata 透传 |
| `unit` | `OpenAICompatibleChatModel`（用 `httpx.MockTransport`） | 请求报文、认证头、超时、各类上游错误的分类映射、Key 不出现在异常文本 |
| `unit` | `StaticDevelopmentIdentity` | 读取配置、未配置时的行为 |
| `contract` | 编译后图（`InMemorySaver` 不需要 —— 本阶段不接 Checkpointer） | 一次完整执行产出非空 `final_answer`；`messages` 内容正确 |
| `contract` | 同一编译产物并发调用 | 5 路并发下各请求的 `context` 与 state 互不干扰（§7.5） |
| `integration`（`tests/integration/api`） | **进程内 ASGI**（既有 `tests/_support/asgi.py`） | 端点 200 / 400 / 422 / 503 / 502 / 504；错误信封形状；`request_id` 串联；既有探针路由不受影响 |
| `security` | 端点 | 请求体携带任何身份字段都不生效（**连字段都不存在**，pydantic 多余字段忽略或拒绝 —— 断言行为确定）；响应与日志不含 API Key |
| `unit`（架构守卫） | `test_architecture_imports.py` | 新依赖已登记；无层级违规；无中文标识符；无直读环境变量 |

**接缝选择说明**：最高层接缝是**进程内 ASGI 调用端点**（一个接缝覆盖路由 → 服务层 → Engine → 图 → 模型替身的整条链路）。其余用例按「哪一层出错就在哪一层测」下钻，不另造横向接缝。

**测试替身纪律**（`enterprise-backend-testing` §7）：

- **假 `ChatModel` 与假 `GraphRunner` 放在 `backend/tests/` 内**，不进生产包（Fake LLM 归属尚未确认，先取影响面小的做法）；
- 假模型**按脚本返回**，未命中脚本时**显式失败**，不返回空回复；
- 模型侧**不用 `mock.patch` 打桩 HTTP 底层**；`OpenAICompatibleChatModel` 的测试用 `httpx.MockTransport`。

### 14.2 必测场景

| # | 场景 | 层 |
|---|---|---|
| 1 | 端点正常返回：answer 非空、model 有值、usage 正确、request_id 与响应头一致 | integration |
| 2 | `query` 缺失 → 422 信封 | integration |
| 3 | `query` 超长 → 422 信封 | integration |
| 4 | `query` 全空白 → 400 信封 | integration |
| 5 | 身份提供方未装配 → 503 + 可区分理由 | integration |
| 6 | 模型上游 500 → 502 信封 | integration |
| 7 | 模型超时 → 504 信封 | integration |
| 8 | 模型 429 → 429 信封 | integration |
| 9 | 生产环境配置了开发态身份 → **进程启动失败**（配置校验拒绝） | unit（配置） |
| 10 | API Key 不出现在启动日志 / 异常文本 / 响应体 | unit + security |
| 11 | 图结构契约：节点集合与边集合符合设计 | unit |
| 12 | 一次执行产出非空 `final_answer` | contract |
| 13 | 同一图实例 5 路并发 → 上下文与 state 不串 | contract |
| 14 | 第二次调用看不到第一次的 `messages`（无 Checkpointer） | contract |
| 15 | 节点抛出的异常原样透出 | unit |
| 16 | 迭代超限 → `VALIDATION_ERROR` / `AGENT_MAX_ITERATIONS_EXCEEDED` | unit |
| 17 | 总执行超时 → `TIMEOUT` / `AGENT_EXECUTION_TIMEOUT` | unit |
| 18 | `ExecutionContext` 不可变；改字段抛异常 | unit |
| 19 | 请求体带 `tenant_id` 等身份字段 → 不影响服务端身份 | security |
| 20 | 新增依赖已登记 SDK 归属表；无架构违规 | unit（架构守卫） |
| 21 | 既有 `/health/live`、`/health/ready`、版本信息路由行为不变 | integration |
| 22 | `Settings` 新增项与 `.env.example` 双向对齐；API Key 脱敏为 `***` | unit |

### 14.3 跑批范围

| 改动类型 | 必跑 |
|---|---|
| 本阶段改动 | 上表全部 `unit` / `integration` 用例 |
| **依赖变更**（新增 `langgraph` / `langchain-core`，`httpx` 提组） | 按 `enterprise-backend-testing` §10 的映射表：**`unit` + `integration` 全量**（依赖变更可能影响既有测试，尤其是 httpx 与 starlette 的交互） |
| 配置项变更 | `tests/unit/test_config_consistency.py`、`test_settings.py`、`test_config_redaction.py` |
| 架构边界变更 | `tests/unit/test_architecture_imports.py` 全量 |

**执行纪律**（CLAUDE.md §6.4 / 全局偏好）：报告必须写明**实际跑了什么、结果如何、哪些没跑**；未跑的段不得写成「通过」。依赖变更触发一次全量 `unit` + `integration`，除此之外只跑与本次改动直接相关的最小充分集。

### 14.4 验收标准

| # | 验收项 | 判定方式 |
|---|---|---|
| A1 | `POST /api/v1/agent/execute` 能返回一次完整的模型答复 | 集成测试通过 |
| A2 | 图在**启动期**构建并编译；构图错误导致**启动失败** | 集成测试 + 手工验证 |
| A3 | 编译产物**跨请求复用**且并发不串数据 | 并发契约测试通过 |
| A4 | `ExecutionContext` 不可变；身份**全部**来自服务端；请求体无身份字段 | 单测 + 安全测试 |
| A5 | `EnterpriseAgentState` 只含 §8.1 列出的字段 | 单测断言字段集 |
| A6 | 三类执行上限全部生效并可配置 | 单测（超限路径） |
| A7 | 全部异常统一收敛到既有错误信封，状态码映射符合 §11.3 | 集成测试 |
| A8 | API Key 不出现在日志 / 错误 / 响应 / State 中 | 安全测试 + 脱敏测试 |
| A9 | 生产环境配置开发态身份 → 启动被拒 | 配置测试 |
| A10 | `runtime/` 目录**零改动** | 代码审查（diff） |
| A11 | 新依赖已登记 SDK 归属表；架构守卫全绿 | 守卫测试 |
| A12 | `Settings` 与 `.env.example` 双向对齐 | 配置一致性测试 |
| A13 | ADR-0026 已落地并与本规格一致 | 文档审查 |
| A14 | `uv run ruff check .` 与 `uv run mypy` 全绿 | 静态检查 |

---

## 15. 明确不在本阶段范围内的内容

> 用户指定的排除项 + 依据基线推导出的同层排除项。**本阶段不得为它们提前实现任何代码。**

### 15.1 用户明确排除

| 排除项 | 归属阶段 | 备注 |
|---|---|---|
| Session 持久化与多会话管理 | Phase 2 | 本阶段执行无会话记忆（§7.5） |
| Task 异步任务系统 | Phase 2 | 本阶段无 Task 记录、无状态机（§13.5） |
| SSE 流式响应 | Phase 2 | 本阶段同步返回完整结果 |
| Tool Registry 与工具权限体系 | Phase 4 | 本阶段图无工具节点 |
| MCP 接入 | Phase 4 | — |
| RAG 检索与知识库 | Phase 5 | — |
| 复杂多 Agent 协作 | 不做（红线 15） | 固定单 Agent |
| Human-in-the-loop | Phase 4（审批） | 无 Interrupt、无 Resume |
| Checkpointer 持久化 | Phase 2 | 本阶段不接（§7.5） |
| 模型供应商管理及 LLM Gateway | Phase 3 / Phase 6 | 本阶段单一模型、单端点、无路由 |

### 15.2 依据基线同层排除（不提前实现）

| 排除项 | 归属阶段 |
|---|---|
| 意图识别与 Graph 条件路由 | Phase 3 |
| 上下文构建 / Token 预算 / 压缩 / 剪枝 | Phase 3 |
| Middleware Engine | Phase 3 |
| Model Manager 与模型路由、多供应商 | Phase 3 |
| 配置快照发布流程、Prompt 模板管理、模型配置表 | Phase 6 |
| IAM 登录、令牌签发与校验 | Phase 1 后续切片 |
| AgentEvent、Outbox、SSE Gateway | Phase 2 |
| Langfuse / Prometheus 可观测性接入 | Phase 6 / 7 |
| 最小聊天前端 | Phase 1 后续切片（本阶段只交付后端契约） |
| 凭据解析（Credential Resolver） | Phase 4 |

### 15.3 「不预留扩展能力」的具体含义

本阶段**刻意不做**这些「为将来准备」的抽象：

- 不定义空的 `ConfigSnapshot` / `RuntimeExecutionContext`（§13.3）；
- 不给 `ChatModel` 协议加 `bind_tools` / `stream` / `batch` 等当前无人调用的成员；
- 不给 `GraphRunner` 协议加 `resume` / `interrupt` / `astream`；
- 不给 `ExecutionContext` 加配额、并发数、速率限制字段（CLAUDE.md §5.9 明确禁止）；
- 不建空的 `harness/context/`、`harness/middleware/`、`harness/knowledge/`、`harness/approval/` 等目录 —— **目录不存在就是「未实现」的诚实表达**。

**留下的扩展边界是「接口形状」而非「空实现」**：

| 将来要接的 | 本阶段留的形状 |
|---|---|
| Session / Task / Run | `ExecutionContext` 的三个可选 ID 字段 + `execute()` 签名不变 |
| SSE / AgentEvent | `AgentExecutionResult` 是结构化对象；`request_id` 全链路贯通 |
| Tool Registry | 模型调用点收敛在 `generate` 节点；`ChatModel` 协议是唯一出口 |
| 条件路由 | 图的节点与边在 `builder.py` 里集中定义，插入点唯一 |
| 配置中心 | `AgentEngine` 依赖**构造注入**，不读全局配置 |

---

## 16. 与后续模块的依赖关系

### 16.1 本阶段向下依赖（已就绪）

| 依赖 | 来源 | 使用方式 |
|---|---|---|
| 请求上下文 / `request_id` | Phase 0.5E-01 | `deps.get_request_id` → `ExecutionContext` |
| 统一错误信封与异常基类 | Phase 0.4B / Phase 0.5B | `EnterpriseAgentError` 家族 → 自动收敛 |
| 进程配置与脱敏 | Phase 0.5F-01 | 新增 `EA_MODEL_*` / `EA_AGENT_*` / `EA_DEV_IDENTITY_*` |
| 资源生命周期时序 | Phase 0.6-01 | 启动期装配、关闭期释放 `httpx` 客户端 |
| 进程阶段状态机 | Phase 0.7-01 | 启动失败 → `FAILED` 终态 → 就绪不通过 |

### 16.2 后续阶段对本阶段的依赖（后续会来找本阶段要什么）

| 后续阶段 | 会用本阶段的什么 | 本阶段必须保证 |
|---|---|---|
| Phase 1 后续切片（IAM 登录 / 前端） | `IdentityProvider` 协议、`ExecutionContext`、端点契约 | 换身份实现不改端点；`request_id` 与 SSE 未来对接的字段齐全 |
| Phase 2（Runtime 异步执行） | `AgentEngine.execute()`、图构建、`GraphRunner` | **签名不变**；构图位置可从 API 进程迁到 Worker |
| Phase 2（Checkpointer） | 图编译入口 | 编译时加 Checkpointer 是**单点改动**（`executor` 内部），不改节点与 State 形状 |
| Phase 2（AgentEvent / SSE） | `AgentExecutionResult`、`request_id` | 事件发布是 Engine 的**旁路**（经 Runtime Ports），不改 `execute()` 签名 |
| Phase 3（Harness 完善） | `builder.py` 的节点与边、节点纯函数式纪律、State 字段集 | 节点可独立插拔；State 可增量加字段而不破坏既有节点 |
| Phase 4（工具系统） | `ChatModel` 协议、`generate` 节点 | 模型调用的唯一出口明确；`ToolResult`/`ToolError` 契约不与本阶段错误契约混用 |
| Phase 6（配置中心） | `AgentEngine` 的构造注入点 | 配置来源从进程级换成 `app.*` 表，**不改 Engine 构造签名** |

### 16.3 本阶段**不建立**的跨阶段依赖

- 不定义 `runtime/ports/` 的新接口 —— 本阶段 Harness 与 Runtime **零交互**（无 Task、无事件、无 Checkpoint）。Runtime Ports 的首次使用在 Phase 2。
- 不引入 `RuntimeExecutionContext` —— 见 §13.3。
- 不建立 `harness` → `runtime` 的任何 import —— 架构守卫规则二在此有具体含义。

---

## 17. 交付物清单

| # | 交付物 | 类型 |
|---|---|---|
| 1 | `docs/development/phase-1.0-agent-runtime-core.md`（本规格） | 文档 |
| 2 | `docs/development/phase-1.0-agent-runtime-core-tickets.md`（票据拆分，`/to-tickets` 产出） | 文档 |
| 3 | ADR-0026《Agent 核心执行运行时落位与阶段性裁剪》 | 决策记录 |
| 4 | `shared/execution_context.py` | 生产代码 |
| 5 | `harness/state/`、`harness/graph/`、`harness/engine/` | 生产代码 |
| 6 | `integration/llm/` | 生产代码 |
| 7 | `application/iam/identity.py`、`application/services/agent_service.py`、`application/api/routers/v1/agent.py` | 生产代码 |
| 8 | `Settings` 新增配置项 + `.env.example` 同步 | 生产代码 + 模板 |
| 9 | `deps.py` 新增依赖、`app.py` 装配、lifespan 释放 | 生产代码 |
| 10 | `pyproject.toml` 依赖变更 + `uv.lock` 更新 | 依赖 |
| 11 | 架构守卫 SDK 归属表登记（`langgraph` / `langchain_core` / `httpx`） | 测试 |
| 12 | 单元测试（Engine / 图 / 节点 / State / 上下文 / LLM 实现 / 身份 / 配置） | 测试 |
| 13 | 契约测试（图结构 / 并发隔离 / 无跨调用状态） | 测试 |
| 14 | 集成测试（端点全路径 + 既有路由不回归） | 测试 |
| 15 | 安全测试（身份不可伪造 / 凭据不外泄） | 测试 |
| 16 | `CLAUDE.md` §7 追加本阶段落地说明 | 文档 |

---

## 18. Further Notes

### 18.1 本规格的可验证前提

规格中的每条技术断言都经过**实机验证**，而非文档推断：

| 断言 | 验证方式 |
|---|---|
| `langgraph==1.2.25` / `langchain-core==1.9.0` 可解析且兼容 Python 3.11.15 | 隔离 venv 实际安装 |
| `httpx2` 与既有 `httpx==0.29` 可共存 | 同一 venv 内同时导入成功 |
| 节点必须是 `async def` | 同步节点在 `ainvoke()` 下复现 `TypeError`（**实测以偏差回填 #1 为准**：langgraph 1.2.25 会卸载到线程池、`ainvoke()` 正常返回，抛 `TypeError` 的旧结论不成立；本项目仍要求节点写成 `async def`，属项目纪律） |
| `context` 是独立关键字参数 | `config` 内传参 → `get_runtime().context` 为 `None`；关键字参数传参 → 正确读到 |
| 节点异常原样透出 | 自定义异常类型穿透 `ainvoke` |
| `recursion_limit` 抛 `GraphRecursionError` | 复现并确认异常类型 |
| 编译产物并发安全 | 5 路并发 `ainvoke` 各读到自己的 `context` |
| `add_messages` reducer 可用 | `Annotated[list[BaseMessage], add_messages]` 正常累积 |

**实施阶段应重新验证一次**（依赖版本可能上浮）—— 建议把「节点必须 async」「context 用关键字参数」两条写成代码注释，附上本节的验证结论。

### 18.2 与既有文档的关系

| 文档 | 关系 |
|---|---|
| 《Enterprise Agent V2.0 架构与实现设计文档》§2.4/§3.1/§3.2/§3.3 | **基线**，本规格是其 Phase 1 的实现化；§13.3 的裁剪是子集关系，非冲突 |
| `docs/architecture/agent-harness-runtime-boundary.md` §2.4 | LangGraph Executor 职责的直接来源 |
| `CLAUDE.md` §4 红线、§5.3/§5.4/§5.9/§6.1/§6.3/§6.4 | 全部遵守；§13.3 / §13.7 的阶段性裁剪已显式提出 |
| `docs/adr/0020`~`0025` | 本阶段不修改既有 ADR；新增 ADR-0026 |
| `docs/development/phase-0.7-01-health-check-and-readiness.md` | 结构与文风的直接先例 |

### 18.3 已知风险与观察

1. **`langchain-core` 引入 `langsmith`** —— `langsmith` 是 LangChain 的追踪客户端，默认不向外发送数据（需显式配置追踪开关）。本阶段**不启用任何追踪**，也不引入 Langfuse（Phase 6/7）。**实施时须确认没有任何代码路径打开 LangSmith 追踪**，避免企业数据外流 —— 这是一条需要写进代码审查清单的项。
2. **`starlette.testclient` 会变得可导入** —— `httpx2` 随 `langgraph` 进入依赖树后，starlette 1.10 的 `TestClient` 不再报「缺 httpx2」。**本仓库继续不用 `TestClient`**（CLAUDE.md §11 已定），测试继续用 `httpx` 的 `ASGITransport`。此事实变化不改变既有纪律，但值得在依赖变更的 PR 描述里提一句，避免后来人以为纪律失效了。
3. **`uv.lock` 体积增长** —— `langgraph` 家族带入 `orjson` / `xxhash` / `zstandard` / `orjson` 等原生扩展。Linux 镜像构建时间会略增。属可接受代价（LangGraph 是基线已定技术栈）。
4. **同步执行的资源占用** —— 见 §13.5「副作用」。开发与联调阶段可接受；生产部署前必须完成 Phase 2。
5. **`ExecutionContext` 的三个恒 `None` 字段** —— 是刻意保留的空位。若后续实现者看到 `session_id=None` 就顺手赋值（例如用 `request_id` 顶替），会破坏「Session 归 Runtime」的边界。**审查时需盯住这一点**。
6. **节点内禁止 try/except 吞异常** —— 节点吞掉异常会让 LangGraph 把失败当成正常完成，返回一个缺字段的 state，最终表现为一个语义模糊的 500。**节点里的 try/except 只允许用于「把异常翻译成更具体的异常」，不允许静默继续**。

### 18.4 下一步

1. `/grill-with-docs`（可选）—— 若对本规格的 §4 分层落位、§13.3 阶段性裁剪、§13.5 同步临时形态有异议，先拷问再定稿。
2. `/to-tickets` —— 把本规格拆成可执行工单（建议顺序：ADR-0026 → 依赖与配置 → 上下文与 State → 图与节点 → LLM 实现 → Engine → 身份与服务层 → 端点 → 测试与守卫）。
3. `/implement` + `/tdd` —— 按工单实施；核心逻辑 TDD。
4. `/code-review` —— 交付前按 Standards + Spec 双轴审查。

---

**规格完。**
