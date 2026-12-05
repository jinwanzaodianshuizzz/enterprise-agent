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
`reason` 分支（比如「线程不匹配」与「重复登记」要区别对待），就必须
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
| 登记做成**幂等**（撞约束读回既有行） | 语义变化超出「登记引用」本身的职责（幂等键设计属独立裁决），且需要 SAVEPOINT 级别的写入技巧；本通道只保证**失败可分类** |

## 影响

- **Ports 通道有了一条完整的边界契约** —— 会话怎么来、失败怎么表达，
  两个问题都有了唯一答案，未来每个 Ports 实现照此办理；
- **读路径的提交能力被结构性消除** —— 读写两个作用域由基础设施层构造，
  实现体无法在读路径上误提交；
- **Harness 不再需要 import Runtime 实现模块** —— 跨层可分支的失败类型
  随通道走，边界文档 §3.3 的「无循环」规则有了可执行的落点；
- **端口边界不再漏出基础设施异常** —— 唯一约束冲突以领域异常形态出现，
  错误契约从第一处就成立；
- **`runtime/errors.py` 的落位判据保持自洽** —— 它只放不跨层的异常，
  判据与内容仍一一对应；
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
