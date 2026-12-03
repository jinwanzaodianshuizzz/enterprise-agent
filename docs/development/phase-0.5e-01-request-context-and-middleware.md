# Phase 0.5E-01：统一请求上下文与中间件（技术规格）

> 状态：**已确认（已实现）**
> 所属阶段：基础工程（Phase 0.5，数据库 / Redis 基础能力之后）
> 前置依赖：Phase 0.4B（FastAPI 应用骨架）、Phase 0.5B（数据库访问基础层）、Phase 0.5D-01（Redis 客户端）
> 关联 ADR：ADR-0015（UUIDv7 主键策略）、ADR-0020（FastAPI 应用骨架）、ADR-0021（补充决策 D1~D7）、ADR-0022（数据库访问基础层）、ADR-0024（Redis 客户端基础）
> 交付性质：本页是**规格**（技术内容自实现起不再改写）—— 实现由
> [`phase-0.5e-01-tickets.md`](./phase-0.5e-01-tickets.md) 的 T01~T07 承载
> （票面内容以该页为准）。

---

## Problem Statement（背景与目标）

### 问题

Enterprise Agent 的 API 进程已经能在应用层产出统一的错误信封，信封里带 `request_id`，访问日志也带 `request_id`。但 **`request_id` 只活在 HTTP 接入层**：一旦请求进入服务层、工具层、未来的 Runtime / Harness 层，没有任何机制能把「当前这属于哪个请求」传递下去，也没有机制让一条普通的业务日志自动带上 `request_id`。

在当前工程状态（Phase 0.4B 骨架）下，这表现为四个具体缺口：

1. **业务日志无法与请求关联。** 一条服务层的 `logger.info("...")` 记录里没有 `request_id` 字段，排障时只能靠时间戳和线程/协程号去猜它属于哪次请求。
2. **请求上下文没有跨层载体。** `request_id` 目前只是 `scope["state"]["request_id"]` 里的一枚裸字符串，只能在 FastAPI 路由函数签名里通过 `Request` 对象取到；服务层与工具层拿不到它，也无法携带方法、路径等辅助信息。
3. **日志里会漏出请求原文（敏感信息风险）。** 现有的请求体校验失败路径把 `exc.errors()` 整体写进 DEBUG 日志 —— 其中 `input` 字段是**用户提交的原始值**（例如口令字段）。这与工程内既有的「校验明细不回显输入值」口径不一致，也触碰红线 14。
4. **同一个异常被记录两次。** 未预期异常由应用层错误边界记录一次（含堆栈），随后照旧上抛（ADR-0021 D5），uvicorn 的 `run_asgi` 再记录一次 —— 两条记录指向同一个异常，排障时会误判成「发生了两次故障」。

同时，任务书要求「判断当前项目是否确实需要独立的 Trace ID」。结论是**不需要**（见 D5）。

### 目标

在不新增第三方依赖、不做数据库结构变更、不引入认证/租户/审计等越界能力的前提下，把「请求上下文」补成一条**贯穿接入层 → 服务层 → 工具层**的最小可用链路：

- 每次 HTTP 请求有且只有一个稳定、可串联、可回写的请求标识；
- 该标识能自动出现在**任意层级**的日志记录里，无需业务代码手工拼接；
- 请求结束（含异常路径）后上下文被彻底清理，不串扰后续请求；
- 日志中不出现请求原文里的口令 / Token；
- 同一个异常只产生一条带上下文的日志记录。

### 非目标（本次不做）

用户认证 / JWT、RBAC、多租户上下文、分布式链路追踪平台、OpenTelemetry / Jaeger / Tempo、业务审计系统、Rate Limit、SSE 请求上下文、Agent Runtime / Session / Task —— 见文末「明确不在本次范围内的内容」。

---

## 当前工程现状

以下均为**对仓库当前代码的实测结论**（非推测），本 Spec 的设计建立在其之上。

### 已具备的能力（**复用，不重建**）

| 能力 | 现状位置 | 结论 |
|---|---|---|
| Request ID 生成 | `application/api/middleware.py` 的 `RequestContextMiddleware`：无上游 ID 时用 `uuid.uuid4().hex` 生成 | 已实现，格式合规，**保留** |
| 上游 ID 接受 | 合规的上游 `X-Request-ID` 被沿用 | 已实现，**保留** |
| 外部 ID 校验 | 正则 `^[A-Za-z0-9_-]+$` + 长度上限（默认 64） | 已实现，**保留** |
| 非法 ID 处理 | 静默丢弃并重新生成 | 已实现，**保留** |
| 响应头回写 | `http.response.start` 时追加 `X-Request-ID` | 已实现，**保留** |
| CORS 暴露 | `expose_headers` 已含该请求头 | 已实现，**保留** |
| 错误信封携带 ID | `application/api/errors.py` 从 `scope["state"]["request_id"]` 取值写入信封 | 已实现，**保留** |
| 路由侧取 ID | `application/api/deps.py` 的 `get_request_id(request)` | 已实现，**保留** |
| 访问日志 | `AccessLogMiddleware` 在 `finally` 中记 method/path/status/duration/request_id | 已实现，**保留** |
| 日志字段平铺 | `infrastructure/logging/setup.py` 的 `JsonFormatter` 把 record 额外字段平铺为 JSON 顶层键 | 已实现，**保留** |

### 中间件注册与实际执行顺序

`create_app()` 里的注册顺序是「先加 → 最内层，后加 → 最外层」（Starlette `add_middleware` 插入 index 0）：

