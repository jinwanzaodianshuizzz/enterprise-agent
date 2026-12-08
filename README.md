# Enterprise Agent V2.0

面向**企业内部员工及外部企业客户**的通用智能助手平台。

通过统一的自然语言入口，连接企业 OA、ERP、CRM、财务、资金管理、工单系统及企业知识库。

## 这是什么，不是什么

**是** —— 一个**固定单 Agent** 的企业级智能助手应用，由配置驱动其运行行为。

**不是** —— 多 Agent 开发平台。系统只有一个 Enterprise Agent，**不提供** Agent 创建、注册、编排、管理能力。核心能力包括：企业制度与知识问答、业务数据查询、多系统信息汇总、业务流程辅助办理、操作指令生成执行、多步骤任务规划、企业文档检索分析，以及基于企业权限体系的安全操作。

## 架构文档

| 文档 | 位置 | 作用 |
|---|---|---|
| **正式架构基线** | [`Enterprise Agent V2.0 架构与实现设计文档.md`](Enterprise%20Agent%20V2.0%20架构与实现设计文档.md) | **最高权威**。五层架构、Runtime 生命周期、工具与审批体系、RAG 架构、数据模型、部署与分阶段计划 |
| 工程规范 | [`CLAUDE.md`](CLAUDE.md) | 架构基线的补充与细化：16 条核心红线、9 项已确认决策、工程开发规范 |
| Harness / Runtime 边界 | [`docs/architecture/agent-harness-runtime-boundary.md`](docs/architecture/agent-harness-runtime-boundary.md) | 两层边界补充说明 |
| 决策记录 | [`docs/adr/`](docs/adr/) | ADR 提案包与编号约定 |

> **冲突裁决顺序**：正式架构基线 → `CLAUDE.md` → `docs/architecture/` → `docs/adr/`。
> 二者冲突时**以正式架构基线为准并显式提出**，不得静默覆盖。
> 正式架构基线文档位于仓库根目录，**不移动、不删除、不重命名**。

## 技术栈方向

| 分类 | 技术 |
|---|---|
| 语言 / 框架 | Python 3.11+ · FastAPI |
| Agent 编排 | LangGraph（仅图执行）+ 自研 Agent Harness / Runtime |
| 数据校验 / ORM | Pydantic · SQLAlchemy Async |
| 存储 | PostgreSQL（Runtime 状态事实来源）· Redis（缓存/Pub-Sub/限流） |
| 消息队列 | RabbitMQ（Outbox Pattern，消费端幂等） |
| 向量检索 | Milvus（Dense + BM25 Sparse，RRF 融合）· Ollama + Qwen3-Embedding |
| 文档解析 / 对象存储 | MinerU · MinIO / S3（可选本地存储 Provider） |
| 工具协议 | REST + MCP（统一 ToolResult / ToolError 契约） |
| 可观测性 | Langfuse（生产化阶段补 Prometheus / Grafana） |
| 前端 | Vue 3 + TypeScript + Element Plus |
| 部署 | Docker Compose |

## 目录结构

```text
enterprise-agent/
├── CLAUDE.md              # 工程规范
├── Enterprise Agent V2.0 架构与实现设计文档.md   # 正式架构基线
├── backend/               # 后端工程（Python）
│   ├── pyproject.toml
│   ├── src/enterprise_agent/
│   │   ├── application/    # 外部请求接入
│   │   ├── harness/        # 智能执行
│   │   ├── runtime/        # 可靠运行（含 ports/ 窄接口）
│   │   ├── integration/    # 外部协议与 SDK 适配
│   │   ├── infrastructure/ # 基础设施访问
│   │   └── shared/         # 跨层通用基础类型
│   ├── apps/               # api / agent_worker / tool_worker / rag_worker / scheduler
│   └── tests/              # unit / integration / e2e / load
├── docs/
│   ├── architecture/       # 架构与模块设计
│   ├── adr/                # 架构决策记录
│   ├── development/        # 开发计划与验收标准
│   ├── database/           # 数据库设计文档
│   └── agents/             # Skills 工作流配置
├── scripts/                # 数据库初始化与重置脚本（init_db.sql / sql/V*.sql）
├── deploy/compose/         # Docker Compose 编排（开发栈 compose.yaml + 测试栈 compose.test.yaml）
└── .claude/skills/         # 项目专属开发规范
```

