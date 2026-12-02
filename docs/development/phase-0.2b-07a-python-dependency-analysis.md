# Phase 0.2B-07A：Python 后端依赖管理现状分析

> **临时文档** —— 用于阶段评审与人工确认，非正式设计文档，不作为架构基线。
> 确认后如需转为正式记录，请另建 ADR 或正式设计文档，并处理本文件的去留。

- **状态**：待人工确认
- **日期**：2026-12-02
- **范围**：只读分析，未修改任何工程文件、未安装或升级依赖
- **结论**：具备进入依赖管理实施阶段的条件，但需先裁决 Q1 / Q2 / Q4 三项

---

## 一、当前 Python 工程现状

**目录结构**（`backend/`，src 布局，ADR-0013 已追认）：

```
backend/
├── pyproject.toml          # 唯一依赖声明文件
├── uv.lock                 # 唯一锁文件（192 行 / 14 包），当前未纳入版本控制
├── .venv/                  # uv 创建，CPython 3.11.15
├── apps/                   # api / agent_worker / tool_worker / rag_worker / scheduler
│                            # （maintenance_worker 未建，ADR-0012 记 Phase 2 补）
├── src/enterprise_agent/   # 六层包骨架，仅 __init__.py，无任何业务代码
│   └── application/ harness/ runtime/ integration/ infrastructure/ shared/
└── tests/                  # unit / integration / e2e / load 四层目录
    └── integration/database/  # 已落地真实 PostgreSQL 自动化测试（8 个测试文件）
```

**关键事实**：

- `src/enterprise_agent/` 各层**只有包初始化文件**，**没有任何业务模块**，因此当前**没有任何生产依赖的实际使用点**。
- 唯一在跑的代码是 `tests/integration/database/`，直接用 `psycopg` 同步 API 连 PG。
- `backend/apps/*/` 目前也是空包。

**与依赖相关的历史决策**：

| 来源 | 结论 |
|---|---|
| ADR-0006 | **开发阶段不使用 Alembic 或迁移框架**，走版本化 SQL 脚本（`scripts/sql/V0001__*.sql`） |
| ADR-0013 | 后端工程独立 `backend/pyproject.toml`，打包边界不外溢 |
| ADR-0015 / `docs/database/database-design.md` L60、L317 | Python 3.11 **无 `uuid.uuid7()`**（3.14 起），PG 原生 `uuid7()` 需 **PG 18**；**「应用层生成 UUIDv7」必须在依赖选型阶段处理**（第三方库或自研） |
| `docs/development/phase-0.2a-...md` L88 | 0.2A 阶段刻意「不声明任何 dependencies」，固化责任显式推给 Phase 0.2B |
| `CLAUDE.md` §11 | 已固化命令口径：`uv sync --all-groups` / `uv sync --group dev` / `pytest tests/unit -q` |
| Skills（`agent-runtime-development` L304） | 「用项目已有 Python 测试技术栈…**不为本 Skill 引入新依赖**」；L345 检查项「无新增第三方依赖」 |

---

## 二、当前依赖文件及依赖情况

**文件清单**：仅 `backend/pyproject.toml` + `backend/uv.lock`。**无** requirements.txt / Pipfile / poetry.lock / setup.py / constraints.txt。

**当前声明**：

```toml
requires-python = ">=3.11,<3.12"
dependencies = []          # 生产依赖为空

[dependency-groups]
dev = ["pytest>=8.3", "pytest-asyncio>=1.0", "pytest-cov>=6.0", "psycopg[binary]>=3.2"]
```

**锁定结果**（14 包）：pytest 9.2.0 / pytest-asyncio 1.5.0 / pytest-cov 7.1.0 / psycopg+binary 3.3.9 + 传递依赖（pluggy、iniconfig、packaging、pygments、coverage、typing-extensions、tzdata、colorama）。

**一致性校验**（已实测）：

