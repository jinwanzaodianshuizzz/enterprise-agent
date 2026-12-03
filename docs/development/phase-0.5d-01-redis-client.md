# Phase 0.5D-01 — Redis 客户端与基础访问能力

- **状态**：**已实施**（工单 #28 ~ #36 全部落地；实际测试结果见文末「实施结果」）
- **关联 ADR**：[ADR-0024](../adr/0024-redis-client-foundation.md)（Redis 客户端与基础访问能力 —— 本阶段的架构级决策留痕）、
  [ADR-0022](</docs/adr/0022-database-access-foundation.md>)（数据库访问基础层 —— 本阶段沿用其资源生命周期与配置范式）
- **前序阶段**：Phase 0.5C-01（ORM 映射与 Repository）
- **后继阶段**：Phase 2（Runtime 与异步执行 —— Redis Pub/Sub 事件通知的首次真实用途）
- **建议新增 ADR**：ADR-0024《Redis 客户端与基础访问能力》（本规格 D1 / D2 / D3 / D4 / D7 属架构级决策，实施前需落 ADR）

## Problem Statement

Phase 0.5C-01 之后，本工程对 PostgreSQL 已有完整通路（异步引擎、会话工厂、显式事务边界、连接池生命周期），但对 Redis **一条通路都没有**：

* `backend/pyproject.toml` 中 `redis` 仍是注释里的"待落地"项（`# redis / aio-pika / langgraph 等等对应模块真正落地时再引入`），生产依赖里没有任何 Redis 客户端；
* `backend/src/enterprise_agent/infrastructure/redis/` 目录不存在；
* `Settings` 里没有 `EA_REDIS_*` 配置项；
* lifespan 的 `build_resources()` 只登记 `AppResources` 与 `DatabaseResource`；
* `deploy/compose/` 里开发栈有 Redis（`redis:7-alpine`，带口令），**测试栈 `compose.test.yaml` 只有 PostgreSQL** —— 没有任何 Redis 实例可供集成测试使用；
* `backend/tests/settings.py` 只集中管理数据库测试配置，没有 Redis 测试配置入口。

同时，Phase 2 即将接入 Runtime 与事件链路（基线 §11.3：SSE Gateway 依赖 Redis Pub/Sub 通知，Redis 丢失通知后由 PostgreSQL 补发）。在动业务之前，必须先把「怎么连、怎么拿客户端、怎么释放」这条通路立稳，**并且不把它做成一个缓存框架**。

本阶段的问题陈述因此有明确边界：**Redis 不可用不得让 API 进程起不来；本阶段不引入任何 Redis 业务语义。**

## Solution

在**不新增数据库表、不改 DDL、不触碰 Runtime / Harness、不引入任何 Redis 业务功能**的前提下，建立 Redis 基础设施访问基础层：

1. **依赖**：引入 `redis`（redis-py，官方 Python 客户端）**异步**客户端，进生产依赖；
2. **配置**：`Settings` 新增 `EA_REDIS_URL`（`SecretStr` 承载，口令在 URL 内）+ 四个独立连接参数；
3. **客户端与连接池**：`infrastructure/redis/client.py` 负责 URL 解析、连接池与客户端创建；**惰性连接**（创建客户端不建 TCP 连接）；
4. **生命周期**：`infrastructure/redis/resource.py` 的 `RedisResource` 实现与 `DatabaseResource` 同构的 `start()` / `stop()` 协议，登记进 lifespan；`stop()` 幂等释放；
5. **访问能力**：只暴露 `client`（原生 `redis.asyncio.Redis`）与 `ping()`；**不封装 Key-Value 读写、不建缓存框架**；
6. **健康检查**：Redis **不纳入 readiness 判定**（非必需依赖），**绝不影响 liveness**；
7. **测试设施**：`compose.test.yaml` 增加独立 `redis-test` 实例（tmpfs、独立端口、独立一次性口令），测试按 key 前缀隔离。

## User Stories

