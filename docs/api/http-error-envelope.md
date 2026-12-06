# HTTP 错误信封契约

- **状态**：生效中
- **来源**：[ADR-0020 D2](</docs/adr/0020-fastapi-application-skeleton.md>)（信封结构）、[ADR-0021 D2](</docs/adr/0021-fastapi-skeleton-supplementary-decisions.md>)（`details` 扩展）
- **适用范围**：Application Layer 的 HTTP 接入层（`enterprise_agent.application.api`）

## 与工具错误契约的关系

`CLAUDE.md` §5.6 规定的 `ToolResult` / `ToolError` 是**工具调用**契约，面向 Agent；
本文件规定的是 **HTTP 接入层**契约，面向前端与外部业务系统。

两者**共用**统一错误分类枚举（`enterprise_agent.shared.enums.ErrorCategory`），
但**不共用数据结构** —— 调用方不要假设两者可以互换。

## 信封结构

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "category": "VALIDATION_ERROR",
    "message": "请求参数校验失败",
    "request_id": "3f2a1c8e9b7d4a6f8c0e1d2b3a4c5d6e",
    "details": { "fields": [ { "field": "body.数量", "type": "int_parsing", "message": "Input should be a valid integer" } ] }
  }
}
```

| 字段 | 必需 | 说明 |
|---|---|---|
| `code` | 是 | 稳定错误码，供调用方做分支判断。**不要依赖 `message` 文本** |
| `category` | 是 | 统一错误分类，取值见 `ErrorCategory` |
| `message` | 是 | 面向调用方的安全描述，不含堆栈、凭据、内部路径 |
| `request_id` | 是 | 请求追踪 ID，与服务端日志一一对应；也回写为 `X-Request-ID` 响应头 |
| `details` | 否 | 调用方视角的补充明细（ADR-0021 D2） |

## `details` 的填充规则

| 场景 | HTTP 状态码 | `details` |
|---|---|---|
| 请求参数校验失败 | 422 | **始终返回** `{"fields": [...]}` —— 字段路径、错误类型、提示文案；**不回显用户输入值** |
| 业务异常（`EnterpriseAgentError`） | 由异常决定 | **仅非生产环境**返回业务诊断明细；生产环境恒省略 |
| 框架级 HTTP 异常（404 / 405 等） | 由异常决定 | 不返回 |
| 未知异常 | 500 | 不返回 —— 堆栈与异常内容只进日志 |

`details` **只承载面向调用方的安全信息**。内部诊断信息（堆栈、连接串、凭据、内部路径）
一律只进日志，不进响应体（`CLAUDE.md` §4 红线 14、§5.6）。

## 错误分类与状态码映射

| `category` | HTTP 状态码 |
|---|---|
| `VALIDATION_ERROR` | 400（语义校验失败）/ 422（请求参数校验失败） |
| `AUTHENTICATION_ERROR` | 401 |
| `PERMISSION_DENIED` | 403 |
| `APPROVAL_REQUIRED` | 409 |
| `RESOURCE_NOT_FOUND` | 404 |
| `RATE_LIMITED` | 429 |
| `TIMEOUT` | 504 |
| `UPSTREAM_ERROR` | 502 / 503 |
| `INTERNAL_ERROR` | 500 |

**`UPSTREAM_ERROR` 下的两种 `code`**：分类相同不代表语义相同 ——
调用方按 `code` 分支，不看 `message` 文本。

| `code` | HTTP 状态码 | 语义 |
|---|---|---|
| `UPSTREAM_ERROR` | 502 | **上游返回了失败结果**（业务系统 / 上游服务执行失败） |
| `DEPENDENCY_UNAVAILABLE` | 503 | **依赖此刻不具备**（Redis 未启用 / 已释放）—— 服务本身正常，调用方重试有意义 |

## Agent 端点的稳定错误码

Phase 1.0 的 Agent 端点（`POST /api/v1/agent/execute`）引入下列**稳定错误码** ——
调用方**按 `code` 分支**，不看 `message` 文本。

| `code` | HTTP 状态码 | `category` | 语义 |
|---|---|---|---|
| `MODEL_UPSTREAM_ERROR` | 502 | `UPSTREAM_ERROR` | **模型上游返回失败或不可达** —— 含非 2xx、报文不可解析、连接失败、地址畸形 |
| `MODEL_RATE_LIMITED` | 429 | `RATE_LIMITED` | **模型上游限流**（HTTP 429）—— 稍后重试有意义 |
| `MODEL_TIMEOUT` | 504 | `TIMEOUT` | **模型调用超时**（单次调用超时上限） |
| `MODEL_NOT_CONFIGURED` | 503 | `UPSTREAM_ERROR` | **模型接入参数未配置** —— 部署形态，进程照常启动 |
| `AGENT_EXECUTION_TIMEOUT` | 504 | `TIMEOUT` | **本次执行超出总执行时长** |
| `AGENT_MAX_ITERATIONS_EXCEEDED` | 400 | `VALIDATION_ERROR` | **本次执行超出迭代预算** —— 简化请求后重试 |

**`MODEL_NOT_CONFIGURED` 的实际落点**：它由 Integration 层抛出，
在**服务层**被翻译为 `DEPENDENCY_UNAVAILABLE`（503）—— 因为「HTTP 语义的
翻译权在 Application 层」。调用方看到的 `code` 是 `DEPENDENCY_UNAVAILABLE`；
`MODEL_NOT_CONFIGURED` 是**内部**错误码，不直接出现在响应里。

**依赖不可用优先于入参校验**：FastAPI **先解析依赖、再校验请求体** ——
身份提供方未装配时，依赖注入先抛 503，请求体的 422 与空白串的 400
**根本走不到**。这是有意为之：服务在「身份提供方未装配」时**整体不可用**，
此时报 503（服务不可用）比报 422（你的参数错了）更贴近真实 ——
调用方改参数并不能让服务变得可用。

## 登录端点的稳定错误码

Phase 1.1 的登录端点（`POST /api/v1/auth/login`）引入下列**稳定错误码** ——
调用方**按 `code` 分支**，不看 `message` 文本。

| `code` | HTTP 状态码 | `category` | 语义 |
|---|---|---|---|
| `AUTHENTICATION_ERROR` | 401 | `AUTHENTICATION_ERROR` | **凭据无效** —— 租户不存在 / 用户不存在 / 口令错误 / 令牌无效或过期 / 缺少可用的身份来源 |
| `PERMISSION_DENIED` | 403 | `PERMISSION_DENIED` | **凭据有效但当前不可用** —— 租户被禁用，或账号被禁用 / 锁定 |
| `DEPENDENCY_UNAVAILABLE` | 503 | `UPSTREAM_ERROR` | **令牌身份未启用** —— `EA_AUTH_TOKEN_SECRET` 未配置或数据库不可用 |
| `VALIDATION_ERROR` | 422 | `VALIDATION_ERROR` | **请求参数校验失败** —— 缺 `tenant_code` / `username` / `password` |

**「凭据无效」不区分原因**（ADR-0037 D8）—— 租户不存在、用户不存在、
口令错误**共用同一条 401、同一 `code`、同一 `message`**。区分开就等于
给攻击者一个**用户名枚举**的 oracle。

**401 与 403 的区分是有意的** —— 「你的凭据不对」与「你的凭据对，
但这个账号/租户现在不能用」是**两件不同的事**，运维排障需要区分；
而用户**是否存在**（口令错误那一侧）**不区分**。

**时序侧信道也一并抹平** —— 「用户/租户不存在」的路径**同样**跑一次
等价的口令哈希，避免用响应时间区分出「哪些用户名存在」。

**403 不覆盖 401 的三种情形** —— 租户被禁用是**租户编码**（公开的业务
标识，用户自己填的）上的状态，「你的租户被停用了」是**可行动**的信息
（找管理员），与「你的口令不对」不同。

## 探针路径

规范路径（不在 `/api/v1` 版本前缀之下）：

| 端点 | 语义 |
|---|---|
| `GET /health/live` | 存活 —— 只判断进程是否正常，**不挂任何依赖注入**；**恒 200** |
| `GET /health/ready` | 就绪 —— 阶段 ∧ **关键依赖**探测无失败 ∧ 关键资源未释放；可选依赖失败**不**阻断（结果落在独立分区） |

`/healthz` 与 `/readyz` 是**弃用别名**（ADR-0021 D1），仅为兼容既有编排配置保留，
不出现在 OpenAPI 中。新增编排配置一律使用规范路径。

**就绪响应的形状**（ADR-0025）：顶层恒为
`{status, environment, phase, checks, optional}` —— `checks` 是**判定项**
（每项参与 200 / 503 判定），`optional` 是**非判定项**（可选依赖，不参与判定）；
两类项**物理隔离**，不混列。`configuration` 项恒存在且恒为 `ok`。

**就绪探针自身故障 → 500**（不是 503）：503 表示「依赖不可用、服务正常」，
500 表示「应用缺陷」—— 两者不可混同。

## 客户端约定

* 按 `request_id` 报障 —— 服务端日志中可直接定位；
* 只需解析四个必需字段；`details` 出现与否取决于场景；
* 错误响应**不含**堆栈与内部细节（生产环境恒不含）。
