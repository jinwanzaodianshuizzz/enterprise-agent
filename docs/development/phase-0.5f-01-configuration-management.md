# Phase 0.5F-01 — 统一配置管理与环境配置规范

- **状态**：**已实施并关票**（工单 #55 ~ #61 与规格票 #46 已于 2026-12-04 关闭；实际测试结果见文末「实施结果」）
- **关联 ADR**：[ADR-0020](../adr/0020-fastapi-application-skeleton.md)（FastAPI 应用骨架 —— 配置入口、`EA_` 前缀、`.env` 不加载的裁决）、
  [ADR-0021](../adr/0021-fastapi-skeleton-supplementary-decisions.md)（骨架补充决策 —— `env_file=None`、错误信封）、
  [ADR-0022](../adr/0022-database-access-foundation.md)（数据库访问基础层 —— 连接串整体按机密承载、生产必填）、
  [ADR-0024](../adr/0024-redis-client-foundation.md)（Redis 客户端与基础访问能力 —— 独立连接参数、脱敏出口）
- **前序阶段**：Phase 0.5E-01（统一请求上下文与中间件）
- **后继阶段**：Phase 1（工程基础与核心 Agent）
- **ADR 说明**：本规格**沿用**上述四份既有 ADR，**不新增 ADR** —— 下列决策均为既有 ADR 在配置面上的具体化，不构成新的架构级分歧。

---

## Problem Statement（背景与目标）

Phase 0.4B 落地了进程级 `Settings`，Phase 0.5D 在其上补了 Redis 配置组。**配置能读、能用，但还不成"管理"**。

本工程当前有**四个事实来源**同时在配置面上起作用，它们的口径互不相同：

1. **`Settings` 类**（`infrastructure/config/settings.py`）—— 唯一的进程级配置载体，26 个字段；
2. **手工维护的机密字段清单** —— `SECRET_FIELDS = {"database_url", "redis_url"}`；
3. **四套脱敏机制** —— 各写各的（详见「当前工程现状」）；
4. **`tests/settings.py` 里的测试配置** —— 独立的一套 `EA_TEST_*` 入口。

由此产生六类具体问题：

* **机密字段靠人手登记**。新增一个 `SecretStr` 字段却忘了加进清单，它就会**明文**进入日志与异常栈 —— 违反 CLAUDE.md §4 红线 11 / 14。清单本身**没有任何守护测试**，加错、漏加都不会被发现。
* **脱敏机制有四种，各自为政**。任何一处漏改，就是一处新的明文泄露路径；而"哪种连接串该怎么掩"的正确答案**没有单一定义**。
* **环境差异散落在代码里**。"哪个环境有什么不同"没有一张可对照的表 —— 现在是 4 个派生属性 + 2 个模型级校验器各自为政。
* **进程内存在两份 `Settings`**。`apps/api/main.py` 构造一份用于监听地址与日志配置，随后以**字符串目标**二次导入 `application/api/main.py`，该模块在**导入期**再构造一份。两者相隔毫秒、值一致，但"uvicorn 监听的地址"与"`app.state.settings`"从此不是同一份对象。
* **compose 与应用侧变量之间没有任何映射**。编排层用 `POSTGRES_USER` / `POSTGRES_PASSWORD` / `REDIS_PASSWORD` 等命名，应用侧要的是 `EA_DATABASE_URL` / `EA_REDIS_URL` **完整连接串**；两份文件靠人脑对齐，改了一边常常忘了另一边。
* **配置模板与配置模型之间没有守护**。`.env.example` 目前**人工核对是完整的**（实测覆盖全部 26 个字段），但**没有任何自动化断言** —— 今后 `Settings` 加字段而模板漏改，CI 不会报，运维上线才发现少一个变量。

本阶段的目标因此明确：**把"进程级配置"收口成一份可信、可守护、可安全打印的单一事实来源**。

---

## 当前工程现状

以下均为**实测**结论（非文档推断）。

### 现状一：配置加载机制已经存在且成型

* 配置载体是 **`pydantic-settings` 的 `BaseSettings` 子类**（pydantic 2.14.4 / pydantic-settings 2.16.3），单类 `Settings`，**26 个字段**；

> **实施后现状**：字段增至 **27 个** —— 新增 `EA_ALLOW_REMOTE_HOSTS`（规格 D5 护栏一的放行开关）。
> 字段级与模型级错误的**聚合**、**错误消息点名环境变量名**见文末「实施结果 · 与规格的偏差」。
* **环境变量前缀 `EA_`**，`case_sensitive=False`，`extra="ignore"`；
* **不加载 `.env` 文件** —— `model_config` 显式 `env_file=None`（ADR-0020 D6 / ADR-0021 D3），且有回归测试锁定「工作目录存在 `.env` 也不被读取」；
* **空串 = 未设置** —— `env_ignore_empty=True` + 一个把空串还原为 `None` 的前置校验器（覆盖"直接构造 `Settings` 并传空串"的场景）；
* **构造参数优先级高于环境变量** —— 测试因此可构造确定性配置。

### 现状二：模块**没有**各自读取环境变量

`src/` 全量检索 `os.environ` / `os.getenv` **零命中**。配置读取**已经收口**在 `Settings`，通过 `app.state.settings` → 依赖注入函数分发到路由与资源层。**这一条无需改造，本阶段只需保持并加守护。**

### 现状三：脱敏机制有**四种**，互不复用

| # | 位置 | 机制 |
|---|---|---|
| 1 | 配置校验异常路径（`settings.py`） | 重建 `ValidationError`，把机密字段的 `input` 换成 `<已脱敏>`、`ctx` 丢弃 |
| 2 | 数据库资源（`database/resource.py`） | 委托 SQLAlchemy 的 `url.render_as_string(hide_password=True)` |
| 3 | Redis 资源（`redis/client.py` 的 `redact_redis_url`，Phase 0.5F-01 后下沉为共享契约） | 自写 `urlsplit` 拆解 + 口令替换 `***`，无法安全脱敏时返回 `<无法脱敏的连接串>` |
| 4 | Redis 连接池（`redis/client.py` 的 `RedactedConnectionPool.__repr__`） | 按**凭据型键集合**（`password` / `username` / `ssl_password` / `credential_provider`）掩码 `connection_kwargs` |