- `uv lock --check` → `Resolved 14 packages`，**lock 与 pyproject 一致**。
- `uv sync --frozen --all-groups --dry-run` → `Would make no changes`，**环境与 lock 一致**。
- `uv.lock` 的 `requires-python = "==3.11.*"`（由 pyproject 派生），与 `.venv/pyvenv.cfg` 的 3.11 一致。

**已发现的缺口（重要）**：

| # | 缺口 | 影响 |
|---|---|---|
| G1 | **`[tool.ruff]` 与 `[tool.mypy]` 配置段存在，但 ruff / mypy 未声明为依赖**；本机 `which ruff` / `which mypy` 均无结果（`uv tool list` 只有 pre-commit） | 工具链**不可复现**。仓库根与 `backend/` 下的 `.ruff_cache/0.17.6/` 说明 ruff 0.17.6 曾被外部方式运行过，但没有任何声明来源 |
| G2 | `backend/uv.lock` **未纳入版本控制**（git status `?? backend/uv.lock`） | 锁文件是本次依赖管理的核心产物，必须提交；`.gitignore` 中 `uv.lock` 是注释状态（不会被忽略），可正常 `git add` |
| G3 | `build-system.requires = ["hatchling"]` 但 hatchling **不在 lock 中** | 当前根包为 editable、uv 不触发构建，故不报错；一旦 `uv build` 或以非 editable 方式安装即会缺构建后端 |
| G4 | 无 `backend/.python-version` | 换机/换人时 Python patch 版本漂移（当前 3.11.15），无工具级固定 |
| G5 | 无 `[tool.uv]` 配置（如 `required-version`、index 策略）；无 CI；无 `.pre-commit-config.yaml`（全局装了 pre-commit 4.7.0 但未接仓库） | 依赖安装与质量门禁未闭环 |
| G6 | 根目录存在**游离 `.venv`**（仅含 pip），且当前 shell 的 `VIRTUAL_ENV` 指向它，`uv sync` 会告警 `VIRTUAL_ENV does not match the project environment path` | 与 `backend/.venv` 混淆，易误用；建议清理 |
| G7 | **UUIDv7 生成方案未决**（ADR-0015 显式挂账到依赖选型阶段） | 这是 0.2B 唯一一个**被 ADR 明确要求在依赖清单中解决的**问题 |
| G8 | `pythonpath = ["src"]` 与 hatchling 的 `packages` 重复但无害 | 低优先级 |

---

## 三、推荐的依赖分组

uv 的 `[dependency-groups]`（PEP 735）原生支持组间 include，建议分 **4 组**：

### 组 1：`dependencies`（生产运行时）

**当前阶段保持为空**，与 0.2A 决策一致、也与「无业务代码」的事实一致。

理由：项目约束明确「不为了覆盖清单而机械添加所有依赖」；且 §5.4 要求配置快照不可变，生产依赖应随实际接入的 Integration Layer Adapter 逐个落地。**不建议**现在预置 FastAPI/LangGraph 等尚未使用的依赖 —— 它们会提前固化 LangChain/LangGraph 的版本线，而这些库 majors 变动频繁（见第四节风险）。

### 组 2：`dev`（开发质量工具链，与运行时无关）

```toml
dev = [
    "ruff>=0.17",     # 补齐 G1
    "mypy>=2.4",      # 补齐 G1
]
```

`[tool.ruff]` / `[tool.mypy]` 配置已存在，**声明与配置对齐**是本次最低成本的正确动作。

### 组 3：`test`（测试工具链）

```toml
test = [
    "pytest>=8.3",
    "pytest-asyncio>=1.0",
    "pytest-cov>=6.0",
    "httpx>=0.29",    # 未来 FastAPI TestClient / ASGI 契约测试
]
```

`httpx` 现在加还是后加取决于 Phase 1 是否做 API 层测试；但 `httpx` 体积小、无冲突面，且是 FastAPI 测试的硬依赖，**建议现在纳入**。

