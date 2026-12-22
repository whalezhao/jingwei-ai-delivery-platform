# vega qa Blueprint

## System Overview

独立测试服务（`qa-api` + `qa-worker`），与 vega 共库但只拥有 `qa_*` 表。职责链是：经纬AI研发交付平台 web/部署事件创建任务与批次 → API 落 `qa_runs` 队列 → 独立 worker 认领并启动 midscene + Chromium 执行 YAML 用例 → 解析产物写回 `qa_case_results` / `qa_ai_calls` → 生成报告并 octo 通知。认证不建本地用户体系，只校验经纬AI研发交付平台签发的 HMAC token。

服务入口是 `app/main.py`（uvicorn）与 `worker.py`（必须独立进程，不能用 `--reload`）。

## Local Interface & Invariants

- `worker.py:main` — 进程入口：注册 worker、启动心跳、启动时回收失联 run、按槽位消费队列，收到 SIGINT/SIGTERM 后退出并注销。
- `worker.py:claim_next` — 在 `pg_advisory_xact_lock(CLAIM_LOCK_KEY)` 下统计占用状态后再 `FOR UPDATE SKIP LOCKED` 认领最旧的 `queued` run，置 `preparing` 并写 `owner_worker_id`。
- `worker.py:supervise_slots` — 每 10s 按 `AppSetting.max_concurrent_runs`（夹在 1..32）与 `WORKER_CONCURRENCY` 调整槽位；缩容只让多余槽位跑完当前 run 后退出。
- `worker.py:recover_interrupted` — 只回收所属 worker 已不在心跳窗口内的 run，以及无 owner 且启动超过阈值的遗留 run；不误杀活跃 worker 的 run。
- `worker.py:_build_env` — 子进程环境剔除 `DATABASE_URL` / `*SECRET_KEY` / `POSTGRES_PASSWORD`，再注入系统模型配置、run 私有目录与缓存开关。
- 配置文件：`pyproject.toml`（Python 3.13、FastAPI、SQLAlchemy async、Alembic、ruff line-length 100）、`alembic.ini`、`Dockerfile`（API）/`Dockerfile.worker`（Node + Chromium）、`.env.example`。
- `tests/` 仅测试，不生成契约文件。

## Invariants

- 与经纬AI研发交付平台共库：`person` / `dev_group` / `dev_system` / `requirement` / `project` 只读，写操作只允许 `qa_*` 表以及经纬AI研发交付平台的 `notify_log` [app/models.py:docstring]。
- `VEGA_SECRET_KEY` 必须与经纬AI研发交付平台完全一致：token 格式 `person_id.exp.sig`，签名是 `HMAC-SHA256(key, "pid.exp")[:32]` [app/deps.py:parse_token]。
- schema 的唯一来源是 Alembic `migrations/versions`，启动时自动 `upgrade head`，不使用 `create_all`；版本表隔离为 `qa_alembic_version` [app/migrate.py:run_migrations] [migrations/env.py:VERSION_TABLE]。
- `test_task.status` 是派生值，只能由 `app/taskstatus.py:aggregate` 从 run 状态重算，禁止单独维护 [app/taskstatus.py:aggregate]。
- 执行前必须校验每个系统都已配置模型（`model_name/base_url/api_key`），没有全局兜底模型；未配置直接拒绝执行 [app/modelconfig.py:assert_systems_configured]。
- 全局并发数是数据库里的 `AppSetting.max_concurrent_runs`，跨 worker 生效；worker 心跳超过 `worker_stale_seconds` 视为失联 [app/config.py:Settings] [worker.py:claim_next]。

## Side Effects

- 共享 PostgreSQL 上的 `qa_*` 表读写，以及 `notify_log` 写入（通知审计） [app/models.py]。
- 子进程执行：midscene-test（Playwright + Chromium），以及 `node scripts/merge-reports.mjs`、`node scripts/report-to-markdown.mjs` 生成汇总报告 [worker.py:_process]。
- 磁盘：`runner/.runs/<run_id>/` 等执行产物目录，按保留策略由后台协程清理 [app/retention.py:cleanup_loop]。
- 网络：LLM/模型 HTTP 调用、octo 群通知、环境 base_url 探活 [app/octo.py:send_text] [app/preflight.py:run_system_preflight]。

## Subdirectories & System Boundaries

- app: [./app/README.md](./app/README.md) — 业务模块、ORM 模型、鉴权、任务/运行 API 与 runner 服务层。
- migrations: [./migrations/README.md](./migrations/README.md) — Alembic 迁移链与 qa_* 表结构演进。
- runner: [./runner/README.md](./runner/README.md) — Node 侧 midscene 执行器与报告生成脚本。
- scripts: [./scripts/README.md](./scripts/README.md) — 运维脚本（产物清理、单用例探针）。

## Global Invariants

- API 与 worker 是两个进程：worker 不并入 uvicorn，也不在 `--reload` 下运行 [CLAUDE.md]。
- 用例按系统拆分执行：YAML 与 BASE_URL 都是系统级，跨系统任务必须拆 run [app/api/task_common.py:resolve_run_groups]。
- 报告与截图属于执行产物，可重新解析（`reparse`）重建数据库投影 [app/models.py:docstring]。
- 部署触发测试通过经纬AI研发交付平台共享密钥校验（`X-Vega-Service`），同名 `(deploy_event_id, requirement_id)` 只允许一个任务 [app/api/requirement_tests.py:internal_run_requirement_test] [migrations/versions/qa0005_deploy_trigger.py]。

## Global Side Effects

- 与 vega-api 共用数据库连接池与数据库实例，迁移会改动共享库中的 `qa_*` 对象。
- 执行副作用外溢到浏览器、被测环境 HTTP、LLM 服务与 octo。
- 通知失败只记录 `notify_log.ok=false`，不影响测试结论。

## System Verification

- Run: `cd qa && uv run pytest -q`
- Lint: `cd qa && uv run ruff check app worker.py`