```
注册顺序：UnhandledException → CORS → AccessLog → RequestContext
实际顺序（外 → 内）：
  starlette ServerErrorMiddleware
  → RequestContextMiddleware      ← 请求上下文建立点
  → AccessLogMiddleware
  → CORSMiddleware
  → UnhandledExceptionMiddleware  ← 500 信封唯一产出方
  → starlette ExceptionMiddleware
  → 路由
```

结论：**错误边界必须留在 CORS 内侧**（否则 500 响应拿不到 CORS 头），**请求上下文必须留在最外侧**（否则错误信封与访问日志拿不到 ID）。既有顺序正确，本次**不调整**。

### lifespan 与日志配置

- `apps/api/main.py` 启动前调一次 `configure_logging(settings)`，lifespan 内再调一次 —— `configure_logging` 幂等（移除旧的 `_enterprise_agent_handler` 后重建）。
- lifespan **不建立任何外部连接**，只登记 `DatabaseResource` / `RedisResource`。
- `configure_logging` 会关闭 `uvicorn.access`、清空 `uvicorn` / `uvicorn.error` 的 handler 并置 `propagate=True` —— 即 **uvicorn 的日志最终由本工程的 Formatter 统一格式化**，这一点是 D12 去重方案成立的前提。

### 本次实测确认的四项缺口

| 缺口 | 实测证据 | 影响 |
|---|---|---|
| **G1 业务日志不带 `request_id`** | 探针实测：应用层异常记录与 uvicorn 记录的 `request_id` 均为「无」 | 无法按请求检索日志 |
| **G2 无跨层传播机制** | 全仓无 `contextvars` 使用 | 服务层 / 工具层拿不到请求标识 |
| **G3 无结构化上下文对象** | `scope["state"]` 里只有一枚裸字符串 | 上下文承载能力不足 |
| **G4 校验日志回显请求原文** | 探针实测输出：`参数校验细节: [{'type': 'string_type', 'loc': ('body', '口令'), ..., 'input': 12345}]` | **口令明文进日志**，违反红线 14 |
| **G5 异常重复记录** | 探针实测：应用层 `logger.exception` 一条 + `uvicorn.error` "Exception in ASGI application" 一条 | 误判为两次故障 |

### 关键技术约束（已实测，影响方案选型）

1. **`logging.setLogRecordFactory` 不可用于注入 `request_id`。** 它会给每条 record 强制写 `request_id` 属性，与工程内既有的 `extra={"request_id": ...}` 冲突 → `KeyError: "Attempt to overwrite 'request_id' in LogRecord"`。**必须用 `logging.Filter`**（Filter 在 record 创建之后运行，只在字段缺失时补写，与 `extra=` 共存安全）。
2. **`contextvars` 在 asyncio 下按 Task 隔离**：5 个并发请求各自读到自己的 `request_id`，互不串扰；`token = var.set(...)` → `finally: var.reset(token)` 后外层读回 `None`。
3. **进程内 ASGI 调用（httpx `ASGITransport`）与应用跑在同一 Task** —— 因此「请求结束后上下文已清理」是可被测试直接观测的行为（未清理会污染调用方上下文）。
4. `scope["state"]` 与 Starlette 的 `request.state` 是**同一个 dict**，二者天然一致。

### 关于「不修改现有代码」约束的说明

G4 / G5 / G1 / G2 的修复**必然触及既有文件**（`errors.py`、`middleware.py`、`logging/setup.py`）。本 Spec 不接受「为了不改既有代码而放弃修复缺口」的方案，改为**把改动压到最小并逐条列举**（见「必要的最小改动清单」与 D17）：既有结构、既有对外行为、既有测试全部保持不变，唯三处刻意的行为修正（校验明细脱敏、异常去重、UUID 生成入口统一）在本 Spec 中显式记录。

---

## Solution（设计方案）

### 1. Request ID

**沿用既有策略，一个字都不改**（复用优先，不重复建设）：

- 无上游 ID → 服务端生成；
- 上游 ID 合规（`^[A-Za-z0-9_-]+$` 且长度 ≤ 上限，默认 64）→ 沿用；
- 上游 ID 不合规 → **静默丢弃并重新生成**，不报错、不回显原值；
- 响应头 `X-Request-ID` 始终返回最终生效的 ID；CORS `expose_headers` 已包含该头。

两处**需要判断**的点：

- **静默替换是否需要告警？** 不需要。非法 ID **不回显原值**（防日志注入与日志刷写：攻击者可以用任意内容塞进日志行），也不额外打日志（避免被用作日志放大器）。代价是上游系统的串联会静默断链 —— 这属于上游应遵守「只传合规 ID」的契约，**在 Spec 层写明即可**，不值得为它开一条可被滥用的日志通道。
- **生成方式**：从 `uuid.uuid4().hex` 改为工程统一的 `new_uuid7().hex`。理由：工程内 `shared/utils/ids.py` 是**唯一 UUID 入口**（ADR-0015），当前中间件绕开了它；UUIDv7 **时间有序**，request_id 天然按发生时间排序，排障时更友好。**输出格式不变**（同为 32 位小写十六进制），既有的正则校验、长度上限、既有测试断言全部不受影响。

### 2. 请求上下文

**选型：`contextvars.ContextVar` 承载一个冻结的数据类。**

| 候选 | 结论 |
|---|---|
| `request.state` / `scope["state"]` | **保留但不作为主载体**。它只在 HTTP 接入层可见，服务层拿不到；且 FastAPI 的依赖注入要求显式传 `Request`。 |
| `contextvars.ContextVar` | **采用**。① 异步请求内天然按 Task 隔离（并发不串扰）；② 不改函数签名即可在任意深度读取；③ 生命周期用 `token.reset()` 精确控制；④ 是标准库，**零新增依赖**。 |
| 全局变量 / 线程局部 | 不可用。异步环境下线程局部失效，全局变量必然串扰。 |