其中 2 是第三方库的权威能力、4 是键级掩码，**机制不同、语义也不同**；1 与 3 才是本仓库自写的两套。

> **实施后现状（EA-05F01-T01 · Issue #55）**：现状三已改造 —— 1 与 3 **共用一份脱敏契约**（`infrastructure/redaction.py`：掩码 `***`、兜底串 `<无法脱敏的连接串>`），机密字段判定改为**类型驱动**；4 的凭据型键集合下沉为**共享定义** `CREDENTIAL_KEYS`；2 保留委托 SQLAlchemy，但渲染失败时改为返回安全占位符而非抛异常。详见 D6 与 ADR-0024 D5-7。

### 现状四：环境差异**没有**矩阵，只有分散的派生属性

* 派生属性 4 个：`is_production`、`use_json_logging`、`openapi_docs_enabled`、`include_error_details`；
* 模型级规则 2 条：生产环境 `EA_DATABASE_URL` 必填、生产环境禁止 CORS 通配来源与携带凭据同时开启；
* **testing 环境没有任何专属规则** —— 应用侧不存在"测试不许连生产库"的护栏（`tests/settings.py` 里只有测试框架自身的本机限制，应用配置这一层是空的）。

> **实施后现状**：环境矩阵已成文 —— 落在 `Settings` 模块 docstring（规格 D5 的矩阵表）
> 与本规格里同一张表；模型级规则由 2 条增至 **4 条**（增两条启动期护栏），
> 并**从 pydantic 校验器里搬出**为集中求值的 `MODEL_LEVEL_RULES`，
> 以便与字段级错误**聚合**（见文末「实施结果 · 与规格的偏差」）。

### 现状五：进程内两份 `Settings`

* `apps/api/main.py` 的 `main()`：`settings = Settings()` → 用于 `host` / `port` / `configure_logging`，随后 `uvicorn.run("enterprise_agent.application.api.main:app", ...)`；
* `enterprise_agent/application/api/main.py`：**模块导入期**执行 `app = create_app()` → `create_app` 内部 `Settings()` **再构造一份**。

> **实施后现状**：已改造 —— `apps/api/main.py` 的 `main()` 改为把**应用对象**
> （而非字符串目标）交给 `uvicorn.run`，进程内**只有一份** `Settings`
> （规格 D7(2) / 验收项 A18）。
>
> **附带补做**（票面 #58 裁决承诺「`redacted()` 随启动日志接入」，实施时未接）：
> `application/api/app.py` 的 **lifespan 启动期**输出**脱敏配置摘要**
> （`extra={"config": settings.redacted()}`）—— 两条部署路径共用、每进程一次。

### 现状六：基础设施配置的读取方式

| 基础设施 | 应用侧配置 | 现状 |
|---|---|---|
| PostgreSQL | `EA_DATABASE_URL` + 5 个池参数 | 已落地（Phase 0.5B），生产必填 |
| Redis | `EA_REDIS_URL` + 4 个连接参数 | 已落地（Phase 0.5D），生产**不强制** |
| RabbitMQ | —— | **应用侧无任何配置项**（编排层已有服务） |
| Milvus | —— | **应用侧无任何配置项**（编排层已有服务） |
| MinIO | —— | **应用侧无任何配置项**（编排层已有服务） |

### 现状七：编排层与应用侧的变量名**没有交集**

`deploy/compose/.env.example` 中**不含任何 `EA_*` 变量**，只含 `POSTGRES_*` / `REDIS_*` / `RABBITMQ_*` / `MILVUS_*` / `MINIO_*`。编排层与应用层各自为政。

> **实施后现状**：已补映射 —— `deploy/compose/.env.example` 增第 6 节
> （「编排变量 → 应用侧变量」对应表 + 推导式样例），
> `backend/.env.example` 在对应处标明编排层变量名（**双向**可对照），
> `deploy/compose/README.md` 增「应用侧变量样例」（开发栈 / 测试栈两套）。
> **两份文件仍不合并、不由脚本生成**（规格 Out of Scope）。

### 现状八：`.env` 与 Git 的边界已经正确

* `.gitignore` 忽略 `.env`（根规则）与 `deploy/compose/.env`；
* `git ls-files` 确认：**只有 `.env.example` 入库**，真实 `.env` **0 个**；
* `.env.example` 中口令位一律为 `CHANGE_ME` 且整行注释掉，**无真实密钥**。

### 现状九：配置测试已有先例

* `tests/unit/test_settings.py` —— 默认值、环境变量覆盖、空串语义、生产必填、CORS 禁令、`.env` 不被读取；
* `tests/unit/test_redis_config.py` —— Redis 连接串校验；
* `tests/unit/test_redis_test_config.py` —— 测试配置入口的单一口径；
* `tests/settings.py` —— **全工程唯一的测试配置入口**，只认 `EA_TEST_*` 前缀，`build_app_settings()` 显式构造确定性配置。

---

## Solution

在**不新增数据库表、不改 DDL、不触碰 Runtime / Harness、不新增任何第三方依赖**的前提下，把进程级配置收口：

1. **统一入口与命名规范** —— 保持单一 `Settings`；确立 `EA_` 前缀 + 大写下划线 + 与字段名一一对应的命名规则，并写进守护测试；
2. **分组与默认值策略** —— 以**代码内分区**表达分组（不引入嵌套模型），确立"每个字段必须有安全默认值""事实来源生产必填、非事实来源可选"的边界；
3. **加载与覆盖规则** —— 只读环境变量、构造参数可覆盖、空串视为未设置；**不加载 `.env` 文件**；
4. **环境隔离** —— 把环境差异显式化为**一张矩阵**，并补两条**启动期拒绝**的护栏；
5. **敏感配置** —— 机密字段改为**类型驱动**自动识别；把两套自写脱敏的**契约**统一（掩码形态与兜底串），消除"正确掩码写法"的多份定义；
6. **应用集成** —— 进程内**单一 `Settings` 实例**；测试覆盖方式与"禁止各自读环境变量"的守护固化；
7. **compose 兼容** —— 补齐编排层变量与应用侧 `EA_*` 的**映射说明与推导式样例**（纯文档与模板，不写生成脚本）。

