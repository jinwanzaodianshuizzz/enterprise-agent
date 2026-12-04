# Phase 1.0 · Ticket 拆分索引与票面

> 本页是 **Phase 1.0（Agent 核心执行运行时）** 的票据拆分结果，由 `/to-tickets` 产出。
>
> - **唯一需求依据** 是
>   [`phase-1.0-agent-runtime-core.md`](./phase-1.0-agent-runtime-core.md)（下称「规格」）。
>   **不引入规格未定义的功能**；规格未覆盖处的分叉点已在 §五逐条**确认裁决**并落到对应票。
> - 内部编号 `EA-1000-Txx` 用于代码注释与提交信息追溯。
> - **本阶段不新增 GitHub Issue**（沿用 Phase 0.7-01 做法）—— 本页**同时承载票面全文**，
>   票面可直接进入 TDD，不依赖外部系统。
> - **规格 §13.4 要求新增 ADR-0026**，由 **T01** 落地，**不静默覆盖**既有 ADR。

---

## 一、票一览

| 内部编号 | 标题 | 阻塞于（Blocked by） | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-1000-T01` | 决策留痕：ADR-0026《Agent 核心执行运行时落位与阶段性裁剪》 | 无（可立即开始） | 文档 | ✅ 已完成 |
| `EA-1000-T02` | 依赖引入与 SDK 归属登记（`langgraph` / `langchain-core` / `httpx` 提组）+ LangGraph 行为基线测试 | 无（可立即开始） | 依赖 / 测试 | ✅ 已完成 |
| `EA-1000-T03` | 进程配置扩展（模型接入参数 / 执行上限 / 开发态身份 + 生产护栏 + `.env.example` 同步） | 无（可立即开始） | Infrastructure / 配置 | ✅ 已完成 |
| `EA-1000-T04` | 执行上下文契约（`shared/execution_context.py`） | 无（可立即开始） | 跨层基础类型 | ✅ 已完成 |
| `EA-1000-T05` | Agent State 契约（`harness/state/agent_state.py`） | T02 | Harness | ✅ 已完成 |
| `EA-1000-T06` | LLM 集成契约（`ChatModel` 协议 / 响应类型 / 模型侧错误分类） | 无（可立即开始） | Integration | ✅ 已完成 |
| `EA-1000-T07` | OpenAI-compatible 模型实现（httpx 客户端、报文、认证、超时、错误归一化） | T06、T03 | Integration | ✅ 已完成 |
| `EA-1000-T08` | 图节点与图执行窄接口（`GraphRunner` 协议 + 三个节点函数） | T05、T06 | Harness | ✅ 已完成 |
| `EA-1000-T09` | 图构建与 LangGraph Executor（启动期编译、执行、迭代上限、结果转换） | T08、T02 | Harness | ✅ 已完成 |
| `EA-1000-T10` | Agent Engine（初始 state 构造、执行上限、异常翻译、执行结果） | T09、T06、T04 | Harness | ✅ 已完成 |
| `EA-1000-T11` | 身份提供方与应用层编排（`IdentityProvider` / 静态开发态实现 / `AgentService`） | T10、T03、T04 | Application | ✅ 已完成 |
| `EA-1000-T12` | 接入层装配与生命周期（启动期构图编译、依赖注入、资源释放） | T10、T11、T07 | Application | ✅ 已完成 |
| `EA-1000-T13` | HTTP 端点与错误契约（`POST /api/v1/agent/execute`） | T12 | Application | ✅ 已完成 |
| `EA-1000-T14` | 端到端集成测试与安全测试（完整装配下的全路径验收） | T13 | 测试 | ✅ 已完成 |
| `EA-1000-T15` | 阶段文档与索引同步（`CLAUDE.md` §7、规格状态回写） | T01 ~ T14 全部 | 文档 | ✅ 已完成 |

> **实施记录**：全部 15 票于 2026-12-04 完成。实施期发现的**六处与规格的偏差**
> 已回填至[规格文档](./phase-1.0-agent-runtime-core.md)开头的「实施后的偏差回填」，
> 并在 ADR-0026 中留痕。
>
> **验收清单勾选口径**（2026-12-04）：下方各票「7. 验收标准」小节的复选框已逐项核对。
> 勾选依据是**三条同时成立** —— ①对应实现确实存在于当前仓库（模块 / 函数签名 /
> 配置项 / 文档段落可查证）；②有对应测试用例覆盖并通过；③规格 / ADR 文档已回填。
> 凡在仓库中找不到可查证证据、或审计报告已确认该条**未真正达成**的项，
> 一律**保持 `- [ ]` 未勾选**，并在对应票的验收标准末尾写明未勾选原因。
> 本次共 **69 项全部勾选**。其中三项（T07 传输层异常归一化、T09「Executor 唯一
> import `langgraph`」的口径修订、T10 `prompt` 死参数）初核时**未勾选** ——
> 分别对应验收审计报告的**代码侧问题 #2 / #1** 与规格口径修订；
> 代码修复与文档回填落地后已重新核对并勾选（各票末尾附「勾选说明」）。

**不新增**（规格 §15 硬约束，全票适用）：Session 持久化、Task 异步任务、SSE 流式响应、
Tool Registry、MCP、RAG、多 Agent、Checkpointer 持久化、LLM Gateway / 模型路由、
意图识别与条件路由、上下文压缩与 Token 预算、IAM 登录与令牌签发、配置快照发布流程。

---

## 二、阻塞图与推荐实施顺序

```text
T01 ADR-0026 ─────────────────────────────────────────────────────────────┐
                                                                          │
T02 依赖 + SDK 登记 ──→ T05 State ──┐                                    │
T03 配置扩展 ─────────────┬─────────┼─→ T08 节点 + GraphRunner ──┐        │
T04 执行上下文 ────────┬──┴─────────┘                            │        │
                       │                                          ↓        │
T06 LLM 契约 ──────┬──┴──────────────→ T07 OpenAI 实现            T09 图构建 + Executor
                   │                          │                     │        │
                   └──────────────────────────┴─→ T10 Agent Engine ←┘        │
                                          ↑                                 │
                                          └────── T11 身份 + 服务层 ←──────┤
                                                        │                   │
T03 ──────────────────────────────────────────────→ T12 装配 + 生命周期 ←─┘
                                                        │
                                                        ↓
                                                 T13 HTTP 端点
                                                        │
                                                        ↓
                                                 T14 集成 + 安全测试
                                                        │
                                                        ↓
                                                 T15 文档同步 ─────────────┘
