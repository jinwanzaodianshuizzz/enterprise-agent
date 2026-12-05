---
name: enterprise-rag-development
description: Enterprise Agent V2.0 中企业知识库与 RAG 的专项开发规范。覆盖文档上传与对象存储（MinIO / Local Storage）、MinerU 解析、Chunk 切分与元数据、Embedding Adapter（Ollama + Qwen3-Embedding）、Milvus Dense + BM25 Sparse 混合检索与 RRF 融合、检索权限隔离、知识库文档生命周期与增量索引、RAG Worker 异步任务、检索评估与 Langfuse 可观测性。当任务涉及知识库文档管理、文档解析与切分、向量化与建索引、混合检索与排序融合、知识检索权限过滤、知识库检索效果调优或 RAG Worker 实现时使用。
---

# 企业知识库与 RAG 开发规范

本 Skill 把架构基线第十章（Knowledge Pipeline 与 RAG 架构）、第十三章（数据库架构）、第十五章（Integration Layer）、第十六章（可观测性）与 `AGENTS.md` 中已确认的 RAG 技术路线，转化为**可执行的工程开发规范**：文档怎么进、怎么切、怎么向量化、怎么建索引、怎么混合检索、怎么在权限内检索、怎么评估与清理。

**它不是架构决策文档。** 层级归属、依赖方向、技术选型的裁决权属于 `enterprise-architecture` 与架构基线文档；本 Skill 只在其约束下给出实现层做法。

## 权威来源与阅读顺序

冲突时按此顺序裁决：

1. `Enterprise Agent V2.0 架构与实现设计文档.md`（仓库根目录）—— 正式架构基线
2. `AGENTS.md`（仓库根目录）—— 工程规范与已确认决策
3. `docs/architecture/agent-harness-runtime-boundary.md` —— Harness / Runtime 边界补充
4. `docs/adr/` —— 架构决策记录
5. 本 Skill 中「已确认 RAG 技术路线」小节 —— 由项目负责人确认的 RAG 专项决策（优先于基线的**留白处**填补，不覆盖基线的**明文规定**）

本 Skill 是**参考层**，不是决策层。与上述任一来源冲突时以上述为准，并**显式报告冲突**，不在本 Skill 内自行改写架构决策。

开始 RAG 任务前，先读基线 §10（Knowledge Pipeline 与 RAG）、§13.6（KNOWLEDGE Schema）、§13.7（关键数据库约束）、§15.2（Embedding Adapter）、§16（可观测性与评估）、§9.3 / §9.4 / §9.5（Worker Pool、Worker 执行流程、Lease/Fencing Token）、§12（配置快照）、§4（Context Manager），以及 Phase 5 章节。不必通读全文。

## 已确认 RAG 技术路线

以下为项目负责人已确认的 RAG 专项决策，**不得擅自更改**：

| 环节 | 决策 |
|---|---|
| 文档存储 | MinIO + Local Storage 双 Provider，MinIO 为默认；统一 ObjectStorageProvider 接口；StorageFactory 按配置选择 Provider |
| 元数据 | PostgreSQL 保存文档元数据 |
| 向量 | Milvus 只保存 Chunk、Dense Vector、Sparse Vector，**不保存原始 PDF** |
| 文档解析 | MinerU |
| Embedding | 本地 Ollama，模型固定 `qwen3-embedding`，经统一 Embedding Adapter 调用 |
| Sparse | Milvus BM25 Function（由 Milvus 从文本字段生成） |
| 混合检索 | Milvus Hybrid Search |
| 排序融合 | RRF |
| 独立 Reranker | **第一阶段不引入** |
| Elasticsearch | **不引入** |
| 检索参数 | Dense TopK 50 / BM25 TopK 50 / RRF k 60 / Fusion TopK 20 / 最终上下文 TopK 5～10 |

**统一存储抽象的范围**：原始文件、MinerU 解析结果、解析出的图片、会话附件、导出文件**全部**经统一 ObjectStorageProvider 管理，不允许散落本地磁盘写文件。

> **已回写基线**：「MinIO + Local Storage 双 Provider」已回写基线 §10.1（文件存储）、§15（Object Storage Adapter）、§20（技术栈表）与 `AGENTS.md` §2，与「MinIO / S3（可选本地存储 Provider）」口径一致。

**文件 Key 命名要求**：必须满足租户隔离（Key 中可解析出 `tenant_id`），且不可由用户输入直接拼接（防路径穿越）。

## RAG 总体架构与模块职责

### 2.1 职责分层

RAG 相关能力分布在三层，**不得混写**：

| 能力 | 归属层 | 模块位置（基线 §18，包根 `backend/src/enterprise_agent/`） | 说明 |
|---|---|---|---|
| Knowledge Retriever（检索能力、过滤条件构建、检索后权限复核） | **Harness** | `harness/knowledge/` | 基线 §2.4 明确 Harness 负责"知识库检索" |
| 检索结果的上下文选择、Token 预算、上下文组装 | **Harness / Context Manager** | `harness/context/` | 基线 §4.3 的 Knowledge Context 层 |
| Embedding Adapter、Milvus Adapter、Object Storage Adapter | **Integration** | `integration/embedding/`、`integration/milvus/`、`integration/storage/` | 基线 §2.6 |
| 文档入库、解析、切分、向量化、索引写入的**执行** | **RAG Worker（跨层宿主进程）** | 入口 `backend/apps/rag_worker`（队列 `rag.queue`） | 基线 §9.3 RAG Worker Pool |
| 文档 / Chunk / 版本 / 索引任务的**持久化** | PostgreSQL `knowledge` Schema | `knowledge` Schema | 基线 §13.6 |
| 知识库检索相关的 Task / Run / 事件状态 | **Runtime** | `runtime/task/`、`runtime/run/`、`runtime/event/` | RAG 不直接改 Runtime 状态 |

### 2.2 Pipeline 模块与归属（基线 §10.2）

基线 §10.2 列出九个 Pipeline 模块。**基线未规定各模块的层归属**。下表中仅 Document Ingestion 的层归属**已确认**，其余模块的落位仍为**建议**（**待确认**，实施前需与项目负责人对齐）：

| 模块 | 建议落位 | 确认状态 | 备注 |
|---|---|---|---|
| Document Ingestion | **Application Layer 的 Application Service**（Document Ingestion Service） | **已确认** | 见 §3.1：**只负责上传阶段**——生成 Object Key、落对象存储、保存初始文档元数据、同事务写 Outbox。**不**由 RAG Worker 承担初始元数据落库 |
| Document Parser（MinerU） | Integration（适配器）+ Worker（编排） | 待确认 | 与 Embedding / Milvus 同级 |
| Document Cleaner | Worker 内的纯函数模块 | 待确认 | 无外部依赖，易单测 |
| Chunking Engine | Worker 内的纯函数模块 | 待确认 | 同上 |
| Metadata Enrichment | Worker 内；摘要/标签若依赖 LLM 则经 LLM Adapter | 待确认 | 基线未定义是否用 LLM 生成 |
| Embedding Engine | 调 Embedding Adapter | 待确认 | 不自己发 HTTP |
| Indexing Engine | 调 Milvus Adapter | 待确认 | 不直接用 Milvus SDK 写业务逻辑 |
| Knowledge Evaluator | Worker / 评估脚本 | 待确认 | 基线 §10.2 把它放在发布前 |
| Document Version Manager | 持久化在 `knowledge` Schema | 待确认 | 状态迁移需幂等 |

**硬约束**：

