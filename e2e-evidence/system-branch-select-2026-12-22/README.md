# 系统配置分支字段下拉选择 e2e 证据（2026-12-22）

覆盖：系统管理新增/编辑弹窗里三个分支字段改为可搜索下拉：

- **AI 开发基准分支**（`dev_base_branch`）：分组列出 GitLab 项目分支 + tag，可搜索、可手输、可清除（清除 = `null`，执行时回退默认分支），选 tag 可保存。
- **默认分支**（`default_branch`）、**MR 目标分支**（`mr_target_branch`）：只列分支（不列 tag），可搜索，保留手输（列表外值显示「使用 “…”」）。
- 后端 `GET /api/systems/gitlab-refs?group_id=&gitlab_project_id=` 返回 `{branches, tags, error}`；同名分支/标签按分支优先去重；未配置/不可达时 200 + 空列表 + 可读 error，不阻塞手输。

## 环境

- 临时 SQLite：`/tmp/vega-e2e-branch/e2e.db`（脚本清空重建）
- 本地 mock GitLab：`python3 e2e-evidence/system-branch-select-2026-12-22/mock_gitlab.py`，监听 `127.0.0.1:8199`
  - 项目 1001：分支 `master / develop / release/2026 / feature/ai-base`；标签 `develop / v1.0.0 / v2.3.1 / baseline-2026-12`（`develop` 同名用于验证去重）
- 种子：在 `api/` 下 `VEGA_DATABASE_URL=sqlite+aiosqlite:////tmp/vega-e2e-branch/e2e.db VEGA_SECRET_KEY=<fixture key> PYTHONPATH=. uv run python ../e2e-evidence/system-branch-select-2026-12-22/seed.py`
  - 研发组「分支下拉研发组」（`gitlab_base_url=http://127.0.0.1:8199`，token 加密存库）；「无 GitLab 组」无 token；系统 `team/alert-center`（项目 1001）
- API：`env -u NO_PROXY -u no_proxy VEGA_DATABASE_URL=... VEGA_SECRET_KEY=<同上> VEGA_ADMIN_USERNAME=admin VEGA_ADMIN_PASSWORD=vega VEGA_DISABLE_SCHEDULER=1 VEGA_EGM_AUTO_REVIEW=0 VEGA_EGM_AUTO_DRIFT=0 VEGA_PLAN_CRG_HTTP=0 uv run uvicorn vega.main:app --host 127.0.0.1 --port 8180`
- Web：`cd web && pnpm dev`（5173，`/api` 代理到 8180）
- 脚本：`E2E_BASE=http://localhost:5173 node e2e-evidence/system-branch-select-2026-12-22/check_branch_select.cjs`（Playwright headless，`--no-proxy-server`）

## 结果（`web_result.json` / `api_refs.json`）

`ok: true`，`failed: []`，`consoleErrors: []`：

1. 编辑弹窗打开「AI 开发基准分支」：分组为 `分支` / `标签（tag）`，分支 4 个 + tag 4 个（同名 `develop` 只出现一次）。
2. 搜索 `v2`：只剩 `v2.3.1`（及「使用 “v2”」手输项）；点击选中 `v2.3.1`。
3. 「默认分支」只有 `分支` 分组、无 tag；输入列表外 `hotfix/manual-branch` 出现「使用 “hotfix/manual-branch”」，Enter 选中。
4. 「MR 目标分支」点击选中 `release/2026`。
5. 保存 `PUT /api/systems/1` → 200；重新拉取系统：`dev_base_branch=v2.3.1`、`default_branch=hotfix/manual-branch`、`mr_target_branch=release/2026`。
6. 重开弹窗三字段回显一致；清除基准分支后占位符回退显示当前默认分支 `hotfix/manual-branch`；再保存 `dev_base_branch=null`，另两字段不变。
7. 直连接口：`gitlab-refs?group_id=1&gitlab_project_id=1001` → 200 `{branches:[4], tags:[3], error:null}`；`group_id=2`（无 token）→ 200 `{branches:[], tags:[], error:"研发组未配置 GitLab"}`。

## 截图

- `01-dev-base-dropdown.png`：基准分支下拉，分支与标签分组展示
- `02-dev-base-search-tag.png`：搜索 `v2` 过滤到 tag `v2.3.1`
- `03-default-branch-custom.png`：默认分支下拉仅分支 + 手输项
- `04-dialog-filled.png`：三个字段选中后的弹窗
- `05-saved.png`：保存成功
- `06-reopen.png`：重开弹窗回显 `v2.3.1 / hotfix/manual-branch / release/2026`

## 未覆盖 / 说明

- tag 作为 `dev_base_branch` 的执行链路（runner fetch tags、按 `refs/tags/<tag>` 建 worktree、从 tag commit 拉 feature 分支、tag 基准跳过 fetch+rebase）由后端 e2e 用例 `api/tests/test_dev_task_flow.py::test_dev_task_base_branch_tag` 覆盖，本地 e2e 无真实 GitLab/runner。
- 真实 GitLab 13.12 的 `/repository/branches|tags` 分页响应由 `api/tests/test_unit.py::test_list_branches_and_tags_paginate` 的 MockTransport 覆盖；本地为 mock GitLab HTTP 服务。
- 无表结构迁移：复用现有 `dev_base_branch / default_branch / mr_target_branch` 字段。
