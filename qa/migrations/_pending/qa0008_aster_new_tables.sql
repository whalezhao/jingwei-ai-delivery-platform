-- 由 aster-qa 迁移带来的新增表（qa/migrations/_pending）
-- 说明：vega 的 qa 用 alembic（qa_alembic_version），本文件是待 core 归并进 versions/ 的 DDL 草稿。
-- 全部 IF NOT EXISTS，可在 246 现有库（qa0001..qa0007 已应用）上原地执行，不删表不丢数据。

CREATE TABLE IF NOT EXISTS qa_case_flows (
	id UUID NOT NULL, 
	system_id INTEGER NOT NULL, 
	name VARCHAR(128) NOT NULL, 
	description TEXT, 
	current_version_no INTEGER NOT NULL, 
	created_by INTEGER, 
	updated_by INTEGER, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_case_flows_name UNIQUE (system_id, name), 
	CONSTRAINT ck_qa_case_flows_version CHECK (current_version_no >= 1), 
	FOREIGN KEY(system_id) REFERENCES dev_system (id) ON DELETE CASCADE, 
	FOREIGN KEY(created_by) REFERENCES person (id) ON DELETE SET NULL, 
	FOREIGN KEY(updated_by) REFERENCES person (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_case_flows_system ON qa_case_flows (system_id);

CREATE TABLE IF NOT EXISTS qa_case_flow_versions (
	id UUID NOT NULL, 
	flow_id UUID NOT NULL, 
	version_no INTEGER NOT NULL, 
	name VARCHAR(128) NOT NULL, 
	description TEXT, 
	nodes JSONB NOT NULL, 
	edges JSONB NOT NULL, 
	change_source VARCHAR(16) NOT NULL, 
	change_note TEXT, 
	created_by INTEGER, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_case_flow_versions_no UNIQUE (flow_id, version_no), 
	CONSTRAINT ck_qa_case_flow_versions_source CHECK (change_source IN ('create', 'manual', 'rollback')), 
	FOREIGN KEY(flow_id) REFERENCES qa_case_flows (id) ON DELETE CASCADE, 
	FOREIGN KEY(created_by) REFERENCES person (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_case_flow_versions_flow ON qa_case_flow_versions (flow_id, version_no);

CREATE TABLE IF NOT EXISTS qa_case_flow_nodes (
	flow_id UUID NOT NULL, 
	case_id UUID NOT NULL, 
	position INTEGER NOT NULL, 
	position_x FLOAT, 
	position_y FLOAT, 
	condition JSONB, 
	repeat_count INTEGER DEFAULT '1' NOT NULL, 
	PRIMARY KEY (flow_id, case_id), 
	FOREIGN KEY(flow_id) REFERENCES qa_case_flows (id) ON DELETE CASCADE, 
	FOREIGN KEY(case_id) REFERENCES qa_test_cases (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_qa_case_flow_nodes_case ON qa_case_flow_nodes (case_id);

CREATE TABLE IF NOT EXISTS qa_case_flow_edges (
	flow_id UUID NOT NULL, 
	case_id UUID NOT NULL, 
	depends_on_case_id UUID NOT NULL, 
	PRIMARY KEY (flow_id, case_id, depends_on_case_id), 
	CONSTRAINT ck_qa_case_flow_edges_no_self CHECK (case_id <> depends_on_case_id), 
	CONSTRAINT fk_qa_case_flow_edges_node FOREIGN KEY(flow_id, case_id) REFERENCES qa_case_flow_nodes (flow_id, case_id) ON DELETE CASCADE, 
	CONSTRAINT fk_qa_case_flow_edges_dep FOREIGN KEY(flow_id, depends_on_case_id) REFERENCES qa_case_flow_nodes (flow_id, case_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_qa_case_flow_edges_dep ON qa_case_flow_edges (depends_on_case_id);

CREATE TABLE IF NOT EXISTS qa_task_case_dependencies (
	task_id UUID NOT NULL, 
	case_id UUID NOT NULL, 
	depends_on_case_id UUID NOT NULL, 
	PRIMARY KEY (task_id, case_id, depends_on_case_id), 
	CONSTRAINT ck_qa_task_case_dependencies_no_self CHECK (case_id <> depends_on_case_id), 
	CONSTRAINT fk_qa_task_case_dependencies_case FOREIGN KEY(task_id, case_id) REFERENCES qa_task_cases (task_id, case_id) ON DELETE CASCADE, 
	CONSTRAINT fk_qa_task_case_dependencies_dep FOREIGN KEY(task_id, depends_on_case_id) REFERENCES qa_task_cases (task_id, case_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_qa_task_case_dependencies_task ON qa_task_case_dependencies (task_id);

CREATE TABLE IF NOT EXISTS qa_environment_data_sources (
	id UUID NOT NULL, 
	environment_id UUID NOT NULL, 
	name VARCHAR(32) NOT NULL, 
	dialect VARCHAR(16) NOT NULL, 
	host VARCHAR(255) NOT NULL, 
	port INTEGER NOT NULL, 
	database VARCHAR(128) NOT NULL, 
	username VARCHAR(128) NOT NULL, 
	password TEXT NOT NULL, 
	ssl BOOLEAN NOT NULL, 
	charset VARCHAR(32) DEFAULT 'utf8mb4' NOT NULL, 
	connect_timeout_ms INTEGER DEFAULT '5000' NOT NULL, 
	statement_timeout_ms INTEGER DEFAULT '5000' NOT NULL, 
	max_rows INTEGER DEFAULT '100' NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_environment_data_sources_name UNIQUE (environment_id, name), 
	CONSTRAINT ck_qa_environment_data_sources_dialect CHECK (dialect IN ('mysql', 'oceanbase', 'postgres')), 
	FOREIGN KEY(environment_id) REFERENCES qa_project_environments (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_qa_environment_data_sources_env ON qa_environment_data_sources (environment_id);

CREATE TABLE IF NOT EXISTS qa_project_session_configs (
	environment_id UUID NOT NULL, 
	project_id INTEGER NOT NULL, 
	login_case_id UUID, 
	check_case_id UUID, 
	enabled BOOLEAN NOT NULL, 
	ttl_seconds INTEGER NOT NULL, 
	retry_on_expiry BOOLEAN NOT NULL, 
	created_by INTEGER, 
	updated_by INTEGER, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (environment_id), 
	CONSTRAINT ck_qa_project_session_configs_ttl CHECK (ttl_seconds BETWEEN 60 AND 86400), 
	FOREIGN KEY(environment_id) REFERENCES qa_project_environments (id) ON DELETE CASCADE, 
	FOREIGN KEY(project_id) REFERENCES project (id) ON DELETE CASCADE, 
	FOREIGN KEY(login_case_id) REFERENCES qa_test_cases (id) ON DELETE SET NULL, 
	FOREIGN KEY(check_case_id) REFERENCES qa_test_cases (id) ON DELETE SET NULL, 
	FOREIGN KEY(created_by) REFERENCES person (id) ON DELETE SET NULL, 
	FOREIGN KEY(updated_by) REFERENCES person (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_project_session_configs_project ON qa_project_session_configs (project_id);

CREATE TABLE IF NOT EXISTS qa_project_session_states (
	id UUID NOT NULL, 
	project_id INTEGER NOT NULL, 
	environment_id UUID NOT NULL, 
	login_case_id UUID, 
	login_case_version_id UUID, 
	storage_path VARCHAR(512) NOT NULL, 
	base_url_hash VARCHAR(64) NOT NULL, 
	refreshed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	last_used_at TIMESTAMP WITH TIME ZONE, 
	last_checked_at TIMESTAMP WITH TIME ZONE, 
	last_error TEXT, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_project_session_states_env UNIQUE (project_id, environment_id), 
	FOREIGN KEY(project_id) REFERENCES project (id) ON DELETE CASCADE, 
	FOREIGN KEY(environment_id) REFERENCES qa_project_environments (id) ON DELETE CASCADE, 
	FOREIGN KEY(login_case_id) REFERENCES qa_test_cases (id) ON DELETE SET NULL, 
	FOREIGN KEY(login_case_version_id) REFERENCES qa_test_case_versions (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_project_session_states_project ON qa_project_session_states (project_id);

CREATE TABLE IF NOT EXISTS qa_project_files (
	id UUID NOT NULL, 
	project_id INTEGER NOT NULL, 
	environment_id UUID NOT NULL, 
	key VARCHAR(64) NOT NULL, 
	original_name VARCHAR(255) NOT NULL, 
	content_type VARCHAR(128), 
	size BIGINT NOT NULL, 
	sha256 VARCHAR(64) NOT NULL, 
	storage_path VARCHAR(512) NOT NULL, 
	description VARCHAR(255), 
	created_by INTEGER, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_project_files_environment_key UNIQUE (environment_id, key), 
	FOREIGN KEY(project_id) REFERENCES project (id) ON DELETE CASCADE, 
	FOREIGN KEY(environment_id) REFERENCES qa_project_environments (id) ON DELETE CASCADE, 
	FOREIGN KEY(created_by) REFERENCES person (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_project_files_environment ON qa_project_files (environment_id);
CREATE INDEX IF NOT EXISTS ix_qa_project_files_project ON qa_project_files (project_id);

CREATE TABLE IF NOT EXISTS qa_iterations (
	id UUID NOT NULL, 
	system_id INTEGER NOT NULL, 
	name VARCHAR(64) NOT NULL, 
	version VARCHAR(64), 
	status VARCHAR(16) NOT NULL, 
	start_date DATE, 
	end_date DATE, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_iterations_system_name UNIQUE (system_id, name), 
	CONSTRAINT ck_qa_iterations_status CHECK (status IN ('planned', 'active', 'released', 'archived')), 
	FOREIGN KEY(system_id) REFERENCES dev_system (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_qa_iterations_system ON qa_iterations (system_id);

CREATE TABLE IF NOT EXISTS qa_tags (
	id UUID NOT NULL, 
	system_id INTEGER NOT NULL, 
	name VARCHAR(64) NOT NULL, 
	color VARCHAR(16), 
	iteration_id UUID, 
	description TEXT, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_tags_system_name UNIQUE (system_id, name), 
	FOREIGN KEY(system_id) REFERENCES dev_system (id) ON DELETE CASCADE, 
	FOREIGN KEY(iteration_id) REFERENCES qa_iterations (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_tags_iteration ON qa_tags (iteration_id);
CREATE INDEX IF NOT EXISTS ix_qa_tags_system ON qa_tags (system_id);

CREATE TABLE IF NOT EXISTS qa_task_tags (
	id UUID NOT NULL, 
	task_id UUID NOT NULL, 
	tag_id UUID NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_task_tags UNIQUE (task_id, tag_id), 
	FOREIGN KEY(task_id) REFERENCES qa_test_tasks (id) ON DELETE CASCADE, 
	FOREIGN KEY(tag_id) REFERENCES qa_tags (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS qa_task_signoffs (
	id UUID NOT NULL, 
	task_id UUID NOT NULL, 
	case_hash VARCHAR(64) NOT NULL, 
	case_count INTEGER NOT NULL, 
	note TEXT, 
	signed_by INTEGER, 
	signed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	revoked_at TIMESTAMP WITH TIME ZONE, 
	revoked_by INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(task_id) REFERENCES qa_test_tasks (id) ON DELETE CASCADE, 
	FOREIGN KEY(signed_by) REFERENCES person (id) ON DELETE SET NULL, 
	FOREIGN KEY(revoked_by) REFERENCES person (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_task_signoffs_task ON qa_task_signoffs (task_id);

CREATE TABLE IF NOT EXISTS qa_batch_report_signoffs (
	id UUID NOT NULL, 
	batch_id UUID NOT NULL, 
	report_hash VARCHAR(64) NOT NULL, 
	case_count INTEGER NOT NULL, 
	passed INTEGER NOT NULL, 
	failed INTEGER NOT NULL, 
	note TEXT, 
	signed_by INTEGER, 
	signed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	revoked_at TIMESTAMP WITH TIME ZONE, 
	revoked_by INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(batch_id) REFERENCES qa_run_batches (id) ON DELETE CASCADE, 
	FOREIGN KEY(signed_by) REFERENCES person (id) ON DELETE SET NULL, 
	FOREIGN KEY(revoked_by) REFERENCES person (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_batch_report_signoffs_batch ON qa_batch_report_signoffs (batch_id);

CREATE TABLE IF NOT EXISTS qa_task_schedules (
	id UUID NOT NULL, 
	task_id UUID NOT NULL, 
	cron VARCHAR(64) NOT NULL, 
	timezone VARCHAR(64) NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	next_run_at TIMESTAMP WITH TIME ZONE, 
	last_run_at TIMESTAMP WITH TIME ZONE, 
	last_batch_id UUID, 
	last_status VARCHAR(16), 
	last_error TEXT, 
	overlap_skipped INTEGER DEFAULT '0' NOT NULL, 
	created_by INTEGER, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_task_schedules_task UNIQUE (task_id), 
	CONSTRAINT ck_qa_task_schedules_last_status CHECK (last_status IN ('queued', 'skipped_overlap', 'failed')), 
	FOREIGN KEY(task_id) REFERENCES qa_test_tasks (id) ON DELETE CASCADE, 
	FOREIGN KEY(last_batch_id) REFERENCES qa_run_batches (id) ON DELETE SET NULL, 
	FOREIGN KEY(created_by) REFERENCES person (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_task_schedules_due ON qa_task_schedules (enabled, next_run_at);

CREATE TABLE IF NOT EXISTS qa_webhooks (
	id UUID NOT NULL, 
	system_id INTEGER NOT NULL, 
	name VARCHAR(128) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	url VARCHAR(500) NOT NULL, 
	secret VARCHAR(255), 
	events VARCHAR(255) NOT NULL, 
	include_yaml BOOLEAN NOT NULL, 
	is_active BOOLEAN NOT NULL, 
	created_by INTEGER, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_qa_webhooks_kind CHECK (kind IN ('generic', 'wecom', 'feishu', 'dingtalk', 'slack')), 
	FOREIGN KEY(system_id) REFERENCES dev_system (id) ON DELETE CASCADE, 
	FOREIGN KEY(created_by) REFERENCES person (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_qa_webhooks_system ON qa_webhooks (system_id);

CREATE TABLE IF NOT EXISTS qa_webhook_deliveries (
	id UUID NOT NULL, 
	webhook_id UUID NOT NULL, 
	event VARCHAR(40) NOT NULL, 
	payload JSONB NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	attempts INTEGER NOT NULL, 
	next_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	response_status INTEGER, 
	response_snippet TEXT, 
	error TEXT, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	finished_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	FOREIGN KEY(webhook_id) REFERENCES qa_webhooks (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_qa_webhook_deliveries_due ON qa_webhook_deliveries (status, next_attempt_at);
CREATE INDEX IF NOT EXISTS ix_qa_webhook_deliveries_hook ON qa_webhook_deliveries (webhook_id, created_at);

CREATE TABLE IF NOT EXISTS qa_case_ai_drafts (
	id UUID NOT NULL, 
	person_id INTEGER NOT NULL, 
	case_id UUID, 
	feature_id UUID, 
	state JSONB NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_qa_case_ai_drafts_target CHECK ((case_id IS NOT NULL) <> (feature_id IS NOT NULL)), 
	CONSTRAINT uq_qa_case_ai_drafts_case UNIQUE (person_id, case_id), 
	CONSTRAINT uq_qa_case_ai_drafts_feature UNIQUE (person_id, feature_id), 
	FOREIGN KEY(person_id) REFERENCES person (id) ON DELETE CASCADE, 
	FOREIGN KEY(case_id) REFERENCES qa_test_cases (id) ON DELETE CASCADE, 
	FOREIGN KEY(feature_id) REFERENCES qa_features (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_qa_case_ai_drafts_person ON qa_case_ai_drafts (person_id);

CREATE TABLE IF NOT EXISTS qa_external_links (
	id UUID NOT NULL, 
	system_id INTEGER NOT NULL, 
	provider VARCHAR(16) NOT NULL, 
	external_type VARCHAR(16) NOT NULL, 
	external_id VARCHAR(512) NOT NULL, 
	local_type VARCHAR(16) NOT NULL, 
	local_id UUID NOT NULL, 
	meta JSONB, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_qa_external_links_external UNIQUE (system_id, provider, external_type, external_id), 
	FOREIGN KEY(system_id) REFERENCES dev_system (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_qa_external_links_local ON qa_external_links (local_type, local_id);