---

## User Stories

1. As a 后续开发者, I want 有**唯一**的配置入口, so that 我不必在每个模块里各自读环境变量
2. As a 后续开发者, I want 环境变量名与配置字段名**严格一一对应**, so that 看到 `EA_XXX` 就知道对应哪个字段
3. As a 后续开发者, I want 配置按**语义分区**组织, so that 找一项配置不必在一大段平铺字段里翻
4. As a 后续开发者, I want 每个配置项都有**显式安全默认值**, so that 我不用去查文档才知道缺省行为
5. As a 运维负责人, I want 环境变量**覆盖**默认值、构造参数**再覆盖**环境变量, so that 同进程内可控地注入确定性配置
6. As a 运维负责人, I want 空串环境变量被视为"未指定", so that 我用 `EA_LOG_JSON=` 表达"不指定"时进程不会起不来
7. As a 运维负责人, I want 配置非法时**进程直接拒绝启动**, so that 不会起一个"起得来但一查就炸"的服务
8. As a 运维负责人, I want 错误消息**点名是哪个变量、为什么**, so that 不用翻源码定位
9. As a 运维负责人, I want 一次配置错误能**报出全部问题**, so that 不用改一个启一次、反复试错
10. As a 运维负责人, I want 敏感连接串**自动**被识别为机密, so that 新增机密字段不会因忘记登记而泄露
11. As a 运维负责人, I want 有**一份保证不含明文**的配置视图可供打印, so that 排障时能安心打出当前生效配置
12. As a 运维负责人, I want 脱敏的**掩码形态与兜底行为只有一份定义**, so that 打印形态不会在各处漂移
13. As a 部署负责人, I want `.env` **不入库**、`.env.example` 入库, so that 真实凭据永不进版本库
14. As a 部署负责人, I want `.env.example` **与配置模型自动对齐**, so that 新增配置项不会静默漏掉模板
15. As a 部署负责人, I want 编排层变量与 `EA_*` 的**对应关系写得清楚**, so that 不用在两份文件之间靠记忆对齐
16. As a 部署负责人, I want 本地开发与 Docker 部署**用同一套变量名**, so that 换环境不用改代码
17. As a 测试开发者, I want 测试配置**显式构造**而非读环境, so that 本机残留的 `EA_*` 不污染用例
18. As a 测试开发者, I want testing 环境**拒绝连非本机地址**, so that 测试永远不会误连生产库
19. As a 测试开发者, I want 测试之间**配置状态互不污染**, so that 用例可以任意顺序执行
20. As a 架构评审者, I want 业务层**不得**直接读环境变量, so that 配置入口始终唯一
21. As a 架构评审者, I want 进程内**只有一份**配置对象, so that 我读到的配置与进程实际用的是同一份
22. As a 架构评审者, I want "各环境有何差异"有**一张可对照的表**, so that 不必通读代码猜行为
23. As a 架构评审者, I want 本阶段**不碰运行时配置**, so that 进程级配置与 `app.config_*` 不会混为一谈
24. As a 后续开发者, I want 未来接 RabbitMQ / Milvus / MinIO 时**按同一形态**加配置, so that 不必每次重新设计
25. As a 项目负责人, I want 本阶段**不引入配置中心类依赖**, so that 依赖清单保持最小、生产镜像保持精简

---

## Implementation Decisions

### D1 —— 范围边界：只做**进程级配置**，不碰 Agent 运行时配置

* 本阶段的"配置"= **进程级配置** = 环境变量 → `Settings`（Infrastructure Layer 的 `infrastructure/config/`）。
* **明确不做**：CLAUDE.md §5.4 的 `app.agent_config` / `app.config_revision` / `app.config_snapshot` / `app.prompt_template` / `app.tool_definition` 等表、Config Snapshot 固化机制、YAML 初始化、配置发布与回滚流程 —— 属 Phase 1+（配置中心）与 Phase 6（管理端）。**本阶段不改任何表结构、不新增任何表。**
* **命名防混淆**：本工程"配置"有两义（进程级 / 运行时），因此本阶段**不引入**任何名为 "config center" / "runtime config" 的模块、类型或字段；`infrastructure/config/` 的模块 docstring 保留 ADR-0020 D4 的两套对照说明。
* **理由**：CLAUDE.md §4 红线 5 定的是"PostgreSQL 是事实来源，Redis 不是"；同理，**进程配置只能有一个来源（环境变量）**，运行时配置只能有一个来源（PostgreSQL）。两个来源混在一处，必然出现"两个事实来源"。

### D2 —— 配置架构：单一 `Settings`，归属 Infrastructure Layer

* **唯一载体**：一个 `Settings` 类（继承 `BaseSettings`），位于 `infrastructure/config/`。
* **归属理由**（沿用 ADR-0020 D3）：五个 Worker 进程与 API 进程共用同一份读取路径；放进 Application Layer 会让 Worker 反向依赖上层，违反 CLAUDE.md §3 的依赖方向。
* **不变式**：业务层**只能**经依赖注入取配置，**不得**自行构造 `Settings`（除测试与组合层入口）。
* **不引入**：`ConfigManager` / `ConfigurationManager` / `ConfigProvider` 之类的**管理者类** —— 配置对象本身已是单一入口，再包一层只会把"取配置"变成两跳。

### D3 —— 命名规范、分组与默认值策略

**命名规范**

* 前缀 `EA_`（沿用 ADR-0020），**与既有 26 个字段一一对应**：`EA_<字段名大写>`；
* 形态：**全大写 + 下划线**，单词不缩写歧义（`max_overflow` 而非 `max_ovf`）；
* 连接类：`<基础设施>_URL`（**整体机密**，口令在 URL 内）+ 连接参数**独立成项**（`<基础设施>_<参数>`），参数**不进 URL 的 query string**（沿用 ADR-0022 D5 / ADR-0024 D2）；
* 布尔开关：`enable_*`（是否开放某能力）/ `accept_*`（是否接受外部输入）/ `allow_*`（是否允许某行为）；
* **三态布尔**：需要"由环境自动决定"的开关用 `bool | None`（`None` = 自动），不接受"空串 = False"这种二义写法；
* 时间量：单位写进名字（`*_timeout` 秒、`*_recycle` 秒、`*_interval` 秒）；
* **字段名与环境变量名的对应关系由守护测试强制**（新增字段漏改模板 → CI 失败）。