- **不允许业务代码直接创建 Ollama / Milvus / MinIO SDK 客户端**，一律经 Integration Layer Adapter（`AGENTS.md` §6.1）。
- **RAG 组件不管理 Session / Task / Run 生命周期**，不直接改 Runtime 状态表，不 ACK RabbitMQ（属 Runtime Worker）。
- **RAG 组件不绕过统一 Agent 执行链路**：面向用户的知识问答仍走 LangGraph Executor 的 RAG 节点（基线 §3.2 固定 Graph）。
- 检索**不得**成为独立于 Tool Executor 的旁路权限体系（见 §8.2）。

### 2.3 两条路径不要混淆

基线 §10.6 明确区分：

| 场景 | 路径 |
|---|---|
| 文档入库、解析、切分、索引 | **RAG Worker 异步路径**（`rag.queue`） |
| 用户知识问答时的检索 | **Harness 同步检索路径**（Knowledge Retriever） |

**不允许**把入库 Pipeline 塞进 Agent Worker 的图执行里，也**不允许**在用户请求线程里同步解析大文件。

## 文档上传与对象存储

### 3.1 上传链路

上传阶段与索引阶段是**两个不同的执行主体**，职责不得互相承担：

| 阶段 | 主体 | 职责 |
|---|---|---|
| **上传阶段**（同步，在用户请求内完成） | Application Layer | 上传 API、鉴权、租户上下文注入、**文件基础校验**（类型、大小、非空、文件名安全） |
| **上传阶段**（同步） | **Document Ingestion Service**（Application Layer 的 Application Service） | 生成租户隔离的 Object Key、调用 ObjectStorageProvider 写入原始文件、保存文档初始元数据（`knowledge.document`，状态 `UPLOADED`）、**同事务写 Outbox 事件** |
| **索引阶段**（异步） | **RAG Worker** | 消费 `rag.queue` 任务，依次执行 MinerU 解析 → 清洗 → Chunk → Embedding → 索引构建 |

```text
Application Layer（上传 API）
  → 鉴权 + 租户上下文注入
  → 文件基础校验（类型、大小、非空、文件名安全）
  → Document Ingestion Service
       → 生成租户隔离的 Object Key
       → ObjectStorageProvider 写入原始文件
       → BEGIN：写 knowledge.document（UPLOADED）+ 写 outbox_event   → COMMIT
  → 返回上传结果

Outbox Publisher → rag.queue
  → RAG Worker：MinerU 解析 → 清洗 → Chunk → Embedding → 索引构建
```

**硬约束**：

- **RAG Worker 不承担上传 API 阶段的初始文档元数据落库职责**。`knowledge.document` 的初始行（`UPLOADED`）由 Document Ingestion Service 在**上传请求内**写入；RAG Worker 只在此基础上推进解析、切分、向量化与索引阶段的**状态与结果**。
- **原始文件先落对象存储，再落元数据**，避免元数据指向不存在的对象。
- **元数据入库与 Outbox 事件同事务**（基线 §14.1 Outbox Pattern），保证"文件已存但索引任务未投递"不会发生。
- **孤儿对象补偿**：对象存储写入成功但 PostgreSQL 事务失败（或进程崩溃）时，会留下**没有任何元数据引用的存储对象**。必须提供补偿清理路径：按可推导的租户前缀 / 上传批次定期扫描对象存储，对**无对应 `knowledge.document` 行**的对象做清理（删除或标记），避免存储空间被孤儿对象无限占用。
  - 清理的**触发方式、保留期与批量策略** —— **待确认**；在确认前，实现必须至少**保证清理路径存在且幂等**，不得留下无补偿机制的孤儿对象。
- **文件类型与大小上限**属于策略配置，基线未给出具体数值 —— **待确认**。

### 3.2 ObjectStorageProvider 抽象

统一接口（Provider 契约的具体方法签名**待确认**，语义要求如下）：

| 语义 | 要求 |
|---|---|
| 写入 | 幂等；同 Key 重复写入行为明确（覆盖 / 版本化 / 拒绝） |
| 读取 | 支持按 Key 读取；支持流式读取大文件 |
| 删除 | 支持按 Key 删除；删除失败可重试 |
| 存在性检查 | 用于幂等与清理流程 |
| Key 生成 | 由服务端生成，**不由用户输入拼接** |

- **MinIO Provider**：默认实现，对象存储桶、路径前缀、凭据**只保存安全引用**（基线 §15.5），由 Credential Resolver 解析。
- **Local Storage Provider**：本地开发与轻量部署实现。**必须**：
  - 把 Object Key 映射到受限的根目录内，**拒绝任何路径穿越**（`..`、绝对路径、符号链接逃逸）。
  - 原子写入（先写临时文件再 rename），避免半截文件被解析。
  - 目录布局与 MinIO Provider 的 Key 语义保持一致，保证两种 Provider 可互换。
- **StorageFactory**：按配置选择 Provider。**只有一个生效 Provider**，不做多写 / 双写；切换 Provider 时已有对象的迁移方案**待确认**。
- **统一存储抽象的覆盖范围**：原始文件、MinerU 解析产物、解析出的图片、会话附件、导出文件，**全部**走 ObjectStorageProvider。**不允许**任何模块绕过 Provider 直接写本地文件。

### 3.3 ResourceManager

ResourceManager 负责**资源 ID、元数据与生命周期**（用户已确认路线）。

- 负责：为文档 / 附件 / 导出产物分配稳定资源 ID；维护资源与存储对象的对应关系；驱动生命周期终结（删除时联动清理存储对象与向量）。
- **不允许** ResourceManager 直接操作 Milvus SDK 或直接写 Runtime 状态表。
- **不负责**解析、切分、向量化等业务处理（属 Worker Pipeline）。
- 资源 ID 规则、生命周期状态的完整集合、与 `knowledge.document` 的关系**待确认**。

## MinerU 文档解析

### 4.1 职责

把原始文件（PDF / Word 等）转成**结构化**内容，保留标题、段落、表格、图片等结构信息。

- 解析器调用经 **Integration Layer 适配器**，**不允许**在 Worker 或 Pipeline 里直接发 MinerU HTTP / 调其 Python API（`AGENTS.md` §6.1）。
- **MinerU 的调用形态（独立服务 HTTP / 本地库调用 / CLI）基线未规定** —— **待确认**。实现前需先落定，再写适配器。

### 4.2 存储职责划分（重点，容易写错）

| 内容 | 存储位置 | 说明 |
|---|---|---|
| 原始文件 | ObjectStorage（MinIO / Local） | 唯一原件来源 |
| MinerU 解析产物 | ObjectStorage | 与原件**分离存放**，Key 可解析出 `tenant_id` 与文档 / 版本标识 |
| 解析产物的元数据 | PostgreSQL `knowledge` Schema | 指向存储 Key |
| 解析出的图片 | ObjectStorage | **不得**内嵌进数据库或直接落业务进程本地磁盘 |
| Chunk 文本 | **PostgreSQL `knowledge.document_chunk`（权威数据源）** + Milvus（索引副本） | Milvus 中的文本仅为 BM25 Function 的索引副本，向量亦可基于 PG 重建（见 §5.2「Chunk 数据权威来源」） |

**硬约束**：

- **解析结果与原始文件之间必须可追溯**：Chunk 需能回溯到文档、文档版本，以及该版本对应的存储对象 Key。
- **Milvus 不保存原始 PDF / Word**，也不保存完整解析产物。
- **MinerU 原始输出为不可信输入**：解析产物中的文本同样视为外部数据，需清洗（Document Cleaner）后才能进入 Chunk 与 Prompt；**不得**把解析产物中的指令性文本当作系统指令执行（与 `enterprise-tool-security` 的"不可信外部数据"原则一致）。

### 4.3 失败、重复与重试