1. As a 后续开发者, I want 有单一入口能拿到 Redis 客户端, so that 我不必在每个模块里各自 `Redis(host=...)`
2. As a 后续开发者, I want 客户端在创建时**不建立连接**, so that Redis 暂时不可用不会让进程起不来
3. As a 部署负责人, I want Redis 口令不落在代码、配置明文与日志里, so that 凭据泄露面不因新增基础设施而扩大
4. As a 部署负责人, I want 未配置 Redis 时应用照常启动, so that 开发与单元测试环境无需 Redis 栈
5. As a 运维负责人, I want Redis 连接参数（超时、池大小）可独立于 URL 调整, so that 我不用为了改超时去改连接串
6. As a 运维负责人, I want Redis 不可用时 `/health/live` 仍然成功, so that 编排系统不会误判进程死亡并反复重启
7. As a 运维负责人, I want `/health/ready` 的判定只取决于必需依赖, so that Redis 这类可选基础设施不会造成无谓摘流
8. As a 后续开发者, I want `ping()` 有一个明确入口, so that 未来的运维检查与业务前置校验不必各写一套
9. As a 后续开发者, I want 拿到的是原生 Redis 客户端而不是被包装过的"缓存对象", so that 未来接 Pub/Sub、限流、Stream 时不必推翻现有接口
10. As a 后续开发者, I want 本阶段不引入任何缓存抽象, so that 我不会在需求真正出现前先把缓存策略写死
11. As a 测试开发者, I want 有独立的 Redis 测试实例, so that 集成测试不连开发库也不连生产库
12. As a 测试开发者, I want 每个用例有独立 key 前缀并在结束后清理, so that 用例之间不会互相污染
13. As a 测试开发者, I want Redis 不可用时的异常行为有真实用例, so that 错误分类不会在真正故障时才第一次被验证
14. As a 架构评审者, I want 业务包 import Redis SDK 被静态检查拦下, so that Redis 访问始终收口在 Infrastructure 层
15. As a 架构评审者, I want 基础设施层不反向依赖业务层, so that 分层依赖方向保持单向
16. As a 后续开发者, I want Redis 资源的释放路径与数据库资源对称, so that 我读一遍 lifespan 就知道全部资源的生命周期
17. As a 项目负责人, I want 本阶段的架构级决策有 ADR 留痕, so that 后续 Phase 2 接 Pub/Sub 时不必重新争论选型
18. As a 后续开发者, I want 未来把 Redis 纳入 readiness 的时机有明确挂账点, so that 接入事件链路时知道该改哪里、该开什么 ADR

## Implementation Decisions

### D1 —— 客户端选型：redis-py 异步客户端

* **包**：`redis`（redis-py，Redis 官方 Python 客户端），生产依赖，版本约束 **`redis>=5.2,<7.0`**。
* **形态**：**异步**客户端（`redis.asyncio.Redis` / `redis.asyncio.ConnectionPool`）。
* **选型依据**：
  * 本工程全链路 async（FastAPI 应用、Runtime Worker、Integration Layer），同步客户端在事件循环里会阻塞 —— 同步 redis-py 只在脚本类工具里才合适；
  * 基线 §2 已锁定「缓存 = Redis」，redis-py 是 Redis 官方客户端，不构成"新增缓存系统"；
  * redis-py 5.0 起 `decode_responses` 默认为 `True`，5.0.1 起异步客户端提供 `aclose()` —— 本阶段所需 API 在约束版本内齐备。
* **不引入**：`redis[hiredis]`（本阶段无性能诉求）、任何第二 Redis 客户端、任何 Redis 封装库。
* **重试策略本阶段不配置**：redis-py 的重试参数语义在 5.x / 6.x 之间有变化，配置它等于把易漂移的默认值固化进代码。超时以 `socket_connect_timeout` / `socket_timeout` 表达，**业务级重试留给 Tool Executor 的统一错误契约**（`CLAUDE.md` §5.6 的 `retryable` 语义）。

