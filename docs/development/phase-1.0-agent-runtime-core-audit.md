# Phase 1.0 —— Agent Runtime Core 模块级验收审计报告

> 审查对象：Phase 1.0「Agent Runtime Core」（ADR-0026）实现。
> 审查基线：`main`（`32866c4`）→ `7a25c4c`，单提交，56 文件 / +10093 行。
> 审查日期：2026-12-04
> 审查结论：**`PASS WITH ISSUES`** —— A1–A14 全部达成，**无阻断项**；3 项重要问题 + 17 项次要问题待处理。
> 关联文档：[Phase 1.0 规格](./phase-1.0-agent-runtime-core.md) · [Phase 1.0 票面](./phase-1.0-agent-runtime-core-tickets.md) · [ADR-0026](../adr/0026-agent-core-runtime-phase-1.0.md)
> 性质：本文是**审查记录**，不是规范。规范以规格 + ADR-0026 + `CLAUDE.md` 为准；本文与它们冲突时以它们为准。

---

## 1. 审查依据与方法

### 1.1 依据

| 类别 | 文件 |
|---|---|
| 规格 | `docs/development/phase-1.0-agent-runtime-core.md`（§1–§18） |
| 票面 | `docs/development/phase-1.0-agent-runtime-core-tickets.md`（EA-1000-T01 ~ T15） |
| 决策留痕 | `docs/adr/0026-agent-core-runtime-phase-1.0.md` |
| 架构红线 | `CLAUDE.md` §3 / §4 / §5 / §6；`Enterprise Agent V2.0 架构与实现设计文档.md` |
| 自定义规范 | `.claude/skills/enterprise-architecture/`、`enterprise-backend-testing/`、`agent-runtime-development/` |

### 1.2 方法

三轴并行审查 + 独立实证核验，三轴结论一致、无冲突：

| 轴 | 关注 | 方法 |
|---|---|---|
| **Standards** | 是否符合本仓库已文档化的编码与架构规范 | 逐条比对 `CLAUDE.md` 硬性条款 + Fowler 坏味道基线 |
| **Spec** | 是否忠实实现规格与票面 | 逐条核对 A1–A14 与 15 张票的验收标准 |
| **技术正确性** | LangGraph / State / 生命周期 / 上下文 / 异常 / 并发的真实缺陷 | 逐行审查 + 实测复现 |

**独立实证**：审查方另行执行了真实网络端到端验证、并发隔离实测、配置边界实测与错误路径复现（见 §4），这些证据不属于任一子代理，独立于它们的结论。

### 1.3 变更范围

生产代码新增落在四个层次，**`runtime/` 目录零改动**：

| 层次 | 新增模块 |
|---|---|
| Harness | `harness/state/` `harness/graph/` `harness/engine/` |
| Integration | `integration/llm/` |
| Application | `application/services/agent_service.py` `application/api/routers/v1/agent.py` `application/iam/identity.py` |
| Shared / Infrastructure | `shared/execution_context.py` `infrastructure/config/settings.py`（+10 项配置） |

---

## 2. 最终结论

# `PASS WITH ISSUES`

- **核心功能达成**：A1–A14 十四条验收标准全部通过，可进入下一模块。
- **无阻断项**：不存在未满足的验收标准，也不存在阻断性问题缺陷。
- **存在需记录的问题**：3 项重要（均为「契约 / 文档 / 测试宣称了实现不具备的能力」这一类错配）、17 项次要（以文档回填与一致性为主）。

---

## 3. Tickets 验收结果

