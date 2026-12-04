# ADR-0024：Redis 客户端与基础访问能力

- **状态**：Accepted
- **日期**：2026-12-03
- **修订**：2026-12-04 —— **Phase 0.7-01**：**D7 段落被
  [ADR-0025](0025-health-check-readiness-model.md) 显式修订** —— liveness 立场不变；
  readiness 纳入关键依赖连通性探测与进程阶段门控；Redis 仍为可选依赖，
  但检查项以独立的 `optional` 分区呈现（**不参与**判定）。
  2026-12-03 —— **Phase 0.5F-01**（Issue #56）**D5-3 补充**：错误重建路径改为
  `_redacted_details()` / `_aggregate_validation_error()`（字段级 + 模型级错误合并），
  模型级规则搬出 pydantic 校验器集中求值；顶层字段错误消息追加「（环境变量 `EA_XXX`）」。
  2026-12-03 —— **Phase 0.5F-01**（Issue #55）统一脱敏契约：
  D5-3 的掩码形态由 `<已脱敏>` 改为 `***`（与连接串脱敏、连接池键级掩码同形）；
  机密字段判定由**字段名清单**改为**类型驱动**（`SecretStr` 即自动受保护）；
  D5-6 的凭据型键集合下沉为**共享定义**
  （`infrastructure/redaction.CREDENTIAL_KEYS`）。详见
  [Phase 0.5F-01 规格](../development/phase-0.5f-01-configuration-management.md) D6
  与 D5-7。
- **来源**：Phase 0.5D-01 规格
  （[phase-0.5d-01-redis-client.md](../development/phase-0.5d-01-redis-client.md)）
  D1 / D2 / D3 / D4 / D7 五项裁决；工单 #28 ~ #36
- **关联**：[ADR-0022](0022-database-access-foundation.md)（数据库访问基础层 —— 本阶段沿用其资源生命周期与配置范式）、
  [ADR-0020](0020-fastapi-application-skeleton.md)（FastAPI 应用骨架）、
  [ADR-0015](0015-database-cross-cutting-conventions.md)（数据库横切规范）
- **裁决人**：项目负责人

## 问题

Phase 0.5C-01 之后，本工程对 PostgreSQL 已有完整通路（异步引擎、会话工厂、
显式事务边界、连接池生命周期），对 Redis 却**一条通路都没有**：

- `pyproject.toml` 里 `redis` 仍是注释中的「待落地」项；
- `Settings` 没有 `EA_REDIS_*` 配置项；
- lifespan 只登记 `AppResources` 与 `DatabaseResource`；
- 测试栈里没有任何 Redis 实例可供集成测试使用。

而 Phase 2 即将接入 Runtime 与事件链路（基线 §11.3：SSE Gateway 依赖 Redis
Pub/Sub 通知，Redis 丢失通知后由 PostgreSQL 补发）。在动业务之前，必须先把
「怎么连、怎么拿客户端、怎么释放」这条通路立稳，**并且不把它做成一个缓存框架**。

本阶段的边界由此明确：**Redis 不可用不得让 API 进程起不来；不引入任何 Redis
业务语义。**

落地时会遇到五个「不写下来就会被后来者重新发明」的问题：

| # | 问题 | 不裁决的后果 |
|---|---|---|
| D1 | 客户端**选型**（同步 vs 异步、redis-py vs 其他） | 同步客户端在事件循环里阻塞；选错客户端后续 Pub/Sub 全部推翻 |
| D2 | **配置形态**（连接串 vs 分项、是否生产必填） | 连接参数塞进连接串 → 改超时要改连接串；生产强制必填 → 制造假仪式 |
| D3 | 连接串**如何拆解**、连接何时建立 | 用 `from_url` → 口令随连接串流转；连接池不惰性 → Redis 故障被放大成接入层故障 |
| D4 | 客户端的**生命周期归属**与取用入口 | 「谁用谁建」→ 连接泄漏；无统一入口 → 各模块各自 `Redis(host=...)` |
| D7 | Redis **是否纳入 readiness 判定** | 判错 → Redis 抖动造成无谓摘流；或反之，掩盖真实依赖缺失 |

## 决策

### D1 —— 客户端选型：redis-py 异步客户端