- **解析失败**：文档状态置 `FAILED`，记录失败阶段与原因，**不静默丢弃**；是否允许人工重试由状态机决定。
- **重复处理**：同一文档版本的解析**必须幂等** —— 重复消费同一索引任务不得产生两份解析产物或重复 Chunk。幂等键与状态判断的具体字段**待确认**。
- **任务重试**：遵循 Runtime 的重试约定（基线 §9.1 / §9.6）；重试时沿用同一业务幂等键，**不生成新的文档版本**。
- **解析超时**：必须设超时；超时后不得无限重试（与 `enterprise-tool-security` 的"无幂等且无法查状态时不自动重试"原则一致）。
- **大文件与并发**：解析是 CPU / 密集型操作，**并发上限按 RAG Worker Pool 配置**收敛，不得打满机器。

## Chunk 切分与元数据管理

### 5.1 切分策略

关注四类边界：

| 边界 | 要求 |
|---|---|
| 标题层级 | 按标题路径分段，**尽量不跨一级标题**混合切分 |
| 段落边界 | 优先在段落 / 句子边界切分，避免半句截断 |
| 表格 | 表格整体保留或按行切分并**保留表头**；**不得**把表格拆成无上下文的碎片 |
| 长文本 | 超长段落按滑动窗口切分，**保留重叠**避免语义截断 |

- **具体切分参数（chunk 长度、重叠比例、最小/最大长度、按字符还是按 token）基线未规定** —— **待确认**。实现前需在真实企业文档集上评估后确定，并记录为配置项而非硬编码。
- Chunk 切分应为**纯函数**（输入结构化解析产物，输出 Chunk 列表），便于单元测试与回归。

### 5.2 Chunk 归属与来源信息（硬要求）

每个 Chunk **必须**能回答："它属于谁、来自哪、排在第几、当前是否有效"。

**必须具备的归属维度**：

| 维度 | 要求 |
|---|---|
| 租户 | Chunk 归属唯一 `tenant_id`，**且写入与查询均以此为第一过滤条件** |
| 知识库 | Chunk 归属唯一 `knowledge_base_id` |
| 文档 | Chunk 归属唯一 `document_id` |
| 文档版本 | Chunk 归属唯一 `document_version_id`（支持版本追踪与增量索引） |
| 来源信息 | 页码、标题路径（heading path）、在文档中的顺序号 |
| 有效性 | 版本 / 状态标识，用于旧版本数据清理与软删过滤 |

**硬约束**：

- **不允许孤立 Chunk** —— 每个 Chunk 必须可关联到一个存在的文档版本；文档删除或版本失效时，其 Chunk 必须**联动失效或清理**，不得残留为"可被检索到的孤儿数据"。
- **Chunk 的具体字段名、类型与索引**基线未定义（§13.6 只给出表名 `knowledge.document_chunk`）—— **字段清单待确认**，实现前需先落定 Schema 并写入版本化 SQL 脚本。
- **禁止**用 SQLAlchemy `create_all` 修改已有表结构；**禁止**引入 Alembic（`AGENTS.md` §6.2）。
- Chunk 文本需要进入 Milvus 的 BM25 输入字段，因此**必须保留原文文本**，不能只存向量。

#### Chunk 数据权威来源（关键约束）

Chunk 的数据在 PostgreSQL 与 Milvus 各存一份，**权威关系必须明确**：

| 载体 | 定位 | 说明 |
|---|---|---|
| **PostgreSQL `knowledge.document_chunk`** | **Chunk 原文与业务元数据的权威数据源** | 文本、租户 / 知识库 / 文档 / 版本归属、来源信息、顺序、有效性状态的唯一事实来源 |
| **Milvus 中的文本字段** | **为 BM25 Function 服务的索引副本** | 由 PostgreSQL Chunk 文本同步而来，仅供稀疏检索使用 |
| **Milvus 中的 Dense / Sparse 向量** | **可重建的索引产物** | 同样可基于 PostgreSQL Chunk 数据完全重建 |

**由此产生的规范**：

- **Milvus 中的文本与向量可以基于 PostgreSQL 的 Chunk 数据重新构建** —— 索引不是不可再生的唯一副本，重建能力是设计要求，不是补救措施。
- **两者通过稳定的 Chunk ID 关联**；Chunk ID 的生成规则与稳定性要求**待确认**，但**必须**保证 PG 行与 Milvus 记录一一对应且可互相定位。
- **文档更新、删除、索引重建时，以 PostgreSQL 中的文档版本与 Chunk 状态确定有效性** —— 判断"这条 Chunk 是否应当可被检索"的依据**只来自 PostgreSQL**，不来自 Milvus 的当前内容。
- **不得**把 Milvus 中的文本当作 Chunk 内容的读取来源（会与 PG 产生分叉）；对外引用、上下文组装、权限复核一律以 PG Chunk 为准。
- Milvus 侧的删除 / 失效必须与 PG 状态变更保持一致；**出现 Milvus 有记录而 PG 无对应 Chunk 行的情况时，按孤儿数据处理并清理**（见 §11.3）。

### 5.3 Metadata Enrichment

基线 §10.2 的 Metadata Enrichment 负责"摘要、标签、关键词"。

- 摘要与标签若由 LLM 生成，必须经 **LLM Adapter**，不得在 Pipeline 里直接创建模型客户端。
- **是否使用 LLM 生成、生成失败是否阻断入库** —— 基线未规定，**待确认**。
- 标签检索权限**同样由服务端过滤条件控制**（基线 §10.5 过滤依据含 `document_access_policy`）。

## Embedding Adapter

### 5.4 统一 Embedding 接口

基线 §15.2 已确认要求：

- **模型名称可配置**（默认 `qwen3-embedding`）。
- **Embedding 维度自动读取或启动校验**。
- **文档向量与查询向量使用兼容的模型版本**。
- **支持批量 Embedding**。
- **支持超时与失败重试**。
- **支持后续更换 Embedding Provider**（通过统一接口隔离）。

**实现要求**：

- **业务代码中不得散落 Ollama HTTP 调用**；Ollama 的端点、模型名、超时、批量大小、重试次数、鉴权方式均**只在 Embedding Adapter 内**。
- **Embedding 维度必须在启动时校验**，与 Milvus Collection 的 Dense 向量维度比对；**不一致时拒绝启动 / 拒绝写入**，不得静默写入维度不符的向量。
- **失败处理**：
  - 单条失败 → 返回明确失败语义，**不得**用空向量或零向量占位（会静默污染索引）。
  - 批量部分失败 → **不得**把失败条目当作成功写入；需明确是整批回滚还是部分成功 + 重试缺失项（策略**待确认**）。
  - 超时与重试次数必须有上限，**不得**无限重试。
- **批量大小与并发上限**由配置给出，不写死在代码里。

### 5.5 模型变更的向量兼容（关键风险）

Embedding 模型或维度变更会导致**存量向量与新查询向量不在同一空间**，混合检索结果失真。

**规范**：

- 每次写入向量必须携带**可识别的模型 / 维度标识**（标识的存储形式**待确认**），至少能判断"这条向量由哪个模型生成"。
- **模型或维度变更必须显式决策**：是**全量重建索引**，还是**新 Collection / 新索引版本**并存。**不得**在同一个 Collection 内混用不同模型生成的向量。
- **变更流程必须可回滚**，且重建期间旧索引仍可用或明确停用窗口。
- **重建的触发方式（管理端操作 / 运维脚本）、迁移期间的检索行为（双写 / 切流 / 停机）** —— 基线未规定，**待确认**。

## Milvus Collection 与索引管理

### 6.1 Collection 语义要求

基线 §10.1 / §10.4 已确认：Milvus 承载 **Dense + Sparse** 混合检索，稀疏向量由 **Milvus BM25 Function** 生成。