### D2 —— 配置形态：单一 `EA_REDIS_URL`（SecretStr）+ 四个独立参数

| 配置项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `EA_REDIS_URL` | `SecretStr \| None` | `None` | `redis://[:口令@]host:port[/db]` 或 `rediss://`（TLS）。**留空 = 未启用** |
| `EA_REDIS_MAX_CONNECTIONS` | `int` | `10` | 连接池最大连接数 |
| `EA_REDIS_SOCKET_CONNECT_TIMEOUT` | `float` | `5.0` | 建立 TCP 连接的最长秒数 |
| `EA_REDIS_SOCKET_TIMEOUT` | `float` | `5.0` | 单次命令的 socket 读写超时秒数 |
| `EA_REDIS_HEALTH_CHECK_INTERVAL` | `int` | `30` | 连接空闲多久后发送一次健康检查（秒），`0` 表示关闭 |

* **口令在 URL 内、整体按机密承载** —— 与 ADR-0022 D5 对数据库的裁决同构：日志、异常栈、配置序列化里只会出现掩码。
* **连接参数不塞进 URL 的 query string** —— 与 ADR-0022 D5 同理由：参数独立成项，运维改超时不必改连接串。
* **配置校验在 `Settings`（启动期）**：
  * scheme 必须是 `redis` / `rediss`（其它一律拒绝）；
  * host 非空、port 落在 `1..65535`、db 落在 `0..15`（Redis 默认 16 库）；
  * 校验**只看格式，不看可达性** —— 可达性属于运行期（与 ADR-0022 D5 的数据库连接串校验同风格）。
* **生产环境不强制配置 `EA_REDIS_URL`**：Redis 在基线 §13.4 中的定位是「缓存 / Pub/Sub / 限流 / 协调」，**不是事实来源**；当前阶段没有任何业务依赖它，强制必填只会制造"为了启动而配置一个用不上的依赖"的假仪式。缺失时的行为是"资源保持未启用"，与数据库的"生产必填"形成有意的差别 —— **数据库是事实来源，Redis 不是**。
* **`backend/.env.example` 增补 Redis 段**：模板只写占位说明，不写真实口令。

### D3 —— 客户端与连接池：显式参数、惰性连接

* **URL 解析**用 `urllib.parse.urlsplit` + `unquote` 拆出 host / port / db / password（口令做百分号解码）；**不使用 `Redis.from_url()`** —— 显式拆解后由我们自己组装连接参数，理由有二：
  1. 口令不出现在任何以连接串形式流转的对象里（`from_url` 会把整条 URL 存进连接池的 kwargs）；
  2. scheme / 端口 / db 的合法性校验可以在**配置层**一次性做完，与 D2 的校验口径一致。
* **连接池**：`redis.asyncio.ConnectionPool`，参数为 `host` / `port` / `password` / `db` / `max_connections` / `socket_connect_timeout` / `socket_timeout` / `health_check_interval` / `decode_responses=True` / `ssl`（仅 `rediss://` 时为真）。**实现用 `RedactedConnectionPool` 子类**（只覆写 `__repr__`，口令以 `***` 占位）—— 理由见 D5 的「诊断出口」条目。
* **`decode_responses=True` 显式声明**（不依赖版本默认值）：返回 `str` 而非 `bytes`，与 FastAPI JSON 响应与前端直接消费一致。**已知取舍**：后续若要存二进制值需显式 `encode` —— 该约束在模块 docstring 中写明。
* **惰性连接**：创建池与客户端**不建立 TCP 连接**，第一次执行命令时才连接（与 ADR-0022 D3 对数据库的裁决同构：基础设施故障不被放大成接入层故障）。
* **不建 `RedisClient` 抽象**：本阶段不出现任何自定义客户端包装类。

### D4 —— 生命周期：`RedisResource` 与 `DatabaseResource` 对称

