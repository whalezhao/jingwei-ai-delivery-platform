# qa 核心同步 e2e 证据（2026-12-16 10:57:50）

## 环境
- 分支: feat/qa-sync-core（基于 main f626361，含 95eec76 与 qa0009/冲突清理/子功能删除守卫）
- 库: 本机 vega-db-1 的 vega_core_verify（从本机 vega 库 pg_dump 还原，初始 qa_alembic_version=qa0007debugcache，与 246 生产 qa_* 基线等价）
- qa-api: uv run uvicorn app.main:app --port 8123（DATABASE_URL 指向 vega_core_verify）
- qa-worker: uv run python worker.py（WORKER_CONCURRENCY=1，runner=qa/runner，本机 runner/node_modules 实装 @midscene/test 1.17.3）
- 鉴权: vega HMAC token（person_id.exp.sig，VEGA_SECRET_KEY 与 vega 主站一致），person=1 admin

## 迁移（在 246 等价 schema + 真实数据上原地升级）
```
$ uv run alembic upgrade head   # vega_core_verify
INFO  [alembic.runtime.migration] Running upgrade qa0007debugcache -> qa0008coresync, 同步 aster-qa 核心增量：特性树、用例版本、执行编排、签章、环境 code。
INFO  [alembic.runtime.migration] Running upgrade qa0008coresync -> qa0009astertables, 落地 aster-qa 新表（编排/调试台/数据源/文件/CI 门禁等 16 张）。
$ uv run alembic current
qa0009astertables (head)
$ psql -c "select count(*) from information_schema.tables where table_name like 'qa\_%'"
41   # 原 20 张 + qa0008 新增 5 张 + qa0009 新增 16 张
$ psql -c "select code,name,is_default from qa_project_environments"
default|默认|t   # 历史环境 code 回填
```
- 全新空 qa schema 上同一链 qa0001baseline -> … -> qa0009astertables 也从 0 表跑到 41 张 qa_ 表；`alembic compare_metadata(compare_type=True)` 对 qa_* 表 0 差异（剩余差异均为 vega 既有非 qa 表）。
- `qa/migrations/_pending/` 下两份 SQL 已删除，所有变更都在 `qa/migrations/versions/` 迁移链内。

## 真实执行链路（API → 队列 → worker → midscene → 聚合报告 → 质量门 → 签章）
- GET /api/systems -> 200（71 个系统），使用系统 3 data-sync（模型配置 Qwen3.8-27B / qwen3-vl）
- GET /api/systems/3/environments -> 200 [{"id": "89ac2a9a-f60b-4cfa-acb5-d94a2fe8973c", "project_id": 2, "name": "默认", "code": "default", "base_url": "https://web.vega.kiri.local", "proxy_url": null, "is_default": true, "variables": []}]
- POST /api/systems/3/features(父) -> 201 id=235f6265-85b3-4acc-b127-16279450e9ec
- POST /api/systems/3/features(子,parent_id) -> 201 id=096ef7ea-faf0-4dbf-b603-673f1d52856e
- DELETE /api/features/{父} -> 409 {"detail": "该功能下还有子功能，请先删除或移走子功能"}（本轮补的子功能删除守卫）
- POST /api/features/{子}/cases -> 201 id=5c907488-4527-4fda-95ef-0f238520643e version_no=1
- POST /api/tasks（feature_ids=[子], gate_enabled=True, gate_fail_on_p0=True, run_now=True）-> 201 task id=1dfdd733-e4ab-492b-b9bf-88c2f2c04f5d batch id=c0e20895-7ed0-4682-8035-6d8ae019fd39 run id=06755d40-c2de-4a7f-8f4a-d2e99308fb2a
- worker 认领 run 06755d40：1 个用例，环境=默认，base_url=https://web.vega.kiri.local，模型=Qwen3.8-27B（系统级配置）
- 批次 c0e20895 状态 running -> completed（total=1 passed=0 failed=1 excluded_runs=1）
- run 结束 status=succeeded passed=0/1 耗时=13881ms AI调用=0，归因为 ai_service（模型端点不可达），平台按设计排除在通过率外
- GET /api/batches/{id} -> 200 status=completed gate_status=no_data; gate={"enabled": true, "min_pass_rate": null, "fail_on_p0": true, "total": 0, "passed_cases": 0, "failed_cases": 0, "not_run": 0, "failed_p0": 0, "execution_failures": 0, "blocked_runs": 0, "excluded_runs": 1, "pass_rate": null, "status": "no_data", "passed": false, "reasons": ["没有有效执行（可能全部被模型/网络问题排除）"]}
- GET /api/batches/{id}/report-structured -> 200 available=true fallback_run_id=null; stats={cases:1, passed:0, failed:1, steps:2, keyframes:1, durationMs:13881, tokens.total:0}
- GET /api/batches/{id}/report-signoff -> 200 signed=false stale=false report_available=true
- POST /api/batches/{id}/report-signoff -> 200 signed=true stale=false report_available=true report_hash=68a8d8e7ae6b05e77d3dc967a392dc0d428e10f5d1736f9f061378b068b560c8; signoff={case_count:1, passed:0, failed:1, note:"core sync e2e", signed_by_name:"admin"}
- POST /api/tasks/{id}/signoff（main 的 task_signoff 路由）-> 200 signed=true stale=false current_case_count=1; signoff={case_hash:"261e67ae9621444f5f70d9e948d891eea063fabba8ed9cf0f4ca3d24e7ab98b0", case_count:1, note:"core sync e2e", signed_by_id:1, signed_by_name:"admin"}
- PATCH /api/tasks/{id} {"environment_name": "默认"} -> 200 environment_name=默认 environment_code=default（环境 code 快照）；随后 GET 任务签章仍 signed=true stale=false
- GET /api/workers/status -> 200 本机 worker 74200f184c524de2bdd518d3a442ed52（hostname zhaohandeMacBook-Air-6.local, pid=51787, slots=1, age_seconds=2, active_runs=0），stale_workers=2，queued_runs=0

## 已知限制
- 视觉模型端点 http://112.7.55.4:18000（系统 3 的 Qwen3.8-27B）从本机当前网络不可达（直连超时、Clash 502），所以这轮用例在 aiAct 步失败并被归因为 ai_service；平台按设计把它排除在通过率外。换到能访问该端点的网络即可复现完整通过路径。
- 本机 qa/runner/node_modules 实装 @midscene/test 1.17.3，而仓库 package.json / package-lock.json 声明 1.18.2（上一轮用 npm ci 装 1.20.1 时出现用例收集为 0 的问题）。本轮沿用实装的 1.17.3 完成执行；runner 依赖版本同步属于 qa/runner 范围，已在报告里提给 PM。