**上下文承载的内容**（刻意保持最小）：

| 字段 | 说明 |
|---|---|
| `request_id` | **必需** —— 串联锚点 |
| `method` | HTTP 方法，便于服务层日志自描述 |
| `path` | 请求路径（**不含 query string**） |
| `client_host` | ASGI scope 的对端地址；可能为 `None`（ASGI 服务器未提供） |

**刻意不承载**：请求头、请求体、query string、Cookie、用户身份 / 租户 / 角色。理由：请求头与请求体可能含凭据，放进上下文等于把敏感值复制到日志与错误处理路径上（红线 14）；身份与租户属于认证阶段的能力，**本次不做**（越界）。

**对端地址的处理边界**：`client_host` **只取 ASGI scope 的对端地址**，**不解析 `X-Forwarded-For` / `X-Real-IP`** —— 这些头由客户端任意伪造，直接采信等于把「来源 IP」变成可伪造字段。当前阶段该字段**只作上下文信息，不参与任何判定**（限流、审计都在范围外）。

**与既有 `scope["state"]` 的关系 —— 双写，不是二选一**：同一个 `RequestContext` 实例同时写入 `scope["state"]`（供 HTTP 接入层读取）与 `contextvars`（供跨层读取）。既有读取路径（`deps.get_request_id`、`errors._extract_request_id`）**语义与行为完全不变**；两者来自同一个对象、同一时刻写入，**不存在分叉的可能**。

### 3. Middleware

职责边界与顺序**不变**，本次只做增量：

| 中间件 | 职责 | 本次变化 |
|---|---|---|
| `RequestContextMiddleware` | 请求上下文的**建立与清理**；响应头回写 | 增加：构造 `RequestContext`、绑定 contextvar、`finally` 解绑、ID 生成改用 `new_uuid7()` |
| `AccessLogMiddleware` | 访问日志（method / path / status / duration / request_id） | 不变 |
| `CORSMiddleware` | 跨域 | 不变 |
| `UnhandledExceptionMiddleware` | 未预期异常的响应边界（500 信封） | 增加：记录后给异常**打标记**（供去重） |

**「谁负责什么」的红线**：请求上下文中间件**只管上下文与标识**，不碰异常语义；错误边界**只管异常与响应**，不碰日志关联（关联由 Filter 统一做）。二者互不越界。

### 4. 日志关联

**注入方式：`logging.Filter`**（挂在根 handler 上），在 record 上补写 `request_id`：

- 当前上下文中**有**请求上下文 → 补写 `record.request_id`；
- 当前上下文中**没有**（进程启动 / 关闭期的日志）→ 不写；
- record **已经自带** `request_id`（既有 `extra=` 用法）→ **不覆盖**（显式优先，且避免与 `extra=` 冲突）。

`JsonFormatter` 已能把 record 的额外字段平铺为 JSON 顶层键 → 注入后 `request_id` 直接成为日志 JSON 的顶层字段，**无需改动 Formatter**。

**为什么不用 `setLogRecordFactory`**：见「当前工程现状 · 关键技术约束 1」—— 会与既有 `extra={"request_id": ...}` 冲突并抛 `KeyError`。**这是一个已被实测证伪的方案，不再讨论。**

**异常日志关联**：错误边界记录的那条日志会**同时**带上下文里的 `request_id`（Filter 注入）与异常堆栈（`exc_info`）—— 一条记录同时回答「哪个请求」「哪段代码炸了」。

**避免重复记录异常**（G5）：

uvicorn 的 `run_asgi` 在捕获未处理异常时**无条件**记录一条 "Exception in ASGI application"（带 `exc_info`）。工程无法关闭这条记录（`uvicorn.error` 的 handler 可清，但 `run_asgi` 里的 `self.logger.error(...)` 是代码行为）。

因此采用**标记 + 过滤**：

1. 错误边界记录堆栈后，在异常对象上打一个**跨层标记**（记录「这条异常已被应用层记录过」）；
2. 挂在 `uvicorn.error` 记录器上的过滤器检查 `record.exc_info` 中的异常对象 —— **带标记的记录直接丢弃**，不带标记的（未经过错误边界的异常，例如 CORS 层或中间件自身抛出的）**照常保留**。

效果：同一次故障**只有一条**带 `request_id` 与堆栈的记录。未经过错误边界的异常**不会丢日志**。

**避免敏感信息进日志**（G4）：

- **请求体校验失败**：改为复用工程内**已经存在**的「字段级明细」提取逻辑（只保留 field / type / message，**不带 `input`**）写日志 —— 与错误信封返回给调用方的明细**同源同口径**，日志与响应体都不再出现用户提交的原始值。
- **业务异常的 `details`**：由**业务方**保证不含凭据，平台不代为脱敏 —— 通用脱敏不可能穷举（`details` 是自由结构）。这是一条**契约**，写进本 Spec 与代码注释。
- **访问日志**：只记录 `scope["path"]`，**不记录 query string** —— query string 常含 token。ASGI 的 `path` 本身就不含 query string，天然满足。
- **平台级保证的边界**：本次只保证**请求派生数据**（校验输入）不进日志；**业务代码主动打印敏感值**不在平台可拦截的范围内（那属于调用方的责任，与 Redis 连接池 `repr` 泄露是同一类问题 —— 已在 Phase 0.5D-01 用「脱敏出口」解决）。

### 5. Trace ID 判断（结论）

**结论：当前项目不需要独立的 Trace ID，本次不引入。**

理由：