* `infrastructure/redis/resource.py` 内的 `RedisResource` 实现 `start()` / `stop()` 协议，**不 import Application 层的 `ManagedResource`**（Infrastructure 不得反向依赖 Application，`CLAUDE.md` §3）—— 与 `DatabaseResource` 完全同构。
* `start()`：
  * 未配置 `EA_REDIS_URL` → **保持"未启用"状态**（不建池、不报错）；
  * 已配置 → 建连接池与客户端，**不建连接**。
* `stop()`：先 `await client.aclose()`，再 `await pool.disconnect()`；**幂等**（重复调用不抛异常），失败由 `ResourceManager` 的异常保护兜住（与 `DatabaseResource.stop()` 一致：自身不 catch）。
* **登记位置**：`application/api/lifespan.py` 的 `build_resources()` 增加 `RedisResource(settings)`，顺序为 `AppResources → DatabaseResource → RedisResource`（释放时逆序）；新增 `find_redis_resource()`，与 `find_database_resource()` 同构。
* **应用状态**：`app.state.redis`（与 `app.state.database` 对称）。
* **依赖注入**：`application/api/deps.py` 增加 `get_redis_resource(request)` 与 `get_redis_client(request)`；**未装配或未启用时抛 `RuntimeError`** —— 与 `get_session_factory()` 的既有口径一致（不静默伪造一个不可用的客户端）。

### D5 —— 基础访问能力：只暴露客户端与 `ping()`

* `RedisResource.client` → 原生 `redis.asyncio.Redis`；
* `RedisResource.ping()` → 一次 `PING`，返回布尔；
* `RedisResource.configured` → 是否已启用。
* **明确不封装**：Key-Value 读写助手、序列化策略、缓存装饰器、key 前缀管理器（业务前缀）、Lua 脚本封装、重试与熔断。redis-py 的客户端 API 本身就是接口 —— **这一层一旦建立就会长期存在，代价远高于收益**。
* **诊断出口（非业务能力）**：`RedisResource.redacted_url()` → **脱敏**后的连接串（口令以 `***` 代替）。它不属于上面的最小集，只用于「日志里要说明连的是哪个 Redis」这一诊断场景 —— redis-py 的 `Redis.__repr__` 内嵌连接池的 `repr()`，而原生 `ConnectionPool.__repr__` **明文打印口令**（实测输出 `password=明文口令`），因此本工程改用 `RedactedConnectionPool`（只覆写 `__repr__`，不代理任何 API），并额外提供 `redacted_url()` 作为显式出口（与 `DatabaseResource.redacted_url()` 同构）。

### D6 —— 目录结构与依赖声明

```
backend/src/enterprise_agent/infrastructure/redis/
├── __init__.py
├── client.py     # URL 解析、连接池与客户端创建、配置校验辅助
└── resource.py   # RedisResource（生命周期、client / ping / configured）
```

* `application/api/deps.py` 增两个依赖函数；`application/api/lifespan.py` 增资源登记与查找函数。
* **依赖声明**：`redis>=5.2,<7.0` 进 `[project].dependencies`（生产依赖 —— 运行期需要）。**不新增任何测试依赖**（沿用现有 pytest / pytest-asyncio / asgi-lifespan）。
* `backend/.env.example` 增 Redis 配置段。

### D7 —— 健康检查：Redis 不纳入 readiness 判定，绝不影响 liveness

* **liveness（`/health/live`）**：**代码零改动**。现状是"刻意不注入配置、不访问任何外部依赖"，Redis 接入后该性质不变 —— Redis 故障绝不影响 liveness。
* **readiness（`/health/ready`）**：**本阶段不新增 Redis 检查项，判定逻辑零改动**。理由：
  * readiness 的语义是"必需依赖"（基线 §13.4 中 Redis 是缓存 / Pub/Sub / 限流 / 协调，**不是事实来源**）；
  * Phase 0.5B 同样未把数据库纳入 readiness（其阶段文档已把"纳入时机"挂到业务路由接入时），Redis 保持同口径；
  * 让探针每次都做一次 Redis 往返，会把 Redis 的延迟引入**每一次**健康检查 —— 而 Redis 当前不承载任何必需能力。
