# Phase 1.1 · IAM 登录与令牌

**阶段定位**：基线 Phase 1（工程基础与核心 Agent）的第 **2** 个实施子阶段。
Phase 1.0 交付了「开发态静态身份」，本阶段交付**真正的登录与令牌** ——
让 `production` 环境有可用的身份来源。

**权威决策**：[ADR-0037](../adr/0037-local-authentication-and-token-contract.md) D1 ~ D13。
本文只写**实现细节**；凡与 ADR-0037 冲突，以 ADR-0037 为准。

---

## 一、模块落点

| 模块 | 路径 | 职责 |
|---|---|---|
| 口令哈希 | `application/iam/password.py` | 哈希 / 校验；**格式自描述** |
| 令牌 | `application/iam/tokens.py` | 签发 / 校验；**HS256 JWT** |
| 登录服务 | `application/iam/auth_service.py` | 登录编排（查租户 → 查用户 → 校验口令 → 取角色 → 签发 → 记登录时间） |
| 令牌身份 | `application/iam/token_identity.py` | `TokenIdentityProvider` + `CompositeIdentityProvider` |
| 身份协议 | `application/iam/identity.py` | `IdentityProvider` 协议**增可选参数**；`StaticDevelopmentIdentity` 随之调整 |
| 登录路由 | `application/api/routers/v1/auth.py` | `POST /auth/login` |
| 角色数据层 | `application/iam/models.py` + `repository.py` | 增 `Role` / `UserRole` ORM 与仓储 |

**全部落在 Application 层** —— 接入层与身份服务都是 Application 层的事
（`CLAUDE.md` §3）。口令哈希与令牌签发**不落 Infrastructure 层** ——
它们不是「外部系统的 SDK 适配」，是本系统的身份逻辑；
放 Infrastructure 会让业务语义沉到最底层。

---

## 二、口令哈希格式

```text
pbkdf2_sha256$600000$<salt_b64>$<hash_b64>
```

* 分隔符 `$`；**恰好 4 段** —— 段数不符即校验失败（不抛异常，返回 `False`）；
* `salt_b64` / `hash_b64` 用 **标准 base64**（`base64.b64encode`），
  解码失败即校验失败；
* 哈希值 32 字节（SHA-256 输出长度）；
* 比较用 `hmac.compare_digest`。

**API 形状**：

```python
def hash_password(password: str, *, iterations: int) -> str: ...
def verify_password(password: str, encoded: str) -> bool: ...
```

`verify_password` **对任何畸形输入都返回 `False`** —— 不抛异常。
理由：畸形哈希串来自**存储损坏或篡改**，属异常路径；
但把它当成「口令不匹配」处理更安全（不泄露「这条哈希有问题」这个信息）。

---

## 三、令牌格式

标准 JWT 三段式：`header.payload.signature`，各段 **base64url 无填充**。

**Header**：`{"alg": "HS256", "typ": "JWT"}` —— `alg` **恒为** `HS256`。
**Payload**：`{"iss", "sub", "tid", "iat", "exp", "jti"}`。

**校验清单**（D4，逐条对应测试）：

| # | 检查 | 失败后果 |
|---|---|---|
| 1 | 令牌长度 ≤ 4096 | 拒绝 |
| 2 | 恰好 3 段 | 拒绝 |
| 3 | header / payload 均为合法 base64url + 合法 JSON **对象** | 拒绝 |
| 4 | `alg == "HS256"`（**显式拒绝 `none`** 与一切非对称算法） | 拒绝 |
| 5 | 签名匹配（`hmac.compare_digest`） | 拒绝 |
| 6 | `iss` == 配置的 issuer | 拒绝 |
| 7 | `sub` / `tid` 是合法 UUID；`iat` / `exp` 是整数 | 拒绝 |
| 8 | `exp` 未过期（容忍 ≤ 30 秒时钟偏移） | 拒绝 |
| 9 | `iat` 不在未来（容忍 ≤ 30 秒） | 拒绝 |

**「拒绝」一律是同一个错误**：`TokenValidationError`，
**不区分失败原因**（签名错 / 过期 / alg 错 对调用方是同一件事）。

