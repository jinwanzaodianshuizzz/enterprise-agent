# ADR-0028：CI 门禁流水线与文档一致性守护

- **状态**：Accepted
- **日期**：2026-12-04
- **来源**：整体架构开发计划复核 —— 「缺 CI 导致文档漂移只能靠人工回查」
- **关联**：[ADR-0027](0027-phase-numbering-mapping-and-phase1-acceptance-trim.md)（阶段编号映射与进度台账）、
  [ADR-0022](0022-database-access-foundation.md)（数据库访问基础层）、
  [ADR-0024](0024-redis-client-foundation.md)（Redis 客户端与基础访问能力）、
  [Phase 0.5F-01 规格](../development/phase-0.5f-01-configuration-management.md)（配置一致性守护的既有范式）、
  `.claude/skills/enterprise-backend-testing/SKILL.md` §12（CI 门禁与覆盖率）
- **裁决人**：项目负责人

## 问题

仓库此前**没有任何 CI**（无 `.github/` 目录）。995 个测试全靠人手动跑，
文档与代码的一致性全靠人回查。这带来两个已实际发生的后果：

1. **文档漂移无人拦截**。本轮全量审阅查出四处漂移，
   **每一处都不会触发任何编译期或运行期信号**：

   | 漂移 | 实际后果 |
   |---|---|
   | `CLAUDE.md` 配置项清单停在 29 项，模型已 39 项 | 排障的人以为 `EA_MODEL_*` 等 10 项不存在 |
   | 根 `README.md` 阶段表停在「Phase 1 未开始」，Phase 1.0 早已合并 | 对外状态失真，读者以为核心 Agent 未实现 |
   | `ADR-0020` D1 / D2 无修订指针 | 只读该 ADR 的人拿到过时的探针路径 |
   | `docs/development/README.md`（新台账）与根 README 各自维护状态 | 两处漂移后互相矛盾，无人发现 |

2. **一个更隐蔽的问题：永远被跳过的用例**。
   `destructive_allowed` 夹具声明返回 `None`、却未返回 `check_destructive_allowed()`
   的判定结果 —— 值恒为假，于是**三个破坏性脚本守卫用例在本机实例上也永远被跳过**。
   「脚本守卫在受保护库上确实会拒绝」这条断言**从未真正执行过**。
   这类缺陷测试自己发现不了（跳过的用例不算失败），只有把跑批结果摊开看才发现。

**同时**：项目的测试 Skill §12.1 已经写好了五段流水线的规范
（lint / 无依赖 / 依赖 / e2e / load），
但**规范与实际落地之间没有任何东西把它们连起来** —— 规范是纸面的。

## 决策

### D1 —— 按 Skill §12.1 建五段 GitHub Actions 流水线

新增 `.github/workflows/ci.yml`，五段与 Skill §12.1 逐条对应：

| 段 | job 名 | 命令 | 外部依赖 | 触发 | 阻塞 PR |
|---|---|---|---|---|---|
| ① | `lint` | `ruff check .` + `mypy` | 无 | push / PR | 是 |
| ② | `unit` | `pytest -m unit` | 无 | push / PR | 是 |
| ③ | `integration` | `pytest -m integration` | **有**（compose） | push / PR | 是 |
| ④ | `e2e` | `pytest -m e2e` | 有 | main 分支 / 手动 | main 是，PR 否 |
| ⑤ | `load` | `pytest -m load` | 有 | 手动 | **否** |

三条硬规则直接落到配置里：

- **③ 段 compose 起不来必须明确失败** —— 用 `docker compose up -d --wait`
  与独立的健康确认步骤；**不得**用「跳过」掩盖。
- **⑤ 段永不阻塞 PR** —— 只在 `workflow_dispatch` 下运行。
- **④ 段在 PR 上不跑** —— `if` 条件显式限定 main 分支推送或手动触发。

### D2 —— ③ 段复用仓库自己的 `compose.test.yaml`，不另写 service 容器

GitHub Actions 的 `services:` 与本仓库的 `deploy/compose/compose.test.yaml`
是**两套**实例定义。选后者，理由：

| 维度 | 复用 compose.test.yaml | 另写 services |
|---|---|---|
| 镜像版本 | 与本地**同一份声明** | 需手工同步，易漂移 |
| 端口与口令 | 同一份声明 | 需手工同步，易漂移 |
| 「本地过、CI 挂」 | 不可能发生 | 可能发生 |
| 编排本身是否正确 | **CI 顺带验证了 compose 文件** | 验证不到 |

**这是本 ADR 最重要的一条** —— CI 不只是跑测试，它还**验证部署编排本身可用**。
compose 文件里的 `healthcheck`、端口映射、口令注入在 CI 里都会被真实执行一遍。