**分组**

* **以代码内分区表达**（注释分区，如"—— 数据库（PostgreSQL）——"），**不引入嵌套子模型**。理由：
  1. `pydantic-settings` 的 `env_prefix` **对嵌套模型不生效** —— 要保住 `EA_DATABASE_URL` 这种扁平命名，必须手写 env source 把嵌套字段拍平，等于自己实现一层 `pydantic-settings`，收益仅是组织性；
  2. ADR-0020 已固定全部字段名与变量名，嵌套化会诱导重命名 → **破坏向后兼容**；
  3. 26 个字段仍在可维护区间；真正失控时（> 60）再评估。
* **不新增分组视图对象**（如 `settings.database`）—— "为了整齐而抽象"。

**默认值策略**

* **每个字段必须有显式默认值**（生产必填项除外），默认值必须**安全**：不连生产、不开文档、不暴露错误细节；
* **必填 vs 可选的边界**：
  * **事实来源必填** —— PostgreSQL（CLAUDE.md §4 红线 5）在生产环境必填；
  * **非事实来源可选** —— Redis 在生产环境**不强制**（缓存 / Pub/Sub / 限流 / 协调，不是事实来源；沿用 ADR-0024 D2）。这个"有意的差别"必须在矩阵里写明；
  * **进程自身参数恒有默认值** —— 监听地址、端口、日志级别、CORS 等不得"缺省即失败"；
* **可选 ≠ 静默**：未配置的 Redis 表现为"资源保持未启用"，其依赖注入落 503（`DependencyUnavailableError`，沿用 ADR-0024 D4）—— **不静默伪造一个不可用的客户端**。

### D4 —— 配置加载与覆盖规则

* **来源**：**只读环境变量**。**不加载 `.env` 文件** —— 沿用 ADR-0020 D6 / ADR-0021 D3，**本阶段不推翻**。
* **优先级**（`pydantic-settings` 原生语义，不改）：**构造参数 > 环境变量 > 字段默认值**。
* **空串 = 未设置**：环境变量的空串一律忽略；直接构造时传入空串的可选开关还原为 `None`（自动决定）。
* **不引入"配置来源可插拔"抽象**：不引 `env_file` 开关、不引自定义 source 注册表 —— 没有需求支撑。
* **本地开发与 Docker 的兼容方式**：两边**用同一套 `EA_*` 变量名**；差异只在**变量值的来源** —— 本地由 shell 注入（`cp backend/.env.example backend/.env && set -a && source backend/.env`），容器由编排层注入。应用**始终只认环境变量**，因此两种部署形态无需任何代码差异。

### D5 —— 环境隔离方案

**环境矩阵**（本阶段的文档化产物，写进 `Settings` 模块 docstring 与本规格）：

| 维度 | development | testing | production |
|---|---|---|---|
| OpenAPI 文档 | 默认开启（可显式关闭） | 默认开启 | **默认关闭；显式开启一律拒绝**（新） |
| JSON 结构化日志 | 默认关闭（可显式开启） | 默认关闭 | 默认开启（可显式关闭） |
| 错误响应含内部细节 | 是 | 是 | **恒否**（不可配置） |
| `EA_DATABASE_URL` | 可空（未启用数据库资源） | 可空 | **必填** |
| `EA_REDIS_URL` | 可空（未启用 Redis） | 可空 | 可空（**不强制** —— 非事实来源） |
| 数据库 / Redis 连接目标 | 任意 | **仅限本机**（新） | 任意 |
| CORS 通配来源 + 携带凭据 | 允许 | 允许 | **拒绝**（既有） |

**护栏一 —— testing 环境的连接目标必须是本机**

* 适用：`EA_ENVIRONMENT=testing` 且配置了 `EA_DATABASE_URL` / `EA_REDIS_URL`；
* 判定：连接串的 **host** 必须落在本机集合（`127.0.0.1` / `localhost` / `::1`）；
* 逃逸：显式设置 `EA_ALLOW_REMOTE_HOSTS=<host1,host2>`（**逗号分隔**）可放行指定主机 —— 与 `tests/settings.py` 中 `EA_TEST_ALLOW_NONLOCAL_ADMIN` 的既有思路同构：**默认禁止，例外需显式声明**；
* 理由：测试框架侧已有"连非本机需显式开关"的纪律，但**应用配置这一层此前是空的** —— 一次手滑的 `EA_DATABASE_URL` 就可能让测试连到生产库。

**护栏二 —— production 环境拒绝显式开启 OpenAPI 文档**

* `EA_ENVIRONMENT=production` 且 `enable_openapi_docs=True`（**显式**）→ 拒绝启动；
* 理由：派生逻辑已默认在生产关闭，但**显式环境变量可以把它打开**；生产接口文档属信息暴露，应当由配置**拒绝**，而不是由默认值"恰好"挡住。

**护栏强度**：均为**启动期拒绝**，不是运行期告警。

**不做**："按环境加载不同配置文件"（`.env.development` / `.env.production`）—— 需要 `.env` 加载能力，与 D4 冲突，收益低于显式环境变量。

### D6 —— 敏感配置管理

**（1）识别方式：类型驱动**

* 字段类型为 `SecretStr` 即**自动**视为机密，**无需任何登记**；
* 原有的手工清单**降级为"补充清单"** —— 仅用于"类型不是 `SecretStr` 但内容仍需脱敏"的字段（当前为空），保留它是为了将来出现此类字段时有处可登记；
* **效果**：新增机密字段忘记登记，从"必然明文泄露"降为"不可能"。字段类型注解成为**唯一的机密声明位置**。

**（2）脱敏契约统一**