**API 形状**：

```python
class TokenIssuer:
    def issue(self, *, user_id: uuid.UUID, tenant_id: uuid.UUID) -> str: ...
    def decode(self, token: str) -> TokenClaims: ...   # 失败抛 TokenValidationError
```

`TokenClaims` 是 frozen dataclass：`user_id` / `tenant_id` / `issued_at` / `expires_at` / `jti`。

---

## 四、身份提供方的组合

```
Bearer 令牌 ──► TokenIdentityProvider ──┐
                                          ├──► CompositeIdentityProvider ──► AuthenticatedIdentity
开发态静态 ──► StaticDevelopmentIdentity ┘
```

**`CompositeIdentityProvider.current_identity(bearer_token)`**：

1. `bearer_token` 非空 ⇒ 委派给 `TokenIdentityProvider`；
2. 否则 ⇒ 委派给 `StaticDevelopmentIdentity`（未配置时抛
   `IdentityUnavailableError`）；
3. 两者都没有 ⇒ 抛 **`AuthenticationRequiredError`（401）**。

**装配**（`app.py` 的 `assemble_agent_runtime`）：

* 开发态身份**已配置** ⇒ 装 `StaticDevelopmentIdentity`；
* `EA_AUTH_TOKEN_SECRET` **已配置** ⇒ 装 `TokenIdentityProvider`
  （需要数据库会话工厂 —— 此时资源已建立，见 `app.py` 的 lifespan 顺序）；
* 两者都没装 ⇒ `identity_provider = None` ⇒ 接入层返回 **503**（既有语义不变）。

**`production` 的差别只体现在「开发态身份装不上」** ——
`Settings` 的既有护栏拒绝在 production 配置开发态身份，
所以生产环境**自动**只有令牌一条路，无需额外的环境分支。

---

## 五、登录流程

```text
POST /auth/login  {tenant_code, username, password}
  │
  ├─ 查租户（iam.tenant.code）           ── 不存在 ──► 401
  ├─ 查用户（tenant_id, username）        ── 不存在 ──► 401
  ├─ 校验用户状态                          ── DISABLED/LOCKED ──► 403
  ├─ 校验口令（verify_password）           ── 不匹配 ──► 401
  ├─ 取角色编码（iam.user_role → iam.role）
  ├─ 记录 last_login_at
  └─ 签发令牌
```

**响应体**：

```json
{
  "access_token": "...",
  "token_type": "Bearer",
  "expires_in": 3600,
  "user_id": "…",
  "tenant_id": "…",
  "display_name": "…",
  "roles": ["admin"]
}
```

**「用户不存在」与「口令错误」同一条 401**（D8）。

**为什么登录要在 `iam.user` 上做「租户 + 用户名」两级查找** ——
`username` 租户内唯一（`CLAUDE.md` §5.1 / 设计文档 §2.3.4），
没有全局唯一用户名，单查 `username` 会跨租户撞名。

---

## 六、令牌身份解析（每个请求）

```text
Authorization: Bearer <token>
  │
  ├─ decode(token)                        ── 失败 ──► 401
  ├─ 查用户（token.sub）                   ── 不存在 ──► 401
  ├─ 校验用户状态与租户一致                 ── 不一致/禁用 ──► 403
  ├─ 取角色编码
  └─ 返回 AuthenticatedIdentity(tenant_id, user_id, roles, permissions=())
```

**「租户一致」的校验** —— 令牌里的 `tid` 必须与**库里用户的 `tenant_id`** 一致。
不一致 ⇒ 401。理由：令牌被篡改（虽然签名会挡住）之外，
更现实的原因是**密钥复用**（两个环境共用同一个 secret）——
一致性校验能挡住这类事故。

---

## 七、配置项

