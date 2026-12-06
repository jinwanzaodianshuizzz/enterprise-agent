# ADR-0037：本地登录认证与令牌契约（Phase 1.1）

- **状态**：Accepted（2026-12-06 项目负责人裁决）
- **日期**：2026-12-06
- **来源**：[`docs/development/README.md`](../development/README.md) §一
  （基线 Phase 1 的 **Phase 1.1「IAM 登录与令牌」** 子阶段）+ `CLAUDE.md` §5.1
  （轻量级内置 IAM + Identity Adapter）
- **关联**：[ADR-0026](0026-agent-core-runtime-phase-1.0.md)（Phase 1.0 的开发态身份提供方）、
  [ADR-0020](0020-fastapi-application-skeleton.md) D1 ~ D10（接入层骨架与错误信封）、
  [ADR-0021](0021-fastapi-skeleton-supplementary-decisions.md)（错误信封细节）、
  [ADR-0016](0016-iam-schema-design.md)（`iam` 侧表结构裁决）、
  [ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与编号隔离）、
  [ADR-0006](0006-alembic-migration-policy.md)、`CLAUDE.md` §4 红线 6 / 11 / 14
- **裁决人**：项目负责人

## 问题

`CLAUDE.md` §5.1 定的第一阶段范围是「**轻量级内置 IAM + Identity Adapter**」：
实现基础 `Tenant` / `User` / `Role` / `Permission`、**本地登录认证**、
服务端身份上下文注入，并定义统一的 `IdentityProvider` / `AuthProvider` 接口。

Phase 1.0 交付的身份提供方是**开发态静态身份** —— 从
`EA_DEV_IDENTITY_TENANT_ID` / `EA_DEV_IDENTITY_USER_ID` 读固定值，
且 `production` 环境**禁止**配置它（[ADR-0026](0026-agent-core-runtime-phase-1.0.md) 的启动期护栏）。
于是生产环境**没有任何可用的身份来源** —— `POST /agent/execute` 在生产上恒返回 503。

Phase 1.1 要补上这条链路。有四件事必须在动工前定，否则实现会各写各的，
而其中两件**直接关系到安全性**：

1. **口令怎么存、怎么校验** —— `iam.user.password_hash` 这一列已经存在
   （`docs/database/database-design.md` §2.3.4 写的是「argon2 / bcrypt 自带盐」）；
2. **令牌是什么形状、怎么签发、怎么校验**；
3. **身份从哪儿来** —— 现有 `IdentityProvider.current_identity()` **不接受任何参数**，
   它拿不到「本次请求带没带令牌」；
4. **不引入第三方依赖还是引入** —— `pyproject.toml` 里目前**一个**认证 / 加密
   依赖都没有，而 `CLAUDE.md` §6.1 要求「不随意增加第三方依赖（新增依赖需说明
   理由与替代方案）」，同时要求「优先采用成熟、开源、可维护的技术」。

## 决策

### D1 —— 认证方式是**本地登录**（`iam.user.auth_source = 'local'`）

口令哈希存 `iam.user.password_hash`。`oidc` / `ldap` 属**后续**企业统一
身份认证接入（`CLAUDE.md` §5.1），本期**不实现**，但 `auth_source` 列已经预留 ——
接入外部 IdP 时只需补齐实现，不改表结构。

### D2 —— 登录入参是 **`tenant_code` + `username` + `password`**

`iam.user` 的唯一约束是 `(tenant_id, username)` —— **用户名只在租户内唯一**，
没有全局唯一的用户名。因此登录**必须带租户**，`tenant_code` 是
`iam.tenant.code`（全局唯一的租户业务标识）。

**为什么用 `tenant_code` 而不是 `tenant_id`** —— `tenant_id` 是 UUIDv7，
对人类不可读；登录表单里填租户编码是常规做法，且 `iam.tenant.code` 本来
就被设计成「登录名、配置作用域都按它引用」（设计文档 §2.3.1）。

### D3 —— 口令哈希用**标准库 PBKDF2-HMAC-SHA256**，哈希串**自带算法标识**

哈希串格式（**自描述**）：

```text
pbkdf2_sha256$<iterations>$<salt_b64>$<hash_b64>
```

* 算法 = `pbkdf2_sha256`，取自标准库 `hashlib.pbkdf2_hmac`；
* 迭代次数默认 **600000**（OWASP 对 PBKDF2-HMAC-SHA256 的建议值），
  由配置项 `EA_AUTH_PASSWORD_HASH_ITERATIONS` 控制；
* 盐为 16 字节随机值（`os.urandom`），**每个口令独立**；
* 校验用 `hmac.compare_digest`（**恒定时间**比较，避免时序侧信道）。

**为什么不按设计文档原写的 argon2 / bcrypt** —— 两者都需要**新增第三方依赖**
（`argon2-cffi` / `bcrypt`，前者还带二进制 wheel）。本期要引入的只有
「本地登录」这一件事，为它引入一个编译型依赖的收益不抵成本。
PBKDF2-HMAC-SHA256 是 **FIPS 认可**、OWASP 认可的标准 KDF，
且**由 Python 标准库提供**，不是自研算法。

**格式自带算法标识是刻意的** —— 将来若改用 argon2id，只需在校验器里
按前缀加一个分支，**存量哈希不需要迁移**（新口令用新算法，旧口令继续按
旧算法校验，登录成功时顺带重算升级 —— 本期不做重算，但格式已经为此留好门）。

**设计文档同步更新** —— §2.3.4 的「argon2 / bcrypt 自带盐」改为
「算法与参数由哈希串自携带（本期 `pbkdf2_sha256`）」。

### D4 —— 令牌是 **HS256 的 JWT**，**标准库实现**，载荷**只放身份标识**

JWT 的三段式结构（RFC 7519）用标准库的 `hmac` / `hashlib` / `base64` /
`json` 实现。

**载荷字段**（JWT 里的 JSON **键名**）：`iss` / `sub`（用户 id）/
`tid`（租户 id）/ `iat` / `exp` / `jti`。

> **载荷 ≠ 解析结果** —— `TokenClaims` 是**解析后的领域视图**
> （`user_id` / `tenant_id` / `issuer` / `issued_at` / `expires_at` /
> `token_id`），字段名是 **Python 侧的**、比 JWT 键名更直白。两者
> 一一对应：`sub → user_id`、`tid → tenant_id`、`iss → issuer`、
> `iat → issued_at`、`exp → expires_at`、`jti → token_id`。

**载荷里绝不放角色与权限** —— 角色会变（授权调整、角色禁用），把角色
烤进令牌意味着**令牌到期前无法收回权限**。权限判定属 Tool Executor
（`CLAUDE.md` §4 红线 7），第一阶段更不该在令牌里放授权结论。

**校验必须做的事**（少一条都是漏洞）：

* `alg` **只接受 `HS256`** —— 显式拒绝 `none`、拒绝一切非对称算法
  （防「算法混淆」攻击）；
* 签名用 `hmac.compare_digest` 比较；
* 必填字段齐全、类型正确；
* `exp` 未过期、**未过期太多**（允许固定时钟偏移容忍）；
* `iss` 与配置的 issuer 一致；
* 令牌**长度上限**（防超长输入拖垮解析）。

**为什么不引入 PyJWT** —— PyJWT 的价值主要在**多算法支持**（RS/ES + JWKS），
而本期只有 HS256 一种（对称，密钥来自配置，不需要公钥分发）。
引入它带来的是**依赖面 + 一份「它到底校验了什么」的信任**。
手写 HS256 的代码路径短、可逐行审阅，且**测试用例可以逐条覆盖上面那份清单**。

**替代方案已评估**（`CLAUDE.md` §6.1 要求说明）：
①`PyJWT` —— 多算法与 JWKS 支持好，但本期用不上，依赖面更大；
②`python-jose` —— 同上，且历史上 CVE 较多，**不选**；
③`authlib` —— 功能全，但面向 OAuth/OIDC 场景，本期只是「本地登录发令牌」。

**将来切换路径** —— 令牌串自带 `alg` 与 `iss`，签发与校验**都收敛在
`application/iam/tokens.py` 一个模块**里；接入企业 IdP 时换成非对称签名
（JWKS）只需替换该模块的实现，调用方不变。

### D5 —— 令牌密钥、有效期、签发方是**配置项**

| 配置项 | 默认 | 说明 |
|---|---|---|
| `EA_AUTH_TOKEN_SECRET` | 空 | HMAC 密钥。**`production` 必填**且长度 ≥ 32 |
| `EA_AUTH_TOKEN_TTL_SECONDS` | `3600` | 令牌有效期 |
| `EA_AUTH_TOKEN_ISSUER` | `enterprise-agent` | `iss` 声明值 |

**`production` 护栏** —— 沿用既有护栏形态（**拒绝启动**，不是运行期告警）：
`production` 环境必须配置 `EA_AUTH_TOKEN_SECRET`，且长度 ≥ 32 字符。
理由与既有护栏同源：**启动期拒绝**比运行期 500 好查得多。

**为什么密钥不进数据库** —— 令牌密钥是**部署形态**（一个部署一套），
不是业务数据；`app.config_*` 是 Agent 运行时配置，语义完全不同
（`CLAUDE.md` §5.4）。

### D6 —— 身份注入：**Bearer 令牌优先，无令牌回退开发态身份**

`IdentityProvider.current_identity()` **增加一个可选参数**
`bearer_token: str | None = None`。理由：这个协议是**唯一**的「本次请求是谁」
入口，要让它看见令牌，最自然的做法就是**把令牌作为参数传进去** ——
而不是另开一条旁路（旁路会让「令牌身份」与「静态身份」两套语义并存）。

**优先级**：

1. 请求带了 `Authorization: Bearer <token>` → **走令牌身份**；
2. 没带 → **走开发态静态身份**（`production` 不装配，故生产环境此路不通）；
3. 两者都不可用 → **401**。

**`production` 下必须带令牌** —— 开发态身份在生产根本不会装配，
所以「回退」在生产**自动不存在**，不需要额外的环境判断分支。

**`IdentityProvider` 协议签名变更的影响面** —— 只有两个实现
（`StaticDevelopmentIdentity` 与新增的令牌提供方）与一个调用方
（`AgentService`），改动可控。

### D7 —— 每次解析令牌都**回查数据库**：用户状态 + 角色

令牌**只证明「签发时这个人是谁」**，不证明「他现在还有权限」。
所以解析令牌后必须**回查 `iam.user`**：

* 用户不存在 → **401**；
* 用户状态 `DISABLED` / `LOCKED` → **403**；
* 状态 `ACTIVE` → 取**角色编码列表**（经 `iam.user_role` → `iam.role`），
  装配进 `AuthenticatedIdentity.roles`。

**代价**：每个请求多一次数据库查询。第一阶段可接受 ——
且这是**正确的默认**：禁用一个用户应当**立即生效**，而不是等他手上的令牌过期。

**`permissions` 恒为空集** —— 与开发态身份一致。权限判定属 Tool Executor
（Phase 4），令牌与身份对象都不承载授权结论（`CLAUDE.md` §5.9）。

### D8 —— 错误契约：**401 不区分「用户不存在」与「口令错误」**

| 情形 | 状态码 | `code` |
|---|---|---|
| 缺字段 / 类型不对 | **422** | `VALIDATION_ERROR` |
| 租户不存在 / 用户不存在 / 口令错误 / 令牌无效或过期 | **401** | `AUTHENTICATION_ERROR` |
| 用户 `DISABLED` / `LOCKED` | **403** | `PERMISSION_DENIED` |
| 令牌提供方需要数据库但数据库未启用 | **503** | `DEPENDENCY_UNAVAILABLE` |

**为什么用户不存在与口令错误都返回 401** —— 分成
「用户不存在 404」与「口令错误 401」等于给攻击者一个**用户名枚举**的
oracle。两者**同一状态码、同一错误码、同一文案**。

**403 与 401 的区分是有意的** —— 「你的凭据是对的，但这个账号现在不能用」
与「你的凭据不对」是**两件不同的事**，运维排障需要区分；而用户是否存在
（口令错误那侧）**不区分**。

### D9 —— 登录成功**记录 `last_login_at`**

复用既有 `UserRepository.record_login()`（已实现，条件更新 + 受影响行数判定）。

### D10 —— 本期**不做**：refresh token、登出、注册、改密、锁定策略

无状态 JWT 的**登出**是「令牌到期前无法撤销」—— 本期用**短有效期**
（默认 1 小时）缓解，撤销列表属后续能力。注册与改密属管理端
（Phase 6）。**明确不做**，避免范围蔓延。

### D11 —— 种子数据走 **`scripts/seed_data.py`**，口令**从环境变量传入**

**不硬编码任何默认口令** —— 仓库里出现一个「默认管理员口令」，
它迟早会出现在某个演示环境里并被当成生产口令用。

种子脚本需要：租户编码、租户名、管理员用户名、**口令（环境变量）**。
口令哈希由脚本调用**同一套哈希实现**（D3）生成 —— 哈希格式只有一处定义。

### D12 —— 角色读取需要**映射 `iam.role` 与 `iam.user_role` 两张表**

D7 要取角色编码，必须读 `iam.user_role` → `iam.role`。
这两张表此前**未映射 ORM**。ORM 映射表数量因此由 **15 张 → 17 张**
（15 = 14 张既有 + [ADR-0036](0036-checkpoint-reference-run-decoupling.md) D8 新增的
`runtime.execution_checkpoint_run_ref`）。

**不映射就得用裸 SQL 查业务表** —— 违反 `CLAUDE.md` §6.1 的同源纪律。

**`iam.permission` / `iam.role_permission` 本期不映射** —— 权限判定属
Tool Executor（Phase 4），本期身份对象里 `permissions` 恒为空集，
读权限没有消费方。

### D13 —— **不新增任何第三方依赖**

`pyproject.toml` 的生产依赖清单**不变**。理由：

* 口令哈希 —— 标准库 `hashlib` 提供的**标准 KDF**，非自研；
* 令牌签名 —— 标准库 `hmac` / `hashlib` / `base64` / `json`，
  HS256 的实现路径短且可逐行审阅（替代方案已评估，见 D4）；
* 随机盐 / `jti` —— 标准库 `secrets` / `uuid`。

**代价要认** —— 标准库没有「现成」的令牌库，自己实现意味着
**自己承担校验清单的完整性**。D4 列出的校验清单与对应的单元测试
是这份决策的对价；测试必须覆盖「篡改签名 / 过期 / `alg=none` /
错误 issuer / 缺字段 / 超长令牌」六类。

## 影响

### 影响① —— 配置项由 **39 项 → 44 项**

新增 5 项：`EA_AUTH_TOKEN_SECRET` / `EA_AUTH_TOKEN_TTL_SECONDS` /
`EA_AUTH_TOKEN_ISSUER` / `EA_AUTH_PASSWORD_HASH_ITERATIONS` /
`EA_AUTH_PASSWORD_MIN_LENGTH`。

`backend/tests/unit/test_future_resource_contracts.py` 的配置项数量断言
与 `CLAUDE.md` §7.2 的配置项清单**同步更新**。

### 影响② —— 新增端点

`POST {EA_API_PREFIX}/auth/login` —— 同步登录，返回
`{access_token, token_type, expires_in, user_id, tenant_id, display_name, roles}`。

**请求体不含任何「以防万一」的身份字段** —— 与
`POST /agent/execute` 同一纪律（`CLAUDE.md` §4 红线 6）。

### 影响③ —— `POST /agent/execute` 的身份来源变为「令牌优先」

路由从 `Authorization` 头取 Bearer 令牌并透传给服务层 ——
**请求体仍然不接受身份字段**。

### 影响④ · 补充 —— Task 幂等键的**来源**仍未裁决

接入层的**幂等键契约**（客户端从哪拿键、放哪个请求头）**未裁决** ——
它需要客户端与前端配合，属独立立项，已挂账到
[`docs/development/README.md`](../development/README.md)「已知待办」。

Phase 1.1 与本 ADR 只提供**服务端侧**的去重能力，不定义键的来源。

### 影响④ —— ORM 映射表数量 **15 → 17**

`iam.role` / `iam.user_role` 加入 ORM 与显式导入清单。

### 影响⑤ —— `docs/database/database-design.md` §2.3.4 的哈希算法表述更新

「argon2 / bcrypt 自带盐」→「算法与参数由哈希串自携带（本期 `pbkdf2_sha256`）」。

## 修订

* **2026-12-06** —— 初版裁决通过（§D1 ~ §D13）。