* 两套自写脱敏（配置校验异常路径、Redis 连接串脱敏）**共用一份契约**：
  * 掩码形态统一为 `***`；
  * **无法安全脱敏时返回安全占位符，绝不抛裸异常、绝不回显原文**（Redis 侧已有 `<无法脱敏的连接串>` 这个先例）；
* 数据库侧的 `hide_password=True` 是 SQLAlchemy 的权威能力，**保留委托**，但其输出形态纳入同一份契约；
* 连接池 `__repr__` 的**键级掩码**是另一种机制（掩的是 `connection_kwargs` 的键而非 URL），**保留**，但凭据型键集合下沉为**一份共享定义**，避免两处各列一份。

**（3）禁止敏感信息进入日志**

* `SecretStr` 保证 `repr` / 模型序列化中只出现掩码；
* 校验失败时，机密字段的 `input` 与 `ctx` 一并脱敏（`ctx` 可能夹带原始值），**非机密字段连 `ctx` 一起原样保留**（阈值等信息不因脱敏而丢失）；
* 异常**类型不变**（仍是 `ValidationError`），调用方无需感知差异。

**（4）`.env` 与 Git 的边界**

* **真实 `.env` 永不入库**（`.gitignore` 已忽略 `.env` 与 `deploy/compose/.env`）；
* **`.env.example` 入库**，作为模板与文档；
* **`.env` 文件不由应用读取**（D4）—— 模板里必须写明"由 shell 或编排层注入"这一使用方式；
* **本地真实 `.env` 由开发者自建**（`cp .env.example .env`），不入库、不提交、不进镜像。

**（5）`.env.example` 的维护规范**

* **一字段一条**，按分组段落归置，段落顺序与 `Settings` 的分区顺序一致；
* 连接串**整行注释掉**并给出推导式样例（口径为 `CHANGE_ME` 占位），**不写真实口令**；
* 每个可选项注明"留空 = 未设置"及其语义；
* **必须与 `Settings` 字段保持一一对应** —— 由守护测试强制（见 D7 与「测试策略」）。

### D7 —— 应用集成方案

**（1）如何获取统一配置对象**

* 应用工厂构造一份配置并挂在 `app.state.settings`；
* 业务层经依赖注入函数从 `request.app.state` 取，**不得**自行构造 `Settings`；
* 资源层（数据库 / Redis）由 lifespan 以**构造参数**接收同一份配置 —— **不重读环境变量**。

**（2）生命周期与复用方式**

* **进程内应当只有一份 `Settings` 实例**。现状是组合层入口构造一份、ASGI 模块导入期又构造一份 —— 本阶段改为：组合层构造配置 → 构造应用对象 → 把**应用对象**交给 ASGI 服务器（不再以字符串目标二次导入），从而**只构造一次**；
* `create_app()` 的"未传配置时自读环境变量"语义**保留**（沿用 ADR-0020 D10），测试据此可显式注入；
* 配置在进程生命周期内**不可变** —— 运行期后台改动环境变量不影响已启动进程的行为。

**（3）测试环境下如何覆盖配置**

* **显式构造**，不读环境变量 —— 沿用 `tests/settings.py` 的 `build_app_settings()` 既有做法（构造参数优先级高于环境变量，本机残留 `EA_*` 不会污染用例）；
* 测试配置**只认 `EA_TEST_*` 前缀**（既有纪律），应用配置不与之混用；
* 每个用例**不依赖进程级环境变量状态** —— 配置以参数注入，用例之间零共享状态。

**（4）避免模块各自读取环境变量**

* 现状 `src/` 内 `os.environ` / `os.getenv` **零命中** —— **保持**；
* 固化为**架构守卫**：业务包（`runtime` / `application` / `harness`）与 `shared/` 出现 `os.environ` / `os.getenv` / `environ[...]` 即判违规；`infrastructure/config/` 与测试目录为合法归属。

### D8 —— 配置校验策略

* **必填校验**：仅"生产环境的 PostgreSQL 连接串"一条（沿用 ADR-0022 D2），由**模型级规则**表达，错误消息点名变量名并标注裁决出处；
* **格式校验**：连接串的**方言 / scheme / host / port / db** 合法性 —— **只校验格式，不校验可达性**（可达性属运行期，与 ADR-0022 D5 同风格）；
* **非法配置的启动失败策略**：**构造期即失败** —— `Settings()` 抛 `ValidationError` → 组合层入口与 ASGI 模块在**导入期**失败 → 进程起不来。**不引入"降级启动 + 事后告警"**（配置错误是部署事故，不是可降级故障）；
* **多错聚合**：字段级错误由 pydantic 自动聚合（实测 pydantic 2.14.4 一次抛出多条 `errors()`）—— **不新增聚合机制**，但需保证**模型级规则失败时字段级错误不被吞掉**，并用断言锁住这一行为；
* **错误消息规范**：点名**是哪个变量** + **为什么** + 标注裁决出处（ADR 号）；
* **可选配置的边界**：可选配置的**缺失**不产生错误；但可选配置**被显式设置成非法值**时**必须报错**（如 `EA_REDIS_URL` 写了但 scheme 非法）—— "没配"与"配错了"是两件事。

---

## Testing Decisions

### 什么算好测试

* 只断言**外部可观察行为**：配置能否构造、错误消息是否可定位、脱敏后的输出是否含明文、装配后进程内实例数、`.env.example` 是否与模型对齐 —— **不断言 pydantic 内部实现**；
* **不 mock 被测对象**：配置对象就是被测对象 —— 真实构造、真实校验、真实异常；
* 断言用**具体异常类**（`ValidationError`），不用 `Exception` 兜底；
* **不新增任何第三方依赖、不新增测试实例、不 mock 环境变量系统**（用 `monkeypatch` 设置/清除环境变量即可）。

### 测试接缝（seams）

**最高接缝只有一个：进程级配置对象的构造与读取。** 所有配置行为（加载、覆盖、校验、脱敏、环境差异）都发生在这一个接缝上，因此测试**不需要**为数据库、Redis、RabbitMQ、Milvus、MinIO 各建接缝 —— 本阶段**不涉及任何外部连接**。

