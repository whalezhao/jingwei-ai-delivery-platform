# 工作台多仓行部署错配 / 连线验证（item 311）

需求 34（`REQ-APP_CISDIGIT-2612-010`）同构快照：两个系统 `app`（系统 63，MR !103 已合并）与
`fe`（系统 59，MR !261 已合并），只有 `app` 有 nightly 部署事件（sha `5e290d1`、deployed_at 17:15 回放），
顶层 `req.deploy` 是 `app` 的部署汇总，`fe` 的 `sys.deploy` 为 `null`（与 `/api/workbench` 实际返回一致）。

## 运行

本地 `web` dev server + Playwright 拦截 `/api/*` 返回同构快照，不依赖线上/246：

```bash
cd web && pnpm dev --host 127.0.0.1 --port 5180 --strictPort
node e2e-evidence/workbench-multi-deploy-2026-12-23/verify.cjs
```

## 结果

- `01-fe-not-deployed.png`：app 行显示「已部署 nightly 5e290d1」且有绿色合入→部署连线；fe 行显示「未部署」，
  不再借用 app 的部署卡，MR !261 与部署之间没有已部署态连线。
- `02-fe-deployed.png`：fe 仓后来也有自己的部署事件（`9f8e7d6`）时，部署卡显示自己的部署，MR !261 → 部署
  绿色连线出现，且不显示 app 的 `5e290d1`。
- 两次运行 `failed=[]`、`consoleErrors=[]`，DOM 文本断言见 `results.json`。