| 票号 | 标题 | 结论 | 关键证据 / 未满足项 |
|---|---|---|---|
| T01 | 决策留痕 ADR-0026 | **部分满足** | ADR 五条决策齐全、`docs/adr/README.md` 索引已补录；但规格 §偏差回填称「六处偏差已在 ADR-0026 留痕」**不成立** → 问题 #12 |
| T02 | 依赖引入 + SDK 归属登记 + LangGraph 行为基线 | **满足** | `langgraph 1.2.25` / `langchain-core 1.9.0` / `httpx` 生产依赖；归属表 3 项 + 断言（`test_architecture_imports.py:1907`）；6 条行为基线（同步节点一条按**实测**断言，偏差已留痕） |
| T03 | 进程配置扩展 10 项 + 生产护栏 + `.env.example` 同步 | **部分满足** | 10 项齐备；production 配开发态身份**实测拒绝启动**且点名变量名；Key 三形态无明文；模板↔模型双向守护覆盖 39 项。`model_api_key` 类型与 §13.7 表不符 → 问题 #18 |
| T04 | 执行上下文契约 | **满足** | 9 字段恰为 §9.1；frozen；`conversation_metadata` 冻结为 `MappingProxyType`；三个 ID 恒 `None` 有断言；无 ORM / Session 类型 |
| T05 | Agent State 契约 | **满足** | 字段集精确 = 6（A5）；`add_messages` reducer 累积正确；禁止字段有断言；未建规格点名的空目录 |
| T06 | LLM 集成契约与错误分类 | **满足** | `ChatModel` 公开成员恰一个 `generate`；错误码与分类逐条符合 §12.1；九类封闭未新增取值；上游原文不入异常文本与 `details` |
| T07 | OpenAI-compatible 模型实现 | **部分满足** | 报文 / 认证头 / 超时 / 六类上游现象分类 / Key 不外泄 / 惰性建连 / `aclose()` 均符合；但 `httpx.InvalidURL` 未归一化 → 问题 #2 |
| T08 | 图节点与图执行窄接口 | **满足** | 三节点名精确、`async def`、不就地改 state、不吞异常、模型消息不含身份；`GraphRunner` 仅两成员且签名不含 langgraph 类型 |
| T09 | 图构建与 LangGraph Executor | **满足** | 固定线性三节点图；编译幂等且在启动期完成；5 路并发不串；`GraphRecursionError` 翻译正确；不接 Checkpointer |
| T10 | Agent Engine | **部分满足** | `execute` 签名符合 §10.1；无 `initialize`/`resume`/`cancel`；三类上限生效可配；`answer` 恒非空；engine 零 langgraph import。但 `prompt` 是死参数 → 问题 #1 |
| T11 | 身份提供方与应用层编排 | **满足** | 身份只来自服务端；未装配 → 503；服务层四步完整；只捕 `LLMNotConfiguredError`（不误伤真实上游失败）；不做权限判定；`usage` 为 `None` 时省略字段 |
| T12 | 接入层装配与生命周期 | **满足** | 启动期构图编译；构图失败 → 阶段 `FAILED` → 启动失败；编译产物跨请求复用；503 / 500 语义可区分；关闭期释放 HTTP 客户端且释放失败不影响退出 |
| T13 | HTTP 端点与错误契约 | **满足** | 路径与请求体符合 §11.1–11.2；无身份字段；§11.3 全状态码分支有用例（200 / 400 / 422 / 429 / 502 / 503 / 504）；422 与 400 不互吞；`usage` 为 `None` 时省略 |
| T14 | 端到端集成测试与安全测试 | **满足** | 场景 #1/#5/#6/#7/#8/#10/#13/#14/#19/#21 各有用例；身份字段不影响服务端身份；Key 不入响应 / 信封 / 日志 / 启动期摘要 / 请求体；替身只在 `tests/` 内且未命中显式失败 |
| T15 | 阶段文档与索引同步 | **部分满足** | `CLAUDE.md` §7 段落已追加、规格状态已回写、静态检查全绿；但 `CLAUDE.md` §11 段末未回填 → 问题 #14 |

**统计**：完全满足 10 票，部分满足 5 票，未满足 0 票。

### 3.1 Scope creep 检查

