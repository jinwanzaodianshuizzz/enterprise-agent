-- V0005__outbox_retry_and_recovery_event.sql
--   Outbox 投递退避重试（RETRYING 状态 + next_attempt_at）+ 恢复请求事件类型
--
-- 依据：docs/adr/0045-outbox-delivery-reliability.md（Outbox 投递可靠性）
--       docs/adr/0044-fault-recovery-contract.md（故障恢复契约）
--       docs/development/phase-2.0d-fault-recovery.md §9 / §12.3
--       CLAUDE.md §6.2（版本化 SQL 脚本；不使用 SQLAlchemy create_all）
--
-- 范围（三项变更，全部落在 runtime.outbox_event）：
--
--   ① next_attempt_at 列（timestamptz，可空）
--      —— 「下次可领取时刻」。空 = 不参与退避调度。
--      投递失败且未达上限 ⇒ status='RETRYING' 且本列写入退避时刻；
--      到期后重新可被 claim_pending 捞起。
--
--   ② status 的 CHECK 扩域：追加 'RETRYING'
--      —— 取值清单与 runtime.outbox.models.OutboxStatus **逐字、含顺序**一致
--      （枚举是唯一来源；ORM 侧 CHECK 文本由 enum_check_sqltext 生成）。
--      **新成员追加到末尾** —— 插在中间会让既有库的 CHECK 顺序与枚举漂移。
--
--   ③ event_type 的 CHECK 扩域：追加 'TASK_RECOVERY_REQUESTED'
--      —— 同上，追加到末尾。
--      该取值是「请来恢复这个 Task」的**请求**事件（区别于 'TASK_CREATED'
--      这个「让某个 attempt 去执行」的派发事件）。
--
-- 版本号占用：本脚本占用 V0005 —— V0004 已被 Phase 2.0c 切片 C 占用
--           （Checkpointer 空 Schema）。版本号连续、不复用、不跳号。
--
-- 执行方式：psql -f scripts/init_db.sql（入口脚本用 \ir 引入本文件）。
--       不得作为普通 SQL 交给 SQLAlchemy 执行（\ir 是 psql 元命令）。
--
-- 幂等性：全部语句可重复执行 —— 加列用 ADD COLUMN IF NOT EXISTS；
--       改 CHECK 用 DO 块做存在性判断 + DROP/ADD 约束
--       （ADD CONSTRAINT 没有 IF NOT EXISTS 语法，沿用 V0003 的做法）。
--
-- 本脚本不创建、不修改 LangGraph Checkpointer 的任何表（ADR-0015 默认项 9）。
--
-- ⚠ 不触碰 runtime.agent_task / runtime.agent_run
--   —— 恢复动作的状态推进复用既有状态机边（RUNNING → RETRYING → QUEUED），
--      本切片不改动它们的设计。
-- =====================================================================

BEGIN;

-- ---------------------------------------------------------------------
-- 1 · 下次可领取时刻列
--
-- 可空：空 = 不参与退避调度（PENDING 行天然为空；已达上限的终态行也为空）。
-- ---------------------------------------------------------------------
ALTER TABLE runtime.outbox_event
    ADD COLUMN IF NOT EXISTS next_attempt_at timestamptz;

-- ---------------------------------------------------------------------
-- 2 · 投递状态 CHECK 枚举
--
-- 取值清单与 runtime.outbox.models.OutboxStatus **逐字、含顺序**一致。
--
-- **为什么必须 DROP 再 ADD** —— PostgreSQL 的 CHECK 约束不支持
-- ALTER CONSTRAINT ... ADD VALUE 那种「扩域」语义；要改取值域，
-- 只能删掉重建。既有做法见 V0003。
--
-- **为什么 'RETRYING' 放末尾** —— 既有库的 CHECK 取值清单顺序与
-- ORM 枚举顺序必须逐字一致（一致性守卫逐字、含顺序比对）。
-- ---------------------------------------------------------------------
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'outbox_event_status_check'
          AND conrelid = 'runtime.outbox_event'::regclass
    ) THEN
        ALTER TABLE runtime.outbox_event
            DROP CONSTRAINT outbox_event_status_check;
    END IF;

    ALTER TABLE runtime.outbox_event
        ADD CONSTRAINT outbox_event_status_check
        CHECK (status IN ('PENDING', 'PUBLISHED', 'FAILED', 'RETRYING'));
END $$;

-- ---------------------------------------------------------------------
-- 3 · 事件类型 CHECK 枚举
--
-- 取值清单与 runtime.messaging.contracts.OutboxEventType **逐字、含顺序**一致。
-- 约束名与 check_constraint_name("outbox_event", "event_type") 逐字一致。
--
-- 'TASK_RECOVERY_REQUESTED' 追加到末尾 —— 理由同上。
-- ---------------------------------------------------------------------
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'outbox_event_event_type_check'
          AND conrelid = 'runtime.outbox_event'::regclass
    ) THEN
        ALTER TABLE runtime.outbox_event
            DROP CONSTRAINT outbox_event_event_type_check;
    END IF;

    ALTER TABLE runtime.outbox_event
        ADD CONSTRAINT outbox_event_event_type_check
        CHECK (event_type IN ('TASK_CREATED', 'TASK_RECOVERY_REQUESTED'));
END $$;

COMMIT;