1. **当前是单进程单服务**：API 进程内没有跨服务调用链，request_id 已经承担了「一次请求内所有日志的串联锚点」这一唯一职责。
2. **request_id 已可跨系统**：客户端（或未来的内部服务）传入合规 ID 即被沿用 —— 跨系统串联能力已经具备，不需要第二个标识符。
3. **引入即欠债**：traceparent / trace-id 会带来一套「谁来生成、谁来透传、存哪、怎么查」的体系，而当前**没有追踪平台**（OpenTelemetry / Jaeger / Tempo 明确不在范围内），会形成一套**没有任何消费方**的机制。
4. **与工程决策节奏冲突**：工程已明确把可观测性生产化放在 Phase 7；独立 Trace ID 应在**引入追踪平台时**统一决策，而不是在基础工程阶段提前铺一半。
5. **`ExecutionContext` 已有 `request_id` 字段**（CLAUDE.md §5.9）—— 架构基线认定的跨层关联标识就是 `request_id`，不是 trace_id。

**重新评估的触发条件**（写明以免日后重复讨论）：出现第二个需要被串联的独立服务 / 异步链路（RabbitMQ + Worker 跨进程）；或 Phase 7 引入 Langfuse / OpenTelemetry 等追踪平台。届时可让 request_id 与 trace 关联映射，**不需要现在造**。

---

## 核心组件及职责

| 组件 | 位置 | 职责 | 明确**不**负责 |
|---|---|---|---|
| `RequestContext` | `shared/request_context.py`（新增） | 不可变的请求上下文数据类：`request_id` / `method` / `path` / `client_host` | 不做 HTTP 语义映射、不含状态码 |
| 请求上下文持有者 | `shared/request_context.py`（新增） | `ContextVar` 的绑定 / 解绑 / 读取入口（`current_request_context()` / `current_request_id()`） | 不感知 FastAPI、不感知 ASGI |
| 异常日志标记 | `shared/exceptions/`（增量） | 跨层标记「该异常已被应用层记录」，供基础设施层过滤 uvicorn 重复记录 | 不做日志输出本身 |
| `RequestIdFilter` | `infrastructure/logging/`（新增） | 在 record 缺失时补写 `request_id` | 不改变既有字段、不格式化 |
| `AlreadyLoggedExceptionFilter` | `infrastructure/logging/`（新增） | 丢弃已被应用层记录过的 uvicorn 异常记录 | 不丢弃其他 uvicorn 日志 |
| `RequestContextMiddleware` | `application/api/middleware.py`（增量） | 建立上下文（生成 / 沿用 ID、构造上下文）、绑定、双写 scope、响应头回写、**请求结束清理** | 不记访问日志、不处理异常 |
| `AccessLogMiddleware` | `application/api/middleware.py`（不改） | 访问日志 | — |
| `UnhandledExceptionMiddleware` | `application/api/errors.py`（增量） | 500 信封边界 + 异常记录 + 标记 | 不脱敏业务 `details` |
| 校验错误处理 | `application/api/errors.py`（增量） | 日志改用字段级明细，**不回显 `input`** | — |

**分层归属说明**：请求上下文的数据类与持有者放在 `shared/`，理由与 `shared/utils/ids.py` 同源 —— 它会被**接入层（写）**与**基础设施层（日志 Filter 读）**共同使用，属于「真正跨层通用的基础类型」。**不放在 `application/`** 的原因：基础设施层的日志 Filter 需要读它，放 `application/` 会让基础设施层反向依赖接入层，违反分层依赖方向。`shared/` 内**不定义 Protocol / ABC**（仅一个具体数据类 + 若干函数）。

---

## 请求处理流程

### 正常请求

```
客户端
  │  X-Request-ID: abc-123（可选）
  ▼
ServerErrorMiddleware（starlette）
  ▼
RequestContextMiddleware
  │  1. 读取上游 X-Request-ID
  │  2. 合规 → 沿用；不合规 / 缺失 → new_uuid7().hex 生成
  │  3. 构造 RequestContext(request_id, method, path, client_host)
  │  4. 双写：scope["state"]["request_id"] / ["request_context"] + 绑定 ContextVar
  │  5. await 下游（try）
  ▼
AccessLogMiddleware ── finally：记 method / path / status / duration / request_id
  ▼
CORSMiddleware
  ▼
UnhandledExceptionMiddleware
  ▼
ExceptionMiddleware（starlette）→ 路由 → 业务处理
  │  业务代码任意深度的 logger.info(...) ── Filter 自动补写 request_id
  ▼
响应开始 ── RequestContextMiddleware 在 http.response.start 上追加 X-Request-ID
  ▼
请求结束 ── finally：ContextVar.reset(token) → 上下文彻底清理
```

**关键性质**：

- 第 4 步与第「请求结束」步**成对**：无论下游正常返回还是抛异常，`finally` 都会执行 → 上下文**不跨请求泄漏**。
- 访问日志在 `finally` 中记录，此刻 ContextVar **仍然有效** → 访问日志的 `request_id` 与上下文一致（既有实现已通过 `extra=` 显式携带，Filter 不覆盖，行为不变）。
- 业务日志的 `request_id` 与响应头、错误信封**同源**（同一个 `RequestContext` 实例）。

### 异常请求

```
路由抛出 RuntimeError
  ▼
UnhandledExceptionMiddleware
  │  1. 尚未开始响应 → 记录 logger.exception（含堆栈 + Filter 注入的 request_id）
  │  2. 给异常打「已被记录」标记
  │  3. 产出 500 统一信封（带 request_id）
  │  4. 按 ADR-0021 D5 照旧上抛
  ▼
ServerErrorMiddleware（starlette）→ 响应已开始 → 照旧上抛
  ▼
uvicorn.run_asgi
  │  记录 "Exception in ASGI application" ── 被 AlreadyLoggedExceptionFilter 丢弃
  ▼
RequestContextMiddleware 的 finally ── ContextVar.reset(token) → 上下文清理完毕
```

