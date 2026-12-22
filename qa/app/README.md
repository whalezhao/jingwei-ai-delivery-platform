# app — qa-api 业务层

## Overview

qa-api 的全部 Python 业务实现：FastAPI 装配、ORM 模型、鉴权、任务/运行/批次/统计 API、AI 生成与评审、模型配额与健康巡检、环境变量、通知。HTTP 路由集中在 `api/`，执行器服务层集中在 `runner/`，本目录保留跨路由器共用的配置、模型与业务服务。

## Interface

- `main.py:app` — FastAPI 应用装配：CORS、14 个 router、`X-Request-ID` 中间件、`/health`。
- `main.py:lifespan` — 启动时跑 Alembic、检查密钥、启动 `assess_loop` / `cleanup_loop` / `model_health_loop`，关闭时取消并释放 engine。
- `config.py:Settings` / `get_settings` — 从 `qa/.env` 读取 `VEGA_*` 前缀无关的配置（`database_url`、`vega_secret_key`、`runner_dir`、保留策略、octo、`qa_service_token`）。
- `db.py:engine` / `SessionLocal` / `get_db` — async SQLAlchemy engine 与会话依赖，`expire_on_commit=False`。
- `deps.py:parse_token` / `current_person` / `require_system_access` / `require_project_access` / `require_feature_access` / `require_case_access` / `require_task_access` — 经纬AI研发交付平台 token 校验与 `view/member/admin` 权限门。
- `models.py` — 只读经纬AI研发交付平台表（Person、DevGroup、Project、System、SystemOwner、SystemQaOwner、Requirement…）与自有 `qa_*` 表（SystemModelConfig、ProjectEnvironment、Feature、TestCase、TestTask、RunBatch、Run、CaseResult、AiCall、CaseStability、AiCheck、AiTokenUsage、AppSetting、WorkerHeartbeat）。
- `schemas.py` — 全部请求/响应 Pydantic 模型；写模型基类 `In` 使用 `extra="forbid"`。
- `taskstatus.py:aggregate` / `refresh_task_status` — 任务派生状态的唯一规则与刷新入口。
- `environments.py` — 项目环境与变量：`ensure_default_environment`、`resolve_run_environments`、`load_environment_variables`、密钥名校验。
- `preflight.py:run_system_preflight` / `run_preflight` — 系统配置页与任务执行前的可运行性检查。
- `modelconfig.py` / `quota.py` / `model_health.py` — 模型配置完整性、月度 token 配额、模型健康探针循环。
- `ai_case.py` — 用例 YAML 的流式生成、步骤调参、截断、追加模式前缀校验、截图注入。
- `ai_fix.py:propose_case_fix` — 基于最近一次真实失败生成修复提案（不落库）。
- `ai_review.py` — 批次 AI 评估队列（`AiCheck` 既是结论也是队列），`assess_loop` 轮询认领。
- `case_versions.py` — 用例版本快照、回滚、unified diff。
- `crypto.py:encrypt_secret` / `decrypt_secret` — `enc:v1:` 前缀的 Fernet 加解密，兼容明文。
- `notify.py` / `octo.py` — 批次开始/结束通知、@人、UTF-16 offset、`notify_log` 审计。
- `retention.py:cleanup_loop` — 按批次保留策略清理执行产物。
- `yamlcheck.py:validate` / `split_cases` — 用例 YAML 结构校验与多用例拆分。
- `coverage.py:compute_requirement_coverage` — 需求→功能→用例覆盖聚合。
- `ids.py:split_ids` — 手填编号按逗号/分号/空白拆分。
- `migrate.py:run_migrations` — 线程内执行 `alembic upgrade head`。

子目录：

- api: [./api/README.md](./api/README.md) — FastAPI 路由。
- runner: [./runner/README.md](./runner/README.md) — 执行暂存、子进程、产物解析与投影持久化。

## Invariants

- 经纬AI研发交付平台表只读；只有 `qa_*` 表与 `notify_log` 可写。枚举一律用 text + CHECK，不用 PG 原生 enum [models.py:docstring]。
- `qa_case_results` 的身份是 `(run_id, midscene_document_id, case_index)`，解析必须幂等 upsert [models.py:CaseResult]。
- 执行域（runs / case_results / ai_calls）是 midscene 产物的可重解析投影，`reparse` 先清空再重建 [models.py:docstring]。
- `test_task.status` 只能派生：空→draft、任一活跃→running、任一成功→completed、全取消→cancelled、否则 failed [taskstatus.py:aggregate]。
- 系统模型配置必须 `model_name/base_url/api_key` 三项齐全才算 configured；Python 判定与 SQL 判定保持一致 [modelconfig.py:row_configured]。
- token 校验失败、缺人、未知人员统一 401；`view` 只判存在，写操作需 owner/tech-lead/QA/admin [deps.py:require_system_access]。
- 密钥变量禁止覆盖 `PATH/HOME/NODE_*/LD_*/MIDSCENE_*` 等会影响执行器的键；`BASE_URL` 保留 [environments.py:FORBIDDEN_SECRET_KEYS]。
- 追加模式生成用例时，旧步骤必须逐字节保留，否则整份结果作废并标记 `lock_violated` [ai_case.py:_finalize]。
- AI 评估只用系统级模型配置，无全局兜底；未配置返回 None/RuntimeError [ai_review.py:_config_for]。
- 配额：`token_quota` 为空或 <=0 表示不限；月份按 UTC 月初切分 [quota.py:ensure_quota]。
- 模型健康巡检用 `pg_try_advisory_lock(823754)` 保证全局单实例 [model_health.py:_run_once]。
- 通知失败只写审计，绝不能影响执行结果或让 run 卡在 parsing [notify.py:docstring]。
- 报告/截图/版本 diff 都有截断或大小上限，避免响应体爆炸 [case_versions.py:DIFF_LIMIT]。

## Side Effects

- 启动写 schema（Alembic upgrade）并常驻三个后台协程 [main.py:lifespan]。
- 所有 `qa_*` 表读写；LLM HTTP 调用与 token 用量落 `qa_ai_token_usage` / `qa_ai_calls`。
- octo HTTP 收发、被测环境 URL 探活、磁盘上的 runner 环境 `.env` 与执行产物读取。
- 加密密钥来自 `VEGA_SECRET_KEY`；更换后历史密文不可解，错误以可操作的 RuntimeError 抛出 [crypto.py:decrypt_secret]。

## Verification

- Run: `cd qa && uv run pytest -q`
- Lint: `cd qa && uv run ruff check app`