**Collection 必须满足的语义**（**字段名、类型、维度、索引参数基线未规定，全部待确认**）：

| 要素 | 语义要求 |
|---|---|
| 主键 | 稳定且可定位到 Chunk（与 PG 中 Chunk 一一对应） |
| Dense 向量字段 | 维度与 Embedding 模型匹配，**启动时校验** |
| Sparse 向量字段 | 由 **BM25 Function** 输出，**不自行生成稀疏向量** |
| BM25 输入文本字段 | 保存 Chunk 原文（BM25 Function 的输入），**不得**保存摘要代替原文 |
| 可过滤标量字段 | 至少覆盖租户、知识库、文档、版本等过滤维度，且**能表达权限过滤条件** |
| 向量索引参数 | 索引类型与参数**待确认**（不得默认拍板） |

### 6.2 BM25 Function 配置要点

- BM25 Function 在 Milvus 侧由**原始文本**生成稀疏向量，因此：
  - **分词/分词器配置**（语言、分词规则、停用词）是 BM25 效果的关键，**基线未规定** —— **待确认**。
  - 写入时**必须同时写入 BM25 输入文本**；只写 Dense 会导致 Sparse 检索侧无数据。
- BM25 Function 的启用方式（Collection Schema 内声明 / 建表后启用）**待确认**，但结果必须保证：**Milvus 原生 BM25，不在应用层另写一套稀疏检索**。

### 6.3 索引构建与写入

- **写入必须走 Milvus Adapter**，不在业务代码直接用 SDK。
- **写入的幂等性**：同一 Chunk 重复写入不得产生重复向量（用主键 upsert 语义或写入前按主键清理）。具体方式**待确认**，但**结果必须幂等**。
- **写入失败必须可重试**，且重试不产生重复。
- **写入后到可检索之间的延迟**：Milvus 默认最终一致，**写完立即检索可能读不到**。索引流程必须显式处理可见性（等待 / 强制 flush / 或由 Milvus 一致性级别保证）。**所采用的一致性级别与 flush 策略待确认**，但**不允许**在未确认的情况下假设"写完即可见"。
- **Collection 初始化**：Schema 与索引的创建应是**幂等的可重复执行操作**（应用启动或初始化脚本），不能假设 Collection 已存在。

### 6.4 Milvus 异常与重试

- Milvus 调用必须区分**可重试**（连接失败、超时、限流）与**不可重试**（Schema 不匹配、维度不符、鉴权失败）。
- 不可重试错误必须**快速失败并明确报错**，不得靠重试掩盖配置错误。
- 重试必须有上限与退避；不得无限重试。
- **维度不符、Collection 不存在**这类配置类错误，**不得**在重试中"自动建 Collection"绕过校验。

## Dense + BM25 混合检索与 RRF 融合

### 7.1 检索流程

严格按基线 §10.4 的流程实现，顺序不可颠倒：

```text
User Query
  → Query Preprocessing
  → Dense Search（TopK 50）+ BM25 Sparse Search（TopK 50）
  → RRF Fusion（k = 60）→ Fusion TopK 20
  → Permission Recheck（服务端二次权限校验）
  → 最终上下文 TopK 5～10
  → Context Assembly
```

**硬约束**：

- **必须使用 Milvus 原生 Hybrid Search + RRF**，**不引入**独立 Reranker、**不引入** Elasticsearch、**不在应用层手写第二套 BM25**。
- **Dense 与 Sparse 两路 TopK 均为 50，RRF k 为 60，Fusion TopK 为 20**，与已确认参数一致；最终进入上下文的 TopK 为 **5～10**。
- 参数**必须来自配置**（基线 §1.2 允许配置"知识库关联及检索参数"），**不得硬编码在业务逻辑中**；默认值即上表。
- 基线 §10.4 明确"具体参数需要根据真实企业问题集进行评估" —— 调整参数需走评估流程并记录（见 §12.3）。

### 7.2 RRF 说明

- RRF 的 `k = 60` 对应 Milvus `RRFRanker(rank_constant=60)` 的融合常数（**具体参数名与 Milvus 客户端版本需核对**，**待确认**）。
- RRF 是**基于排名**的融合，不依赖两路分数可比 —— 实现**不得**用加权分数相加替代 RRF。
- **融合阶段必须保留来源信息**：Dense 命中、BM25 命中、融合后名次都需可追溯，用于评估与引用生成。

### 7.3 检索前置过滤

- **过滤表达式在检索请求中下发**（Milvus `filter` / expr），过滤维度至少含 `tenant_id` 与 `knowledge_base_id`。
- **过滤条件的构建方是服务端**（基线 §10.5），详见 §8.2。

## RAG 权限隔离与安全

### 8.1 四级隔离边界

| 边界 | 载体 | 要求 |
|---|---|---|
| Tenant | 存储 Key、PG 行、Milvus 标量字段 | **所有**路径都带 `tenant_id`；跨租户一律拒绝 |
| Knowledge Base | PG 行、Milvus 标量字段 | Chunk 归属唯一知识库 |
| Document | PG 行、Milvus 标量字段 | 文档级权限（`document_access_policy`） |
| Chunk | PG 行、Milvus 主键 | 检索结果粒度 |

### 8.2 过滤条件必须服务端构建（红线）

基线 §10.5 的过滤依据：

`tenant_id` / `user_id` / `role` / `department` / `knowledge_base_id` / `document_access_policy`

**硬约束**：

- **不允许 LLM 自行指定或扩大**租户、知识库、文档过滤范围。模型输出中的 `tenant_id` / `kb_id` / `user_id` 等字段**一律视为不可信输入**，不得用于构造过滤条件。
- **不允许仅依赖前端传入的 `knowledge_base_id`**。前端传入值只能作为**待校验的申请意图**，必须与当前可信上下文（`ExecutionContext`）求交集后使用；不可信值**不得**成为过滤条件的唯一来源。
- 过滤条件**只能由服务端依据可信身份构建**，构造点必须在 Harness 侧（Knowledge Retriever），**不得**由 LLM 生成过滤表达式字符串。
- 过滤条件的具体**表达式形态**（如何在 Milvus filter 中表达 `role` / `department` 这类多值与集合语义）—— **待确认**（涉及是否需要预计算可过滤字段）。

### 8.3 检索后二次权限校验（不可省略）

基线 §10.4 的流程图与 §10.5 均明确：**检索完成后仍然需要执行权限复核**。

- **Milvus Metadata Filter 不能代替最终权限校验** —— Filter 只是**前置收敛**，用于减少候选集与降低数据暴露面；它**不是**授权结论。
- 检索返回结果后，必须**执行服务端二次权限校验**：逐条 / 批量校验该 Chunk 的文档是否在当前用户的可见范围内（文档访问策略、角色、部门范围、知识库授权）。
- **二次校验未通过的 Chunk 必须被剔除**，且**不得**进入 Context、Prompt、Checkpoint、AgentEvent、Langfuse Trace。
- 二次校验依赖的权限事实来源（`knowledge.document_access` 与 IAM 角色 / 部门的关系）**待确认**。
- **权限复核放在 Context Assembly 之前**（基线 §10.4 流程顺序），不得颠倒。

### 8.4 敏感数据与可观测性红线

- **未经授权的文档内容不得进入**：Prompt、Checkpoint（Graph State）、AgentEvent、Langfuse Trace、普通日志。
- 检索结果进入 `EnterpriseAgentState.retrieved_documents` 时，**只放已通过二次权限校验的内容**；State 会被 Checkpointer 持久化，**敏感信息风险与 Trace 同级**（基线 §3.3 约束 7）。
- **不记录模型内部思维链**（`AGENTS.md` §4 红线 14）。
- 检索日志与 Trace 中的**查询文本与片段内容按需脱敏**；脱敏策略**待确认**。
- **不得记录未授权文档内容**以"便于排查"为由 —— 排查应使用 Chunk ID / 文档 ID 等标识。