### 组 4：`integration`（基础设施集成测试驱动）

```toml
integration = [
    "psycopg[binary]>=3.2",   # 现有 PG 集成测试
]
```

把 PG 驱动从 `dev` 移到独立组，语义上更准（它是「跑集成测试所需的基础设施客户端」，不是「开发工具」），且未来可加 `testcontainers` 之类。

### 组间关系

```
dev (ruff, mypy)
  └── include-group = ["test"]  →  include-group = ["integration"]
```

使 `uv sync --group dev` 一次装齐全部开发所需，`uv sync --no-dev` 得到纯净生产环境。

---

## 四、建议的依赖版本及兼容性风险

以下为**下一阶段实际要落地时**的选型建议（当前阶段不执行）：

### 4.1 必选（本次实施范围）

| 包 | 建议 | 备注 |
|---|---|---|
| ruff | `>=0.17` | 本地缓存版本 0.17.6，与 `[tool.ruff] target-version=py311` 匹配 |
| mypy | `>=2.4` | `strict = true` 已配置，依赖无第三方库 |

### 4.2 Phase 1 接入期候选（暂不落地，先记录风险）

| 包 | PyPI 最新 | 建议约束 | 兼容性风险 |
|---|---|---|---|
| fastapi | 0.165.0 | `>=0.115` | 依赖 Pydantic v2；与 `pydantic-settings` 2.x 配套无冲突 |
| uvicorn | 0.55.0 | `>=0.30` | 建议 `[standard]`，含 httptools/uvloop；macOS 需编译，wheel 齐全 |
| pydantic | 2.14.4 | `>=2.9,<3` | v2 稳定线；须避免与 pymilvus 的旧 pydantic v1 兼容层混用 |
| pydantic-settings | 2.16.3 | `>=2.5` | 与 FastAPI 同生态 |
| sqlalchemy | **2.1.9** | **建议 `>=2.0,<2.2`** | ⚠️ **2.1 是新 major 次线**，与 2.0 存在 API 变化（如 `Session`/`Row` 行为、类型注解收紧）；langgraph-checkpoint-sqlalchemy 对 SA 2.0 支持最成熟，**建议先锁 2.0.x** |
| redis | 8.2.0 | `>=5,<9` | redis-py 8.x 需 `>=3.11`，与本项目一致；redis-py 5→8 有 API 调整，需按 Adapter 封装隔离 |
| aio-pika | 10.2.3 | `>=9,<11` | 纯 asyncio，与 AsyncIO 栈一致；**不选同步 pika**（会阻塞事件循环） |
| httpx | 0.29.0 | `>=0.27` | 测试用；与 FastAPI TestClient 同族 |

### 4.3 Phase 2/3/5 候选（更高风险，建议延后到对应阶段再定版）

| 包 | PyPI 最新 | 风险说明 |
|---|---|---|
| langgraph | 1.2.25 | **v1 大版本线**，与 langchain-core 1.8.5 强耦合，**必须成对锁定**，不可分别放开 |
| langchain-core | 1.8.5 | 同上；langgraph v0.x 与 v1.x 的 API 差异大 |
| langgraph-checkpoint-postgres | 3.2.1 | 基线要求「LangGraph Postgres Checkpointer」；**依赖 psycopg 3** → 与集成测试驱动同源，利好 |
| pymilvus | **3.0.4**（2.x 最新 2.5.9） | ⚠️ **v3 刚发布**，protobuf/grpc 依赖约束变化大；Milvus 服务端版本需匹配。**建议先锁 2.5.x**，v3 等生态稳定后再评估 |
| minio | 7.2.20 | 稳定，无冲突 |
| langfuse | 5.3.0 | ⚠️ v2→v3→v5 SDK API 变动大，且与 langchain 集成层耦合；**建议在接入时锁死版本** |
| asyncpg | 0.32.0 | 见第七节「驱动选型」待确认项 |

### 4.4 明确排除