### D3 —— 新增文档一致性守护（`tests/unit/test_docs_consistency.py`）

把上表那四处漂移变成**会失败的用例**。四条规则：

| # | 规则 | 判定方式 |
|---|---|---|
| 1 | ADR 索引 ↔ ADR 文件一一对应 | 索引里的**列表条目形态**（`` - `NNNN` ``）与磁盘文件互校；区间写法（`` `0002` ~ `0014` ``）展开后比对 |
| 2 | 阶段文档 ↔ 阶段台账无孤儿 | 「阶段文档清单」表的**全部列**（tickets 在「配套票据」列）；「命名约定」表里的示例值**不算登记** |
| 3 | 配置项清单 ↔ `Settings` 模型字段名集合**双向**一致 | 只认**反引号包裹的完整变量名**（排除 `EA_MODEL_*` 这类通配写法）；另有独立用例核对清单声明的**数量** |
| 4 | 根 README 阶段表 ↔ 阶段台账状态一致 | 两表解析「子阶段 → 完成/未完成」，**共同子阶段**逐个比对；另加一条覆盖「台账有、根 README 无」的漏列情形 |

**为什么放在 `unit` 层**：全部是**静态**检查，不连任何外部服务，
必须在 PR 门禁里跑 —— 这正是 Skill §9.8 对架构静态检查的同款定位。

**守护自身的有效性必须被证明**：不能只写「守护存在」，
还要证明「守护真能抓到漂移」。因此每条规则都做了**变异测试**
（人为破坏文档 → 守护必须失败 → 还原 → 守护必须通过），
并在测试文件内保留 `test_守护对漏登记的ADR确实报错` 一条自证用例。

> **变异测试暴露并修正了三个守护缺陷**（这是本轮的实际收获）：
> ① 「子串出现过就算登记」过弱 → 改为结构化判定；
> ② 台账的「命名约定」表里**示例值**被误当成登记 → 限定到清单表；
> ③ 只扫表格第一列 → 漏掉「配套票据」列里的 7 份 tickets 文档。

### D4 —— 修复 `destructive_allowed` 夹具的返回值缺陷

`tests/integration/database/conftest.py` 的该夹具声明 `-> None` 且未返回
`check_destructive_allowed()` 的判定结果 —— 值恒为假，三个破坏性脚本守卫用例
**在本机实例上也永远被跳过**。

改为返回 `bool`。修复后三个用例**真正执行并通过**，
集成段从「1196 通过 + 3 跳过」变为「**1199 通过 + 0 跳过**」。

**为什么这是 CI 议题而不只是测试议题**：跳过的用例**不算失败**，
所以这个缺陷在任何「只看红绿」的机制下都不可见。
CI 的价值恰恰在于把「跑了什么」摊开 —— 跳过数的变化本身就是一个信号。

### D5 —— CI 环境的具体约定

| 项 | 约定 | 理由 |
|---|---|---|
| **psql 版本** | 显式从 PGDG 源装 **postgresql-client-16** + 版本断言 | `init_db.sql` 依赖 `\ir` 等 psql 元命令，非 psql 执行器会**静默跳过**；版本同源是 `deploy/compose/README.md` 的既定立场。**不依赖 runner 预装版本**（会随镜像漂移） |
| **测试库地址** | 显式设 `EA_TEST_ADMIN_DATABASE_URL` / `EA_TEST_REDIS_URL`，并置 `EA_TEST_REQUIRE_EXPLICIT_ADMIN_URL=1` | CI **禁止**依赖本机默认值（该开关就是为此准备的） |
| **保留现场** | ③ 段失败时上传 compose 日志为 artifact | Skill §11.2：失败现场是排查缺陷的唯一证据 |
| **并发** | 同分支新提交取消旧运行 | 避免排队浪费 |
| **依赖安装** | `uv sync --all-groups --frozen` | `--frozen` 保证 lock 与 `pyproject.toml` 一致，不在 CI 里悄悄改锁文件 |
| **覆盖率** | **不设阈值** | Skill §12.2：第一阶段无真实基线，拍数字即虚构。CI 用 `--no-cov` 跑门禁 |

### D6 —— ④ ⑤ 两段的「零用例」处理

当前 `tests/e2e/` 与 `tests/load/` 各只有一个 `__init__.py`（**零用例**）。
pytest 遇到零收集时退出码为 **5**，会让 job 判失败。

处理方式：**显式识别退出码 5 并输出 `::notice::` 说明**，
而不是静默跳过、也不是删掉这两段。

**为什么不删段**：这两段的位置是 Skill §12.1 规范的一部分，
用例就位后应当自动生效、无需改 workflow。
**为什么不静默跳过**：「没跑」与「跑过且通过」必须可区分
（`CLAUDE.md` §6.4：未实际执行的测试必须写明「未跑」，不得写成「通过」）。