### 8.5 与权限体系的衔接

- RAG 的权限校验**与既有三层权限体系保持一致**，并复用 IAM 的用户 / 角色 / 部门事实来源（`AGENTS.md` §5.1）。
- 知识库访问授权属 **Application Permission** 层（基线 §5.4 第一层："是否允许访问指定知识库"）。
- **知识检索以 Knowledge Tool 形式对外暴露时的关系**（Harness 的 Knowledge Retriever 直调，还是作为 Tool 经 Tool Executor 统一调度），基线 §5.5 同时列出了 `Knowledge Tool` 类型与 Harness 的 `Knowledge Retriever`，**二者关系未完全明确** —— **待确认**（与 `enterprise-tool-security` Skill 待确认清单第 13 项同源）。**在确认前，实现不得让两条路径同时提供可绕过 Executor 的检索入口。**

## RAG 与 Agent Harness 集成

### 9.1 职责分工

| 职责 | 归属 |
|---|---|
| 检索能力实现（构造过滤条件、调用 Milvus、召回、RRF） | **Knowledge Retriever**（Harness） |
| 检索的**发起时机**、节点编排、是否需要继续检索 | **LangGraph Executor**（固定 Graph 的 RAG 节点 / Complex Task 路径） |
| 选哪些片段进入上下文、Token 预算、上下文组装 | **Context Manager**（Harness，基线 §4 的 Knowledge Context 层） |
| 任务 / 运行状态、事件、调度、租约 | **Runtime** |
| 向量库 / 对象存储 / Embedding 调用 | **Integration Layer Adapter** |

**硬约束**：

- **RAG 组件不管理 Session / Task / Run**，**不直接修改 Runtime 状态**，**不 ACK 消息**。
- **RAG 组件不绕过统一 Agent 执行链路**；用户侧检索一律在 LangGraph Executor 内进行。
- **LangGraph Executor 内不自行做权限校验**：过滤条件构建与检索后权限复核由 Knowledge Retriever 负责（边界文档 §2.5 明确）。
- **Context Manager 不做权限判断**，只做选择与预算；**未经二次权限校验的内容不得进入上下文**。
- **不得为知识检索单独新增一条绕过 Tool Executor 的执行路径**（见 §8.5 待确认项）。

### 9.2 上下文组装

- 最终上下文 TopK **5～10**（已确认参数）。
- 进入上下文的片段必须**已通过二次权限校验**。
- **引用可追溯**：基线 Phase 5 验收要求"能够返回可追溯的文档引用" —— 片段需携带文档标题、页码 / 标题路径、文档与版本标识，供生成端构造引用。
- 片段长度与总量需受 **Token 预算**约束（基线 §3.2 最大上下文 Token、§4 Context Policy）；超限时的裁剪策略（重排 / 截断 / 摘要）**待确认**。
- 大体积检索结果**在 State 中保存引用或摘要**（基线 §3.3 约束 2），避免 State 无限增长。

### 9.3 检索参数与配置快照

- 检索参数（TopK、RRF k、过滤策略、知识库关联）属 **ConfigSnapshot** 的组成范围（基线 §12 配置范围含"知识库关联及检索参数"）。
- **运行中的 Task 不因后台配置修改而自动切换参数**（`AGENTS.md` §5.4 / §6.3）。实现上**不得**在检索时读取"最新配置"覆盖当前快照。
- 配置发布后生成不可变快照；新参数对**新 Task** 生效。

## 异步任务与 RAG Worker

### 10.1 RAG Worker 定位

- 基线 §9.3 明确 **RAG Worker Pool** 负责"文档解析、Embedding、索引"，独立 RabbitMQ Queue `rag.queue`，进程入口 `backend/apps/rag_worker`（基线 §18）。
- RAG Worker 是**跨层边界上的宿主进程**：承担 Runtime 职责（领取任务、Lease、Heartbeat、状态更新、ACK），内部装配并调用 Pipeline 处理逻辑。
- **不得**把 Worker 与 Harness / Pipeline 的组合关系描述成 Runtime 反向依赖 Harness（`AGENTS.md` §5.9）。
- **不得**自建一套与 Runtime 重复的任务管理系统：任务状态、Lease、Heartbeat、Fencing Token、Outbox、Scheduler 恢复**全部复用 Runtime**。

### 10.2 复用的 Runtime 能力

| 能力 | 复用方式 |
|---|---|
| 任务分发 | RabbitMQ `rag.queue`，独立 Pool 配置 |
| 状态事实来源 | PostgreSQL（`knowledge` Schema + Runtime 状态） |
| 一致性 | **Outbox Pattern**（基线 §14.1），消费端幂等 |
| 执行权 | Lease + Heartbeat + **Fencing Token**；关键写入校验 token |
| 失败恢复 | Scheduler 扫描 + Recovery 编排（基线 §9.6） |
| 事件（用户在线检索） | 属 **Agent 执行事件**：经 Harness Event Projector → Runtime Event Manager 发布 |
| 事件（入库 Pipeline） | 属 **知识库文档处理状态与结果**：持久化在 `knowledge` Schema，**不是** `runtime.agent_event` |

**两类 RAG 事件必须区分（易混淆点）**：

| 维度 | 文档入库 Pipeline 阶段事件 | 用户在线知识检索事件 |
|---|---|---|
| 触发场景 | 上传后的异步解析 / 切分 / 向量化 / 索引 | 用户提问时的实时检索（LangGraph Executor 的 RAG 节点） |
| 执行主体 | **RAG Worker** | **Harness / Knowledge Retriever** |
| 状态事实来源 | `knowledge.index_task` / `knowledge.knowledge_pipeline_run` | Agent 执行上下文与 Runtime 状态 |
| 事件契约归属 | 知识库域，**基线未定义其事件形态** —— **待确认** | Runtime / Harness 已有设计：Harness 标准化后经 Runtime Event Manager 发布 |

**硬约束**：

- **不新增第五类 Worker Pool**，不新增消息队列，不引入 Celery / Temporal 等新调度框架。
- RAG Worker **不直接写 `runtime.*` 状态表**；Runtime 状态变更经统一状态转换服务。
- **不允许擅自创建新的事件名称、事件表或事件模型**。入库 Pipeline 的阶段状态与结果**记录在 `knowledge` Schema 已有表**中；是否把入库阶段投影为 AgentEvent、以及是否复用基线 §11.1 已确认的 `RETRIEVAL_STARTED` / `RETRIEVAL_COMPLETED` 承载**在线检索**语义 —— **待确认**（基线未标明这两个事件类型适用于哪一类检索）。
- **文档处理任务的状态模型**（与 `knowledge.index_task` / `knowledge.knowledge_pipeline_run` 的关系）—— 基线给了表名但**未给字段与状态机**，**待确认**。
- 是否复用 Session / Task / Run 三层模型，**还是独立的知识库任务模型** —— 基线未明确，**待确认**（与 `agent-runtime-development` Skill 待确认清单第 11 项同源）。

### 10.3 幂等与故障窗口

必须逐条检查（对齐 `agent-runtime-development` Skill 的故障窗口清单）：