* 单元层：以「构造一份 `Settings`」为唯一接缝，断言构造结果、异常内容与脱敏输出；
* 集成层：复用**既有**的进程内 ASGI 接缝（`tests/_support/asgi.py`），验证「装配后的应用对外表现出的配置相关契约」；
* **不新增集成测试实例**（无 Redis / RabbitMQ / Milvus / MinIO 参与）。

### 分层与 marker

| 用例组 | 位置 | marker | 外部依赖 |
|---|---|---|---|
| 默认加载 / 覆盖 / 空串 / 必填 / 非法值 / 环境矩阵 | `tests/unit/test_settings.py`（扩展） | `unit` | 无 |
| 脱敏契约（掩码形态、兜底占位、机密字段不外泄） | `tests/unit/test_config_redaction.py`（新增） | `unit`（可叠加 `security`） | 无 |
| 单一实例与装配 | `tests/unit/test_app_factory.py`（扩展） | `unit` | 无 |
| 模板 ↔ 模型一致性、变量名规范、架构守卫 | `tests/unit/test_config_consistency.py`（新增） | `unit` | 无 |
| 装配后对外契约 | `tests/integration/api/`（扩展既有文件） | `integration` + `contract` | 无（进程内 ASGI） |

* **层标记唯一**（`unit` / `integration`），类别标记可叠加（测试规范 §2.2）；
* **既有先例**：配置相关单元测试集中在 `tests/unit/test_settings.py` / `test_redis_config.py` / `test_redis_test_config.py`；集成层走 `tests/_support/asgi.py` 的进程内调用封装。

### 关键用例清单（覆盖任务书要求的七类）

**① 默认配置加载**：空环境下 `Settings()` 得到全部默认值，`environment` 为 `development`；每个字段的默认值与规格的默认值策略一致。

**② 环境变量覆盖**：`EA_PORT` / `EA_LOG_LEVEL` / `EA_ENVIRONMENT` 生效；**构造参数再次覆盖环境变量**；空串视为未设置（`EA_LOG_JSON=` / `EA_PORT=` / `EA_CORS_ORIGINS=` 均取默认值且不报错）。

**③ 必填配置缺失**：production 且无 `EA_DATABASE_URL` → 抛 `ValidationError`，消息含 `EA_DATABASE_URL`；development / testing 缺失 → **不报错**（未启用数据库资源）。

**④ 非法配置值**：非法数据库方言、非法 Redis URL、非法端口、非法 CORS JSON、生产 CORS 通配 + 凭据、production 显式开 OpenAPI —— 各自抛错且消息**可定位**。

**⑤ 不同环境配置隔离**：矩阵每一格至少一条断言；尤其三条生产规则、两条新增护栏；testing + 非本机地址 → 拒绝；testing + 非本机 + `EA_ALLOW_REMOTE_HOSTS` 放行 → 通过。

**⑥ 敏感配置不泄漏**：含口令的连接串构造失败时，`str(exc)` / `exc.errors()` / `exc.json()` **均不含**明文口令；`repr(settings)` 不含明文；可打印视图里口令为 `***`；脱敏函数遇非法输入返回安全占位而**不抛异常、不回显原文**；逐个 `SecretStr` 字段参数化断言。

**⑦ 测试之间配置状态隔离**：用例 A 设置环境变量后，用例 B 的默认构造**不受影响**；`.env` 文件不被读取（工作目录存在 `.env` 且含 `EA_PORT=9999` → `port` 仍为默认值）。

**⑧ 单一实例**：装配后进程内 `Settings` 实例数恰为 1；ASGI 加载目标路径下同样只构造一次。

**⑨ 模板 ↔ 模型一致性**：每个字段都能在 `.env.example` 找到对应变量名（人为删掉一条 → 用例**必须失败**，证明守护有效）；变量名两两不同、形态合法。

**⑩ 架构守卫**：业务包 / `shared/` 出现 `os.environ` / `os.getenv` 即判违规。

### 跑批纪律

* **必跑**：配置相关单元用例全量 + 架构守卫 + `tests/integration/api`（装配路径受影响）；
* **不跑**：全量回归（`tests/` 全目录）、`tests/integration/database`、`tests/integration/redis` —— 与本阶段改动无直接关系；改动面扩大或发布前再跑；
* **如实标注**：未实际执行的测试必须写明「未跑」，不得写成「通过」（CLAUDE.md §6.4）。

---

## 验收标准

| 编号 | 验收项 | 判定 |
|---|---|---|
| A1 | 存在**唯一**配置入口，业务层无第二入口 | `src/` 内 `os.environ` / `os.getenv` 零命中；架构守卫锁定 |
| A2 | 配置项命名规范：`EA_` 前缀、全大写下划线、与字段名一一对应 | 守护用例通过 |
| A3 | 分组以代码内分区表达，**未引入**嵌套模型或分组视图对象 | 代码审查 + 依赖清单无新增 |
| A4 | 每个字段有显式安全默认值；生产必填项唯一且明确 | 默认值断言 + 必填缺失用例 |
| A5 | 优先级为 构造参数 > 环境变量 > 默认值 | 三条断言 |
| A6 | 空串环境变量视为未设置，不导致启动失败 | 空串用例 |
| A7 | 应用**不加载** `.env` 文件 | 回归用例（工作目录存在 `.env`） |
| A8 | 本地开发与 Docker 部署使用**同一套** `EA_*` 变量名 | 编排层与应用侧样例一致 |
| A9 | 环境差异有**一张矩阵**，且与实现一致 | 矩阵用例 + 文档 |
| A10 | 非法配置**启动期拒绝**，进程起不来 | 导入期失败用例 |
| A11 | 错误消息点名变量名与原因；字段级与模型级错误**共存不互吞** | 多错聚合用例 |
| A12 | 可选配置缺失不报错，但**配错必报错** | 非法值用例 |
| A13 | `SecretStr` 字段**自动**视为机密，无需登记 | 类型驱动用例 |
| A14 | 校验异常 / `repr` / 可打印视图中**均无**明文机密 | 逐字段参数化用例 |
| A15 | 脱敏契约统一（掩码形态 + 兜底占位），脱敏函数**不抛裸异常** | 脱敏用例 |
| A16 | 真实 `.env` **不入库**；`.env.example` 入库且**无真实密钥** | `git ls-files` + 人工核对 |
| A17 | `.env.example` 与配置模型**自动对齐**，漏改即失败 | 一致性守护用例 |
| A18 | 进程内**只有一份** `Settings` 实例 | 实例数断言 |
| A19 | testing 环境拒绝连非本机地址（可显式放行） | 护栏用例 |
| A20 | production 拒绝显式开启 OpenAPI 文档 | 护栏用例 |
| A21 | **未新增**任何第三方依赖；**未改**任何表结构 | 依赖清单 + DDL diff |
| A22 | **未引入**运行时配置 / 配置中心 / 热更新 / Vault 集成 | 范围审查 |

