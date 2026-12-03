# Phase 0.5D-01 · Ticket 拆分索引

本页是 **Phase 0.5D-01 拆分结果的仓库内索引**。

- **权威来源是 GitHub Issues** —— 每张票的完整正文、验收标准、讨论记录都在
  父票 [`#27`](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/27)
  的子票里。本页**不复制**票面内容，只提供：内部编号 ↔ Issue 号对照、
  依赖边、实施顺序映射、以及代码注释里的编号约定。
- **规格来源** 是
  [`phase-0.5d-01-redis-client.md`](./phase-0.5d-01-redis-client.md)
  （下称「规格」）。规格的「实施顺序」阶段 A～D 与本页的 9 张**票**不是一一对应
  —— 对应关系见下文「规格阶段 ↔ Ticket 映射」。
- **架构决策留痕** 见
  [`docs/adr/0024-redis-client-foundation.md`](../adr/0024-redis-client-foundation.md)。

---

## 一、票一览

内部编号 `EA-05D01-Txx` 用于代码注释与提交信息；Issue 号用于跟踪与讨论。

| 内部编号 | Issue | 标题 | 依赖（Blocked by） | 实现状态 |
|---|---|---|---|---|
| `EA-05D01-T01` | [#28](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/28) | Redis 依赖声明与 Settings 配置项 | 无（可立即开始） | **已实现并关票**（`78894a3`） |
| `EA-05D01-T02` | [#29](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/29) | Redis 测试实例与测试隔离夹具 | 无（可立即开始） | **已实现并关票**（`78894a3`） |
| `EA-05D01-T03` | [#30](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/30) | 连接通路：配置 → 连接池与客户端 → 真实 Redis 往返 | #28、#29 | **已实现并关票**（`78894a3`） |
| `EA-05D01-T04` | [#31](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/31) | RedisResource 生命周期资源 | #30 | **已实现并关票**（`78894a3`） |
| `EA-05D01-T05` | [#32](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/32) | lifespan 集成与应用装配 | #31 | **已实现并关票**（`78894a3`） |
| `EA-05D01-T06` | [#33](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/33) | Redis 基础访问入口（依赖注入） | #32 | **已实现并关票**（`78894a3`） |
| `EA-05D01-T07` | [#34](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/34) | 探针行为与 Redis 故障场景 | #32、#33 | **已实现并关票**（`78894a3`） |
| `EA-05D01-T08` | [#35](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/35) | 架构守卫扩展：业务包不得直接 import Redis SDK | #30 | **已实现并关票**（`78894a3`） |
| `EA-05D01-T09` | [#36](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/36) | ADR-0024 与阶段文档同步 | #28 ~ #35 全部 | **已实现并关票**（`78894a3`） |

> 「实现状态」记录**仓库工作区**的实际进度，与 Issue 的 open/closed 状态**独立** ——
> 票的关闭由项目负责人决定，不由实现者代办。
>
> 全部 9 张票的标签已由 `needs-triage` 翻为 `ready-for-agent`（规格与拆分结果
> 已确认并开工）。
>
> **全部 9 张票已于 2026-12-04 由项目负责人决定关票**（含父票 #27），
> 每票均已附「关票说明」评论（落地文件 / 提交 / 验收结果）。

---

## 二、依赖图

```text
#28 (T01 依赖与配置) ─┐
                      ├─→ #30 (T03 连接通路) ─┬─→ #31 (T04 生命周期资源) ─→ #32 (T05 lifespan) ─→ #33 (T06 访问入口) ─┐
#29 (T02 测试夹具) ───┘                       │                                                        │              │
                                                  └─→ #35 (T08 架构守卫)                            └─→ #34 (T07 探针与故障场景) ┤
                                                                                                                             │
                            #36 (T09 ADR 与文档) ←──────────────────────────────────────────────────────────────┘
```

**可立即开始**：`#28`、`#29`（无前置）。
**下一步**：`#30`（依赖 #28、#29）—— 它是唯一的收敛点：依赖与测试设施齐备后
一次性打通真实 Redis 往返。

---

## 三、规格阶段 ↔ Ticket 映射

规格 D11 的四个实施阶段与票的对应：

| 规格阶段 | 内容 | 对应票 |
|---|---|---|
| A | 依赖与配置 | #28 |
| B | 客户端与资源 | #30、#31、#32、#33 |
| C | 测试设施与集成测试 | #29、#30、#34 |
| D | 守卫与文档 | #35、#36 |

规格 D1～D11 与票的覆盖关系：

| 规格决策 | 覆盖票 |
|---|---|
| D1 客户端选型与版本 | #28、#30 |
| D2 配置形态与校验 | #28 |
| D3 客户端与连接池 | #30 |
| D4 生命周期与装配 | #31、#32、#33 |
| D5 访问能力最小集 | #30、#31、#33 |
| D6 目录结构与依赖声明 | #28、#30、#31 |
| D7 健康检查 | #32、#34 |
| D8 测试环境与隔离 | #29、#34 |
| D9 架构守卫 | #35 |
| D10 基线一致性 | #28、#36 |
| D11 实施顺序 | 全部（顺序即依赖图） |

---

## 四、代码中的编号约定

代码注释里出现的 `Phase 0.5D-01 · EA-05D01-Txx`，按本页对照即可定位到 Issue：

| 位置 | 编号 | 对应 Issue |
|---|---|---|
| `backend/src/enterprise_agent/infrastructure/config/settings.py`（Redis 配置段） | `EA-05D01-T01` | #28 |
| `backend/tests/unit/test_redis_config.py` | `EA-05D01-T01` | #28 |
| `backend/tests/unit/test_redis_test_config.py` | `EA-05D01-T02` | #29 |
| `backend/src/enterprise_agent/infrastructure/redis/client.py` | `EA-05D01-T03` | #30 |
| `backend/tests/unit/test_redis_client.py` | `EA-05D01-T03` | #30 |
| `backend/src/enterprise_agent/infrastructure/redis/resource.py` | `EA-05D01-T04` | #31 |
| `backend/tests/unit/test_redis_resource.py` | `EA-05D01-T04` | #31 |
| `backend/src/enterprise_agent/application/api/lifespan.py`（Redis 资源登记） | `EA-05D01-T05` | #32 |
| `backend/src/enterprise_agent/application/api/deps.py`（Redis 依赖注入） | `EA-05D01-T06` | #33 |
| `backend/tests/unit/test_redis_deps.py` | `EA-05D01-T06` | #33 |
| `backend/tests/integration/redis/test_failure_modes.py` | `EA-05D01-T07` | #34 |
| `backend/tests/integration/redis/test_probe_behaviour.py` | `EA-05D01-T07` | #34 |
| `backend/tests/unit/test_architecture_imports.py`（Redis 驱动判定） | `EA-05D01-T08` | #35 |

约定：

- 新增代码若服务于某张票，在模块或文件顶部 docstring 标注
  `（Phase 0.5D-01 · EA-05D01-Txx）`；
- 提交信息引用 **Issue 号**（`#30`），内部编号仅用于代码内追溯；
- 票面内容变更以 **GitHub Issue 为准** —— 本页只同步编号、依赖与状态。

---

## 五、裁决留痕

规格与工单冲突时的裁决记录，落在此处以免「只在对话里说过」：

| 编号 | 事项 | 裁决 | 留痕位置 |
|---|---|---|---|
| `EA-05D01-T01` | 生产环境是否强制配置 `EA_REDIS_URL` | **不强制** —— Redis 是缓存 / Pub/Sub / 限流（基线 §13.4），非事实来源；与数据库「生产必填」有意区别 | 规格 D2；ADR-0024 D2 |
| `EA-05D01-T07` | Redis 是否纳入 readiness 判定 | **不纳入**（本阶段）；纳入时机挂账为 Phase 2 事件 Pub/Sub 接入，届时须另开 ADR | 规格 D7；ADR-0024 D6 / D7 挂账项 |
| `EA-05D01-T06` × `EA-05D01-T08` | **工单冲突**：#33 要求 `application/api/deps.py` 暴露 `get_redis_client`，而 #35 禁止业务包 import `redis` SDK | 业务包**不得直接** `import redis`；但允许**经基础设施层**引用客户端类型 —— `infrastructure/redis/client.py` 重新导出 `Redis`（登记在 `__all__`），业务层写 `from enterprise_agent.infrastructure.redis.client import Redis`。该模块路径顶层是 `enterprise_agent`，不构成「直接依赖 Redis SDK」，业务包因此没有自己连 Redis 的路径 | ADR-0024 D5-1；`client.py` · `Redis` 重新导出注释 |
| `EA-05D01-T01` | 配置校验失败时 pydantic 默认把 `input_value`（含明文口令）写进 `ValidationError` | `Settings` 开启 `hide_input_in_errors=True` —— 错误文本里不再回显输入值。同时关闭了 `EA_DATABASE_URL` 的同类泄露。**补充（代码审查后）**：该开关**只影响 `str(异常)`**，`exc.errors()` / `exc.json()` 仍带明文 `input`（而这正是异常处理器与日志记录的形态）→ 追加 `model_validator(mode="wrap")` + `sanitize_validation_error()` 统一改写，机密字段的 `input` 换成掩码、`ctx` 一并丢弃；**其余字段连 `ctx` 一起原样保留**（阈值等信息不因脱敏而丢失），异常类型不变。**补充（Phase 0.5F-01 · Issue #55）**：掩码形态由 `<已脱敏>` 统一为 `***`，且机密字段判定由**字段名清单**改为**类型驱动**（`SecretStr` 即自动受保护）—— 见 ADR-0024 D5-3 / D5-7 | ADR-0024 D5-3 / D5-7；`settings.py` · `model_config` / `sanitize_validation_error` |
| `EA-05D01-T03` | redis-py 的 `Redis.__repr__` 内嵌 `ConnectionPool.__repr__`，后者**把 `connection_kwargs` 原样拼出** —— 实测含 `password=明文口令` | ① `RedisEndpoint` 自定义 `__repr__`（口令以 `***` 占位）；② 连接池改用 `RedactedConnectionPool` 子类（**只覆写 `__repr__`，不代理任何 redis-py API** —— 不是 D3 禁止的「客户端包装类」）；③ `RedisResource` 提供 `redacted_url()` 脱敏出口（与 `DatabaseResource.redacted_url()` 同口径）。口令仍留在 `connection_kwargs`（AUTH 需要）—— 脱敏只保证**可打印形态** | ADR-0024 D5-6；`client.py` · `RedisEndpoint.__repr__` / `RedactedConnectionPool`；`resource.py` · `redacted_url`。**补充（Phase 0.5F-01 · Issue #55）**：`redact_redis_url` 已**移除**，脱敏实现下沉为共享契约 `infrastructure/redaction.redact_connection_url`（Redis 资源直接调用共享实现，不再经薄封装转发） |
| `EA-05D01-T03` | 脱敏出口 `redacted_url()` / `RedactedConnectionPool` **超出规格 D5 的最小集** | **接受为必要的补强** —— 规格 D5 的最小集是「业务访问能力」，而这两者是**诊断 / 打印形态**的补救：没有它们，一次 `logger.debug("pool=%s", pool)` 就会把明文口令写进日志，违反红线 11 / 14。已在规格 D5 与 ADR-0024 D4 / D5-6 **同步补写**，不留「实现与规格不一致」的暗账 | 规格 D5「诊断出口」条目；ADR-0024 D4 / D5-6 |
| `EA-05D01-T07` | 故障场景**缺超时用例**（规格 D8 要求「连接错误 / 认证错误 / 超时」三类的具体异常） | **补齐** —— 用**真的**本地 TCP 服务端（接受连接但永不回应）制造读超时，断言 `redis.exceptions.TimeoutError`。不 mock 被测对象与网络 | 规格 D8；`tests/integration/redis/test_failure_modes.py` |
| `EA-05D01-T07` | 探针用例**未断言响应文本不含口令**（Issue #34 验收标准要求「异常文本与探针响应文本均不含口令」） | **补齐** —— 断言 `/health/live` 与 `/health/ready` 的响应文本均不含口令 | Issue #34 验收标准；`tests/integration/redis/test_probe_behaviour.py` |
| `EA-05D01-T07` | 错误口令用例靠**字面量替换** `redis-test-only-pw` 造错口令 —— 用 `EA_TEST_REDIS_URL` 覆盖后替换为空操作，用例会拿**正确口令**去连（`pytest.raises` 反而失败），且「异常文本不含口令」断言沦为空断言 | **改为按 URL 结构替换口令**（`rpartition("@")` 取主机部分，口令换成虚构值）—— 与实际口令无关，覆盖场景下同样成立 | `tests/integration/redis/test_failure_modes.py` · `_错误口令连接串` |
| `EA-05D01-T02` | 失败留痕只靠夹具内的 `print()`；**setup 阶段失败**时 `redis_prefixes` 的 `finally` 根本不执行（它依赖的 `redis_client` 已先失败），留痕清单无处可查 | **补 `pytest_sessionfinish` 汇总**（与数据库夹具同构）：把保留的前缀登记到模块级列表，会话结束时经 terminal reporter 输出 —— 保证「一定被看到」 | `tests/integration/redis/conftest.py` |
| `EA-05D01-T04` | `stop()` 之后取客户端仍报「未配置 EA_REDIS_URL」—— 实际状态是「已配置、已释放」 | **区分两种状态** —— 资源记录是否曾成功建立客户端，已释放时报「资源已释放（stop() 已调用）」，未配置时才报「未配置 EA_REDIS_URL」。排障时把「资源被停掉」误判成「没配 Redis」会让排查走错方向 | `resource.py` · `_unavailable_reason` |
| `EA-05D01-T04` | `stop()` 中 `client.aclose()` 抛错会跳过 `pool.disconnect()` → 连接泄漏 | 两段释放用 `try/finally` 组织 —— 连接池**一定**被断开，异常本身继续向上抛（不吞掉，与 `DatabaseResource.stop()` 同口径） | ADR-0024 D4；`resource.py` · `stop` |
| `EA-05D01-T03` | **接受**：URL 在配置校验与建客户端时各解析一次；`settings.py` 运行期依赖 `infrastructure.redis.client`（因而间接加载 redis SDK） | **接受为既定取舍** —— 规格 D6 明确把「URL 解析 + 配置校验辅助」都放在 `client.py`，共用**同一份**校验口径比消除一次重复解析更重要（两处校验悄悄漂移的代价更高）；两个模块同属 Infrastructure 层，不构成跨层违规 | 规格 D6；`settings.py` · `_check_redis_url` |
| `EA-05D01-T06` | ~~**接受**：`get_redis_client()` 在未装配 / 未启用时抛 `RuntimeError`，逃逸为未分类 500~~ | **原裁决已被第四轮审查推翻** —— 「与 `get_session_factory()` 口径一致」的前提是**两者语义相同**，而实际不同：数据库是事实来源、生产必填，取不到工厂只可能是装配异常（500 正确）；Redis 生产**不强制配置**，未启用是**部署形态**而非代码缺陷，落 500 会把运维引向「查堆栈」而实际只需看 `EA_REDIS_URL`。**改为**：未装配仍抛 `RuntimeError`（装配异常 → 500），未启用 / 已释放抛 `DependencyUnavailableError`（HTTP 503，`code=DEPENDENCY_UNAVAILABLE` / `category=UPSTREAM_ERROR`）。**九个错误分类不新增**（`CLAUDE.md` §5.6），503 复用 `UPSTREAM_ERROR` 分类、以错误码区分 | ADR-0024 D4；`deps.py` · `get_redis_client`；`application/api/exceptions.py` · `DependencyUnavailableError`；`tests/integration/api/test_redis_dependency.py` |
| `EA-05D01-T03` | `rediss://` 的 TLS 表达方式 | redis-py 的连接类**没有** `ssl=True` 参数 —— TLS 只能通过 `connection_class=SSLConnection` 表达（规格 D3 的「ssl 为真」按此落地） | ADR-0024 D3；`client.py` · `create_connection_pool` |
| `EA-05D01-T01` | `redis://user:口令@host`（ACL 用户名）形态 | **明确拒绝**（配置错误）—— 与其静默丢弃用户名凭据，不如在启动阶段暴露；本工程只使用口令认证 | ADR-0024 D5-2；`client.py` · `parse_redis_url` |
| `EA-05D01-T03` | URL **带 query 字符串**（`redis://host:6379?db=5`） | **明确拒绝**（配置错误）—— D2 已裁决「连接参数不进 query」，但**拒绝 ≠ 静默忽略**：静默忽略会让 `?db=5` 无声连成 db 0，业务数据落错库且无人察觉；同一语义错误，写在路径里报错、写在 query 里不报错，是最坏的组合。拒绝时的错误文本**不回显 query 内容**（query 里可能夹带凭据） | ADR-0024 D3；`client.py` · `parse_redis_url` |
| `EA-05D01-T03` | `redact_redis_url` 的 `parts.port` 读取在 `try` 之外 —— `urlsplit` **本身不校验端口**，越界 / 非数字端口是**访问属性时**才抛 `ValueError`，兜底分支拦不住 | **端口读取纳入同一个 `try`** —— 这是「安全诊断出口」，调用方不该因为一个写错的端口拿到裸异常，更不该拿到含明文口令的原文 | `client.py` · `redact_redis_url`（Phase 0.5F-01 起为 `infrastructure/redaction.redact_connection_url`） |
| `EA-05D01-T03` | 连接池 `repr` 的掩码只认**字面量** `'password'` | **改为按凭据型键集合掩码**（`password` / `username` / `ssl_password` / `credential_provider`）—— `connection_kwargs` 是 redis-py 的**可扩展**字典，只认字面量等于把「新增一个凭据参数」变成「新增一处明文泄露点」，而池的 `repr` 是这条防线上唯一可打印的形态 | ADR-0024 D5-6；`client.py` · `敏感连接参数` / `RedactedConnectionPool.__repr__` |
| `EA-05D01-T04` | `stop()` 用 `try/finally` 组织两段释放 → `finally` 里抛出的异常会**替换** try 块的异常（原异常只剩 `__context__`） | **两段释放都失败时抛的是 `aclose()` 的那个异常**，连接池的断开失败只记日志 —— 排障看到的应是真正的失败原因，而不是清理期噪音 | ADR-0024 D4；`resource.py` · `stop` |
| `EA-05D01-T04` | `start()` **非幂等** → 二次调用把前一个池孤立，既不 `aclose()` 也不 `disconnect()`，池里已建立的连接就此泄漏 | **改为幂等**（已有客户端直接返回，不重复建池）；幂等判据是「当前有没有客户端」而非「历史上启没启过」—— `stop()` 之后仍可再次 `start()` | ADR-0024 D4；`resource.py` · `start` |
| `EA-05D01-T02` | 测试配置存在「导入期快照」（`TEST_REDIS_URL`）与「每次读环境」（`test_redis_url()`）**两套口径**；且两个用例把「默认值」当成「不变式」—— 按文档用 `EA_TEST_REDIS_URL` 覆盖实例时**必然失败**（实测 2 failed） | **收敛为单一函数入口**（删除导入期快照）；断言「默认指向」前**先清掉覆盖变量**；补一条用例锁定「模块里不存在导入期快照」 | `tests/settings.py` · `test_redis_url()`；`tests/unit/test_redis_test_config.py` |
| `EA-05D01-T03` | ~~`infrastructure/redis/__init__.py` 的 docstring 宣称本包是 Redis SDK 的「**唯一合法归属**……由架构守卫拦下」—— 而守卫规则一只覆盖**业务包**（`runtime` / `application` / `harness`），`shared/` 与 `apps/` 不在其内~~ | ~~**收窄表述** —— 改为「规范归属」，并**显式写明**守卫的实际覆盖范围与绕开本包自建裸连接池的泄露后果~~ → **第四轮审查改为「把守卫补齐」**：既然归属本就该是唯一的，就**新增规则五**把 Redis SDK 的 import 限制在 `infrastructure/redis/**`，覆盖**全部**被扫描位置（业务包 / `shared/` / 其它基础设施子包 / 组合层 `apps/`）。规则一的 `禁用驱动` 相应移除 `redis`（否则同一次违规被两条规则各报一次）。docstring 随之恢复「唯一合法归属」的表述 —— **这次是守卫兑现了它，而不是文字收窄** | `tests/unit/test_architecture_imports.py` · `规则五_Redis归属唯一` / `Redis归属路径段`；`infrastructure/redis/__init__.py` · 模块 docstring；ADR-0024 D5-5 |
| `EA-05D01-T03` | 端口校验是**死代码**：`urlsplit().port` 对越界 / 非数字端口**先抛 `ValueError`**，导致 `1 <= port <= 65535` 这条检查实际只对 `port=0` 生效；非法端口的错误文案是 CPython 的通用措辞（"Port out of range 0-65535"），排障时看不出是哪个连接串的问题 | **端口自己解析** —— 不再依赖 `parts.port`：先从 `netloc` 取出端口**文本**（userinfo 按**最后一个** `@` 切分以容忍口令含 `:`；IPv6 方括号字面量单独处理），再自行校验并给出**可区分**的错误：「端口不是整数: xxx」与「端口超出 1..65535: xxx」。文本里不含口令 | `client.py` · `_extract_port_text` / `_parse_port` |
| `EA-05D01-T08` | 动态导入守卫规则四可被**绕过**：`from importlib import import_module` 之后的 `import_module(...)` 识别不到（只认 `importlib.import_module`）；且目标**不是字面量**时一律放行 —— 与本规则「扫不到就算过不构成放行」的承诺相反 | **收集导入函数别名**（`import importlib as il` / `from importlib import import_module` / `... as 别名`）后再判定调用；**非常字面量的目标一律判违规** —— 守卫无法知道运行时导入的是什么，登记不了就等于没登记。**非常字面量目标无法通过白名单放行**（白名单登记的是具体模块名） | `tests/unit/test_architecture_imports.py` · `_动态导入绑定` / `收集动态导入` / `规则四_动态导入必须显式登记` |

---

## 六、拆分阶段的未决项（非阻塞）

以下 4 项在拆分阶段识别，属实现细节或后续阶段事项，**不阻塞开工**，也未在票内
自行拍板：

| # | 事项 | 处理位置 | 落地结果 |
|---|---|---|---|
| 1 | `rediss://` 的客户端证书 / CA 参数未定义 | #30「明确不包含」已声明；生产需 mTLS 时另开 ADR | **仍挂账** —— 本阶段只表达「用 TLS 连」，mTLS 参数需要时另开 ADR（ADR-0024 D6） |
| 2 | redis-py 5.x 与 6.x 在连接池参数、异常类上的细微差异未验证 | #30 / #34 以锁定版本实际行为为准；差异超预期则**回写规格**并收窄版本上限 | **已核验** —— 实测锁定 `redis==6.4.0`（在 `>=5.2,<7.0` 区间内）：`ConnectionPool` 接受全部计划参数；`client.aclose()` 因显式传入连接池而**不代管**池生命周期，故释放顺序为 `aclose()` → `pool.disconnect()`；异常类为 `redis.exceptions.AuthenticationError` / `ConnectionError`。版本区间**不收窄** |
| 3 | 测试实例一次性口令的具体字符串未定 | #29：实现细节，须为明显虚构的测试专用值，绝不复用到开发 / 生产 | **已定** —— `redis-test-only-pw`（见 `compose.test.yaml` 与 `tests/settings.py`） |
| 4 | 「构造后未建立连接」的单元断言方式未定 | #30：只能用 redis-py 的**公开**状态判断，不得依赖私有字段 | **已定** —— 在测试里包装 redis-py 的**公开**方法 `Connection.connect` 计数，断言构造阶段调用次数为 0；不读任何私有字段 |
