# vega-api core package

## Overview

`api/vega` 是经纬AI研发交付平台（JINGWEI，仓库名沿用 vega）API 与 runner 的同包实现：FastAPI 应用负责
需求、方案会话、开发任务、MR 评审/自动放行、代码统计、定时任务与通知；`runner.py` 是另一入口，
在独立节点上长轮询领任务并本地执行 `claude -p`。队列直接落在数据库表 `runner_task`，不引入
MQ；所有 LLM 流量经 agent-memory proxy。`routers/` 只做 HTTP 适配与编排，业务实现集中在本层。

## Interface

- 应用入口 `[main.py:create_app]`、`[main.py:lifespan]`；`python -m vega.runner` 入口
  `[runner.py:main]`（子命令 `bootstrap` 幂等安装节点工具链）。
- 配置与存储：`[config.py:Settings]`（`VEGA_` 前缀、`.env`、`get_settings()` lru_cache）、
  `[config.py:context_window_for]`、`[db.py:Base]`、`[db.py:get_db]`、`[db.py:init_db]`、
  `[db.py:backup_sqlite_db]`、`[crypto.py:encrypt]` / `[crypto.py:decrypt]`。
- 数据层：`[models.py:Person]`、`Project`、`DevGroup`、`GroupMember`、`System`、`Requirement`、
  `DevTask`、`RunnerNode`、`RunnerTask`、`MrReview`、`DeployEvent`、`EgmReport`、`NotifyLog`、
  `DailyStat`/`FileStat`/`CommitFile`、`AppSetting` 等（同名类）；接口出入参在 `[schemas.py]`。
- 任务派发：`[queue.py:enqueue]`、`[queue.py:claim_next]`、`[queue.py:requeue_dead_nodes]`、
  `[queue.py:stale_threshold]`。
- LLM 与执行器：`[llm.py:resolve_llm]`、`[llm.py:build_claude_env]`、`[llm.py:am_user_key]`、
  `[llm_client.py:ask_llm]`、`[llm_client.py:probe_llm]`；`[claude.py:run_claude]` 及参数构造函数 `plan_args`、`dev_args`、
  `egm_plan_args`、`egm_review_args`、`light_review_args`、`egm_job_args`、`review_args`。
- runner 节点：`[runner.py:Runner]`（`execute` 按 `plan_turn` / `dev_task` / `mr_review` /
  `egm_review` / `egm_job` 分派；`bootstrap` 安装 node/jq/ast-grep/uv/CRG/serena/LSP/claude）。
- 业务作业：`[jobs.py:scan_projects]`、`collect_day`、`daily_commit_stats`、`blocked_mr_digest`、
  `mr_review_backfill`、`review_watchdog`、`merge_poll`、`deploy_poll`、`ci_failure_analysis`、
  `mark_requirement_online`；`[scheduler.py:start_scheduler]` / `stop_scheduler`。
- MR 自动放行：`[autoflow.py:try_autoflow]`、`[autoflow.py:mr_autoflow_sweep]`。
- 部署触发测试：`[deploy.py:handle_deploy_event]`、`[deploy.py:call_qa_run]`。
- 集成与通知：`[gitlab.py:GitlabClient]`、`[gitlab.py:gather_concurrently]`、
  `[gitlab.py:client_ctx]`；`[octo.py:send_text]`、`[octo.py:group_members_ex]`、
  `[octo.py:list_groups]`、`[octo.py:build_mentions]`；`[notify.py:notify]`、
  `[notify.py:notify_project]`、`[notify.py:merge_mentions]`、`project_owners`、`qa_owners`。
- 对配与统计：`[matching.py:run_matching]`、`[matching.py:rule_match]`、`[matching.py:ai_match]`；
  `[reports.py:aggregate]`、`[reports.py:build_code_report]`、`[reports.py:report_range]`。
- 方案返工：`[rework.py:start_rework]`、`[rework.py:on_plan_turn_done]`、`[rework.py:on_review_done]`。
- 认证、事件与编号：`[auth.py:login]`、`[auth.py:current_person]`、`[auth.py:require_admin]`、
  `[auth.py:bootstrap_admin]`；`[bus.py:EventBus]`；`[numbering.py:next_requirement_code]`、
  `[numbering.py:next_task_code]`、`[numbering.py:gen_session_id]`；`[person_links.py:set_persons]`、
  `[person_links.py:person_by_gitlab]`。
- HTTP 路由子契约：`./routers/README.md`（router 只做参数校验、权限与事务编排，业务语义以上述模块为准）。

## Invariants

- `VEGA_SECRET_KEY` 是唯一主密钥：`[auth.py:sign_token]` 的 HMAC 与 `[crypto.py]` 的 Fernet 同源；
  api 与 qa-api 必须一致，更换即全部会话失效且存量密文不可解。
