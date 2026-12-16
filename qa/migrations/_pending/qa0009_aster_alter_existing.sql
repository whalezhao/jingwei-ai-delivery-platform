-- 已有表上的新增列 / 约束（随 aster-qa 迁移而来）
-- 全部幂等：ADD COLUMN IF NOT EXISTS + DROP CONSTRAINT IF EXISTS 后重建。
-- 在 246 现有库上原地执行，不删表、不改既有数据；新增列都有默认值或可空。

-- 功能树：同系统内的父子关系
ALTER TABLE qa_features
    ADD COLUMN IF NOT EXISTS parent_id uuid
        REFERENCES qa_features (id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_qa_features_parent ON qa_features (parent_id);

-- 流程编排合入任务时的节点属性（自由用例为默认值）
ALTER TABLE qa_task_cases
    ADD COLUMN IF NOT EXISTS is_flow_node boolean NOT NULL DEFAULT false;
ALTER TABLE qa_task_cases
    ADD COLUMN IF NOT EXISTS condition jsonb;
ALTER TABLE qa_task_cases
    ADD COLUMN IF NOT EXISTS repeat_count integer NOT NULL DEFAULT 1;

-- CI 质量门禁配置
ALTER TABLE qa_test_tasks
    ADD COLUMN IF NOT EXISTS gate_enabled boolean NOT NULL DEFAULT false;
ALTER TABLE qa_test_tasks
    ADD COLUMN IF NOT EXISTS gate_min_pass_rate numeric(4, 3);
ALTER TABLE qa_test_tasks
    ADD COLUMN IF NOT EXISTS gate_fail_on_p0 boolean NOT NULL DEFAULT false;

-- 批次上的门禁结论快照（NULL = 还没算过）
ALTER TABLE qa_run_batches
    ADD COLUMN IF NOT EXISTS gate_status varchar(16);
ALTER TABLE qa_run_batches
    ADD COLUMN IF NOT EXISTS gate_detail jsonb;

-- 批次触发来源新增 schedule / ci：放开 CHECK（只放宽，不收紧，存量数据必然满足）
ALTER TABLE qa_run_batches DROP CONSTRAINT IF EXISTS ck_qa_run_batches_trigger;
ALTER TABLE qa_run_batches
    ADD CONSTRAINT ck_qa_run_batches_trigger
    CHECK (trigger IN ('manual', 'regression', 'rerun', 'requirement', 'deployment', 'schedule', 'ci'));