```

**可立即开始**：`T01`、`T02`、`T03`、`T04`、`T06`（五者互不阻塞，可并行）。
**收敛点**：`T10` —— Engine 是「图」与「编排」两条变更线的汇合点。
**关键路径**：`T02 → T05 → T08 → T09 → T10 → T11 → T12 → T13 → T14 → T15`。

### 推荐实施顺序

| 轮次 | 票 | 说明 |
|---|---|---|
| 1 | **T01** | 决策先落纸。规格 §13.1 / §13.3 / §13.5 都属**阶段性裁剪**，不先留痕，后续代码就没有「被允许偏离」的依据 |
| 1 | **T02**、**T03**、**T04**、**T06** | 与 T01 无依赖，可并行。T03 是纯配置增量；T04 是纯数据契约；T06 是窄接口；T02 是依赖引入 + 框架行为基线 |
| 2 | **T05** | State 契约。依赖 T02 的 `langchain-core`（`add_messages` reducer 与 `BaseMessage`） |
| 3 | **T07** | OpenAI-compatible 实现。只依赖 T06 协议与 T03 配置，可与 T05 并行 |
| 4 | **T08** | 三个节点 + `GraphRunner` 窄接口。节点是**纯函数式**，本票就该是全阶段最好测的一块 |
| 5 | **T09** | 图构建与 Executor。本票引入**框架耦合**（`langgraph`），并落地「启动期编译 + 跨请求复用 + 并发隔离」 |
| 6 | **T10** | Agent Engine。编排、初始 state 构造、三类执行上限、异常翻译 |
| 7 | **T11** | 身份提供方 + 服务层编排 |
| 8 | **T12** | 接入层装配与生命周期。**本票是「启动失败」语义的落点**（规格 A2） |
| 9 | **T13** | HTTP 端点与错误契约。**本票是第一个可被人手动验证的切片** |
| 10 | **T14** | 完整装配下的端到端与安全验收 |
| 11 | **T15** | 文档收尾 |

> **建议先做 T02 的理由**：它是**依赖变更**票 —— 规格 §14.3 规定依赖变更必须跑
> `unit` + `integration` **全量**。把这一轮最重的验证放在阶段最前端，
> 可以避免「带着未发现的依赖冲突做完十张票才发现要返工」。

---

## 三、规格章节 ↔ Ticket 映射

| 规格章节 | 覆盖票 |
|---|---|
| §2.3 依赖引入的事实核对 | T02 |
| §4.1 阶段落位裁决（属 Harness 不属 Runtime） | T01、T15 |
| §5.1 新增 / 变更模块清单 | T02 ~ T13 |
| §5.2 Harness 职责边界（不做什么） | 全票（硬约束） |
| §5.3 Runtime 层本阶段零改动 | 全票（硬约束）、T15 复核 A10 |
| §5.4 Integration 层边界 | T06、T07 |
| §6.2 组件职责一句话表 | T04、T05、T08、T09、T10、T11 |
| §6.3 为什么 `GraphRunner` 协议值得存在 | T08（Engine 不 import `langgraph` 的分层纪律） |
| §7.1 图形状（三节点固定线性） | T08、T09 |
| §7.2 节点契约 | T08 |
| §7.3 构图与编译时机（eager compile） | T09、T12 |
| §7.4 执行上限（迭代 / 单次调用 / 总超时） | T07、T09、T10 |
| §7.5 状态隔离（三重） | T09、T14 |
| §8.1 ~ §8.4 Agent State 设计 | T05 |
| §9.1 ~ §9.5 执行上下文设计 | T04、T11 |
| §10.1 `AgentEngine` 接口与阶段性裁剪 | T10、T01 |
| §10.2 `AgentExecutionResult` | T10 |
| §10.3 `ChatModel` 协议 | T06 |
| §10.4 OpenAI-compatible 实现 | T07 |
| §10.5 执行流程时序 | T10 |
| §11.1 ~ §11.4 HTTP 接入契约 | T13、T11 |
| §12.1 异常分类与落位 | T06、T11 |
| §12.2 异常传播与翻译（只两处翻译） | T09、T10 |
| §12.3 资源管理（`httpx` 客户端释放） | T07、T12 |
| §12.4 日志纪律 | T07、T10、T13 |
| §13.1 D1 阶段落位 | T01 |
| §13.2 D2 依赖引入与 SDK 归属登记 | T02 |
| §13.3 D3 上下文对象的阶段性裁剪 | T01、T04 |
| §13.4 D4 新增 ADR-0026 | T01 |
| §13.5 D5 API 进程内同步执行是临时形态 | T01、T12、T13 |
| §13.6 D6 开发态身份提供方 | T03、T11 |
| §13.7 D7 配置项清单 | T03 |
| §13.8 D8 关键实现约束速查（10 条） | T02 ~ T13（逐条落到对应票） |
| §14.1 测试分层与接缝 | T02、T08、T10、T13、T14 |
| §14.2 必测场景（22 条） | 见下表 |
| §14.3 跑批范围 | T02（依赖变更全量）、各票 |
| §14.4 验收标准 A1 ~ A14 | 见下表 |
| §15 明确不在范围内的内容 | 全票（硬约束） |
| §16 与后续模块的依赖关系 | T08、T09、T10、T12 |
| §17 交付物清单（16 项） | T01、T02、T15 等，见下表 |

### 必测场景覆盖核对（规格 §14.2）

| 场景 | 层 | 覆盖票 |
|---|---|---|
| #1 端点正常返回 | integration | T13（假依赖）、T14（完整装配） |
| #2 `query` 缺失 → 422 | integration | T13、T14 |
| #3 `query` 超长 → 422 | integration | T13、T14 |
| #4 `query` 全空白 → 400 | integration | T13、T14 |
| #5 身份提供方未装配 → 503 | integration | T13、T14 |
| #6 模型上游 500 → 502 | integration | T14 |
| #7 模型超时 → 504 | integration | T14 |
| #8 模型 429 → 429 | integration | T14 |
| #9 生产环境配置开发态身份 → 启动失败 | unit | T03 |
| #10 API Key 不出现在日志 / 异常 / 响应体 | unit + security | T03、T07、T14 |
| #11 图结构契约（节点集合 / 边集合） | unit | T09 |
| #12 一次执行产出非空 `final_answer` | contract | T09、T14 |
| #13 同一图实例 5 路并发不串数据 | contract | T09、T14 |
| #14 第二次调用看不到第一次的 `messages` | contract | T09、T14 |
| #15 节点异常原样透出 | unit | T08 |
| #16 迭代超限 → `AGENT_MAX_ITERATIONS_EXCEEDED` | unit | T09、T10 |
| #17 总执行超时 → `AGENT_EXECUTION_TIMEOUT` | unit | T10 |
| #18 `ExecutionContext` 不可变 | unit | T04 |
| #19 请求体带身份字段 → 不影响服务端身份 | security | T14 |
| #20 新依赖已登记 SDK 归属表 | unit | T02 |
| #21 既有探针与版本路由行为不变 | integration | T13、T14 |
| #22 `Settings` 与 `.env.example` 双向对齐、Key 脱敏 | unit | T03 |

### 验收标准覆盖核对（规格 §14.4）

| 验收项 | 覆盖票 |
|---|---|
| A1 端点返回完整模型答复 | T13、T14 |
| A2 图在启动期构建编译；构图错误 → 启动失败 | T12（+T14 复核） |
| A3 编译产物跨请求复用且并发不串数据 | T09、T12、T14 |
| A4 `ExecutionContext` 不可变；身份全来自服务端；请求体无身份字段 | T04、T11、T13、T14 |
| A5 State 只含 §8.1 字段 | T05 |
| A6 三类执行上限全部生效且可配置 | T03、T07、T09、T10 |
| A7 异常统一收敛到既有错误信封，状态码符合 §11.3 | T06、T09、T10、T13、T14 |
| A8 API Key 不出现在日志 / 错误 / 响应 / State | T03、T07、T14 |
| A9 生产环境配置开发态身份 → 启动被拒 | T03 |
| A10 `runtime/` 目录零改动 | 全票（硬约束），T15 复核 diff |
| A11 新依赖已登记 SDK 归属表；架构守卫全绿 | T02 |
| A12 `Settings` 与 `.env.example` 双向对齐 | T03 |
| A13 ADR-0026 已落地并与规格一致 | T01 |
| A14 `ruff check .` 与 `mypy` 全绿 | 每票自检，T15 终检 |

### 交付物清单覆盖核对（规格 §17）

| # | 交付物 | 覆盖票 |
|---|---|---|
| 1 | 规格文档 | 已有 |
| 2 | 本票据文档 | 本文件 |
| 3 | ADR-0026 | T01 |
| 4 | `shared/execution_context.py` | T04 |
| 5 | `harness/state/`、`harness/graph/`、`harness/engine/` | T05、T08、T09、T10 |
| 6 | `integration/llm/` | T06、T07 |
| 7 | `application/iam/identity.py`、`services/agent_service.py`、`routers/v1/agent.py` | T11、T13 |
| 8 | `Settings` 新增项 + `.env.example` 同步 | T03 |
| 9 | `deps.py` 新增依赖、`app.py` 装配、lifespan 释放 | T12 |
| 10 | `pyproject.toml` 依赖变更 + `uv.lock` 更新 | T02 |
| 11 | SDK 归属表登记 | T02 |
| 12 | 单元测试 | T02、T04、T05、T06、T07、T08、T09、T10、T11、T12 |
| 13 | 契约测试 | T09、T14 |
| 14 | 集成测试 | T13、T14 |
| 15 | 安全测试 | T14 |
| 16 | `CLAUDE.md` §7 追加本阶段落地说明 | T15 |

---

## 四、票面

### EA-1000-T01：决策留痕（ADR-0026）

**1. 实施目标**

把本阶段对既有基线与已确认决策的**阶段性裁剪**落成正式留痕 —— 让后来者知道
「哪些是本阶段故意没做的」「将来在哪里补齐」，而不必重新推断。

**2. 当前代码现状**

- `docs/adr/` 最新编号为 `0025-health-check-readiness-model.md`，**0026 号段空闲**。
- 规格 §13.1 / §13.3 / §13.5 三处决策**偏离**或**收窄**了既有表述：
  阶段名与基线术语「Agent Runtime Layer」字面相近但所指不同；
  `ExecutionContext` 的三个 ID 本阶段无生产者；执行形态是 API 进程内同步。
- 规格 §13.4 明确建议**在第一个工单里完成 ADR-0026**（沿用 Phase 0.7-01 T01 做法）。

**3. 修改文件或模块范围**

- 新增：`docs/adr/0026-agent-core-runtime-phase-1.0.md`
- 修改：`docs/adr/README.md`（索引补录）

**4. 前置依赖**

无。

**5. 具体实施要求**

- ADR-0026 必须覆盖四项决策，每项写明**替代方案与否决理由**（沿用 ADR-0014 体例）：
  1. **阶段落位**：本阶段生产代码落 `harness/` / `integration/` / `application/` / `shared/`；
     `runtime/` **零改动**。阶段名「Agent Runtime Core」与基线「Agent Runtime Layer」
     的术语区分（规格 §4.1）。
  2. **上下文对象的阶段性裁剪**：`ExecutionContext` 保留三个恒 `None` 的 ID；
     `ConfigSnapshot` 与 `RuntimeExecutionContext` **本阶段不定义**，
     并写明「空壳比缺失更危险」的取舍与补齐时机（规格 §13.3）。
  3. **依赖引入与 SDK 归属登记口径**：`langgraph` / `langchain-core` / `httpx`
     登记为**通用库**（无唯一归属路径）的理由；`openai` / `langchain-openai` 不引入的理由。
  4. **「API 进程内同步执行」是刻意的临时形态**：已知代价（占用 API 请求连接与工作线程），
     以及**迁移承诺** —— Phase 2 落地后调用方从 API 服务层换成 Agent Worker，
     `AgentEngine.execute()` 的签名、返回类型、异常语义**全部不变**（规格 §13.5）。
- **另需留痕 §五四条已确认裁决**（均为「规格未明说、但实现者必须二选一」的分叉点）：
  1. 模型接入参数未配置 → **进程照常启动**，端点执行期返回 **503**（≠ 启动失败）；
  2. 模型名与单次调用超时 → **构造期注入节点**，Engine 不感知模型参数；
  3. `metadata` 上限固定为条目 ≤ 32 / 键 ≤ 64 / 值 ≤ 512，**不新增配置项**；
  4. 请求体多余字段 → **忽略**（`extra="ignore"`），携带身份字段不报错也不生效。
- **不得修改** ADR-0020 ~ ADR-0025 的既有原文；如需引用，用「引用」而非「覆盖」。
- **ADR 状态行取 `Accepted`** —— §五四条裁决已由用户于 2026-12-04 逐条确认。

**6. 测试要求**

- 无生产代码改动，不新增测试。
- 验收以**文档审查**为准：逐条比对规格 §13.1 / §13.2 / §13.3 / §13.5 与 §五四条裁决。

**7. 验收标准**

- [x] `docs/adr/0026-agent-core-runtime-phase-1.0.md` 存在，四项决策齐全且各带替代方案与否决理由。
- [x] `docs/adr/README.md` 索引已补录 0026。
- [x] ADR-0020 ~ ADR-0025 原文**未被改写**。
- [x] 规格 §13.4 的四项要点在 ADR 中均可一一对应。

> **勾选说明**：本票 4 项均已达成（ADR-0026 存在且五条决策各带「替代方案与否决理由」；
> `docs/adr/README.md` 索引已补录；ADR-0020 ~ ADR-0025 原文零改动；
> §13.4 四项要点分别对应 D1 ~ D4）。**一处文档不一致待修**：规格开头的
> 「实施后的偏差回填」结尾称六处偏差「已在 ADR-0026 中留痕」，但 ADR-0026 **没有**
> 偏差章节 —— 见验收审计报告问题 **#12**。

---

### EA-1000-T02：依赖引入与 SDK 归属登记 + LangGraph 行为基线

**1. 实施目标**

让 LangGraph 成为**可用的生产依赖**，让「谁可以 import 什么」由机器判定，
并把规格 §2.3 / §18.1 的实测结论**固化成回归测试** —— 依赖版本上浮时，
这些结论失效要能立刻被看见，而不是等到某个节点在生产上报 `TypeError`。

**2. 当前代码现状**

- `backend/pyproject.toml` 生产依赖**无** `langgraph` / `langchain-core` / `httpx`；
  `httpx>=0.29` 只声明在 `test` 组（进程内 ASGI 调用用）。
- `backend/tests/unit/test_architecture_imports.py` 的 `SDK归属表` 登记了
  `fastapi` / `starlette` / `pydantic` / `pydantic_settings` / `sqlalchemy` /
  `uvicorn` / `uuid6`（通用库）与 `redis` / `psycopg` / `psycopg2` / `asyncpg`（受限）。
  **无 `langgraph` / `langchain_core` / `httpx`** —— 生产代码一旦 import 即判违规
  （规则五「未登记第三方 SDK」）。
- 规格 §2.3 已实机验证：`langgraph==1.2.25` / `langchain-core==1.9.0` 可解析；
  `httpx2`（langsmith 的依赖）与既有 `httpx==0.29` 是不同发行包名、可共存。

**3. 修改文件或模块范围**

- 修改：`backend/pyproject.toml`（生产依赖新增两项；`httpx` 提升到生产依赖）
- 修改：`backend/uv.lock`（重新解析）
- 修改：`backend/tests/unit/test_architecture_imports.py`（SDK 归属表登记 + 断言）
- 新增：`backend/tests/unit/test_langgraph_contract.py`（框架行为基线）

**4. 前置依赖**

无。

**5. 具体实施要求**

- **依赖声明**：
  - `langgraph` 与 `langchain-core` 新增为**生产依赖**，用区间约束（`>=1.2,<2.0` 口径）；
    实施时以 `uv lock` 实际解析结果为准，并在 PR 说明里记录**实际锁定的版本**。
  - `httpx` 从 `test` 组**提升为生产依赖**（版本约束 `>=0.29` 不变）；
    `test` 组**保留**显式声明（测试直接用它做 `ASGITransport`），并在注释里写明
    「生产依赖已含 httpx，此处保留是显式表达测试期依赖」。
  - **不引入** `openai` / `langchain-openai`（规格 §13.2）；
    **不直接使用** `httpx2`（随 `langsmith` 传递引入，不 import 即无需登记）。
- **SDK 归属表登记**（`tests/unit/test_architecture_imports.py`）：
  - `langgraph` / `langchain_core` / `httpx` 登记为**通用库**（归属路径段为空），
    并在注释里写明理由：图框架与 HTTP 客户端不具备「底层存储驱动」那种
    「绕过脱敏连接池」的风险，强限唯一路径只会逼出无谓转换层 —— 与
    `fastapi` / `sqlalchemy` 的既有处理一致。
  - 新增断言：三个 SDK **必须出现在表里**（守护「登记被误删」）。
- **行为基线测试**（`tests/unit/test_langgraph_contract.py`，标记 `unit` + `contract`）覆盖：
  1. 节点**必须**是 `async def` —— 同步节点在 `ainvoke()` 下抛 `TypeError`；
  2. `context` 是 `ainvoke()` 的**独立关键字参数** —— 放进 `config` 里**不生效**；
  3. 节点内经 `langgraph.runtime.get_runtime().context` 能读到该上下文；
  4. 节点内抛出的异常**原样透出**（不被包装）；
  5. `config={"recursion_limit": N}` 超限抛 `langgraph.errors.GraphRecursionError`；
  6. `Annotated[list[BaseMessage], add_messages]` reducer 正常累积。
  - **并发隔离不在本票**：并发是「本项目图」的性质，放 T09 / T14（避免两票测同一件事）。
  - 本票的测试**只测框架机制**，不涉及本项目的节点与 State。
- **LangSmith 追踪不得启用**（规格 §18.3 #1）：确认无任何代码路径打开追踪开关
  （生产代码受架构守卫规则七约束，不得直读环境变量设置 `LANGCHAIN_TRACING_V2` /
  `LANGCHAIN_ENDPOINT`）；在 PR 说明中显式记录「未启用追踪」。
- **跑批范围**（规格 §14.3）：本票是**依赖变更**，必须跑 `unit` + `integration` **全量**
  —— `httpx` 提组可能影响既有测试（尤其 starlette 与 httpx 的交互）。

**6. 测试要求**

- `tests/unit/test_langgraph_contract.py` 全绿。
- `tests/unit/test_architecture_imports.py` 全绿（含新增登记断言）。
- `uv run ruff check .` 与 `uv run mypy` 全绿。
- **依赖变更全量**：`uv run pytest tests/unit -q` 与 `uv run pytest tests/integration -q`
  （集成测试需要 `compose.test.yaml` 的实例）**都要跑并如实报告结果**。

**7. 验收标准**

- [x] `langgraph` / `langchain-core` 在生产依赖中；`httpx` 已提组且版本约束不变。
- [x] `uv.lock` 已更新并提交。
- [x] SDK 归属表含 `langgraph` / `langchain_core` / `httpx`，且有「必须存在」的断言。
- [x] 行为基线测试覆盖上述 6 条并通过。
- [x] 仓库中**无** `openai` / `langchain-openai` / `httpx2` 的直接依赖与 import。
- [x] `unit` + `integration` 全量跑过并报告结果（未跑的分段必须写明「未跑」）。

> **勾选说明**：本票全部 6 项均已达成。行为基线的第 1 条按**实测行为**断言
> （`langgraph==1.2.25` 会把同步节点卸载到线程池、`ainvoke()` 正常返回，
> 不抛 `TypeError`）—— 与规格开头「实施后的偏差回填」第 1 条一致，
> 规格正文的旧表述由文档修订处理（见审计问题 #13）。

---

### EA-1000-T03：进程配置扩展（模型接入参数 / 执行上限 / 开发态身份）

**1. 实施目标**

把模型接入参数、执行上限、开发态身份**全部**收进既有 `EA_*` 机制 ——
不让它们散落在代码里，也不让它们成为**第二个配置来源**（CLAUDE.md §5.4）。

**2. 当前代码现状**

- `backend/src/enterprise_agent/infrastructure/config/settings.py` 现有 **29** 个字段，
  `MODEL_LEVEL_RULES` 现有**四条**模型级规则（production 必填数据库 /
  禁 CORS 通配 + 凭据 / 禁显式开 OpenAPI；testing 仅本机）。
  **无**模型接入参数、**无**执行上限、**无**开发态身份相关字段。
- `backend/.env.example` 无对应条目；`tests/unit/test_config_consistency.py`
  做**模板 ↔ 模型双向对齐**校验 —— 漏改模板即测试失败。
- 列表型配置项的既有写法：`Annotated[list[str], NoDecode]` + `field_validator(mode="before")`
  解析逗号分隔（见 `cors_origins`）。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/infrastructure/config/settings.py`
