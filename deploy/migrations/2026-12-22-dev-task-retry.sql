-- 失败开发任务自动重试次数：仅可恢复失败（git fetch/clone/权限/网络/超时）自动重派，
-- 次数耗尽后保持 failed，失败原因保存在 dev_task.error。
-- NOT NULL DEFAULT 0；回滚不 drop 列。
-- api 启动时 init_db 也会幂等执行同样逻辑。
-- 执行前先备份：pg_dump -Fc "$VEGA_DATABASE_URL" > vega-$(date +%F).dump
-- 幂等，可重复执行。

BEGIN;

ALTER TABLE dev_task ADD COLUMN IF NOT EXISTS retry_count INTEGER NOT NULL DEFAULT 0;

COMMIT;

SELECT status, retry_count, count(*) AS tasks
FROM dev_task
WHERE status = 'failed'
GROUP BY status, retry_count;