- **Alembic** —— ADR-0006 已 Accepted，开发阶段禁用，**不纳入**（如未来引入须单独 ADR）。
- **Elasticsearch / 独立 Reranker / 额外 MQ / Kubernetes 客户端** —— 基线「第一阶段不引入」。

### 4.5 已识别的跨依赖兼容风险

1. **SQLAlchemy 2.1 vs LangGraph Checkpointer**：langgraph-checkpoint-sqlalchemy 对 SA 2.0.x 兼容性最稳，2.1.x 需实测。
2. **PyMilvus 3.x 的 protobuf/grpc 约束**：可能与 langchain/langfuse 的传递依赖形成 grpcio 版本冲突，建议**在锁文件层面用 `[tool.uv] conflicts` 显式声明**。
3. **langchain-core v1 要求 `>=3.11,<4`**：与本项目 `==3.11.*` 兼容，无风险。
4. **pytest 9.x 的插件 API 收紧**：现有 4 个插件均为官方且已验证兼容；后续引入第三方 pytest 插件需复核。

---

## 五、Python 3.11 与 uv 环境是否满足要求

| 项 | 实测结果 | 判定 |
|---|---|---|
| uv | `/opt/homebrew/bin/uv`，**0.13.8** | ✅ 满足 |
| Python 3.11 可用性 | `python3.11 --version` → **3.11.15**（系统已有）；uv 托管解释器 `cpython-3.11-macos-aarch64-none` 3.11.15 | ✅ 满足（双保险） |
| 项目 venv | `backend/.venv`，CPython 3.11.15，`uv = 0.13.8` | ✅ 与 pyproject 约束、lock 一致 |
| lock 一致性 | `uv lock --check` → Resolved 14 packages | ✅ 通过 |
| 环境一致性 | `uv sync --frozen --all-groups --dry-run` → no changes | ✅ 通过 |
| PyPI 可达性 | `https://pypi.org/simple/fastapi/` → HTTP 200 | ✅ 可安装 |
| 平台 | macOS arm64（aarch64），所有候选包均有 cp311 arm64 wheel | ✅ 无编译障碍 |

**结论**：Python 3.11 + uv 的**环境完全满足要求**，无需额外安装或升级任何东西。

---

## 六、下一步需要修改的文件清单

| # | 文件 | 动作 | 必要性 |
|---|---|---|---|
| 1 | `backend/pyproject.toml` | 新增 `test` / `integration` 依赖组；`dev` 组补 `ruff`、`mypy`；`dev` 组 include `test` + `integration`；新增 `[tool.uv]` 段（`required-version`、必要的 `conflicts` 声明） | **必改** |
| 2 | `backend/uv.lock` | `uv lock` 重新生成 | **必改** |
| 3 | `backend/uv.lock`（Git） | `git add` 提交锁文件（修 G2） | **必改** |
| 4 | `backend/.python-version` | 新建，内容 `3.11.15`（修 G4） | 建议 |
| 5 | `.gitignore` | 确认 `uv.lock` 不被忽略（当前 `# uv.lock` 注释状态 = 不忽略 ✅）；补 `.mypy_cache/`（`.ruff_cache/` 已在 L212） | 建议 |
| 6 | `CLAUDE.md` §11 | 命令段与实际分组对齐（`uv sync --group dev` 的语义随分组调整而变） | 建议 |
| 7 | `backend/Makefile` 或 `scripts/lint.sh` | 统一 `lint` / `typecheck` / `test` 入口（无 CI 时的替代） | 可选，需确认 |
| 8 | `docs/adr/00XX-*.md` | **仅当** 产生新的架构级裁决（见第七节驱动选型 / UUIDv7 方案） | 待确认 |
| 9 | 根目录游离 `.venv/` | 删除（修 G6），`backend/.venv` 保留 | 建议 |

**明确不在本次范围**：不改 `scripts/init_db.sql`、不新增 SQL 脚本、不动任何业务代码、不引入 CI（无 CI 基础设施）。

