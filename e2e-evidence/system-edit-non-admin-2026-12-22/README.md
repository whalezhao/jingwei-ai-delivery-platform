# 系统编辑权限放开：管理员 / 系统负责人 / 技术负责人 / 测试负责人（2026-12-22）

## 背景与改动

- 原状：`PUT /api/systems/{system_id}` 只允许管理员（`require_admin`），非管理员在编辑弹窗保存后只看到底部错误「需要管理员权限」；前端编辑按钮对所有用户可见。
- 后端 `api/vega/routers/systems.py`：新增 `can_edit_system(db, me, system_id)`（管理员，或该系统 `SystemOwner` / `SystemPM` / `SystemQaOwner` 之一）；`PUT` 改用 `current_person` + 该函数校验，无权限返回 403「需要管理员或该系统负责人/技术负责人/测试负责人权限」；`system_to_out` 增加 `can_edit` 字段，`GET /api/systems` 列表按当前登录人返回 `can_edit`，`POST /api/systems`（创建）仍限管理员，`DELETE` 仍限管理员。
- 后端 `api/vega/schemas.py`：`SystemOut` 增加 `can_edit: bool = False`。无 DB 迁移（仅接口返回字段，旧客户端忽略新字段）。
- 前端 `web/src/pages/Systems.tsx`：编辑按钮按 `r.can_edit || isAdmin()` 显示（优先后端 `can_edit`）；无权限用户保持只读，不再出现编辑入口；新建/删除仍仅管理员。

## 自动化验证

- 后端：`cd api && uv run pytest tests/test_system_edit_permissions.py -q` → 2 passed
- 后端全量：`cd api && uv run pytest -q` → 422 passed in 25.88s
- 前端：`cd web && pnpm install --frozen-lockfile && pnpm build` → 成功（仅既有 chunk size 警告）
- 单测覆盖：管理员可改；系统负责人/技术负责人/测试负责人各自可改并持久化（分支、前缀、审计/放行、部署映射、AM、人员集合）；人员集合变更后新负责人立即有权限、被移出负责人立即 `can_edit=false` 且 PUT 403；无关普通用户 403；创建/删除仍仅管理员。

## 真实 e2e（本地临时 SQLite + uvicorn :8180 + Vite :5173 + Playwright Chromium）

脚本：`check_system_edit.cjs`（结果见 `results.json`，截图 `owner-edit.png` / `outsider-readonly.png`）。

- 种子：管理员 + 4 个非管理员账号（owner / tech_lead / qa_owner / outsider），1 个研发组 + 1 个系统（三类负责人分别绑定前三人）。
- API 检查（`results.json` → `apiChecks`）：
  - `GET /api/systems` 的 `can_edit`：admin / owner / tech_lead / qa_owner 均为 `true`，outsider 为 `false`。
  - outsider `PUT` → `403`，detail「需要管理员或该系统负责人/技术负责人/测试负责人权限」，系统名未被修改。
  - admin `PUT` → `200`，修改系统名成功。
  - tech_lead `PUT` → `200`，`dev_base_branch`、`mr_target_branch`、`audit_prefixes`、`auto_approve_prefixes`、`tech_lead_person_ids` 持久化正确。
  - qa_owner `PUT` → `200`，`am_agent_id`、`qa_owner_person_ids` 持久化正确。
  - owner `PUT` → `200`，`deploy_refs`、`deploy_env_map`、`am_team_id` 持久化正确。
- UI 检查（`results.json` → `uiChecks`）：
  - 非管理员 owner 登录 `/systems`：行内「编辑」按钮可见；打开弹窗把「系统名」改为 `<系统名>-owner改` 并保存 → `PUT /api/systems/{id}` 返回 `200`（响应 `can_edit=true`），重新打开弹窗回显新名称（`owner-edit.png`）。
  - 非负责人 outsider 登录 `/systems`：该行无「编辑」按钮（`edit_button_count: 0`），仅只读操作项（`outsider-readonly.png`）。

## 跑法

```bash
# 1) 启动临时 API（在 api/ 下，临时 SQLite 与管理员密码自定）
cd api
VEGA_DATABASE_URL="sqlite+aiosqlite:////tmp/vega-e2e/vega.db" \
VEGA_SECRET_KEY="<任意本地测试值>" \
VEGA_DISABLE_SCHEDULER=1 VEGA_ADMIN_USERNAME=admin VEGA_ADMIN_PASSWORD="<admin-pass>" \
VEGA_OCTO_API_URL="" VEGA_OCTO_BOT_TOKEN="" VEGA_API_URL="http://127.0.0.1:8180" \
uv run uvicorn vega.main:app --host 127.0.0.1 --port 8180

# 2) 启动前端（Vite 代理 /api 到 127.0.0.1:8180）
cd web && pnpm dev --host 127.0.0.1 --port 5173

# 3) 运行脚本（脚本内的 Chromium 路径按本机调整）
VEGA_ADMIN_PASSWORD="<admin-pass>" node e2e-evidence/system-edit-non-admin-2026-12-22/check_system_edit.cjs
```
