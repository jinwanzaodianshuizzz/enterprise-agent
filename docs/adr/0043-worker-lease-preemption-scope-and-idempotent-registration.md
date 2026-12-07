# ADR-0043：Worker 租约的抢占作用域与 Worker 行登记幂等

- **状态**：Accepted（2026-12-07 项目负责人裁决）
- **日期**：2026-12-07
- **来源**：Phase 2 切片 C 收官后 CI 红灯的根因分析（切片 B 的两处并发缺陷）
- **关联**：[ADR-0031](0031-adr-granularity-ladder-and-retrofit.md) D1 ~ D3（ADR 粒度阶梯与就地修订纪律）、
  [ADR-0033](0033-runtime-ports-session-and-error-contract.md) D4（执行权校验点落在 Runtime 侧编排层）、
  [ADR-0034](0034-runtime-messaging-contract-and-queue-topology.md)（消息契约与队列拓扑）、
  [ADR-0015](0015-database-cross-cutting-conventions.md)（PostgreSQL 序列取号）、
  `CLAUDE.md` §4 红线 5（PostgreSQL 是事实来源）、§4 红线 12（幂等与可靠性）、
  §5.9（Runtime Ports 与 fencing token）、§6.1（架构守卫）
- **正式基线位置**：`Enterprise Agent V2.0 架构与实现设计文档.md` §9.4（Worker 执行流程）、
  §9.5（Lease、Heartbeat 和 Fencing Token）、§9.6（故障恢复）
- **CLAUDE.md 位置**：§5.9、§6.1
- **裁决人**：项目负责人

## 问题

Phase 2 切片 C 收官后推送，CI 的 **③ 依赖阶段**在切片 B 的验收用例
`tests/integration/rabbitmq/test_agent_worker.py::test_重复投递只建一条Run且只执行一次`
上红灯 —— 该用例在「等待终态」处超时（Task 永远停在 `RUNNING`）。

根因分析定位到**两处独立的并发缺陷**，都在 Worker 租约这一层，都只在
**重复投递**（同一条消息被投两次、两个 Worker 并发消费）时显现。

### 缺陷一：申请租约阶段无条件作废同 Run 的他人租约

`LeaseManager.acquire()` 原先在写自己的租约行之前，调用 `_revoke_previous()`，
把**同一 Task/Run 上所有未释放的租约**一并作废。

这个动作的原意是落实规格 §10.3 的「**抢占即失权**」——新持有者进场时，
前任的租约必须立即作废，否则前任仍能写状态。但它把两种**语义完全不同**的
关系混为一谈：

| 关系 | 例子 | 仲裁者 | 正确处置 |
|---|---|---|---|
| **竞争** | 同一条消息被重复投递，两个 Worker 抢**同一个 Run** | **Run 状态机的条件更新**（`PENDING → RUNNING`，规格 §9.4「闸门就是 Run 状态机本身」） | **不得作废** —— 作废会让败者毁掉胜者的租约 |
| **接管** | 新 attempt 接管同一 Task（`attempt` 递增、另建新 Run） | 新的 attempt | **必须作废** —— 前任 attempt 的租约若仍有效，它就还能写状态 |

原实现对**竞争**也作了废。于是重复投递的两个副本出现这个序列：

```text
Worker 甲：申请租约 → 拿到 L1 → 把 Run 推进到 RUNNING → 校验租约：有效 → 开始执行
Worker 乙：申请租约 → **作废 L1** → 推进 Run：已被甲推进 → 放弃
Worker 甲：**校验租约：L1 已被作废 → 放弃回写**
```

**双方都不写终态** —— Task 永久停在 `RUNNING`，验收用例在「等待终态」处超时。
败者（乙）本就该退出，它的「抢占」动作却毁掉了胜者（甲）唯一的执行权凭证。

实测日志同时出现两条互斥的告警，正是这个序列的指纹：
`未抢到执行权：Run / Task 状态已被他人改变`（乙）与
`执行前租约已失效，放弃执行`（甲）。

### 缺陷二：Worker 行登记非幂等，并发下消息进死信

