-- =====================================================================
-- V0002__runtime_data_layer.sql —— Runtime 数据层收口（Task 幂等键 + Checkpoint 解耦）
--
-- 依据：docs/adr/0035-task-level-idempotency-key.md（Task 级业务幂等键）
--       docs/adr/0036-checkpoint-reference-run-decoupling.md（Checkpoint 引用与 Run 解耦）
--       docs/development/phase-2.0-prep-deferred-items.md（Phase 2.0 前置规格）
--       CLAUDE.md §6.2（版本化 SQL 脚本；不使用 SQLAlchemy create_all）
--
-- 范围（两项变更，同属「Runtime 数据层收口」）：
--
--   ① runtime.agent_task 新增 idempotency_key 列 + 唯一约束
--      （ADR-0035 D1 / D5）—— 幂等键作用域为 (tenant_id, idempotency_key)；
--      列可空，PostgreSQL 唯一约束视多个 NULL 互不相同，故「无幂等键的
--      Task」不参与去重。
--
--   ② runtime.execution_checkpoint_ref 与 Run 解耦（ADR-0036 D1 / D7）
--      —— 引用行去掉 run_id，Run 关系移到新表
--         runtime.execution_checkpoint_run_ref。
--
-- 连带影响：DDL 表数 41 → 42；设计文档表数 42 → 43；
--           ORM 映射表数 14 → 15（关联表）。
--
-- 版本号占用：本脚本占用 V0002；切片 B 原计划的 outbox_event 变更顺延为
--           V0003（ADR-0035 D7）—— 版本号连续、不复用、不跳号。
--
-- 执行方式：psql -f scripts/init_db.sql（入口脚本用 \ir 引入本文件）。
--       不得作为普通 SQL 交给 SQLAlchemy 执行（\ir 是 psql 元命令）。
--
-- 幂等性：全部语句可重复执行 —— 建表用 IF NOT EXISTS；加列用
--       ADD COLUMN IF NOT EXISTS；删列 / 删约束用 IF EXISTS；
--       加唯一约束用 DO 块做存在性判断；回填用 ON CONFLICT DO NOTHING。
--
-- 本脚本不创建、不修改 LangGraph Checkpointer 的任何表 —— Checkpointer Schema 由
--       Checkpointer 自行管理（ADR-0015 默认项 9；基线 §13.1、§13.8）。
-- =====================================================================

BEGIN;

-- ---------------------------------------------------------------------
-- 1 · Checkpoint 引用与 Run 解耦（ADR-0036 D1）
--
-- 关联表承担「哪个 Run 用了哪个 checkpoint」的多对多关系：
--   · 一个 checkpoint 可被多个 Run 引用（重试 / 恢复）；
--   · 一个 Run 可引用多个 checkpoint（一次执行的多个节点写入）。
--
-- 唯一约束 (checkpoint_ref_id, run_id) 保证同一对关系不重复登记。
-- 不冗余 tenant_id —— 租户归属经引用行可达，冗余只会带来
-- 「两份租户不一致」的新可能（ADR-0036 D3）。
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS runtime.execution_checkpoint_run_ref (
    id uuid NOT NULL,
    checkpoint_ref_id uuid NOT NULL,
    run_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT execution_checkpoint_run_ref_pkey PRIMARY KEY (id),
    CONSTRAINT execution_checkpoint_run_ref_checkpoint_ref_id_run_id_key UNIQUE (checkpoint_ref_id, run_id),
    CONSTRAINT execution_checkpoint_run_ref_checkpoint_ref_id_fkey FOREIGN KEY (checkpoint_ref_id) REFERENCES runtime.execution_checkpoint_ref (id) ON DELETE RESTRICT,
    CONSTRAINT execution_checkpoint_run_ref_run_id_fkey FOREIGN KEY (run_id) REFERENCES runtime.agent_run (id) ON DELETE RESTRICT
);