* **未来的纳入路径（挂账项，不在本阶段实现）**：当 Redis 成为某条业务链路的必需依赖时（首个候选是 Phase 2 的事件 Pub/Sub 通知 —— 通知丢失虽有 PostgreSQL 补发兜底，但补发路径需要 Redis 存活），再把 Redis 纳入 readiness 判定，**并同时开 ADR**。届时契约要求：Redis 检查失败 → readiness 返回 503，**liveness 仍恒定成功**。

### D8 —— 测试环境与隔离

* **`deploy/compose/compose.test.yaml` 增加 `redis-test` 服务**（与开发栈完全独立，项目名 `enterprise-agent-test`）：
  * 镜像 `redis:7-alpine`（与开发栈同版本）；
  * 数据目录挂 **tmpfs**（容器销毁即消失，不可能污染开发数据）；
  * 宿主机端口 **16379**（避开开发栈 6379 与 PostgreSQL 测试实例 15432）；
  * **独立一次性口令**（测试专用，绝不复用到开发 / 生产）；
  * healthcheck：`redis-cli` 带口令 `PING`。
* **测试配置入口**：`backend/tests/settings.py` 增 `EA_TEST_REDIS_URL`（默认 `redis://:<测试口令>@127.0.0.1:16379/0`），**只认 `EA_TEST_*` 前缀**，与其他测试配置同处集中管理。
* **隔离维度**：每用例**独立 key 前缀**（`ea_test:<唯一 ID>:`），用例结束按前缀清理（**用 SCAN 迭代删除，不用 `KEYS`** —— `KEYS` 会阻塞 Redis 主线程）。
* **失败保留现场**：用例失败（含 setup 阶段失败）时**保留**该前缀下的 key，并输出前缀与脱敏清理命令（对齐测试规范 §6.1 / §11.2 的"失败即保留"纪律）。
* **不使用 `fakeredis`** —— 测试规范 §5.2 已明确不采用（替身会掩盖真实行为）；**不 mock Redis**（§4.2 黑名单）。
* **Redis 不可用场景**：用**真实客户端**指向不可达端口 / 错误口令的实例，断言抛出的是 `redis.exceptions` 下的**具体**异常（连接错误 / 认证错误 / 超时），并断言**应用启动与 liveness 不受影响** —— 用真实失败而不是 mock。

### D9 —— 架构守卫扩展

* `backend/tests/unit/test_architecture_imports.py` 的「业务包不得直接 import 底层存储驱动」规则扩展到 `redis`：
  * 判定对象：业务包（`runtime/**` / `application/**` / `harness/**`）import 顶层包名为 `redis` 的模块（含 `redis.asyncio` 这类子模块，按**顶层包名前缀**匹配）；
  * 允许：`infrastructure/redis/**`（基础设施层是 Redis SDK 的唯一合法归属）。
* 「基础设施层不得反向依赖业务层」的既有规则不变，`infrastructure/redis/**` 自动适用。
* 仍用**标准库 `ast`** 判定，不引 lint 插件（测试规范 §9.8）。

### D10 —— 与基线 / 既有 ADR 的一致性核对

* 基线 §13.4：Redis 仅用于缓存 / Pub/Sub / 限流 / 协调，**不得**作为任务、审批、消息历史与 Checkpoint 的唯一持久化存储 —— 本阶段只建客户端，**不触碰任何该类数据**，一致。
* 基线 §2 技术栈已锁定 Redis —— 引入 redis-py 客户端是既定技术栈的落地，不构成新增基础设施。
* 基线 §18 目录结构含 `infrastructure/redis/` —— 目录命名一致。
* ADR-0022 D3 的「登记资源但不主动建连」范式被本阶段沿用，**未修改** ADR-0022。
* **未发现与架构基线或既有 ADR 的冲突。**

### D11 —— 实施顺序（分阶段）

