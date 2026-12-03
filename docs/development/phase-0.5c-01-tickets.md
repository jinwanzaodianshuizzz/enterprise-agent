# Phase 0.5C-01 · Ticket 拆分索引

本页是 **Phase 0.5C-01 拆分结果的仓库内索引**。

- **权威来源是 GitHub Issues** —— 每张票的完整正文、验收标准、讨论记录都在
  父票 [`#7`](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/7)
  的子票里。本页**不复制**票面内容，只提供：内部编号 ↔ Issue 号对照、
  依赖边、实施顺序映射、以及代码注释里的编号约定。
- **规格来源** 是
  [`phase-0.5c-01-orm-mapping-and-repository.md`](./phase-0.5c-01-orm-mapping-and-repository.md)
  （下称「规格」），其「实施顺序」章节是 8 个**步骤**，与本页的 10 张**票**不是
  一一对应 —— 对应关系见下文「实施顺序 ↔ Ticket 映射」。

---

## 一、票一览

内部编号 `EA-05C01-Txx` 用于代码注释与提交信息；Issue 号用于跟踪与讨论。

| 内部编号 | Issue | 标题 | 依赖（Blocked by） | 实现状态 |
|---|---|---|---|---|
| `EA-05C01-T01` | [#17](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/17) | ORM 映射基线：声明式 Base、公共列 Mixin 与约束命名辅助 | 无（可立即开始） | **已实现并关票**（`7786e06`） |
| `EA-05C01-T02` | [#18](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/18) | 首批 13 张表 ORM 模型映射（Runtime 8 + IAM 2 + 配置 3） | #17 | **已实现并关票**（`7786e06`） |
| `EA-05C01-T03` | [#19](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/19) | SQLAlchemy Async 引擎级测试夹具（快路径 + 独立库路径） | 无（可立即开始） | **已实现并关票**（`7786e06`） |
| `EA-05C01-T04` | [#20](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/20) | ORM ↔ DDL 一致性守卫 | #18、#19 | **已实现并关票**（`7786e06`） |
| `EA-05C01-T05` | [#21](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/21) | Runtime Repository：核心链路（session / task / run / event） | #18、#19 | **已实现并关票**（`7786e06`） |
| `EA-05C01-T06` | [#22](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/22) | Runtime Repository：Worker 与投递（worker / worker_lease / checkpoint_ref / outbox） | #18、#19 | **已实现并关票**（`7786e06`） |
| `EA-05C01-T07` | [#23](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/23) | IAM Repository（tenant / user，Application Layer） | #18、#19 | **已实现并关票**（`7786e06`） |
| `EA-05C01-T08` | [#24](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/24) | 会话获取路径（API 依赖注入 + 组合层装配辅助） | #17 | **已实现并关票**（`7786e06`） |
| `EA-05C01-T09` | [#25](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/25) | 架构守卫扩展：驱动直连与层级违规的 ast 判定 | #17、#18 | **已实现并关票**（`7786e06`） |
| `EA-05C01-T10` | [#26](https://github.com/jinwanzaodianshuizzz/enterprise-agent/issues/26) | 文档与 ADR-0023 同步 | #17 ~ #25 全部 | **已实现并关票**（`7786e06`） |

> 「实现状态」记录**仓库工作区**的实际进度，与 Issue 的 open/closed 状态**独立** ——
> 票的关闭由项目负责人决定，不由实现者代办。
>
> **全部 10 张票已于 2026-12-04 由项目负责人决定关票**（含父票 #7），
> 每票均已附「关票说明」评论（落地文件 / 提交 / 验收结果）。

---

## 二、依赖图

```text
#17 (T01 ORM 基线) ─┬─→ #18 (T02 模型映射) ─┬─→ #20 (T04 一致性守卫) ─┐
                    │                       ├─→ #21 (T05 Repo 核心)   │
                    │                       ├─→ #22 (T06 Repo 投递)   ├─→ #26 (T10 文档)
                    │                       └─→ #23 (T07 Repo IAM)    │
                    │                                                 │
                    └─→ #24 (T08 会话路径) ──────────────────────────┤
                    │                                                 │
#19 (T03 测试夹具) ─┴─→ #20 / #21 / #22 / #23 ──────────────────────┤
                                                              #25 (T09 架构守卫)
```

**可立即开始**：`#17`、`#19`（无前置）。
**下一步**：`#18`（依赖 #17）、`#24`（依赖 #17）、`#25`（依赖 #17 + #18）。

---

## 三、实施顺序 ↔ Ticket 映射

规格「实施顺序」8 步与票的对应：

| 规格步骤 | 内容 | 对应票 |
|---|---|---|
| 1 | ORM 映射基线 | #17 |
| 2 | 首批模型映射（13 张） | #18 |
| 3 | 业务层 Repository | #21、#22、#23 |
| 4 | 会话获取路径 | #24 |
| 5 | 测试夹具扩展 | #19 |
| 6 | 一致性守卫 | #20 |
| 7 | 架构守卫扩展 | #25 |
| 8 | 文档同步 | #26 |

规格给出的顺序理由（原文）：守卫（第 6 步）依赖模型（第 2 步）与夹具（第 5 步）；
Repository（第 3 步）依赖模型；夹具的快路径验证（第 5 步）若失败会触发 D12 的
退回分支，必须在 Repository 大量落地**之前**确认。

---

## 四、代码中的编号约定

代码注释里出现的 `Phase 0.5C-01 · EA-05C01-Txx`，按本页对照即可定位到 Issue：

| 位置 | 编号 | 对应 Issue |
|---|---|---|
| `backend/src/enterprise_agent/infrastructure/database/orm.py` | `EA-05C01-T01` | #17 |
| `backend/tests/unit/test_orm_base.py` | `EA-05C01-T01` | #17 |
| `backend/tests/unit/test_orm_models.py` | `EA-05C01-T02` | #18 |
| `backend/tests/unit/test_orm_models.py`（真实库守卫说明处） | `EA-05C01-T04` | #20 |

约定：

- 新增代码若服务于某张票，在模块或文件顶部 docstring 标注
  `（Phase 0.5C-01 · EA-05C01-Txx）`；
- 提交信息引用 **Issue 号**（`#18`），内部编号仅用于代码内追溯；
- 票面内容变更以 **GitHub Issue 为准** —— 本页只同步编号、依赖与状态。

---

## 五、裁决留痕

规格与工单冲突时的裁决记录，落在此处以免「只在对话里说过」：

| 编号 | 冲突 | 裁决 | 留痕位置 |
|---|---|---|---|
| `EA-05C01-T01` | 规格 D2 / D11 称「公共列 Mixin」，实现中 `CommonColumnsMixin` 实为「标识列 Mixin」（只含 `id`） | 沿用 T01 已落地命名，不改名（改名波及 T01 产物与测试）；语义在 `orm.py` docstring 中澄清 | `orm.py` · `CommonColumnsMixin` |
| `EA-05C01-T02` | 工单 #18 第 8 条「DDL 无 `updated_at` 的 6 张表**只混** `CommonColumnsMixin`」与 DDL 事实（13 张表**全部**有 `created_at`）及规格 D13「列集合完全一致」冲突 | 拆出 `CreatedAtMixin`（仅 `created_at`），`TimestampedMixin` 继承并追加 `updated_at`；那 6 张表改混 `CommonColumnsMixin + CreatedAtMixin` | `orm.py` · `CreatedAtMixin` ·「裁决记录」段；待 ADR-0023 收录 |