- 修改：`backend/.env.example`
- 修改：`backend/tests/unit/test_settings.py`
- 修改：`backend/tests/unit/test_config_consistency.py`

**4. 前置依赖**

无。

**5. 具体实施要求**

新增字段**严格按规格 §13.7 表格**（10 项）：

| 字段 | 类型 | 默认 | 备注 |
|---|---|---|---|
| `model_base_url` | `str` | 空 | OpenAI-compatible 端点前缀 |
| `model_name` | `str` | 空 | 默认模型标识 |
| `model_api_key` | `SecretStr` | 空 | **机密** —— 脱敏为 `***` |
| `model_timeout_seconds` | `float` | 30.0 | 单次模型调用超时 |
| `agent_max_iterations` | `int` | 10 | LangGraph `recursion_limit` |
| `agent_execution_timeout_seconds` | `float` | 120.0 | 总执行超时 |
| `agent_max_query_length` | `int` | 4000 | `query` 长度上限 |
| `dev_identity_tenant_id` | `str` | 空 | **production 禁止配置** |
| `dev_identity_user_id` | `str` | 空 | **production 禁止配置** |
| `dev_identity_roles` | `list[str]` | 空 | 逗号分隔；**production 禁止配置** |

- `model_api_key` **必须**用 `SecretStr` 承载 —— 机密判定**以类型为准**
  （`infrastructure/redaction.py`），无需登记即自动脱敏。
- `dev_identity_roles` 沿用 `cors_origins` 的既有写法
  （`Annotated[list[str], NoDecode]` + `field_validator(mode="before")` 解析逗号分隔）。
- **新增第五条模型级规则**：`production` 环境**禁止配置开发态身份** ——
  `dev_identity_tenant_id` / `dev_identity_user_id` / `dev_identity_roles`
  任一非空即**拒绝启动**。错误消息必须**点名环境变量名**（沿用
  `_with_env_var_name` 的既有格式），与既有 production 护栏同构。
- **空串 = 未设置**：所有新增项留空**不得**触发配置错误（`model_base_url` /
  `model_name` / `dev_identity_*` 允许为空 —— 「模型不可用」是**部署形态**，
  不是配置错误；其对外表现见 §五**已确认裁决 #1**：进程能启动，端点执行时返回 503）。
- **不新增第二个配置来源**：模型接入参数走进程级配置，**不写进 `app.model_config` 表**
  （该表无发布流程，属 Phase 6 —— 规格 §13.7 已显式提出这处阶段性偏离）。
- `.env.example` **同步补齐**全部 10 项（双向对齐由既有测试守住），
  并在注释中写明：`EA_MODEL_API_KEY` 是机密；`EA_DEV_IDENTITY_*` 生产环境禁止配置。

**6. 测试要求**

- `tests/unit/test_settings.py` 增补：
  - 10 个新增字段的**默认值**与**环境变量覆盖**（加载优先级）；
  - **场景 #9**：production 环境配置任一开发态身份 → 构造失败，错误消息含变量名；
  - **场景 #22**：`model_api_key` 在**可打印视图 / repr / 校验异常**三种形态下
    均无明文（沿用 `test_config_redaction.py` 的既有断言口径）；
  - 列表项 `dev_identity_roles` 的逗号分隔解析；
  - 既有 production 护栏**未被破坏**（原有四条规则仍各自生效）。
- `tests/unit/test_config_consistency.py`：模板 ↔ 模型双向对齐（新增项漏改即失败）。
- 跑批：`tests/unit/test_config_consistency.py`、`tests/unit/test_settings.py`、
  `tests/unit/test_config_redaction.py`（规格 §14.3「配置项变更」行）。

**7. 验收标准**

- [x] 10 个新增配置项按规格 §13.7 落地，字段名与默认值一致。
- [x] production 配置开发态身份 → **构造期失败**（拒绝启动）。
- [x] API Key 三种形态均无明文，脱敏视图为 `***`。
- [x] `.env.example` 已同步，双向对齐测试通过。
- [x] 未引入第二个配置来源；`app.*` 表零改动。

> **勾选说明**：本票 5 项均已达成（10 项配置齐备；production 配开发态身份实测拒绝启动；
> API Key 三种形态无明文、脱敏为 `***`；`.env.example` 已同步且模板 ↔ 模型双向对齐；
> `app.*` 表零改动）。**一处类型细节待规格补注**：`model_api_key` 实现为
> `SecretStr | None = None`（规格 §13.7 表格写的是 `SecretStr`、默认空）——
> 行为等价（未配置即 `None`、脱敏为 `***`），但类型写法与规格表不一致，
> 见验收审计报告问题 **#18**。

---

### EA-1000-T04：执行上下文契约（`shared/execution_context.py`）

**1. 实施目标**

把「一次执行的可信身份 + 请求关联信息」变成一个**不可变的跨层数据契约** ——
让「身份由服务端注入」这件事有一个物理落点，而不只是文档里的一句话。

**2. 当前代码现状**

- `backend/src/enterprise_agent/shared/` 下只有 `request_context.py`（请求关联信息）
  与 `exceptions/`、`enums/`、`utils/`。**无 `ExecutionContext`**（规格 §2.2 确认）。
- 架构守卫**规则六**：`shared/` **不得**依赖 `application` / `runtime` / `harness` /
  `infrastructure` 四个上层包 —— `ExecutionContext` 必须是**纯数据**。
- CLAUDE.md §5.9 已确认 `ExecutionContext` 的第一阶段字段集。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/shared/execution_context.py`
- 新增：`backend/tests/unit/test_execution_context.py`

**4. 前置依赖**

无。

**5. 具体实施要求**

- `frozen=True` 的 dataclass，字段**恰为**规格 §9.1：

  | 字段 | 类型 | 本阶段取值 |
  |---|---|---|
  | `tenant_id` | `str` | 来自身份提供方 |
  | `user_id` | `str` | 来自身份提供方 |
  | `roles` | `tuple[str, ...]` | 开发态下为空集合 |
  | `permissions` | `tuple[str, ...]` | 开发态下为空集合 |
  | `request_id` | `str` | 来自 `RequestContext` |
  | `conversation_metadata` | `Mapping[str, Any]` | 默认空，**只透传不消费语义** |
  | `session_id` | `str \| None` | **恒为 `None`** |
  | `task_id` | `str \| None` | **恒为 `None`** |
  | `run_id` | `str \| None` | **恒为 `None`** |

- **三个恒 `None` 字段必须保留**（删掉会与 CLAUDE.md §5.9 冲突），且
  **代码注释与文档字符串写明「本阶段无持久化来源，恒为 None；Phase 2 由 Runtime 侧填充，
  调用方签名不变」**（规格 §9.2 / §18.3 #5 —— 审查须盯住「顺手用 `request_id` 顶替」）。
- **不得**添加配额、并发数、速率限制字段（CLAUDE.md §5.9 明令禁止）。
- **不得**承载 ORM 对象、数据库 Session、完整用户实体（CLAUDE.md §5.9）。
- `conversation_metadata` 默认值为**空且不可变**（不可变映射，不可被调用方事后改写）。
- 模块 `shared/` 的越层依赖由架构守卫规则六守住 —— 本票**不得** import 任何上层包。

**6. 测试要求**

- `tests/unit/test_execution_context.py`：
  - **场景 #18**：实例不可变 —— 改字段抛异常；
  - 默认值正确（metadata 空、三个 ID 为 `None`、roles/permissions 为空元组）；
  - `conversation_metadata` 透传：内容原样保留、**默认值为空**、**不可变**；
  - 三个 ID 恒为 `None`（构造时传入非 `None` **不被允许**或被明确规整为 `None` ——
    两种都可以，但**行为必须确定且被断言**）；
  - 静态断言：字段注解中**不出现** ORM 类型 / Session 类型。

**7. 验收标准**

- [x] 字段集与规格 §9.1 逐一对应，无多余字段。
- [x] 实例不可变（场景 #18 通过）。
- [x] 三个可选 ID 恒为 `None` 且**有注释说明**。
- [x] `shared/` 无越层依赖；架构守卫全绿。

---

### EA-1000-T05：Agent State 契约（`harness/state/agent_state.py`）

**1. 实施目标**

固定图内流转数据的**形状与边界** —— 哪些是外部输入、哪些是节点间流转、哪些是最终输出，
在类型层面就能看出来，不让实现者把中间态误当成输出。

**2. 当前代码现状**

- `backend/src/enterprise_agent/harness/` 下**只有 `__init__.py`**（规格 §2.2 确认）。
  **无 `harness/state/` 目录**。
- `langchain-core` 尚未进入依赖树（T02 落地）。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/harness/state/__init__.py`
- 新增：`backend/src/enterprise_agent/harness/state/agent_state.py`
- 新增：`backend/tests/unit/test_agent_state.py`