---

## 七、存在的待确认事项

| # | 事项 | 影响 | 建议 |
|---|---|---|---|
| Q1 | **PostgreSQL 驱动选型：asyncpg vs psycopg[binary] 3 的异步模式** | 测试已在用 psycopg 同步；生产若用 asyncpg，则测试与生产**两套驱动、两套类型**，`asyncpg` 的 JSONB/UUID 行为与 psycopg 不同，SQLAlchemy dialect 不同 | **建议统一用 psycopg[binary] 3 async**（与 langgraph-checkpoint-postgres 同源，减少一套依赖与一类差异）。需裁决 |
| Q2 | **UUIDv7 生成方案**（ADR-0015 明确挂账到本阶段） | 3 条路：(a) 第三方库（`uuid6` 等，2025.0.1）；(b) 仓库内自研（PostgreSQL 无 uuid7 时，成本可控且无外部依赖）；(c) 降级 uuid4 并回写文档 | 基线文档明确「须在依赖选型阶段处理」，**必须本次给结论**。倾向 (b) 自研 + 后续 ADR 记录 |
| Q3 | **目标 PostgreSQL 版本**（compose.test 现为 `postgres:16-alpine`） | PG 18 有原生 `uuid7()`，可省掉应用层方案；影响 §5.3 Checkpointer 与 uuid 策略 | 需确认生产基线版本 |
| Q4 | **是否现在预置生产依赖到 `dependencies`** | 建议**保持为空**，但需确认是否同意「逐模块落地」而非「一次性铺满」 | 建议保持为空 |
| Q5 | **依赖组粒度**：是否拆出 `integration` 组（把 psycopg 移出 dev） | 影响 `uv sync --group dev` 的语义与 §11 命令文档 | 建议拆 |
| Q6 | **是否引入 pre-commit / CI** | 全局已装 pre-commit 4.7.0 但仓库无配置；无 CI | 本次可不做，建议单独排期 |
| Q7 | **构建后端 hatchling 是否入 lock** | `uv build` 或发布场景需要 | 建议 `uv lock` 时以 `build-system.requires` 正常解析，或显式确认 |
| Q8 | **企业内网 PyPI 镜像/代理** | 影响 `[tool.uv] index` 配置与 CI 可复现性 | 需确认是否存在内网源 |

---

## 最终判断

**具备进入依赖管理实施阶段的条件。** 依据：

1. **工程底座齐备**：src 布局、pyproject、uv.lock、venv 四件套已就位且三者一致性已实测通过（`uv lock --check` 与 `uv sync --dry-run` 均无差异）。
2. **环境完全满足**：uv 0.13.8 + CPython 3.11.15 + PyPI 可达，无任何安装障碍。
3. **约束来源明确**：Python 3.11、uv、pyproject、锁文件、分组要求全部与 CLAUDE.md / 基线 / ADR 一致，无冲突。
4. **本次改动面可控**：核心是补齐 G1（ruff/mypy 声明）、G2（lock 提交）、分组重构，风险低、可回滚。

**但实施前需要先裁决 3 项**（否则会返工）：

- **Q1 PostgreSQL 驱动选型**（asyncpg vs psycopg 异步）—— 决定生产依赖清单的第一行；
- **Q2 UUIDv7 方案** —— ADR-0015 已显式要求在本阶段结账，不能再挂账；
- **Q4 是否预置生产依赖** —— 决定 `dependencies` 是保持空还是铺开。

Q3、Q5～Q8 可按本文给出的建议默认值执行，若无异议视为通过。

**下一步动作建议**：裁决 Q1/Q2/Q4 后，按「dev 工具链补齐 → test/integration 分组 → lock 重生成并提交 → .python-version 与 .gitignore 微调 → §11 命令同步」五步执行，执行后只跑与本次改动直接相关的最小充分测试集（`backend/tests/integration/database`），**不跑全量**。