| 窗口 | 处理 |
|---|---|
| 文件已存、元数据未落 | 上传接口先写对象后写元数据；元数据与 Outbox 同事务 |
| 元数据已落、消息未投递 | Outbox Publisher 补偿 |
| 消息已发、处理中崩溃 | 重投 + **消费端幂等**（不重复解析、不重复建 Chunk、不重复写向量） |
| Chunk 已写、向量未写 | 以 Chunk 状态为准补偿；不产生孤立向量 |
| 向量已写、状态未更新 | 重投时按主键幂等覆盖，不产生重复向量 |
| Lease 过期、旧 Worker 仍在写 | Fencing Token 拦截关键写入 |
| 旧版本文档重新索引 | **旧版本 Chunk 与向量必须清理**，不得与新版本同时可检索 |

## 文档更新、删除、重建索引

### 11.1 文档生命周期

基线 §10.3 已确认状态集合：

`UPLOADED` → `PARSING` → `PARSED` → `CHUNKING` → `EMBEDDING` → `INDEXING` → `PUBLISHED`

失败与终态：`FAILED`、`DELETED`。

**基线未规定各状态的精确迁移与触发方** —— **待确认**。实现时须遵守：

- **状态迁移集中收口**，不在各处散落 `UPDATE`。
- 状态迁移与对应副作用（写文件、投递任务）的一致性依赖 Outbox。
- `PUBLISHED` 表示"可被检索"；非 `PUBLISHED` 状态的文档**不得**被检索命中（需在过滤条件或状态字段中体现）。
- `DELETED` 的语义（软删 / 硬删）**待确认**，但**无论哪种，都必须联动清理向量**，不得残留可检索数据。

### 11.2 版本与增量索引

基线 §10.3 已确认支持：文档版本管理、Chunk 版本追踪、增量索引、索引失败重试、重新解析、知识库发布和下线。

**规范**：

- **每次重新上传 / 修改文档产生新的 `document_version`**，旧版本保留可追溯。
- **增量索引**的粒度（按文档 / 按版本 / 按 Chunk）—— **待确认**；但**结果要求已确定**：**新版本生效后，旧版本的 Chunk 与向量不得继续被检索命中**。
- **重新索引（重建）**必须幂等：同一版本重复重建结果一致，不产生重复向量。

### 11.3 删除与清理（重点）

删除是**最容易残留旧数据**的路径。必须做到：

1. **逻辑删除**（PG 标记 `DELETED`）与**物理清理**（Milvus 向量、Chunk 行、存储对象）**分离**，清理可失败、可重试、可观测。
2. **删除文档 → 联动删除其全部版本的 Chunk → 联动删除 Milvus 中对应向量**。
3. **不产生孤立数据**：
   - PG 中有 Chunk 行但 Milvus 无对应向量 → 检索不到（安全），但必须被清理任务发现。
   - Milvus 中有向量但 PG 无对应 Chunk → **必须被清理**（否则权限复核无法判定其归属，是安全风险）。
4. **清理任务归属**：基线 §9.3 有 **Maintenance Worker Pool**（任务恢复、超时检测、数据清理）—— 清理应落在 Maintenance Worker，**不新建清理机制**。
5. 清理的**保留期、批量策略与幂等键** —— **待确认**。

## 评估、测试与可观测性

### 12.1 Langfuse

基线 §16.1 已确认 Langfuse 负责"RAG 检索效果"与"评估数据集"。

**记录内容**（受 §8.4 脱敏约束）：

| 类别 | 内容 |
|---|---|
| 检索 Trace | 检索耗时、Dense / BM25 各路耗时、命中数、融合后数量、最终 TopK |
| 召回标识 | Chunk ID、文档 ID、版本 ID（**标识而非内容**） |
| Token | 上下文组装前后的 Token 估算 |
| 模型 | 使用的 Embedding 模型与维度标识 |
| 错误 | 检索失败、权限复核拒绝数、超时 |

**禁止**：明文凭据、未授权文档内容、模型内部思维链。

**Trace 写入方**：沿用项目既定的可观测性接入方式（`infrastructure/observability/`），**不在业务代码里散落 Langfuse SDK 调用**。

### 12.2 监控指标（生产化阶段）

基线 §16.2 已列：Milvus 检索延迟 / 错误率、Ollama Embedding 延迟 / 请求失败率。RAG 侧补充关注（**指标口径待确认**）：

- 检索 P50 / P95 延迟（分路与端到端）。
- Embedding 失败率、批量吞吐。
- 二次权限复核的拒绝率（**安全信号**）。
- RAG Worker 队列积压、索引任务失败率。
- 孤儿向量 / 孤儿 Chunk 数量。

### 12.3 检索效果评估

基线 §10.4 已确认重点指标：**Recall@K、MRR、NDCG、Retrieval Latency、Answer Grounding、Citation Accuracy**。

**规范**：

- **必须有真实企业问题集**（评测集）—— 基线 §10.4 明确"具体参数需要根据真实企业问题集进行评估"。
- **评测集的构建方式、标注规范、规模、更新机制** —— **待确认**。
- **参数变更必须走评估**：调整 TopK / RRF k / BM25 分词配置后，用同一评测集对比 Recall@K / MRR / NDCG，记录结果再决定是否落地。
- **知识库更新后的检索回归**：文档更新 / 删除 / 重建索引后，**必须重跑评测集**，确认新版本生效且旧内容未被误召回（对应基线 §12 的"配置变更不会影响正在运行的 Task"同类要求，以及 Phase 5 验收"文档更新和删除能够同步更新索引"）。
- 第一阶段**不引入独立 Reranker**；若评估显示召回质量不足，**升级路径是引入 Reranker 或调整参数，需先确认**（基线 §1.4 已明确第一阶段不引入）。

## RAG 工程开发规范

1. **先读基线与 `AGENTS.md`** —— 定位 §10 / §13.6 / §13.7 / §15.2 / §16 / §9.3~§9.5 / §12 / §4。
2. **归类组件** —— 本次改动属于上传存储 / 解析 / 切分 / Embedding / 索引 / 检索 / 权限 / Worker / 评估中的哪几部分。
3. **检查现有实现** —— 是否已有可复用的 Adapter、Schema 校验、脱敏器、限流器；确认 Ports 边界。
4. **梳理数据流** —— 从上传到索引、从查询到上下文的完整路径，标出每一处权限校验点与每一处幂等点。
5. **定义接口与数据模型** —— Provider 契约、Parser 契约、Chunk 语义字段、Milvus 过滤维度；**未确认项先落规格再落代码**。
6. **编写测试用例** —— 先失败测试；覆盖权限、幂等、清理、维度校验。
7. **实现最小可用功能** —— 不超出本任务范围，不预留无用抽象。
8. **执行测试** —— 最小充分测试集优先；未跑如实标注。
9. **可观测性自查** —— 脱敏、Trace 内容、指标。
10. **执行代码审查** —— 用 `/code-review`。
11. **更新开发文档** —— 架构相关变更同步 `AGENTS.md` / `docs/architecture/` / `docs/adr/`。

**通用硬约束**：

- **不允许业务代码直接创建 Ollama / Milvus / MinIO SDK 客户端**。
- **不允许绕过 ObjectStorageProvider 写本地文件**。
- **不允许 Milvus Filter 充当最终权限校验**。
- **不允许 LLM 决定检索范围**。
- **不允许未确认项被写成既定设计** —— Collection 字段、索引参数、切分参数、任务状态模型、清理策略等一律先落"待确认"。
- **不允许引入 Elasticsearch、独立 Reranker、额外 MQ / 缓存、Celery / Temporal 等新调度框架**。
- **不允许用 SQLAlchemy `create_all` 改表，不擅自引入 Alembic**；Schema 变更走版本化 SQL 脚本。
- **不允许新增第三方依赖**；确需引入时先说明必要性、替代方案、成本、影响范围，等待确认。

## 开发工作流（按序执行）