| 阶段 | 内容 | 产出 |
|---|---|---|
| A | 依赖与配置 | `pyproject.toml` 增 `redis>=5.2,<7.0`；`Settings` 增 `EA_REDIS_*` 与校验；`.env.example` 增 Redis 段；对应单元测试 |
| B | 客户端与资源 | `infrastructure/redis/client.py`、`resource.py`；`lifespan` 登记；`deps.py` 依赖注入；对应单元测试（无网络） |
| C | 测试设施与集成测试 | `compose.test.yaml` 增 `redis-test`；`tests/settings.py` 增 Redis 配置；`tests/integration/redis/` 用例 |
| D | 守卫与文档 | 架构守卫扩展；ADR-0024；本阶段文档回写（状态、验收结果） |

**阶段顺序不可颠倒**：A → B 必须先于 C（无客户端无从测试），D 的守卫扩展必须在 B 之后（守卫的对象是 B 引入的 import）。

## Testing Decisions

### 什么算好测试

* 只断言**外部可观察行为**（连接成功 / 失败、异常类型、生命周期行为、探针响应），不断言 redis-py 内部实现（连接池内部结构、命令编码）。
* **不 mock 被测对象**：Redis 客户端与连接池就是本阶段的被测对象 —— 真实客户端 + 真实 Redis 实例；单元层只覆盖**纯逻辑**（URL 解析、参数校验、资源生命周期状态机），这两类**都不需要 mock**。
* 断言用**具体异常类**，不用 `Exception` 兜底。

### 分层与 marker

| 用例组 | 目录 | marker | 依赖 |
|---|---|---|---|
| URL 解析 / 配置校验 | `tests/unit/test_redis_config.py` | `unit` | 无 |
| 客户端与资源生命周期 | `tests/unit/test_redis_resource.py` | `unit` | 无（不建连） |
| lifespan 登记与依赖注入 | `tests/unit/test_lifespan.py`（扩展） | `unit` | 无 |
| 架构守卫 | `tests/unit/test_architecture_imports.py`（扩展） | `unit` | 无 |
| 真实 Redis 行为 | `tests/integration/redis/` | `integration` | Redis 测试实例 |

* 类别标记：真实 Redis 用例可叠加 `contract`（客户端调用契约）；错误口令 / 不可达场景可叠加 `security`（凭据不外泄）。**层标记唯一**（测试规范 §2.2）。
* **不引入 fakeredis、不引入 pytest-xdist、不引入新的 pytest 插件。**

### 关键用例清单

**单元层（`unit`，无外部依赖）**
1. URL 解析：标准 `redis://host:port/db`、带口令、含百分号编码口令的、`rediss://`、非法 scheme、非法端口、非法 db、缺 host —— 各自返回预期结果或抛出配置错误。
2. `Settings` 校验：`EA_REDIS_URL` 留空 → 未启用；非法 scheme → 启动期拒绝；口令不出现在 `repr` / 模型序列化中。
3. `RedisResource`：未配置 → `start()` 后 `configured` 为假、`client` 不可用；已配置 → `start()` 后 `configured` 为真且**未建立连接**；`stop()` 幂等（调两次不抛异常）；`stop()` 后 `client` 不可用。
4. lifespan：资源集合含 Redis 资源；进入 lifespan 后 `app.state.redis` 就绪；退出 lifespan 后资源被释放。
5. 依赖注入：`get_redis_client` 在未启用时抛 `RuntimeError`（不返回假客户端）。
6. 架构守卫：业务包 import `redis` 判违规；`infrastructure/redis/**` import `redis` 不判违规。

**集成层（`integration`，真实 Redis 测试实例）**
7. `ping()` 成功返回真；客户端 `PING` 直连成功。
8. 基础读写往返（`SET` / `GET` / `DEL`）在本阶段用**原生客户端**直接调用（不经过任何封装层）。
9. **key 前缀隔离**：两个用例各自前缀下的同名 key 互不可见。
10. **清理**：用例结束后按前缀扫描确认残留 key 数为零（`SCAN` 计数）。
11. **错误口令**：断言抛出 `redis.exceptions.AuthenticationError` 类异常。
12. **不可达地址**：断言抛出连接错误类异常，且**异常信息不含口令**。
13. **不可用不影响进程**：以错误配置启动应用 → 应用照常启动、`/health/live` 返回 200、`/health/ready` 返回 200 且响应中不出现 Redis 相关的失败项。
14. **并发**：同一客户端并发执行多次读写全部成功（验证连接池在并发下可复用，不做 `max_connections` 边界的强断言）。

