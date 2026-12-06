-- =====================================================================
-- dev_reset_db.sql —— 开发期破坏性重置
--
-- 用途：把 iam / app / runtime / approval / knowledge 五个 Schema 全部
--       DROP 后重建，得到与 scripts/init_db.sql 一致的干净初始状态。
--
-- ⚠ 破坏性：所有业务数据丢失。仅供本地开发环境使用。
--   严禁在生产 / 预发环境执行。
--
-- 执行方式（psql 客户端；推荐用容器内自带的 psql，与 PG16 服务端同版本）：
--   docker compose -f deploy/compose/compose.yaml exec -T postgres \
--     psql -U enterprise_agent -d enterprise_agent -f /scripts/dev_reset_db.sql
-- （scripts/ 已只读挂载到 postgres 容器的 /scripts；宿主机 psql 版本
--   不确定，且非 psql 执行器会静默跳过 \ir 引入的版本化脚本。）
--
-- 与 scripts/init_db.sql 的关系（ADR-0015 默认项 8）：
--   init_db.sql 是幂等入口（日常使用）；
--   dev_reset_db.sql 是破坏性重置（开发期专用），两者分离。
--
-- 说明：LangGraph Checkpointer 的表不在本脚本范围内 —— Checkpointer
--       使用独立 Schema，由 LangGraph 自行管理，本仓库不建不改
--       （ADR-0015 默认项 9；基线 §13.1、§13.8）。如需一并清空
--       Checkpointer 数据，由其所属 Schema 的负责人另行处理。
-- =====================================================================

\set ON_ERROR_STOP on

\echo '>>> [1/4] 环境检查'

DO $$
BEGIN
  IF current_database() IN ('template0', 'template1', 'postgres') THEN
    RAISE EXCEPTION
      '拒绝在库 % 上执行破坏性重置。请显式指定目标开发库：docker compose -f deploy/compose/compose.yaml exec -T postgres psql -U <user> -d <your_dev_db> -f /scripts/dev_reset_db.sql',
      current_database();
  END IF;
END $$;

SELECT current_database() AS will_reset_database,
       current_user      AS connected_user;

-- ---------------------------------------------------------------------
-- [2/4] 删除 5 个 Schema（连同其中全部表、索引、序列、约束）
-- ---------------------------------------------------------------------
\echo '>>> [2/4] DROP SCHEMA ... CASCADE'

DROP SCHEMA IF EXISTS iam       CASCADE;
DROP SCHEMA IF EXISTS app       CASCADE;
DROP SCHEMA IF EXISTS runtime   CASCADE;
DROP SCHEMA IF EXISTS approval  CASCADE;
DROP SCHEMA IF EXISTS knowledge CASCADE;

-- ---------------------------------------------------------------------
-- [3/4] 重建 Schema
-- ---------------------------------------------------------------------
\echo '>>> [3/4] 重建 Schema'

CREATE SCHEMA iam;
CREATE SCHEMA app;
CREATE SCHEMA runtime;
CREATE SCHEMA approval;
CREATE SCHEMA knowledge;

COMMENT ON SCHEMA iam        IS '身份与访问管理：租户、用户、角色、权限（基线 §13.2）';
COMMENT ON SCHEMA app        IS '配置事实来源：Agent / 模型 / Prompt / 工具 / 知识库配置（基线 §13.3）';
COMMENT ON SCHEMA runtime    IS '执行运行时：Session / Task / Run / Event / Worker / Outbox（基线 §13.4）';
COMMENT ON SCHEMA approval   IS '审批域：审批请求 / 记录 / 策略 / 事件（基线 §13.5）';
COMMENT ON SCHEMA knowledge  IS '知识域：文档 / 版本 / 切片 / 索引任务 / 访问权限（基线 §13.6）';

-- ---------------------------------------------------------------------
-- [4/4] 重新引入版本化脚本
-- ---------------------------------------------------------------------
\echo '>>> [4/4] 重建初始结构'

-- \ir 的路径相对于**本脚本所在目录**解析（\i 才是相对于当前工作目录），
-- 因此本脚本从任意工作目录执行都能正确定位版本化脚本：
--   docker compose -f deploy/compose/compose.yaml exec -T postgres \
--     psql -U enterprise_agent -d enterprise_agent -f /scripts/dev_reset_db.sql
\ir sql/V0001__initial_schema.sql
\ir sql/V0002__runtime_data_layer.sql


\echo '>>> 重置完成：42 张表已重建（app.skill_definition 有意缺省，延后至 Phase 4）'
