# Phase 0.5E-01 · Ticket 拆分索引

本页是 **Phase 0.5E-01 拆分结果的仓库内索引 + 票面全文**。

- **规格来源** 是
  [`phase-0.5e-01-request-context-and-middleware.md`](./phase-0.5e-01-request-context-and-middleware.md)
  （下称「规格」）。本票集的**唯一需求依据**是该规格 —— 不引入规格未定义的
  业务能力。
- **父票** 是 GitHub Issue
  [`#38`](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/38)
  （Phase 0.5E-01 技术规格）；7 张子票已作为 **sub-issue** 挂在 #38 下，
  依赖边用 GitHub **原生 blocked-by** 表达。
- 与前两阶段（0.5C-01 / 0.5D-01）不同，本页**同时承载票面全文** —— 票面
  可直接进入 TDD，不依赖外部系统即可开工；GitHub 子票为同内容的跟踪副本
  （**票面内容以本页为准**）。
- **架构决策留痕**：本次**不新增 ADR** —— 规格 D18 已确认与 ADR-0015 /
  0020 / 0021 方向一致、无冲突，且 D16 明确不新增配置项、无依赖与表结构
  变更。若实现过程中发现与既有 ADR 冲突，必须**显式提出**而非静默覆盖。

---

## 一、票一览

内部编号 `EA-05E01-Txx` 用于代码注释与提交信息追溯。