**4. 前置依赖**

`EA-1000-T02`（需要 `langchain_core.messages.BaseMessage` 与 `add_messages` reducer）。

**5. 具体实施要求**

- `TypedDict`（**非** Pydantic 模型 —— 规格 §8.3：State 是图内流转数据，不是外部 API 契约），
  字段**恰为**规格 §8.1 的**六个**：

  ```python
  class EnterpriseAgentState(TypedDict):
      tenant_id: str
      user_id: str
      roles: list[str]
      query: str
      messages: Annotated[list[BaseMessage], add_messages]
      final_answer: str
  ```

- **全部字段必填**（`TypedDict` 默认全 required）—— 编译期即暴露「少传了字段」。
- `messages` 使用 `Annotated[list[BaseMessage], add_messages]`：节点只管追加，
  不手工维护列表（避免重复 / 丢失）。
- 身份字段类型用 `str` / `list[str]`：**不传 ORM 对象 / DB Session / 完整用户实体**。
- **模块 docstring 必须写清**：
  1. **「谁能写」**（规格 §8.2）：身份字段只有 `load_context` 写一次，之后只读；
     `query` 只有 `load_context` 写；`final_answer` 由 `generate` 写、`format_answer` 规整。
  2. **「故意不放」的字段清单**（规格 §8.2）：`session_id` / `task_id` / `run_id` /
     `thread_id`（Phase 2）、`conversation_summary`（Phase 3）、`intent` /
     `intent_confidence`（Phase 3）、`retrieved_documents` / `retrieval_metadata`（Phase 5）、
     `tool_calls` / `tool_results`（Phase 4）、`approval_status` / `approval_request_id`（Phase 4）；
     **`iteration_count` 不打算放**（由 LangGraph `recursion_limit` 在框架层管）；
     **`error` 不打算放**（失败用**异常**表达，不写进 State）。
  3. **节点不得原地修改**传入的 state（绕过 reducer 语义，破坏可复现性）。
- **不新增** `harness/context/`、`harness/middleware/`、`harness/knowledge/`、
  `harness/approval/` 等空目录 —— **目录不存在就是「未实现」的诚实表达**（规格 §15.3）。

**6. 测试要求**

- `tests/unit/test_agent_state.py`：
  - **验收 A5**：字段集断言 —— `__annotations__`（含 `Annotated` 包装）**恰为**六个，
    多一个少一个都失败；
  - `messages` 的 reducer 语义：两次追加后长度正确、顺序正确、不重复不丢失；
  - 必填性：缺字段构造 → 类型检查报错（可用 `typing.get_type_hints` 断言 `__required_keys__`）；
  - 断言**不含** `session_id` / `task_id` / `run_id` / `error` / `iteration_count`。

**7. 验收标准**

- [x] 字段集**精确**等于规格 §8.1（验收 A5 达成）。
- [x] `messages` 使用 `add_messages` reducer，累积行为正确。
- [x] 「故意不放」的字段清单与补齐时机写入 docstring。
- [x] 未创建规格 §15.3 点名的空目录。

---

### EA-1000-T06：LLM 集成契约（协议 / 响应类型 / 错误分类）

**1. 实施目标**

定义**供应商无关**的模型调用窄接口与模型侧错误的统一出口 ——
让「模型调用点收敛到一处」这件事有类型层面的保证（规格 §3.5 用户故事 45）。

**2. 当前代码现状**

- `backend/src/enterprise_agent/integration/` 下**只有 `__init__.py`**。
  **无 `integration/llm/` 目录**（规格 §2.2 确认）。
- 统一错误分类 `ErrorCategory` 已有**九个封闭取值**（`shared/enums`）；
  `application/api/exceptions.py` 的 `status_for_category` 已给出
  `UPSTREAM_ERROR → 502` / `RATE_LIMITED → 429` / `TIMEOUT → 504` 的映射。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/integration/llm/__init__.py`
- 新增：`backend/src/enterprise_agent/integration/llm/contracts.py`
- 新增：`backend/src/enterprise_agent/integration/llm/errors.py`
- 新增：`backend/tests/unit/test_llm_contracts.py`

**4. 前置依赖**

无。

**5. 具体实施要求**

- **`ChatModel` 协议**（`contracts.py`）—— **只有一个方法**：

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

  **不加** `bind_tools` / `stream` / `batch` / `aclose`（规格 §15.3：
  「协议只声明当前用到的成员」）。
- **`ChatResponse`**：`content` / `model` / `usage` / `finish_reason`；
  **`TokenUsage`**：`input_tokens` / `output_tokens` / `total_tokens`。
  上游未返回 token 统计时 `usage` 为 `None`（**不是**零值占位）。
- **`LLMError`**（`errors.py`）继承 `shared.exceptions.EnterpriseAgentError`
  （跨层基类，协议无关）。错误码与分类**严格按规格 §12.1 表**：

  | 上游现象 | code | category |
  |---|---|---|
  | 连接失败 / DNS 失败 / 5xx / 4xx / 401 / 403 / 响应体不可解析 | `MODEL_UPSTREAM_ERROR` | `UPSTREAM_ERROR` |
  | HTTP 429 | `MODEL_RATE_LIMITED` | `RATE_LIMITED` |
  | 连接 / 读取超时 | `MODEL_TIMEOUT` | `TIMEOUT` |

- **不回显上游原文**（规格 §12.1 关键取舍）：`message` 是面向调用方的**安全描述**；
  `details` 只放**归一化原因**与 HTTP 状态码，**不放**上游报文、提示词片段、账号信息。
- **`LLMNotConfiguredError`**（同文件）：`EnterpriseAgentError` 子类，
  `code = MODEL_NOT_CONFIGURED`、`category = UPSTREAM_ERROR`；
  表达「模型接入参数未配置」这一**部署形态**（§五**已确认裁决 #1**）。
  Integration 层**不抛 HTTP 语义异常** —— 503 的翻译在 Application 层（T11）。
- **不新增 HTTP 层异常类型**（规格 §12.2）：状态码由既有 `category → status` 映射自动得出
  （502 / 429 / 504），与规格 §11.3 的要求一致。

**6. 测试要求**

- `tests/unit/test_llm_contracts.py`：
  - 协议成员集断言 —— `ChatModel` 的**公开方法恰为一个** `generate`；
  - `ChatResponse` / `TokenUsage` 的字段集与默认值；
  - `LLMError` 的错误码 / 分类逐条断言（对照上表）；
  - **异常文本与 `details` 不含上游报文原文**（构造含敏感片段的假上游报文，断言不出现在
    `str(exc)` 与 `exc.details` 中）；
  - `LLMError` 经 `status_for_exception` 得到的 HTTP 状态码分别为 502 / 429 / 504；
  - `LLMNotConfiguredError` 的 `code = MODEL_NOT_CONFIGURED`、分类 `UPSTREAM_ERROR`，
    且**不含** HTTP 概念（Integration 层不认 HTTP）。

**7. 验收标准**

- [x] `ChatModel` 协议只有 `generate` 一个成员。
- [x] 错误码与分类映射逐条符合规格 §12.1。
- [x] 上游原文不进入异常文本与 `details`。
- [x] 未新增 HTTP 层异常类型；九类错误分类未新增取值。

---

### EA-1000-T07：OpenAI-compatible 模型实现

**1. 实施目标**

用**一个最小 HTTP 实现**把「模型调用」真正跑通 —— 报文、认证、超时、错误归一化
全部落到具体代码，而不是停留在协议层。

**2. 当前代码现状**

- `httpx` 尚未进入生产依赖（T02 落地）；`backend/src/enterprise_agent/integration/`
  下无任何实现。
- `httpx.AsyncClient` 持有连接池，**必须关闭**，否则连接泄漏（规格 §12.3）。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/integration/llm/openai_compatible.py`
- 新增：`backend/tests/unit/test_openai_compatible.py`

**4. 前置依赖**

`EA-1000-T06`（协议与错误类型）、`EA-1000-T03`（端点 / 模型名 / Key / 超时配置）。

**5. 具体实施要求**

- **端点**：`{base_url}/chat/completions`（OpenAI-compatible）；`base_url` 由构造参数注入
  （来自 `Settings.model_base_url`）。
- **客户端**：`httpx.AsyncClient`，**惰性创建** —— 第一次调用时才建，**不在启动期建连**
  （与 Phase 0.5B / 0.5D 的惰性连接纪律一致）。
- **认证**：`Authorization: Bearer {api_key}`。Key 来自 `Settings.model_api_key`（`SecretStr`），
  **绝不进入返回值 / 日志 / State / 异常文本 / 请求体之外的地方**。
- **超时**：单次请求 HTTP 超时 = 调用参数 `timeout_seconds`（不读全局配置，不硬编码）。
- **报文**：OpenAI-compatible `/chat/completions` 形态（`model` + `messages`）。
  消息由 `BaseMessage` 转换为上游形态。
- **输出**：`ChatResponse(content, model, usage, finish_reason)`；
  上游未返回 usage → `usage = None`；上游未返回停止原因 → `finish_reason = None`。
- **错误归一化**（规格 §12.1）：传输层异常 / 非 2xx / 响应体不可解析 → `LLMError`
  `MODEL_UPSTREAM_ERROR`；429 → `MODEL_RATE_LIMITED`；超时 → `MODEL_TIMEOUT`。
  **HTTP 401 / 403 归 `UPSTREAM_ERROR`** —— 凭据失效是**部署问题**，不是调用方问题。
- **未配置态**（§五**已确认裁决 #1**）：`base_url` 或模型名为空时，
  **构造照常成功**（不阻止启动期构图与编译），但实例处于「未配置」状态；
  `generate()` 被调用时抛 `LLMNotConfiguredError`（`EnterpriseAgentError` 子类，
  `code = MODEL_NOT_CONFIGURED`、`category = UPSTREAM_ERROR`）。
  **Integration 层不抛 HTTP 语义的异常** —— 503 的决定权在 Application 层（T11 翻译）。