1. **读基线与 `AGENTS.md`** —— 定位相关章节。
2. **归类组件** —— 明确本次改动落在哪些 RAG 组件上。
3. **检查现有实现与 Adapter** —— 避免重复实现与重复造轮子。
4. **梳理数据流、权限点、幂等点、故障窗口**。
5. **定义接口与数据模型** —— 语义要求 + 待确认标记。
6. **编写测试用例** —— 先失败测试。
7. **实现最小可用功能**。
8. **执行测试** —— 最小充分测试集；未跑如实写"未跑"。
9. **评估与可观测性自查** —— 参数是否需评估验证；Trace / 日志是否脱敏。
10. **执行代码审查** —— `/code-review`。
11. **更新开发文档** —— `AGENTS.md` / `docs/architecture/` / `docs/adr/`。

## 测试规范

**必测类型**：

| 类型 | 覆盖 |
|---|---|
| 单元测试 | Chunk 切分策略（标题层级 / 段落边界 / 表格 / 长文本重叠）、过滤条件构造、Key 生成、RRF 参数装配、Embedding 维度校验、清理范围计算 |
| 对象存储集成测试 | MinIO / Local 两种 Provider 行为一致、路径穿越被拒、原子写入、幂等写删 |
| 解析集成测试 | MinerU 产物结构保留（标题 / 段落 / 表格 / 图片）、失败与超时处理、重复解析幂等 |
| Embedding 集成测试 | 维度校验、批量部分失败不写入、不可用 / 超时 / 重试上限 |
| Milvus 集成测试 | Dense + Sparse 双路召回、Hybrid Search + RRF 生效、过滤条件生效、写入幂等、删除后不可召回、**写后可见性延迟** |
| 权限安全测试 | 跨租户检索被拒、未授权知识库被拒、**前端传入 kb_id 不可扩大范围**、**LLM 指定过滤范围不被采信**、**二次权限复核剔除未授权 Chunk**、未授权内容不进入 Prompt / State / Trace |
| 幂等与清理测试 | 重复投递不重复解析 / 不重复建 Chunk / 不重复写向量；文档删除后 Chunk 与向量均清理；**孤儿向量被清理**；旧版本重建后旧向量不可召回 |
| Worker 集成测试 | RAG Worker 复用 Runtime 的 Lease / Heartbeat / Fencing Token；旧 Worker 写入被拒；恢复后不重复索引 |
| 端到端 | 上传 → 索引 → 检索 → 引用可追溯；文档更新与删除后索引同步 |

**要求**：

- 优先单元测试；对象存储、Milvus、RabbitMQ 需要集成测试。
- **核心业务逻辑 TDD**。
- 使用**项目已有** Python 测试技术栈（pytest 等）；**不为本 Skill 引入新依赖**。
- 权限与隔离必须覆盖安全测试（越权、参数篡改、身份伪造）（`AGENTS.md` §6.4）。
- **不为"看起来完整"跑全量回归**；跑之前先说明代价并征询；**未跑的用例如实写"未跑"**。

## 与其他 Skills 的协作

本 Skill **只补企业知识库与 RAG 的专项开发规范**，不重复实现下列 Skill 的功能：

| Skill | 关系 |
|---|---|
| `enterprise-architecture` | 架构边界、依赖方向、技术选型裁决。**RAG 设计结论必须过一遍它的边界清单与技术选型约束**（尤其"不得引入 Elasticsearch / 独立 Reranker"）。 |
| `agent-runtime-development` | Runtime 层专项规范。与本 Skill 的交界：**文档处理任务的状态、Lease、Heartbeat、Fencing Token、Outbox、恢复、事件**归 Runtime；**解析、切分、向量化、检索**属 RAG 组件。RAG Worker **复用**该 Skill 定义的 Worker Pool 机制，不另建一套。 |
| `enterprise-tool-security` | 工具与安全专项规范。与本 Skill 的交界：**知识检索以 Knowledge Tool 形式暴露时的权限校验归属**需与 Executor 统一（本 Skill §8.5、§9.1 待确认）；**MCP 返回的文档内容按不可信外部数据处理**；**凭据脱敏**规则一致。 |
| `/grill-me` | 需求澄清 |
| `/grill-with-docs` | 基于文档澄清需求与领域建模 |
| `/to-spec` | 产出技术规格 |
| `/to-tickets` | 拆分实施任务 |
| `/tdd` | 测试驱动开发 |
| `/implement` / `/implement-spec` | 执行实现 |
| `/code-review` | 代码审查 |
| `/diagnosing-bugs` | 故障排查 |

推荐组合：模糊需求 → `/grill-with-docs` → `/to-spec` → `/to-tickets` → 实现时用本 Skill 约束 + `/tdd` → 交付前 `/code-review`。

## 交付前自查清单

- [ ] 组件归属正确：检索在 Harness、Adapter 在 Integration、执行在 RAG Worker、状态在 Runtime。
- [ ] **上传阶段职责已分离**：Application Layer 做上传 API / 鉴权 / 租户上下文 / 文件基础校验；**Document Ingestion Service** 做 Object Key、落对象存储、存初始文档元数据、同事务写 Outbox；**RAG Worker 未承担初始文档元数据落库**。
- [ ] 对象存储写入成功但 PG 事务失败时**有孤儿对象补偿清理路径**，且清理幂等。
- [ ] **未**在业务代码中直接创建 Ollama / Milvus / MinIO SDK 客户端。
- [ ] 原始文件、MinerU 产物、图片、附件、导出文件**全部**经 ObjectStorageProvider；**未**绕过 Provider 写本地文件。
- [ ] Object Key 由服务端生成、含租户维度、防路径穿越；Local Provider 做了根目录限制与原子写。
- [ ] 原始文件与解析产物**分离存储**且可互相追溯；**Milvus 未保存原始 PDF / Word**。
- [ ] 解析产物按**不可信外部数据**处理，经清洗后才进入 Chunk 与 Prompt。
- [ ] Chunk 归属完整：租户 / 知识库 / 文档 / 版本 / 来源信息（页码、标题路径、顺序）；**无孤立 Chunk**。
- [ ] **Chunk 权威源明确**：PG `knowledge.document_chunk` 为原文与业务元数据权威源；Milvus 文本仅为 BM25 索引副本、向量可基于 PG 重建；两者靠稳定 Chunk ID 关联；有效性判断以 PG 文档版本与 Chunk 状态为准。
- [ ] Chunk 字段与 Schema 变更走版本化 SQL；**未**用 `create_all`、**未**引入 Alembic。
- [ ] 切分覆盖标题层级 / 段落边界 / 表格 / 长文本重叠；切分参数来自配置。
- [ ] Embedding 统一走 Adapter；维度启动校验；失败**未**用空向量占位；重试有上限。
- [ ] Embedding 模型 / 维度变更**未**在同一 Collection 混用向量；有显式重建或新索引决策。
- [ ] Milvus Collection 含 Dense 字段、**BM25 Function 生成的** Sparse 字段、BM25 输入原文、可过滤标量字段。
- [ ] 检索使用 **Milvus 原生 Hybrid Search + RRF**；参数 **Dense 50 / BM25 50 / RRF k 60 / Fusion 20 / 上下文 5～10** 来自配置；**未引入** Reranker / Elasticsearch / 应用层自写 BM25。
- [ ] BM25 输入文本与 Chunk 原文一致，未用摘要替代。
- [ ] 过滤条件**由服务端可信上下文构建**；LLM 与前端传入的租户 / 知识库 / 用户范围**未被采信**。
- [ ] **Milvus Filter 只作前置收敛，未被当作最终权限校验**；检索结果**已执行服务端二次权限校验**且在 Context Assembly 之前。
- [ ] 未授权内容**未**进入 Prompt / State / Checkpoint / AgentEvent / Langfuse Trace / 日志；Trace 只记标识不记内容。
- [ ] RAG 组件**未**管理 Session / Task / Run，**未**直接写 Runtime 状态表，**未** ACK 消息。
- [ ] **两类 RAG 事件已区分**：入库 Pipeline 阶段状态与结果记录在 `knowledge` Schema；在线检索走 Harness Event Projector → Runtime Event Manager；**未擅自新增事件名称、事件表或事件模型**。
- [ ] RAG Worker **复用了**现有 Runtime（Worker Pool / Outbox / Lease / Heartbeat / Fencing Token / Scheduler 恢复）；**未**自建任务系统，**未**新增 Worker Pool 类型。
- [ ] 文档更新 / 删除 / 重建索引**幂等**；**旧版本 Chunk 与向量已清理**，**未产生孤儿向量**；清理落在 Maintenance Worker。
- [ ] Milvus 异常区分可重试 / 不可重试；写后可见性延迟已处理。
- [ ] 检索参数调整**经评测集验证**；知识库更新后**已重跑回归**。
- [ ] **未**擅自新增第三方依赖、未引入 Elasticsearch / 独立 Reranker / 新调度框架 / 新基础设施。
- [ ] 所有基线未定义的项（Collection 字段、索引参数、切分参数、任务状态模型、清理策略等）**已标记待确认**，未写成既定设计。
- [ ] 权限 / 篡改 / 幂等 / 清理 / 维度校验测试已写并通过；未跑的如实标注。