**关键性质**：

- 同一次故障**一条**日志（带 `request_id` 与堆栈），不再出现 uvicorn 的第二条重复记录。
- 异常照旧上抛（`raise_app_exceptions=True` 时客户端仍收到异常）—— **既有语义不变**（ADR-0021 D5）。
- 500 信封的 `request_id` 与响应头一致，与日志中的 `request_id` 一致 —— **三处同源**。

---

## 异常处理与上下文清理

| 场景 | 上下文清理 | 日志 |
|---|---|---|
| 正常请求 | `finally` 中 `ContextVar.reset(token)` → 读回 `None` | 访问日志 1 条 + 业务日志按需 |
| 路由抛异常（已处理类） | 同上 | 由异常处理器记录（校验失败 WARNING、业务异常按分类） |
| 路由抛未预期异常 | 同上（异常穿过中间件栈后仍执行 `finally`） | **1 条** `logger.exception`（含堆栈 + `request_id`），uvicorn 重复记录被丢弃 |
| 异常发生在 CORS / 中间件自身（未经过错误边界） | 同上 | uvicorn 记录**照常保留**（无标记 → 不丢弃） |
| 进程启动 / 关闭期（无请求上下文） | 无上下文可清 | 日志**不带** `request_id` 字段（不写空值） |

**清理保证**：

- 清理点唯一：`RequestContextMiddleware.__call__` 的 `finally`（token 方式，不是「置空」—— 置空会破坏嵌套/重入语义，token 方式精确还原进入前的状态）。
- 异常路径**必然**经过该 `finally`（Python `try/finally` 语义 + 异常沿栈上抛）。
- 进程内 ASGI 调用时应用与调用方同 Task → 未清理会直接污染调用方上下文 → **该保证可被测试直接观测**。

---

## User Stories

1. 作为**排障的开发者**，我希望任意一层的日志都自动带上 `request_id`，以便用一个 ID 串起这次请求的全部记录。
2. 作为**排障的开发者**，我希望一次故障只产生一条日志记录，以便准确判断故障次数而不是被重复记录误导。
3. 作为**排障的开发者**，我希望日志里绝不出现用户提交的口令 / Token 原文，以便日志可以安全地进入集中式检索系统。
4. 作为**服务层开发者**，我希望在不改动函数签名的前提下读到当前请求标识，以便把领域逻辑写成与 HTTP 无关的可复用形式。
5. 作为**服务层开发者**，我希望并发请求之间不会互相污染上下文，以便并行处理时不会串号。
6. 作为**服务层开发者**，我希望请求结束后上下文被彻底清理，以便在同一个进程里复用协程 / 线程时不会读到上一轮的残留。
7. 作为**调用方（前端或外部系统）**，我希望响应头带上 `X-Request-ID`，以便在报障时把 ID 直接交给平台侧。
8. 作为**调用方（前端或外部系统）**，我希望传入的合规 `X-Request-ID` 被沿用，以便跨系统串联同一次业务动作。
9. 作为**调用方**，我希望传入非法 ID 时得到一个仍然可用的 ID（而不是报错），以便客户端逻辑不必为 ID 合法性兜底。
10. 作为**运维**，我希望进程启动 / 关闭期的日志不带空的 `request_id` 字段，以便日志检索不被噪声字段淹没。
11. 作为**安全评审者**，我希望请求头中的任意内容都不会被原样写入日志，以便无法用伪造 ID 做日志注入。
12. 作为**架构评审者**，我希望不引入第二套追踪标识体系，以便避免与 Phase 7 的可观测性决策提前冲突。
13. 作为**架构评审者**，我希望请求上下文的数据结构不放在接入层，以便基础设施层（日志）不必反向依赖接入层。
14. 作为**测试作者**，我希望「请求结束后上下文已清理」能被直接观测，以便把它固化成回归测试。
15. 作为**测试作者**，我希望并发隔离能用一个稳定的测试入口验证，以便不必依赖真实并发负载。
16. 作为**测试作者**，我希望 Health 探针路径的行为保持不变，以便部署侧的探针配置不需要跟着本次改动调整。

---

## Implementation Decisions

### D1 —— Request ID 沿用既有实现，不重新设计

生成、上游接受、格式校验、长度上限、非法静默替换、响应头回写、CORS 暴露**全部沿用**现有实现。理由：这些行为已有测试覆盖且语义合理，重设计只会引入无收益的行为漂移。

### D2 —— 上游 ID 的接受边界：只接受合规值，非法值静默替换且不回显

格式 `^[A-Za-z0-9_-]+$`（不含空白 / 换行 / 控制字符）、长度 ≤ 上限（默认 64）。字符集的作用是**防日志注入与响应头注入**（不允许 CR / LF 与空格）。非法值的原值**绝不写入日志**。

### D3 —— 响应头继续返回 `X-Request-ID`，CORS `expose_headers` 保持包含该头

跨域调用方必须能读到该头，否则前端拿不到串联锚点。

### D4 —— Request ID 改用工程统一的 UUID 入口 `new_uuid7()`

消除「绕过 `shared/utils/ids.py` 直接调 `uuid.uuid4()`」的不一致（ADR-0015 确立 UUIDv7 与唯一入口）。输出格式不变（32 位小写十六进制），既有校验与测试断言不受影响。附带收益：ID 时间有序。

### D5 —— 本次不引入独立 Trace ID