- schema 由 `[db.py:init_db]` 的 `create_all` 建立，只补缺失表、**从不给已有表加列**；新增字段必须
  配 `deploy/migrations/*.sql`。
- 认领 SQL 有 PG（`FOR UPDATE SKIP LOCKED`）与 SQLite（`json_extract`）两套，`[queue.py:claim_next]`
  改一套必须同步另一套；优先级固定为 `mr_review` > `plan_turn` > `egm_review` > 其余，
  且 `egm_review` 全实例同时只允许一个 claimed。
- `runner_task.secrets`（git token、claude env）以 Fernet 加密落库，只在认领响应中解密合并，
  从不回写 DB；`payload.sticky_runner_id` 决定粘性路由，重排/回收时保留。
- `[llm.py:build_claude_env]`：`x-team-id`/`x-agent-id` 必须成对且非 ASCII 需百分号编码；
  `x-conversation-id` 与之同生同死；恒发 `accept-encoding: identity`；自定义模型名必须声明
  `CLAUDE_CODE_MAX_CONTEXT_TOKENS`，否则 proxy 以 `unrecognized_model` 拒绝。
- `[claude.py:run_claude]` 启动前剥离宿主全部 `ANTHROPIC_*` 环境变量，路由只由派发时的
  `claude_env` 决定；所有子进程只带 `--setting-sources user`，仓库内 `.claude/settings.json`
  不能注入 hooks。`[claude.py:review_args]` 用 `--tools ""`（MR 初审零工具），
  `[claude.py:dev_args]` 才使用 `--dangerously-skip-permissions`。
- runner 的常驻仓库 `~/vega-workspace/<repo>` 是只读基线，恒 detached 在默认分支；写操作一律在
  每任务独立 worktree（detached HEAD）中执行，claude 使用独立 `HOME`。
- EGM 方案轮只给产物目录写权限，结束用 `[runner.py:Runner._assert_baseline_clean]` 校验基线；
  子目录超过 `EGM_BOOTSTRAP_MAX_DIRS=15` 的 bootstrap 无头运行直接失败而非自动扩范围。
- `[autoflow.py:_prefix_ok]` fail-closed：未配置 `auto_approve_prefixes` 或任一改动文件不命中即
  不放行；还必须 CI 绿、目标分支等于 `mr_target_branch`、MR head sha 仍以初审 sha 开头。
  冲突只置 `conflict_notified` 并通知，禁止自动解决。
- `[rework.py:MAX_ROUNDS] = 2`，且只有初审 `modify` 触发返工（`failed` 视为执行器问题）；
  返工轮仍走同一 `plan_turn` 会话链，复审无 Blocker 才定稿派发。
- `[deploy.py]` 只处理 `status=online` 的需求；末次合入晚于部署时间则跳过；同环境同合入后已有
  `trigger='deployment'` 批次则跳过；QA 4xx 记跳过、5xx/不可达记错误，全部失败时保持未处理待重试。
- `[notify.py:notify]` 无论 octo 是否配置都会写 `NotifyLog`；项目群消息固定用全局 bot token。
- `[auth.py]` token 为无状态 `person_id.exp` + HMAC-SHA256 前 32 hex，默认 7 天；口令为
  PBKDF2（60k 次）。
- `[bus.py]` 是进程内总线，仅服务实时 SSE；刷新/回放一律读 `plan_event` / `dev_task_event`。
- `[matching.py]` 人工绑定（`manual_lock`）不被任何自动轮次覆盖；AI 结果置信度 <0.8 只记 pending。
- `[scheduler.py]` 所有 job `max_instances=1`；`VEGA_DISABLE_SCHEDULER` 非空或 SQLite 测试库时可不启动。

## Side Effects

- 数据库写入：所有业务状态机（`requirement.status`、`dev_task.status`、`runner_task.status`、
  `mr_review.flow_state`、`deploy_event.handled_at`、统计三表、`notify_log`）。
- 外部网络：GitLab v4（`verify=False`、默认 100/页、最多 5 页）、octo bot、agent-memory proxy、
  qa-api `/internal/requirements/{id}/run`。
- 子进程与文件系统：`claude -p` stream-json、git clone/fetch/worktree/commit/rebase/push、
  pre-commit hooks 安装、CRG 建图/embed、`~/vega-runner/{docs,worktrees,egm}` 与
  `~/vega-workspace` 目录、SQLite 备份到 `backups/`。
- 通知：向研发组/项目 octo 群发消息并 @ 相关人员；过期任务、卡住评审、CI 失败、MR 升级、
  部署触发测试均会留痕。
- 启动期：`[main.py:lifespan]` 初始化表、创建管理员、恢复全局 octo token、应用 proxy 地址、
  启动 APScheduler（默认 30 分钟扫描、每日统计、10 分钟 merge/deploy 轮询、1 分钟死节点回收）。

## Verification

- Run: `cd api && uv run pytest -q`
- 单文件：`cd api && uv run pytest tests/test_queue.py -q`