- **包**：`redis`（redis-py，Redis 官方 Python 客户端），**生产依赖**，
  版本约束 **`redis>=5.2,<7.0`**。
- **形态**：**异步**（`redis.asyncio.Redis` / `redis.asyncio.ConnectionPool`）。
  本工程全链路 async（FastAPI 应用、Runtime Worker、Integration Layer），
  同步客户端在事件循环里会阻塞。
- redis-py 5.0 起 `decode_responses` 默认为 `True`，5.0.1 起异步客户端提供
  `aclose()` —— 本阶段所需 API 在约束版本内齐备。
- **不引入**：`redis[hiredis]`（本阶段无性能诉求）、任何第二 Redis 客户端、
  任何 Redis 封装库。
- **不配置重试参数**：redis-py 的重试参数语义在 5.x / 6.x 之间有变化，
  配置它等于把易漂移的默认值固化进代码。超时以 `socket_connect_timeout` /
  `socket_timeout` 表达；业务级重试留给 Tool Executor 的统一错误契约
  （`CLAUDE.md` §5.6 的 `retryable` 语义）。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| 同步 `redis.Redis` | 在事件循环里阻塞 —— 与全链路 async 的技术栈基线冲突 |
| `redis[hiredis]` | 本阶段无性能诉求；多一个 C 扩展依赖 |
| 引入第三方封装库（如 `aioredis` 等） | 多一层长期存在的抽象；本阶段明确「不建缓存框架」 |
| `redis.asyncio` 之外自研连接池 | 连接池是 redis-py 的既有能力，重写只会引入缺陷 |

### D2 —— 配置形态：单一 `EA_REDIS_URL`（SecretStr）+ 四个独立参数

| 配置项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `EA_REDIS_URL` | `SecretStr \| None` | `None` | `redis://[:口令@]host:port[/db]` 或 `rediss://`（TLS）。**留空 = 未启用** |
| `EA_REDIS_MAX_CONNECTIONS` | `int` | `10` | 连接池最大连接数 |
| `EA_REDIS_SOCKET_CONNECT_TIMEOUT` | `float` | `5.0` | 建立 TCP 连接的最长秒数 |
| `EA_REDIS_SOCKET_TIMEOUT` | `float` | `5.0` | 单次命令的 socket 读写超时秒数 |
| `EA_REDIS_HEALTH_CHECK_INTERVAL` | `int` | `30` | 连接空闲多久后发送一次健康检查（秒），`0` 表示关闭 |

- **口令在 URL 内、整体按机密承载** —— 与 ADR-0022 D5 对数据库的裁决同构：
  日志、异常栈、配置序列化里只会出现掩码。
- **连接参数不塞进 URL 的 query string** —— 与 ADR-0022 D5 同理由：
  参数独立成项，运维改超时不必改连接串。
- **配置校验在 `Settings`（启动期）**：scheme 必须是 `redis` / `rediss`；
  host 非空、port 落在 `1..65535`、db 落在 `0..15`（Redis 默认 16 库）；
  **只看格式，不看可达性** —— 可达性属于运行期。
- **生产环境不强制配置 `EA_REDIS_URL`**：Redis 在基线 §13.4 中的定位是
  「缓存 / Pub/Sub / 限流 / 协调」，**不是事实来源**；当前阶段没有任何业务
  依赖它。缺失时的行为是「资源保持未启用」，与数据库的「生产必填」形成
  **有意的差别** —— **数据库是事实来源，Redis 不是**。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| 分项配置（`EA_REDIS_HOST` / `EA_REDIS_PORT` / `EA_REDIS_PASSWORD` …） | 口令散落多处更难统一脱敏；URL 是 redis-py 生态的通用形态 |
| 生产环境强制必填 | 制造「为了启动而配置一个用不上的依赖」的假仪式；Redis 当前不承载必需能力 |
| 连接参数塞进 URL query string | 改一个超时要改整条连接串 —— 正是 ADR-0022 D5 已经否决的做法 |
| 校验连通性后再放行 | 「Redis 此刻在线」不是配置层能判断的事；会把基础设施故障放大成接入层故障 |

### D3 —— 客户端与连接池：显式参数、惰性连接

