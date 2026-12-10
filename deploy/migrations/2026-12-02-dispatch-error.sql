-- 派发失败原因：认领人没绑定本组 GitLab 等情况下任务留在 pending，
-- 把原因写在一列上，界面直接显示，不用点「派发」试错。
BEGIN;
ALTER TABLE dev_task ADD COLUMN IF NOT EXISTS dispatch_error TEXT;
COMMIT;