- **释放能力**：实例暴露 `aclose()`（**不进 `ChatModel` 协议**，避免污染接口 ——
  规格 §12.3 实现提示）；释放责任在装配层（T12）。
- **不做重试**（规格 §10.3：重试涉及幂等与费用，属 Model Manager 范畴，Phase 3）。
- **不引入** `openai` / `langchain-openai` SDK。

**6. 测试要求**

- `tests/unit/test_openai_compatible.py`，**用 `httpx.MockTransport`**（**不用
  `mock.patch` 打桩 HTTP 底层** —— 规格 §14.1 替身纪律）：
  - 请求 URL / 方法 / `Authorization` 头 / 报文结构（`model` 与 `messages`）；
  - 成功响应解析 → `ChatResponse` 各字段正确；
  - 上游未返回 usage → `usage is None`；
  - **超时** → `LLMError` `MODEL_TIMEOUT` / `TIMEOUT`；
  - **429** → `MODEL_RATE_LIMITED` / `RATE_LIMITED`；
  - **5xx / 4xx / 401 / 403** → `MODEL_UPSTREAM_ERROR` / `UPSTREAM_ERROR`；
  - **连接异常 / 响应体非法 JSON / 缺必要字段** → `MODEL_UPSTREAM_ERROR`；
  - **场景 #10**：异常文本、`details`、返回值中**均不含 API Key**；
  - 惰性创建：**未调用时不创建客户端**；`aclose()` 后再次调用会重建（幂等释放）；
  - **未配置态**：`base_url` / 模型名为空 → **构造成功**，`generate()` 抛
    `LLMNotConfiguredError`（`code = MODEL_NOT_CONFIGURED`），且**不发出任何 HTTP 请求**。
- 跑批：本票相关单测 + `tests/unit/test_config_redaction.py`（Key 脱敏）。

**7. 验收标准**

- [x] 请求报文、认证头、超时行为符合规格 §10.4。
- [x] 六类上游现象的分类映射逐条正确。
- [x] API Key 不出现在任何异常文本、返回值与 `details` 中。
- [x] 客户端惰性创建，`aclose()` 可释放。
- [x] 未引入任何厂商 SDK。

> **勾选说明**：本项 6 类现象（传输层异常 / 非 2xx / 响应体不可解析 /
> 429 / 超时 / 401·403）在测试中**逐条有断言且通过**。
> 另补一类此前遗漏的**畸形 `base_url`**（如 `http://[::1`）——
> 它触发的 `httpx.InvalidURL` **不是 `httpx.TransportError` 子类**，
> 现已由 Integration 层**显式捕获**并归一化为 `MODEL_UPSTREAM_ERROR`
> （`reason=invalid_base_url` → **502 `UPSTREAM_ERROR`**），
> 符合规格 §12.1 的「模型调用失败的统一出口」。见验收审计报告问题 **#2**。

---

### EA-1000-T08：图节点与图执行窄接口

**1. 实施目标**

把「跑一次图」抽象成 Engine **只依赖**的窄接口，并把三个节点写成
**可独立测试的纯函数** —— 这是全阶段最好测、也最容易做错的一块。

**2. 当前代码现状**

- `backend/src/enterprise_agent/harness/` 下只有 `__init__.py`，**无 `harness/graph/` 目录**。
- 规格 §2.3 实测：同步节点在 `ainvoke()` 下抛 `TypeError: No synchronous function provided`；
  `context` 必须是 `ainvoke()` 的独立关键字参数；节点内经
  `langgraph.runtime.get_runtime().context` 读取。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/harness/graph/__init__.py`
- 新增：`backend/src/enterprise_agent/harness/graph/contracts.py`
- 新增：`backend/src/enterprise_agent/harness/graph/nodes.py`
- 新增：`backend/tests/unit/test_graph_nodes.py`
- 新增：`backend/tests/unit/test_graph_runner_contract.py`

**4. 前置依赖**

`EA-1000-T05`（State 契约）、`EA-1000-T06`（`ChatModel` 协议）。

**5. 具体实施要求**

- **`GraphRunner` 窄接口**（`contracts.py`）—— **只有两个方法**（规格 §6.3）：
  `compile()` 与 `invoke()`。
  **不加** `resume` / `interrupt` / `astream`（规格 §15.3）。
  协议中**不得出现** `langgraph` 类型（Engine 只依赖协议，见下条）。
- **分层纪律**：**`harness/engine/` 不得 import `langgraph`** ——
  Engine 的单元测试用假 Runner，不跑真图（规格 §6.3 的核心收益）。
  该纪律由架构守卫（层级 / 归属规则）在本票或 T10 落地后守护。
- **三个节点函数**（`nodes.py`），节点名**恰为** `load_context` / `generate` / `format_answer`：

  | 节点 | 输入 | 产出 | 要点 |
  |---|---|---|---|
  | `load_context` | 初始 state | `messages`（首条 system + 首条 user）、`tenant_id` / `user_id` / `roles` / `query` | **模型消息不含 tenant / user / roles**（规格 §9.4、用户故事 40） |
  | `generate` | state | `messages` 追加一条 assistant 消息、`final_answer` | 调用注入的 `ChatModel`；**失败则抛异常**，不写错误态 |
  | `format_answer` | state | `final_answer` 规整 | 去空白；缺省兜底；**保证输出恒为非空字符串** |

- **节点契约**（规格 §7.2）：
  - **必须是 `async def`**；
  - **纯函数式**：入参只有 `state`（+ 构造期注入的依赖），返回值只含**自己更新**的字段；
  - **不原地修改**传入的 state；
  - **不持有请求级可变状态**（不得使用模块级可变容器、不得把请求数据写进闭包变量）——
    这是「图实例跨请求复用」成立的**前提**（规格 §7.3 / §18.3 #4）；
  - **异常原样抛出**：节点内**不得** `try/except` 吞掉异常 ——
    只允许把异常翻译成更具体的异常，**不允许静默继续**（规格 §18.3 #6）；
  - 节点内**不读环境变量 / 不读数据库 / 不读 Redis**。
- **身份字段只由 `load_context` 写一次**，其余节点**不写**（规格 §8.2「谁能写」）。
- **模型名与单次调用超时**由**构造期注入**（`model_name` / `timeout_seconds`）——
  Engine 不感知模型参数（保持规格 §10.1 的构造签名不变）。见 §五**已确认裁决 #2**。

**6. 测试要求**

- `tests/unit/test_graph_nodes.py`（逐节点测，标记 `unit` + `contract`）：
  - `load_context`：消息装配正确（system + user）；**消息内容不含** tenant / user / roles；
    身份字段被写入且只写一次；
  - `generate`：assistant 消息被追加；`final_answer` 被写入；
  - `format_answer`：去空白；空值 → 兜底非空字符串；输出恒非空；
  - **节点不原地修改**传入 state —— 调用前后对传入的 state 断言未被改写；
  - **场景 #15**：节点抛出的自定义异常**原样透出**（不被包装）。
- `tests/unit/test_graph_runner_contract.py`：
  - `GraphRunner` 公开成员**恰为** `compile` 与 `invoke`；
  - 协议签名中**不出现** `langgraph` 类型。
- 假 `ChatModel` 放在 `backend/tests/` 内，**不进生产包**（规格 §14.1 替身纪律）；
  脚本未命中时**显式失败**，不返回空回复。

**7. 验收标准**

- [x] 三个节点的行为与规格 §7.1 表格一致，名称精确匹配。
- [x] 节点全部为 `async def`、不原地修改 state、不持有请求级可变状态、不吞异常。
- [x] 模型消息中**不含**身份标识。
- [x] `GraphRunner` 只有两个成员，Engine 与 `langgraph` **零耦合**。

---

### EA-1000-T09：图构建与 LangGraph Executor

**1. 实施目标**

让图在**启动期**构建并编译，编译产物**跨请求复用**且**并发不串数据** ——
把规格 §7.3 / §7.5 的三条隔离落到实处。

**2. 当前代码现状**

- `harness/graph/` 只有 T08 落地的 `contracts.py` 与 `nodes.py`；
  **无 `builder.py`、无 `executor.py`**。
- `langgraph` 依赖由 T02 引入；架构守卫 SDK 归属表已登记。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/harness/graph/builder.py`
- 新增：`backend/src/enterprise_agent/harness/graph/executor.py`
- 新增：`backend/src/enterprise_agent/harness/graph/errors.py`
- 新增：`backend/tests/unit/test_graph_builder.py`
- 新增：`backend/tests/unit/test_agent_graph_contract.py`（标记 `unit` + `contract`）

**4. 前置依赖**

`EA-1000-T08`（节点与窄接口）、`EA-1000-T02`（`langgraph` 依赖）。

**5. 具体实施要求**

- **图形状**（规格 §7.1）：`START → load_context → generate → format_answer → END`，
  **固定线性、无条件边**。节点名与边定义**集中在 `builder.py`**（规格 §15.3：
  「图的节点与边在 `builder.py` 里集中定义，插入点唯一」）。
- **构图产出未编译图**；**编译**在 `executor.py`（规格 §5.1 的模块职责切分）。
- **`GraphRunner` 实现**：
  - `compile()` —— 编译并持有编译产物；**只执行一次**，重复调用返回同一产物（幂等）；
    编译失败抛异常（**不吞**）；
  - `invoke(state, *, context, config)` —— 每次调用**全新传入**初始 state；
    `context` 必须作为 **`ainvoke()` 的关键字参数**传入（**放 `config` 里不生效** ——
    规格 §13.8 D8#2）；`config` 承载 `recursion_limit`。
- **迭代上限**：`config={"recursion_limit": max_iterations}`（`max_iterations` 由装配层注入）。
  超限时 `langgraph.errors.GraphRecursionError` **在本层翻译**为本项目异常：
  `code = AGENT_MAX_ITERATIONS_EXCEEDED`、`category = VALIDATION_ERROR`（→ HTTP 400）。
  **翻译放在 Executor 而非 Engine** —— Engine 不 import `langgraph`（规格 §6.3）。
- **结果转换**：从返回 state 取 `final_answer`；缺失 / 空 → 固定兜底文案（规格 §10.5 第 4 步）。
- **不接 Checkpointer**（规格 §7.5）：编译时不传 `checkpointer` ——
  本阶段若私自接，会在没有引用表维护、没有 Session 归属的情况下产生
  **无法回收、无法追溯**的状态，比不接更糟。
- **编译产物不持有外部连接** → 本阶段**无释放语义**（将来接 Checkpointer 时归 Runtime 侧）。

**6. 测试要求**

- `tests/unit/test_graph_builder.py`：
  - **场景 #11**：节点集合**恰为** `{load_context, generate, format_answer}`；
    边集合符合固定线性；**无条件边**（本期无条件路由）。
- `tests/unit/test_agent_graph_contract.py`（标记 `unit` + `contract`）：
  - **场景 #12**：一次完整执行产出**非空** `final_answer`，`messages` 内容正确；
  - **场景 #13**：同一编译产物 **5 路并发** `ainvoke` → 各请求的 `context` 与 state **互不干扰**；
  - **场景 #14**：第二次调用**看不到**第一次的 `messages`（无 Checkpointer）；
  - **场景 #16**：`recursion_limit` 超限 → `AGENT_MAX_ITERATIONS_EXCEEDED` /
    `VALIDATION_ERROR`；
  - 节点异常原样透出（经 Executor 不被包装）。
- 假 `ChatModel` 放在 `backend/tests/` 内；**脚本未命中时显式失败**。

**7. 验收标准**