- **URL 解析**用 `urllib.parse.urlsplit` + `unquote` 拆出 host / port / db /
  password（口令做百分号解码）；**不使用 `Redis.from_url()`** —— 显式拆解后由
  我们自己组装连接参数，理由有二：
  1. 口令不出现在任何以连接串形式流转的对象里（`from_url` 会把整条 URL 存进
     连接池的 kwargs）；
  2. scheme / 端口 / db 的合法性校验可以在**配置层**一次性做完，
     与 D2 的校验口径一致（两处共用同一个 `parse_redis_url` 函数）。
- **带 query 字符串的连接串一律拒绝**（`redis://host:6379?db=5` → 配置错误）。
  D2 已裁决「连接参数不进 URL 的 query string」，但**拒绝**与**静默忽略**是
  两件不同的事：`from_url` 支持 query，改走自建解析后若不显式拒绝，
  `?db=5` 会被无声地连成 db 0 —— 运维以为连 db 5，业务数据全部落进 db 0
  且无人察觉。同一语义错误（库号写错），写在路径里会报错、写在 query 里
  却不报错，是最坏的组合。**配置错误必须在启动阶段暴露**（同 D2）。
  拒绝时的错误文本**不回显 query 内容** —— query 里可能夹带凭据。
- **连接池**：`redis.asyncio.ConnectionPool`，参数为 `host` / `port` / `password` /
  `db` / `max_connections` / `socket_connect_timeout` / `socket_timeout` /
  `health_check_interval` / `decode_responses=True`；`rediss://` 时连接类切换为
  `redis.asyncio.connection.SSLConnection`（**注意**：redis-py 的连接类没有
  `ssl=True` 参数，TLS 只能通过 `connection_class` 表达）。
- **`decode_responses=True` 显式声明**（不依赖版本默认值）：返回 `str` 而非
  `bytes`。**已知取舍**：后续若要存二进制值（文档原件、embedding 向量）需显式
  `encode` —— 该约束写在模块 docstring 中。
- **惰性连接**：创建池与客户端**不建立 TCP 连接**，第一次执行命令时才连接
  （与 ADR-0022 D3 同构）。
- **不建 `RedisClient` 抽象**：本阶段不出现任何自定义客户端包装类。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| `Redis.from_url(url)` | 口令随整条连接串进入连接池 kwargs；校验口径分裂到两处 |
| 把 URL 与参数组装成一个「连接配置对象」 | 本阶段只有一个使用方，抽象收益为零 |
| 建一个 `RedisClient` 包装类 | 包装层一旦建立就会长期存在，代价远高于收益；redis-py 的 API 本身就是接口 |

### D4 —— 生命周期：`RedisResource` 与 `DatabaseResource` 对称

- `infrastructure/redis/resource.py` 的 `RedisResource` 实现与 `DatabaseResource`
  **同构**的 `start()` / `stop()` 协议，**不 import** Application 层的
  `ManagedResource`（Infrastructure 不得反向依赖 Application，`CLAUDE.md` §3）。
- `start()`：未配置 `EA_REDIS_URL` → **保持「未启用」状态**（不建池、不报错）；
  已配置 → 建连接池与客户端，**不建连接**。**幂等** —— 已有客户端时直接返回，
  不重复建池（否则旧池被孤立，既不 `aclose()` 也不 `disconnect()`，池里已建立的
  连接就此泄漏）。`stop()` 之后可再次 `start()` —— 幂等判据是「当前有没有
  客户端」，不是「历史上启没启过」。
- `stop()`：先 `await client.aclose()`，再 `await pool.disconnect()`；**幂等**；
  自身不吞异常（由 `ResourceManager` 的异常保护兜住，与 `DatabaseResource.stop()`
  一致）。`aclose()` 抛错时**仍会**断开连接池（否则连接泄漏）；
  **两段释放都失败时抛的是 `aclose()` 的那个异常**，连接池的断开失败只记日志 ——
  `finally` 里抛出的异常会**替换** try 块的异常（原异常只剩 `__context__`），
  排障看到的会是清理期的噪音而不是真正的失败原因。
- **登记位置**：**`infrastructure/resource_sets.py`** 的 `build_resources()` 增
  `RedisResource(settings)`，顺序为 `DatabaseResource →
  RedisResource`（释放时逆序）；新增 `find_redis_resource()`，与
  `find_database_resource()` 同构。
