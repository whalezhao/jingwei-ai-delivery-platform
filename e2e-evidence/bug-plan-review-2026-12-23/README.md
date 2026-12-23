# Bug 类型需求方案评审 / 定稿门禁修复验证（2026-12-23）

## 根因

方案评审链路复用了「普通需求文档定稿」门禁：

- `POST /api/requirements/{id}/plan/review` 在 `create_plan_review` 中无条件要求
  `_has_final_doc(db, req.id)`，未定稿直接 400「需求文档未定稿，先定稿再评审方案」。
- `_auto_review_on_adopt` 采用方案后也做同样判断，Bug 需求直接跳过自动评审。
- Bug 需求本来就没有需求文档阶段：认领、聊方案、文档接口都已按 `req_type == "bug"`
  特判（文档接口直接拒绝），只有方案评审这两处漏了。

因此 Bug 需求生成/采用方案 v1 后，点击「发起轻量评审」或「定稿此版并入任务池」
（无有效评审时会先自动发起轻量评审）都会打 `POST /plan/review` 并收到 400。

## 改动

`api/vega/routers/requirements.py`

- 新增 `_plan_review_doc_ready(db, req)`：`req.req_type == "bug"` 直接放行，
  其余需求仍要求存在定稿需求文档（`_has_final_doc`）。
- `create_plan_review` 与 `_auto_review_on_adopt` 改用该判断。
- 普通需求的定稿门禁保持不变。

`api/tests/test_bug_flow.py`

- 新增用例覆盖：Bug 无需求文档可手动轻量评审（payload `docs == []`）→ 评审通过后
  定稿入任务池；Bug 采用方案自动投递评审；普通需求未定稿仍拒绝评审且不自动投递。
- 全量 API 测试：`578 passed`（`cd api && uv run pytest -q`）。

## 真 e2e（本地 compose）

隔离 compose 项目（真实 `db + api + web` 容器，独立 PG 卷；API 为当前分支源码镜像）：

- 因共享 `http://127.0.0.1:8180` 同时被另一路部署/验证占用，本次隔离栈发布在 `8280`
  （同一份 `docker-compose.yml`，只覆盖端口；`api` 镜像由当前工作区源码构建）。
- 系统创建接口会真实调 GitLab 校验分支；隔离库用 seed SQL 预置研发组/系统
  （同样见下方），其余全部走真实 HTTP API 与页面按钮。

```sql
INSERT INTO dev_group (name, scan_enabled, auto_webhook, created_at)
VALUES ('E2E-Bug评审组', false, false, now());
INSERT INTO dev_system (group_id, gitlab_project_id, path, name, code_prefix,
                        default_branch, mr_target_branch, created_at)
VALUES (<group_id>, 990001, 'e2e/demo', 'E2E演示系统', 'E2E', 'master', 'nightly', now());
```

`runner` 侧用真实 `/api/runner/next` + `/api/runner/tasks/{id}/result` 协议回调，
分别完成 `plan_turn`（返回方案块）与 `egm_review`（返回通过报告），不直接改库。
Playwright 浏览器操作真实页面按钮：「采用此方案」→「发起轻量评审」→
「定稿此版并入任务池」。唯一旁路是页面自动请求的 QA 旁路接口（独立 origin 未启动
qa-api，返回 200 空列表，避免 401 踢回登录页）。

复跑：

```bash
docker compose -p vega-e2e-cf --env-file /tmp/e2e-cf.env \
  -f docker-compose.yml -f /tmp/e2e-cf.override.yml up -d --no-build db api web
E2E_BASE=http://127.0.0.1:8280 E2E_SYSTEM_ID=<system_id> node e2e-evidence/bug-plan-review-2026-12-23/verify.cjs
```

### 结果（`results.json`）

| 场景 | 接口 / 页面结果 |
|---|---|
| Bug 需求创建 | `POST /api/requirements` 200，`req_type=bug`，`REQ-E2E-2612-011` |
| 生成 / 采用方案 v1 | `plan_turn` 回调落 assistant 方案块 → 页面点「采用此方案」→ `POST /plan-versions` 200，v1 |
| Bug 轻量评审 | 页面点「发起轻量评审」→ `POST /plan/review` **200**（修复前 400）→ 评审行 running / mode=light；`docs=[]` |
| 评审完成 | runner 回调 `status=reviewed`、`findings=[]` → 评审 done、blockers=0 |
| Bug 定稿入任务池 | 页面点「定稿此版并入任务池」→ `POST /plan-versions/8/finalize` 200 → `status=confirmed`，创建 `TASK-REQ-E2E-2612-011-1` |
| 普通需求未定稿回归 | `POST /plan/review` **400**「需求文档未定稿，先定稿再评审方案」；页面无「定稿此版并入任务池」按钮 |
| 普通需求定稿后回归 | 定稿需求文档后「发起轻量评审」→ 200 → runner 通过 → 「定稿此版并入任务池」→ `status=confirmed`，创建 `TASK-REQ-E2E-2612-012-1` |

浏览器 console error：0。

### 截图

- `bug-01-plan-snapshot.png`：Bug 采用方案 v1 后的方案快照与「定稿此版并入任务池」按钮
- `bug-02-light-review-submitted.png`：点击「发起轻量评审」成功，结论卡片显示运行中（轻量评审）
- `bug-03-finalized-task-pool.png`：评审通过后定稿成功（已定稿、🎯 定稿、toast「方案 v1 已定稿，任务已入任务池」）
- `feat-01-unfinalized-doc-plan.png`：普通需求未定稿时方案快照没有评审/定稿入口
- `feat-02-review-submitted-after-doc.png`：普通需求文档定稿后发起轻量评审成功
- `feat-03-finalized-task-pool.png`：普通需求评审通过后定稿入任务池
