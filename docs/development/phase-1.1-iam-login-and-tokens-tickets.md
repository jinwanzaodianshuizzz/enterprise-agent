# Phase 1.1 · IAM 登录与令牌 —— 票据

规格：[`phase-1.1-iam-login-and-tokens.md`](./phase-1.1-iam-login-and-tokens.md)
决策：[ADR-0037](../adr/0037-local-authentication-and-token-contract.md)

## 一、票一览

| 内部编号 | 标题 | 阻塞于 | 落地层次 | 实现状态 |
|---|---|---|---|---|
| `EA-1110-T01` | 配置项与 `production` 护栏 | 无 | Infrastructure | ✅ 已完成 |
| `EA-1110-T02` | 口令哈希模块 | T01 | Application | ✅ 已完成 |
| `EA-1110-T03` | 令牌模块（HS256 JWT） | T01 | Application | ✅ 已完成 |
| `EA-1110-T04` | 角色数据层（`iam.role` / `iam.user_role` ORM + 仓储） | 无 | Application | ✅ 已完成 |
| `EA-1110-T05` | 登录服务 | T02 / T03 / T04 | Application | ✅ 已完成 |
| `EA-1110-T06` | 令牌身份提供方与组合身份提供方 | T03 / T04 | Application | ✅ 已完成 |
| `EA-1110-T07` | 登录端点 | T05 | Application | ✅ 已完成 |
| `EA-1110-T08` | 应用装配与 `agent/execute` 的令牌透传 | T06 | Application | ✅ 已完成 |
| `EA-1110-T09` | 种子脚本 | T02 / T04 | 脚本 | ✅ 已完成 |
| `EA-1110-T10` | 文档回填 | T01 ~ T09 | 文档 | ✅ 已完成 |

**全部完成（2026-12-06）** —— 实施记录见
[`phase-1.1-iam-login-and-tokens.md`](./phase-1.1-iam-login-and-tokens.md)
与 ADR-0037。

## 二、阻塞图

```text
T01 ─┬─► T02 ─┐
     └─► T03 ─┼─► T05 ─► T07 ─► T08
T04 ───────────┘        ▲
                        T06
```

---

### EA-1110-T01：配置项与 `production` 护栏

**新增 5 项**（规格 §七）：`EA_AUTH_TOKEN_SECRET` /
`EA_AUTH_TOKEN_TTL_SECONDS` / `EA_AUTH_TOKEN_ISSUER` /
`EA_AUTH_PASSWORD_HASH_ITERATIONS` / `EA_AUTH_PASSWORD_MIN_LENGTH`。

**护栏**（`production` **拒绝启动**）：`EA_AUTH_TOKEN_SECRET` 未配置 ⇒ 拒绝；
长度 < 32 ⇒ 拒绝。

**连带**：配置项数量断言 **39 → 44**；`.env.example` 补 5 条；
`CLAUDE.md` §7.2 配置项清单同步。

**必跑**：`tests/unit/test_future_resource_contracts.py`、`tests/unit/test_settings*.py`

---

### EA-1110-T02：口令哈希模块

`application/iam/password.py` —— `hash_password()` / `verify_password()`。
格式与算法见规格 §二。**不抛异常**（畸形输入 ⇒ `False`）。

**必跑**：`tests/unit/test_iam_password.py`（**新增**）

---

### EA-1110-T03：令牌模块

`application/iam/tokens.py` —— `TokenIssuer.issue()` / `.decode()`。
九项校验清单见规格 §三。失败一律抛 `TokenValidationError`（**不区分原因**）。

**必跑**：`tests/unit/test_iam_tokens.py`（**新增**）——
必须覆盖九项清单**各一条**用例，尤其「`alg=none`」「篡改签名」「过期」「错误 issuer」。

---

### EA-1110-T04：角色数据层

* `application/iam/models.py` 增 `Role` / `UserRole` ORM（**对照 DDL 逐字**）；
* `application/iam/repository.py` 增 `RoleRepository` / `UserRoleRepository`
  与「取用户的角色编码列表」查询（**强制带 `tenant_id`**）；
* `application/orm_registry.py` 显式导入清单增两个模型。

**必跑**：`tests/unit/test_orm_models.py`、`tests/integration/database/test_iam_repositories.py`

---

### EA-1110-T05：登录服务

`application/iam/auth_service.py` —— 流程见规格 §五。
错误码见 ADR-0037 D8。**「用户不存在」与「口令错误」同一条 401**。

**必跑**：`tests/unit/test_iam_auth_service.py`（**新增**，用 fake 仓储）+
集成（真库）

---

### EA-1110-T06：令牌身份提供方与组合身份提供方

`application/iam/token_identity.py` —— `TokenIdentityProvider` /
`CompositeIdentityProvider`；`application/iam/identity.py` 的
`IdentityProvider` 协议**增可选参数** `bearer_token`，
`StaticDevelopmentIdentity` 随之调整。

**必跑**：`tests/unit/test_identity.py`（**扩已有文件**，未另建
`test_iam_identity.py` —— 身份相关的单测原本就在那里，拆开会割裂）

---

### EA-1110-T07：登录端点

`application/api/routers/v1/auth.py` —— `POST /auth/login`。
请求体**只有** `tenant_code` / `username` / `password`（**无任何身份字段**）。
响应体见规格 §五。

**必跑**：`tests/integration/api/`（扩）

---

### EA-1110-T08：应用装配与令牌透传

* `app.py` 的 `assemble_agent_runtime` —— 装配组合身份提供方；
* `deps.py` —— Bearer 令牌提取依赖；
* `routers/v1/agent.py` —— 把令牌透传给服务层；
* `services/agent_service.py` —— `current_identity(bearer_token)`。

**验收**：带合法令牌访问 `agent/execute` ⇒ 身份来自令牌；
无令牌且无开发态身份 ⇒ **401**（不再是 503）。

---

### EA-1110-T09：种子脚本

`scripts/seed_data.py` —— 幂等；口令从 `EA_SEED_ADMIN_PASSWORD` 读；
未设置 ⇒ **拒绝执行**；创建系统角色并授予管理员用户。

---

### EA-1110-T10：文档回填

* `docs/development/README.md` —— 台账新增 Phase 1.1 行；
* `CLAUDE.md` §7.2 —— 配置项清单 39 → **44**；ORM 覆盖口径同步；
* `docs/database/database-design.md` §2.3.4 —— 哈希算法表述更新；
* `docs/development/phase-1.1-iam-login-and-tokens.md` —— 实现状态回填。
