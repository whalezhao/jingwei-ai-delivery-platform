-- 人工微调 AI 结果（Fine-tune）P0+P1：新增 fine_tune_* 表 + dev_system.preview_config 列。
-- 对应方案 v3 第 9 节（item 337）。api 启动时 init_db 也会幂等补齐 preview_config（create_all 建新表）。
-- 执行前先备份：pg_dump -Fc "$VEGA_DATABASE_URL" > vega-$(date +%F).dump
-- 幂等，可重复执行。回滚不 drop 表/列。

BEGIN;

ALTER TABLE dev_system ADD COLUMN IF NOT EXISTS preview_config JSON;

CREATE TABLE IF NOT EXISTS fine_tune_thread (
    id SERIAL PRIMARY KEY,
    requirement_id INTEGER NOT NULL REFERENCES requirement(id),
    title VARCHAR(256) NOT NULL DEFAULT '',
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_by INTEGER NOT NULL REFERENCES person(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_fine_tune_thread_requirement_id ON fine_tune_thread (requirement_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_thread_status ON fine_tune_thread (status);

CREATE TABLE IF NOT EXISTS fine_tune_turn (
    id SERIAL PRIMARY KEY,
    thread_id INTEGER NOT NULL REFERENCES fine_tune_thread(id),
    seq INTEGER NOT NULL DEFAULT 1,
    role VARCHAR(16) NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    annotations JSON,
    target_systems JSON,
    status VARCHAR(16) NOT NULL DEFAULT 'done',
    error TEXT,
    author_id INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_fine_tune_turn_thread_id ON fine_tune_turn (thread_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_turn_thread_seq ON fine_tune_turn (thread_id, seq);

CREATE TABLE IF NOT EXISTS fine_tune_job (
    id SERIAL PRIMARY KEY,
    turn_id INTEGER NOT NULL REFERENCES fine_tune_turn(id),
    thread_id INTEGER NOT NULL REFERENCES fine_tune_thread(id),
    system_id INTEGER NOT NULL REFERENCES dev_system(id),
    runner_task_id INTEGER REFERENCES runner_task(id),
    branch VARCHAR(256),
    base_sha VARCHAR(64),
    status VARCHAR(16) NOT NULL DEFAULT 'queued',
    commit_sha VARCHAR(64),
    mr_iid INTEGER,
    mr_url VARCHAR(512),
    changed_files JSON,
    test_summary JSON,
    result_text TEXT,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_fine_tune_job_turn_id ON fine_tune_job (turn_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_job_thread_id ON fine_tune_job (thread_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_job_system_id ON fine_tune_job (system_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_job_status ON fine_tune_job (status);
CREATE INDEX IF NOT EXISTS ix_fine_tune_job_runner_task_id ON fine_tune_job (runner_task_id);

CREATE TABLE IF NOT EXISTS fine_tune_branch (
    id SERIAL PRIMARY KEY,
    thread_id INTEGER NOT NULL REFERENCES fine_tune_thread(id),
    system_id INTEGER NOT NULL REFERENCES dev_system(id),
    branch VARCHAR(256) NOT NULL,
    base_branch VARCHAR(256) NOT NULL,
    base_sha VARCHAR(64),
    mr_iid INTEGER,
    mr_url VARCHAR(512),
    mr_state VARCHAR(16) NOT NULL DEFAULT 'new',
    last_sha VARCHAR(64),
    strategy VARCHAR(16) NOT NULL DEFAULT 'new_branch',
    claude_session_id VARCHAR(64),
    runner_id INTEGER REFERENCES runner_node(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_fine_tune_branch_thread_system UNIQUE (thread_id, system_id)
);
CREATE INDEX IF NOT EXISTS ix_fine_tune_branch_thread_id ON fine_tune_branch (thread_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_branch_system_id ON fine_tune_branch (system_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_branch_runner_id ON fine_tune_branch (runner_id);

CREATE TABLE IF NOT EXISTS fine_tune_attachment (
    id SERIAL PRIMARY KEY,
    requirement_id INTEGER NOT NULL REFERENCES requirement(id),
    thread_id INTEGER NOT NULL REFERENCES fine_tune_thread(id),
    turn_id INTEGER REFERENCES fine_tune_turn(id),
    uploaded_by INTEGER NOT NULL REFERENCES person(id),
    filename VARCHAR(256) NOT NULL,
    mime VARCHAR(128) NOT NULL DEFAULT 'application/octet-stream',
    size INTEGER NOT NULL DEFAULT 0,
    content BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_fine_tune_attachment_requirement_id ON fine_tune_attachment (requirement_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_attachment_thread_id ON fine_tune_attachment (thread_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_attachment_turn_id ON fine_tune_attachment (turn_id);

CREATE TABLE IF NOT EXISTS fine_tune_preview (
    id SERIAL PRIMARY KEY,
    thread_id INTEGER NOT NULL REFERENCES fine_tune_thread(id),
    system_id INTEGER NOT NULL REFERENCES dev_system(id),
    kind VARCHAR(16) NOT NULL,
    public_port INTEGER NOT NULL,
    internal_port INTEGER,
    token_hash VARCHAR(64),
    token_enc TEXT,
    status VARCHAR(16) NOT NULL DEFAULT 'stopped',
    command TEXT,
    error TEXT,
    log_tail TEXT,
    runner_id INTEGER REFERENCES runner_node(id),
    runner_task_id INTEGER REFERENCES runner_task(id),
    last_active_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_fine_tune_preview_thread_id ON fine_tune_preview (thread_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_preview_system_id ON fine_tune_preview (system_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_preview_public_port ON fine_tune_preview (public_port);
CREATE INDEX IF NOT EXISTS ix_fine_tune_preview_status ON fine_tune_preview (status);
CREATE INDEX IF NOT EXISTS ix_fine_tune_preview_runner_id ON fine_tune_preview (runner_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_preview_runner_task_id ON fine_tune_preview (runner_task_id);

CREATE TABLE IF NOT EXISTS fine_tune_event (
    id SERIAL PRIMARY KEY,
    requirement_id INTEGER NOT NULL REFERENCES requirement(id),
    thread_id INTEGER NOT NULL REFERENCES fine_tune_thread(id),
    turn_id INTEGER REFERENCES fine_tune_turn(id),
    runner_task_id INTEGER REFERENCES runner_task(id),
    seq INTEGER NOT NULL,
    kind VARCHAR(16) NOT NULL,
    payload JSON NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_fine_tune_event_requirement_id ON fine_tune_event (requirement_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_event_thread_id ON fine_tune_event (thread_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_event_turn_id ON fine_tune_event (turn_id);
CREATE INDEX IF NOT EXISTS ix_fine_tune_event_runner_task_id ON fine_tune_event (runner_task_id);

COMMIT;

SELECT count(*) AS fine_tune_threads FROM fine_tune_thread;