| 内部编号 | Issue | 标题 | 依赖（Blocked by） | 实现状态 |
|---|---|---|---|---|
| `EA-05E01-T01` | [#39](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/39) | 跨层请求上下文载体（`shared/request_context.py`） | 无（可立即开始） | **已实现并关票**（`e27fc8a`） |
| `EA-05E01-T02` | [#40](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/40) | 请求上下文接入中间件（建立 / 双写 / 清理 + `new_uuid7()`） | #39 | **已实现并关票**（`3e8a05c` + 复核 `23840ca`） |
| `EA-05E01-T03` | [#41](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/41) | 日志与 Request ID 自动关联（`RequestIdFilter`） | #39、#40 | **已实现并关票**（`cd8416c`） |
| `EA-05E01-T04` | [#42](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/42) | 异常路径日志：异常去重 + 校验失败脱敏 | #40、#41 | **已实现并关票**（`b1d3eab` + 复核 `4684ac3`） |
| `EA-05E01-T05` | [#43](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/43) | 架构守卫扩展（`shared/` 新模块不得越层依赖） | #39、#42 | **已实现并关票**（`6ddf907`） |
| `EA-05E01-T06` | [#44](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/44) | 端到端 HTTP 契约验收 | #41、#42 | **已实现并关票**（`d9d5dc5` + 复核 `4684ac3` / `23840ca`） |
| `EA-05E01-T07` | [#45](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/45) | 阶段文档与索引同步 | #39 ~ #44 全部 | **已实现并关票**（`3a5501f` + 复核 `6d648c0` / `23840ca`） |

> 7 张子票 + 1 张父票均已关闭（父票 #38 承载规格，标题已改为「已实施」）。
> 依赖边已用 GitHub **原生 blocked-by** 表达 —— 前置票未关闭时，后续票在前沿
> 视图中不可领取。

**当前前沿**：#38 ~ #45 **全部已关票**（2026-12-03）—— **Phase 0.5E-01 的代码、
文档与验收证据全部就位**；阶段收尾复核（两组独立核验 + 变异验证）修掉四处问题后
关闭。下一阶段：Phase 1 工程基础与核心 Agent（含最小聊天前端）。

**落地说明**：本阶段**不新增 ADR**（规格 D18）；实现分布在
`shared/request_context.py`、`shared/exceptions/logging_markers.py`、
`infrastructure/logging/{request_id,already_logged}.py`、
`application/api/{middleware,errors}.py` —— 详见
[`phase-0.5e-01-request-context-and-middleware.md`](./phase-0.5e-01-request-context-and-middleware.md)
的规格与 `CLAUDE.md` §7 的阶段落地描述。

> 票的**关闭**由项目负责人决定，不由实现者代办（本次已由负责人确认并关闭）。
>
> **「实现状态」列的同步节奏**：每张票交付后即更新对应行（记录提交号），
> 避免「代码已实现、票面仍写未开工」；规格状态行与 `CLAUDE.md` §7 的阶段
> 落地描述留给 T07 统一收尾。
>
> **T06 的范围补充声明**：T06 原票面「明确不包含」写的是「**不起真实端口**」。
> 阶段复核时为补齐 A7 的**进程级**证据，新增了
> `backend/tests/integration/api/test_uvicorn_real_server.py`（`4684ac3`）——
> 它**起真实 uvicorn 进程**（`port=0` 由操作系统分配，不与任何固定端口冲突），
> 并**还原**进程级日志全局状态。
> 这是**超出票面声明范围**的补充，因此在此**显式登记**（只增测试、
> 不改生产代码、不引入新依赖）。

---

## 二、依赖图

```text
#39 (T01 上下文载体) ─┬─→ #40 (T02 中间件接入) ─┬─→ #41 (T03 日志关联) ─┬─→ #42 (T04 异常路径日志) ─┬─→ #43 (T05 架构守卫) ─┐
                     │                          │                       │                          │                        │
                     │                          └───────────────────────┴──────────────────────────┴─→ #44 (T06 端到端验收) ┤
                     └───────────────────────────────────────────────────────────────────────────────→ #45 (T07 文档同步) ┘
```

**可立即开始**：`#39`（无前置，是唯一的收敛起点）—— **已实现**。
**下一步**：`#40`（依赖 #39）—— **已实现**；其后 `#41` —— **已实现**；
其后 `#42` —— **已实现**；其后 `#43` —— **已实现**；其后 `#44` —— **已实现**；
其后 `#45`（T07）—— **已实现** —— 本阶段全部票据已完成。
**#41 与 #42 串行**：`#42` 需要 `#41` 已把 Filter 接入 `configure_logging` ——
两者都改 `infrastructure/logging/setup.py`，并行会冲突，故显式串行。
**#43 / #44** 在核心行为落地后并行推进；**#45** 收尾。

---

## 三、票面

### EA-05E01-T01：跨层请求上下文载体（`shared/request_context.py`）

**What to build**

一个**跨层通用**的请求上下文载体：服务层 / 工具层 / 基础设施层（未来）都能在
**不改函数签名**的前提下读到「当前请求属于哪一次」，且在请求结束后被彻底清理。

本票只交付**载体本身**（数据类 + 上下文变量持有者），**不接入 HTTP 链路**——
接入由 T02 负责。这样本票是纯增量：无既有行为变化，失败面为零。

- `RequestContext`：冻结数据类，字段恰为四个 —— `request_id` / `method` /
  `path` / `client_host`。
- 上下文持有者：`ContextVar` 的绑定 / 解绑 / 读取入口
  （`current_request_context()` / `current_request_id()`）。

**设计依据**：规格 D6（`ContextVar` + 冻结数据类）、D7（放 `shared/` 不放
`application/`）、D8（与 `scope["state"]` 双写同源同值）、D9（承载内容限定四项）、
D10（不解析代理头）。

**允许修改的代码范围**

- 新增 `backend/src/enterprise_agent/shared/request_context.py`
- 新增 `backend/tests/unit/test_request_context.py`
- `backend/src/enterprise_agent/shared/__init__.py`（如需导出，**只加导出**）

**明确不包含**

- 不修改 `application/api/middleware.py`（T02）、`infrastructure/logging/`（T03）、
  `application/api/errors.py`（T04）
- 不承载请求头 / 请求体 / query string / Cookie / 用户身份 / 租户 / 角色
  （规格 D9）—— 放进去即越界
- 不定义 `Protocol` / `ABC`（规格 D7：`shared/` 只放具体数据类与函数）
- 不引入 `request_context` 的**缓存框架**、不引入 `contextvars` 之外的载体
- 不实现独立 Trace ID（规格 D5：本次明确不引入）
- 不新增配置项（规格 D16）、不新增第三方依赖

**验收标准**

- [ ] `RequestContext` 是冻结数据类，字段集合恰为 `request_id` / `method` /
      `path` / `client_host`；无身份 / 租户 / 请求头 / 请求体字段
- [ ] `client_host` 允许为 `None`（ASGI 未提供对端地址时）
- [ ] 上下文不存在时，`current_request_context()` 返回 `None`、
      `current_request_id()` 返回空值（**不抛异常**）
- [ ] 绑定后可在任意深度读取到同一实例；解绑后读回「无上下文」
- [ ] 解绑用 **token 精确还原**（`ContextVar.reset(token)`）—— 嵌套绑定后
      内层解绑，外层上下文仍可读（不得「置空」）
- [ ] 并发隔离：两个 asyncio Task 各自绑定不同上下文时互不串扰
      （`ContextVar` 按 Task 隔离）
- [ ] `uv run pytest tests/unit/test_request_context.py -q` 全绿
- [ ] `uv run ruff check .` 与 `uv run mypy` 无告警
- [ ] 未新增任何第三方依赖（`pyproject.toml` 无变更）

---

### EA-05E01-T02：请求上下文接入中间件（建立 / 双写 / 清理 + `new_uuid7()`）

**What to build**

`RequestContextMiddleware` 从「只生成一枚裸 `request_id` 字符串」升级为
「建立 / 双写 / 清理完整请求上下文」，并把 ID 生成切到工程统一的 UUID 入口。

请求进入时：生成或沿用合规 ID → 构造 `RequestContext` → 写入
`scope["state"]["request_id"]` **与** `scope["state"]["request_context"]` →
绑定 `ContextVar`。请求结束（含异常路径）时：`finally` 中用 token 解绑。

既有对外行为**保持不变**：响应头 `X-Request-ID` 仍回写、CORS
`expose_headers` 仍含该头、上游合规 ID 仍被沿用、非法 ID 仍静默替换、
中间件注册顺序不动。

**设计依据**：规格 D1（沿用既有 ID 策略）、D2（只接受合规值、非法静默替换
且不回显）、D3（响应头与 CORS 保持）、D4（改用 `new_uuid7()`）、D8（双写
同源同值）、D9、D10；规格「核心组件」表的中间件职责列。

**允许修改的代码范围**

- `backend/src/enterprise_agent/application/api/middleware.py`
- `backend/tests/unit/test_request_context.py`（补中间件侧用例）
- `backend/src/enterprise_agent/shared/request_context.py`（若 T01 留有
  必要的小调整，需在 PR 中说明）

**明确不包含**

- 不改 `application/api/app.py` 的中间件**注册顺序与职责边界**
  （规格「明确不在本次范围内」）
- 不改 `AccessLogMiddleware` 的记录字段与行为
- 不改 `application/api/errors.py`（T04）
- 不动 `infrastructure/logging/`（T03）
- 不新增配置项：沿用既有的请求头名 / 是否接受上游 ID / 长度上限三项
- 不解析 `X-Forwarded-For` / `X-Real-IP`（规格 D10）—— `client_host` 只取
  ASGI scope 的对端地址
- 不把 `client_host` 用于任何判定（限流 / 审计均在范围外）

**验收标准**

- [ ] 请求进入后 `scope["state"]["request_id"]` 与
      `scope["state"]["request_context"]` 均存在，且两者的 `request_id`
      **同值**
- [ ] 上下文中的 `method` / `path` 与 ASGI scope 一致；`path` **不含**
      query string
- [ ] 响应头 `X-Request-ID` 的值与上下文 `request_id` **一致**
- [ ] 正常请求结束后，上下文被彻底清理（读回「无上下文」）
- [ ] **异常路径**同样经过清理（异常沿栈上抛后 `finally` 仍执行）
- [ ] 上游合规 ID 被沿用；非法 / 超长 / 含空白的 ID 被替换，且**原值不出现在
      响应体、响应头与任何日志中**
- [ ] 生成的 ID 匹配 `^[0-9a-f]{32}$`（`new_uuid7().hex`，UUIDv7），
      两次请求的 ID 不同
- [ ] 中间件注册顺序与既有对外行为不变（响应头 / CORS 暴露 / 沿用 / 替换）
- [ ] `uv run pytest tests/unit/test_request_context.py -q` 全绿；
      `tests/unit/test_error_handling.py`（既有 18 个用例）仍全绿
- [ ] `uv run ruff check .` 与 `uv run mypy` 无告警

---

### EA-05E01-T03：日志与 Request ID 自动关联（`RequestIdFilter`）

**What to build**

**任意层级**的日志记录自动带上 `request_id` —— 业务代码只需
`logger.info("...")`，无需手工拼接。

实现方式是在**根 Handler** 上挂一个 `logging.Filter`：当记录**缺失**
`request_id` 字段且当前上下文存在时补写；记录**已自带**该字段时**不覆盖**；
上下文中无请求时不写该字段（**不写空值**）。

既有 `JsonFormatter` 已把 record 额外字段平铺为 JSON 顶层键，因此注入后
`request_id` 直接成为日志 JSON 的顶层字段 —— **不改 Formatter**。

**设计依据**：规格 D11（用 `Filter`，**禁用** `setLogRecordFactory` ——
后者与既有 `extra={"request_id": ...}` 冲突并抛 `KeyError`，已被实测证伪）、
D15（访问日志不记 query string）；规格「日志关联」章节。

**允许修改的代码范围**

- `backend/src/enterprise_agent/infrastructure/logging/`（新增 Filter 模块
  与 `setup.py` 的接入）
- `backend/src/enterprise_agent/infrastructure/logging/__init__.py`（导出）
- `backend/tests/unit/test_request_context.py`（Filter 纯逻辑用例）
- `backend/tests/unit/test_logging_setup.py`（**只新增**用例，既有断言不得修改）

**明确不包含**

- **不使用 `logging.setLogRecordFactory`**（规格 D11，已实测会与既有
  `extra=` 冲突）
- 不改 `JsonFormatter` / `TextFormatter` 的输出格式（既有断言不得修改）
- 不改 `AccessLogMiddleware` —— 它的 `extra={"request_id": ...}` 显式携带，
  Filter 不覆盖，行为不变
- 不改 `configure_logging` 的**幂等**语义（重复调用不叠加 Handler）
- 不引入 `setLogRecordFactory` / 自定义 `Logger` 子类 / 日志中间件框架
- 不做日志级别、采样、脱敏策略（规格明确不涉及）

**验收标准**

- [ ] 上下文存在且 record **无** `request_id` 时，Filter 补写当前上下文的
      `request_id`
- [ ] record **已自带** `request_id`（既有 `extra=` 用法）时**不被覆盖**
- [ ] 上下文中无请求时，record **不带** `request_id` 字段（不写空值）
- [ ] Filter 挂在**根 Handler** 上，且通过 `configure_logging` 接入；
      `configure_logging` 重复调用后 Filter **只挂一次**（幂等）
- [ ] 注入后的 `request_id` 出现在 JSON 日志的**顶层键**
- [ ] 既有 `tests/unit/test_logging_setup.py` 的全部断言继续成立
      （**未修改既有断言**）
- [ ] `uv run pytest tests/unit/test_request_context.py tests/unit/test_logging_setup.py -q` 全绿
- [ ] `uv run ruff check .` 与 `uv run mypy` 无告警

---

### EA-05E01-T04：异常路径日志：异常去重 + 校验失败脱敏

**What to build**

两处刻意的行为修正（规格 D17 明确记录，其余既有行为不变）：

1. **同一个异常只产生一条带上下文的日志记录**。未预期异常由错误边界记录
   一次（含堆栈），随后照旧上抛（ADR-0021 D5 不变）；uvicorn 的
   `run_asgi` 会**无条件**再记一条 "Exception in ASGI application" ——
   同一异常被记录两次，排障时会被误判成「发生了两次故障」。
   解法：**跨层标记 + 过滤** —— 错误边界记录后给异常对象打一个「已被应用层
   记录」的标记；挂在 `uvicorn.error` 记录器上的过滤器遇到**带标记**的
   异常记录直接丢弃，**不带标记**的（未经过错误边界，例如 CORS 层或中间件
   自身抛出的）**照常保留**（绝不丢日志）。
2. **请求体校验失败的日志不回显用户提交的原始值**。既有实现把
   `exc.errors()` 整体写进 DEBUG 日志，其中 `input` 是用户提交的原文
   （例如口令）—— 违反红线 14。改为复用工程内**已经存在**的字段级明细提取
   逻辑（只含 `field` / `type` / `message`），使**日志与返回给调用方的明细
   同源同口径**。

**设计依据**：规格 D12（跨层标记 + `uvicorn.error` 过滤器）、D13（复用既有
字段级明细提取）、D14（业务异常 `details` 的脱敏是**调用方契约**，平台不代为
脱敏）、D15；规格「避免敏感信息进日志」与「异常处理与上下文清理」章节。

**允许修改的代码范围**

- `backend/src/enterprise_agent/shared/exceptions/`（新增异常日志标记原语）
- `backend/src/enterprise_agent/infrastructure/logging/`（新增
  `AlreadyLoggedExceptionFilter` 及其接入）
- `backend/src/enterprise_agent/application/api/errors.py`
- `backend/tests/unit/test_error_handling.py`（**只新增**用例，既有断言不得修改）
- `backend/tests/unit/test_request_context.py`（标记 / 过滤器纯逻辑用例）

**明确不包含**

- 不改「异常照旧上抛」的语义（ADR-0021 D5）—— 错误边界记录后**继续 raise**
- 不改错误信封的结构与字段（ADR-0020 D2）
- 不改 `_extract_field_details` 的**既有**返回口径（只**复用**它）
- **不**对业务异常的 `details` 做通用脱敏（规格 D14：`details` 是自由结构，
  通用脱敏无法穷举；平台级保证只覆盖**请求派生数据**）
- 不改访问日志的记录字段（只记 path，不记 query string —— 现状已满足）
- 不关闭 uvicorn 的 `run_asgi` 记录行为（那是代码行为，无法关闭）——
  只用过滤器丢弃**已标记**的那条
- 不动 `application/api/middleware.py`（T02）、不动 `deps.py`
- 不新增配置项、不新增依赖

**验收标准**

- [ ] 错误边界记录堆栈后给异常对象打上「已记录」标记，并**照旧上抛**
- [ ] 带标记异常的 uvicorn 记录被丢弃；**不带标记**的 uvicorn 异常记录
      **保留**
- [ ] 非异常类的 uvicorn 日志**不被丢弃**
- [ ] 过滤器挂在 `uvicorn.error` 记录器上（该记录器由 `configure_logging`
      清空 handler 并 `propagate=True`，因此 Filter 必须挂在**记录器**上
      才能对 uvicorn 自己的 `logger.error(...)` 生效）
- [ ] 校验失败日志**不含**用户输入原值（含口令字样）；日志明细与返回给
      调用方的字段级明细**同源同口径**（`field` / `type` / `message`）
- [ ] 错误信封的 `request_id`、响应头 `X-Request-ID`、异常日志中的
      `request_id` **三处同源一致**
- [ ] 既有 `tests/unit/test_error_handling.py` 的全部断言继续成立
      （**未修改既有断言**）
- [ ] `uv run pytest tests/unit/test_error_handling.py tests/unit/test_request_context.py -q` 全绿
- [ ] `uv run ruff check .` 与 `uv run mypy` 无告警

---

### EA-05E01-T05：架构守卫扩展（`shared/` 新模块不得越层依赖）

**What to build**

把「新增的 `shared/` 模块不得引入越层依赖」从**口头约定**变成**静态守卫**。

本次新增了两个跨层模块：`shared/request_context.py`（被接入层写、被基础设施层
读）与 `shared/exceptions/` 的异常日志标记原语（被接入层写、被基础设施层读）。
一旦有人让 `shared/` 反向依赖 `application/`（接入层）或 `infrastructure/`，
日志 Filter 就会反向依赖接入层 —— 违反分层依赖方向（规格 D7）。

守卫基于 `ast` 静态判定（沿用既有 `tests/unit/test_architecture_imports.py`
的形态），**不新增守卫框架**。

**设计依据**：规格 D7、T17 / A13；`enterprise-backend-testing` §10
「架构边界调整 → 静态检查全量」。

**允许修改的代码范围**

- `backend/tests/unit/test_architecture_imports.py`（新增规则与用例）
- 如守卫需要，**只允许**在既有 `扫描目录` / `收集导入` 辅助函数内做增量扩展

**明确不包含**

- 不新增守卫框架 / 不引入新依赖（如 `import-linter`）
- 不修改既有五条规则的判定口径（既有断言不得修改）
- 不把守卫扩展到本次范围之外（认证 / 租户 / Runtime / Harness 目录的细致
  归属规则属后续阶段）
- 不新增 ADR

**验收标准**

- [ ] 新增规则能检出 `shared/` 模块 import `application/` 的情形（用例
      **正例**必须被检出）
- [ ] 现有合法形态（`shared/` import 标准库 / `shared.utils` /
      `shared.enums`）**不误报**（用例**反例**）
- [ ] 守卫对 `infrastructure/logging/` 读取 `shared/request_context.py`
      **不判违规**（基础设施 → shared 是合法的下行依赖）
- [ ] 既有规则的全部用例仍全绿（**未修改既有断言**）
- [ ] `uv run pytest tests/unit/test_architecture_imports.py -q` 全绿
- [ ] `uv run ruff check .` 与 `uv run mypy` 无告警

---

### EA-05E01-T06：端到端 HTTP 契约验收

**What to build**

以**进程内 ASGI 调用**（既有 `tests/_support/asgi.py` 的 `asgi_client` 与
会话级 `app` 夹具）为唯一接缝，从 HTTP 入口一路观察**响应头、响应体与日志
输出**，把规格的跨切面场景固化成回归测试。

本票只做**跨模块的场景验收**；各模块的单元级用例已在 T01~T04 随票交付，
不在此重复。

**设计依据**：规格「测试接缝」与「覆盖矩阵」（T1~T17）、验收标准
A1~A14；`enterprise-backend-testing` §10（API 层改动 → `integration` 进程内
ASGI 调用）。

**允许修改的代码范围**

- 新增 `backend/tests/integration/api/test_request_context.py`
- `backend/tests/integration/api/conftest.py`（**仅**在需要时补夹具，
  例如捕获日志记录用的 handler 夹具）
- `backend/tests/conftest.py`（**仅**在需要时补夹具）

**明确不包含**

- 不 mock 中间件、不 mock 日志系统、不起真实端口（既有进程内 ASGI 接缝已足够）
- 不引入 `fastapi.testclient`（与本仓库锁定的 `httpx` 家族分叉）、不引入
  `fakeredis` 之类的新依赖
- 不跑全量单元 / 全量集成 / 评测集 —— 本次不触碰数据库、Redis、RabbitMQ
  路径，无回归面（规格「必跑测试集」）
- 不改既有测试断言
- 不实现 SSE / 认证 / 租户场景（明确不在本次范围内）

**验收标准**

- [ ] **T1/T3**：无上游 ID 时响应头有 `X-Request-ID`，值为 32 位小写十六进制
- [ ] **T2**：上游合规 ID 被沿用，响应头 == 上游值
- [ ] **T4/T5**：上游 ID 非法（含空格 / 换行 / 中文）或超长时被替换；
      **响应体、响应头与日志中均不含原值**
- [ ] **T6**：响应头 ID 与错误信封 ID 一致；CORS `expose_headers` 含该头
- [ ] **T7**：未预期异常返回 500 统一信封（信封含 `request_id`），异常
      **照旧上抛**（ADR-0021 D5），应用层日志中该异常**只出现一次**
- [ ] **T8**：异常日志记录带 `request_id` 字段（JSON 顶层键），且与响应头一致
- [ ] **T9**：并发发起 N 个请求，各自带**各自**的 ID，服务端读到的不串号
- [ ] **T10**：请求完成后调用方读到「无上下文」
- [ ] **T11**：`/health/live`、`/health/ready` 及弃用别名行为不变，仍带
      请求头（探针配置无需调整）
- [ ] **T15**：校验失败日志**不含**用户输入原值（含口令字样），明细含
      `field` / `type` / `message`
- [ ] **T16**：两次请求的 ID 不同，且均匹配既有正则与长度上限
- [ ] 报告**如实区分**「跑了」与「没跑」的测试项；未跑的段写「未跑」
- [ ] 最小充分测试集全绿：

      ```bash
      uv run pytest tests/unit/test_request_context.py \
                    tests/unit/test_error_handling.py \
                    tests/unit/test_logging_setup.py \
                    tests/unit/test_architecture_imports.py -q
      uv run pytest tests/integration/api/ -q
      ```

- [ ] `uv run ruff check .` 与 `uv run mypy` 无告警

---

### EA-05E01-T07：阶段文档与索引同步

**What to build**

把本阶段的落地事实写回仓库文档，使「代码状态 ↔ 文档状态」一致。

**允许修改的代码范围**

- `CLAUDE.md`（§7「项目结构」中本阶段的落地描述段落）
- `docs/development/phase-0.5e-01-request-context-and-middleware.md`
  （状态从「待人工确认」更新为已确认 / 已实现）
- `docs/development/phase-0.5e-01-tickets.md`（本页：补 Issue 号与实现状态）

**明确不包含**

- **不新增 ADR**（规格 D18：与既有 ADR 方向一致，无冲突需要新决策）
- 不新增审计文档 / 阶段总结报告
- 不修改规格的技术内容（发现规格与实现冲突时**回写规格**并显式说明）
- 不动架构基线文档（`Enterprise Agent V2.0 架构与实现设计文档.md`）

**验收标准**

- [x] `CLAUDE.md` 的阶段落地描述与实际代码状态一致（含新增模块路径）
- [x] 规格文档状态更新为已确认，且**未擅自改写**其技术内容
- [x] 本页「票一览」补齐 Issue 号与实现状态
- [x] 文档中不出现「已通过」但实际未跑的测试声明

**实际落地**（T07 实施记录）

- `CLAUDE.md` §7 新增「Phase 0.5E-01 已落地（统一请求上下文与中间件）」段落，
  列出本阶段的新增 / 修改模块路径、不变量与**未落地**项；§11 的依赖现状句
  同步补入「统一请求上下文/中间件」。
- 规格文档页眉状态由「待人工确认」更新为「已确认（已实现）」，**交付性质**
  一行改为指向本页（规格页不再自称「唯一交付物」）；A1~A14 验收清单勾选，
  并追加「验收证据的层次区分」小节 —— 明确「uvicorn 重复记录被丢弃」只有
  单元层证据、「未跑全量」。
- 本页「票一览」的 T07 行与「当前前沿」「推荐实施顺序」同步为已实现。
- 规格的**技术内容**（D1~D18、覆盖矩阵、流程图、测试策略）**未作改写**。

**本次执行的测试**（如实记录）：

```text
uv run pytest tests/unit/test_request_context.py tests/unit/test_error_handling.py \
                tests/unit/test_logging_setup.py tests/unit/test_architecture_imports.py -q
  → 107 passed
uv run pytest tests/integration/api/ -q
  → 28 passed
uv run ruff check .    → All checks passed!
uv run mypy            → Success: no issues found in 135 source files
```

> **计数订正**（复核后）：以上是 **T07 交付时点**的实测值。随后新增了
> `test_uvicorn_real_server.py`（`4684ac3`）与 `test_middleware_contracts.py`
> （见「复核后补跑」小节），计数随之变化 —— 引述时**以最新实测为准**。

**未跑**：全量单元 / 全量集成 / 评测集 —— 本阶段不触碰数据库、Redis、
RabbitMQ 路径，无回归面（沿用规格「必跑测试集」的判断）。

**阶段收尾复核**（全部 7 张票实现完成后执行的一次性回归）：

```text
uv run pytest tests/unit -q          → 591 passed, 4 skipped
uv run pytest tests/integration/api -q → 28 passed
uv run ruff check .                   → All checks passed!
uv run mypy                           → Success: no issues found in 135 source files
```

4 个 skip 是 `tests/unit/test_orm_models.py` 里 Phase 0.5C-01 遗留的
「CHECK 约束无 IN 形式」跳过，与本阶段无关。

**复核后补跑**（补齐 A7 的进程级证据、补 A9/A11/D10 三处缺失守护、
修空白 ID 偏差与一个正则缺陷之后）：

```text
uv run pytest tests/unit -q           → 597 passed, 4 skipped
uv run pytest tests/integration/api -q → 36 passed
uv run ruff check .                   → All checks passed!
uv run mypy                           → Success: no issues found in 137 source files
```

**仍未跑**：全量集成（`tests/integration/`，含 database / redis 子目录）——
需要外部 PostgreSQL / Redis 测试实例，本阶段不触碰这两条路径，无回归面；
**评测集**不存在。

**复核发现的缺口与处置**（三项，均已修）：

1. **空白 ID 偏差**（规格 D2 / A3）：原实现先 ``value.strip()`` 再校验 ——
   ``" abc "`` 会被裁成 ``"abc"`` **沿用**，既不是「丢弃替换」也不是「原样沿用」，
   是规格未定义的第三种行为；且不同 HTTP 客户端（是否自动去 OWS）会得到不同的
   ``request_id``。→ **改为一律不裁剪**：含**任何**空白整体非法。
2. **正则缺陷（安全）**：``^[A-Za-z0-9_-]+$`` 中的 ``$`` 在 Python 里匹配
   「末尾**或末尾换行之前**」—— ``"abc-123\n"`` 会被判为**匹配**！一个带换行的
   客户端可控值就能进入响应头与日志 —— **日志注入**。→ 改用 ``\Z``。
3. **三处「有编号无守护」**：A9（访问日志不含 query string）、A11（中间件注册
   顺序）、D10（``client_host`` 不采信代理头）此前**只有实现、没有断言** ——
   改了代码测试不会红。→ 新增 `tests/integration/api/test_middleware_contracts.py`
   补上守护，并逐条做**变异验证**（顺序反转 / 访问日志记 query string /
   采信代理头 三种变异均会变红）。

复核结论：本阶段代码与文档一致；本阶段改动的 15 个文件全部在 D17 的最小
改动清单范围内（`shared/request_context.py`、`shared/exceptions/`、
`infrastructure/logging/`、`application/api/middleware.py`、
`application/api/errors.py` 及对应测试），`application/api/app.py`、
`application/api/deps.py`、`pyproject.toml`、`uv.lock`、SQL 脚本**均未改动**
（A11 / A12 成立）。

---

## 四、规格 → Ticket 覆盖对照

### 4.1 验收标准 A1~A14

| 规格验收 | 覆盖票 |
|---|---|
| A1 无上游 ID 时生成合规 ID（32 位小写十六进制 / UUIDv7） | T02、T06 |
| A2 上游合规 ID 被沿用 | T02、T06 |
| A3 非法 / 超长 / 含空白 ID 被替换且原值不出现 | T02、T06 |
| A4 上下文可读四字段，且不含敏感与身份字段 | T01、T02 |
| A5 并发不串扰 + 请求结束彻底清理 | T01、T02、T06 |
| A6 任意层级日志自动带 `request_id`，三处一致 | T03、T04、T06 |
| A7 同一次异常只一条日志；异常照旧上抛；未过边界的异常不丢日志 | T04、T06 |
| A8 校验失败日志不含用户原始值，与信封明细同源 | T04、T06 |
| A9 访问日志不含 query string；启动 / 关闭期日志不带 `request_id` | T02、T03、T06 |
| A10 Health 探针行为与响应头不变 | T02、T06 |
| A11 中间件顺序与职责边界不变；`get_request_id` 语义不变 | T02、T06 |
| A12 无新增依赖 / 配置项 / 表结构变更；既有断言未被修改 | 全部票 |
| A13 `shared/` 新模块无越层依赖，架构守卫通过 | T05 |
| A14 既有错误处理与日志断言继续成立；新增用例覆盖 T1~T17 | T03、T04、T05、T06 |

### 4.2 覆盖矩阵 T1~T17

| 规格场景 | 归属 | 覆盖票 |
|---|---|---|
| T1 无上游 ID | integration | T02、T06 |
| T2 上游 ID 合规 | integration | T02、T06 |
| T3 上游 ID 缺失 | integration | T02、T06 |
| T4 上游 ID 非法 | integration | T02、T06 |
| T5 上游 ID 超长 | integration | T02、T06 |
| T6 响应头回写 / CORS 暴露 | integration | T02、T06 |
| T7 异常请求（500 信封 + 照旧上抛 + 只记一次） | integration | T04、T06 |
| T8 异常日志关联 | integration | T04、T06 |
| T9 并发上下文隔离 | integration | T01、T06 |
| T10 请求结束上下文清理 | integration | T01、T02、T06 |
| T11 Health 路由兼容 | integration | T02、T06 |
| T12 日志字段关联 | unit + integration | T03、T06 |
| T13 Filter 幂等 / 不覆盖 | unit | T03 |
| T14 异常标记与去重 | unit | T04 |
| T15 校验失败脱敏 | integration | T04、T06 |
| T16 ID 格式与唯一性 | unit + integration | T02、T06 |
| T17 架构守卫 | unit（静态检查） | T05 |

### 4.3 规格决策 D1~D18

| 规格决策 | 覆盖票 |
|---|---|
| D1 Request ID 沿用既有实现 | T02 |
| D2 上游 ID 接受边界（合规才收、非法静默替换不回显） | T02、T06 |
| D3 响应头 / CORS `expose_headers` 保持 | T02、T06 |
| D4 改用 `new_uuid7()`（ADR-0015 唯一入口） | T02 |
| D5 本次不引入独立 Trace ID | T01（明确不包含）、T06 |
| D6 `ContextVar` + 冻结数据类 | T01 |
| D7 上下文放 `shared/`，`shared/` 内不定义 Protocol / ABC | T01、T05 |
| D8 `scope["state"]` 与 `ContextVar` 双写同源 | T02 |
| D9 承载内容限定四项 | T01、T02 |
| D10 不解析代理头 | T02 |
| D11 日志注入用 `Filter`，禁用 `setLogRecordFactory` | T03 |
| D12 异常去重：跨层标记 + `uvicorn.error` 过滤器 | T04 |
| D13 校验失败日志复用既有字段级明细 | T04 |
| D14 业务 `details` 脱敏是调用方契约 | T04 |
| D15 访问日志只记 path | T02、T04 |
| D16 不新增任何配置项 | 全部票 |
| D17 必要的最小改动清单 | T01~T04 |
| D18 与既有 ADR 的关系（不新增 ADR） | T07 |

---

## 五、代码中的编号约定

代码注释里出现的 `Phase 0.5E-01 · EA-05E01-Txx`，按本页对照即可定位到票：

| 位置 | 编号 | Issue |
|---|---|---|
| `backend/src/enterprise_agent/shared/request_context.py` | `EA-05E01-T01` | #39 |
| `backend/src/enterprise_agent/application/api/middleware.py` | `EA-05E01-T02` | #40 |
| `backend/src/enterprise_agent/infrastructure/logging/`（`RequestIdFilter`） | `EA-05E01-T03` | #41 |
| `backend/src/enterprise_agent/shared/exceptions/`（异常日志标记） | `EA-05E01-T04` | #42 |
| `backend/src/enterprise_agent/infrastructure/logging/`（`AlreadyLoggedExceptionFilter`） | `EA-05E01-T04` | #42 |
| `backend/src/enterprise_agent/application/api/errors.py` | `EA-05E01-T04` | #42 |
| `backend/tests/unit/test_architecture_imports.py` | `EA-05E01-T05` | #43 |
| `backend/tests/integration/api/test_request_context.py` | `EA-05E01-T06` | #44 |
| `backend/tests/integration/api/test_uvicorn_real_server.py` | `EA-05E01-T06`（补充） | #44 |
| `backend/tests/integration/api/test_middleware_contracts.py` | `EA-05E01-T06`（补充） | #44 |

约定：

- 新增代码若服务于某张票，在模块或文件顶部 docstring 标注
  `（Phase 0.5E-01 · EA-05E01-Txx）`；
- 提交信息引用票号，票面内容以本页为准。

---

## 六、推荐实施顺序

1. **T01** —— 纯增量、零行为变化，先把载体落地并用单元测试钉死语义
   （含并发隔离与 token 还原）。**已实现 `e27fc8a`**
2. **T02** —— 把载体接进中间件；这是第一次出现**可观测行为变化**，
   既有断言必须全绿。**已实现 `3e8a05c`**
3. **T03** —— 挂 Filter；此后任意层级日志自动带 `request_id`。
   **已实现 `cd8416c`**
4. **T04** —— 两处刻意的行为修正（去重 / 脱敏），触及本阶段唯一的安全
   红线（口令进日志）。**已实现 `b1d3eab`**
5. **T05** / **T06** —— 可并行：前者是静态守卫，后者是跨切面端到端验收。
   **T05 已实现 `6ddf907`；T06 已实现 `d9d5dc5`**（复核后补 `4684ac3`：
   真实 uvicorn 进程级去重验收）
6. **T07** —— 收尾同步文档。**已实现 `3a5501f`**（复核 `6d648c0`）

---

## 七、拆分阶段的未决项（非阻塞）

| # | 事项 | 处理位置 | 说明 |
|---|---|---|---|
| 1 | `uvicorn.error` 记录器上 Filter 的**挂载位置**（记录器级 vs handler 级） | T04 | 规格已定「挂在 `uvicorn.error` 记录器上」。实现时注意 `configure_logging` 会清空该记录器的 handler 并置 `propagate=True`，因此**记录器级** Filter 是让 uvicorn 自己的 `logger.error(...)` 生效的唯一位置；T04 验收标准已写明。**已落地**：记录器级，`configure_logging` 幂等挂载（先摘旧再挂新）。 |
| 2 | 异常「已记录」标记的**载体形态**（异常对象属性 / 弱引用集合 / 其他） | T04 | 规格只要求「跨层标记」，未规定形态。实现时选**不引入内存泄漏**的形态（异常对象属性最简），并在票内说明取舍。**已落地**：异常对象私有属性 `_enterprise_agent_logged`。取舍 —— **内置异常实例不支持弱引用**（`weakref.ref(RuntimeError())` 抛 `TypeError`），弱引用集合方案不成立；异常实例自带 `__dict__`，属性标记最简且不引入任何生命周期管理（标记随实例走，实例回收即消失）。 |
| 3 | 异常去重的**端到端可观测性** | T04、T06 | 进程内 ASGI 调用**不经过** uvicorn 的 `run_asgi`，因此「uvicorn 那条重复记录被丢弃」**在进程内接缝下**只能由单元层过滤器用例直接判定（T14）；T06 的端到端断言只能覆盖「应用层只记一条」。报告须如实区分这两层。**已落地（补跑后）**：除 T06 的 `test_T7_同一异常只记录一条`（应用层只记一条）外，**新增真实 uvicorn 进程级证据** —— `tests/integration/api/test_uvicorn_real_server.py`（提交 `4684ac3`）起真实服务（`port=0` 由 OS 分配），以三观测点区分「生成 / 分发 / 传播」。**注意**：该文件**超出 T06 原票面「不起真实端口」的声明**（只增测试、不改生产代码），已在本页 §一 T06 行与规格「验收证据的层次区分」显式登记。 |
| 4 | `shared/exceptions/` 里标记原语的**模块落位** | T04 | 规格写「`shared/exceptions/`（增量）」。允许在该包内新增子模块或并入 `__init__.py`，但必须保持 `shared/` 内**不定义 Protocol / ABC**（D7）。**已落地**：新增子模块 `shared/exceptions/logging_markers.py`，`__init__.py` 只做导出（沿用包内既有「只放跨层基类 + 导出」的写法）。 |
| 5 | 是否需要为「上下文缺失」提供**兜底日志字段** | T01、T03 | 规格明确「无上下文时不写该字段，不写空值」—— 已定，实现时不得改。 |

### 阶段复核后新增登记的遗留观察（Phase 1+，非本阶段范围）

以下两项在阶段复核时登记，**本阶段不做**、**无测试守护**，需在后续阶段处理：

| # | 事项 | 建议处理阶段 | 说明 |
|---|---|---|---|
| 6 | 健康探针请求同样产生访问日志 —— 探针高频时是噪声 | Phase 1+ | 属**日志策略**调整（是否排除探针路径），不在本模块范围。决策点：排除探针路径 vs 降低探针路径的日志级别 —— 后者更保守，不丢日志。 |
| 7 | `AccessLogMiddleware` 不记录响应体大小 | Phase 1+ | 排障时偶有不便。属日志策略范畴。注意与红线 14 保持距离：记录**大小**（字节数）不记录**内容**。 |

> 这两项与规格文档「四、遗留观察（本次不处理）」一一对应 —— 那里是**规格侧**
> 的登记，这里是**票面侧**的登记，两处保持同步。