`LeaseManager.ensure_worker()` 是「先查 → 未命中就建」的两步写法，
**没有 SAVEPOINT**。同一进程的多个 Worker 协程并发申请租约时
（重复投递的两个副本正是如此），两个协程都会「查不到 → 建一行」，
后到者撞 `worker_instance_id_key` 唯一约束。

裸 `IntegrityError` 逃出 `acquire()` → 逃出消息处理入口 → 消息被 **reject
进死信队列** —— 那条消息对应的 Task 就此**丢失**（无人执行、无人回写）。
在生产上这表现为「偶发任务丢失」，且只在重复投递 / 多副本抢同一 Worker
实例时出现。

同构问题在本仓库已有成熟解法：`RunManager.ensure_run`（ADR-0033 D3 修订）
与 `TaskManager.create_task`（ADR-0035 D5）都用「SAVEPOINT 内插入 →
撞唯一约束 → 读回既有行」实现幂等登记。缺陷二只是**漏用了这个已定口径**。

### 为什么不在本次直接改掉

「抢占即失权」是切片 B 的**已验收契约**（规格 §10.3、A8 验收项
「租约被抢占后，旧 Worker 的状态回写被拒绝」）。收窄抢占作用域是
**契约级修订**，按 ADR-0031 的纪律必须显式记录，不得静默改动。

## 决策

### D1 —— 租约抢占的作用域是「同一 Task 的不同 attempt」，不是「同一个 Run」

`LeaseManager.acquire()` 的抢占（作废前任租约）**只作用于同一 Task 上、
属于其他 Run 的租约**，以及**未绑定 Run** 的租约。

**同一个 Run 上的租约一律不作废** —— 那是竞争，仲裁者是 Run 状态机的
条件更新（规格 §9.4）。

**理由** —— 规格 §10.3 自己给出的收敛机制就是状态机：

> ① 状态机的条件 UPDATE 保证**状态迁移合法**（被抢占的 Worker 想写
> `SUCCEEDED`，而 Run 已被新 Worker 推进到别的状态，迁移非法 → 状态机拒绝）

「Run 已被新 Worker 推进到别的状态」这句话描述的正是**跨 attempt** 的接管，
不是同一 Run 上的竞争。规格从未要求作废同一 Run 上的租约 —— 原实现是
**把抢占的边界画宽了**，画宽到了竞争关系上。

**与 ADR-0032 D4 的口径一致** —— 会话锁的抢占边界是「**过期**锁可抢占」，
不是「任何锁都可抢占」。同一把尺子：抢占只针对**已失去执行依据**的持有者。

**抢占边界的判据落到数据上** —— Repository 新增
`list_preemptable_by_task(session, *, task_id, current_run_id)`：
`current_run_id` 给出时，返回该 Task 上 `run_id IS NULL OR run_id != current_run_id`
的未释放租约；`current_run_id` 为 `None`（整个 Task 的接管）时返回全部。

### D2 —— 「谁执行这个 Run」的唯一仲裁者是 Run 状态机

Run 的 `PENDING → RUNNING` 条件更新是**唯一的执行权裁决点**。
租约**不参与**裁决。

**理由** —— 规格 §9.4 明写「闸门就是 Run 状态机本身」；CLAUDE.md §5.9 也把
fencing token 定位为「阻止**失效** Worker 恢复后继续写入」的手段，
而不是「决定谁执行」的手段。两者混同，正是缺陷一的成因。

**推论** —— 同一 Run 上可以同时存在多份**有效**租约，这是**正常状态**，
不是异常：重复投递的两个副本都会拿到租约，然后由状态机挑出一个执行。

### D3 —— Worker 行登记必须幂等，采用 SAVEPOINT 读回既有行

`LeaseManager.ensure_worker()` 改为与 `RunManager.ensure_run` /
`TaskManager.create_task` 同构的三步：

1. 先查 `instance_id` → 命中直接返回；
2. 未命中 → **SAVEPOINT 内**插入（撞唯一约束不会把整个事务置为 failed）；
3. 撞 `worker_instance_id_key` → **再查一次**读回既有行返回。

**只认那一条唯一约束** —— 撞**别的**完整性故障（外键违规等）原样抛出，
不翻译（ADR-0033 D3 / ADR-0035 D3 同一口径）。