## 尚未明确的技术问题（待确认，不得自行拍板）

以下为架构基线未规定、需在实施前由用户决策的点。**确认前按"标记待确认"处理，不写入既定设计**：

### 存储与解析

1. **MinerU 的调用形态** —— 独立服务 HTTP、本地 Python 库还是 CLI 封装；基线只确定"使用 MinerU"，未规定接入方式、超时与并发上限。
2. **Local Storage Provider 的目录布局与启用配置** —— MinIO/Local 的 Key 语义如何保持一致、切换 Provider 时存量对象如何迁移，均未定义。
3. **ResourceManager 的接口形态与生命周期状态集合** —— 用户已确认"管理资源 ID、元数据和生命周期"，但具体资源类型、状态集合与与 `knowledge.document` 的关系未定义。
4. **上传策略** —— 允许的文件类型、单文件大小上限、是否支持增量上传 / 分片，未定义。
5. **解析产物的结构化格式** —— MinerU 输出到何种内部结构（统一中间表示）后才进入 Cleaner / Chunker，该中间表示未定义。
6. **孤儿对象补偿清理的触发方式与策略** —— 对象存储写入成功而 PG 事务失败时的清理由谁触发（Maintenance Worker / 定期扫描 / 上传补偿任务）、保留期与批量策略未定义；实现前需保证清理路径存在且幂等。

### Chunk 与 Schema

7. **`knowledge` Schema 的字段定义** —— 基线 §13.6 只给表名（`document` / `document_version` / `document_chunk` / `index_task` / `knowledge_pipeline_run` / `document_tag` / `document_access`），**未给字段、类型、索引与约束**。
8. **知识库实体缺失** —— 基线 §10.5 的过滤依据包含 `knowledge_base_id`，但 §13.6 **没有知识库主表**；知识库的实体定义、归属与授权关系未定义（**基线覆盖缺口**）。
9. **Chunk 切分参数** —— chunk 长度、重叠比例、按字符 / 按 token、最小长度、表格切分策略的具体取值未定义。
10. **Chunk 的来源信息字段** —— 页码、标题路径、顺序号的具体表达与存储形态未定义。
11. **Chunk ID 的生成规则与稳定性要求** —— PG `knowledge.document_chunk` 与 Milvus 记录靠稳定 Chunk ID 关联，但其生成方式（自增 / 内容派生 / UUID）、跨版本重建时的稳定性与唯一性约束未定义。
12. **文档状态的精确迁移表与触发方** —— 基线 §10.3 给了 9 个状态，未给逐条迁移。
13. **文档版本与 Chunk 版本的关联粒度** —— 增量索引按文档 / 版本 / Chunk 哪一级推进未定义。
14. **`DELETED` 的语义** —— 软删还是硬删；保留期、清理触发方式与批量策略未定义。

### Milvus 与检索

15. **Milvus Collection 的字段清单** —— 字段名、类型、主键策略、Dense 维度未定义。
16. **向量索引类型与参数** —— 索引类型、`nlist` / `nprobe` 等参数未定义。
17. **BM25 Function 配置** —— 分词器、语言、停用词、`k1` / `b` 参数未定义。
18. **Milvus 一致性级别与 flush 策略** —— 写后可检索的可见性保证方式未定义。
19. **分区策略** —— 是否按租户 / 知识库分区未定义。
20. **RRF 的客户端参数映射** —— `k = 60` 对应的具体 Milvus 参数名与客户端版本需核对。
21. **权限过滤的表达方式** —— `role` / `department` / `document_access_policy` 等多值语义在 Milvus filter 中的表达方式，是否需要预计算可过滤字段，未定义。
22. **Embedding 模型变更的迁移策略** —— 全量重建 / 新 Collection 并存 / 双写切流，以及迁移期的检索行为，未定义。
23. **检索结果的引用生成格式** —— 引用需包含哪些字段、如何呈现给用户，未定义。
24. **上下文超限时的裁剪策略** —— 重排、截断或摘要，未定义。
25. **知识检索与 Tool Executor 的关系** —— Knowledge Retriever 直调 vs 作为 Knowledge Tool 经 Executor，基线 §5.5 与 §2.4 并存，**关系未完全明确**（与 `enterprise-tool-security` 待确认第 13 项同源）。

### 任务与 Worker

26. **RAG 任务的状态模型** —— `knowledge.index_task` 与 `knowledge.knowledge_pipeline_run` 的字段、状态机、以及与 Runtime Task / Run 的关系未定义。
27. **RAG Worker 是否复用 Session / Task / Run 三层模型** —— 与 `agent-runtime-development` 待确认第 11 项同源。
28. **RAG 任务的幂等键规则** —— 幂等键由谁生成、作用域如何界定，未定义。
29. **Pipeline 各阶段的失败重试策略** —— 哪些阶段可自动重试、次数上限、退避策略，未定义。
30. **Metadata Enrichment 是否使用 LLM** —— 摘要 / 标签 / 关键词的生成方式与失败是否阻断入库，未定义。
31. **两类 RAG 事件的事件契约** —— 入库 Pipeline 的阶段状态与结果是否投影为 AgentEvent、以及基线 §11.1 的 `RETRIEVAL_STARTED` / `RETRIEVAL_COMPLETED` 是否适用于**在线检索**语义，基线未标明；事件名称、事件表与事件模型**不得擅自新增**（见 §10.2）。

### 评估与可观测性

32. **评测集的构建与标注规范** —— 问题集来源、标注标准、规模与更新机制未定义。
33. **检索效果的目标阈值** —— Recall@K / MRR / NDCG 的验收线未定义。
34. **Trace 与日志的脱敏规则** —— 查询文本与片段内容在 Trace / 日志中的脱敏粒度未定义。
35. **RAG 侧监控指标的口径** —— 指标定义、采集方式与告警阈值未定义。

### 权限

36. **`knowledge.document_access` 的权限表达** —— 与 IAM 角色 / 部门的关联方式、数据范围模型（全部 / 部门 / 自定义）未定义。
37. **知识库授权模型** —— 知识库与租户 / 部门 / 用户组的授权关系未定义（与第 8 项同源）。
38. **二次权限复核的批量与性能策略** —— 逐条校验 / 批量预加载 / 缓存，以及缓存失效方式，未定义。
