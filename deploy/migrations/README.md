# deploy/migrations — 数据库手工迁移

## Overview

vega-api 建表依赖 SQLAlchemy `create_all`，它只创建缺失的表，**不会给已有表加列**。本目录的 SQL 脚本补齐这部分缺口：表/列改名、新增列、新表与数据回填。脚本按文件名日期顺序在 PostgreSQL 上以 `psql` 手工执行，api 启动时不会自动运行。

## Interface

迁移脚本（按执行顺序）：

| 文件 | 变更 |
|---|---|
| `2026-11-04-org-model.sql` | `dev_project`→`dev_system`、`project_pm`→`system_pm`、`project_owner`→`system_owner`；8 张表的 `project_id`→`system_id`；新建 `project`、`project_leader`、`person_gitlab_account`；`person.username`、`dev_group.project_id`/`gitlab_bot_username`、`group_member.gitlab_account_id`、`notify_log.project_id` 及数据回填 [2026-11-04-org-model.sql:ALTER TABLE dev_project RENAME TO dev_system] |
| `2026-11-05-requirement-type.sql` | `requirement.req_type VARCHAR(16) NOT NULL DEFAULT 'requirement'` [2026-11-05-requirement-type.sql:ALTER TABLE requirement] |
| `2026-11-10-plan-egm.sql` | `plan_message.egm BOOLEAN NOT NULL DEFAULT FALSE` [2026-11-10-plan-egm.sql:ALTER TABLE plan_message] |
| `2026-11-11-system-qa-owner.sql` | 新建 `system_qa_owner(system_id, person_id)`，双外键 `ON DELETE CASCADE` [2026-11-11-system-qa-owner.sql:CREATE TABLE system_qa_owner] |
| `2026-11-18-deploy-autotest.sql` | 新建 `deploy_event`；`dev_task.merged_at`、`dev_system.deploy_env_map`/`deploy_refs`；回填已合入任务的 `merged_at` [2026-11-18-deploy-autotest.sql:CREATE TABLE deploy_event] |
| `2026-11-19-rework-snapshot.sql` | `dev_task.snapshot`/`rework_round`；`requirement.rework_round`/`rework_state`/`rework_team_id`/`rework_agent_id` [2026-11-19-rework-snapshot.sql:ALTER TABLE dev_task] |
| `2026-12-02-dispatch-error.sql` | `dev_task.dispatch_error TEXT` [2026-12-02-dispatch-error.sql:ALTER TABLE dev_task] |
| `2026-12-15-plan-message-author.sql` | `plan_message.author_id INTEGER`（nullable、无外键，与模型 `Integer` 一致）；历史行为 NULL，前端显示「未记录」 [2026-12-15-plan-message-author.sql:ALTER TABLE plan_message] |
| `2026-12-15-multi-repo.sql` | 新建 `requirement_system(requirement_id, system_id, role)`（唯一键）；`dev_task.system_id`（nullable，回落需求主仓）；回填存量任务与主仓关联（api 启动时 `init_db` 也会幂等执行同样逻辑） [2026-12-15-multi-repo.sql:CREATE TABLE IF NOT EXISTS requirement_system] |
| `2026-12-17-llm-auto-compact.sql` | `person.llm_auto_compact VARCHAR(16)`、`dev_group.llm_auto_compact VARCHAR(16)`（nullable，自动压缩阈值 `auto` / `>=100000` tokens；空=继承）；api 启动时 `init_db` 也会幂等补列 [2026-12-17-llm-auto-compact.sql:ALTER TABLE person] |
| `2026-12-21-system-dev-base-branch.sql` | `dev_system.dev_base_branch VARCHAR(64)`（nullable，AI 开发任务基准分支；空=回退 `default_branch`）；api 启动时 `init_db` 也会幂等补列 [2026-12-21-system-dev-base-branch.sql:ALTER TABLE dev_system] |
| `2026-12-21-bug-feedback.sql` | `requirement.parent_requirement_id`、`bug_round`、`iteration_branches`（Bug 反馈链）；api 启动时 `init_db` 幂等补列 |
| `2026-12-22-dev-task-retry.sql` | `dev_task.retry_count`；api 启动时 `init_db` 幂等补列 |
| `2026-12-23-system-auto-deploy.sql` | `dev_system.auto_deploy`、`deploy_event.is_virtual`；api 启动时 `init_db` 幂等补列 |
| `2026-12-31-fine-tune.sql` | 人工调整 P0+P1：新建 `fine_tune_thread` / `fine_tune_turn` / `fine_tune_job` / `fine_tune_branch` / `fine_tune_attachment` / `fine_tune_preview` / `fine_tune_event`，`dev_system.preview_config JSON`；`create_all` 建新表 + `init_db` 幂等补 `preview_config` [2026-12-31-fine-tune.sql:CREATE TABLE fine_tune_thread] |

