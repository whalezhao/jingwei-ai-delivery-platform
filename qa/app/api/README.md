# app/api — FastAPI 路由

## Overview

qa-api 的全部 HTTP 路由，按领域拆成独立 `APIRouter`，统一在 `app/main.py` 注册。所有 `/api/*` 路由都要求经纬AI研发交付平台 Bearer token；权限级别为 `view`（只读）/ `member`（写）/ `admin`（删除与全局配置）。`/reports/*` 是报告静态资源，`/internal/*` 只认共享服务密钥。

## Interface

系统与模型配置：

- `systems.py:list_systems` `GET /api/systems`、`get_system` `GET /api/systems/{id}` — 系统列表/详情，带模型配置状态与健康度。
- `systems.py:get_model_config` / `update_model_config` `GET|PUT /api/systems/{id}/model-config` — 模型配置读取/upsert，API key 只回 `api_key_set`。
- `systems.py:test_model_config` `POST /api/systems/{id}/model-config/test` — 真实模型探活并记录健康。
- `systems.py:system_preflight` `GET /api/systems/{id}/preflight` — 系统配置页预检。

功能、用例与版本：

- `features.py` — `GET /api/features`（跨系统搜索）、`GET|POST /api/systems/{id}/features`、`GET|PATCH|DELETE /api/features/{id}`、`GET /api/systems/{id}/features/case-counts`。
- `cases.py` — `POST /api/features/{id}/ai/case-draft[/stream]`、`POST /api/cases/validate`、`GET|POST /api/features/{id}/cases`、`GET|PATCH|DELETE /api/cases/{id}`、版本 `GET /api/cases/{id}/versions`、diff、单版本、rollback、`POST /api/cases/{id}/ai-fix`、`GET /api/cases/{id}/history`。

任务与批次：

- `tasks.py` — `GET|POST /api/systems/{id}/tasks`、`GET /api/tasks`、`POST /api/tasks`（跨系统）、`GET|PATCH|DELETE /api/tasks/{id}`、`POST /api/tasks/bulk-delete`、`GET|PUT /api/tasks/{id}/cases`、`GET|PUT /api/tasks/{id}/features`。
- `task_runs.py:run_task` `POST /api/tasks/{id}/run` — 手发动；每个环境一个批次。
- `task_common.py` — 任务类路由共用的取数、权限、批次裁剪、`spawn_runs`、失败用例筛选（非路由）。
- `batches.py` — `GET /api/batches`、`GET /api/batches/{id}`、`POST /api/batches/{id}/pin`、`DELETE /api/batches/{id}`、`POST /api/batches/{id}/rerun-failed`、`GET /api/batches/{id}/report-structured`、`GET /api/batches/{id}/report-assets/{path}`。
- `runs.py` — `GET /api/runs`、`GET /api/runs/{id}`、`GET /api/runs/{id}/cases`、report-url / report-markdown / report-structured、`GET /reports/{run_id}/{path}`、`POST /api/runs/{id}/cancel`、`POST /api/runs/{id}/reparse`、`POST /api/runs/{id}/rerun-failed`。
- `workers.py:worker_status` `GET /api/workers/status` — 执行节点、队列、平均耗时快照（只读）。

需求、环境、统计、设置、AI：

- `requirement_tests.py` — `POST /api/requirements/{id}/run`、`POST /internal/requirements/{id}/run`（部署触发）、`GET /api/requirements/{id}/test-summary`、`GET /api/requirement-test-summaries`、`GET /api/requirements/{id}/tests`。
- `environments.py` — `GET|POST /api/projects/{id}/environments`、`GET /api/systems/{id}/environments`、`PATCH|DELETE /api/environments/{id}`、`PUT /api/environments/{id}/variables`。
- `stats.py` — `GET /api/stats/{overview,breakdown,trend,failures,flaky,cost,requirement-coverage}`。
- `settings.py` — `GET|PUT /api/settings`（全局并发/分片/AI 评估开关）。
- `ai.py` — `GET|POST /api/batches/{id}/ai-check`。
- `preflight.py:preflight` `POST /api/tasks/{id}/preflight`。

## Invariants

- 每个用户可见路由先做 `require_*_access`；缺实体 404，权限不足 403。`batch` / `run` / `case` / `task` 都通过所属系统鉴权 [app/api/ai.py:get_batch_check] [app/api/runs.py:_require_run]。
- 非 admin 调列表必须给 `system_id`，否则 403；分页上限 200/500，避免全表扫描 [runs.py:list_runs] [batches.py:list_batches]。
- 批次状态由 run 状态派生且不落库：空→None、活跃→running、全取消→cancelled、有失败→completed_with_failures [batches.py:derive_status]。
- 存在活跃 run 时禁止删除批次/改任务组成/重跑：返回 409；删除后必须重算任务状态 [batches.py:delete_batch] [tasks.py:set_task_features]。
- 删除任务、批量删除、删除功能要求 admin；任务删除会级联删批次/run/AI 结论并清产物。
- 用例写操作：YAML 校验失败 400；同一功能内重名 409；一次只能包含一个用例（多用例 YAML 只能创建时拆分） [cases.py:update_case]。
- 用例版本回滚会重写 YAML 并再生成一条版本记录，用于审计 [cases.py:rollback_to_version]。
- 环境：默认环境不可改名/删除；被项目任务引用的环境不可删；同项目名称唯一；secret 值永不回读 [environments.py:update_environment]。
- 需求测试：需求必须 `online`（admin 例外）；无可用用例、无在线 worker、已有活跃 run、重复部署事件都拒绝 [requirement_tests.py:_start_requirement_run]。
- 内部接口校验 `X-Vega-Service` 与 `qa_service_token`（`hmac.compare_digest`），未配置即拒绝 [requirement_tests.py:internal_run_requirement_test]。
- 报告仅当 `report.json.version == 2` 才结构化返回；静态资源路径必须收敛在报告根目录内，越界 403 [runs.py:serve_report] [batches.py:get_batch_report_structured]。
- 取消：queued 直接置 cancelled；preparing/running 只置 `cancel_requested`；其他终态 409 [runs.py:cancel_run]。
- 统计只覆盖 `succeeded/failed` 且 `is_debug=false`；默认排除 `failure_kind` 非空的基础设施失败，除非显式包含 [stats.py:_run_scope]。
- 设置是单例行（id=1），首次访问自动建默认值；只有 admin 能改 [settings.py:_row]。

## Side Effects

- 写 `qa_*` 表：任务/用例/环境/变量/批次/run/AI 结论/设置/心跳。
- 入队即写 `Run(status=queued)`，由独立 worker 消费；API 不执行浏览器。
- LLM 调用：AI 生成用例、修复、评估、模型探活，均写 token 用量。
- 磁盘：读取 run 产物、`operations.jsonl`、报告文件；删除批次/任务时清产物目录。
- 通知：批次开始/完成经 octo 发送并写 `notify_log`。

## Verification

- Run: `cd qa && uv run pytest -q`
- Lint: `cd qa && uv run ruff check app`