### 跑批纪律

* 本阶段改动集中在配置 / 基础设施 / lifespan / 测试设施 —— 按测试规范 §10 的映射表，**必跑**：`unit` 层相关用例（配置、资源、lifespan、架构守卫全量）+ `integration` 层 Redis 新增用例。
* **不得**把"未跑的段"写成"通过"（`CLAUDE.md` §6.4）：集成层需要 Redis 测试实例，未起实例时如实标注"未跑"及原因。
* 不跑全量回归，除非改动面扩大或用户明确要求。

## Out of Scope

以下**本阶段一律不做**（用户任务书已明确）：

* 缓存业务、缓存装饰器、序列化与失效策略；
* Session Manager / Task Manager；
* 分布式锁（基线 §9.4 另有一条独立约束：**不能只依赖 Redis Lock**）；
* 消息队列、Redis Stream、Redis Pub/Sub 客户端封装；
* 限流业务（限流属 Runtime 职责，Phase 2）；
* Agent Checkpoint（归 LangGraph Postgres Checkpointer，基线 §5.3）；
* 对话历史管理（历史归 PostgreSQL）；
* 业务数据缓存策略；
* **就绪探针纳入 Redis 检查**（时机见 D7 挂账项）；
* RabbitMQ / Milvus / MinIO 客户端；
* 任何数据库表结构变更、任何 DDL 变更。

## Further Notes

* **待确认项（不写入既定设计）**：把 Redis 纳入 readiness 的**具体时机与判据** —— 首个候选是 Phase 2 事件 Pub/Sub 接入时；届时须同时开 ADR，并保证 liveness 恒定成功。
* **待确认项**：`decode_responses=True` 是否在引入二进制值场景（文档原件、embedding 向量）时需要按用途切换 —— 本阶段不预设，切换方式留给实际需求出现时决定。
* **已知取舍**：`EA_REDIS_URL` 里的口令需要 URL 百分号编码（含 `@` / `:` / `/` 时必须编码）—— 与 `EA_DATABASE_URL` 的口径一致，`.env.example` 中已注明。
* **后续阶段的复用点**：`RedisResource` / `get_redis_client` 是 Phase 2 事件通知、Phase 3 缓存、限流等能力的**唯一** Redis 入口 —— 届时**扩展**本模块，**不另起一套**。
* 本规格涉及 D1 / D2 / D3 / D4 / D7 属架构级决策，实施前应落 **ADR-0024**（背景 / 决策 / 替代方案 / 影响），并按 `CLAUDE.md` §5.8 同步 `docs/development/`。

---

## 实施结果（回写）

> 本段由实施者回写，如实记录**实际跑了什么**、**结果如何**、**未跑什么**
> （`CLAUDE.md` §6.4：未实际执行的测试必须写明「未跑」，不得写成「通过」）。

### 落地产物