> **修订（2026-12-05 · main 分支首次运行）**：D6 的**设计**成立，
> 但**初版实现**踩了两个真实坑 —— 一是 Actions 默认 shell 带 errexit
> （见 Further Notes「D6 的第二个真实缺陷」），二是中文变量名。
> 修正后的实现形态：
>
> ```yaml
> shell: bash              # ① 显式声明，不带 -e
> run: |
>   set -uo pipefail
>   rc=0                   # ② ASCII 变量名，不依赖 locale
>   uv run pytest -m e2e --no-cov -q || rc=$?   # ③ 失败被显式处理
>   if [ "$rc" -eq 5 ]; then
>     echo "::notice::..."
>     exit 0
>   fi
>   exit "$rc"
> ```
>
> **要点**：`cmd; rc=$?` 依赖「cmd 失败后脚本仍继续执行」，
> 而 errexit 恰好打破这个前提；`cmd || rc=$?` **无论是否 errexit 都成立**。

## 影响

- **仓库首次具备 CI 门禁**：lint / unit / integration 三段阻塞 PR。
- **文档漂移从「靠人回查」变为「CI 拦截」** —— 规则 3 直接对应本轮发现的
  「配置项清单 29 vs 39」，规则 4 对应「README 阶段表停在未开始」。
- **集成段的跳过数归零** —— 三个从未真正执行的断言开始生效。
- **CI 顺带验证部署编排** —— `compose.test.yaml` 的健康检查、端口、口令
  在每次 PR 上被真实执行一遍。
- **不新增任何运行时代码、配置项、表结构、生产依赖**。
  CI 依赖（`astral-sh/setup-uv`、`actions/upload-artifact`）是 GitHub Actions 侧动作，
  不进 `backend/pyproject.toml`。
- **一条方法论结论**：**CI 配置类改动不能只靠本地模拟**。
  本轮本地五段全部模拟跑通，③ 段仍在真实 runner 上首次失败 ——
  缺的是 **PATH 优先级**这一层（runner 的 alternatives 软链机制），
  本地（macOS Homebrew PG12）根本不存在这个机制。
  本地能验证「命令存在」「断言逻辑正确」，
  **验证不了** runner 的镜像内容、预装工具版本、软链与 alternatives 机制。
  因此：**CI 配置的首次真实运行结果，本身就是验证的一部分**，必须如实标注，
  不能拿「本地已验证」代替（`CLAUDE.md` §6.4）。

## 落地动作

1. 新增 `.github/workflows/ci.yml`（五段）。
2. 新增 `backend/tests/unit/test_docs_consistency.py`（四条规则 + 自证用例）。
3. 修复 `backend/tests/integration/database/conftest.py` 的 `destructive_allowed` 返回值。
4. `CLAUDE.md` §7 追加本阶段落地段落；`docs/development/README.md` 台账登记。
5. `docs/adr/README.md` 索引补录本 ADR。

## Further Notes

- **CI 首次真实运行**：本 ADR 落地后由 PR #77 触发，**③ 段首次运行失败** ——
  暴露了一个**本地模拟无法暴露**的问题（详见下方「首次真实运行的发现」）。
  修复后 PR 上两次运行全绿；**但合并到 main 后 ④ e2e 段失败** ——
  暴露了 D6 的第二个真实缺陷（详见「D6 的第二个真实缺陷」）。
  最终状态：① ② ③ 全绿，④⑤ 按设计处理。

- **D6 的第二个真实缺陷（GitHub Actions 默认 shell 带 errexit）**：
  | 项 | 内容 |
  |---|---|
  | 现象 | main 分支的 ④ e2e 段失败：`Process completed with exit code 5` |
  | 根因 | GitHub Actions 的**默认 shell 是 `bash -e {0}`**（**强制带 errexit**）。D6 的脚本靠 `状态=$?` 捕获 pytest 的退出码，但 errexit 会让 pytest 一返回非零就**立即终止脚本** —— `状态=$?` 根本没机会执行，notice 分支永远走不到 |
  | 为什么本地发现不了 | 本地 `bash` **默认不带 `-e`**（`set -euo pipefail` 里的 `-e` 被我写在了脚本内，但那行之后 pytest 失败仍会终止）。**只有 Actions 的默认 shell 行为不同** |
  | 实证 | 本地用 `bash -e` 与 `bash` 分别跑同一脚本：前者退出码 **5**（未走到 notice），后者 **0**（notice 生效）—— 诊断得到验证 |
  | 修法 | ① 显式声明 `shell: bash`（不带 `-e`）；② 改用 `rc=0` + `cmd || rc=$?` 形式，**不依赖 `$?` 的即时捕获**；③ 变量名用 ASCII —— 不依赖 runner shell 的 locale 对非 ASCII 标识符的处理 |

  > **D6 的设计本身没错，错在「捕获退出码」的实现方式**：
  > `cmd; rc=$?` 依赖「cmd 失败后脚本仍继续执行」这个前提，
  > 而 errexit 恰好打破这个前提。`cmd || rc=$?` 则**无论是否 errexit 都成立**
  > —— 失败被显式处理，不会触发 errexit 退出。
  > 教训：**凡是要处理非零退出码的脚本，都不能用「先执行、再取 `$?`」的写法**。

  > **修复已验证**：PR #78 合并到 main 后的 CI 运行中，
  > **④ e2e 段从 failure 转为 success** —— 走 notice 分支正常退出。
  > 这也是本 ADR 的 **D6 决策首次在真实 runner 上被验证**。