**结论：未发现越界实现。** 规格 §15「明确不在本阶段范围内」的 18 项全部守住：

- `runtime/` 目录 diff **为空**（A10 达成）；
- 无 Session / Task / Run / Worker / Lease / MQ / SSE / Outbox / AgentEvent / Tool Registry / 工具权限 / MCP / RAG / 知识库 / 意图识别 / 条件边 / 上下文压缩 / Token 预算 / Middleware / Model 路由 / ConfigSnapshot / RuntimeExecutionContext / IAM 登录 / 凭据解析 / Langfuse 的任何代码；
- 未建空目录（`harness/context|middleware|knowledge|approval` 均不存在，有断言守住）；
- 未引入厂商 SDK（`openai` / `langchain-openai` / `httpx2` 无直接依赖与 import）；
- 未启用 LangSmith 追踪；
- 依赖面（+3 生产依赖）与配置面（29 → 39）与 ADR-0026 D3 逐项对应。

唯一「超出票面文件清单」的项是 `harness/graph/errors.py`（问题 #19），属必要补充而非能力越界。

---

## 4. 测试结果

### 4.1 实际执行的测试

| 范围 | 命令 | 结果 |
|---|---|---|
| 单元测试 | `uv run pytest tests/unit -q` | **1076 passed / 4 skipped** |
| 集成测试 | `uv run pytest tests/integration -q` | **1196 passed / 3 skipped** |
| 静态检查 | `uv run ruff check .` | All checks passed |
| 类型检查 | `uv run mypy` | Success: no issues found in 202 source files |

**跳过原因（非失败）**：4 个跳过均为 `runtime.*` 表缺 IN 形式 CHECK 约束；3 个跳过均为 `test_dev_reset.py` 需要 `EA_TEST_ALLOW_DESTRUCTIVE=1`（未授权破坏性脚本）。

### 4.2 审查方补充的实证验证（不属于既有测试资产）

| 验证 | 方法 | 结果 |
|---|---|---|
| **真实网络端到端全链路** | 本地真实 TCP 上的 OpenAI-compatible 上游服务 + 真实 `httpx` + 真实 LangGraph + 真实 FastAPI | **HTTP 200**；响应体 `{request_id, answer, model, usage}` **精确符合契约**；上游收到正确的 `system` + `user` 两条消息、正确的 `model`、正确的 `Authorization: Bearer …`；**API Key 未出现在响应体**；5 路并发全 200，上游收到 6 次调用 |
| **编译图并发隔离** | 10 路并发 `ainvoke` 同一编译产物 | 各自 `messages` 独立，无串扰 |
| **`recursion_limit` 边界** | 逐步下调至 1/2/3/4/5 | **最小可用值为 4**；≤3 全部触发 `GraphRecursionError` → 问题 #3 的直接证据 |
| **畸形 `base_url`** | `EA_MODEL_BASE_URL="http://[::1"` | 裸抛 `httpx.InvalidURL: Invalid port: ':1'` → 问题 #2 的直接证据 |
| **依赖解析优先级** | 身份未装配时分别提交空白 / 超长 `query` | 均返回 **503** → 问题 #7 的直接证据 |

### 4.3 覆盖率

新模块：`harness/` 各模块 **100%**；`agent_state.py` 86%；`openai_compatible.py` 91%。

### 4.4 未跑

| 未跑项 | 原因 |
|---|---|
| load 压测 | 仓库内无 `load` 标记用例 |
| e2e 标记独立套件 | 仓库内无 `e2e` 标记用例（端到端用例走 `integration` 标记，已跑） |
| 真实上游模型调用 | 无凭据；已用本地真实 TCP 替身上游覆盖同一传输层路径 |
| `EA_TEST_ALLOW_DESTRUCTIVE=1` 的破坏性脚本 | 未授权 |

### 4.5 已知覆盖缺口

