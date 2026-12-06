# ADR-0032：Runtime 编排内核的状态与并发契约

- **状态**：Accepted
- **日期**：2026-12-05
- **来源**：[ADR-0029](0029-phase-2-slicing-and-key-choices.md) §D1（切片 A 范围）+
  2026-12-05 切片 A 规格讨论
- **关联**：[ADR-0019](0019-runtime-schema-design.md) §三（`session_lock` 部分唯一索引）、
  [ADR-0015](0015-database-cross-cutting-conventions.md) §三（`fencing_token` 全局序列）、
  [ADR-0023](0023-orm-mapping-and-repository.md) D3（Repository 不开事务）、
  [ADR-0027](0027-phase-numbering-mapping-and-phase1-acceptance-trim.md) D2（Phase 1.2 边界）、
  [ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与编号隔离）
- **裁决人**：项目负责人

## 问题

基线 §9.1 给出了 Task 的 8 个状态与 Run 的 7 个状态，但用的是「**建议**状态」措辞 ——
**没有给出任何迁移规则**。基线 §9.2 给出了「同一 Session 同一时刻只允许一个活动 Run」这条硬性约束，
并裁决「Session 执行锁由 PostgreSQL 持久化锁记录或可靠的协调机制管理」，
但同样**没有给出锁的行为语义**。

这不是文档没写完，而是**两个问题都必须在实现前裁决**，否则实现者只能各凭直觉：

### 一、状态迁移没有收口点

Phase 0.5C-01 落地的 `TaskRepository.update_status` 与 `RunRepository.update_status`
都是**行级条件更新** —— `WHERE status = from_status`，靠**受影响行数**判定成败。
这防的是**并发覆盖**，不防**非法迁移**：调用方把 `from_status` 填成 `SUCCEEDED`、
`to_status` 填成 `RUNNING`，SQL 照样执行成功，状态表里就多出一个「成功过又在跑」的 Task。

规范层面早有要求 —— 「状态迁移必须集中收口（统一状态转换服务），所有变更经它执行；
不得在各处散落 `UPDATE ... SET status`；每次迁移需校验合法前驱状态；
非法迁移应抛明确异常而非静默生效」—— 但**代码里不存在这个收口点**，
`runtime/` 下连一张迁移表都没有。

### 二、Session 互斥只有「约束」，没有「语义」

`runtime.session_lock` 的 DDL 已建，含部分唯一索引
`UNIQUE (session_id) WHERE released_at IS NULL`（ADR-0019 §三裁决），
裁决理由写得很清楚：「把『一个 Session 一个活动 Run』从应用层检查变成数据库约束」。
但**约束不等于行为**。至少四个问题悬空：

| 问题 | 悬空的原因 |
|---|---|
| 抢不到锁怎么办 | 抛异常还是返回布尔？抛什么异常？ |
| **过期锁能不能抢** | 若不能，Worker 崩溃后该 Session 永久卡死 —— 而维护 Worker 要到 Phase 2 切片 D 才存在 |
| 抢占时怎么防旧 Worker | 旧持有者可能只是心跳超时、进程还活着 |
| 释放时怎么防误伤 | 旧持有者可能把新持有者的锁释放掉 |

基线 §9.2 只说「不能只依赖 Redis Lock 实现最终并发安全」，没说过期锁的处置。

### 三、为什么必须现在裁决

这两件事都不是「这个阶段做了什么」，而是「**以后所有阶段都得遵守**」：

- 状态机一旦**散落**（切片 B 的 Worker 直接写 `status`、切片 D 的恢复扫描直接改 `status`），
  再收拢的成本远高于现在一次裁决；
- 锁的语义一旦**实现得不一样**（切片 B 的 Worker 一套、切片 D 的恢复扫描另一套），
  恢复流程与正常流程的互斥判断就会分叉 —— 而恢复流程恰恰是最需要互斥正确的地方。

ADR-0029 §D1 把「状态机边界」明确列为**切片 A 规格待裁决项**；本 ADR 承担该裁决。

## 决策

### D1 —— 状态变更集中收口到各域状态机

Task 与 Run 的状态变更**必须**经该域的状态机模块校验合法前驱，不允许散落的
`UPDATE ... SET status`。

- 状态机是**纯逻辑**（无数据库访问），落 `runtime/<域>/status_machine.py`；
- 状态机只做**判定**，实际写入仍由既有 Repository 的条件更新完成 ——
  **真正保证正确性的是条件更新，不是先读**（判定与写入之间若发生并发，
  条件更新会因 `from_status` 不匹配而失败，不会写入非法状态）；
- 非法迁移**抛明确异常**（`InvalidStateTransitionError`），**不静默生效**、
  不返回布尔值。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| 保持现状（只比对 `from_status`） | 合法前驱无人校验，非法迁移静默生效；`SUCCEEDED → RUNNING` 这类状态会真实出现在表里 |
| 用 SQL CHECK 约束表达迁移 | CHECK 管的是**取值域**，管不了「从哪个状态到哪个状态」；且 CHECK 无法表达「多对多允许集合」 |
| 迁移表只写在文档里、代码不校验 | 文档不是**可执行**的契约 —— 与 ADR-0029 §D2 否决「契约只写在文档里」同一理由 |
| 集中到单一 `runtime/status_machine.py` | Task 与 Run 的状态集合不同、迁移规则不同，强行合并会得到一张带条件的巨型表；按域拆更贴合 `runtime/` 现有的按域分包结构 |

### D2 —— 迁移表：Task 与 Run 的合法前驱

状态机持有**该域的合法迁移表**（`from → 允许的 to` 集合）。本 ADR 裁决**表的内容**，
因为它是「对所有未来阶段都成立」的契约：

**Task**

| from | 允许的 to |
|---|---|
| `QUEUED` | `RUNNING` / `CANCEL_REQUESTED` / `FAILED` |
| `RUNNING` | `WAITING_APPROVAL` / `SUCCEEDED` / `FAILED` / `CANCEL_REQUESTED` / `RETRYING` |
| `WAITING_APPROVAL` | `RUNNING` / `SUCCEEDED` / `FAILED` / `CANCEL_REQUESTED` |
| `RETRYING` | `QUEUED` / `FAILED` / `CANCEL_REQUESTED` |
| `CANCEL_REQUESTED` | `CANCELLED` / `SUCCEEDED` / `FAILED` |
| `SUCCEEDED` / `FAILED` / `CANCELLED` | **终态，无出边** |

**Run**

| from | 允许的 to |
|---|---|
| `PENDING` | `RUNNING` / `FAILED` / `CANCELLED` / `LOST` |
| `RUNNING` | `WAITING_APPROVAL` / `SUCCEEDED` / `FAILED` / `CANCELLED` / `LOST` |
| `WAITING_APPROVAL` | `RUNNING` / `SUCCEEDED` / `FAILED` / `CANCELLED` / `LOST` |
| `SUCCEEDED` / `FAILED` / `CANCELLED` / `LOST` | **终态，无出边** |

三条要点：

1. **终态不可回** —— Task 进 `SUCCEEDED` / `FAILED` / `CANCELLED`、Run 进四个终态后**永不可回**。
   即使随后发现执行出错，也只能另建 Task / 新建 Run（基线 §9.6 恢复策略第 6 步），
   不走状态回退。
2. **`PENDING → LOST` 不可省** —— Worker 领到 Task、创建了 Run，但还没推进到 `RUNNING` 就失联，
   这个窗口必须有出路；否则 Run 永远卡在 `PENDING`，恢复扫描（切片 D）无法区分
   「需要恢复」与「还在跑」。
3. **`RETRYING → QUEUED` 允许往返** —— `QUEUED` 是入口状态，不是终态。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| 迁移表留到各阶段自己定 | 「各阶段自己定」的结果必然是各阶段不一致 —— 恢复扫描与正常执行的判断分叉 |
| 允许终态 → 任意状态的「纠错迁移」 | 终态回退会让「这个 Task 到底成功没有」不可判定；纠错走**新建**而非回退 |
| `LOST` 允许回到 `RUNNING`（原地恢复） | 基线 §9.1 明确「Task 重试时 Task ID 不变，创建**新的 Run**，`attempt` 递增」；原地恢复会让 `attempt` 语义失效 |

### D3 —— Session 互斥以数据库约束兜底，获取不做先查后写

获取 Session 锁**必须**依赖 `runtime.session_lock` 的部分唯一索引
`UNIQUE (session_id) WHERE released_at IS NULL`：插入冲突即判定「锁已被持有」，
**不做「先查后写」**。

「先查后写」有检查与写入之间的竞态窗口 —— 两个并发请求可能都查到「无锁」，
然后都插入，其一撞约束失败。那种写法只是把竞态从应用层搬到唯一约束，
且失败从「明确」变成「偶发」。

这与 ADR-0019 §三的裁决一致（数据库约束直接实现，不依赖应用层检查），
也与基线 §9.2「不能只依赖 Redis Lock 实现最终并发安全」一致。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| 先查后写 | 竞态窗口（见上） |
| PostgreSQL advisory lock | 不落表、**进程重启即失效**、无法审计「谁持锁」；且与已建的 `session_lock` 表重复 |
| Redis 锁 | 基线 §9.2 明确不可单独依赖；且 Redis 不纳入 readiness（CLAUDE.md §4 红线 5） |
| 应用层「检查活动 Run 表」 | 等于把已由数据库约束表达的事情在应用层重做一遍，且引入竞态 |

### D4 —— 过期锁可抢占，抢占必须更换 `fencing_token`

`expires_at < now()` 且 `released_at IS NULL` 的锁**允许被抢占**：
以条件更新 `WHERE session_id = ? AND released_at IS NULL AND expires_at < now()`
改写持有者并延长 `expires_at`。抢占方必须从 `runtime.fencing_token_seq`
取**新的 `fencing_token`** 写入（与 ADR-0015 §三的全局序列一致）。

**为什么允许抢占** —— 若过期锁不可抢占，Worker 崩溃后该 Session 会被**永久卡死**：
维护 Worker（切片 D）在此之前不存在，没有任何人清理过期锁。

**为什么必须换 token** —— 抢占的前提是「原持有者可能还活着」（心跳过期 ≠ 进程已死）。
新持有者的 token 使旧持有者失效，旧持有者后续对锁的条件写入被拒绝。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| 过期锁不可抢占，等维护任务清理 | 切片 A ~ C 期间无维护任务 → 崩溃即永久卡死 |
| 抢占但沿用原 `fencing_token` | 旧持有者与新持有者持同一 token，fencing 形同失效 |
| 抢占时新增一行锁记录而非改写 | 唯一索引是 `WHERE released_at IS NULL`，改写旧行并置 `released_at` 才是同一语义；新增行会让「活动锁」的判定出现两条历史 |

### D5 —— 锁由 Session Manager 持有；释放幂等且校验持有者

- 锁的**持有者**是 `SessionManager`（Runtime 层的会话资源编排单元），
  `RunManager` 是锁的**使用者**（「建 Run 前必须先拿到锁」）而非所有者。
- **释放是幂等的**：重复释放不报错（条件更新受影响行数为 0 即视为已释放）。
- **释放必须校验持有者**：释放条件包含持有者匹配，防止**旧持有者**在锁已被抢占后
  把新持有者的锁释放掉。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| 锁归 `RunManager` | 锁的唯一键维度是 `session_id`，语义是「这段对话现在有人在用」；锁的生命周期比 Run 长（Run 结束锁未必释放） |
| 独立的 `LockManager` | 只有一个锁种类，独立的 Manager 是为「将来也许有多种锁」预留 —— 违反「不预留扩展能力」 |
| 释放不校验持有者 | 旧持有者能误伤新持有者的锁 |

### D6 —— 本 ADR **不**裁决的事项

- **Task 级业务幂等键**（同一用户重复提交）—— 基线 §13.7 的正式约束清单里没有这一条，
  扩容基线需独立裁决，且要动 DDL；
- **`outbox_event` 的业务幂等约束与事件类型枚举** —— ADR-0029 §D4 已划归切片 B；
- **消息契约模型** —— ADR-0029 §D2 已定用 pydantic 定义，具体类型清单在切片 B；
- **Manager / 状态机 / Repository 的文件布局** —— 可逆的实现细节，不满足 ADR-0031 D1
  「难以逆转」的条件；落在切片 A 规格的实施决策清单里；
- **锁的续约策略与超时时长** —— 取决于 Worker 心跳节奏，属切片 B；
- **恢复流程与锁的时序耦合** —— 属切片 D。

## 影响

- **Runtime 层有了一个状态收口点** —— 状态变更不再散落；非法迁移从「静默生效」变为
  「明确失败」。
- **Session 互斥有完整语义** —— 获取、抢占、释放三个动作的边界与失败模式都已确定，
  切片 B 的 Worker 与切片 D 的恢复扫描可以共用同一套判定。
- **两条数据库约束成为最终防线** —— `(task_id, attempt)` 唯一（Run 幂等）与
  `session_lock` 部分唯一索引（Session 互斥），二者都是**已落地**的 DDL，
  符合基线 §13.7「关键数据库约束」的正式性要求。
- **新增两条文档一致性守护的候选规则** —— 「状态变更必须经状态机」与
  「锁的获取不得先查后写」是**可静态判定**的（前者可判定仓储的 `update_status`
  是否只被 Manager 调用，后者可判定锁获取路径里没有「先查」）。
  本 ADR **不**新增守护规则 —— 守护规则的增列由 ADR-0028 的机制统一处理，
  待切片 B 出现真实调用方后（有东西可判）再落地。
- **无运行时代码、配置项、表结构、依赖变更** —— 纯文档裁决；落地由
  切片 A 规格与票据承担。

## 落地动作

1. `docs/adr/0032-runtime-orchestration-state-and-concurrency-contract.md` —— 本文件。
2. `docs/development/phase-2.0a-runtime-orchestration.md` —— 切片 A 规格，
   实施决策清单 D1 ~ D19 承担实现契约。
3. `docs/development/phase-2.0a-runtime-orchestration-tickets.md` —— 切片 A 票据。
4. `docs/adr/README.md` —— 索引补录 `0032`。
