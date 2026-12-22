# 非管理员修改角色不生效（item 137）

## 问题

非管理员在「人员 → 编辑人员」弹窗里修改角色并点保存，提示「已保存」，重新打开仍显示原角色（开发）。

根因：

- `web/src/pages/People.tsx` 的 `save()` 对非管理员主动删除了 `roles` 字段，后端收不到角色变更。
- `api/vega/routers/people.py` 的 `update_person` 非管理员分支里，`roles` 发生变化直接返回 403。

## 修复

- 前端：非管理员提交时不再删除 `roles`（仍删除 `is_admin` / `username` / `gitlab_username` / 密码等只读字段）。
- 后端：非管理员可修改自己的 `roles`，仍禁止改 `is_admin` / `octo_uid` / `gitlab_username` / `username`，改密码仍必须走修改密码接口。
- API 测试：`api/tests/test_roles_claim.py::test_roles_update_and_admin_fields_locked` 覆盖非管理员改 roles 200 且持久化、重新登录带新角色、改管理员字段仍 403、管理员仍可改 roles、非法角色 422。

## 验证

- `api`: `uv run pytest -q` → 429 passed
- `web`: `pnpm build` → 通过
- 真实 e2e（`check_people_roles.cjs`，真实 api + 真实 web + Chromium）：
  - API：非管理员 PUT `roles` → 200，列表与重新登录均为新角色；PUT `is_admin` / `username` → 403；管理员 PUT `roles` → 200。
  - UI：非管理员打开人员页，编辑自己，把角色从「开发」改为「产品」并保存（PUT 200），重新打开编辑弹窗显示「产品」，列表也更新为「产品」。

## 证据文件

- `before-edit.png`：修改前弹窗，角色为「开发」
- `after-reopen.png`：保存后重新打开弹窗，角色为「产品」
- `after-save-list.png`：保存后人员列表显示「产品」
- `results.json`：API 与 UI 断言结果
- `check_people_roles.cjs`：复现/验证脚本

## 跑法

```bash
# 在 api/ 下起临时 SQLite 实例（127.0.0.1:8180）
cd api
VEGA_DATABASE_URL=sqlite+aiosqlite:////tmp/vega-e2e-roles/vega.db \
VEGA_SECRET_KEY=dev-secret-change-me \
VEGA_ADMIN_PASSWORD="<admin-pass>" \
VEGA_DISABLE_SCHEDULER=1 \
uv run uvicorn vega.main:app --host 127.0.0.1 --port 8180

# 在 web/ 下起前端（127.0.0.1:5173，/api 代理到 8180）
cd web && pnpm dev --host 127.0.0.1 --port 5173

# 回到仓库根目录执行
VEGA_API=http://127.0.0.1:8180 VEGA_WEB=http://127.0.0.1:5173 \
VEGA_ADMIN_PASSWORD="<admin-pass>" \
node e2e-evidence/people-roles-non-admin-2026-12-22/check_people_roles.cjs
```
