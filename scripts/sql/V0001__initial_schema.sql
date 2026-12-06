-- =====================================================================
-- V0001__initial_schema.sql —— Enterprise Agent 初始数据库结构
--
-- 依据：docs/database/database-design.md（42 张表设计；Phase 0.2B 落库 41 张）
--       docs/adr/0015 ~ 0019（横切规范与逐表裁决）
--       CLAUDE.md §6.2（版本化 SQL 脚本；不使用 SQLAlchemy create_all）
--
-- 范围：41 张表。app.skill_definition 有意缺省 —— 按 ADR-0017 六 延后至 Phase 4，
--       届时通过新的版本化脚本增量补建（基线 §13.3 标注「后续」）。
--
-- 本脚本不创建、不修改 LangGraph Checkpointer 的任何表 —— Checkpointer Schema 由
--       Checkpointer 自行管理（ADR-0015 默认项 9；基线 §13.1、§13.8）。
--
-- 执行方式：psql -f scripts/init_db.sql（入口脚本用 \i 引入本文件）。
--       不得作为普通 SQL 交给 SQLAlchemy 执行（\i 是 psql 元命令）。
--
-- 幂等性：表 / 序列 / 索引用 IF NOT EXISTS；延后回填的 ALTER TABLE ADD CONSTRAINT
--       用 DO 块做存在性判断。重复执行安全。
--
-- ⚠ 2026-12-06 前向兼容修正（docs/adr/0036-checkpoint-reference-run-decoupling.md
--   「修订」段）：本脚本中 ``execution_checkpoint_ref`` 上原有一条以 ``run_id``
--   为列的索引。该列已被 V0002 删除（Checkpoint 引用与 Run 解耦），而删列会
--   连带删掉该索引 —— 于是「重复执行 init_db.sql」时原语句会因列不存在而失败，
--   破坏 init_db.sql 的幂等性。索引已改为按 ``task_id`` 建立（真实用途：
--   恢复协调按 Task 找最近 Checkpoint）。**这是本脚本唯一的改动**，
--   对全新初始化的库**结构等价**。
--
-- 外键策略：跨 Schema 外键启用；全部 ON DELETE RESTRICT（ADR-0015 默认项 5、6）。
-- 枚举载体：text + CHECK 约束，不使用 PostgreSQL 原生 ENUM（ADR-0015 默认项 3）。
-- =====================================================================

BEGIN;

-- ---------------------------------------------------------------------
-- P2 · 序列
-- fencing_token 由 PostgreSQL 全局序列分配：全局单调递增、无读-改-写竞争，
-- 使任意两个 token 可直接比较新旧（ADR-0015 三；ADR-0019 四 / R8）。
--
-- 说明：设计文档 §2.1.8 中 worker_lease.fencing_token 的「默认」列为「—」，
-- 故该列不带列级 DEFAULT，写入方在插入前显式 nextval 取值。
-- session_lock.fencing_token 同理（设计文档 §2.1.9）。
-- ---------------------------------------------------------------------
CREATE SEQUENCE IF NOT EXISTS runtime.fencing_token_seq;