`httpx` 传输层全程使用 `httpx.MockTransport`（**不打桩 HTTP 底层**，符合替身纪律），但**真实连接失败 / 真实超时路径无用例** —— 这正是问题 #2 的漏网处。审查方已用真实 TCP 上游补验该链路。

---

## 5. 问题清单

### 5.1 重要（3 项）

> 三项的共同特征：**契约、文档或测试宣称了实现不具备的能力**，且失败时静默无告警。

#### #1 `AgentEngine(prompt=…)` 是死参数 —— 覆盖 system prompt 静默失效

- **位置**：`harness/engine/agent_engine.py:88`（构造参数）、`:103`（`self._prompt = prompt`）；生效路径在 `application/api/app.py:117` → `build_state_graph(system_prompt=…)`
- **原因**：`self._prompt` 被赋值后**从未被读取**（全仓库 `_prompt` 仅此一处赋值）。真正生效的 system prompt 由 `assemble_agent_runtime` 单独传给 `build_state_graph`，而图在装配期已固化。装配层恰好把同一个 `DEFAULT_SYSTEM_PROMPT` 同时喂给两处，缺陷因此**潜伏**。
- **影响**：任何调用方自定义 Engine 的 prompt **完全无效且无任何警告**；`harness/engine/prompts.py:9` 的 docstring 承诺「默认提示词 + **可注入覆盖**」；`tests/unit/test_agent_engine.py:134`（用例名「默认提示词可注入覆盖」）**根本没有传 `prompt` 参数**，只断言构造成功 —— 测试名与断言不符，测不出该问题。规格偏差回填 #6 只豁免了 `chat_model`，**未豁免 `prompt`** → 这是一条**未被记录的偏差**。
- **建议**：二选一 ——（a）让 Engine 把 `prompt` 下发给图执行入口，并补一条断言「自定义 prompt 出现在 system 消息里」的用例；（b）从 Engine 签名移除该参数，并在规格 / ADR-0026 中显式记为阶段性裁剪。

#### #2 `httpx.InvalidURL` 逃逸 Integration 层统一错误出口

- **位置**：`integration/llm/openai_compatible.py:174-191`
- **原因**：异常处理只捕获 `httpx.TimeoutException` 与 `httpx.TransportError`；实测 `httpx.InvalidURL.__mro__ = (InvalidURL, Exception, BaseException, object)` —— **不是 `TransportError` 子类**，故从 `generate()` 逃逸。
- **影响**：`EA_MODEL_BASE_URL` 配成畸形值时 → `UnhandledExceptionMiddleware` → **HTTP 500 `INTERNAL_ERROR`**，并打印完整 traceback（栈中含内部 URL），而非规格 §12.1 要求的 502 `UPSTREAM_ERROR`。违反 §12.1「模型调用失败的统一出口」。
- **建议**：显式归入 `LLMUpstreamError`（`details.reason=invalid_base_url`），或补 `except httpx.HTTPError` 兜底；并补一条用例（真实畸形 URL 而非 MockTransport 替身）。

#### #3 `EA_AGENT_MAX_ITERATIONS` 下界过松，且超限被误分类为「调用方错误」

- **位置**：`infrastructure/config/settings.py:713`（`ge=1`）；`harness/graph/errors.py:27`（`category = VALIDATION_ERROR`）
- **原因**：LangGraph 的 `recursion_limit` 计的是 **super-step 数**。本图拓扑为 `START → load_context → generate → format_answer → END`，**实测最少需要 `recursion_limit=4`**；配成 1 / 2 / 3 时每个正常请求都会触发 `GraphRecursionError`。而 `settings.py` 只约束 `ge=1`，**无与图节点数相关的下限**；配置测试 `test_settings.py:623` 的样例值恰好就是 `"3"`。
- **影响**：运维把值设成 1~3 时，**所有请求恒 400**，文案是「请简化请求后重试」—— 把**部署配置错误**误报为调用方问题。更进一步：本图是**固定线性无环**的，Phase 1 内 `recursion_limit` **不可能**被用户请求复杂度触发，因此 `AGENT_MAX_ITERATIONS_EXCEEDED` → 400 `VALIDATION_ERROR` 实质上**恒为误分类**。
- **建议**：（a）约束改为 `ge=4`，或按节点数推导并加启动期校验；（b）错误分类改为 500 / `INTERNAL_ERROR`，或保留 400 但文案改为「服务端执行预算配置不足」。

