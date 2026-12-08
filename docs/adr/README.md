# ADR 目录说明

本目录存放**架构决策记录**（Architecture Decision Record）。

## 权威来源与裁决顺序

冲突时按此顺序裁决：

1. `Enterprise Agent V2.0 架构与实现设计文档.md`（仓库根目录）—— 正式架构基线
2. `CLAUDE.md`（仓库根目录）—— 工程规范与已确认决策的补充细化
3. `docs/architecture/agent-harness-runtime-boundary.md` —— Harness / Runtime 边界补充
4. `docs/adr/` —— 架构决策记录

## 编号约定

- 文件名格式：`NNNN-<短横线分隔的英文标题>.md`
- 编号从 `0001` 起顺序递增，**已发出的编号不回收、不复用**
- 每份 ADR 的正文首部包含状态行，状态取值：`Proposed` / `Accepted` / `Rejected` / `Superseded`

### 多议题提案包

一份 ADR 文件可以承载多个相关议题的**提案**，但**提案包不占用决策型 ADR 编号**。

当前仓库中：

- `0001-baseline-claude-conflicts.md` —— 多议题提案包，记录正式架构基线与 `CLAUDE.md` 的差异。它**不是一次单一决策**。已于 2026-12-02 逐条裁决，13 个条目全部采纳建议方案；条目状态逐条更新为 `Accepted` 并指向对应的决策型 ADR。提案包本身作为**归档索引**保留。
- `0002` ~ `0014` —— 决策型 ADR，对应 `0001` 的 13 个条目。
- `0015` —— 决策型 ADR，数据库横切规范与核心 ID 策略（源自 Phase 0.2B-01 只读审查）。
- `0016` —— 决策型 ADR，`iam` Schema 表设计与部门主数据归属。
- `0017` —— 决策型 ADR，`app` Schema 表设计与配置版本化模型。
- `0018` —— 决策型 ADR，`approval` 与 `knowledge` Schema 表设计。
- `0019` —— 决策型 ADR，`runtime` Schema 表设计与逐表裁决项。
- `0020` —— 决策型 ADR，FastAPI 应用骨架的接入契约与配置分层（源自 Phase 0.4A 只读现状分析）。
- `0021` —— 决策型 ADR，FastAPI 应用骨架实施期的补充裁决（探针路径收敛、错误信封 `details` 扩展、传递依赖处置、路由断言方式、应用入口双形态）。
- `0022` —— 决策型 ADR，数据库访问基础层（PG 版本与 psycopg 3 驱动、连接池生命周期、显式事务边界、连接串与口令形态、ORM 模型集推迟到按需映射）。
- `0023` —— 决策型 ADR，ORM 映射基线、业务层 Repository 与数据库测试守卫（分层落位、约束显式命名、Repository 事务与错误契约、架构守卫适用范围、测试夹具隔离机制、ORM ↔ DDL 一致性判定口径）。
- `0024` —— 决策型 ADR，Redis 客户端与基础访问能力（客户端选型、配置形态、连接串拆解与惰性连接、资源生命周期与取用入口、健康检查归属、测试实例隔离）。
- `0025` —— 决策型 ADR，健康检查三层模型与依赖分级（liveness / readiness / 依赖探测三层边界、进程阶段状态机、就绪判定公式、依赖分级的显式声明、探测契约与缓存 / 并发合并口径、对 ADR-0024 D7 与 Phase 0.6-01 §5.4 的显式修订）。
- `0026` —— 决策型 ADR，Agent 核心执行运行时（Phase 1.0）落位与阶段性裁剪（阶段落位在 Harness 层且 `runtime/` 零改动、上下文对象的阶段性裁剪、依赖引入与 SDK 归属登记口径、「API 进程内同步执行」的临时形态与迁移承诺、四处已确认裁决）。
- `0027` —— 决策型 ADR，阶段编号映射与 Phase 1 验收裁剪（基线 Phase ↔ 实施子阶段映射口径与进度台账归属、基线 Phase 1 拆为四个子阶段且「SSE 流式接收」与「生成中断」后置 Phase 2、ADR 追溯链补齐、本轮不引入运行时代码）。
- `0028` —— 决策型 ADR，CI 门禁流水线与文档一致性守护（五段流水线按测试 Skill §12.1 落地、③ 段复用仓库 compose.test.yaml、文档一致性四条守护规则、`destructive_allowed` 夹具返回值缺陷修复、CI 环境约定）。
- `0029` —— 决策型 ADR，Phase 2 切片规划与三项关键技术选型（Phase 2 切为四个可独立验收的切片、Outbox 消息契约用 pydantic 模型定义、Checkpointer 接受上游自带连接池）。
- `0030` —— 决策型 ADR，`CLAUDE.md` §7 的职责边界（§7 只承载常青结构与现状快照、不承载阶段实施记录、被裁剪内容的三个去向、新增两条文档一致性守护）。
- `0031` —— 决策型 ADR，ADR 粒度阶梯与存量回溯重构（一份 ADR = 一个决策主题、三类内容的归属阶梯、条款编号按文档隔离、30 份存量 ADR 的逐份处置、新增两条文档一致性守护）。
- `0032` —— 决策型 ADR，Runtime 编排内核的状态与并发契约（状态变更集中收口到各域状态机、Task/Run 合法迁移表、Session 互斥以数据库约束兜底且获取不做先查后写、过期锁可抢占并更换 `fencing_token`、锁由 Session Manager 持有且释放幂等并校验持有者）。
- `0033` —— 决策型 ADR，Runtime Ports 通道的会话来源与失败契约（Ports 实现自己取会话：读写两个会话作用域由组合层用 `transaction()` / `read_session()` 构造注入、事务边界由注入方决定、读路径结构上没有提交能力；跨层传播的失败契约随通道走，异常定义在 `runtime/ports/` 且分支字段枚举化；**2026-12-06 D3 修订**：登记改为幂等——重复登记撞唯一约束时读回既有行返回，幂等键就是既有唯一约束、不新增列，SAVEPOINT 内插入是正确性前提；其它完整性故障仍原样抛出）。
- `0034` —— 决策型 ADR（**Accepted**，随 Phase 2.0b 切片 B 落地），Runtime 消息契约、队列拓扑与 RabbitMQ 接入（消息契约用 pydantic 模型：事件类型枚举 + 版本字段 + `extra="forbid"`；拓扑为 topic 交换机 `ea.events` + 队列 `ea.agent.tasks` + 死信队列，消息持久化并开启 publisher confirm；`aio-pika` 引入的三个前置条件与 SDK 归属；`EA_RABBITMQ_*` 配置项清单与启动期护栏；`outbox_event` 的业务幂等约束与事件类型枚举走版本化 SQL 脚本）。
- `0035` —— 决策型 ADR（**Accepted**），Task 级业务幂等键（幂等键作用域为 `(tenant_id, idempotency_key)` 且列可空；命中返回既有 Task，跨会话复用报冲突；实现为「先查 → 撞唯一约束 → SAVEPOINT 回滚 → 再查」两级保护；唯一约束由数据库保证；变更走 `V0002` 版本化 SQL，切片 B 的 Schema 变更顺延为 `V0003`）。
- `0036` —— 决策型 ADR（**Accepted**），Checkpoint 引用与 Run 解耦（引用行去掉 `run_id`，Run 关系移到新表 `runtime.execution_checkpoint_run_ref`；跨 Run 复用同一个 checkpoint id 由「冲突」改为「允许」（补关联行），跨 Task 复用仍是冲突；Ports 视图字段集不变；变更走 `V0002` 版本化 SQL 并回填既有引用行）。
- `0038` —— 决策型 ADR（**Accepted**），Task 幂等键的来源与载体（来源是**客户端**、服务端**不做任何内容派生**；载体是 `Idempotency-Key` **请求头**；格式是 UUID，非法值 → 400、缺失 → 不去重；作用域仍是 `(tenant_id, idempotency_key)`；落点是**未来的 Task 创建端点**，`POST /agent/execute` 不接）
- `0037` —— 决策型 ADR（**Accepted**），本地登录认证与令牌契约（Phase 1.1）：登录入参为 `tenant_code` + `username` + `password`；口令哈希用标准库 PBKDF2-HMAC-SHA256 且哈希串自带算法标识；令牌为标准库实现的 HS256 JWT、载荷只放身份标识不放角色权限、校验清单九条；`EA_AUTH_*` 五项配置项与 `production` 启动期护栏；身份注入为「Bearer 令牌优先、无令牌回退开发态身份」；每次解析令牌都回查数据库；不新增任何第三方依赖）。
- `0039` —— 决策型 ADR（**Accepted**），Phase 1.2 的 Session 持久化与消息落库：`thread_id` 与 `session_id` 取两个**不同**的 UUID 值且由应用层各自生成；Phase 1.2 扩展到 `runtime.agent_message` 落库与「发消息 = 落 user 消息 → 执行 Agent → 落 assistant 消息」的同步链路（**修订 ADR-0027 D2**）；消息的 `task_id` / `run_id` 本阶段恒为 `NULL`，ADR-0019 R3「助手消息必须有 `task_id`」**推迟到 Phase 2 切片 B** 生效；`ExecutionContext` 三个恒 `None` ID 本阶段不变；user 消息先落库（失败也留痕），模型调用在事务之外）。
- `0040` —— 决策型 ADR（**Accepted**），Phase 1.3 最小聊天前端的技术选型与状态边界：路由用 `vue-router@4.6.5`（两条路由 + 认证守卫）；HTTP 用浏览器原生 `fetch`、**不引 `axios`**；Markdown 用 `markdown-it@15.0.3` 且 **`html: false`**（`v-html` 注入前的 XSS 底线）；**不引 `pinia`**（模块级 `ref` 组合式函数）；令牌存 **`sessionStorage`**（非 `localStorage`）并按 `savedAt + expiresIn` 判过期；会话标题**前端懒派生**（首条 user 消息，后端 `title` 留 `NULL`）；消息列表**回源重拉**、不做本地乐观拼接；前端引入 `vitest@5.1.2` + `jsdom@31.0.1`、只测纯逻辑。
- `0041` —— 决策型 ADR（**Accepted**），Task 创建端点的归属与配置快照来源：Phase 2 切片序列由四个增为五个，新增「**E 接入层与配置发布**」并置于 C 之前（依赖序 A → B → E → C → D）；Task 创建端点由「切片 B」改判为「切片 E」，**ADR-0038 D6 ~ D7 的契约本身不变**；默认配置快照由**运维/种子路径**发布（`scripts/seed_data.py` 与租户同批创建 `agent_config` → `config_revision` → `config_snapshot` 三级链），**生产代码不写配置表**；**ADR-0019 §2.2 R3 的适用范围收窄为「只约束经 Task 执行的助手消息」**、生效时点定为切片 E；文档一致性守护的「根 README 缺项」盲区**已复现坐实**但单独立票、本 ADR 不改规则；台账「Phase 2 关键技术事实（已核实）」段**加过期抬头、不逐条订正**）。
- `0042` —— 决策型 ADR（**Accepted**），Phase 2 切片 C（流式与可观测）的架构决策：流式取**事件级而非 token 级**（`ChatModel` / `GraphRunner` 两个协议与 State 六字段均不破例，`MESSAGE_DELTA` 保留在枚举但无产生者）；前端**改走异步 Task 端点**；**Worker 引入 `RedisResource`** 做 Pub/Sub（**推翻切片 B 的 D9** —— 它本就是为切片 C 预留的临时排除），**按 Task 一个 channel**，Redis 对 Worker 仍是**可选依赖**（缺失则失去实时性、不失正确性）；SSE 取**任务级订阅**、`id:` 承载 `seq`、`Last-Event-ID` 从 PG 补发，SSE Gateway 挂在**现有 API 进程**（不新增进程角色）；事件由**图节点经 `EventPort`** 产生、`EventPort` 实现落 Runtime 层、**每条独立事务**且**先提交 PG 后发通知**、`seq` 沿用读-改-写加唯一约束兜底；生成中断 = **取消整个 Task**，**PG 状态为准 + Redis 通知加速**双路传播；Checkpointer 用 `AsyncPostgresSaver` 且**只写不 Resume**，`checkpoint_id` 经 `aget_tuple` **读回**（即「与 Checkpointer 实际状态对照」），**切片 B §10.3 的复核收口为「Ports 不需扩宽」的终局结论**；守卫测试**精确放宽**而非删除，并新增「本仓库 DDL 不得出现 Checkpointer 内部表名」的断言；前端 SSE 客户端用 `fetch` + `ReadableStream` **手写解析**、**零新依赖**。
- `0043` —— 决策型 ADR（**Accepted**），Worker 租约的抢占作用域与 Worker 行登记幂等（切片 B 的两处并发缺陷的根因修复）：**抢占只作用于同一 Task 的不同 attempt** ——同一 Run 上的多条租约是**竞争**关系，由 **Run 状态机的条件更新**（`PENDING → RUNNING`）仲裁，**不得作废**（原实现无条件作废同 Task/Run 上的他人租约，导致重复投递时**败者毁掉胜者的租约**，双方都不写终态、Task 永久卡在 `RUNNING`）；跨 attempt 的接管语义**不变**（前任 attempt 的租约仍被作废）；**Worker 行登记必须幂等**（先查 → SAVEPOINT 内插入 → 撞 `worker_instance_id_key` 读回既有行，与 `RunManager.ensure_run` / `TaskManager.create_task` 同构）——原实现无 SAVEPOINT，并发登记时裸 `IntegrityError` 逃出 → 消息被 reject 进死信 → **Task 丢失**；**不改 Schema**（不新增列、不改约束），`LeaseGrant` 增 `run_id` 字段。
- `0044` —— 决策型 ADR（**Accepted**），故障恢复契约（Phase 2 切片 D）：**不做 Resume**（基线验收「Worker 重启后可以恢复任务」≠「从 checkpoint 续跑」，后者归 Phase 3）；**判定与执行分两个进程**（Scheduler 只判定、只登记事件、**不改状态**；Maintenance Worker 执行动作）—— 状态写入收口到执行侧一处，且判定是只读的因而可多实例部署；**判据是「当前没有有效执行权」**（存在 `released_at IS NULL AND expires_at > now()` 的租约）而**不是「租约过期」** —— 后者会**漏掉优雅停机整整一类**（正常释放的租约 `expires_at` 仍在未来），宽限期取**租约时长**与失联判定同口径；恢复动作三件事（标 `LOST` / `RUNNING→RETRYING→QUEUED` 两跳 / 登记新 attempt 派发事件）**同事务** —— 分开会造出「状态推进了但事件没登记」的永久卡死；**恢复请求与派发事件是两个不同的事件**（前者新增 `TASK_RECOVERY_REQUESTED`，后者**复用 `TASK_CREATED`** ⇒ **Agent Worker 主流程零改动**）；恢复上限默认 3 次、以**最大 `agent_run.attempt`** 计数（不加列）、超限落 `FAILED`；Checkpoint 引用修复**只增不减**且**由组合层发起**（守卫规则十二：`runtime/` 不得 import `langgraph`）；assistant 消息缺口**只检测告警**（原答案不在任何持久化位置，**不可事后补齐**）；**投递器可多实例**（就地修订切片 B D15）—— 否则 Agent Worker 全挂时恢复能力自己停摆；新增 `SCHEDULER`（Database only）/ `MAINTENANCE`（DB + MQ）两个进程角色；**`session_lock` 仍不接进 Worker 主流程**（本期只在恢复路径单点检查）。
- `0045` —— 决策型 ADR（**Accepted**），Outbox 投递可靠性（退避重试与失败终态的语义收窄）：**投递失败不再永久丢失** —— 原实现 `mark_failed` 置 `FAILED`（终态）而 `claim_pending` 只捞 `PENDING`，一次 MQ 抖动即让 Task 永久卡在 `QUEUED`；`OutboxStatus` **扩一个 `RETRYING`**（**追加到末尾** —— ORM 枚举与 DDL CHECK 逐字含顺序一致），**`FAILED` 语义收窄**为「投递失败**且已达上限、放弃**」；新增 `next_attempt_at` 列（可空）作为退避调度依据；退避为**指数退避 + 封顶**（`base × 2^(已失败次数-1)`），三个值均为**配置项**；领取条件扩为「`PENDING` 或**已到期**的 `RETRYING`」，**互斥机制不变**（`FOR UPDATE SKIP LOCKED`，多投递器实例天然互斥）；**上限判定在投递器不在仓储**（仓储是数据访问、不知配置），**不留「无条件置 `FAILED`」的后门**；`publish_attempt` 语义扩展为「**累计投递次数**」（含成功那次）；**取代**切片 B 留给切片 D 的「`FAILED` 事件重投」（不是并存）。