- **应用状态**：`app.state.redis`（与 `app.state.database` 对称）。
- **依赖注入**：`application/api/deps.py` 增 `get_redis_resource(request)` 与
  `get_redis_client(request)`；**未装配时抛 `RuntimeError`**（装配流程异常 → 500），
  **未启用 / 已释放时抛 `DependencyUnavailableError`**（HTTP 503）——
  **不静默伪造一个不可用的客户端**。
  **为什么 Redis 是 503 而数据库是 500**：Redis 在基线 §13.4 的定位是
  缓存 / Pub/Sub / 限流 / 协调，**生产环境不强制配置**（D2）——
  「未配置 Redis」是**部署形态**而非代码缺陷，503 的语义是
  「服务正常，依赖此刻不可用」；而数据库是**事实来源**、生产环境缺
  `EA_DATABASE_URL` 直接拒绝启动，取不到会话工厂只可能是**装配异常**，
  落 500 才对。
- **访问能力最小集**：`client`（原生 `redis.asyncio.Redis`）、`ping()`、
  `configured`。**明确不封装**：Key-Value 读写助手、序列化策略、缓存装饰器、
  业务 key 前缀管理器、Lua 脚本封装、重试与熔断。
- **诊断出口**：`RedisResource.redacted_url()` 返回**脱敏**连接串（与
  `DatabaseResource.redacted_url()` 同口径）—— redis-py 的客户端 repr 含明文口令，
  需要在日志里标识连的是哪个 Redis 时走这个出口，**不要** `repr(client)`。
  它不是业务访问能力，不属于上面的最小集。

> **修订**：2026-12-04 —— **Phase 0.6-01**（Issue #62～#71）**D4 补充**：
> 登记位置由 `application/api/lifespan.py` **下沉**到
> `infrastructure/resource_sets.py` —— 资源集合构建入口随编排器一并下沉到
> 基础设施层（`application/api/lifespan.py` 已删除）。
> 同时 `AppResources` 这一层已不再单独存在（基础设施资源不再经由接入层聚合），
> 登记顺序简化为 `DatabaseResource → RedisResource`。
> **决策本身（登记 `ManagedResource`、惰性建连、幂等 start/stop）不变。**

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| 业务模块「谁用谁建」客户端 | 连接泄漏或重复建池 |
| 引入「可选客户端 / 惰性降级」返回类型 | 静默降级会让「Redis 不可用」变成运行期的怪异行为，而不是明确的失败 |
| 把 Redis 资源做成全局单例 | 全局可变状态跨用例污染，测试不可重复 |
| 复用 `DatabaseResource`（一个资源类管两种客户端） | 两者的配置、释放顺序、失败语义都不同；合并会让生命周期变模糊 |

### D5 —— 附带裁决