---

## Out of Scope

以下**本阶段一律不做**：

**任务书明确排除的**：

* 模型供应商管理；
* LLM Gateway；
* Agent Runtime；
* 动态配置中心、远程配置热更新；
* 密钥管理平台 / Vault 集成；
* Kubernetes 配置体系；
* 业务级配置管理界面。

**同样排除的**（与既有架构一致）：

* **Agent 运行时配置**：CLAUDE.md §5.4 的 `app.agent_config` / `app.config_revision` / `app.config_snapshot` / `app.prompt_template` / `app.tool_definition` 等表、Config Snapshot 固化、YAML 初始化、配置发布与回滚（属 Phase 1+ 与 Phase 6）；
* **加载 `.env` 文件**（推翻 ADR-0020 D6）；
* **嵌套分组模型与自定义 env source**（D3）；
* **按环境加载不同配置文件**（D5）；
* **配置生成脚本**（编排层与应用侧两份 `.env` 不合并、不自动生成 —— 生成物与手写文件谁为准会引出新问题）；
* **多租户级配置覆盖**（属 Phase 1 IAM 与 Phase 6 管理端）；
* **`SecretStr` 之外的凭据类型**、凭据引用解析器（CLAUDE.md §5.4 的"只保存安全引用"是**运行时配置**的规则，不是进程级的）；
* **RabbitMQ / Milvus / MinIO 的配置项与客户端** —— 配置面**随各自客户端模块落地**（与 Phase 0.5D 把 Redis 配置随 Redis 客户端一起落地的做法同构）；**不为它们预留空字段**（预留即投机性泛型）；
* **配置读取审计**（属 Phase 1+ 审计体系）；
* **任何数据库表结构变更、任何 DDL 变更**；
* **新增 ADR** —— 本规格沿用 ADR-0020 / 0021 / 0022 / 0024，不产生新的架构级分歧。

---

## Further Notes

* **待确认项（不写入既定设计）**：`EA_ALLOW_REMOTE_HOSTS` 是否需要 CIDR / 网段粒度 —— 当前裁决为"按 host 精确放行"，待真实 CI 拓扑出现后决定。
* **待确认项**：production 环境是否还应拒绝 `EA_LOG_LEVEL=DEBUG` —— 当前**不拒绝**：日志级别是运维的常规调节手段，脱敏已由 D6 保证，拒了反而添阻。
* **已知取舍**：testing 环境的"仅限本机"护栏对 **CI 容器网络**（host 为服务名而非 `127.0.0.1`）不友好 —— 逃逸开关 `EA_ALLOW_REMOTE_HOSTS` 正是为此准备，CI 需显式声明。
* **已知取舍**：`.env.example` 的一致性守护测试**依赖文件相对路径**定位模板 —— 测试以仓库根为锚点（`tests/settings.py` 已有该常量），不依赖当前工作目录。
* **后续阶段的复用点**：本阶段确立的"机密字段类型驱动 + 脱敏契约统一 + 环境矩阵 + 单一实例"是 Phase 1 接入认证 / 租户配置、Phase 2 接入 RabbitMQ、Phase 4 接入审批、Phase 5 接入 Milvus 时的**共同口径** —— 届时**扩展**，不另起一套。
* **本规格不产生新 ADR** —— D1 / D3 / D5 / D6 均为 ADR-0020 / 0021 / 0022 / 0024 的具体化与补齐；若实施中发现与既有 ADR 冲突，**必须显式提出**，不得静默覆盖（CLAUDE.md §5.8）。

---

## 实施结果（回写）

> 本段由实施者回写，如实记录**实际跑了什么**、**结果如何**、**未跑什么**
> （`CLAUDE.md` §6.4：未实际执行的测试必须写明「未跑」，不得写成「通过」）。

### 落地产物

| 层 | 产物 |
|---|---|
| 脱敏契约 | `infrastructure/redaction.py`（`REDACTED_MASK` / `UNREDACTABLE` / `CREDENTIAL_KEYS` / 类型驱动判定原语 `is_secret_annotation` / `is_secret_field` / `is_secret_path` / `redacted_view`） |
| 配置 | `infrastructure/config/settings.py`：环境矩阵 docstring；**模型级规则框架**（`MODEL_LEVEL_RULES`，集中求值）；字段级 + 模型级**聚合**校验（`_aggregate_validation_error`）；`EA_ALLOW_REMOTE_HOSTS` 护栏开关；`Settings.redacted()` 可打印视图；错误消息补**环境变量名** |
| 装配 | `apps/api/main.py` 改为把**应用对象**交给 `uvicorn.run`（进程内单一配置实例）；`application/api/app.py` 的 **lifespan 启动期**输出**脱敏配置摘要**（`extra={"config": settings.redacted()}` —— 27 字段全量，机密项为 `***`；容器部署与本地调试两条路径共用，每进程一次） |
| 模板 | `backend/.env.example` 增「环境隔离」段（`EA_ALLOW_REMOTE_HOSTS`）与编排层变量对照；`deploy/compose/.env.example` 增第 6 节（对应表 + 推导式样例） |
| 文档 | `deploy/compose/README.md` 增「应用侧变量样例」（开发栈 / 测试栈两套完整样例） |
| 守卫 | `tests/unit/test_architecture_imports.py` 增**规则七**：除 `infrastructure/config/` 外禁止直读环境变量（AST 判定，按**名字绑定**识别 `import os as o` / `from os import getenv` 等别名形态） |
| 测试 | `tests/unit/test_config_consistency.py`（新增：模板 ↔ 模型双向对齐、逐个机密字段三形态断言、加载与优先级）；`tests/unit/test_settings.py` 增 T02 / T03 用例；`tests/unit/test_app_factory.py` 增单一实例用例 |