### 5.2 次要（17 项）

| # | 位置 | 问题 · 建议 |
|---|---|---|
| #4 | `integration/llm/openai_compatible.py:43` | `logger` 定义后**从未使用** → Integration 层零日志。上游失败的归一化 `reason` / `status_code` 只在 `application/api/errors.py:179` 以 **debug** 级记录 → **生产默认 INFO 下运维只看到 `MODEL_UPSTREAM_ERROR`，无法区分 401 / 429 / 500**。建议记一条 warning（只记归一化 reason + status_code，不记报文与 Key） |
| #5 | `harness/graph/executor.py:92` vs `:109` | docstring 称「浅拷贝调用方的对象不够，容器必须是新的」，实现却正是 `dict(state)` **浅拷贝**，`messages` / `roles` 列表与调用方共享。实测**当前无污染**（依赖 LangGraph channel copy 与 `add_messages` 返回新列表），但注释承诺的强度高于实现 —— 未来任一节点就地修改列表即污染调用方。建议真正新建容器，或改注释并写明「依赖 LangGraph channel copy 语义」的依据 |
| #6 | `harness/graph/nodes.py:89` 与 `harness/engine/agent_engine.py:58` | `DEFAULT_FALLBACK_ANSWER` **两份独立定义**（字面量相同、对象独立），而 `agent_engine.py:56-57` 的注释称二者「与图节点的兜底文案**同一份**」—— **事实不成立**，任一侧改动即静默漂移。建议 Engine 从 `harness.graph.nodes` 导入，或把常量上移到中立位置 |
| #7 | `application/api/routers/v1/agent.py` + `application/api/deps.py` | FastAPI 的**依赖解析先于路由体入参校验**：身份提供方未装配时，空白 `query` 返回 **503**（规格 §11.3 要求 400）、超长 `query` 返回 **503**（要求 422）。规格未规定优先级，但契约表按「情形」列举，实际结果依赖部署形态。建议在路由层前置空白判定，或在规格中显式写明「依赖不可用优先于入参校验」 |
| #8 | `harness/graph/nodes.py:152-157` | 节点日志文案残缺（`「耗时后 token=%s」` 后**没有任何耗时值**），且缺规格 §12.4 要求的**节点名**与**结果状态**。建议改为实测毫秒数并补齐字段 |
| #9 | `harness/graph/contracts.py:37` | `CompiledGraph = object` → 编译产物类型信息全丢，`executor.py:108` 与多处测试需 `# type: ignore`。协议层「不出现图框架类型」的意图正确，但代价是调用方完全无法类型安全地使用产物。建议改用最小 `Protocol`（`ainvoke` / `get_graph`） |
| #10 | `shared/execution_context.py:87-89` | `session_id` / `task_id` / `run_id` 被 `object.__setattr__` **静默置 `None`**（规格 §9.2 的阶段性裁剪）。Phase 2 的 Runtime 需要 `run_id`，届时必须改这个类 —— 「传了也被静默丢弃」对将来不友好。建议改为一处显式开关，或丢弃时 warning |
| #11 | `tests/integration/api/test_agent_e2e.py:266-278` | 「编译产物跨请求复用」是**空断言** —— 只断言 `应用.state.agent_engine is 第一次引擎`（该对象恒成立，`app.state` 不按请求重绑），**未验证「每请求不重新 compile」**这一验收点。建议断言 `executor.compiled_graph` 身份不变或 `compile()` 调用次数为 1 |
| #12 | 规格 §偏差回填 结尾 vs ADR-0026 | 规格称「上述偏差……**且已在 ADR-0026 中留痕**」，实测 ADR-0026 **无任何偏差章节**（仅 D1~D5 + 四条已确认裁决）。建议在 ADR 新增「实施期偏差与追溯」小节，或改写该句 |
| #13 | 规格 §2.3 表 / §7.2 / §13.8 D8#1 | 三处**正文**仍断言「同步节点在 `ainvoke()` 下抛 `TypeError`」，与文件开头偏差回填 #1（实测 `langgraph 1.2.25` 会卸载到线程池、正常返回）及 `tests/unit/test_langgraph_contract.py:159` 的实测断言**自相矛盾**。建议就地加一句指向偏差回填 #1 |
| #14 | `CLAUDE.md:794` | 仍写「langgraph / langchain-core …… 按模块接入逐个落地」「**业务代码（Runtime / Harness / 业务路由）尚未落地**」—— 与本次落地不符。建议回填该段 |
| #15 | `docs/api/http-error-envelope.md` | 未收录本次新增的 6 个稳定错误码（`MODEL_UPSTREAM_ERROR` / `MODEL_RATE_LIMITED` / `MODEL_TIMEOUT` / `MODEL_NOT_CONFIGURED` / `AGENT_EXECUTION_TIMEOUT` / `AGENT_MAX_ITERATIONS_EXCEEDED`），而该文档明确要求「调用方按 `code` 分支」。建议补码表 |
| #16 | `docs/development/phase-1.0-agent-runtime-core-tickets.md` | 69 项验收清单全部仍为 `- [ ]`，与票一览表的 ✅ 已完成 并存。建议补勾或注明勾选口径 |
| #17 | `application/api/routers/v1/agent.py:123` | `request: Request` **死参数**（`request_id` 走 `get_request_id` 依赖）。ruff 未启用 ARG 规则故不报错。建议删除 |
| #18 | `infrastructure/config/settings.py:709` | `model_api_key: SecretStr \| None = None`，规格 §13.7 表格与 T03 表格写的是 `SecretStr`（默认空）。行为差异：未配置时 `redacted()["model_api_key"]` 为 `None` 而非 `***`。建议在规格表下补注实现类型，或统一改回 `SecretStr` |
| #19 | `harness/graph/errors.py`（整文件） | 该模块**不在 T09 的文件范围**内，也不在规格 §5.1 模块清单里 —— `AgentMaxIterationsExceededError` 被安置到规格与票面都未预告的新文件。建议在 T09 / §5.1 补录，或并入 `executor.py` |
| #20 | `tests/unit/test_graph_builder.py`、`tests/unit/test_agent_graph_contract.py` | 测试经**私有属性** `执行器._graph` 取图改图，绕开公开的 `compiled_graph` 属性与 `GraphRunner` 协议 —— 私有属性重构即测试全红。建议补公开访问器并只经公开面操作 |