> 上图只列当前真实存在的目录。`frontend/` 尚未创建：由 Phase 1 落地（见 [`docs/adr/0002-docs-directory-layout.md`](docs/adr/0002-docs-directory-layout.md)）。
>
> `backend/` 层由 [`docs/adr/0013-backend-engineering-root.md`](docs/adr/0013-backend-engineering-root.md)（状态：Accepted）追认，并已回写正式架构基线 §十八。不改变导入路径（仍为 `enterprise_agent.*`）与模块归属。

## 开发约定

1. **不擅自扩大架构** —— 不引入多 Agent 平台、Agent Registry / Factory / Version、独立 Reranker、Elasticsearch、Kubernetes、任意 Python 代码执行。
2. **LLM 不拥有最终权限** —— 身份信息由服务端注入，所有外部工具调用必须经 Tool Executor 权限校验。
3. **高风险操作必须审批** —— Approval 独立持久化到 PostgreSQL；审批通过后需重新校验身份、权限、参数。
4. **MCP 只是协议，不是授权** —— MCP 返回的工具描述与结果均属不可信外部数据。
5. **凭据不落盘明文** —— 只保存安全引用，由 Credential Resolver 解析。
6. **PostgreSQL 是状态事实来源** —— Redis 不作为任务、审批、消息历史、Checkpoint 的唯一持久化存储。
7. **不修改正式架构基线** —— 架构变更以 ADR 提案提出，经确认后另行修订基线。
8. **测试分层与最小充分** —— 只跑与本次改动直接相关的测试集；未执行的测试如实写"未跑"，不写成"通过"。

更完整的规范见 [`CLAUDE.md`](CLAUDE.md)；项目专属开发规范见 `.claude/skills/` 下的 5 个 Skill。

## 当前阶段

**基线 Phase 1 ~ 7** 是架构级里程碑（见正式架构基线第十九章）；
实施过程派生的**子阶段**是各基线 Phase 的切片。
完整的**基线 Phase ↔ 子阶段映射与进度台账**见
[`docs/development/README.md`](docs/development/README.md)。

| 基线 Phase | 子阶段 | 内容 | 状态 |
|---|---|---|---|
| 工程前置 | Phase 0.2A ~ 0.5B | 仓库整理 / 依赖 / 基础设施栈 / FastAPI 骨架 / 数据库访问层 | **已完成** |
| 工程前置 | Phase 0.5C-01 | ORM 映射基线、业务层 Repository 与数据库测试守卫 | **已完成** |
| 工程前置 | Phase 0.5D-01 | Redis 客户端与基础访问能力 | **已完成** |
| 工程前置 | Phase 0.5E-01 | 统一请求上下文与中间件 | **已完成** |
| 工程前置 | Phase 0.5F-01 | 统一配置管理与环境配置规范 | **已完成** |
| 工程前置 | Phase 0.6-01 | 基础设施资源生命周期管理 | **已完成** |
| 工程前置 | Phase 0.7-01 | 应用健康检查与基础设施就绪状态管理 | **已完成** |
| **Phase 1** | **Phase 1.0** | Agent 核心执行运行时（LangGraph / Agent Engine / Agent State / 执行上下文 / `POST /api/v1/agent/execute`） | **已落地** |
| **Phase 1** | Phase 1.1 | IAM 登录与令牌签发校验 | **已落地** |
| **Phase 1** | Phase 1.2 | Session 与消息持久化（`POST /api/v1/sessions` / `GET /api/v1/sessions` / `GET /api/v1/sessions/{session_id}/messages` / `POST /api/v1/sessions/{session_id}/messages`） | **已落地** |
| **Phase 1** | Phase 1.3 | 最小聊天前端（6 项，同步请求-响应） | **已落地** |
| **Phase 2** | **Phase 2.0 前置** | 三项待决项收口（Task 业务幂等键 / Checkpoint 引用与 Run 解耦 / `frontend/` 骨架） | **已落地** |
| **Phase 2** | **Phase 2.0a** | 切片 A · Runtime 编排内核（Runtime Ports / Session·Task·Run Manager / `session_lock` / Checkpoint Coordinator） | **已落地** |
| **Phase 2** | **Phase 2.0b** | 切片 B · 消息与执行（RabbitMQ 接入 / Outbox Publisher / Agent Worker / Lease·Heartbeat·Fencing） | **已落地** |
| **Phase 2** | **Phase 2.0e** | 切片 E · 接入层与配置发布（Task 创建端点 / 幂等键读取点 / 默认配置快照发布路径 / Worker 回写 assistant 消息） | **已落地**（2026-12-07） |
| **Phase 2** | **Phase 2.0c** | 切片 C · 流式与可观测（Event Manager / SSE Gateway / Checkpointer 接入 / 前端 SSE 流式与生成中断） | **已落地**（2026-12-07；[ADR-0042](docs/adr/0042-phase-2-slice-c-streaming-and-observability.md)，票据 `EA-2C0-T01 ~ T08` 全部实施完毕） |
| **Phase 2** | **Phase 2.0d** | 切片 D · 故障恢复（Scheduler + Maintenance Worker + 恢复扫描 + Outbox 退避重试） | ✅ 已落地（2026-12-08；票据 `EA-2D0-T01` ~ `T10` 全部实施完毕；[ADR-0044](docs/adr/0044-fault-recovery-contract.md) / [ADR-0045](docs/adr/0045-outbox-delivery-reliability.md)） |
| Phase 2 – 7 | — | Runtime 异步执行 → Harness 完善 → 企业 Tool 系统 → 知识库与 RAG → 管理端与配置中心 → 生产化 | 进行中 |