- [x] 节点集合与边集合符合规格 §7.1（场景 #11）。
- [x] 编译产物可跨调用复用；5 路并发不串数据（场景 #13）。
- [x] 无跨调用状态残留（场景 #14）。
- [x] 迭代超限翻译到 `VALIDATION_ERROR` / `AGENT_MAX_ITERATIONS_EXCEEDED`（场景 #16）。
- [x] 未接 Checkpointer；图框架的**执行细节**集中在 `builder.py` 与 `executor.py`，`harness/engine/` 零 `langgraph` import。

> **勾选说明**：本项原文的后半句「Executor 是**唯一** import `langgraph` 的
> Harness 模块」在实施期**已失效** —— `harness/graph/builder.py`（`StateGraph`）、
> `harness/graph/nodes.py`（`get_runtime`）、`harness/state/agent_state.py`
> （`add_messages`）均 import 了 `langgraph`。该口径已在规格开头
> 「实施后的偏差回填」第 3 条**重新界定**为「图框架的**执行细节**集中在
> `builder.py` 与 `executor.py`；`harness/engine/` 零 `langgraph` import」，
> 本项按**重新界定后的口径**核对并勾选（前半句「未接 Checkpointer」
> 有断言守住）。

---

### EA-1000-T10：Agent Engine

**1. 实施目标**

编排一次完整执行 —— 构造初始 state → 调图 → 转换结果 ——
并把**三类执行上限**与**两处异常翻译**收敛到一处。

**2. 当前代码现状**

- `backend/src/enterprise_agent/harness/` 下无 `engine/` 目录。
- 规格 §10.1 已确认 `AgentEngine` 本阶段**只有 `execute`** ——
  `initialize` / `resume` / `cancel` 属阶段性裁剪（无配置快照、无 Checkpointer、无 Task）。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/harness/engine/__init__.py`
- 新增：`backend/src/enterprise_agent/harness/engine/agent_engine.py`
- 新增：`backend/src/enterprise_agent/harness/prompts.py`
- 新增：`backend/src/enterprise_agent/harness/engine/errors.py`
- 新增：`backend/src/enterprise_agent/harness/engine/limits.py`
- 新增：`backend/tests/unit/test_agent_engine.py`

**4. 前置依赖**

`EA-1000-T09`（图执行）、`EA-1000-T06`（协议）、`EA-1000-T04`（`ExecutionContext`）。

**5. 具体实施要求**

- **构造签名严格按规格 §10.1**：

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

- **不实现** `initialize` / `resume` / `cancel`（规格 §10.1）——
  在类 docstring 中写明**为什么**以及**何时补齐**（Phase 2 / Phase 4），并指向 ADR-0026。
- **`ExecutionLimits`**（`limits.py`）：`max_iterations` 与 `execution_timeout_seconds`，
  由装配层从 `Settings` 构造后**注入**（Engine 不读全局配置 —— 规格 §15.3）。
- **`DEFAULT_SYSTEM_PROMPT`**（`harness/prompts.py`）：内置**最小** system prompt，
  **可注入覆盖** —— Engine 每次执行经 `configurable` 通道下发，
  运行期覆盖优先于构图期默认值。
  （同模块的 `DEFAULT_FALLBACK_ANSWER` 是**唯一一份**兜底文案定义，
  图节点与 Engine 共用。）
- **`AgentExecutionResult`**：`answer` / `model` / `usage` / `finish_reason`。
  `answer` **保证非空**；**不放**原始上游报文、异常堆栈、API Key、内部诊断细节。
- **执行流程严格按规格 §10.5 五步**：
  1. 校验 `query` 非空（**空白串** → `ValidationError`，HTTP 400）；
  2. 构造初始 state —— **每次新建容器**（`{tenant_id, user_id, roles, query, messages: []}`），
     **不复用调用方对象、不浅拷贝**（规格 §13.8 D8#5）；
  3. `asyncio.timeout(总超时)` 包裹 `graph_runner.invoke(...)`，
     `config={"recursion_limit": max_iterations}`；
  4. 取 `final_answer`（缺失 / 空 → **固定兜底文案**，不抛错、不返回空串）；
  5. 组装 `AgentExecutionResult` 返回。
- **异常处理**（规格 §12.2，**只两处翻译**）：
  - **总执行超时**：`asyncio.TimeoutError` → `code = AGENT_EXECUTION_TIMEOUT`、
    `category = TIMEOUT`（→ HTTP 504）；
  - **迭代超限**：已由 Executor 翻译（`AGENT_MAX_ITERATIONS_EXCEEDED` / `VALIDATION_ERROR`），
    Engine **原样上抛**；
  - **其余异常原样上抛** —— Engine **不吞、不包装**（§12.2）；
  - **不新增 HTTP 层异常类型**。
- **`harness/engine/` 不得 import `langgraph`**（规格 §6.3）——
  这是「Engine 可用假 Runner 测」的前提，由架构守卫守护。
- **日志纪律**（规格 §12.4）：只记 `request_id`、节点名、模型名、耗时、token 用量、结果状态；
  **不记**完整提示词、完整模型回复、内部路径、异常原文、API Key。

**6. 测试要求**

- `tests/unit/test_agent_engine.py`（用**假 `GraphRunner` + 假 `ChatModel`**，
  替身放 `backend/tests/` 内，不进生产包）：
  - 初始 state 构造正确（字段齐、无调用方对象引用）；
  - **两次调用传入的 state 互不影响**（每次新建）；
  - 结果转换正确（含 `usage is None` 与 `finish_reason is None`）；
  - `answer` 兜底：图返回空 `final_answer` → 固定兜底文案，**非空**；
  - **场景 #16**：`GraphRunner` 抛迭代超限异常 → 原样上抛，分类为 `VALIDATION_ERROR`；
  - **场景 #17**：总超时 → `TIMEOUT` / `AGENT_EXECUTION_TIMEOUT`；
  - 其它异常**原样上抛**（不被包装）；
  - 空白 `query` → `ValidationError`；
  - 结果对象**不含**敏感信息（Key / 堆栈 / 上游报文）。
- `ruff` 与 `mypy` 全绿。

**7. 验收标准**

- [x] `execute` 签名与规格 §10.1 一致；`initialize` / `resume` / `cancel` **不存在**。
- [x] 三类执行上限（迭代 / 单次调用超时 / 总超时）全部生效且可配置。
- [x] 两处翻译之外**无任何包装**。
- [x] `AgentExecutionResult.answer` 恒非空。
- [x] `harness/engine/` **零** `langgraph` import。

> **勾选说明**：三类上限均有生效路径且由 `Settings` 注入（可配置）。
> **下限护栏已补**：本图为固定线性三节点，`recursion_limit` 计的是 super-step 数，
> 实测**最小可用值为 4**。该下界现已**上移到图拓扑**
> （`harness/graph/builder.py::MIN_RECURSION_LIMIT` = 节点数 + 1），
> 并由**装配层在启动期校验** —— `EA_AGENT_MAX_ITERATIONS` 配成 1~3 时
> **启动失败**（而非每个请求都 400）。见验收审计报告问题 **#3**。

> **勾选说明**：`initialize` / `resume` / `cancel` **确不存在**（有断言守住）；
> `execute` 签名的**形状**与规格 §10.1 一致；规格 §10.1 签名中的 `prompt`
> 参数**现已真正生效** —— Engine 每次执行经 `configurable` 通道下发
> system prompt（`harness/graph/contracts.py::SYSTEM_PROMPT_CONFIG_KEY`），
> **运行期覆盖优先于构图期默认值**，自定义 prompt **不再静默失效**。
> 见验收审计报告问题 **#1**。

---

### EA-1000-T11：身份提供方与应用层编排

**1. 实施目标**

让「可信身份由服务端注入」有物理落点，并提供端点可调用的**服务层编排** ——
路由只留「校验 + 编排调用 + 响应转换」三件事（CLAUDE.md §6.1）。

**2. 当前代码现状**

- `backend/src/enterprise_agent/application/iam/` 下只有 `models.py` 与 `repository.py`
  （ORM 与仓储），**无身份抽象**（规格 §2.2 确认）。
- `backend/src/enterprise_agent/application/` 下**无 `services/` 目录**。
- 基线 §5.1 已确认「定义统一的 `IdentityProvider` / `AuthProvider` 接口」。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/application/iam/identity.py`
- 新增：`backend/src/enterprise_agent/application/services/__init__.py`
- 新增：`backend/src/enterprise_agent/application/services/agent_service.py`
- 新增：`backend/tests/unit/test_identity.py`
- 新增：`backend/tests/unit/test_agent_service.py`

**4. 前置依赖**

`EA-1000-T10`（Engine）、`EA-1000-T03`（开发态身份配置）、`EA-1000-T04`（上下文契约）。

**5. 具体实施要求**

- **`IdentityProvider` 协议**（Application 层）：表达「当前请求的可信身份是谁」；
  协议**只声明当前用到的成员**（规格 §13.8 D8#7）。
- **`AuthenticatedIdentity`**：承载 `tenant_id` / `user_id` / `roles` / `permissions`
  （**事实**，不是授权结论 —— 规格 §9.5「Harness 侧对身份的态度是消费，不判定」）。
- **`StaticDevelopmentIdentity`**：从 `Settings` 读固定的 tenant / user / roles。
  **未配置**（`EA_DEV_IDENTITY_*` 全空）→ 抛 `IdentityUnavailableError`
  （Application 层语义异常）→ 接入层转 **503**，**不返回 500**（规格 §13.6）。
- **`AgentService`**（`services/agent_service.py`）编排四步（规格 §11.4）：
  1. 向身份提供方取可信身份；
  2. 组装 `ExecutionContext`（tenant / user / roles / permissions / request_id / metadata；
     **三个 ID 恒为 `None`**）；
  3. 调 `AgentEngine.execute(...)`；
  4. 把 `AgentExecutionResult` 转成响应 dict。
- **服务层不捕获业务异常**（规格 §12.2）—— 统一由接入层错误边界收敛为错误信封。
  **唯一例外**：`LLMNotConfiguredError`（模型接入参数未配置）→ 翻译成既有
  `DependencyUnavailableError`（**503**，理由「模型接入参数未配置」）。
  这条翻译放在 **Application 层**（HTTP 语义归属层），**不新增 HTTP 异常类型** ——
  Integration 层不认 HTTP，503 的决定权不在它那里（§五**已确认裁决 #1**）。
- **服务层不做权限判定**（红线 7：权限校验属 Tool Executor，Phase 4）。
- **路由层不出现任何 Agent 业务逻辑**（CLAUDE.md §6.1）。

**6. 测试要求**

- `tests/unit/test_identity.py`：
  - 静态身份从配置读取正确（tenant / user / roles / permissions）；
  - 未配置 → `IdentityUnavailableError`；
  - 协议成员集断言（不过度抽象）。
- `tests/unit/test_agent_service.py`：
  - 编排顺序正确：身份 → 上下文 → Engine 调用 → 响应 dict；
  - 组装出的 `ExecutionContext` 字段正确，**三个 ID 恒为 `None`**；
  - `metadata` 从入参透传到上下文；
  - 响应 dict 映射正确（`usage` 为 `None` 时**省略该字段**，不返回 `null`）；
  - Engine 抛出的业务异常**不被服务层捕获或改写**；
  - **唯一例外**：`LLMNotConfiguredError` → 翻译为 `DependencyUnavailableError`（503），
    且**其它异常不受影响**（翻译不得扩大捕获范围）。

**7. 验收标准**

- [x] 身份来源**只有**服务端，客户端无从影响。
- [x] 身份未装配 → `IdentityUnavailableError`（接入层 503）。
- [x] 服务层编排四步完整，且不捕获业务异常、不做权限判定。
- [x] `usage` 为 `None` 时响应中**省略**该字段。