### 5.3 判断题（坏味道基线，非硬性违规）

> 仓库已文档化的标准优先于基线；以下均为启发式判断。

| 坏味道 | 位置 | 说明 |
|---|---|---|
| Primitive Obsession + Duplicated Code | `nodes.py:186-190`（写）→ `agent_state.py:145-147`（读）→ `agent_service.py:122-126`（再写） | usage 字典形态三处重复，中间把 `TokenUsage` 降级成裸 dict 再解析回来。属规格偏差 #2 的既定设计，代价是三处字面量需同步 |
| Shotgun Surgery | `app.py:121` / `:130` + `executor.py:105` | 迭代上限同一事实三处表达。当前取值同源故未分叉，改上限需同时确认两处构造参数 |
| Speculative Generality | `agent_engine.py:88` | `prompt` 参数（同时也是问题 #1） |
| Refused Bequest（弱化） | `integration/llm/contracts.py:26`、`harness/graph/nodes.py:36` | Integration 层协议签名直接暴露 `langchain_core.BaseMessage`，SDK 差异未被 Integration 收敛，Harness 与 LangChain 耦合。ADR-0026 D3 与偏差回填 #3 已显式提出并给出理由，**程序上合规**，但与 §3「Integration Layer：屏蔽外部协议和 SDK 差异」仍有张力，建议在 Phase 3 引入自有消息类型时一并收敛 |