当前是单服务、单进程，没有追踪平台，没有跨服务调用链；`request_id` 已能跨系统串联；架构基线（§5.9）认定的跨层关联标识就是 `request_id`。引入 trace_id 会产生一套**没有消费方**的体系。重新评估触发条件：出现跨进程 / 跨服务链路，或 Phase 7 引入追踪平台。**D5 与任务书「先判断是否确实需要」的要求一致。**

### D6 —— 请求上下文载体：`contextvars.ContextVar` + 冻结数据类

`ContextVar` 按 Task 隔离（并发不串扰）、不改签名即可读取、生命周期精确可控、**标准库零新增依赖**。数据类不可变，避免下游误改共享状态。

### D7 —— 上下文放在 `shared/`，不放 `application/`

基础设施层的日志 Filter 必须能读取上下文；放 `application/` 会让基础设施层反向依赖接入层，违反依赖方向。`shared/` 内只放具体数据类与函数，**不定义 Protocol / ABC**。

### D8 —— `scope["state"]` 与 `ContextVar` 双写，同源同值

既有读取路径（`get_request_id`、错误信封）**行为不变**；两条路径来自同一 `RequestContext` 实例，不存在分叉。

### D9 —— 上下文承载内容限定为四项

`request_id` / `method` / `path` / `client_host`。**不承载**请求头、请求体、query string、Cookie、用户身份与租户 —— 前几项可能含凭据，后几项属于认证阶段的能力（越界）。

### D10 —— 不解析 `X-Forwarded-For` / `X-Real-IP`

代理头可被客户端任意伪造。当前阶段 `client_host` **只作上下文信息，不参与任何判定**（限流、审计都在范围外）。

### D11 —— 日志注入用 `logging.Filter`，禁用 `setLogRecordFactory`

Record factory 会与既有 `extra={"request_id": ...}` 冲突并抛 `KeyError`（已实测）。Filter 在 record 创建之后运行，只在字段缺失时补写，与 `extra=` 共存安全。

### D12 —— 异常去重：跨层标记 + `uvicorn.error` 过滤器

应用层错误边界记录后给异常打标记；挂在 `uvicorn.error` 上的过滤器丢弃「异常已带标记」的记录。**未经过错误边界的异常照常保留 uvicorn 的记录**（不会丢日志）。

### D13 —— 校验失败日志复用既有的「字段级明细」提取逻辑

日志与返回给调用方的明细**同源**，都只含 field / type / message，**不含 `input`**（用户提交原值）。复用现有函数，不新增第二套提取逻辑。

### D14 —— 业务异常 `details` 的脱敏是调用方契约，平台不代为脱敏

`details` 是自由结构，通用脱敏无法穷举。平台级保证只覆盖**请求派生数据**（校验输入）。

### D15 —— 访问日志只记录 path，不记录 query string

query string 常含 token。ASGI 的 `scope["path"]` 天然不含 query string。

### D16 —— 不新增任何配置项

沿用既有的请求头名、是否接受上游 ID、长度上限三项配置。本次不新增环境变量，不改配置契约。

### D17 —— 必要的最小改动清单

| 文件 | 改动 | 性质 |
|---|---|---|
| `shared/request_context.py` | **新增**：`RequestContext` + 上下文持有者 | 增量 |
| `shared/exceptions/` | **增量**：跨层异常日志标记 | 增量 |
| `infrastructure/logging/` | **新增**：两个 Filter；接入 `configure_logging`（幂等） | 增量 |
| `application/api/middleware.py` | ID 生成改 `new_uuid7()`；构造 / 绑定 / 解绑上下文；写入 scope | 最小修改，**既有对外行为不变** |
| `application/api/errors.py` | 校验日志改用字段级明细；异常记录后打标记 | 最小修改，**两处刻意的行为修正** |
| `application/api/deps.py` | **不改** | — |
| `application/api/app.py` | **不改**（中间件顺序与注册不变） | — |

### D18 —— 与既有 ADR 的关系

与 ADR-0020 / ADR-0021（D5「异常照旧上抛」保持不变）不冲突；与 ADR-0015（UUIDv7 与唯一入口）**方向一致**；不涉及数据库，无结构变更；不新增生产依赖。

---

## Testing Decisions（测试策略）

### 测试接缝（seam）

**唯一接缝：进程内 ASGI 调用**（既有 `tests/_support/asgi.py` 的 `asgi_client` + 会话级 `app` 夹具），即**最高可用接缝** —— 从 HTTP 入口一路观察到响应头、响应体与日志输出，不引入新的测试入口、不 mock 中间件、不 mock 日志系统。

补充一个**纯逻辑接缝**（单元级）：上下文持有者与两个 Filter 本身可直接构造并断言 —— 这类断言不经过 HTTP，属于实现内的值语义，用例少但精准。

按 `enterprise-backend-testing` §10 的「改动类型 → 必跑测试集」映射：

| 改动类型 | 归属 | 目录 |
|---|---|---|
| Middleware 行为 | `unit` | `tests/unit/` |
| 接入层 / HTTP 契约 | `integration`（进程内 ASGI） | `tests/integration/api/` |
| 架构边界调整（`shared/` 新增 + 跨层引用） | 架构守卫静态检查 | `tests/unit/test_architecture_imports.py` |

**不引入新依赖**（不装 `pytest-cov` 之外的东西、不用 `fastapi.testclient`）。

### 覆盖矩阵