### 实际执行的测试

| 命令 | 结果 |
|---|---|
| `uv run pytest tests/unit -q` | **731 passed, 4 skipped**（4 项 skip 为既有 ORM CHECK 约束断言，与本阶段无关） |
| `uv run pytest tests/integration/api -q` | **36 passed** |
| `uv run ruff check .` | 通过 |
| `uv run mypy` | 通过（140 个源文件无告警） |

**未跑**（按规格「跑批纪律」，与本阶段改动无直接关系）：

* `tests/integration/database` —— 依赖 compose 测试实例；本阶段未触碰数据库层；
* `tests/integration/redis` —— 同上；本阶段未触碰 Redis 连接层；
* `pytest tests/` 全目录（含 e2e / load 层）—— 成本高，与本阶段无关。

### 与规格的偏差（均已裁决并落档于工单索引页「裁决留痕」）

1. **多错聚合**：规格 D8 写的是「不新增聚合机制」，但 pydantic 的模型级校验器
   **只在字段全部合法后才运行** —— 字段一旦出错，模型级规则**根本没被执行**，
   「一次报出全部问题」无法达成。实施时把模型级规则从 pydantic 校验器里
   **搬出**为集中求值的纯函数（`MODEL_LEVEL_RULES`），在 `mode="wrap"` 校验器里
   于字段级错误存在时**按原始值**再求值一次并合并。
   这**不是**自研聚合框架 —— 聚合的对象只是「一组规则的结果」，
   异常重建仍用 pydantic 的 `ValidationError.from_exception_data`。
2. **错误消息点名变量名**：规格 D8 要求「点名是哪个变量」，而 pydantic 原生的
   字段级错误只给**字段名**（``port``）。实施时在重建错误时给**顶层字段**的
   消息补上「（环境变量 `EA_XXX`）」，嵌套模型内的字段不补（没有对应环境变量）。
3. **新增配置项** `EA_ALLOW_REMOTE_HOSTS` —— 规格 D5 已定名，但 `Settings` 里
   此前没有对应字段，护栏一无法实现。
4. **数据库连接串的格式校验补齐**（实施后**代码评审**发现）—— 首版实现只校验
   **方言 / scheme**，而规格 D8 要求「方言 / scheme / host / port / db」
   **五项齐全**，与 Redis 侧（经 `parse_redis_url` 全量校验）口径不一致。
   已补齐**主机名 / 端口 / 库名**三项校验（错误消息点名 `EA_DATABASE_URL`
   并说明缺了什么），两侧口径就此对齐。
5. **规则七的别名漏判**（实施后**代码评审**发现）—— 首版按字面量判定，
   `import os as o` 之后的 `o.environ.get(...)`、`from os import getenv`
   之后的 `getenv(...)` **未判违规**。已改为按**名字绑定**判定（模块别名 +
   直接导入名），并补 4 条用例钉住。
6. **启动期脱敏配置摘要**（票面 #58 裁决承诺「随启动日志接入」，实施时未接，
   **代码评审后补做**）—— 落在 **lifespan 启动期**而非组合层：容器部署
   （`uvicorn ...:app`）与本地调试（`python -m apps.api.main`）**两条路径共用**
   该 lifespan，每进程只打一次，且在 `configure_logging()` **之后**（JSON / 文本
   格式正确）。内容为**全量脱敏视图** —— 脱敏视图是保证不含明文的安全出口，
   全量打出去排障时什么都看得到，不必维护「关键字段清单」。
7. **ADR-0024 D5-3 修订**（实施后**代码评审**发现）—— ADR 仍称错误经
   `sanitize_validation_error()` 重建，且新增的「错误消息补环境变量名」未落 ADR。
   修订的**四条**具体内容：
   ① 重建实现改为内部原语 `_redacted_details()`（字段级脱敏）与
   `_aggregate_validation_error()`（字段级 + 模型级错误**合并**）——
   `sanitize_validation_error()` 保留为**公开的字段级脱敏入口**；
   ② 机密判定按**类型**驱动、路径可下钻嵌套模型（见 ADR-0024 D5-7）；
   ③ 模型级规则搬出 pydantic 校验器、集中为 `MODEL_LEVEL_RULES` 纯函数求值，
   以便「字段级错误 + 模型级错误」在一条 `ValidationError` 中**共存**；
   ④ 顶层字段的错误消息追加「（环境变量 `EA_XXX`）」，使错误**可定位到具体环境变量**。
   该 ADR 的 D5-3 条目已改为指向本条（`CLAUDE.md` §5.8：与既有 ADR 的偏离必须
   显式提出，不得静默覆盖）—— **按 ADR-0031 D2，实施期的实现细节记在本规格，
   ADR 只留契约与指针**。

### 未落地 / 仍挂账

* `EA_ALLOW_REMOTE_HOSTS` 是否需要 CIDR / 网段粒度 —— **仍挂账**（当前按 host 精确放行）；
* production 是否拒绝调试级日志 —— **仍挂账**（当前不拒绝）；
* CI 容器网络的服务名放行 —— 由 `EA_ALLOW_REMOTE_HOSTS` 承担，CI 需**显式声明**；
* RabbitMQ / Milvus / MinIO 的应用侧配置项与客户端 —— 随各自客户端模块落地；
* 运行时配置 / 配置中心 / 热更新 / Vault 集成 —— 本阶段范围外（规格 Out of Scope）。
* **`settings.py` 的模块拆分**（当前 832 行，一个模块承担「模型定义 / 模型级规则 / 错误装饰与聚合 / 字段校验器」四种变化原因）—— **仍挂账**：属**结构性重构**，应在「配置面稳定之后」做；Phase 1 接认证 / 租户配置会立刻再改这块，现在拆是白工。