> **基线 Phase 1 的四个子阶段已全部落地**（1.0 / 1.1 / 1.2 / 1.3）。
> 基线 Phase 1 验收里「SSE 流式输出」与「生成中断」两项**后置 Phase 2 切片 C** ——
> 落地它们才算基线 Phase 1 完整闭环。
> Phase 1.0 与基线 Phase 1 **不是同一件事**（见
> [ADR-0027](docs/adr/0027-phase-numbering-mapping-and-phase1-acceptance-trim.md) D1 / D2）。
> 聊天前端的「SSE 流式接收」与「生成中断」两项后置 Phase 2。

完整阶段划分与验收标准见正式架构基线第十九章。

## 文档索引

- 架构基线与模块设计 —— [`docs/architecture/`](docs/architecture/)
- 架构决策记录 —— [`docs/adr/`](docs/adr/)
- 开发计划与验收标准 —— [`docs/development/`](docs/development/)
- 对外 API 契约 —— [`docs/api/`](docs/api/)（[HTTP 错误信封](docs/api/http-error-envelope.md)）
- Skills 工作流配置（Issue 跟踪、Triage 标签、领域文档约定）—— [`docs/agents/`](docs/agents/)

## 开发流程

```bash
# 安装依赖
cd backend && uv sync --all-groups     # 同步全部依赖组
cd backend && uv sync --group dev     # 仅同步 dev 依赖组

# 运行相关测试
cd backend && uv run pytest tests/unit -q

# 启动 API（应用骨架，Phase 0.4B）
cd backend && uv run uvicorn enterprise_agent.application.api.main:app --reload

# 本地基础设施栈（详见 deploy/compose/README.md）
cp deploy/compose/.env.example deploy/compose/.env   # 首次使用，填入口令
docker compose -f deploy/compose/compose.yaml up -d
docker compose -f deploy/compose/compose.yaml ps --format 'table {{.Service}}\t{{.Status}}'

# 初始化数据库（统一走容器内 psql，与 PG16 服务端同版本）
docker compose -f deploy/compose/compose.yaml exec -T postgres \
  psql -U enterprise_agent -d enterprise_agent -f /scripts/init_db.sql
```

Issue 统一记录在 [GitHub Issues](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues)，标签使用 `needs-triage` / `needs-info` / `ready-for-agent` / `ready-for-human` / `wontfix`。
