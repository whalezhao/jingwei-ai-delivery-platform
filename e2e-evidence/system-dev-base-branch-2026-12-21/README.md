# 系统「AI 开发基准分支」配置 e2e（2026-12-21）

## 环境

- 临时 SQLite 库 `/tmp/vega-e2e-devbase/e2e.db`，`seed.py` 种入研发组、开发人员 `e2e_dev`（带 GitLab 身份）与系统 `team/alert-center`（`default_branch=master`、`mr_target_branch=nightly`，初始未配 `dev_base_branch`）。
- 临时 vega API `127.0.0.1:8180`：`VEGA_DISABLE_SCHEDULER=1 VEGA_EGM_AUTO_REVIEW=0 VEGA_EGM_AUTO_DRIFT=0 VEGA_PLAN_CRG_HTTP=0`。
- Vite dev `http://localhost:5173`（默认配置代理 `/api` 到 `127.0.0.1:8180`）。
- Playwright Chromium headless（1440×900，zh-CN），真实表单登录 `admin / vega`。

## 1. 系统弹窗配置、保存、清空回退（文件浏览器）

脚本 `check_dev_base_branch.cjs`，结果 `web_result.json`，截图：

- `01-dialog-filled.png`：编辑系统弹窗中「AI 开发基准分支」位于默认分支与 MR 目标分支之间，已填 `develop/ai-base`；下方说明文字「AI 开发拉取代码的基准分支，留空用默认分支」。
- `02-saved-list.png`：点击保存后 `PUT /api/systems/1 → 200`，弹窗关闭，列表出现「已保存」toast。
- `03-cleared-placeholder.png`：把字段清空保存后再次打开，`dev_base_branch` 为 `null`，输入框显示回退占位符 `master`（=默认分支）。

关键断言（`web_result.json` `checks.ok=true`）：

- 初始弹窗 `valueBefore=""`、`placeholder="master"`、`hint="AI 开发拉取代码的基准分支，留空用默认分支"`。
- 填 `develop/ai-base` 保存后 `GET /api/systems`：`dev_base_branch="develop/ai-base"`，`default_branch="master"`、`mr_target_branch="nightly"` 未变。
- 清空保存后 `dev_base_branch=null`；再次打开为空且 placeholder 仍是 `master`。
- 三次 `PUT /api/systems/1` 均为 200。

> 说明：`web_result.json` 里 `failed` 含 `/api/systems/1/gitlab-environments` 502（种子研发组 GitLab 地址为假域名，弹窗顺手拉的部署环境列表失败），与保存流程无关；编辑保存 / 回显 / 清空断言均通过。`consoleErrors` 即该请求的浏览器日志。

## 2. AI 开发任务基准分支使用系统配置值（真实 HTTP + runner_task payload）

脚本 `check_task_payload.py`，结果 `payload_result.json`。用 `e2e_dev` 走真实 API：建需求 → 认领 → 存方案版本 → 定稿入队 `dev_task`，再直接读取 SQLite `runner_task.payload`：

- 系统配置 `dev_base_branch=develop/ai-base` 时（需求 `REQ-ALT-2612-006` / 任务 `TASK-REQ-ALT-2612-006-1`）：
  - `payload.base_branch = "develop/ai-base"`
  - `payload.default_branch = "master"`（未被污染）
  - prompt 含：`项目：team/alert-center（基准分支 develop/ai-base，工作分支 feature/alt/e2e_dev/REQ-ALT-2612-006/t1，已为你准备好 worktree）`
- `PUT /api/systems/1 {"dev_base_branch": ""}` 清空后（需求 `REQ-ALT-2612-007`）：
  - `payload.base_branch = "master"`（回退默认分支）
- 最后恢复配置为 `develop/ai-base`；`payload_result.json` `checks` 全为 `true`、`ok=true`。

## 未真跑 `claude -p` 开发任务的原因

本机没有可用的真实 GitLab 仓库与 agent-memory/LLM 凭证（种子 GitLab 地址为 `http://gitlab.e2e.test`），无法让 runner 真正 clone 仓库、建 worktree 并运行模型。runner 侧取基准分支的代码路径未改动且已有测试：`api/vega/runner.py:1065` 为 `base = payload.get("base_branch") or payload["default_branch"]`，随后以 `refs/heads/{base}` 建 worktree（`api/vega/runner.py:1084`）。本证据已证明入队 payload 中 `base_branch` 与配置值一致，且未配置/清空时回退 `default_branch`。

## 复现

```bash
# 1) 种子 + 起 API（api/ 下）
cd api
VEGA_DATABASE_URL='sqlite+aiosqlite:////tmp/vega-e2e-devbase/e2e.db' VEGA_SECRET_KEY='<任意固定值>' \
  VEGA_DISABLE_SCHEDULER=1 PYTHONPATH=. uv run python ../e2e-evidence/system-dev-base-branch-2026-12-21/seed.py
env -u NO_PROXY -u no_proxy VEGA_DATABASE_URL='sqlite+aiosqlite:////tmp/vega-e2e-devbase/e2e.db' \
  VEGA_SECRET_KEY='<同上>' VEGA_ADMIN_USERNAME=admin VEGA_ADMIN_PASSWORD=vega \
  VEGA_DISABLE_SCHEDULER=1 VEGA_EGM_AUTO_REVIEW=0 VEGA_EGM_AUTO_DRIFT=0 VEGA_PLAN_CRG_HTTP=0 \
  uv run uvicorn vega.main:app --host 127.0.0.1 --port 8180

# 2) 起 Vite dev（web/ 下，默认 5173，代理 /api 到 8180）
cd ../web && pnpm dev

# 3) 跑浏览器与 payload 校验（仓库根目录）
E2E_BASE=http://localhost:5173 node e2e-evidence/system-dev-base-branch-2026-12-21/check_dev_base_branch.cjs
cd api && uv run python ../e2e-evidence/system-dev-base-branch-2026-12-21/check_task_payload.py
```
