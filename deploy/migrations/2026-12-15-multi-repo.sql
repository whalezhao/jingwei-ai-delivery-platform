-- 多仓需求：一个需求可关联同一研发组下的多个仓库。
-- api 启动时 init_db 已做同样的幂等迁移（SQLite/PG 都跑），本脚本供 PG 手工升级对照。
BEGIN;

CREATE TABLE IF NOT EXISTS requirement_system (
    id SERIAL PRIMARY KEY,
    requirement_id INTEGER NOT NULL REFERENCES requirement(id),
    system_id INTEGER NOT NULL REFERENCES dev_system(id),
    role VARCHAR(16) NOT NULL DEFAULT 'related',
    CONSTRAINT uq_requirement_system UNIQUE (requirement_id, system_id)
);
CREATE INDEX IF NOT EXISTS ix_requirement_system_requirement_id ON requirement_system (requirement_id);
CREATE INDEX IF NOT EXISTS ix_requirement_system_system_id ON requirement_system (system_id);

ALTER TABLE dev_task ADD COLUMN IF NOT EXISTS system_id INTEGER REFERENCES dev_system(id);
CREATE INDEX IF NOT EXISTS ix_dev_task_system_id ON dev_task (system_id);

-- 存量任务归属其需求的主仓
UPDATE dev_task
SET system_id = r.system_id
FROM requirement r
WHERE dev_task.requirement_id = r.id AND dev_task.system_id IS NULL;

-- 每个存量需求补一条 primary 关联
INSERT INTO requirement_system (requirement_id, system_id, role)
SELECT r.id, r.system_id, 'primary'
FROM requirement r
JOIN dev_system s ON s.id = r.system_id
WHERE NOT EXISTS (
    SELECT 1 FROM requirement_system rs
    WHERE rs.requirement_id = r.id AND rs.system_id = r.system_id
)
ON CONFLICT (requirement_id, system_id) DO NOTHING;

COMMIT;
