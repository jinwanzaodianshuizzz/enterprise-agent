-- =====================================================================
-- V0003__outbox_event_idempotency_and_contract.sql
--   Outbox 业务幂等约束 + 消息契约（事件类型枚举 + 消息版本）
--
-- 依据：docs/adr/0034-runtime-messaging-contract-and-queue-topology.md D5
--       docs/development/phase-2.0b-runtime-message-and-execution.md §7
--       CLAUDE.md §6.2（版本化 SQL 脚本；不使用 SQLAlchemy create_all）
--
-- 范围（四项变更，全部落在 runtime.outbox_event）：
--
--   ① idempotency_key 列（text，可空）
--      —— 业务幂等键；「不提供业务键」的调用方不受影响（列可空）。
--
--   ② 条件唯一索引 UNIQUE (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL
--      —— 同一租户下同一业务键只登记一条 Outbox 事件；
--      谓词把「无幂等键」的行排除在外（PostgreSQL 的唯一约束本就视多个
--      NULL 互不相同，此处用部分索引把语义写进结构本身）。
--
--   ③ event_type 收敛为 CHECK 枚举
--      —— 取值清单与 runtime.messaging.contracts.OutboxEventType 逐字、
--      含顺序一致（一致性守卫逐字比对 ORM ↔ DDL）。
--
--   ④ message_version 列（smallint NOT NULL DEFAULT 1）
--      —— 契约版本号；跨进程载荷必须自带版本，消费端据此拒绝不认识的新版本。
--
-- 版本号占用：本脚本占用 V0003 —— V0002 已被 Phase 2.0 前置占用
--           （Task 幂等键 + Checkpoint 解耦，见 ADR-0035 D7 / ADR-0036 D7）。
--           版本号连续、不复用、不跳号。
--
-- 执行方式：psql -f scripts/init_db.sql（入口脚本用 \ir 引入本文件）。
--       不得作为普通 SQL 交给 SQLAlchemy 执行（\ir 是 psql 元命令）。
--
-- 幂等性：全部语句可重复执行 —— 加列用 ADD COLUMN IF NOT EXISTS；
--       建索引用 CREATE UNIQUE INDEX IF NOT EXISTS；加 CHECK 约束用
--       DO 块做存在性判断（ADD CONSTRAINT 没有 IF NOT EXISTS 语法）。
--
-- 本脚本不创建、不修改 LangGraph Checkpointer 的任何表（ADR-0015 默认项 9）。
--
-- ⚠ 不触碰 runtime.agent_task / runtime.agent_run
--   —— Task 级业务幂等键的服务端能力已由 ADR-0035 实施、
--   来源契约已由 ADR-0038 裁决；本切片不改动其既有设计。
-- =====================================================================

BEGIN;

-- ---------------------------------------------------------------------
-- 1 · 业务幂等键列
--
-- 列可空：无幂等键的调用方（不提供业务键）不参与去重，
-- 多个 NULL 在部分唯一索引下互不冲突。
-- ---------------------------------------------------------------------
ALTER TABLE runtime.outbox_event
    ADD COLUMN IF NOT EXISTS idempotency_key text;

-- ---------------------------------------------------------------------
-- 2 · 消息版本列
--
-- 小整数足够 —— 契约版本号不会超过几十。默认值 1 = 当前契约版本。
-- ---------------------------------------------------------------------
ALTER TABLE runtime.outbox_event
    ADD COLUMN IF NOT EXISTS message_version smallint NOT NULL DEFAULT 1;

-- ---------------------------------------------------------------------
-- 3 · 业务幂等条件唯一索引
--
-- 索引名与 ORM 侧 unique_constraint_name("outbox_event", "tenant_id",
-- "idempotency_key") 逐字一致（ADR-0023 D6 的「约束名逐字对齐」）。
--
-- **用部分索引而非普通唯一约束** —— 谓词把「无幂等键」的行明确排除在
-- 索引之外，语义写在结构里，而不是依赖「PostgreSQL 视多个 NULL 互不相同」
-- 这条隐含行为。
-- ---------------------------------------------------------------------
CREATE UNIQUE INDEX IF NOT EXISTS outbox_event_tenant_id_idempotency_key_key
    ON runtime.outbox_event (tenant_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- ---------------------------------------------------------------------
-- 4 · 事件类型 CHECK 枚举
--
-- 取值清单与 runtime.messaging.contracts.OutboxEventType **逐字、含顺序**
-- 一致 —— 枚举是唯一来源（ORM 的 CHECK 文本由枚举生成，
-- 见 infrastructure/database/orm.py 的 enum_check_sqltext）。
--
-- ADD CONSTRAINT 没有 IF NOT EXISTS 语法 —— 用 DO 块做存在性判断。
-- 约束名与 check_constraint_name("outbox_event", "event_type") 逐字一致。
-- ---------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'outbox_event_event_type_check'
          AND conrelid = 'runtime.outbox_event'::regclass
    ) THEN
        ALTER TABLE runtime.outbox_event
            ADD CONSTRAINT outbox_event_event_type_check
            CHECK (event_type IN ('TASK_CREATED'));
    END IF;
END $$;

COMMIT;