| # | 场景 | 期望 | 归属 |
|---|---|---|---|
| T1 | 正常请求，无上游 ID | 响应头有 `X-Request-ID`；值非空、32 位小写十六进制 | integration |
| T2 | 上游 ID 合规 | 被沿用，响应头 == 上游值 | integration |
| T3 | 上游 ID **缺失** | 生成新值，格式合法 | integration |
| T4 | 上游 ID **非法**（含空格 / 换行 / 中文） | 被替换为新值；**响应体与日志中均不含原值** | integration |
| T5 | 上游 ID **超长**（> 长度上限） | 被替换为新值 | integration |
| T6 | 响应头回写 | 响应头 ID 与错误信封 ID 一致；CORS `expose_headers` 含该头 | integration |
| T7 | 异常请求（未预期异常） | 500 统一信封；信封含 `request_id`；异常**照旧上抛**（ADR-0021 D5）；日志中该异常**只出现一次** | integration |
| T8 | 异常请求的日志关联 | 异常日志记录带 `request_id` 字段（JSON 顶层键），且与响应头一致 | integration |
| T9 | **并发请求上下文隔离** | 并发发起 N 个请求，各自带**各自**的 ID；服务端读到的不串号 | integration |
| T10 | **请求结束后的上下文清理** | 请求完成后调用方读到「无上下文」（`None` / 空串） | integration |
| T11 | **Health 路由兼容性** | `/health/live`、`/health/ready` 及弃用别名均正常返回，且仍带请求头；探针不因上下文机制而受影响 | integration |
| T12 | **日志字段关联** | 请求内业务日志的 record 带上 `request_id`；请求外（日志无上下文）不带该字段 | unit + integration |
| T13 | Filter 幂等 / 不覆盖 | record 已自带 `request_id` 时不被覆盖；无上下文时不写字段 | unit |
| T14 | 异常标记与去重 | 已标记异常 → uvicorn 记录被丢弃；未标记异常 → 保留 | unit |
| T15 | 校验失败脱敏 | 校验失败日志**不含**用户输入原值（含口令字样）；明细含 field / type / message | integration |
| T16 | ID 格式与唯一性 | 生成的 ID 匹配既有正则与长度上限；两次请求的 ID 不同 | unit + integration |
| T17 | 架构守卫 | 新增 `shared/` 模块未引入越层依赖、未引入 redis import、未出现 `create_all` / 动态导入 | unit（静态检查） |

### 已有测试的兼容性

既有 `tests/unit/test_error_handling.py`（18 个用例）与 `tests/unit/test_logging_setup.py` 的断言**必须继续成立** —— 尤其是「响应头 == 信封 request_id」「客户端传入合规 ID 被沿用」「非法 ID 被替换」「500 带 request_id + CORS 头」「异常照旧上抛」「字段级明细不回显输入值」这几条。**本次不得修改这些既有断言**（除非断言本身与新行为冲突 —— 经验证不冲突）。

### 必跑测试集（本次改动的最小充分集）

按 CLAUDE.md §6.4（不跑全量）与测试规范 §10：

```
pytest tests/unit/test_request_context.py        # 新增：上下文与 Filter 纯逻辑
pytest tests/unit/test_error_handling.py          # 既有：受影响的错误处理契约
pytest tests/unit/test_logging_setup.py           # 既有：受影响的日志配置契约
pytest tests/unit/test_architecture_imports.py    # 既有：新增 shared 模块的架构守卫
pytest tests/integration/api/                     # 既有 + 新增：HTTP 行为契约
```

**不跑**全量单元 / 全量集成 / 评测集 —— 本次不触碰数据库、Redis、RabbitMQ 等基础设施路径，无回归面。**报告须如实区分「跑了」与「没跑」**。

---

## 验收标准

- [x] **A1** 无上游 ID 时，请求获得一个合规的服务端生成 ID；响应头 `X-Request-ID` 返回该 ID；ID 格式为 32 位小写十六进制（UUIDv7），与工程统一 UUID 入口一致。
- [x] **A2** 上游传入合规 `X-Request-ID` 时被原样沿用（响应头 == 上游值）。
- [x] **A3** 上游传入**非法 / 超长 / 含空白**的 ID 时，该值被丢弃并替换为新生成值；**该原值不出现在响应体、响应头与任何日志中**。
- [x] **A4** 请求上下文中可读到 `request_id` / `method` / `path` / `client_host`；**不包含**请求头、请求体、query string、Cookie、用户身份与租户。
- [x] **A5** 并发请求之间上下文互不串扰；请求结束后上下文被彻底清理（读回为空）。
- [x] **A6** 请求内**任意层级**的业务日志记录自动带上 `request_id` 字段，且与响应头、错误信封中的 ID **三处一致**。
- [x] **A7** 同一次未预期异常**只产生一条**带 `request_id` 与堆栈的日志记录；异常仍照旧上抛（ADR-0021 D5 不变）；未经错误边界的异常其 uvicorn 日志**不被丢弃**。
- [x] **A8** 请求体校验失败的日志**不含**用户提交的原始值（含口令）；明细与返回给调用方的字段级明细同源同口径。
- [x] **A9** 访问日志**不含** query string；进程启动 / 关闭期的日志**不带** `request_id` 字段。
- [x] **A10** Health 探针（`/health/live`、`/health/ready` 及弃用别名）行为与响应头保持不变，部署侧探针配置无需调整。
- [x] **A11** 中间件注册顺序与职责边界不变；`get_request_id(request)` 与错误信封的 `request_id` 取值语义不变。
- [x] **A12** 未新增任何第三方依赖（含测试依赖）；未新增配置项；未发生数据库结构变更；既有测试断言未被修改。
- [x] **A13** `shared/` 新增模块未引入越层依赖（基础设施层不依赖接入层 / 业务层），架构守卫静态检查通过。
- [x] **A14** 既有 `tests/unit/test_error_handling.py` 与 `tests/unit/test_logging_setup.py` 的全部断言继续成立；新增用例覆盖 T1~T17。

**验收证据的层次区分**（实现落地后补充，不改写上面的技术内容）：