## ADR 粒度阶梯（ADR-0031 D1 ~ D3）

一份 ADR **只承载一个决策主题**。三类内容各有其家：

| 内容形态 | 归属 |
|---|---|
| 架构决策、契约、选型**及理由** | **ADR**（本目录） |
| 结论清单（逐表裁决项、取值集合、字段级口径） | **专题文档**（如 [`docs/database/database-design.md`](../database/database-design.md) 的裁决项汇总） |
| 实施期记录（落地顺序、装配写法、实测行为、偏差回填、阶段范围裁剪） | **[`docs/development/`](../development/README.md)**（阶段规格 / 验收审计） |

配套三条硬规则（由 `backend/tests/unit/test_docs_consistency.py` 的规则七 / 规则八守住）：

1. **条款编号按文档隔离** —— `D<n>` 只在定义它的那份文档内有效；
2. **ADR 内条款编号必须连续** —— `D1 ~ Dn` 不得有缺号（缺号是「复制了别处决策」的指纹）；
3. **跨文档引用必须带限定符** —— 写成 `ADR-0023 D12` 或「规格 D9」；
   裸写 `D<n>` 只允许指向本 ADR 内已定义的条款。

**判据**（与 `CLAUDE.md` §7 职责边界同一把尺子）：一段内容是否留在 ADR，
只取决于它是「对所有未来阶段都成立的取舍」，还是「某个特定阶段的实施记录」。


决策型 ADR 与提案包的条目一一对应时，在决策型 ADR 的「来源」字段引用 `0001` 的条目编号。

## 一份合格 ADR 的必备字段

每个条目至少包含：

- **问题描述** —— 冲突或分歧是什么
- **正式基线位置** —— 行号与章节
- **CLAUDE.md 位置** —— 行号与章节（不适用时标注）
- **当前状态** —— `Proposed` / `Accepted` / `Rejected` / `Superseded`
- **建议方案** —— 建议采纳什么，**在获批前一律表述为"建议采纳 X，待确认"**，不得写成既定决策
- **是否需要用户确认** —— 是 / 否

## 与基线的关系

ADR **不修改**正式架构基线。涉及基线的建议只有在负责人批准后，才由另一次显式的基线修订执行。架构基线文档始终位于仓库根目录，**不移动、不删除、不重命名**。

参见 `CLAUDE.md` §5.8（文档管理原则）。
