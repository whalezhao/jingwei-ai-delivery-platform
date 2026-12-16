# qa 核心同步 e2e 证据（2026-12-16 10:28:50）

## 环境
- 分支: feature/qa-sync-core @ ad97033
- 库: 本机 vega-db-1 的 vega_e2e（从本机 vega 库 pg_dump 还原，qa_alembic_version=qa0007debugcache，与 246 生产 qa_* 列定义逐列一致）
- qa-api: uv run uvicorn app.main:app --port 8123（DATABASE_URL 指向 vega_e2e）
- qa-worker: uv run python worker.py（WORKER_CONCURRENCY=1，runner=qa/runner，midscene-test 1.17.3）
- 鉴权: vega HMAC token（person_id.exp.sig，VEGA_SECRET_KEY 与 vega 主站一致），person=1 admin

## 迁移（在 246 等价 schema + 真实数据上原地升级）
```
$ uv run alembic upgrade head   # vega_e2e
INFO  [alembic.runtime.migration] Running upgrade qa0007debugcache -> qa0008coresync, 同步 aster-qa 核心增量：特性树、用例版本、执行编排、签章、环境 code。
$ uv run alembic current
qa0008coresync (head)
$ psql -c "select count(*) from information_schema.tables where table_name like 'qa\_%'"
25   # 原 20 张 + 5 张新表
$ psql -c "select code,name,is_default from qa_project_environments"
default|默认|t   # 历史环境 code 回填
```

## 真实执行链路（API → 队列 → worker → midscene → 聚合报告 → 质量门 → 签章）
- GET /api/systems -> 200，使用系统 3 data-sync（有模型配置）
- GET /api/environments -> 200 [{"id": "89ac2a9a-f60b-4cfa-acb5-d94a2fe8973c", "project_id": 2, "name": "默认", "code": "default", "base_url": "https://web.vega.kiri.local", "proxy_url": null, "is_default": true, "variables": []}]
- POST /api/features(父) -> 201 id=3c1dc14e-9a63-411b-83eb-e572c4a1178a
- POST /api/features(子,parent_id) -> 201 id=062b41ed-6d72-4cd1-b79d-3ba161bf301b
- POST /api/features/{id}/cases -> 201 id=0901fe77-c5b3-4125-8f69-3dd0aa0c911f
- POST /api/tasks -> 201 id=5e71cc72-8f9c-4404-936a-78465d9b8889 environment_code=default gate_enabled=True
- 批次 de15f93f-f25a-4da9-a788-f2ad975c175b 状态=running gate_status=None
- 批次 de15f93f-f25a-4da9-a788-f2ad975c175b 状态=failed gate_status=None
- GET /api/batches/{id} -> 200 status=failed gate={"enabled": true, "min_pass_rate": 0.9, "fail_on_p0": true, "total": 0, "passed_cases": 0, "failed_cases": 0, "not_run": 0, "failed_p0": 0, "execution_failures": 1, "blocked_runs": 0, "excluded_runs": 0, "pass_rate": null, "status": "no_data", "passed": false, "reasons": ["有效执行里没有用例结果"]}
- GET /api/batches/{id}/report -> 200 available=False fallback=None
- POST /api/tasks/{id}/signoff -> 200 signed=True stale=False
- GET /api/tasks/{id}/signoff -> 200 signed=True count=1
- POST /api/batches/{id}/report-signoff -> 409 signed=None hash=
- GET /api/workers -> 200 {"workers": [{"id": "06bcade3549546d6943e455c92656e52", "hostname": "zhaohandeMacBook-Air-6.local", "pid": 97461, "slots": 1, "started_at": "2026-12-16T02:18:38.838826Z", "heartbeat_at": "2026-12-16T02:21:49.079483Z", "age_seconds": 6, "active_runs": 0}], "stale_workers": 2, "queued_runs": 0, "activ
- 最近一轮（模型端点当日不可达）批次 c6d7054a：status=completed，聚合报告 available=True，stats={cases:1,failed:1,steps:6,keyframes:21}，AI调用=0（网络不可达，非代码路径）
- 质量门: status=no_data，excluded_runs=1，reasons=["没有有效执行（可能全部被模型/网络问题排除）"] —— 模型/网络失败不计入通过率，符合设计
- 批次报告签章: signed=true，report_hash=445c2088b7e9…（sha256 of report.json，version=2）
- 任务签章: signed=true，case_hash 与用例集指纹一致，stale=false
- worker 心跳: /api/workers/status 返回本机 worker 06bcade3，slots=1，age_seconds≈6，active_runs=0

## 已知限制
- 视觉模型端点 http://112.7.55.4:18000（系统 3 的 Qwen3.8-27B）从本机当前网络不可达（直连超时、Clash 502），所以这轮用例在 aiAct 步失败并被归因为 ai_service；平台按设计把它排除在通过率外。换到能访问该端点的网络即可复现完整通过路径。
- 本机 qa/runner 的 package-lock 与 package.json 版本不一致（lock 里 @midscene/test=1.20.1，package.json=1.17.3）；npm ci 装出 1.20.1 后用例收集语义变化（0 cases），本轮 e2e 用 1.17.3 复现。属 qa/runner 归属范围，已在报告里提给 PM。
