# ADR-0016：`iam` Schema 表设计与部门主数据归属

- **状态**：Accepted
- **日期**：2026-12-02
- **来源**：Phase 0.2B-01 数据库设计核对、`docs/database/database-design.md` §2.3
- **裁决人**：项目负责人
- **前置**： [ADR-0015](0015-database-cross-cutting-conventions.md)（横切规范与核心 ID 策略）

## 问题

基线 §13.2（行 1434–1446）给出 `iam` Schema 的 7 张表与职责，但**无任何字段级定义**。逐表梳理时发现一个结构性缺口：

基线列出 `iam.user_department`（用户部门范围），但**没有 `iam.department` 表** —— `CLAUDE.md` §5.1（行 133）的 IAM 表清单同样不含部门表。而部门维度在基线中被多处依赖：

| 依赖点 | 位置 |
|---|---|
| Target Business System Permission 含「部门和组织范围」 | 基线 §5.4 行 722–723 |
| 知识库检索过滤依据含 `department` | 基线 §10.5 行 1264 |
| `ExecutionContext` 含 `departments` | `CLAUDE.md` §5.9 |
| IAM Schema 划分含 `user_department` | 基线 §13.2 行 1444 |

同时 `iam` 各表的字段取值集合（`status`、`auth_source`、`category`）、关联表的主键形态、冗余列策略均未确定。

## 决策

### 一、部门主数据归属：不新增 `iam.department` 表

`iam.user_department.department_id` 使用 `varchar(128)`，存储**外部组织架构（HR / OA / ERP）的部门编码**；`department_name` 作为冗余展示列。

**基线表清单维持 42 张不变**，不修订基线 §13.2。

理由：

1. 基线 §13.2 行 1446 明确「如果企业已有统一身份认证和权限系统，优先通过 Adapter 接入，**不重复建设**完整 IAM」—— 组织架构同理；
2. `ExecutionContext.departments`（`CLAUDE.md` §5.9）是服务端注入的**可信身份信息**，其值本就来自企业既有权限体系，非平台自建；
3. 本地再建一份部门主数据必然与源系统不一致，且部门树、跨租户合并、组织调整的同步成本不可控。

**后果**：部门筛选依赖外部部门编码的稳定性。若某租户确无外部组织架构，其部门编码需由该租户的接入方提供。

### 二、`iam.permission` 以 `code` 作主键，不携带 `tenant_id`

延续 [ADR-0015](0015-database-cross-cutting-conventions.md) 一的 IAM 例外。权限码是全局共享目录，租户差异通过 `app.tool_permission` / `app.knowledge_permission` 表达。

`category` 取值：`agent` / `knowledge` / `tool` / `admin` —— 对应基线 §5.4 行 702–707 的 Application Permission 四项能力。

### 三、`iam.role` 租户化，唯一约束 `(tenant_id, code)`

延续 ADR-0015 二。`is_system` 标记系统预置角色。

### 四、`iam.user` 承载本地与外部两类身份

| 项 | 裁决 |
|---|---|
| `auth_source` 取值 | `local` / `oidc` / `ldap` |
| `status` 取值 | `ACTIVE` / `DISABLED` / `LOCKED` |
| 唯一约束 | `(tenant_id, username)`、`(tenant_id, email)`、`(tenant_id, auth_source, external_id)` |
| `password_hash` | 存**不可逆哈希**（argon2 / bcrypt 自带盐），非明文；算法与参数由字符串自携带 |
| `is_superuser` | **不设该字段** |

`is_superuser` 不设的理由：避免与「角色 + 权限码」形成两套并行授权机制。授权应单一来源（`CLAUDE.md` §4 红线 6、7）。平台运维身份建议用系统预置角色（`is_system = true`）表达。

`password_hash` 与 `CLAUDE.md` §4 红线 11 不冲突：该红线针对的是外部系统凭据（须经 Credential Resolver 解析），本地登录口令哈希属必要存储。

### 五、三张关联表使用复合主键

`iam.user_role` 主键 `(user_id, role_id)`；`iam.role_permission` 主键 `(role_id, permission_code)`；`iam.user_department` 主键 `(user_id, department_id)`。

理由：三表均为纯关联表，无独立业务属性，代理键无收益，复合主键天然防重复授权。

**关联表保留冗余 `tenant_id`**：用于按租户授权查询与未来 PostgreSQL RLS 强化（基线 §13.8 行 1549）。代价是写入时须保证与 `user` / `role` 的租户一致 —— 该一致性由**应用层写入校验**保证，不引入数据库触发器。

### 六、状态枚举

| 表 | `status` 取值 |
|---|---|
| `iam.tenant` | `ACTIVE` / `DISABLED` |
| `iam.role` | `ACTIVE` / `DISABLED` |
| `iam.user` | `ACTIVE` / `DISABLED` / `LOCKED` |

### 七、`iam.user_department` 的辅助列

保留 `department_name`（冗余展示）与 `is_primary`（是否主部门）。

## 落地动作

- `docs/database/database-design.md` §2.3 ~ §2.4 —— 各表待裁决处写入本 ADR 结论，`§2.4` 汇总表状态列更新为已裁决。
- 正式架构基线**本次不修改** —— 本 ADR 的全部结论均落在基线留白范围内，未新增表、未新增字段类别，基线 §13.2 的表清单与职责描述无需修订。

## 影响

- **`iam` Schema 的 7 张表设计定稿**，字段级阻塞项在 `iam` 范围解除。
- 42 张表的基线清单保持不变，**无需基线修订**。
- 部门维度改为依赖外部组织架构编码 —— 接入方需提供部门编码，这是 Phase 1 交付的一个前置约定。
- `iam.user` 不设 `is_superuser` —— 若后续需要平台运维身份，须走系统预置角色，不得新增旁路授权字段。