---

## 6. 验收标准逐条核对（A1–A14）

| 编号 | 标准 | 结论 | 证据 |
|---|---|---|---|
| A1 | `POST /api/v1/agent/execute` 能返回一次完整的模型答复 | ✅ | 集成测试通过；审查方真实 TCP 上游复验 200 且响应体精确符合契约 |
| A2 | 图在**启动期**构建并编译；构图错误导致**启动失败** | ✅ | `test_agent_assembly.py:143`；阶段 `FAILED` 终态 |
| A3 | 编译产物**跨请求复用**且并发不串数据 | ✅（附 #11） | `test_agent_e2e.py:233` 5 路并发 + `test_agent_graph_contract.py:102`；审查方 10 路并发复验。**但复用断言本身是空断言 → #11** |
| A4 | `ExecutionContext` 不可变；身份**全部**来自服务端；请求体无身份字段 | ✅ | `test_execution_context.py` 15 项；`extra="ignore"`；`roles` / `permissions` 无任何客户端可控路径 |
| A5 | `EnterpriseAgentState` 只含 §8.1 列出的字段 | ✅ | `test_agent_state.py:32,44` 字段集精确 = 6 |
| A6 | 三类执行上限全部生效并可配置 | ✅（附 #3） | 迭代 / 单次模型超时 / 总超时各有超限路径用例。**下限护栏缺失 → #3** |
| A7 | 全部异常统一收敛到既有错误信封，状态码映射符合 §11.3 | ✅（附 #2、#7） | §11.3 全状态码分支有用例。**畸形 base_url → 500 → #2；依赖优先级 → #7** |
| A8 | API Key 不出现在日志 / 错误 / 响应 / State 中 | ✅ | `test_agent_security.py` 7 项 + `test_openai_compatible.py` 2 项；审查方真实链路复验 |
| A9 | 生产环境配置开发态身份 → 启动被拒 | ✅ | 实测 production + `EA_DEV_IDENTITY_TENANT_ID` → 构造失败并点名变量名 |
| A10 | `runtime/` 目录**零改动** | ✅ | `git diff main...HEAD -- .../runtime/` 输出为空 |
| A11 | 新依赖已登记 SDK 归属表；架构守卫全绿 | ✅ | `test_architecture_imports.py:1907` 断言三依赖已登记且标记为通用库 |
| A12 | `Settings` 与 `.env.example` 双向对齐 | ✅ | `test_config_consistency.py` 模板↔模型双向守护，覆盖全部 39 项 |
| A13 | ADR-0026 已落地并与本规格一致 | ✅（附 #12） | ADR 存在且与主干一致；**偏差追溯缺失 → #12** |
| A14 | `uv run ruff check .` 与 `uv run mypy` 全绿 | ✅ | All checks passed / Success, 202 source files |

---

## 7. 已验证无问题清单

**架构与分层**
- 五层依赖方向正确：`harness` / `integration` / `shared` 无任何对 `application` / `infrastructure` 的反向导入
- `runtime/` 零改动（ADR-0026 「影响」声明属实）
- `harness/engine/` 零 langgraph import（AST 断言守住）
- API 层无 Agent 业务逻辑；工具错误契约未新增分类

**LangGraph 集成**
- `StateGraph(EnterpriseAgentState)` + `add_messages` reducer + 固定线性三节点拓扑正确
- 编译在**启动期**完成且幂等，每请求不重复编译
- `context=` 必须是 `ainvoke()` 关键字参数（实测放进 `config` 确实不生效，代码位置正确）
- `GraphRecursionError` 翻译链完整（Executor 层翻译，Engine 层零 langgraph 依赖）

