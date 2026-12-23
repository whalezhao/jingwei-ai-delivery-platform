-- 系统「是否支持自动部署」开关 + 虚拟部署事件标记（item 316）。
-- dev_system.auto_deploy 默认 TRUE（存量系统回填 TRUE，保持原行为）；
-- auto_deploy = FALSE 的系统 MR 合入后自动生成 deploy_event 虚拟部署记录（is_virtual = TRUE）。
-- 回滚不 drop 列。
-- api 启动时 init_db 也会幂等执行同样逻辑。
-- 执行前先备份：pg_dump -Fc "$VEGA_DATABASE_URL" > vega-$(date +%F).dump
-- 幂等，可重复执行。

BEGIN;

ALTER TABLE dev_system ADD COLUMN IF NOT EXISTS auto_deploy BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE deploy_event ADD COLUMN IF NOT EXISTS is_virtual BOOLEAN NOT NULL DEFAULT FALSE;

COMMIT;

SELECT auto_deploy, count(*) AS systems FROM dev_system GROUP BY auto_deploy;
SELECT is_virtual, count(*) AS events FROM deploy_event GROUP BY is_virtual;
