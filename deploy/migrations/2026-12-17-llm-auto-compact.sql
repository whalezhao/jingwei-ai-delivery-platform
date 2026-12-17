-- 人员/研发组级自动压缩阈值：透传 claude --autocompact（auto 或 >=100000 tokens）。
-- 空 = 继承下一级（人员→研发组→全局 VEGA_CLAUDE_AUTO_COMPACT_TOKENS）。
-- nullable、无默认、无索引、无外键（与 SQLAlchemy 模型 String(16) 列一致）；回滚不 drop 列。
-- api 启动时 init_db 也会幂等执行同样逻辑。
-- 执行前先备份：pg_dump -Fc "$VEGA_DATABASE_URL" > vega-$(date +%F).dump
-- 幂等，可重复执行。

BEGIN;

ALTER TABLE person ADD COLUMN IF NOT EXISTS llm_auto_compact VARCHAR(16);
ALTER TABLE dev_group ADD COLUMN IF NOT EXISTS llm_auto_compact VARCHAR(16);

COMMIT;

SELECT count(*) FILTER (WHERE llm_auto_compact IS NOT NULL) AS person_configured, count(*) AS persons
FROM person;
SELECT count(*) FILTER (WHERE llm_auto_compact IS NOT NULL) AS group_configured, count(*) AS groups
FROM dev_group;