-- ---------------------------------------------------------------------
-- 2 · 既有引用行回填关联表（ADR-0036 D7）
--
-- 必须在删 run_id 列**之前**做 —— 回填的数据源就是那一列。
-- 「不是可选步骤」：既有引用行若不回填，它们会失去 Run 归属，
-- 恢复流程按 Run 找引用时就会漏掉历史引用。
--
-- ON CONFLICT DO NOTHING 保证重复执行不产生重复行。
--
-- **整段包在 DO 块里并先判断列是否存在** —— 前向兼容：`run_id` 列被本脚本
-- 删除后，重复执行时该列已不存在，直接写这句会因「列不存在」而失败，
-- 破坏 init_db.sql 的幂等性。列不存在 ⇒ 说明回填**已经发生过** ⇒ 跳过。
--
-- ⚠ **回填行的 id 由 gen_random_uuid() 生成（UUIDv4）** —— 这是 ADR-0015 一
--   「主键用 UUIDv7」的**唯一例外**，且只出现在**迁移产物**上：PG16 没有原生
--   uuid7()（见设计文档 §9.3），迁移脚本无法在 SQL 里生成 UUIDv7。
--   应用侧新建的行仍由 Python 侧的 uuid6 生成 UUIDv7。
-- ---------------------------------------------------------------------
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'runtime'
          AND table_name = 'execution_checkpoint_ref'
          AND column_name = 'run_id'
    ) THEN
        INSERT INTO runtime.execution_checkpoint_run_ref (id, checkpoint_ref_id, run_id, created_at)
        SELECT
            gen_random_uuid(),
            ref.id,
            ref.run_id,
            ref.created_at
        FROM runtime.execution_checkpoint_ref AS ref
        WHERE ref.run_id IS NOT NULL
        ON CONFLICT (checkpoint_ref_id, run_id) DO NOTHING;
    END IF;
END $$;

-- ---------------------------------------------------------------------
-- 3 · 引用行去掉 run_id（ADR-0036 D1）
--
-- 先删外键约束再删列 —— 顺序反了脚本自身就会失败。
-- 引用行从此只表达「某个 thread 上的某个 checkpoint 的一次登记」。
-- ---------------------------------------------------------------------
ALTER TABLE runtime.execution_checkpoint_ref
    DROP CONSTRAINT IF EXISTS execution_checkpoint_ref_run_id_fkey;

ALTER TABLE runtime.execution_checkpoint_ref
    DROP COLUMN IF EXISTS run_id;

-- ---------------------------------------------------------------------
-- 4 · Task 业务幂等键（ADR-0035 D1 / D5）
--
-- 列可空：无幂等键的 Task（系统内部创建、种子数据）不参与去重，
-- 多个 NULL 在 PostgreSQL 唯一约束下互不冲突。
-- ---------------------------------------------------------------------
ALTER TABLE runtime.agent_task
    ADD COLUMN IF NOT EXISTS idempotency_key text;

-- 唯一约束**没有** IF NOT EXISTS 语法 —— 用 DO 块做存在性判断。
-- 约束名与 ORM 的 unique_constraint_name("agent_task", "tenant_id",
-- "idempotency_key") 逐字一致（ADR-0023 D6）。
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'agent_task_tenant_id_idempotency_key_key'
          AND conrelid = 'runtime.agent_task'::regclass
    ) THEN
        ALTER TABLE runtime.agent_task
            ADD CONSTRAINT agent_task_tenant_id_idempotency_key_key
            UNIQUE (tenant_id, idempotency_key);
    END IF;
END $$;

-- ---------------------------------------------------------------------
-- 5 · 索引
--
-- · 关联表按 run_id 反查引用（恢复协调的主查询路径，ADR-0036 影响①）；
-- · 关联表按 checkpoint_ref_id 反查 Run；
-- · agent_task 的幂等键查询（先查命中即返回，ADR-0035 D3 第一级保护）。
-- ---------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_execution_checkpoint_run_ref_fk_run_id
    ON runtime.execution_checkpoint_run_ref (run_id);

CREATE INDEX IF NOT EXISTS idx_execution_checkpoint_run_ref_fk_checkpoint_ref_id
    ON runtime.execution_checkpoint_run_ref (checkpoint_ref_id);

-- 恢复协调按 Task 找最近 Checkpoint（ADR-0036 影响①）。
-- V0001 已含同名索引（2026-12-06 前向兼容修正），此处补建以覆盖
-- 「跑过旧版 V0001」的库 —— IF NOT EXISTS 保证不会重复。
CREATE INDEX IF NOT EXISTS idx_execution_checkpoint_ref_task_id_created_at
    ON runtime.execution_checkpoint_ref (task_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_agent_task_tenant_id_idempotency_key
    ON runtime.agent_task (tenant_id, idempotency_key);

COMMIT;
