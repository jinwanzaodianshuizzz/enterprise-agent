# ADR-0033：Runtime Ports 通道的会话来源与失败契约

- **状态**：Accepted
- **日期**：2026-12-06
- **来源**：[ADR-0029](0029-phase-2-slicing-and-key-choices.md) §D1（切片 A 范围）+
  2026-12-05 切片 A 规格讨论 + 2026-12-06 code-review 复审
- **关联**：[ADR-0019](0019-runtime-schema-design.md) §三（`session_lock` 部分唯一索引）、
  [ADR-0022](0022-database-access-foundation.md) D4（读写分离的事务入口）、
  [ADR-0023](0023-orm-mapping-and-repository.md) D3（Repository 不开事务）、
  [ADR-0027](0027-phase-numbering-mapping-and-phase1-acceptance-trim.md) D2（Phase 1.2 边界）、
  [ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与编号隔离）、
  [ADR-0032](0032-runtime-orchestration-state-and-concurrency-contract.md) D1 ~ D6（状态与并发契约）
- **裁决人**：项目负责人

## 问题

Runtime Ports 是 **Harness ↔ Runtime 的唯一依赖通道**（边界文档 §3）。切片 A 落地
`CheckpointRefPort` 时，遇到两个**所有 Ports 实现都会遇到**的问题 —— 它们不是
某个实现体的细节，而是**通道本身的契约**：

### 一、Ports 实现怎么拿到数据库会话

`CheckpointRefPort` 的签名里**没有数据库会话**，而它的实现体（Harness 调用方）
必须访问 PostgreSQL。三个 Manager 之所以能「接收外部传入的 `AsyncSession`」，
是因为它们**只被 Worker（Runtime 侧）调用**；Ports 的实现体是**被 Harness 调用**的，
而 Harness 手里没有会话（会话属 Worker 进程；边界文档 §5.1 明确跨层上下文
**不传递数据库 Session**）。

于是「会话从哪来」必须被裁决 —— 它有几种看起来都合理的答案，而选不同的答案，
未来**每一个** Ports 实现（切片 C 的 Event Manager 是下一个）都得重新踩一遍。

### 二、跨层传播的领域异常放在哪

Ports 的实现体抛出的领域异常会**穿过 Ports 边界**向上传播。Harness 若要按
`reason` 分支（比如「线程不匹配」与「同一幂等键指向另一个执行尝试」要区别
对待），就必须
**import 得到那个异常类型**。而 `runtime/errors.py` 是 Runtime **实现模块** ——
Harness import 它即违反边界文档 §3.3「Harness 不得 import Runtime 实现模块」。

`runtime/errors.py` 自己的落位判据写着「状态迁移异常与锁异常**只有 Runtime 产生，
不跨层**」—— 一旦某个异常**开始跨层**，它就不该继续待在那里。

### 三、为什么必须现在裁决

这三件事都**不是「这个阶段做了什么」**，而是「**以后所有 Ports 实现都得遵守**」：

- 会话来源一旦实现得不一样（Checkpoint Coordinator 一种、Event Manager 另一种），
  事务边界与连接获取就会分叉，而「读路径不得具备提交能力」这类纪律一旦分叉，
  就再没人能保证；
- 异常落位一旦分叉（一个在 ports、一个在 errors），Harness 侧就会出现
  「为了分支判断而 import 实现模块」的破例，破例一旦被抄，就再也收不回来；
- 唯一约束冲突的处理一旦**裸穿**出通道，Harness 侧拿到的是基础设施层异常类型 ——
  错误契约在第一处就漏了，后面每一层都会照着这个错例往下写。

## 决策

### D1 —— Ports 实现**自己取会话**：会话作用域由构造注入，事务边界由组合层决定

Ports 协议的签名**不携带**数据库会话；Ports 实现的构造参数里注入**会话作用域**
（`SessionScope`）—— 一个「进入即产出会话、退出即交还」的异步上下文管理器工厂。

- **读写两个作用域**，分别由组合层用基础设施层的 `transaction()` /
  `read_session()` 构造 —— **读路径在结构上就没有提交能力**
  （ADR-0022 D4）。**不允许**读作用域回退到写作用域；
- 实现体**零** `begin` / `commit` / `rollback` 调用 —— 事务边界由**注入方**决定，
  与三个 Manager「不开事务」的纪律同源；
- 会话作用域的类型落在 Runtime 层的**中立位置**（`runtime/scopes.py`）——
  它是所有 Ports 实现的通用注入形状，定义在某个实现模块里会让后到的实现
  **跨子模块 import** 前一个子包；
- 组合层（`apps/assembly.py`）负责构造并注入 —— 依赖注入**发生在组合层**
  （边界文档 §3.3「组合在 Worker」）。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| **会话进 Ports 签名** | Harness 侧必须持有并传递数据库 Session —— 直接违反边界文档 §5.1；且 Harness 因此需要 import `AsyncSession`（基础设施类型），跨层契约被数据库方言污染 |
| 实现体**自建会话工厂** | 组合层失去对连接池与事务边界的控制；装配入口要向每个实现体分别传工厂 —— 依赖注入散到多处，且实现体自己决定事务边界（正是要避免的） |
| 实现体**在方法里现开事务** | 实现体自行 `begin` / `commit` —— 与 ADR-0023 D3（Repository 不开事务）冲突；基线 §14.1 要求 Outbox 写入与业务状态更新同事务，实现体自己划边界会让调用方无法把两者纳入同一事务 |
| **单一作用域**（读写共用） | 读路径也跑在写事务里 —— 失去 ADR-0022 D4「读路径结构上没有提交能力」的保证 |

### D2 —— 跨层传播的失败契约**随通道走**：异常定义在 `runtime/ports/`

Ports 通道会**穿过边界**传播的领域异常，定义在**该通道自己的模块**
（如 `runtime/ports/checkpoint_port.py`），与该通道的 DTO 同处一地。

- Harness 要按 `reason` 分支时，import 的是 **Ports 模块**（它本来就该依赖的
  抽象），不是 Runtime 实现模块 —— 边界文档 §3.3 不被破例；
- **只由 Runtime 内部消费、不跨层**的异常（如状态迁移非法、锁被他人持有）
  继续留在 `runtime/errors.py` —— 它们的落位判据不变；
- 跨层可分支的判别字段**枚举化**（如 `CheckpointReferenceReason`）——
  与 `runtime/errors.py` 里 `InvalidStateTransitionError` 的 `entity_type`
  同一口径：分支字段必须取自封闭集合，否则拼错只有运行期才炸。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| 一律放 `shared/exceptions/` | `shared/` 只放**真正跨层通用**的类型；Ports 通道的失败契约只服务于这一个通道，放进 `shared/` 会让所有层都能看到它 —— `shared/` 是「最后底线」，不是「公共筐」 |
| 一律放 `runtime/errors.py` | Harness 要分支判断就得 import Runtime 实现模块 —— 边界文档 §3.3 的破例 |
| 异常**不进类型**，只以 `code` 字符串表达 | 调用方只能比对字符串 —— 拼错只有运行期才炸；且 Harness 侧无法按类型捕获 |

### D3 —— 唯一约束冲突**翻译成领域异常**，其它完整性故障**原样抛出**

> **修订**：2026-12-06 —— 本条的**登记语义部分**（「撞唯一约束 → 领域异常」）
> 已被本文件末尾「修订」段的**幂等登记**取代：**重复登记返回既有行**，
> 唯一约束冲突不再翻译成领域异常。下述两条**不变**：
> 「只翻译正是那一条约束的冲突」与「其它完整性故障原样抛出」。

Ports 实现在写入时若撞唯一约束，**必须**把它翻译成该通道的领域异常
（如 `CheckpointReferenceError` 的 `reason = "DUPLICATE_REFERENCE"`），
不得让基础设施层的 `IntegrityError` 裸穿出通道。

- **只翻译「正是那一条约束」的冲突** —— 外键违规、NOT NULL 违规等别的完整性故障
  **原样抛出** —— 一律翻译会**掩盖真实故障**；
- 判据取**约束名**（由 ORM 的命名函数拼出，不写死字符串），
  不用异常文本或错误码猜测。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| 裸穿 `IntegrityError` | Harness 拿到的是基础设施层异常类型 —— 不属于错误契约，也无法按语义分支 |
| 一律翻译成「重复登记」 | 把外键违规、NOT NULL 违规等真实故障伪装成业务冲突 —— 掩盖故障类型 |
| 按异常**文本**匹配 | 文本不是稳定契约，PostgreSQL 的措辞会随版本变化 |
| 登记做成**幂等**（撞约束读回既有行） | ~~语义变化超出「登记引用」本身的职责（幂等键设计属独立裁决），且需要 SAVEPOINT 级别的写入技巧；本通道只保证**失败可分类**~~ —— **本行已撤销**（2026-12-06，见文末「修订」段：幂等键就是既有唯一约束，SAVEPOINT 是正确性前提而非「技巧」） |

### D4 —— 执行权的校验点**落在 Runtime 侧编排层**，Ports 通道**不扩签名**

> **新增**：2026-12-06（切片 B 规格评审时裁决）—— 本条**不改动 D1**：
> Ports 签名仍然**不携带**租户 / 会话 / 执行权令牌。

CLAUDE.md §5.9 要求：「Runtime 提供的事件发布、Checkpoint 等受控接口在必要时
**校验 `fencing_token`**」；而 D1 规定 Ports 协议**不传执行权令牌** ——
两者在 `CheckpointRefPort.register_reference` 上直接相撞。
本条裁决：**校验点放在 Runtime 侧的编排层，不放进 Ports 签名**。

- **Runtime 侧的编排层**（Worker 进程内，Runtime 组件）负责：
  **登记与状态写入之前**先校验**执行权仍然有效**（租约未释放、未过期）——
  校验点在**调用方**，不在被调用的 Ports 实现；
- **Ports 实现体不感知执行权** —— `CheckpointCoordinator` 不校验
  `fencing_token`（与它「不校验租户」同源：**身份与权限一律由服务端从数据
  反查，不经调用方传入**）；
- **为什么不让 Harness 传令牌** —— Harness 要拿到 `fencing_token` 就必须由
  Worker 把它**注入进跨层上下文**，而 CLAUDE.md §5.9 明确
  `ExecutionContext` 的字段集**恰为** `tenant_id` / `user_id` / `session_id` /
  `task_id` / `run_id` / `roles` / `permissions` / `request_id` /
  `conversation_metadata` —— **不含令牌**；为校验令牌而扩跨层上下文，
  代价大于收益（令牌校验的**目的**是「过期 Worker 不得继续写入」，
  而写入方本就是 Worker 自己）；
- **残留窗口要说清楚** —— 「校验通过 → 租约被抢占 → 写入落下」仍存在
  TOCTOU 窗口；收敛靠**状态机的条件更新**（旧 Worker 想写的状态迁移在
  新 Worker 已推进后**非法**），而不是靠令牌。

**替代方案与否决理由**：

| 方案 | 否决理由 |
|---|---|
| Ports 签名加 `fencing_token` 参数 | 为一条**校验**扩跨层契约；Harness 侧还得先有令牌（`ExecutionContext` 不含它）—— 契约变宽而收益不变 |
| Coordinator 内部查有效租约再决定 | Coordinator 因此**感知执行权**，与「租户由数据反查、不经调用方传入」的纪律分叉；且 Ports 实现要跨子包查 `worker_lease` |
| 不校验执行权（放弃这条要求） | CLAUDE.md §5.9 的红线不能靠「Ports 不方便」绕开 —— 校验点挪到编排层即可 |

**切片 C 的复核触发条件（非开放问题）** —— 切片 C 接入 Checkpointer 后，
Checkpoint 登记的**语义**会从「登记一条引用」变成「登记一条**与 Checkpointer
实际状态对照**的引用」。届时**复核**：该对照是否要求 Ports 签名携带
Checkpointer 侧标识（`checkpoint_id` 已在签名里）；**若复核结论为「不需要」，
本条即为终局**，不需要再动 Ports 契约。

> **✅ 复核已完成（2026-12-07 · 切片 C 规格定案）** —— 结论为
> **「不需要」**，**本条 D4 即为终局**，Ports 契约**不再变动**。
> 裁决见 [ADR-0042](0042-phase-2-slice-c-streaming-and-observability.md) **D12**，
> 实施契约见
> [`phase-2.0c-streaming-and-observability.md`](../development/phase-2.0c-streaming-and-observability.md)
> §10.4。要点：
> ① 登记的 `checkpoint_id` 由 Worker 侧执行
> `await checkpointer.aget_tuple(config)` **读回**（不是执行器自报）——
> 这**本身就是**「与 Checkpointer 实际状态对照」，无需额外机制；
> ② 登记的调用方是 **Worker（Runtime 编排层）**，
> 它**自己就能直连 Checkpointer** —— 不需要经 Ports 传递 Checkpointer 侧标识；
> ③ `CheckpointRefPort` 与 `EventPort` 的签名**均不变宽**，
> `CheckpointCoordinator` **不感知 Checkpointer**（保持「租户由数据反查、
> 不感知执行权」的纯粹性）；
> ④ 执行权校验点**仍在编排层**（Worker 登记前先校验租约有效性）—— 本条 D4 的
> **核心裁决不受影响**。

## 影响

- **Ports 通道有了一条完整的边界契约** —— 会话怎么来、失败怎么表达，
  两个问题都有了唯一答案，未来每个 Ports 实现照此办理；
- **读路径的提交能力被结构性消除** —— 读写两个作用域由基础设施层构造，
  实现体无法在读路径上误提交；
- **Harness 不再需要 import Runtime 实现模块** —— 跨层可分支的失败类型
  随通道走，边界文档 §3.3 的「无循环」规则有了可执行的落点；
- **端口边界不再漏出基础设施异常** —— 唯一约束冲突以领域异常形态出现，
  错误契约从第一处就成立；
  —— **2026-12-06 修订后收窄**：唯一约束冲突**不再**以领域异常形态出现
  （重复登记是幂等命中）；`DUPLICATE_REFERENCE` 只保留「同一幂等键指向
  **另一个**执行尝试」这一种含义；
- **`runtime/errors.py` 的落位判据保持自洽** —— 它只放不跨层的异常，
  判据与内容仍一一对应；
- **执行权的校验点已归位**（D4）—— 「过期 Worker 不得继续写入」这条红线
  由 **Runtime 侧编排层**（Worker 在登记与写入前校验租约有效性）承担，
  **Ports 签名不变宽**；跨层上下文与 Ports 契约都**不承载令牌**；
- **无数据库 Schema 变更、无新依赖、无新配置项** —— 纯契约裁决；
  落地由切片 A 的实现与文档回填承担。

## 落地动作

1. `docs/adr/0033-runtime-ports-session-and-error-contract.md` —— 本文件。
2. `backend/src/enterprise_agent/runtime/scopes.py` —— 会话作用域类型的中立落位。
3. `backend/src/enterprise_agent/runtime/ports/checkpoint_port.py` —— 通道的失败契约
   （`CheckpointReferenceError` / `CheckpointReferenceReason`）与 DTO 同处。
4. `backend/src/enterprise_agent/runtime/checkpoint/coordinator.py` —— 首个按本契约
   实现的 Ports 实现体。
5. `backend/apps/assembly.py` —— 组合层构造并注入读写两个作用域。
6. `docs/development/phase-2.0a-runtime-orchestration.md` 与
   `phase-2.0a-runtime-orchestration-tickets.md` —— 规格与票据回填本裁决。
7. `docs/adr/README.md` —— 索引补录 `0033`。
8. `docs/development/phase-2.0b-runtime-message-and-execution.md` 与
   `phase-2.0b-runtime-message-and-execution-tickets.md` —— 切片 B 规格与票据
   回填 **D4**（执行权校验点落在 Runtime 侧编排层，Ports 签名不变宽）。

## 修订

- **2026-12-06 · D3 修订 —— 登记改为「幂等」：撞唯一约束时**读回既有行**返回，
  不再翻译成领域异常**（code-review Spec 轴提出，项目负责人裁决，2026-12-06）。

  **原 D3 的哪一条被撤销** —— D3「替代方案与否决理由」表里那一行
  「**登记做成幂等**（撞约束读回既有行）｜ 否决理由：语义变化超出「登记引用」
  本身的职责（幂等键设计属独立裁决），且需要 SAVEPOINT 级别的写入技巧；
  本通道只保证**失败可分类**」—— **本行撤销**。D3 **正文**的两条不受影响，
  但要按下面的规则 6 改写：「只翻译**正是那一条约束**的冲突」**仍然成立**
  （唯一约束冲突一律翻译，只是多数时候翻译成了「幂等命中」而不是异常）；
  「其它完整性故障（外键违规、NOT NULL 违规等）**原样抛出**」**仍然成立** ——
  翻译它们会**掩盖真实故障**。

  **新规则（取代 D3 的登记语义部分）**：

  1. **登记是幂等的** —— 同一 ``(thread_id, checkpoint_id)`` 重复登记
     **返回既有行**，不抛异常；
  2. **幂等键 = ``(thread_id, checkpoint_id)``** —— 就是
     ``runtime.execution_checkpoint_ref`` 上那条唯一约束，
     **不新增任何列**（本切片不改 Schema，规格 §14 D2）。
     「幂等键设计属独立裁决」这一顾虑**不成立**：约束本身就是幂等键，
     不需要另行设计；
  3. **两级保护** —— ①**先查**（命中即返回，覆盖绝大多数重试，无异常开销）；
     ②**撞约束读回**（未命中则插入；撞唯一约束说明并发窗口里另一个请求
     刚建过 → 回滚到 SAVEPOINT → 在同一事务里**再查一次**）。
     与 ``RunManager.ensure_run``（规格 §10.2）**同一手法**；
  4. **SAVEPOINT 是必需的，不是「写入技巧」而是「正确性前提」** ——
     PostgreSQL 撞唯一约束会把整个事务置为 failed；不回滚到保存点就
     **无法在同一事务里读回**。落点为 ``session.begin_nested()`` ——
     它开的是**保存点**，**不是事务边界**：外层事务仍由注入方划定，
     与 D1 的会话纪律不冲突；
  5. **读回的行必须指向同一个 Task 与同一个 Run** —— 否则那不是幂等重放，
     而是两条不同登记撞了同一个键（恢复流程按 ``run_id`` 取引用会指向
     错误的执行尝试），此时抛 ``CheckpointReferenceError(
     reason="DUPLICATE_REFERENCE")``；
  6. **读不回就翻译成领域异常，不让裸异常穿出通道** —— 撞的**正是**那条
     唯一约束、却读不回既有行（并发方在冲突后回滚等）时，抛
     ``CheckpointReferenceError(reason="DUPLICATE_REFERENCE")``，
     原始 ``IntegrityError`` 以 ``from`` 链保留（诊断不丢）。
     **与 D3 正文「不得让裸 ``IntegrityError`` 穿出通道」一致** ——
     「其它完整性故障原样抛出」那条针对的是**外键违规等非唯一约束**的
     故障，不针对本条；
  7. **首次写入优先** —— 幂等命中时返回既有行，**不覆盖**已落库的
     ``checkpoint_ns`` / ``checkpoint_metadata``。

  **为什么现在做** —— 「登记引用」会被**重放**：同一次执行里，Worker 写入
  引用后未确认即崩溃、重投同一登记请求，是**常态**而不是例外。
  「重复登记 → 报错」让调用方多出一个必须特判的失败分支；幂等化后，
  **重放与首次登记的返回值完全一致**，调用方不需要区分。

  **幂等覆盖的范围要说清楚（不要过度承诺）** —— 幂等命中要求既有行指向
  **同一个 Task 与同一个 Run**（规则 5）。因此覆盖的是「**同一次执行**的
  重复登记」；**跨 Run** 复用同一个 checkpoint id（例如崩溃恢复后走
  **新 Run**、`attempt` 递增，却去登记**旧 Run** 留下的那个 checkpoint id）
  属于**冲突**，仍抛 `DUPLICATE_REFERENCE` —— 引用行把 checkpoint 与
  **某一次执行尝试**绑定，把旧 Run 的引用改判给新 Run 会让恢复流程按
  `run_id` 取材时指向错误的执行尝试。

  **跨 Run 复用的处置（2026-12-06 裁决）** —— **按「调用方 bug」处理**：
  把「**不得用旧 Run 的 checkpoint id 在新 Run 登记**」写成 Ports 通道的
  **契约条款**（落在 `CheckpointRefPort.register_reference` 的文档契约里），
  **不改数据模型**。是否改为「引用与 Run 解绑」（引用行只记 thread +
  checkpoint，Run 关系移到关联表）**属独立裁决** —— 要改
  `runtime.execution_checkpoint_ref` 的 DDL（41 张表已定，改表要走版本化
  SQL 脚本 + 一致性守护），**等切片 C 的恢复协调真正需要时再裁决**
  （那才有「恢复流程如何按 Run 找 checkpoint」的完整场景）。
  现状挂账见 [`docs/development/README.md`](
  ../development/README.md)「切片 A 补充修订」段。

  > **⚠ 本段已被 [ADR-0036](0036-checkpoint-reference-run-decoupling.md)
  > D1 / D2 取代（2026-12-06）** —— 「跨 Run 复用属于冲突、按调用方 bug
  > 处理」的处置**已作废**：引用与 Run **已解耦**，跨 Run 复用**允许**
  > （只补一条关联行），「冲突」收窄为「同一幂等键指向**另一个任务**」。
  > 上述段落保留作为**决策过程**的记录 —— 它解释了「当时为什么那样判」，
  > 以及「后来为什么改」。

  **影响** —— `CheckpointReferenceError` 的 ``DUPLICATE_REFERENCE``
  **保留但语义收窄**：不再表示「重复登记」，只表示「同一幂等键指向了
  **另一个**执行尝试」或「撞了唯一约束却读不回既有行」；Harness 侧按该
  reason 分支的代码需要相应复核。
  **无数据库 Schema 变更、无新依赖、无新配置项**。