- 端到端证据来自**进程内 ASGI 调用**（`tests/integration/api/test_request_context.py`）——
  覆盖 T1~T11、T15、T16 与 A4 的跨切面部分。
- **A7 的「uvicorn 那条重复记录被丢弃」现已有**进程级**证据** ——
  `tests/integration/api/test_uvicorn_real_server.py` 起**真实 uvicorn 进程**
  （`port=0` 由 OS 分配），以三个观测点区分「生成 / 分发 / 传播」：
  探针过滤器（插在去重过滤器**之前**）证明 uvicorn **确实生成**了那条记录；
  `uvicorn.error` 记录器**自身的 Handler** 证明它**未被分发**；根记录器
  Handler 证明它**未传播到根**。
  - **为什么必须有这一层**：去重过滤器挂在**记录器**上，返回 `False` 时
    `Logger.handle` 直接跳过 `callHandlers` —— 记录**根本到不了任何 Handler**。
    因此「记录器自身的 Handler 是否被调用」才是去重是否生效的**单点判别**；
    只看根收集器会与「压根没生成」混在一起，判别力为零。
  - **竞态**：uvicorn 那条记录在**响应发出之后**才产生，因此断言前必须先
    确认「已生成」，否则「没收到」可能只是「还没写下来」—— 假绿。
  - 该文件**超出 T06 原票面「不起真实端口」的声明**（只增测试、不改生产代码），
    已在票面 §一 与 §三 显式登记（见 T06 行）。
- **未跑**：全量集成（`tests/integration/`，含 database / redis 子目录）——
  需要外部 PostgreSQL / Redis 测试实例，本阶段不触碰这两条路径，无回归面；
  **评测集**不存在。
  （阶段收尾复核时**全量单元已跑**：591 passed / 4 skipped，skip 为
  Phase 0.5C-01 遗留的 CHECK 约束跳过，与本阶段无关。**复核后补跑**：
  单元 597 passed / 4 skipped，集成 API 36 passed。）

---

## 明确不在本次范围内的内容

| 项 | 说明 |
|---|---|
| 用户认证与 JWT | Phase 1 能力；上下文刻意不含身份信息 |
| RBAC 权限控制 | Phase 1 能力；平台权限三层体系与本模块无关 |
| 多租户上下文 | `tenant_id` 属于认证后的可信身份，由服务端注入，不在请求上下文里 |
| 分布式链路追踪平台 | 本次**明确不引入**独立 Trace ID（D5），理由已论证 |
| OpenTelemetry / Jaeger / Tempo | 与追踪平台同批排除；Phase 7 可观测性再决策 |
| 业务审计系统 | 需要身份与业务语义；当前 `client_host` 不参与任何判定 |
| Rate Limit / 限流 | 需要身份、租户配额与可靠计数（Redis 语义），不在本模块 |
| SSE 请求上下文 | 长连接的生命周期与普通请求不同，需单独设计（Phase 1 聊天前端落地时） |
| Agent Runtime / Session / Task | Phase 2 能力；本模块只负责在接入层把上下文准备好 |
| 数据库结构变更 | 本次不涉及任何表；`ExecutionContext.request_id` 的传递属 Phase 2 |
| 独立 Reranker / 向量库 / 消息队列客户端 | 与本模块无关 |
| 改写既有中间件顺序或职责 | 现有顺序已验证正确，本次只做增量 |
| 新增配置项 | 沿用既有三项配置（D16） |

---

## Further Notes

### 一、与任务书「不修改现有代码」的处理

任务书要求「不修改现有代码」。本次的判断是：**该约束用于约束「本次是设计任务、不落地实现」，以及「不得重构既有结构」**。G1 / G2 / G4 / G5 四项缺口的修复无法在完全不触碰既有文件的前提下完成（校验日志在 `errors.py`，异常去重依赖 `errors.py` 与 `logging/setup.py` 的配合，上下文建立点在 `middleware.py`）。因此本 Spec 选择**把改动压到 5 处、逐条列举、每处都标注「既有对外行为是否变化」**（D17），而不是回避缺口或做结构性重写。若维护者坚持零改动，则 A6 / A7 / A8 三条验收标准无法达成 —— 这一取舍需要显式承认。

### 二、实现顺序建议（供后续拆 Ticket 参考，本次不拆）

1. `shared/request_context.py`（上下文数据类 + 持有者）+ `shared/exceptions/` 标记 —— 纯增量，无行为变化；
2. 日志 Filter 两个 + `configure_logging` 接入 —— 可独立验证；
3. `middleware.py` 接入上下文绑定 / 清理 + `new_uuid7()`；
4. `errors.py` 校验日志脱敏 + 异常标记；
5. 测试补齐（T1~T17）与既有断言回归。

### 三、后续阶段可承接的接口

- Phase 1（认证）：身份由服务端注入后，可**新增**到 `RequestContext` 的只读字段或独立注入 —— 本次的双写与 `ContextVar` 机制不需要改动。
- Phase 2（Runtime）：`ExecutionContext.request_id`（CLAUDE.md §5.9）可直接取自 `current_request_id()`，**不需要**另造一套传递机制。
- Phase 7（可观测性）：若引入 Langfuse / OpenTelemetry，可把 `request_id` 映射为 trace 属性，**不需要**现在预造 trace_id。

### 四、遗留观察（本次不处理）

- 健康探针请求同样会产生访问日志记录 —— 探针频率高时是日志噪声，但**是否排除探针路径属于日志策略调整，不在本模块范围**。
- `AccessLogMiddleware` 目前记录 method / path / status / duration，但不记录响应体大小 —— 排障时偶有不便，同样属日志策略范畴，本次不动。
