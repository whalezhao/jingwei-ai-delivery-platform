-- Bug 反馈链：已上线需求反馈 Bug 生成子 bug 需求，记录父需求、轮次与迭代分支快照
ALTER TABLE requirement ADD COLUMN IF NOT EXISTS parent_requirement_id INTEGER REFERENCES requirement(id);
ALTER TABLE requirement ADD COLUMN IF NOT EXISTS bug_round INTEGER NOT NULL DEFAULT 0;
ALTER TABLE requirement ADD COLUMN IF NOT EXISTS iteration_branches JSON;
CREATE INDEX IF NOT EXISTS ix_requirement_parent_requirement_id ON requirement (parent_requirement_id);