| # | 事项 | 裁决 |
|---|---|---|
| D5-1 | **业务层如何标注客户端类型** | 业务包不得直接 `import redis`（架构守卫，见 Issue #35）。因此 `infrastructure/redis/client.py` **重新导出** `Redis`（登记在 `__all__`），业务层写 `from enterprise_agent.infrastructure.redis.client import Redis` —— 模块路径顶层是 `enterprise_agent`，不构成「直接依赖 Redis SDK」。业务包因此**没有**自己连 Redis 的路径 |
| D5-2 | **ACL 用户名形态** | `redis://user:口令@host` **明确拒绝**（配置错误）—— 与其静默丢弃用户名凭据，不如在启动阶段暴露。本工程只使用口令认证 |
| D5-3 | **校验失败时的错误文本** | `Settings` 开启 `hide_input_in_errors=True`：pydantic 默认会把 `input_value` 写进 `ValidationError` 文本，那会让**明文口令**随异常栈进日志（`CLAUDE.md` §4 红线 11 / 14）。该开关同时关闭了 `EA_DATABASE_URL` 的同类泄露。**但该开关只影响 `str(异常)`** —— `exc.errors()` / `exc.json()` 仍带明文 `input`，而这正是异常处理器与日志实际记录的形态。因此 `Settings` 另有 `model_validator(mode="wrap")` 把整轮校验错误经 `sanitize_validation_error()` 重建：机密字段与模型级错误的 `input` 换成掩码 `***`、`ctx` 一并丢弃（`ctx` 可能夹带原始值）；**其余字段的 `type` / `loc` / `msg` / `input` / `ctx` 原样保留** —— 例如 `greater_than_equal` 的阈值 `ctx`（`{"ge": 1}`）是有效诊断信息，不该因脱敏而丢失；**异常类型仍是 `ValidationError`**。**Phase 0.5F-01 修订**：① 重建实现改为内部原语 `_redacted_details()`（字段级脱敏）与 `_aggregate_validation_error()`（字段级 + 模型级错误**合并**）—— `sanitize_validation_error()` 保留为**公开的字段级脱敏入口**；② 机密判定按**类型**驱动、路径可下钻嵌套模型（见 D5-7）；③ 模型级规则搬出 pydantic 校验器、集中为 `MODEL_LEVEL_RULES` 纯函数求值，以便「字段级错误 + 模型级错误」在一条 `ValidationError` 中**共存**；④ 顶层字段的错误消息追加「（环境变量 `EA_XXX`）」，使错误**可定位到具体环境变量** |
| D5-6 | **端点 / 连接串 / 连接池的 repr 脱敏** | redis-py 的 `Redis.__repr__` 内嵌 `ConnectionPool.__repr__`，而后者**把 `connection_kwargs` 原样拼进字符串** —— 实测输出含 `password=明文口令`。一次 `logger.debug("pool=%s", pool)` 就能把口令写进日志（`CLAUDE.md` §4 红线 11 / 14）。因此：`RedisEndpoint` 自定义 `__repr__`（口令以 `***` 占位）；连接池改用 `RedactedConnectionPool` 子类（**只覆写 `__repr__`，不代理任何 redis-py API** —— 不是「客户端包装类」，不违反 D3）；`RedisResource` 另提供 `redacted_url()` 显式诊断出口（与 `DatabaseResource.redacted_url()` 同口径）。掩码按**键集合**（`password` / `username` / `ssl_password` / `credential_provider`）而非单个字面量 —— `connection_kwargs` 是 redis-py 的**可扩展**字典，只认字面量 `'password'` 等于把「新增一个凭据参数」变成「新增一处明文泄露点」，而池的 `repr` 是这条防线上唯一可打印的形态。口令**仍留在 `connection_kwargs` 里**（AUTH 需要它）—— 脱敏只保证「可打印形态」不含明文，不改变连接行为 |
| D5-4 | **测试实例隔离** | `compose.test.yaml` 增独立 `redis-test` 实例（`redis:7-alpine`、tmpfs 数据目录、宿主机端口 16379、独立一次性口令）；每用例独立 key 前缀 `ea_test:<唯一 ID>:`，清理一律用 **`SCAN`** 迭代（`KEYS` 会阻塞 Redis 主线程）；用例失败时**保留**现场并打印脱敏清理命令 |
| D5-5 | **Redis 客户端的 import 归属** | 只允许出现在 `infrastructure/redis/**`；架构守卫按**顶层包名前缀**匹配（`import redis` / `import redis.asyncio` / `from redis.asyncio import Redis` 一律命中），`TYPE_CHECKING` 块同样计入。**覆盖范围是全部被扫描位置**（业务包 / `shared/` / 其它基础设施子包 / 组合层 `apps/`）—— 归属是**唯一**的，不是「业务包豁免、其它位置随便」 |
| D5-7 | **脱敏契约的单一来源**（Phase 0.5F-01 补充） | 本 ADR 确立的三处脱敏（校验异常、连接串、连接池 ``repr``）此前**各写各的**，掩码形态不一致（`<已脱敏>` vs `***`）。Phase 0.5F-01 裁决：**脱敏契约下沉为一份共享定义**（`infrastructure/redaction.py`）—— 掩码 `***`、兜底串 `<无法脱敏的连接串>`、凭据型键集合 `CREDENTIAL_KEYS` 各只有**一份**；Redis 侧调用共享契约，不再自写第二套。**机密字段判定改为类型驱动**：字段类型是 `SecretStr` 即自动受保护，**无需登记**（新增机密字段忘记登记，从「必然泄露」降为「不可能」）。模块放在 `infrastructure/` 的**根下** —— 配置层、Redis 客户端、数据库资源三处**同层**依赖它，避免子包之间的反向依赖与循环导入 |