-- ---------------------------------------------------------------------
-- P3 · 基表（无 FK 依赖）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.model_provider (
    id uuid NOT NULL,
    code varchar(64) NOT NULL,
    name varchar(128) NOT NULL,
    provider_type text NOT NULL,
    api_style text NOT NULL,
    base_url varchar(512),
    credential_ref varchar(255),
    is_embedding_provider boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'ACTIVE',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT model_provider_provider_type_check CHECK (provider_type IN ('OPENAI', 'ANTHROPIC', 'OLLAMA', 'QWEN', 'AZURE', 'OTHER')),
    CONSTRAINT model_provider_api_style_check CHECK (api_style IN ('OPENAI_COMPATIBLE', 'ANTHROPIC', 'OLLAMA')),
    CONSTRAINT model_provider_status_check CHECK (status IN ('ACTIVE', 'DISABLED')),
    CONSTRAINT model_provider_code_key UNIQUE (code),
    CONSTRAINT model_provider_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS app.tool_definition (
    id uuid NOT NULL,
    code varchar(64) NOT NULL,
    name varchar(128) NOT NULL,
    tool_type text NOT NULL,
    description text,
    risk_level text NOT NULL,
    requires_approval boolean NOT NULL DEFAULT false,
    enabled boolean NOT NULL DEFAULT true,
    current_revision_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT tool_definition_tool_type_check CHECK (tool_type IN ('BUILTIN', 'REST', 'MCP', 'KNOWLEDGE', 'ASYNC')),
    CONSTRAINT tool_definition_risk_level_check CHECK (risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    CONSTRAINT tool_definition_code_key UNIQUE (code),
    CONSTRAINT tool_definition_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS iam.permission (
    code varchar(64) NOT NULL,
    name varchar(128) NOT NULL,
    category text NOT NULL,
    description text,
    is_system boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT permission_category_check CHECK (category IN ('agent', 'knowledge', 'tool', 'admin')),
    CONSTRAINT permission_pkey PRIMARY KEY (code)
);

CREATE TABLE IF NOT EXISTS iam.tenant (
    id uuid NOT NULL,
    code varchar(64) NOT NULL,
    name varchar(128) NOT NULL,
    status text NOT NULL DEFAULT 'ACTIVE',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT tenant_status_check CHECK (status IN ('ACTIVE', 'DISABLED')),
    CONSTRAINT tenant_code_key UNIQUE (code),
    CONSTRAINT tenant_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS runtime.worker (
    id uuid NOT NULL,
    pool_type text NOT NULL,
    instance_id text NOT NULL,
    hostname text,
    status text NOT NULL DEFAULT 'IDLE',
    max_concurrency int,
    capabilities jsonb,
    started_at timestamptz NOT NULL DEFAULT now(),
    last_heartbeat_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT worker_pool_type_check CHECK (pool_type IN ('agent', 'tool', 'rag', 'maintenance')),
    CONSTRAINT worker_status_check CHECK (status IN ('IDLE', 'BUSY', 'DRAINING', 'LOST')),
    CONSTRAINT worker_instance_id_key UNIQUE (instance_id),
    CONSTRAINT worker_pkey PRIMARY KEY (id)
);

-- ---------------------------------------------------------------------
-- P4 · 依赖表（按拓扑波次 W2 ~ W9）
-- ---------------------------------------------------------------------
-- 波次 W2
CREATE TABLE IF NOT EXISTS iam.user (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    username varchar(64) NOT NULL,
    display_name varchar(128) NOT NULL,
    email varchar(255),
    password_hash text,
    auth_source text NOT NULL DEFAULT 'local',
    external_id varchar(255),
    status text NOT NULL DEFAULT 'ACTIVE',
    last_login_at timestamptz,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_auth_source_check CHECK (auth_source IN ('local', 'oidc', 'ldap')),
    CONSTRAINT user_status_check CHECK (status IN ('ACTIVE', 'DISABLED', 'LOCKED')),
    CONSTRAINT user_tenant_id_username_key UNIQUE (tenant_id, username),
    CONSTRAINT user_tenant_id_email_key UNIQUE (tenant_id, email),
    CONSTRAINT user_tenant_id_auth_source_external_id_key UNIQUE (tenant_id, auth_source, external_id),
    CONSTRAINT user_pkey PRIMARY KEY (id),
    CONSTRAINT user_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT user_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.outbox_event (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    aggregate_type text NOT NULL,
    aggregate_id uuid NOT NULL,
    event_type text NOT NULL,
    routing_key text NOT NULL,
    payload jsonb NOT NULL,
    status text NOT NULL DEFAULT 'PENDING',
    publish_attempt int NOT NULL DEFAULT 0,
    last_error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    CONSTRAINT outbox_event_status_check CHECK (status IN ('PENDING', 'PUBLISHED', 'FAILED')),
    CONSTRAINT outbox_event_pkey PRIMARY KEY (id),
    CONSTRAINT outbox_event_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

-- 波次 W3
CREATE TABLE IF NOT EXISTS app.agent_config (
    id uuid NOT NULL,
    tenant_id uuid,
    scope text NOT NULL,
    config_type text NOT NULL,
    name varchar(128) NOT NULL,
    current_revision_id uuid,
    status text NOT NULL DEFAULT 'DRAFT',
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT agent_config_scope_check CHECK (scope IN ('GLOBAL', 'TENANT')),
    CONSTRAINT agent_config_config_type_check CHECK (config_type IN ('AGENT_RUNTIME', 'MODEL', 'PROMPT', 'TOOL', 'KNOWLEDGE', 'CONTEXT_POLICY', 'RISK_POLICY', 'CONCURRENCY_POLICY')),
    CONSTRAINT agent_config_status_check CHECK (status IN ('DRAFT', 'PUBLISHED', 'ARCHIVED')),
    CONSTRAINT agent_config_pkey PRIMARY KEY (id),
    CONSTRAINT agent_config_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT agent_config_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS app.config_revision (
    id uuid NOT NULL,
    config_id uuid NOT NULL,
    revision_no int NOT NULL,
    config_content jsonb NOT NULL,
    content_hash varchar(64),
    status text NOT NULL DEFAULT 'DRAFT',
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    CONSTRAINT config_revision_status_check CHECK (status IN ('DRAFT', 'PUBLISHED', 'ARCHIVED')),
    CONSTRAINT config_revision_config_id_revision_no_key UNIQUE (config_id, revision_no),
    CONSTRAINT config_revision_pkey PRIMARY KEY (id),
    CONSTRAINT config_revision_config_id_fkey FOREIGN KEY (config_id) REFERENCES app.agent_config (id) ON DELETE RESTRICT,
    CONSTRAINT config_revision_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS app.model_config (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    provider_id uuid NOT NULL,
    model_name varchar(128) NOT NULL,
    display_name varchar(128),
    context_window int,
    max_output_tokens int,
    credential_ref varchar(255),
    is_default boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'ACTIVE',
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT model_config_status_check CHECK (status IN ('ACTIVE', 'DISABLED')),
    CONSTRAINT model_config_tenant_id_provider_id_model_name_key UNIQUE (tenant_id, provider_id, model_name),
    CONSTRAINT model_config_pkey PRIMARY KEY (id),
    CONSTRAINT model_config_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT model_config_provider_id_fkey FOREIGN KEY (provider_id) REFERENCES app.model_provider (id) ON DELETE RESTRICT,
    CONSTRAINT model_config_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS app.prompt_template (
    id uuid NOT NULL,
    tenant_id uuid,
    template_key varchar(128) NOT NULL,
    language text NOT NULL DEFAULT '',
    content text NOT NULL,
    description text,
    status text NOT NULL DEFAULT 'ACTIVE',
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT prompt_template_status_check CHECK (status IN ('ACTIVE', 'DISABLED')),
    CONSTRAINT prompt_template_pkey PRIMARY KEY (id),
    CONSTRAINT prompt_template_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT prompt_template_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS app.tool_revision (
    id uuid NOT NULL,
    tool_definition_id uuid NOT NULL,
    revision_no int NOT NULL,
    description text,
    json_schema jsonb NOT NULL,
    endpoint_config jsonb,
    credential_ref varchar(255),
    risk_level text NOT NULL,
    requires_approval boolean NOT NULL DEFAULT false,
    timeout_seconds int,
    retry_policy jsonb,
    status text NOT NULL DEFAULT 'DRAFT',
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    CONSTRAINT tool_revision_risk_level_check CHECK (risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    CONSTRAINT tool_revision_status_check CHECK (status IN ('DRAFT', 'PUBLISHED', 'ARCHIVED')),
    CONSTRAINT tool_revision_tool_definition_id_revision_no_key UNIQUE (tool_definition_id, revision_no),
    CONSTRAINT tool_revision_pkey PRIMARY KEY (id),
    CONSTRAINT tool_revision_tool_definition_id_fkey FOREIGN KEY (tool_definition_id) REFERENCES app.tool_definition (id) ON DELETE RESTRICT,
    CONSTRAINT tool_revision_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS iam.role (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    code varchar(64) NOT NULL,
    name varchar(128) NOT NULL,
    description text,
    status text NOT NULL DEFAULT 'ACTIVE',
    is_system boolean NOT NULL DEFAULT false,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT role_status_check CHECK (status IN ('ACTIVE', 'DISABLED')),
    CONSTRAINT role_tenant_id_code_key UNIQUE (tenant_id, code),
    CONSTRAINT role_pkey PRIMARY KEY (id),
    CONSTRAINT role_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT role_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS iam.user_department (
    user_id uuid NOT NULL,
    department_id varchar(128) NOT NULL,
    tenant_id uuid NOT NULL,
    department_name varchar(128),
    is_primary boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_department_pkey PRIMARY KEY (user_id, department_id),
    CONSTRAINT user_department_user_id_fkey FOREIGN KEY (user_id) REFERENCES iam.user (id) ON DELETE RESTRICT,
    CONSTRAINT user_department_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.agent_session (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    thread_id uuid NOT NULL,
    title text,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT agent_session_thread_id_key UNIQUE (thread_id),
    CONSTRAINT agent_session_pkey PRIMARY KEY (id),
    CONSTRAINT agent_session_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT,
    CONSTRAINT agent_session_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

-- 波次 W4
CREATE TABLE IF NOT EXISTS app.config_snapshot (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    config_id uuid NOT NULL,
    revision_id uuid NOT NULL,
    config_version int NOT NULL,
    config_content jsonb NOT NULL,
    content_hash varchar(64) NOT NULL,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    CONSTRAINT config_snapshot_config_id_revision_id_tenant_id_key UNIQUE (config_id, revision_id, tenant_id),
    CONSTRAINT config_snapshot_pkey PRIMARY KEY (id),
    CONSTRAINT config_snapshot_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT config_snapshot_config_id_fkey FOREIGN KEY (config_id) REFERENCES app.agent_config (id) ON DELETE RESTRICT,
    CONSTRAINT config_snapshot_revision_id_fkey FOREIGN KEY (revision_id) REFERENCES app.config_revision (id) ON DELETE RESTRICT,
    CONSTRAINT config_snapshot_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS app.knowledge_base (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    code varchar(64) NOT NULL,
    name varchar(128) NOT NULL,
    description text,
    embedding_model_config_id uuid,
    chunk_size int,
    chunk_overlap int,
    status text NOT NULL DEFAULT 'ACTIVE',
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT knowledge_base_status_check CHECK (status IN ('ACTIVE', 'DISABLED')),
    CONSTRAINT knowledge_base_tenant_id_code_key UNIQUE (tenant_id, code),
    CONSTRAINT knowledge_base_pkey PRIMARY KEY (id),
    CONSTRAINT knowledge_base_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT knowledge_base_embedding_model_config_id_fkey FOREIGN KEY (embedding_model_config_id) REFERENCES app.model_config (id) ON DELETE RESTRICT,
    CONSTRAINT knowledge_base_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS app.tool_permission (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    tool_definition_id uuid NOT NULL,
    user_id uuid,
    role_id uuid,
    department_id varchar(128),
    permission_level text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    conditions jsonb,
    status text NOT NULL DEFAULT 'ACTIVE',
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT tool_permission_permission_level_check CHECK (permission_level IN ('USE', 'APPROVE', 'ADMIN')),
    CONSTRAINT tool_permission_status_check CHECK (status IN ('ACTIVE', 'DISABLED')),
    CONSTRAINT tool_permission_subject_check CHECK (num_nonnulls(user_id, role_id, department_id) = 1),
    CONSTRAINT tool_permission_pkey PRIMARY KEY (id),
    CONSTRAINT tool_permission_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT tool_permission_tool_definition_id_fkey FOREIGN KEY (tool_definition_id) REFERENCES app.tool_definition (id) ON DELETE RESTRICT,
    CONSTRAINT tool_permission_user_id_fkey FOREIGN KEY (user_id) REFERENCES iam.user (id) ON DELETE RESTRICT,
    CONSTRAINT tool_permission_role_id_fkey FOREIGN KEY (role_id) REFERENCES iam.role (id) ON DELETE RESTRICT,
    CONSTRAINT tool_permission_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS approval.approval_policy (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    name varchar(128) NOT NULL,
    risk_level text,
    tool_definition_id uuid,
    tool_type text,
    approval_role_id uuid,
    approval_user_id uuid,
    approver_count int NOT NULL DEFAULT 1,
    validity_hours int NOT NULL DEFAULT 24,
    timeout_action text NOT NULL DEFAULT 'REJECT',
    priority int NOT NULL DEFAULT 0,
    enabled boolean NOT NULL DEFAULT true,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT approval_policy_risk_level_check CHECK (risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    CONSTRAINT approval_policy_tool_type_check CHECK (tool_type IN ('BUILTIN', 'REST', 'MCP', 'KNOWLEDGE', 'ASYNC')),
    CONSTRAINT approval_policy_timeout_action_check CHECK (timeout_action IN ('REJECT', 'CANCEL')),
    CONSTRAINT approval_policy_tenant_id_name_key UNIQUE (tenant_id, name),
    CONSTRAINT approval_policy_pkey PRIMARY KEY (id),
    CONSTRAINT approval_policy_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT approval_policy_tool_definition_id_fkey FOREIGN KEY (tool_definition_id) REFERENCES app.tool_definition (id) ON DELETE RESTRICT,
    CONSTRAINT approval_policy_approval_role_id_fkey FOREIGN KEY (approval_role_id) REFERENCES iam.role (id) ON DELETE RESTRICT,
    CONSTRAINT approval_policy_approval_user_id_fkey FOREIGN KEY (approval_user_id) REFERENCES iam.user (id) ON DELETE RESTRICT,
    CONSTRAINT approval_policy_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS iam.role_permission (
    role_id uuid NOT NULL,
    permission_code varchar(64) NOT NULL,
    tenant_id uuid NOT NULL,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT role_permission_pkey PRIMARY KEY (role_id, permission_code),
    CONSTRAINT role_permission_role_id_fkey FOREIGN KEY (role_id) REFERENCES iam.role (id) ON DELETE RESTRICT,
    CONSTRAINT role_permission_permission_code_fkey FOREIGN KEY (permission_code) REFERENCES iam.permission (code) ON DELETE RESTRICT,
    CONSTRAINT role_permission_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT role_permission_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS iam.user_role (
    user_id uuid NOT NULL,
    role_id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_role_pkey PRIMARY KEY (user_id, role_id),
    CONSTRAINT user_role_user_id_fkey FOREIGN KEY (user_id) REFERENCES iam.user (id) ON DELETE RESTRICT,
    CONSTRAINT user_role_role_id_fkey FOREIGN KEY (role_id) REFERENCES iam.role (id) ON DELETE RESTRICT,
    CONSTRAINT user_role_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT user_role_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

-- 波次 W5
CREATE TABLE IF NOT EXISTS app.knowledge_permission (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    knowledge_base_id uuid NOT NULL,
    user_id uuid,
    role_id uuid,
    department_id varchar(128),
    access_level text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    conditions jsonb,
    status text NOT NULL DEFAULT 'ACTIVE',
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT knowledge_permission_access_level_check CHECK (access_level IN ('READ', 'WRITE', 'ADMIN')),
    CONSTRAINT knowledge_permission_status_check CHECK (status IN ('ACTIVE', 'DISABLED')),
    CONSTRAINT knowledge_permission_subject_check CHECK (num_nonnulls(user_id, role_id, department_id) = 1),
    CONSTRAINT knowledge_permission_pkey PRIMARY KEY (id),
    CONSTRAINT knowledge_permission_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT knowledge_permission_knowledge_base_id_fkey FOREIGN KEY (knowledge_base_id) REFERENCES app.knowledge_base (id) ON DELETE RESTRICT,
    CONSTRAINT knowledge_permission_user_id_fkey FOREIGN KEY (user_id) REFERENCES iam.user (id) ON DELETE RESTRICT,
    CONSTRAINT knowledge_permission_role_id_fkey FOREIGN KEY (role_id) REFERENCES iam.role (id) ON DELETE RESTRICT,
    CONSTRAINT knowledge_permission_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS knowledge.document (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    knowledge_base_id uuid NOT NULL,
    title text NOT NULL,
    description text,
    status text NOT NULL DEFAULT 'UPLOADED',
    current_version_id uuid,
    object_key varchar(512),
    mime_type varchar(128),
    file_size bigint,
    source_uri text,
    uploaded_by uuid,
    published_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT document_status_check CHECK (status IN ('UPLOADED', 'PARSING', 'PARSED', 'CHUNKING', 'EMBEDDING', 'INDEXING', 'PUBLISHED', 'FAILED', 'DELETED')),
    CONSTRAINT document_pkey PRIMARY KEY (id),
    CONSTRAINT document_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT document_knowledge_base_id_fkey FOREIGN KEY (knowledge_base_id) REFERENCES app.knowledge_base (id) ON DELETE RESTRICT,
    CONSTRAINT document_uploaded_by_fkey FOREIGN KEY (uploaded_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS knowledge.knowledge_pipeline_run (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    knowledge_base_id uuid NOT NULL,
    run_type text NOT NULL,
    status text NOT NULL,
    stats jsonb,
    error_message text,
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT knowledge_pipeline_run_run_type_check CHECK (run_type IN ('FULL', 'INCREMENTAL')),
    CONSTRAINT knowledge_pipeline_run_status_check CHECK (status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')),
    CONSTRAINT knowledge_pipeline_run_pkey PRIMARY KEY (id),
    CONSTRAINT knowledge_pipeline_run_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT knowledge_pipeline_run_knowledge_base_id_fkey FOREIGN KEY (knowledge_base_id) REFERENCES app.knowledge_base (id) ON DELETE RESTRICT,
    CONSTRAINT knowledge_pipeline_run_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.agent_task (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    session_id uuid NOT NULL,
    user_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'QUEUED',
    input jsonb NOT NULL,
    config_snapshot_id uuid NOT NULL,
    error_code text,
    error_message text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    CONSTRAINT agent_task_status_check CHECK (status IN ('QUEUED', 'RUNNING', 'WAITING_APPROVAL', 'RETRYING', 'SUCCEEDED', 'FAILED', 'CANCEL_REQUESTED', 'CANCELLED')),
    CONSTRAINT agent_task_error_code_check CHECK (error_code IN ('VALIDATION_ERROR', 'AUTHENTICATION_ERROR', 'PERMISSION_DENIED', 'APPROVAL_REQUIRED', 'RESOURCE_NOT_FOUND', 'RATE_LIMITED', 'TIMEOUT', 'UPSTREAM_ERROR', 'INTERNAL_ERROR')),
    CONSTRAINT agent_task_pkey PRIMARY KEY (id),
    CONSTRAINT agent_task_session_id_fkey FOREIGN KEY (session_id) REFERENCES runtime.agent_session (id) ON DELETE RESTRICT,
    CONSTRAINT agent_task_user_id_fkey FOREIGN KEY (user_id) REFERENCES iam.user (id) ON DELETE RESTRICT,
    CONSTRAINT agent_task_config_snapshot_id_fkey FOREIGN KEY (config_snapshot_id) REFERENCES app.config_snapshot (id) ON DELETE RESTRICT,
    CONSTRAINT agent_task_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

-- 波次 W6
CREATE TABLE IF NOT EXISTS knowledge.document_version (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    document_id uuid NOT NULL,
    version_no int NOT NULL,
    object_key varchar(512) NOT NULL,
    mime_type varchar(128),
    file_size bigint,
    parser_version varchar(64),
    parsed_object_key varchar(512),
    chunk_count int,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT document_version_document_id_version_no_key UNIQUE (document_id, version_no),
    CONSTRAINT document_version_pkey PRIMARY KEY (id),
    CONSTRAINT document_version_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT document_version_document_id_fkey FOREIGN KEY (document_id) REFERENCES knowledge.document (id) ON DELETE RESTRICT,
    CONSTRAINT document_version_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS knowledge.document_access (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    document_id uuid NOT NULL,
    user_id uuid,
    role_id uuid,
    department_id varchar(128),
    access_level text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT document_access_access_level_check CHECK (access_level IN ('READ', 'WRITE', 'ADMIN')),
    CONSTRAINT document_access_subject_check CHECK (num_nonnulls(user_id, role_id, department_id) = 1),
    CONSTRAINT document_access_pkey PRIMARY KEY (id),
    CONSTRAINT document_access_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT document_access_document_id_fkey FOREIGN KEY (document_id) REFERENCES knowledge.document (id) ON DELETE RESTRICT,
    CONSTRAINT document_access_user_id_fkey FOREIGN KEY (user_id) REFERENCES iam.user (id) ON DELETE RESTRICT,
    CONSTRAINT document_access_role_id_fkey FOREIGN KEY (role_id) REFERENCES iam.role (id) ON DELETE RESTRICT,
    CONSTRAINT document_access_created_by_fkey FOREIGN KEY (created_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS knowledge.document_chunk (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    document_id uuid NOT NULL,
    document_version_id uuid NOT NULL,
    chunk_index int NOT NULL,
    content text NOT NULL,
    token_count int,
    metadata jsonb,
    vector_id varchar(255) NOT NULL,
    embedding_model varchar(128),
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT document_chunk_document_version_id_chunk_index_key UNIQUE (document_version_id, chunk_index),
    CONSTRAINT document_chunk_pkey PRIMARY KEY (id),
    CONSTRAINT document_chunk_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT document_chunk_document_id_fkey FOREIGN KEY (document_id) REFERENCES knowledge.document (id) ON DELETE RESTRICT,
    CONSTRAINT document_chunk_document_version_id_fkey FOREIGN KEY (document_version_id) REFERENCES knowledge.document_version (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS knowledge.document_tag (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    document_id uuid NOT NULL,
    tag varchar(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT document_tag_document_id_tag_key UNIQUE (document_id, tag),
    CONSTRAINT document_tag_pkey PRIMARY KEY (id),
    CONSTRAINT document_tag_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT document_tag_document_id_fkey FOREIGN KEY (document_id) REFERENCES knowledge.document (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS knowledge.index_task (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    document_id uuid NOT NULL,
    document_version_id uuid NOT NULL,
    task_type text NOT NULL,
    status text NOT NULL DEFAULT 'QUEUED',
    attempt int NOT NULL DEFAULT 1,
    error_message text,
    started_at timestamptz,
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT index_task_task_type_check CHECK (task_type IN ('PARSE', 'CHUNK', 'EMBED', 'INDEX', 'DELETE')),
    CONSTRAINT index_task_status_check CHECK (status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')),
    CONSTRAINT index_task_pkey PRIMARY KEY (id),
    CONSTRAINT index_task_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT index_task_document_id_fkey FOREIGN KEY (document_id) REFERENCES knowledge.document (id) ON DELETE RESTRICT,
    CONSTRAINT index_task_document_version_id_fkey FOREIGN KEY (document_version_id) REFERENCES knowledge.document_version (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.agent_run (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    task_id uuid NOT NULL,
    attempt int NOT NULL DEFAULT 1,
    status text NOT NULL DEFAULT 'PENDING',
    worker_id uuid,
    config_revision_id uuid,
    error_code text,
    error_message text,
    started_at timestamptz,
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT agent_run_status_check CHECK (status IN ('PENDING', 'RUNNING', 'WAITING_APPROVAL', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'LOST')),
    CONSTRAINT agent_run_error_code_check CHECK (error_code IN ('VALIDATION_ERROR', 'AUTHENTICATION_ERROR', 'PERMISSION_DENIED', 'APPROVAL_REQUIRED', 'RESOURCE_NOT_FOUND', 'RATE_LIMITED', 'TIMEOUT', 'UPSTREAM_ERROR', 'INTERNAL_ERROR')),
    CONSTRAINT agent_run_task_id_attempt_key UNIQUE (task_id, attempt),
    CONSTRAINT agent_run_pkey PRIMARY KEY (id),
    CONSTRAINT agent_run_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT agent_run_worker_id_fkey FOREIGN KEY (worker_id) REFERENCES runtime.worker (id) ON DELETE RESTRICT,
    CONSTRAINT agent_run_config_revision_id_fkey FOREIGN KEY (config_revision_id) REFERENCES app.config_revision (id) ON DELETE RESTRICT,
    CONSTRAINT agent_run_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.agent_task_context (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    task_id uuid NOT NULL,
    context_type text NOT NULL,
    content jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT agent_task_context_context_type_check CHECK (context_type IN ('slot', 'tool_result', 'citation')),
    CONSTRAINT agent_task_context_pkey PRIMARY KEY (id),
    CONSTRAINT agent_task_context_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT agent_task_context_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

-- 波次 W7
CREATE TABLE IF NOT EXISTS runtime.agent_event (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    session_id uuid NOT NULL,
    task_id uuid NOT NULL,
    run_id uuid,
    seq int NOT NULL,
    event_type text NOT NULL,
    payload jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT agent_event_event_type_check CHECK (event_type IN ('TASK_CREATED', 'TASK_STARTED', 'TASK_COMPLETED', 'TASK_FAILED', 'TASK_CANCELLED', 'EXECUTION_PROGRESS', 'LLM_STARTED', 'LLM_COMPLETED', 'RETRIEVAL_STARTED', 'RETRIEVAL_COMPLETED', 'TOOL_STARTED', 'TOOL_COMPLETED', 'APPROVAL_REQUIRED', 'APPROVAL_COMPLETED', 'MESSAGE_DELTA', 'MESSAGE_COMPLETED', 'ERROR')),
    CONSTRAINT agent_event_task_id_seq_key UNIQUE (task_id, seq),
    CONSTRAINT agent_event_pkey PRIMARY KEY (id),
    CONSTRAINT agent_event_session_id_fkey FOREIGN KEY (session_id) REFERENCES runtime.agent_session (id) ON DELETE RESTRICT,
    CONSTRAINT agent_event_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT agent_event_run_id_fkey FOREIGN KEY (run_id) REFERENCES runtime.agent_run (id) ON DELETE RESTRICT,
    CONSTRAINT agent_event_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.agent_message (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    session_id uuid NOT NULL,
    task_id uuid,
    run_id uuid,
    seq int NOT NULL,
    "role" text NOT NULL,
    content text NOT NULL,
    metadata jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT agent_message_role_check CHECK ("role" IN ('user', 'assistant', 'system', 'tool')),
    CONSTRAINT agent_message_session_id_seq_key UNIQUE (session_id, seq),
    CONSTRAINT agent_message_pkey PRIMARY KEY (id),
    CONSTRAINT agent_message_session_id_fkey FOREIGN KEY (session_id) REFERENCES runtime.agent_session (id) ON DELETE RESTRICT,
    CONSTRAINT agent_message_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT agent_message_run_id_fkey FOREIGN KEY (run_id) REFERENCES runtime.agent_run (id) ON DELETE RESTRICT,
    CONSTRAINT agent_message_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.execution_checkpoint_ref (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    task_id uuid NOT NULL,
    run_id uuid NOT NULL,
    thread_id uuid NOT NULL,
    checkpoint_id text NOT NULL,
    checkpoint_ns text,
    metadata jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT execution_checkpoint_ref_thread_id_checkpoint_id_key UNIQUE (thread_id, checkpoint_id),
    CONSTRAINT execution_checkpoint_ref_pkey PRIMARY KEY (id),
    CONSTRAINT execution_checkpoint_ref_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT execution_checkpoint_ref_run_id_fkey FOREIGN KEY (run_id) REFERENCES runtime.agent_run (id) ON DELETE RESTRICT,
    CONSTRAINT execution_checkpoint_ref_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.session_lock (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    session_id uuid NOT NULL,
    task_id uuid,
    run_id uuid,
    fencing_token bigint,
    acquired_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    released_at timestamptz,
    CONSTRAINT session_lock_pkey PRIMARY KEY (id),
    CONSTRAINT session_lock_session_id_fkey FOREIGN KEY (session_id) REFERENCES runtime.agent_session (id) ON DELETE RESTRICT,
    CONSTRAINT session_lock_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT session_lock_run_id_fkey FOREIGN KEY (run_id) REFERENCES runtime.agent_run (id) ON DELETE RESTRICT,
    CONSTRAINT session_lock_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.tool_execution (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    task_id uuid NOT NULL,
    run_id uuid NOT NULL,
    tool_name text NOT NULL,
    tool_revision_id uuid,
    idempotency_key text NOT NULL,
    arguments jsonb,
    status text NOT NULL,
    result jsonb,
    error_code text,
    error_category text,
    error_message text,
    error_details jsonb,
    duration_ms int,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    CONSTRAINT tool_execution_status_check CHECK (status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'TIMEOUT', 'REJECTED')),
    CONSTRAINT tool_execution_error_category_check CHECK (error_category IN ('VALIDATION_ERROR', 'AUTHENTICATION_ERROR', 'PERMISSION_DENIED', 'APPROVAL_REQUIRED', 'RESOURCE_NOT_FOUND', 'RATE_LIMITED', 'TIMEOUT', 'UPSTREAM_ERROR', 'INTERNAL_ERROR')),
    CONSTRAINT tool_execution_tenant_id_idempotency_key_key UNIQUE (tenant_id, idempotency_key),
    CONSTRAINT tool_execution_pkey PRIMARY KEY (id),
    CONSTRAINT tool_execution_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT tool_execution_run_id_fkey FOREIGN KEY (run_id) REFERENCES runtime.agent_run (id) ON DELETE RESTRICT,
    CONSTRAINT tool_execution_tool_revision_id_fkey FOREIGN KEY (tool_revision_id) REFERENCES app.tool_revision (id) ON DELETE RESTRICT,
    CONSTRAINT tool_execution_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS runtime.worker_lease (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    worker_id uuid NOT NULL,
    task_id uuid NOT NULL,
    run_id uuid,
    fencing_token bigint NOT NULL,
    heartbeat_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    acquired_at timestamptz NOT NULL DEFAULT now(),
    released_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT worker_lease_worker_id_fencing_token_key UNIQUE (worker_id, fencing_token),
    CONSTRAINT worker_lease_pkey PRIMARY KEY (id),
    CONSTRAINT worker_lease_worker_id_fkey FOREIGN KEY (worker_id) REFERENCES runtime.worker (id) ON DELETE RESTRICT,
    CONSTRAINT worker_lease_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT worker_lease_run_id_fkey FOREIGN KEY (run_id) REFERENCES runtime.agent_run (id) ON DELETE RESTRICT,
    CONSTRAINT worker_lease_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT
);

-- 波次 W8
CREATE TABLE IF NOT EXISTS approval.approval_request (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    task_id uuid NOT NULL,
    run_id uuid NOT NULL,
    tool_call_id uuid NOT NULL,
    tool_definition_id uuid,
    risk_level text NOT NULL,
    request_content jsonb NOT NULL,
    parameter_hash varchar(64) NOT NULL,
    status text NOT NULL DEFAULT 'PENDING',
    requested_by uuid,
    decided_by uuid,
    decided_at timestamptz,
    decision_comment text,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT approval_request_risk_level_check CHECK (risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    CONSTRAINT approval_request_status_check CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'TIMEOUT', 'CANCELLED')),
    CONSTRAINT approval_request_pkey PRIMARY KEY (id),
    CONSTRAINT approval_request_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT approval_request_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT approval_request_run_id_fkey FOREIGN KEY (run_id) REFERENCES runtime.agent_run (id) ON DELETE RESTRICT,
    CONSTRAINT approval_request_tool_call_id_fkey FOREIGN KEY (tool_call_id) REFERENCES runtime.tool_execution (id) ON DELETE RESTRICT,
    CONSTRAINT approval_request_tool_definition_id_fkey FOREIGN KEY (tool_definition_id) REFERENCES app.tool_definition (id) ON DELETE RESTRICT,
    CONSTRAINT approval_request_requested_by_fkey FOREIGN KEY (requested_by) REFERENCES iam.user (id) ON DELETE RESTRICT,
    CONSTRAINT approval_request_decided_by_fkey FOREIGN KEY (decided_by) REFERENCES iam.user (id) ON DELETE RESTRICT
);

-- 波次 W9
CREATE TABLE IF NOT EXISTS approval.approval_event (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    approval_request_id uuid NOT NULL,
    task_id uuid NOT NULL,
    run_id uuid,
    seq int NOT NULL,
    event_type text NOT NULL,
    payload jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT approval_event_event_type_check CHECK (event_type IN ('APPROVAL_REQUESTED', 'APPROVAL_APPROVED', 'APPROVAL_REJECTED', 'APPROVAL_TIMEOUT', 'APPROVAL_CANCELLED')),
    CONSTRAINT approval_event_approval_request_id_seq_key UNIQUE (approval_request_id, seq),
    CONSTRAINT approval_event_pkey PRIMARY KEY (id),
    CONSTRAINT approval_event_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT approval_event_approval_request_id_fkey FOREIGN KEY (approval_request_id) REFERENCES approval.approval_request (id) ON DELETE RESTRICT,
    CONSTRAINT approval_event_task_id_fkey FOREIGN KEY (task_id) REFERENCES runtime.agent_task (id) ON DELETE RESTRICT,
    CONSTRAINT approval_event_run_id_fkey FOREIGN KEY (run_id) REFERENCES runtime.agent_run (id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS approval.approval_record (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    approval_request_id uuid NOT NULL,
    action text NOT NULL,
    actor_type text NOT NULL,
    actor_id uuid,
    comment text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT approval_record_action_check CHECK (action IN ('SUBMIT', 'APPROVE', 'REJECT', 'CANCEL', 'TIMEOUT', 'REASSIGN')),
    CONSTRAINT approval_record_actor_type_check CHECK (actor_type IN ('USER', 'SYSTEM')),
    CONSTRAINT approval_record_pkey PRIMARY KEY (id),
    CONSTRAINT approval_record_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES iam.tenant (id) ON DELETE RESTRICT,
    CONSTRAINT approval_record_approval_request_id_fkey FOREIGN KEY (approval_request_id) REFERENCES approval.approval_request (id) ON DELETE RESTRICT,
    CONSTRAINT approval_record_actor_id_fkey FOREIGN KEY (actor_id) REFERENCES iam.user (id) ON DELETE RESTRICT
);

-- ---------------------------------------------------------------------
-- P5 · 循环依赖 FK 回填
-- 三组两表循环（父表先建、子表的回指 FK 延后）：
--   app.agent_config.current_revision_id    -> app.config_revision.id
--   app.tool_definition.current_revision_id -> app.tool_revision.id
--   knowledge.document.current_version_id   -> knowledge.document_version.id
-- 三列均可空，回填不影响既有数据；外键语义与内联 FK 一致（ON DELETE RESTRICT）。
-- ---------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'agent_config_current_revision_id_fkey'
          AND conrelid = 'app.agent_config'::regclass
    ) THEN
        ALTER TABLE app.agent_config
            ADD CONSTRAINT agent_config_current_revision_id_fkey
            FOREIGN KEY (current_revision_id) REFERENCES app.config_revision (id) ON DELETE RESTRICT;
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'tool_definition_current_revision_id_fkey'
          AND conrelid = 'app.tool_definition'::regclass
    ) THEN
        ALTER TABLE app.tool_definition
            ADD CONSTRAINT tool_definition_current_revision_id_fkey
            FOREIGN KEY (current_revision_id) REFERENCES app.tool_revision (id) ON DELETE RESTRICT;
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'document_current_version_id_fkey'
          AND conrelid = 'knowledge.document'::regclass
    ) THEN
        ALTER TABLE knowledge.document
            ADD CONSTRAINT document_current_version_id_fkey
            FOREIGN KEY (current_version_id) REFERENCES knowledge.document_version (id) ON DELETE RESTRICT;
    END IF;
END $$;

-- ---------------------------------------------------------------------
-- P6 · 索引
-- 6.1 唯一约束的索引由 UNIQUE 约束自动创建，此处不重复建。
-- 6.2 部分唯一索引（NULL 语义成对 / 主体三元组 / Session 互斥）
-- 6.3 部分索引（扫描路径）
-- 6.4 业务查询路径索引
-- 6.5 FK 列索引 —— ADR-0015 默认项 7「所有 FK 列建索引」
--     （PostgreSQL 不自动为 FK 建索引；此处补齐逐表索引清单未覆盖的 FK 列）
-- ---------------------------------------------------------------------
-- 6.2 部分唯一索引
CREATE UNIQUE INDEX IF NOT EXISTS uq_session_lock_session_id_where_released_is_null ON runtime.session_lock (session_id) WHERE released_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_config_config_type_name_where_tenant_null ON app.agent_config (config_type, name) WHERE tenant_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_config_tenant_config_type_name_where_tenant_not_null ON app.agent_config (tenant_id, config_type, name) WHERE tenant_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_model_config_tenant_id_where_is_default ON app.model_config (tenant_id) WHERE is_default;
CREATE UNIQUE INDEX IF NOT EXISTS uq_prompt_template_template_key_language_where_tenant_null ON app.prompt_template (template_key, language) WHERE tenant_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_prompt_template_tenant_key_lang_where_tenant_not_null ON app.prompt_template (tenant_id, template_key, language) WHERE tenant_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_tool_permission_tenant_tool_user_where_user_not_null ON app.tool_permission (tenant_id, tool_definition_id, user_id) WHERE user_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_tool_permission_tenant_tool_role_where_role_not_null ON app.tool_permission (tenant_id, tool_definition_id, role_id) WHERE role_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_tool_permission_tenant_tool_dept_where_dept_not_null ON app.tool_permission (tenant_id, tool_definition_id, department_id) WHERE department_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_permission_tenant_kb_user_where_user_not_null ON app.knowledge_permission (tenant_id, knowledge_base_id, user_id) WHERE user_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_permission_tenant_kb_role_where_role_not_null ON app.knowledge_permission (tenant_id, knowledge_base_id, role_id) WHERE role_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_permission_tenant_kb_dept_where_dept_not_null ON app.knowledge_permission (tenant_id, knowledge_base_id, department_id) WHERE department_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_document_access_tenant_doc_user_where_user_not_null ON knowledge.document_access (tenant_id, document_id, user_id) WHERE user_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_document_access_tenant_doc_role_where_role_not_null ON knowledge.document_access (tenant_id, document_id, role_id) WHERE role_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_document_access_tenant_doc_dept_where_dept_not_null ON knowledge.document_access (tenant_id, document_id, department_id) WHERE department_id IS NOT NULL;

-- 6.3 部分索引
CREATE INDEX IF NOT EXISTS idx_worker_lease_task_id_where_released_is_null ON runtime.worker_lease (task_id) WHERE released_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_worker_lease_expires_at_where_released_is_null ON runtime.worker_lease (expires_at) WHERE released_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_session_lock_expires_at_where_released_is_null ON runtime.session_lock (expires_at) WHERE released_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_outbox_event_created_at_where_published_is_null ON runtime.outbox_event (created_at) WHERE published_at IS NULL;

-- 6.4 业务查询路径索引
CREATE INDEX IF NOT EXISTS idx_agent_session_tenant_id_created_at ON runtime.agent_session (tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_message_tenant_id_created_at ON runtime.agent_message (tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_task_status_updated_at ON runtime.agent_task (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_agent_task_tenant_id_created_at ON runtime.agent_task (tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_task_session_id_created_at ON runtime.agent_task (session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_run_status_updated_at ON runtime.agent_run (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_agent_run_worker_id ON runtime.agent_run (worker_id);
CREATE INDEX IF NOT EXISTS idx_agent_run_task_id_attempt ON runtime.agent_run (task_id, attempt DESC);
CREATE INDEX IF NOT EXISTS idx_agent_task_context_task_id_context_type ON runtime.agent_task_context (task_id, context_type);
CREATE INDEX IF NOT EXISTS idx_agent_event_session_id_task_id_seq ON runtime.agent_event (session_id, task_id, seq);
CREATE INDEX IF NOT EXISTS idx_agent_event_run_id_seq ON runtime.agent_event (run_id, seq);
CREATE INDEX IF NOT EXISTS idx_worker_last_heartbeat_at ON runtime.worker (last_heartbeat_at);
CREATE INDEX IF NOT EXISTS idx_worker_pool_type_status ON runtime.worker (pool_type, status);
CREATE INDEX IF NOT EXISTS idx_tool_execution_task_id_run_id ON runtime.tool_execution (task_id, run_id);
CREATE INDEX IF NOT EXISTS idx_tool_execution_tool_name_created_at ON runtime.tool_execution (tool_name, created_at DESC);
-- ⚠ 2026-12-06 前向兼容修正（见 docs/adr/0036-checkpoint-reference-run-decoupling.md
--   「修订」段）：此处**原为** ``idx_execution_checkpoint_ref_run_id_created_at``，
--   建立在 ``execution_checkpoint_ref.run_id`` 上。该列已被 V0002 删除
--   （Checkpoint 引用与 Run 解耦），而删列会**连带删掉**这条索引 ——
--   于是「重复执行 init_db.sql」时本语句会因列不存在而失败。
--   改为按 ``task_id`` 建索引：恢复协调按 Task 找最近 Checkpoint
--   （ADR-0036 影响①）是这条索引的**真实**用途。
CREATE INDEX IF NOT EXISTS idx_execution_checkpoint_ref_task_id_created_at ON runtime.execution_checkpoint_ref (task_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_permission_category ON iam.permission (category);
CREATE INDEX IF NOT EXISTS idx_role_tenant_id_status ON iam.role (tenant_id, status);
CREATE INDEX IF NOT EXISTS idx_user_tenant_id_status ON iam.user (tenant_id, status);
CREATE INDEX IF NOT EXISTS idx_user_role_role_id ON iam.user_role (role_id);
CREATE INDEX IF NOT EXISTS idx_user_role_tenant_id_user_id ON iam.user_role (tenant_id, user_id);
CREATE INDEX IF NOT EXISTS idx_role_permission_permission_code ON iam.role_permission (permission_code);
CREATE INDEX IF NOT EXISTS idx_role_permission_tenant_id_role_id ON iam.role_permission (tenant_id, role_id);
CREATE INDEX IF NOT EXISTS idx_user_department_department_id ON iam.user_department (department_id);
CREATE INDEX IF NOT EXISTS idx_user_department_tenant_id_department_id ON iam.user_department (tenant_id, department_id);
CREATE INDEX IF NOT EXISTS idx_agent_config_tenant_id_config_type ON app.agent_config (tenant_id, config_type);
CREATE INDEX IF NOT EXISTS idx_agent_config_status ON app.agent_config (status);
CREATE INDEX IF NOT EXISTS idx_config_revision_config_id_revision_no ON app.config_revision (config_id, revision_no DESC);
CREATE INDEX IF NOT EXISTS idx_config_snapshot_tenant_id_created_at ON app.config_snapshot (tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_model_provider_provider_type ON app.model_provider (provider_type);
CREATE INDEX IF NOT EXISTS idx_model_config_tenant_id_is_default ON app.model_config (tenant_id, is_default);
CREATE INDEX IF NOT EXISTS idx_prompt_template_template_key_language ON app.prompt_template (template_key, language);
CREATE INDEX IF NOT EXISTS idx_tool_definition_tool_type ON app.tool_definition (tool_type);
CREATE INDEX IF NOT EXISTS idx_tool_definition_risk_level ON app.tool_definition (risk_level);
CREATE INDEX IF NOT EXISTS idx_tool_revision_tool_definition_id_revision_no ON app.tool_revision (tool_definition_id, revision_no DESC);
CREATE INDEX IF NOT EXISTS idx_tool_permission_tenant_id_tool_definition_id ON app.tool_permission (tenant_id, tool_definition_id);
CREATE INDEX IF NOT EXISTS idx_tool_permission_user_id ON app.tool_permission (user_id);
CREATE INDEX IF NOT EXISTS idx_tool_permission_role_id ON app.tool_permission (role_id);
CREATE INDEX IF NOT EXISTS idx_tool_permission_department_id ON app.tool_permission (department_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_base_tenant_id_status ON app.knowledge_base (tenant_id, status);
CREATE INDEX IF NOT EXISTS idx_knowledge_permission_tenant_id_knowledge_base_id ON app.knowledge_permission (tenant_id, knowledge_base_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_permission_user_id ON app.knowledge_permission (user_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_permission_role_id ON app.knowledge_permission (role_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_permission_department_id ON app.knowledge_permission (department_id);
CREATE INDEX IF NOT EXISTS idx_approval_request_status_expires_at ON approval.approval_request (status, expires_at);
CREATE INDEX IF NOT EXISTS idx_approval_request_task_id ON approval.approval_request (task_id);
CREATE INDEX IF NOT EXISTS idx_approval_request_run_id ON approval.approval_request (run_id);
CREATE INDEX IF NOT EXISTS idx_approval_request_tool_call_id ON approval.approval_request (tool_call_id);
CREATE INDEX IF NOT EXISTS idx_approval_request_decided_by_status ON approval.approval_request (decided_by, status);
CREATE INDEX IF NOT EXISTS idx_approval_record_approval_request_id_created_at ON approval.approval_record (approval_request_id, created_at);
CREATE INDEX IF NOT EXISTS idx_approval_policy_tenant_id_enabled_risk_level ON approval.approval_policy (tenant_id, enabled, risk_level);
CREATE INDEX IF NOT EXISTS idx_approval_event_task_id_created_at ON approval.approval_event (task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_document_tenant_id_knowledge_base_id_status ON knowledge.document (tenant_id, knowledge_base_id, status);
CREATE INDEX IF NOT EXISTS idx_document_status_updated_at ON knowledge.document (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_document_version_document_id_version_no ON knowledge.document_version (document_id, version_no DESC);
CREATE INDEX IF NOT EXISTS idx_document_chunk_document_id ON knowledge.document_chunk (document_id);
CREATE INDEX IF NOT EXISTS idx_document_chunk_document_version_id ON knowledge.document_chunk (document_version_id);
CREATE INDEX IF NOT EXISTS idx_document_chunk_vector_id ON knowledge.document_chunk (vector_id);
CREATE INDEX IF NOT EXISTS idx_index_task_status_created_at ON knowledge.index_task (status, created_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_pipeline_run_knowledge_base_id_created_at ON knowledge.knowledge_pipeline_run (knowledge_base_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_document_tag_tenant_id_tag ON knowledge.document_tag (tenant_id, tag);
CREATE INDEX IF NOT EXISTS idx_document_access_tenant_id_document_id ON knowledge.document_access (tenant_id, document_id);
CREATE INDEX IF NOT EXISTS idx_document_access_user_id ON knowledge.document_access (user_id);
CREATE INDEX IF NOT EXISTS idx_document_access_role_id ON knowledge.document_access (role_id);
CREATE INDEX IF NOT EXISTS idx_document_access_department_id ON knowledge.document_access (department_id);

-- 6.5 FK 列索引
CREATE INDEX IF NOT EXISTS idx_agent_session_fk_created_by ON runtime.agent_session (created_by);
CREATE INDEX IF NOT EXISTS idx_agent_message_fk_task_id ON runtime.agent_message (task_id);
CREATE INDEX IF NOT EXISTS idx_agent_message_fk_run_id ON runtime.agent_message (run_id);
CREATE INDEX IF NOT EXISTS idx_agent_task_fk_user_id ON runtime.agent_task (user_id);
CREATE INDEX IF NOT EXISTS idx_agent_task_fk_config_snapshot_id ON runtime.agent_task (config_snapshot_id);
CREATE INDEX IF NOT EXISTS idx_agent_run_fk_config_revision_id ON runtime.agent_run (config_revision_id);
CREATE INDEX IF NOT EXISTS idx_agent_run_fk_tenant_id ON runtime.agent_run (tenant_id);
CREATE INDEX IF NOT EXISTS idx_agent_task_context_fk_tenant_id ON runtime.agent_task_context (tenant_id);
CREATE INDEX IF NOT EXISTS idx_agent_event_fk_tenant_id ON runtime.agent_event (tenant_id);
CREATE INDEX IF NOT EXISTS idx_worker_lease_fk_task_id ON runtime.worker_lease (task_id);
CREATE INDEX IF NOT EXISTS idx_worker_lease_fk_run_id ON runtime.worker_lease (run_id);
CREATE INDEX IF NOT EXISTS idx_worker_lease_fk_tenant_id ON runtime.worker_lease (tenant_id);
CREATE INDEX IF NOT EXISTS idx_session_lock_fk_session_id ON runtime.session_lock (session_id);
CREATE INDEX IF NOT EXISTS idx_session_lock_fk_task_id ON runtime.session_lock (task_id);
CREATE INDEX IF NOT EXISTS idx_session_lock_fk_run_id ON runtime.session_lock (run_id);
CREATE INDEX IF NOT EXISTS idx_session_lock_fk_tenant_id ON runtime.session_lock (tenant_id);
CREATE INDEX IF NOT EXISTS idx_outbox_event_fk_tenant_id ON runtime.outbox_event (tenant_id);
CREATE INDEX IF NOT EXISTS idx_tool_execution_fk_run_id ON runtime.tool_execution (run_id);
CREATE INDEX IF NOT EXISTS idx_tool_execution_fk_tool_revision_id ON runtime.tool_execution (tool_revision_id);
CREATE INDEX IF NOT EXISTS idx_execution_checkpoint_ref_fk_task_id ON runtime.execution_checkpoint_ref (task_id);
CREATE INDEX IF NOT EXISTS idx_execution_checkpoint_ref_fk_tenant_id ON runtime.execution_checkpoint_ref (tenant_id);
CREATE INDEX IF NOT EXISTS idx_role_fk_created_by ON iam.role (created_by);
CREATE INDEX IF NOT EXISTS idx_user_fk_created_by ON iam.user (created_by);
CREATE INDEX IF NOT EXISTS idx_user_role_fk_created_by ON iam.user_role (created_by);
CREATE INDEX IF NOT EXISTS idx_role_permission_fk_created_by ON iam.role_permission (created_by);
CREATE INDEX IF NOT EXISTS idx_agent_config_fk_current_revision_id ON app.agent_config (current_revision_id);
CREATE INDEX IF NOT EXISTS idx_agent_config_fk_created_by ON app.agent_config (created_by);
CREATE INDEX IF NOT EXISTS idx_config_revision_fk_created_by ON app.config_revision (created_by);
CREATE INDEX IF NOT EXISTS idx_config_snapshot_fk_revision_id ON app.config_snapshot (revision_id);
CREATE INDEX IF NOT EXISTS idx_config_snapshot_fk_created_by ON app.config_snapshot (created_by);
CREATE INDEX IF NOT EXISTS idx_model_config_fk_provider_id ON app.model_config (provider_id);
CREATE INDEX IF NOT EXISTS idx_model_config_fk_created_by ON app.model_config (created_by);
CREATE INDEX IF NOT EXISTS idx_prompt_template_fk_tenant_id ON app.prompt_template (tenant_id);
CREATE INDEX IF NOT EXISTS idx_prompt_template_fk_created_by ON app.prompt_template (created_by);
CREATE INDEX IF NOT EXISTS idx_tool_definition_fk_current_revision_id ON app.tool_definition (current_revision_id);
CREATE INDEX IF NOT EXISTS idx_tool_revision_fk_created_by ON app.tool_revision (created_by);
CREATE INDEX IF NOT EXISTS idx_tool_permission_fk_tool_definition_id ON app.tool_permission (tool_definition_id);
CREATE INDEX IF NOT EXISTS idx_tool_permission_fk_created_by ON app.tool_permission (created_by);
CREATE INDEX IF NOT EXISTS idx_knowledge_base_fk_embedding_model_config_id ON app.knowledge_base (embedding_model_config_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_base_fk_created_by ON app.knowledge_base (created_by);
CREATE INDEX IF NOT EXISTS idx_knowledge_permission_fk_knowledge_base_id ON app.knowledge_permission (knowledge_base_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_permission_fk_created_by ON app.knowledge_permission (created_by);
CREATE INDEX IF NOT EXISTS idx_approval_request_fk_tenant_id ON approval.approval_request (tenant_id);
CREATE INDEX IF NOT EXISTS idx_approval_request_fk_tool_definition_id ON approval.approval_request (tool_definition_id);
CREATE INDEX IF NOT EXISTS idx_approval_request_fk_requested_by ON approval.approval_request (requested_by);
CREATE INDEX IF NOT EXISTS idx_approval_record_fk_tenant_id ON approval.approval_record (tenant_id);
CREATE INDEX IF NOT EXISTS idx_approval_record_fk_actor_id ON approval.approval_record (actor_id);
CREATE INDEX IF NOT EXISTS idx_approval_policy_fk_tool_definition_id ON approval.approval_policy (tool_definition_id);
CREATE INDEX IF NOT EXISTS idx_approval_policy_fk_approval_role_id ON approval.approval_policy (approval_role_id);
CREATE INDEX IF NOT EXISTS idx_approval_policy_fk_approval_user_id ON approval.approval_policy (approval_user_id);
CREATE INDEX IF NOT EXISTS idx_approval_policy_fk_created_by ON approval.approval_policy (created_by);
CREATE INDEX IF NOT EXISTS idx_approval_event_fk_tenant_id ON approval.approval_event (tenant_id);
CREATE INDEX IF NOT EXISTS idx_approval_event_fk_run_id ON approval.approval_event (run_id);
CREATE INDEX IF NOT EXISTS idx_document_fk_knowledge_base_id ON knowledge.document (knowledge_base_id);
CREATE INDEX IF NOT EXISTS idx_document_fk_current_version_id ON knowledge.document (current_version_id);
CREATE INDEX IF NOT EXISTS idx_document_fk_uploaded_by ON knowledge.document (uploaded_by);
CREATE INDEX IF NOT EXISTS idx_document_version_fk_tenant_id ON knowledge.document_version (tenant_id);
CREATE INDEX IF NOT EXISTS idx_document_version_fk_created_by ON knowledge.document_version (created_by);
CREATE INDEX IF NOT EXISTS idx_document_chunk_fk_tenant_id ON knowledge.document_chunk (tenant_id);
CREATE INDEX IF NOT EXISTS idx_index_task_fk_tenant_id ON knowledge.index_task (tenant_id);
CREATE INDEX IF NOT EXISTS idx_index_task_fk_document_id ON knowledge.index_task (document_id);
CREATE INDEX IF NOT EXISTS idx_index_task_fk_document_version_id ON knowledge.index_task (document_version_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_pipeline_run_fk_tenant_id ON knowledge.knowledge_pipeline_run (tenant_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_pipeline_run_fk_created_by ON knowledge.knowledge_pipeline_run (created_by);
CREATE INDEX IF NOT EXISTS idx_document_access_fk_document_id ON knowledge.document_access (document_id);
CREATE INDEX IF NOT EXISTS idx_document_access_fk_created_by ON knowledge.document_access (created_by);

COMMIT;