**为什么不加锁** —— 加锁解决不了「两个协程都查到未命中」；
SAVEPOINT + 读回是本仓库既有的幂等登记口径（ADR-0033 D3 修订）。

### D4 —— 幂等登记的边界是「同一个 Worker 身份」，不是「同一个进程」

`instance_id` 是 Worker 行的唯一键，**进程重启后用同一个 `instance_id`
就能找回自己那一行**（不必每次启动都新建一行）。因此幂等登记按
`instance_id` 判定，与进程实例无关。

**理由** —— 这正是 `worker_instance_id_key` 唯一约束的含义；
登记的幂等键就是那条唯一约束，**不新增列**（ADR-0033 D3 同一纪律）。

## 影响

### 生效范围

- `runtime/worker/lease_manager.py` —— 抢占作用域收窄（D1）+ 幂等登记（D3）；
- `runtime/worker/repository.py` —— 新增 `list_preemptable_by_task`（D1）；
- `LeaseGrant` 新增 `run_id` 字段 —— 租约凭证须能回答「我占的是哪个 Run」，
  否则调用方无法判断本次申请与既有租约是不是同一次执行。

### 验证

- **变异检验**（两条缺陷各一次）：把修复回退到缺陷形态后，
  对应用例必须**变红**；恢复后必须变绿。**没有这条，用例就可能是假绿** ——
  重复投递的并发窗口本身是概率性的（本地约 1/8 复现），
  串行跑绿不能证明修复成立。
- **真并发**用例必须用**两个独立会话**（`concurrent_sessions` 夹具），
  且**先后提交**——未提交的租约对另一个事务不可见（READ COMMITTED），
  那种并发窗口**复现不出**缺陷一。

### 不受影响的部分

- **状态机的收敛机制不变** —— 规格 §10.3 ①（状态迁移非法 → 状态机拒绝）
  仍是「旧 Worker 写入被拒」的最终保障；本 ADR 修的是**竞争场景下**
  胜者的执行权凭证被误毁这一更前置的问题。
- **跨 attempt 的接管语义不变** —— 前任 attempt 的租约**仍被作废**
  （D1 的另一半），A8 验收项继续成立。
- **不改 Schema** —— 不新增列、不改约束；`worker_lease` 与 `worker` 两张表
  的 DDL 一字未动。

### 后续切片 D 的关联

切片 D（故障恢复）做「接管一个失联 Worker 的 Task」时，
**跨 attempt 作废**（D1）是其执行权交接的机制之一；
「同一 Run 上的竞争不作废」这条边界同样适用于它 ——
恢复扫描推进的是**新 attempt**，不是抢同一个 Run。

## 被否决的方案

| 方案 | 否决理由 |
|---|---|
| 申请租约时仍作废同 Run 租约，但改为「**后到者**作废先到者」 | 竞争是**对称**的 —— 谁先到取决于调度，换个方向只是把缺陷换个受害者 |
| 用 `SELECT … FOR UPDATE` 锁住 Task 行串行化申请 | 锁 Task 行会把**不同 Task** 的无关请求也串起来；且不解决「两人都查到未命中」的登记竞态 |
| 给 `worker_lease` 加 `task_id` 唯一约束 | 一行租约只能对一个 Task 有效，但**同一 Task 的不同 attempt** 各自需要租约；且改表要走版本化 SQL + 一致性守护，代价远超收益 |
| 让 `LeaseManager` 自行 `commit` | 违反「Manager 不开事务、事务边界由调用方划定」（CLAUDE.md §5.9 / ADR-0023 D3） |
| 把 `ensure_worker` 移到消息处理入口之外（只在启动时登记一次） | 启动时登记解决不了「两个副本并发首次登记」；且 Worker 行是**进程级**资产，不该由消息路径承担 |

## 修订

- 本 ADR **修订**切片 B 规格 §10.3 对「抢占」作用面的**实施口径**：
  抢占只跨 attempt，同 Run 的竞争由状态机仲裁。
  规格 §10.3 的**收敛机制本身不变**（见「影响 · 不受影响的部分」）。
- 实施记录（缺陷复现、根因分析、变异检验结果、落地清单）见
  [`docs/development/phase-2.0b-runtime-message-and-execution.md`](../development/phase-2.0b-runtime-message-and-execution.md)
  的「修订」段。