| 配置项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `EA_AUTH_TOKEN_SECRET` | `str` | `""` | HMAC 密钥。**production 必填**且长度 ≥ 32 |
| `EA_AUTH_TOKEN_TTL_SECONDS` | `int` | `3600` | 令牌有效期（秒），≥ 60 |
| `EA_AUTH_TOKEN_ISSUER` | `str` | `"enterprise-agent"` | `iss` 声明值 |
| `EA_AUTH_PASSWORD_HASH_ITERATIONS` | `int` | `600000` | PBKDF2 迭代次数，≥ 10000 |
| `EA_AUTH_PASSWORD_MIN_LENGTH` | `int` | `8` | 口令最小长度（种子脚本与将来的注册端点用） |

**`production` 护栏**（拒绝启动，与既有护栏同一形态）：

* `EA_AUTH_TOKEN_SECRET` **未配置** ⇒ 拒绝启动；
* `EA_AUTH_TOKEN_SECRET` **长度 < 32** ⇒ 拒绝启动。

**为什么长度下限是 32** —— HS256 的密钥强度取决于**密钥长度**，
32 字符（≥ 256 bit 的熵下限）是最基本的门槛。

**为什么口令最小长度是配置项而不是常量** —— 部署形态不同，
企业可要求更长；与 `EA_AGENT_MAX_QUERY_LENGTH` 同一口径
（上限来自配置，协议层不写死）。

---

## 八、种子数据

`scripts/seed_data.py` —— 创建默认租户与管理员用户。

* **幂等**：已存在则跳过（按 `tenant.code` / `(tenant_id, username)` 判存在）；
* **口令从环境变量读**（`EA_SEED_ADMIN_PASSWORD`），**不硬编码**；
* 口令哈希调用 `application.iam.password.hash_password` —— **格式只有一处定义**；
* 创建一个 `is_system = true` 的系统角色（如 `tenant_admin`）并授予该用户；
* 未设置 `EA_SEED_ADMIN_PASSWORD` ⇒ **拒绝执行并说明原因**（不生成随机口令后打印）。

**为什么要有系统角色** —— `iam.role.is_system` 的语义就是「系统预置角色
（如租户管理员），不可删除」（设计文档 §2.3.3）。第一阶段没有管理端，
种子脚本是唯一的角色来源。

---

## 九、测试映射

| 改动 | 必跑测试集 |
|---|---|
| 口令哈希 | `tests/unit/test_iam_password.py`（**新**） |
| 令牌 | `tests/unit/test_iam_tokens.py`（**新**） |
| 登录服务 | `tests/unit/test_iam_auth_service.py`（**新**）+ 集成（真库） |
| 角色仓储 | `tests/integration/database/test_iam_repositories.py`（扩） |
| 登录端点 | `tests/integration/api/`（扩） |
| 身份注入 | `tests/unit/test_identity.py`（扩 —— 未另建 `test_iam_identity.py`） |
| 配置项 | `tests/unit/test_future_resource_contracts.py`（数量断言）、`tests/unit/test_settings*.py` |
| ORM 映射 | `tests/unit/test_orm_models.py`（映射表数 17） |
| 架构守卫 | `tests/unit/test_architecture_imports.py`（全量） |

---

## 十、验收标准

1. `POST /auth/login` 用正确凭据 ⇒ **200** + 合法令牌；
2. 用错误口令 / 不存在的用户 / 不存在的租户 ⇒ **同一 401**（文案与错误码一致）；
3. 用户 `DISABLED` / `LOCKED` ⇒ **403**；
4. 缺字段 ⇒ **422**；
5. 带合法令牌访问 `POST /agent/execute` ⇒ 身份来自**令牌**（租户 / 用户 / 角色正确）；
6. 带**篡改签名**的令牌 ⇒ **401**；
7. 带**过期**令牌 ⇒ **401**；
8. 带 `alg=none` 的令牌 ⇒ **401**；
9. `production` 未配置 `EA_AUTH_TOKEN_SECRET` ⇒ **拒绝启动**；
10. `production` 配置了开发态身份 ⇒ **拒绝启动**（既有护栏不变）；
11. 无令牌且无开发态身份 ⇒ **401**（不再是 503 —— 凭据问题不是依赖问题）；
12. 禁用用户后，其**未过期**的令牌立即失效 ⇒ **403**。
