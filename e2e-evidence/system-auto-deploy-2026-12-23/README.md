# 系统「是否支持自动部署」开关 / 虚拟部署验证（item 316）

## 验证方式
- 前端：本地真实前端（`web` Vite dev，`http://127.0.0.1:5180`）+ Playwright（Chromium）。
- 系统配置弹窗：拦截 `/api/systems` 返回与 `SystemOut` 同构快照，点击真实「编辑」→ 取消勾选「支持自动部署」→ 点击「保存」，校验真实 `PUT /api/systems/59` 请求体携带 `"auto_deploy": false`。
- 工作台：拦截 `/api/workbench` 返回与 `api/vega/routers/workbench.py` 同构快照（app 真实部署 nightly + fe 虚拟部署 `virtual:true, mapped:true, environment:"virtual"`，两仓 MR 已合并），校验 fe 行渲染绿色「虚拟部署」徽标与「无需部署（虚拟部署）」，不出现「未部署 / 环境未映射」。
- 后端链路（真实 SQLite + API 路由/轮询/终态门槛）：`api/tests/test_auto_deploy.py` 覆盖默认值 true、create/update（含显式 false）、`auto_deploy=false` 在 `merge_poll` / `try_autoflow` / MR webhook 合并后生成且仅生成一次虚拟部署、`auto_deploy=true` 不生成、虚拟部署满足 `terminal._gate` / `deployment_blockers` 部署门槛、多仓须全部部署齐才触发 QA、无 QA 测试任务走 `no_cases` 直接终态、工作台返回 `virtual/mapped/deploy_on`。

## 结果
- Playwright 全部检查通过，见 `results.json`（无控制台错误、无失败请求）。
- 截图：
  - `01-system-auto-deploy-modal.png`：编辑系统弹窗，「MR 目标分支」下方新增「是否支持自动部署」，默认勾选。
  - `01b-system-auto-deploy-unchecked.png`：取消勾选「支持自动部署」。
  - `02-workbench-virtual-deploy.png`：fe 行 MR 合并后出现绿色「虚拟部署」卡（无需部署（虚拟部署）），app 行仍显示真实部署 nightly。
- `cd api && uv run pytest -q`：958 passed。
- `cd web && pnpm build`：通过。

## 复现
```bash
cd web && pnpm dev --host 127.0.0.1 --port 5180 --strictPort
E2E_BASE=http://127.0.0.1:5180 node e2e-evidence/system-auto-deploy-2026-12-23/verify.cjs
```