---

### EA-1000-T12：接入层装配与生命周期

**1. 实施目标**

让图在**启动期**构建并编译 —— 构图写错在启动时暴露，而不是让第一个用户请求吃一发 500；
并把 Engine 与身份提供方通过**依赖注入**交给路由。

**2. 当前代码现状**

- `backend/src/enterprise_agent/application/api/app.py` 的 lifespan：
  启动期建立资源（PG / Redis）→ 挂 `app.state` → 推进阶段 `SERVING`；
  关闭期推进 `DRAINING` → `stop_all()` → 清空 `app.state` 上的资源引用 → `STOPPED`。
  **无 Agent 相关的装配**。
- `backend/src/enterprise_agent/application/api/deps.py` 现有依赖：
  `get_settings` / `get_request_id` / `get_phase_tracker` / `get_current_phase` /
  `get_health_service` / `get_database_resource` / `get_session_factory` /
  `get_redis_resource` / `get_redis_client`。
  `_resolve_resource` 已实现「**已释放 → 503 / 从未装配 → 500**」的区分口径。
- `infrastructure/lifecycle.py` 的 `ProcessPhaseTracker` 已有 `FAILED` 终态与 `mark_failed()`。

**3. 修改文件或模块范围**

- 修改：`backend/src/enterprise_agent/application/api/app.py`
- 修改：`backend/src/enterprise_agent/application/api/deps.py`
- 新增：`backend/tests/unit/test_agent_assembly.py`

**4. 前置依赖**

`EA-1000-T10`（Engine）、`EA-1000-T11`（身份提供方）、`EA-1000-T07`（具体 `ChatModel` 实现）。

**5. 具体实施要求**

- **启动期装配顺序**（规格 §7.3）：
  1. 构造 `ChatModel` 实现（从 `Settings` 取 base_url / 模型名 / Key / 超时）；
  2. 构图（`builder`）→ 3. `compile()` → 4. 挂 `app.state`（Engine / 编译产物 / 身份提供方）。
- **构图 / 编译失败 → 启动失败**：复用既有 `phase_tracker.mark_failed()` 语义
  （规格 §7.3 第 2 条：与 Phase 0.7 的进程阶段状态机天然契合）；
  错误信息**不含内部路径与凭据**。
- **模型接入参数未配置 → 进程照常启动**（§五**已确认裁决 #1**）：
  构图与编译**不依赖模型连通性**，因此 `EA_MODEL_BASE_URL` / `EA_MODEL_NAME` 为空
  **不构成启动失败**；装配出的 `ChatModel` 在**执行期**判定为「模型未配置」，
  端点据此返回 **503**（与「身份提供方未装配」同语义，**理由文本可区分**）。
  **未配置模型 ≠ 构图错误** —— 两者不得混为一谈。
- **编译产物进程级单例、跨请求复用**；**不接 Checkpointer**。
- **依赖注入新增两个**（`deps.py`），沿用既有 `_resolve_resource` 的口径：
  - `get_agent_engine` —— 取不到 → **装配异常 → 500**（不是 503：那是应用缺陷）；
  - `get_identity_provider` —— 取不到 → `DependencyUnavailableError` → **503**，
    理由文本可区分「身份提供方未装配」（规格 §13.6）。
- **关闭期释放**（规格 §12.3）：释放 `httpx.AsyncClient`（`aclose()`）；
  释放顺序遵循 Phase 0.6 的「**先停接新请求 → 再释放连接**」——
  即在 `DRAINING` 之后、`stop_all()` 前后按既有顺序插入，**不与既有释放顺序冲突**。
- **Engine 用构造注入**，不读全局配置（规格 §15.3）；
  配置来源从进程级换成 `app.*` 表时（Phase 6）**不改 Engine 构造签名**。
- **不引入** MQ / Task / Run / Worker / Checkpointer —— 本阶段 Runtime **零交互**。

**6. 测试要求**

- `tests/unit/test_agent_assembly.py`：
  - 装配成功 → `app.state` 上有 Engine 与编译产物；身份提供方可用；
  - **构图失败 → 启动失败**（阶段 `FAILED`）—— 用注入的坏 builder / 假编译失败触发；
  - 关闭期 `httpx` 客户端被 `aclose()`（用假实现记录调用）；
  - `get_agent_engine` 取不到 → 500 语义；
  - `get_identity_provider` 取不到 → `DependencyUnavailableError`（503）且**理由可区分**。
- 跑批：`tests/unit/test_app_factory.py`（既有装配测试不回归）+
  `tests/integration/api/test_resource_dependency.py` 等既有接入层用例。

**7. 验收标准**

- [x] 图在启动期构建并编译；构图错误导致**启动失败**（验收 A2）。
- [x] 编译产物挂在应用状态上，**跨请求复用**（验收 A3 的一半）。
- [x] 两个新依赖的「503 / 500」区分口径与既有资源一致。
- [x] 关闭期 `httpx` 客户端被释放。
- [x] `runtime/` 目录**零改动**。

> **勾选说明**：实现侧成立 —— `LangGraphExecutor.compile()` 幂等、编译产物挂在
> `app.state` 的引擎上，请求期只 `invoke()` 不重编译。
> **但断言偏弱**：e2e 用例只断言 `app.state.agent_engine` 仍是同一对象
> （该断言恒成立），**未验证「每请求不重新 compile」** ——
> 见验收审计报告问题 **#11**。

---

### EA-1000-T13：HTTP 端点与错误契约

**1. 实施目标**

交付 `POST /api/v1/agent/execute` 的**完整契约** —— 请求体、响应体、错误映射，
一次交付到位，让接入方不必为新端点写分支。

**2. 当前代码现状**

- `backend/src/enterprise_agent/application/api/routers/v1/__init__.py` 只有一条版本信息路由。
- `application/api/errors.py` 已实现统一错误信封：
  `{"error": {code, category, message, request_id, details?}}`；
  `RequestValidationError` → **422**；`EnterpriseAgentError` 家族 → 按 `category` 映射状态码；
  `_details_allowed` 控制 `details` 仅在非生产环境出现。
- `deps.get_request_id` 已就绪（`request_id` 贯穿日志与错误信封）。

**3. 修改文件或模块范围**

- 新增：`backend/src/enterprise_agent/application/api/routers/v1/agent.py`
- 修改：`backend/src/enterprise_agent/application/api/routers/v1/__init__.py`（挂载）
- 新增：`backend/tests/integration/api/test_agent_endpoint.py`

**4. 前置依赖**

`EA-1000-T12`（装配与依赖注入）。

**5. 具体实施要求**

- **端点**：`POST {EA_API_PREFIX}/agent/execute`（默认 `/api/v1/agent/execute`）。
- **请求体**：
  - `query`（必填，字符串）：长度上限 = `EA_AGENT_MAX_QUERY_LENGTH`（默认 4000）；
  - `metadata`（可选）：字符串键值对字典，**有键长与条目数上限**
    （条目数 ≤ 32、键长 ≤ 64、值长 ≤ 512 —— §五**已确认裁决 #3**，**不新增配置项**）；
  - **请求体没有任何身份字段** —— 客户端**连表达身份的字段都没有**，
    从根上杜绝伪造（规格 §11.2）。
  - **多余字段一律忽略**（pydantic `extra="ignore"` —— §五**已确认裁决 #4**）：
    请求体携带 `tenant_id` / `user_id` / `roles` 等字段**不报错、也不生效**，
    不会被误当作身份来源。
- **422 与 400 的判定口径必须分开**（规格 §11.3）：
  - **长度超限 → 422**（pydantic 协议级约束）；
  - **去空白后为空 → 400**（业务校验，由**服务层 / Engine** 抛 `ValidationError`）。
  - ⚠️ **不得**在 pydantic 层把 `query` 先 strip 再判空 —— 那会让空白串落成 422，
    与规格要求的 400 冲突。
- **响应 200**：`{request_id, answer, model, usage?}` ——
  `usage` 为 `None` 时**省略该字段**（不返回 `null` 占位）；
  `answer` 恒非空。
- **错误映射严格按规格 §11.3 表**：

  | 情形 | 状态码 | code | category |
  |---|---|---|---|
  | `query` 缺失 / 类型错 / 超长 | 422 | `VALIDATION_ERROR` | `VALIDATION_ERROR` |
  | `query` 为空白串 | 400 | `VALIDATION_ERROR` | `VALIDATION_ERROR` |
  | 身份提供方未装配 | 503 | `DEPENDENCY_UNAVAILABLE` | `UPSTREAM_ERROR` |
  | 模型接入参数未配置（§五裁决 #1 追加） | 503 | `DEPENDENCY_UNAVAILABLE` | `UPSTREAM_ERROR` |
  | 模型上游失败 | 502 | `MODEL_UPSTREAM_ERROR` | `UPSTREAM_ERROR` |
  | 模型调用超时 | 504 | `MODEL_TIMEOUT` | `TIMEOUT` |
  | 模型被限流 | 429 | `MODEL_RATE_LIMITED` | `RATE_LIMITED` |
  | 图迭代超限 | 400 | `AGENT_MAX_ITERATIONS_EXCEEDED` | `VALIDATION_ERROR` |
  | 总执行超时 | 504 | `AGENT_EXECUTION_TIMEOUT` | `TIMEOUT` |
  | 其它未预期异常 | 500 | `INTERNAL_ERROR` | `INTERNAL_ERROR` |

- **不新增 HTTP 层异常类型** —— 上述状态码全部由既有 `category → status` 映射与
  既有异常类型承载。
- **路由只做三件事**：请求体校验 → 取依赖（`request_id` / 身份提供方 / Engine）→
  调 `AgentService` → 转响应。**无 Agent 业务逻辑**（CLAUDE.md §6.1）。
- **既有路由不受影响**：`/health/live`、`/health/ready`、版本信息路由行为不变。

**6. 测试要求**

- `backend/tests/integration/api/test_agent_endpoint.py`（**进程内 ASGI**，
  复用既有 `tests/_support/asgi.py` 与 `tests/conftest.py` 的 `app` / `make_asgi_client` 夹具）：
  **本票用「假依赖注入」验证路由层映射**（假 Engine / 假身份提供方），
  完整装配下的端到端链路留给 T14 —— 两票**不重复测同一件事**。
  - 200：响应字段齐全，`request_id` 与响应头 `X-Request-ID` 一致；
  - 422：`query` 缺失 / 类型错 / 超长；
  - 400：`query` 全空白；
  - 503：身份提供方未装配，**理由可区分**；
  - 502 / 504 / 429：上游错误映射（用假 Engine 抛出对应异常）；
  - 错误信封**形状**断言（`error.code` / `error.category` / `error.request_id`）；
  - **场景 #21**：`/health/live`、`/health/ready`、版本信息路由行为不变。
- 跑批：`tests/integration/api` 全量（不回归既有接入层契约）。

**7. 验收标准**

- [x] 端点路径与请求体符合规格 §11.1 / §11.2；**请求体无身份字段**。
- [x] 状态码与错误码映射**逐条**符合规格 §11.3（验收 A7）。
- [x] 422 与 400 的判定口径未互相吞掉。
- [x] `usage` 为 `None` 时响应中**省略**该字段。
- [x] 既有探针与版本路由行为不变。

