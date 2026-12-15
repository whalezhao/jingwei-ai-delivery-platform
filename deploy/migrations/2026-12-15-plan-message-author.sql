-- 方案消息作者：用户气泡按真实发言者渲染，不再显示当前登录人。
-- 历史行 author_id 为 NULL，前端显示「未记录」。
-- nullable、无默认、无索引、无外键（与 SQLAlchemy 模型 Integer 列一致）；回滚不 drop 列。
-- 执行前先备份：pg_dump -Fc "$VEGA_DATABASE_URL" > vega-$(date +%F).dump
-- 幂等，可重复执行。

BEGIN;

ALTER TABLE plan_message ADD COLUMN IF NOT EXISTS author_id integer;

COMMIT;

SELECT count(*) FILTER (WHERE role = 'user' AND author_id IS NULL) AS user_msgs_without_author,
       count(*) AS total
FROM plan_message;