## Invariants

- **顺序不可乱**：后续脚本引用改名后的 `dev_system` / `dev_task` / `requirement`；`2026-11-11` 与 `2026-11-18` 的外键都指向 `dev_system`，必须在 `2026-11-04` 之后执行。
- **幂等**：全部 `ADD COLUMN IF NOT EXISTS` / `CREATE TABLE INDEX IF NOT EXISTS` / `ON CONFLICT DO NOTHING`；改名用 `to_regclass` 与 `information_schema.columns` 双重存在性判断，可重复执行 [2026-11-04-org-model.sql:DO $$]。
- **事务边界**：每个脚本的 DDL/DML 包在 `BEGIN ... COMMIT` 内；文件末尾的统计 `SELECT` 在 `COMMIT` 之后，失败时不会输出。
- **回填只填空值**：`person.username`、`dev_group.project_id`、`group_member.gitlab_account_id` 均只在 `IS NULL` 时更新；研发组挂项目按命名空间多数决定，并列取字典序最小以保证可复现 [2026-11-04-org-model.sql:best AS]。
- **唯一性**：`project.name`、`(project_id, person_id)`、`(base_url, username)`、`person.username`、`group_member.gitlab_account_id` 唯一；一个 GitLab 账号只能绑一条组员记录 [2026-11-04-org-model.sql:uq_person_gitlab_account_base_user]。
- `rework_round` 在两表均为 `NOT NULL DEFAULT 0`，0 表示首轮 [2026-11-19-rework-snapshot.sql:rework_round]。

## Side Effects

- 执行 DDL：表/列改名、加列、建表与索引（列出项见 Interface）。
- 数据回填：`person.username` 缺省 `'u' || id`；`project` 由系统路径顶层命名空间推断；`dev_group` 按多数命名空间挂项目；把旧 `person.gitlab_username` 落成 `person_gitlab_account` 并绑定 `group_member`；`dev_task.merged_at` 用 `updated_at` 兜底 [2026-11-04-org-model.sql:UPDATE person SET username] [2026-11-18-deploy-autotest.sql:UPDATE dev_task SET merged_at]。
- 跨多个顶层命名空间的研发组会通过 `RAISE NOTICE` 打印，需人工确认归属 [2026-11-04-org-model.sql:RAISE NOTICE]。
- 每个脚本末尾向 psql 控制台输出统计报告；`2026-12-02-dispatch-error.sql` 只加列、无回填与报告。
- 除 `2026-12-02` 外，脚本头部都要求执行前 `pg_dump -Fc` 备份。

## Verification

先备份，再按文件名顺序逐个执行（`ON_ERROR_STOP=1` 保证出错即停）：

```bash
pg_dump -Fc "$VEGA_DATABASE_URL" > vega-$(date +%F).dump
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-11-04-org-model.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-11-05-requirement-type.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-11-10-plan-egm.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-11-11-system-qa-owner.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-11-18-deploy-autotest.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-11-19-rework-snapshot.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-12-02-dispatch-error.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-12-15-plan-message-author.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-12-17-llm-auto-compact.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-12-21-system-dev-base-branch.sql
psql "$VEGA_DATABASE_URL" -v ON_ERROR_STOP=1 -f deploy/migrations/2026-12-31-fine-tune.sql
```

以各脚本末尾的 `SELECT` 报告核对结果（研发组→项目映射、`req_type`/`egm` 计数、`merged_at` 计数等）。