> **勾选说明**：本票 5 项均已达成（§11.1 / §11.2 路径与请求体符合、请求体无身份字段；
> §11.3 全状态码分支 200 / 400 / 422 / 429 / 502 / 503 / 504 各有用例；
> 422 与 400 判定口径分开；`usage` 为 `None` 时省略；探针与版本路由用例存在）。
> **一处契约优先级待明确**：FastAPI 的依赖解析**先于**路由体入参校验，
> 身份提供方未装配时，空白 `query` 返回 **503**（规格 §11.3 该情形要求 400）、
> 超长 `query` 返回 **503**（要求 422）。规格未规定优先级 ——
> 见验收审计报告问题 **#7**。
> 另有**畸形 `base_url`** 场景（审计问题 **#2**）：`httpx.InvalidURL` 逃逸出
> Integration 层统一错误出口 → **500** 而非规格要求的 **502**。

---

### EA-1000-T14：端到端集成测试与安全测试

**1. 实施目标**

在**完整装配**的应用上验收 §14.2 的端到端与安全场景 ——
这是「整条链路真的能跑」的最终证据。

**2. 当前代码现状**

- 既有集成测试资产：`tests/_support/asgi.py`（进程内 ASGI 封装）、
  `tests/conftest.py`（`app` / `make_asgi_client` 夹具）、
  `tests/integration/api/conftest.py`（复用数据库夹具）。
- **无** Agent 相关的集成与安全用例。
- 规格 §14.1 替身纪律：假 `ChatModel` / 假 `GraphRunner` 放 `backend/tests/` 内，
  **不进生产包**；**不用 `mock.patch` 打桩 HTTP 底层**；脚本未命中时**显式失败**。

**3. 修改文件或模块范围**

- 新增：`backend/tests/integration/api/test_agent_e2e.py`
- 新增：`backend/tests/integration/api/test_agent_security.py`
- 可能修改：`backend/tests/conftest.py`（若需提供「带假 ChatModel 的应用」夹具）

**4. 前置依赖**

`EA-1000-T13`。

**5. 具体实施要求**

- **端到端场景**（完整装配 + 假 `ChatModel`）：
  - **场景 #1**：端点正常返回 —— `answer` 非空、`model` 有值、`usage` 正确、
    `request_id` 与响应头一致；
  - **场景 #5**：身份提供方未装配 → **503** + 可区分理由；
  - **模型接入参数未配置 → 503**（§五裁决 #1；理由与「身份未装配」**可区分**）；
  - **场景 #6**：模型上游 500 → **502**；
  - **场景 #7**：模型超时 → **504**；
  - **场景 #8**：模型 429 → **429**；
  - **场景 #13**：同一图实例 **5 路并发** → 各请求的上下文与 state **互不干扰**；
  - **场景 #14**：第二次调用**看不到**第一次的 `messages`（无 Checkpointer）；
  - **场景 #21**：既有探针与版本路由行为不变。
- **安全场景**：
  - **场景 #19**：请求体携带 `tenant_id` / `user_id` / `roles` 等身份字段
    → **不影响服务端身份**（行为确定：字段被忽略或被拒绝，**断言确定的那一种**）；
  - **场景 #10**：API Key **不出现在**响应体、错误信封与**日志**中。
- **日志断言**：需要捕获日志输出（既有 `RequestIdFilter` / 「已记录」标记纪律不改）。
- **报告纪律**（CLAUDE.md §6.4 / 全局偏好）：测试报告必须写明
  **实际跑了什么、结果如何、哪些没跑**；未跑的段**不得**写成「通过」。

**6. 测试要求**

- 本票**只补**完整装配下的端到端与安全用例；
  路由层映射用例在 T13，**不重复**。
- 跑批：`tests/integration/api` 全量。
- 依赖变更已在 T02 触发过一次 `unit` + `integration` 全量；本票之后**只跑**
  与本次改动直接相关的最小充分集。

**7. 验收标准**

- [x] 场景 #1、#5、#6、#7、#8、#10、#13、#14、#19、#21 各有对应用例且通过。
- [x] 请求体中的身份字段**不影响**服务端身份。
- [x] API Key 不出现在响应、错误信封与日志中。
- [x] 测试替身只在 `backend/tests/` 内；未命中脚本时**显式失败**。
- [x] 测试报告如实写明实际跑批范围与结果。

---

### EA-1000-T15：阶段文档与索引同步

**1. 实施目标**

让仓库文档与本阶段的**实际落地**一致 —— 下一个接手的人不需要靠考古来知道
「现在能做什么、配置项有哪些、测试怎么跑」。

**2. 当前代码现状**

- `CLAUDE.md` §7 逐阶段记录已落地内容（最新为 Phase 0.7-01）。
- 规格文档状态仍为「**待实施**」。
- `docs/adr/README.md` 的索引在 T01 已补录 0026。

**3. 修改文件或模块范围**

- 修改：`CLAUDE.md`（§7 追加 Phase 1.0 落地说明）
- 修改：`docs/development/phase-1.0-agent-runtime-core.md`（状态更新）
- 修改（本票，视 T01 结果）：`docs/adr/README.md`（若 T01 已更新则**不重复改**）

**4. 前置依赖**

`EA-1000-T01` ~ `EA-1000-T14` 全部。

**5. 具体实施要求**

- `CLAUDE.md` §7 追加段落，含：**新增模块清单**、**配置项清单**（10 项）、
  **依赖变更**、**测试资产**、**跑批纪律**、**明确未落地的内容**
  （Session / Task / SSE / Tool / MCP / RAG / Checkpointer / LLM Gateway）。
- 规格文档状态由「待实施」更新为「已实施」，并回填**实际落地与规格的偏差**（若有）。
- **复核验收 A10**：`runtime/` 目录在本阶段**零改动**（diff 核对）。
- **复核验收 A14**：`uv run ruff check .` 与 `uv run mypy` 全绿。

**6. 测试要求**

- 无新增测试；验收以**文档审查 + 静态检查**为准。

**7. 验收标准**

- [x] `CLAUDE.md` §7 已追加本阶段落地说明，含配置项与未落地内容清单。
- [x] 规格文档状态已更新。
- [x] `runtime/` 零改动（diff 核对通过）。
- [x] `ruff` 与 `mypy` 全绿。

> **勾选说明**：`CLAUDE.md` §7 段落已追加、规格状态已更新为「已实施」、
> `runtime/` 目录 diff 为空；`ruff check .` 与 `mypy` 在 Phase 1.0 验收时点全绿
> （见验收审计报告 §4.1）。

---

## 五、已确认裁决（规格留白处）

以下四处**规格未定义或表述存在张力**。拆分阶段各给出一个**默认裁决**，
**已由用户于 2026-12-04 逐条确认**（采纳默认裁决），相关票**不再等待**，按下列结论实施。

> 这四条裁决同时是 **ADR-0026 必须留痕的内容**（见 T01 §5）——
> 它们都是「规格未明说、但实现者必须二选一」的分叉点。

| # | 议题 | 规格位置 | 裁决（**已确认**） | 影响票 |
|---|---|---|---|---|
| 1 | **模型接入参数未配置时，进程是否还能启动？** | §13.7 写「`EA_MODEL_BASE_URL` 空 = 未配置 → 模型不可用」；§7.3 要求「启动期构图编译」；A2 要求「构图错误导致启动失败」 | **进程能启动**。启动期构图**不依赖模型连通性**（构图不需要真的调模型）→ 构图与编译照常在启动期完成；端点在执行时因模型未配置而返回 **503**（与「身份提供方未装配」同语义、同理由可区分）。**不做**「未配模型即拒绝启动」—— 那会让开发环境不配模型就起不来进程。 | T03、T12、T13 |
| 2 | **模型名与单次调用超时由谁传给节点？** | §10.3 说 `model` / `timeout_seconds` 是**调用参数**、「上限由 Engine 统一管理」；但 §10.1 的 `AgentEngine.__init__` **没有**模型参数；§7.4 又说超时由「ChatModel 实现内部」承载 | **构造期注入到节点**（节点持有 `model_name` / `timeout_seconds`），`ChatModel.generate` 仍按协议接收这两个参数；**Engine 不感知模型参数**（保持 §10.1 构造签名不变）。§10.3 的「Engine 统一管理」解释为「Engine 统一管理**执行**上限（迭代 / 总超时）」。 | T07、T08、T10 |
| 3 | **`metadata` 的键长与条目数上限具体取值** | §11.2 只说「键长与条目数有上限」，**未给数值** | 固定为：条目数 ≤ 32、键长 ≤ 64、值长 ≤ 512；**不新增配置项**（固定常量，写在请求模型的校验里）。 | T13 |
| 4 | **请求体携带多余字段时是忽略还是拒绝？** | §14.1 写「pydantic 多余字段**忽略或拒绝** —— 断言行为确定」 | **忽略**（pydantic 默认 `extra="ignore"`）—— 场景 #19 因此表现为「字段被忽略，服务端身份不受影响」；携带身份字段的请求**不会**得到 422。 | T13、T14 |

---

## 六、全票通用约束

1. **范围硬约束**（规格 §15）：不得实现 Session 持久化、Task 异步任务、SSE、Tool Registry、
   MCP、RAG、多 Agent、Checkpointer 持久化、LLM Gateway / 模型路由、意图识别与条件路由、
   上下文压缩与 Token 预算、IAM 登录、配置快照发布流程。**不提前实现**，
   也**不建空目录**当占位。
2. **分层硬约束**（规格 §5.2 / §5.3）：本阶段生产代码只落 `harness/` / `integration/` /
   `application/` / `shared/`；**`runtime/` 目录零改动**；**Harness 不 import `runtime`**；
   `harness/engine/` **不 import `langgraph`**；`shared/` 不越层依赖。
3. **依赖硬约束**（规格 §13.2）：不引入 `openai` / `langchain-openai`；
   不直接使用 `httpx2`；新增第三方 SDK **先登记**架构守卫 SDK 归属表。
4. **代码风格硬约束**：生产代码**标识符一律英文**（含模块级常量 —— 架构守卫规则九）；
   测试代码可用中文标识符（沿用 `pyproject.toml` 的 `per-file-ignores`）；
   注释默认中文，跟随所在模块既有风格。
5. **配置硬约束**（架构守卫规则七 + ADR-0020 D6）：生产代码**不得直读环境变量**；
   新增配置一律进 `Settings`（`EA_*` 前缀），并同步 `.env.example`。
6. **异常硬约束**（规格 §12.2）：统一收敛到既有错误信封；**不新增 HTTP 层异常类型**；
  **不新增**九类错误分类；错误信息**不含**内部路径、堆栈、API Key、上游原始报文。
7. **安全硬约束**（红线 11 / 14）：API Key 用 `SecretStr` 承载，
   不出现在日志、异常、State、模型请求体之外的任何地方。
8. **日志硬约束**（规格 §12.4）：不记完整提示词、完整模型回复、异常原文。
9. **测试纪律**（CLAUDE.md §6.4 + 全局偏好）：
   - 每票**只跑**与本次改动直接相关的**最小充分测试集**；
   - **依赖变更**（T02）例外，按规格 §14.3 跑 `unit` + `integration` **全量**；
   - 报告写明**实际跑了什么、结果如何、哪些没跑**；未跑的段**不得**写成「通过」。
10. **替身纪律**（规格 §14.1）：假 `ChatModel` / 假 `GraphRunner` 放 `backend/tests/` 内，
    **不进生产包**；**不用 `mock.patch` 打桩 HTTP 底层**（用 `httpx.MockTransport`）；
    脚本未命中时**显式失败**，不返回空回复。
11. **票据纪律**：本阶段**不新增 GitHub Issue**（沿用 Phase 0.7-01 做法）；
    票面全文以本页为准，可直接进入 TDD。**完成本拆分后停止，不自动执行 `/implement`**。