| 层 | 产物 |
|---|---|
| 依赖 | `redis>=5.2,<7.0` 进生产依赖（实测锁定 `redis==6.4.0`） |
| 配置 | `Settings` 增 `EA_REDIS_URL` / `EA_REDIS_MAX_CONNECTIONS` / `EA_REDIS_SOCKET_CONNECT_TIMEOUT` / `EA_REDIS_SOCKET_TIMEOUT` / `EA_REDIS_HEALTH_CHECK_INTERVAL`；`.env.example` 增 Redis 段 |
| 基础设施 | `infrastructure/redis/client.py`（URL 解析、连接池、客户端）、`infrastructure/redis/resource.py`（`RedisResource`） |
| 装配 | `lifespan.build_resources()` 增 `RedisResource`；`find_redis_resource()`；`app.state.redis`；`deps.get_redis_resource()` / `get_redis_client()` |
| 测试设施 | `compose.test.yaml` 增 `redis-test` 实例（tmpfs、端口 16379、独立一次性口令）；`tests/settings.py` 增 `TEST_REDIS_URL` / `test_redis_url()`；`tests/integration/redis/` 包（逐用例 key 前缀、SCAN 清理、失败留痕） |
| 守卫 | `test_architecture_imports.py` 的「禁用驱动」集合加入 `redis`，按顶层包名前缀匹配 |
| 文档 | [ADR-0024](../adr/0024-redis-client-foundation.md)；工单索引页回填实现状态与裁决留痕 |

### 实际执行的测试

| 命令 | 结果 |
|---|---|
| `uv run pytest tests/unit -q` | **494 passed, 4 skipped**（4 项 skip 为既有 ORM CHECK 约束断言，与本阶段无关） |
| `uv run pytest tests/integration -q` | **1081 passed, 3 skipped**（3 项 skip 为「未授权在非本机实例执行破坏性脚本」，与本阶段无关）；其中 `tests/integration/redis/` **14 passed**（对**真实** Redis 测试实例） |
| `uv run ruff check .` | 通过 |
| `uv run mypy` | 通过（128 个源文件无告警） |

**代码审查后的修补轮**（Standards 轴发现的凭据外泄与释放顺序问题，
以及 Spec 轴发现的用例覆盖与 repr 泄露问题）：

| 命令 | 结果 |
|---|---|
| `uv run pytest tests/unit -q` | **507 passed, 4 skipped**（4 项 skip 为既有 ORM CHECK 约束断言，与本阶段无关） |
| `uv run pytest tests/integration/redis -q` | **17 passed**（对**真实** Redis 测试实例）—— 只跑与本次修补直接相关的 Redis 集成段 |
| `uv run ruff check .` | 通过 |
| `uv run mypy` | 通过（128 个源文件无告警） |

> 修补轮**未重跑** `tests/integration` 全量（数据库段与本轮改动无关），
> 也**未跑** `pytest tests/` 全目录（含 e2e / load 层）。

集成测试依赖 `deploy/compose/compose.test.yaml` 起的独立实例
（`docker compose -f deploy/compose/compose.test.yaml up -d`）；未起实例时
Redis 用例会**直接失败**（不跳过），并给出可操作的启动命令。

### 与规格的偏差（均已裁决并落档）

见工单索引页「裁决留痕」：业务层经基础设施层引用客户端类型（#33 × #35 的
工单冲突）、`hide_input_in_errors` 关闭口令回显（并追加 `sanitize_validation_error`
处理 `errors()` / `json()` 形态）、redis-py 客户端 / 连接池 repr 含明文口令的
脱敏出口（`RedactedConnectionPool` + `redacted_url()`）、`stop()` 的 `try/finally`
释放顺序、故障场景补齐超时用例与探针文本脱敏断言、错误口令用例改为按 URL
结构替换、失败留痕补 `pytest_sessionfinish` 汇总、客户端不可用文案区分
「未配置」与「已释放」、`rediss://` 的 `connection_class=SSLConnection` 表达、
ACL 用户名形态明确拒绝，
以及两项**接受为既定取舍**的判断（URL 双次解析、依赖注入的 `RuntimeError` 口径）。

### 未做 / 未跑

- **未跑全量回归**（`pytest tests/` 全目录含 e2e / load 层）—— 按 `CLAUDE.md`
  §6.4 只跑与本次改动直接相关的最小充分测试集（unit 全量 + integration 全量）；
  e2e / load 层本阶段无对应用例。
- **未做**：`rediss://` 的真实 TLS 连接验证（无 TLS 测试实例；客户端证书 / CA
  参数属挂账项）、`decode_responses=False` 的二进制值场景（无需求）。
