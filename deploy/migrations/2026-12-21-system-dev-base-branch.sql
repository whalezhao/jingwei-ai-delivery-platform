-- 系统 AI 开发基准分支：AI 开发任务创建分支时从该分支拉取代码。
-- 空 = 回退 dev_system.default_branch（保持原行为）。
-- nullable、无默认、无索引、无外键（与 SQLAlchemy 模型 String(64) 列一致）；回滚不 drop 列。
-- api 启动时 init_db 也会幂等执行同样逻辑。
-- 执行前先备份：pg_dump -Fc "$VEGA_DATABASE_URL" > vega-$(date +%F).dump
-- 幂等，可重复执行。

BEGIN;

ALTER TABLE dev_system ADD COLUMN IF NOT EXISTS dev_base_branch VARCHAR(64);

COMMIT;

SELECT count(*) FILTER (WHERE dev_base_branch IS NOT NULL) AS dev_base_configured,
       count(*) AS systems
FROM dev_system;