**State 与隔离**
- `messages` 用 reducer 累积，`final_answer` / `roles` 末值覆盖，语义正确
- 实测输入 `messages` 列表在执行后**未被就地修改**，无跨请求残留
- 无可变默认值；`final_answer` / `roles` 均为新容器
- 5 路并发各拿独立 `ExecutionContext`（`rid-0`..`rid-4`，`await` 前后一致）

**生命周期与资源**
- `httpx.AsyncClient` **惰性**建连、进程级复用（不每请求新建）
- `aclose()` 幂等且释放后可重建；关闭期调用，失败不外抛且不影响其余资源释放
- 模型未配置**不**导致启动失败（进程照常 `SERVING`）
- 构图失败 → 阶段 `FAILED` → 释放已建立资源 → 启动失败

**上下文与安全**
- `ExecutionContext` frozen；`conversation_metadata` 冻结为 `MappingProxyType` 且不共享调用方对象
- 身份字段只进 State，**不进模型消息**（上游只收到 `system` + `user`）
- 请求体携带 `tenant_id` / `user_id` / `roles` 不报错、不生效
- API Key 全链路不外泄：响应体 / 错误信封 / 日志 / 启动期配置摘要 / 请求体
- 上游错误原文与堆栈不入异常文本与 `details`；422 错误不回显用户原值
- production 三条护栏（必配数据库 URL、禁 wildcard CORS、禁开发态身份）均生效

**错误映射**
- `ReadTimeout` / `ConnectTimeout` / `PoolTimeout` → TIMEOUT / 504；`ConnectError` → UPSTREAM / 502；429 → 429；非 2xx → 502；JSON 解析失败 → 502；401 / 403 → 502（不回显）

---

## 8. 阻断项

**无。**

- 无未满足的验收标准；
- 无阻断性缺陷（不存在导致核心链路不可用、数据损坏、权限绕过或敏感信息泄露的问题）；
- A1–A14 十四条标准全部达成。

---

## 9. 修复优先级建议

| 优先级 | 问题 | 理由 |
|---|---|---|
| **P0** | #1 #2 #3 | 均为「契约 / 文档 / 测试宣称了实现不具备的能力」，失败时**静默无告警**；成本低、误导性高，会直接坑到 Phase 2 的实现者 |
| **P1** | #4 #5 #11 | 可观测性缺失（上游状态码不可见）、注释承诺强度高于实现、验收用例为**空断言** |
| **P2** | #12 ~ #20 | 文档回填与一致性，可一次性批量处理 |
| **P3** | §5.3 判断题 | 随 Phase 2 / Phase 3 的演进自然收敛（尤其自有消息类型） |

---

## 10. 附：本审计的复现方式

```bash
# 全量回归
cd backend && uv run pytest tests/unit -q          # 1076 passed / 4 skipped
cd backend && uv run pytest tests/integration -q   # 1196 passed / 3 skipped

# 静态与类型检查
cd backend && uv run ruff check . && uv run mypy

# 迭代上限边界（问题 #3 的直接证据）
#   limit = 1 / 2 / 3 → GraphRecursionError；limit = 4 → 正常
#   见 harness/graph/executor.py 与 langgraph 的 super-step 语义

# 畸形 base_url 逃逸（问题 #2 的直接证据）
#   EA_MODEL_BASE_URL="http://[::1" → httpx.InvalidURL 裸抛 → 500 INTERNAL_ERROR

# 依赖解析优先级（问题 #7 的直接证据）
#   身份提供方未装配 + 空白 query → 503（规格 §11.3 要求 400）
```

---

*本文由 Phase 1.0 模块级验收审查产出。审查方未修改任何生产代码，未创建修复分支。*
