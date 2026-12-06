# 数据库自动化测试（Phase 0.2B-05 建立，Phase 0.2B-08B 完善护栏）

用**真实 PostgreSQL** 验证 Phase 0.2B 的数据库结构与约束，把「设计文档 ↔ DDL ↔ 实际行为」
三者钉在一起，防止后续变更悄悄破坏既有设计。

## 快速开始

```bash
# 1. 起一个独立的测试实例（与开发库完全隔离，端口 15432）
docker compose -f deploy/compose/compose.test.yaml up -d

# 2. 装测试依赖
cd backend && uv sync --group dev

# 3. 跑
cd backend && uv run pytest tests/integration/database -q
```

需要换实例时用环境变量覆盖（都不设则用默认值）。**所有环境变量的读取集中在
`backend/tests/settings.py`**，其余模块一律从那里导入，不再自行 `os.environ.get`：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `EA_TEST_ADMIN_DATABASE_URL` | `postgresql://ea_test:testpass@127.0.0.1:15432/postgres` | 管理库连接串，用于建库/删库 |
| `EA_TEST_PSQL` | `shutil.which("psql")` | psql 客户端路径（`init_db.sql` 依赖 `\ir` 元命令） |
| `EA_TEST_ALLOW_NONLOCAL_ADMIN` | 未设置 | 管理库指向**非本机**地址时必须显式设为 `1`，否则套件**直接失败** |
| `EA_TEST_ALLOW_DESTRUCTIVE` | 未设置 | 在**非本机**实例上执行破坏性脚本时必须显式设为 `1` |
| `EA_TEST_REQUIRE_EXPLICIT_ADMIN_URL` | 未设置 | 置 `1` 后未设 `EA_TEST_ADMIN_DATABASE_URL` 即**直接失败**（CI 用） |

> **只认 `EA_TEST_*` 前缀**。测试**不读** `DATABASE_URL` / `POSTGRES_URL` 之类的通用变量 ——
> 那会让「本机跑测试」与「CI 跑测试」连到完全不同的库，且很难排查。

## 覆盖范围

| 分组 | 文件 | 内容 |
|---|---|---|
| 3.1 结构 | `test_schema_structure.py` | 5 个 Schema；42 张表不多不少；`app.skill_definition` 有意不预建；**逐表逐列**核对列名/类型/可空/默认值；逐表核对主键 |
| 3.2 外键 | `test_foreign_keys.py` | 外键集合与设计文档完全一致；删除行为均为 `ON DELETE RESTRICT`；FK 列均建索引；**父行不存在时必须拒绝写入**、父行存在时必须写入成功 |
| 3.3 唯一约束 | `test_unique_constraints.py` | 25 条普通 UNIQUE + 15 条部分唯一索引；每条都做「重复被拒 / 不同值放行」双向验证；`runtime.session_lock` 与 `app.agent_config` 成对部分唯一索引单独点名测试 |
| 3.4 CHECK | `test_check_constraints.py` | 49 条枚举取值 CHECK + 3 条主体三列式 CHECK；逐条做正反用例；可空列允许 NULL |
| 3.5 Sequence | `test_sequence.py` | 全局序列 `runtime.fencing_token_seq` 存在、不被任何列拥有、递增、并发无重复 |
| 3.6 初始化流程 | `test_init_flow.py` | 空库初始化成功且结构完整；`\ir` 机制确实执行了版本化脚本；初始化脚本不依赖当前工作目录；初始化幂等；初始化不破坏已有数据；模板库被拒；脚本出错时能定位到具体文件与对象 |
| 3.7 破坏性重置 | `test_dev_reset.py` | 重置后结构与初始化入口一致；重置确实清空业务数据；重置**不**影响业务 Schema 之外的对象（Checkpointer / `public`）；`postgres` / `template1` 上被守卫拒绝、`template0` 无法连接；重置脚本不依赖当前工作目录 |

## 隔离与清理

* **独立测试库**：会话开始时新建 `ea_test_<随机>` 库，用真实入口脚本 `scripts/init_db.sql` 初始化，
  会话结束删除。**从不连接开发库，也不对开发库做任何重置。**
* **逐用例回滚**：每个用例一个独立连接，用例结束统一回滚 → 用例之间互不影响，不依赖执行顺序。
* **失败留痕**：用例失败时**不回滚**，改为提交并保留临时库，会话结束时打印库名与
  `DROP DATABASE` 清理命令 —— 绝不自动删除失败现场。
  **setup 阶段失败（fixture 自身抛错）同样算失败并保留现场** —— 恰恰是最需要留痕的场景。
  清理命令中的口令会**脱敏**为 `***`（会进 CI 日志）。
* **只删自己建的库**：删除前校验库名带 `ea_test_` 前缀**且**在本次会话创建集合里。
* 数据全部由行工厂按 catalog 推导生成，**不含任何真实业务数据**。

## 危险操作护栏

本套件会**建库、删库、执行破坏性脚本**，因此设了四层护栏
（判定逻辑集中在 `safety.py`，是**纯函数**，有单元测试覆盖 —— 验证护栏本身不需要连库）：

1. **目标实例断言** —— 管理库连接默认只允许指向**本机**（`127.0.0.1` / `localhost` / `::1`）。
   指向远端地址且未设 `EA_TEST_ALLOW_NONLOCAL_ADMIN=1` 时，套件**直接失败**（不是跳过）：
   误配环境变量时，绝不能在别人的服务器上建库、删库。
2. **管理库身份断言** —— 连接目标必须是 PostgreSQL 管理库（`postgres` / `template1`）。
   把业务库当管理库说明连接串配错了，直接失败。
3. **破坏性脚本授权** —— 在非本机实例上执行 `dev_reset_db.sql` 需要额外的
   `EA_TEST_ALLOW_DESTRUCTIVE=1`；本机测试实例默认允许（数据在 tmpfs 上，容器销毁即消失）。
4. **删除对象白名单** —— 只删**本次会话自己创建**且带 `ea_test_` 前缀的库；
   删除动作幂等（库已不存在不算失败）。

此外 `scripts/dev_reset_db.sql` 自身也带受保护库守卫（拒绝在 `postgres` / `template0` /
`template1` 上执行）；守卫用例用 `psql -1`（单事务），即使守卫失效，`DROP SCHEMA` 也随事务回滚。

## 关键设计

* `design_spec.py` —— 把 `docs/database/database-design.md` 解析成结构化规格。
  设计文档是**唯一事实来源**，测试不硬编码表结构。
* `catalog.py` —— 读取 PostgreSQL 实际 catalog（表/列/主键/外键/唯一/CHECK/序列）。
* `row_factory.py` —— 依据 catalog 自动生成**合法**的行，用于把每条约束单独拎出来验证。
* `safety.py` —— 危险操作的护栏判定（纯函数）。
* `paths.py` —— 路径常量集中管理。
* `backend/tests/settings.py` —— 全局配置入口（环境变量集中读取）。

## 扩展约束

* **不要在设计文档里没有的列上加 CHECK 约束** —— 测试会比对 CHECK 集合，多了就报错。
* 修改表结构时，**先改 `docs/database/database-design.md`，再改 `scripts/sql/V*.sql`**，
  测试会强制两者一致。