### D6 —— 挂账项（不在本阶段实现）

- **把 Redis 纳入 readiness 判定的时机**：首个候选是 **Phase 2 事件 Pub/Sub
  接入** —— 通知丢失虽有 PostgreSQL 补发兜底，但补发路径需要 Redis 存活。
  届时须**同时开 ADR**，且契约要求：**Redis 检查失败 → readiness 返回 503，
  liveness 仍恒定成功**。
- **`decode_responses=True` 是否按用途切换**（引入二进制值场景时）——
  本阶段不预设，切换方式留给实际需求出现时决定。
- **`rediss://` 的客户端证书 / CA 参数** —— 本阶段只表达「用 TLS 连」，
  mTLS 参数需要时另开 ADR。

### D7 —— 健康检查：Redis 不纳入 readiness 判定，绝不影响 liveness

- **liveness（`/health/live`）**：**代码零改动**。现状是「刻意不注入配置、
  不访问任何外部依赖」，Redis 接入后该性质不变 —— Redis 故障绝不影响 liveness。
- **readiness（`/health/ready`）**：**本阶段不新增 Redis 检查项，判定逻辑零改动**。
  理由：readiness 的语义是「必需依赖」（基线 §13.4 中 Redis 是缓存 / Pub/Sub /
  限流 / 协调，**不是事实来源**）；Phase 0.5B 同样未把数据库纳入 readiness；
  让探针每次都做一次 Redis 往返，会把 Redis 的延迟引入**每一次**健康检查。
- 上述两条由集成测试锁死（Issue #34）：以错误 Redis 配置启动应用 →
  `/health/live` 返回 200、`/health/ready` 返回 200 且判定里不出现 Redis 项。

**替代方案**：

| 方案 | 不采纳的理由 |
|---|---|
| 把 Redis 纳入 readiness（本阶段） | Redis 当前不承载必需能力；会让 Redis 抖动造成无谓摘流，并给每次健康检查加一次往返延迟 |
| 把 Redis 纳入 liveness | liveness 判定的语义是「进程是否正常」；外部依赖故障会让编排系统反复重启一个其实能服务的进程 |
| readiness 里给 Redis 单列一项「非必需」 | 响应体里出现一个永远不影响判定的项，只会让人误以为它在起作用 |

> **修订（2026-12-04 · Phase 0.7-01）**：本决策 D7 的**原表述全部保留**以便追溯，
> 但已由 [ADR-0025](0025-health-check-readiness-model.md) **显式修订**：
>
> - **liveness 部分完全保留** —— 恒 200、零外部依赖判定，不做任何改动。
> - **readiness 部分修订** —— 本阶段起 readiness 纳入**关键依赖**的连通性探测
>   （PostgreSQL 为关键依赖），并引入**进程阶段**门控；
>   「readiness 零远端 IO」的立场不再成立（Phase 0.6-01 §5.4 同步修订）。
> - **Redis 部分实质保留 + 字面修订** —— Redis 仍是**可选依赖**，
>   探测失败**不参与**就绪判定（readiness 仍 200）；
>   变化是 Redis 检查项**出现在响应中**，但放在**独立的 `optional` 分区**，
>   与判定项 `checks` **物理隔离** —— 该分区隔离正面回应了上表「单列一项非必需」
>   的原始顾虑。
> - 「每次往返引入延迟」的顾虑由 **TTL 缓存 + 并发合并**消解（见 ADR-0025 D6）。

## 影响

- Phase 2 接入事件 Pub/Sub 时，只需要「在 `RedisResource` / `get_redis_client`
  之上扩展」，**不另起一套** Redis 入口。
- Redis 故障不会让 API 进程起不来；而**配置**错误（协议写错、端口越界、
  库号越界）会在启动阶段直接暴露。
- Redis **不进入**就绪判定 —— 摘流决策仍只由必需依赖决定。
- 依赖清单只增加 `redis` 一项生产依赖；`aio-pika` / `langgraph` / `langchain-core` /
  `langfuse` / `pymilvus` / `minio` 仍未引入。
- 架构守卫新增一条规则：业务包 import `redis` 一律判违规 ——
  Redis 访问始终收口在基础设施层。
- 本 ADR **不推进 Phase 2**：只交付 Redis 客户端与基础访问能力。