- **首次真实运行的发现（psql 版本断言失败）**：
  | 项 | 内容 |
  |---|---|
  | 现象 | ③ 段失败在「确认 psql 版本匹配」：`psql (PostgreSQL) 18.7`，断言要求 16 |
  | 根因 | **安装步骤其实成功了**（日志有 `Setting up postgresql-client-16 (16.16-1.pgdg26.04+1)`）。问题在 **PATH 优先级**：PGDG 装的客户端在 `/usr/lib/postgresql/16/bin`，而 `/usr/bin/psql` 是 postgresql-common 的 **alternatives 软链**，指向 runner 预装的**最高版本**（18.7）—— 装了 16 却命中 18 |
  | 为什么本地发现不了 | 本机是 macOS Homebrew 的 **PG12** psql（根本不在 alternatives 机制里）。**只有真实 runner 才暴露这一层** |
  | 修法 | 安装后把 `/usr/lib/postgresql/16/bin` 写入 `$GITHUB_PATH`（对后续步骤生效），让 16 优先于 alternatives 软链；版本断言步骤同时输出 `which psql` 便于排障 |
  | 断言是否放宽 | **不放宽** —— psql 18 能连 PG16 服务端（`deploy/compose/README.md` 已澄清「能跑通」不等于「应当依赖」），但本 ADR D5 的立场是**客户端与服务端同大版本** |
  | 教训 | **本地逐段模拟 ≠ 真实环境等价**。本 ADR D5 的「显式装 PG16 客户端」在本地验证时是充分的，缺的是 **PATH 优先级**这一层 —— 模拟环境的版本管理机制与 runner 不同 |

  > 这条本身就是一个值得记住的结论：**CI 配置类改动尤其不能只靠本地模拟**。
  > 本地能验证「命令存在」「断言逻辑正确」，但**验证不了 runner 的镜像内容、
  > 预装工具版本、软链与 alternatives 机制** —— 那些只有真实 runner 才知道。

- **本地逐段验证**（在真实 runner 之前做的模拟）：
  | 段 | 本地验证方式 | 结果 |
  |---|---|---|
  | ① | `ruff check .` + `mypy` | 全绿（203 源文件） |
  | ② | `pytest -m unit` | 1097 通过 / 4 跳过（ORM 既有豁免） |
  | ③ | `pytest -m integration` + CI 环境变量 | 1199 通过 / **0 跳过** |
  | ④⑤ | `pytest -m e2e` / `-m load` | 零收集（退出码 5）→ 已按 D6 处理 |
  | compose | `up --wait` / `pg_isready` / `redis-cli ping` | 全部通过 |
- **待确认**：`astral-sh/setup-uv@v5` 与 `actions/upload-artifact@v4` 的
  具体版本已在首次真实运行中确认可用；`ubuntu-latest` 镜像若将来不再预装
  Python 3.11，本流水线的 `PYTHON_VERSION` 需同步调整。
  **runner 预装的 PostgreSQL 客户端版本会漂移** —— 本流水线已改为
  显式安装 + 前置 PATH，不受其影响。
- **后续可做**（本轮**不做**）：
  - 覆盖率 artifact 存档与基线对比
    （Skill §12.2 要求先建立基线再防下降）；
  - `slow` 类别标记的独立段（当前无 `slow` 标记用例）；
  - **④ e2e 段需补 compose 启动** —— 当前该段**只跑 pytest，没有起测试实例**。
    现在能通过是因为 e2e 目录**零用例**（退出码 5 → notice）。
    **e2e 用例就位后必须先补**「起 compose + 健康确认 + 显式 `EA_TEST_*` 地址」
    三个步骤（与 ③ 段同构），否则用例会因缺 PG / Redis 而失败。
    **这是 ADR-0028 D6 留下的一处已知缺口**，不是遗漏 —— 用例就位时一并补上。
