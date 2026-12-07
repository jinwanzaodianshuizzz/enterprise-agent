-- =====================================================================
-- init_db.sql —— Enterprise Agent 数据库初始化入口
--
-- 职责（ADR-0015 默认项 8）：
--   1. 建库检查（当前库必须已存在，且不得是模板库）
--   2. 建 5 个 Schema
--   3. 按序 \i 引入版本化脚本 scripts/sql/VNNNN__*.sql
--
-- 执行方式（psql 客户端，元命令 \ir 不被其它执行器识别）：
--   docker compose -f deploy/compose/compose.yaml exec -T postgres \
--     psql -U enterprise_agent -d enterprise_agent -f /scripts/init_db.sql
-- （scripts/ 已只读挂载到 postgres 容器的 /scripts。推荐用容器内自带的
--   psql：与服务端 PG16 同镜像同版本，且宿主机 psql 版本不确定 —— 本机
--   是 Homebrew 的 PG12 psql，不同源。）
--
-- 不得把本脚本当作普通 SQL 交给 SQLAlchemy 或其他 SQL 执行器 ——
--   \ir 是 psql 客户端元命令，非 psql 客户端会静默跳过被引入的版本化脚本。
--
-- 幂等：可重复执行。Schema / 表 / 索引均 IF NOT EXISTS，
--       版本化脚本内的循环 FK 回填用 DO 块做存在性判断。
--
-- 依赖：PostgreSQL 12+（\echo / \set / \ir / DO 块 / num_nonnulls 均可用；
--       DDL 本身未使用 PG 15+ 的 NULLS NOT DISTINCT 等特性）。
-- =====================================================================

\set ON_ERROR_STOP on

-- ---------------------------------------------------------------------
-- 步骤 1 · 建库检查
-- 库本身不由本脚本创建（避免误删既有数据）；本脚本只在既有库内建对象。
-- ---------------------------------------------------------------------
\echo '>>> [1/3] 建库检查'

SELECT current_database() AS current_database,
       current_user    AS current_user,
       version()      AS server_version;

-- 拒绝在 template0 / template1 上建对象（模板库不是可用目标库）
DO $$
BEGIN
  IF current_database() IN ('template0', 'template1') THEN
    RAISE EXCEPTION '不能在模板库 % 上初始化', current_database();
  END IF;
END $$;

-- ---------------------------------------------------------------------
-- 步骤 2 · 建 Schema
-- 5 个 Schema 与基线 §13.2 ~ §13.6 的划分一致。
-- ---------------------------------------------------------------------
\echo '>>> [2/3] 创建 Schema'

CREATE SCHEMA IF NOT EXISTS iam;
CREATE SCHEMA IF NOT EXISTS app;
CREATE SCHEMA IF NOT EXISTS runtime;
CREATE SCHEMA IF NOT EXISTS approval;
CREATE SCHEMA IF NOT EXISTS knowledge;

COMMENT ON SCHEMA iam        IS '身份与访问管理：租户、用户、角色、权限（基线 §13.2）';
COMMENT ON SCHEMA app        IS '配置事实来源：Agent / 模型 / Prompt / 工具 / 知识库配置（基线 §13.3）';
COMMENT ON SCHEMA runtime    IS '执行运行时：Session / Task / Run / Event / Worker / Outbox（基线 §13.4）';
COMMENT ON SCHEMA approval   IS '审批域：审批请求 / 记录 / 策略 / 事件（基线 §13.5）';
COMMENT ON SCHEMA knowledge  IS '知识域：文档 / 版本 / 切片 / 索引任务 / 访问权限（基线 §13.6）';

-- ---------------------------------------------------------------------
-- 步骤 3 · 引入版本化脚本
-- 按版本号升序引入。新增迁移时追加 V0005__*.sql 并在此处追加一行 \ir。
-- （V0002 已被 Phase 2.0 前置占用 —— 见 ADR-0035 D7；
--   V0003 已被 Phase 2.0b 切片 B 占用 —— 见 ADR-0034 D5；
--   V0004 已被 Phase 2.0c 切片 C 占用 —— 见 ADR-0042 D11；
--   V0005 已被 Phase 2.0d 切片 D 占用 —— 见 ADR-0045 / ADR-0044。）
-- ---------------------------------------------------------------------
\echo '>>> [3/3] 引入版本化脚本'

-- \ir 的路径相对于**本脚本所在目录**解析（\i 才是相对于当前工作目录），
-- 因此本脚本从任意工作目录执行都能正确定位版本化脚本：
--   docker compose -f deploy/compose/compose.yaml exec -T postgres \
--     psql -U enterprise_agent -d enterprise_agent -f /scripts/init_db.sql
-- （走容器入口时脚本位于 /scripts/，\ir 解析为 /scripts/sql/V0001__*.sql。）
\ir sql/V0001__initial_schema.sql
\ir sql/V0002__runtime_data_layer.sql
\ir sql/V0003__outbox_event_idempotency_and_contract.sql
-- Phase 2.0c 切片 C：Checkpointer 的**独立 Schema**（只建空 Schema，
-- 内部表由上游 `.setup()` 建 —— ADR-0042 D11）。
\ir sql/V0004__checkpointer_schema.sql
-- Phase 2.0d 切片 D：Outbox 投递退避重试（RETRYING 状态 + next_attempt_at 列）
-- + 恢复请求事件类型（TASK_RECOVERY_REQUESTED）—— ADR-0045 / ADR-0044。
\ir sql/V0005__outbox_retry_and_recovery_event.sql

-- =====================================================================
-- 说明：
--
-- 1. LangGraph Checkpointer 的表 **不在本脚本范围内**。
--    Checkpointer 使用独立 Schema，由 LangGraph 自行创建和维护；
--    本仓库不建、不改其内部表结构（ADR-0015 默认项 9；基线 §13.1、§13.8）。
--
-- 2. app.skill_definition **有意缺省** —— 该表按 ADR-0017 六 延后至
--    Phase 4 随业务 Tool 系统与 Skill 体系一并落地，届时通过新的版本化
--    脚本增量补建，不修改本脚本。
--    当前落库 42 张（设计文档 43 张减去这一张）。
--
-- 3. 本脚本不含任何种子数据。iam.permission 的权限码目录在设计与 ADR 中
--    未给出具体清单，故不在此臆造 —— 后续由业务侧种子脚本按实际能力开通
--    清单写入。
--
-- 4. 开发期破坏性重置见 scripts/dev_reset_db.sql（与本脚本分离）。
-- =====================================================================
