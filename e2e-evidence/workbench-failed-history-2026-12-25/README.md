# 工作台历史失败/已取消任务折叠（item 217）

数据来源：构造 `payload.json`（形状与 `/api/workbench` 一致），模拟需求 12 的真实故障现场：

- 需求 12（`online`）：任务 10 已合并（MR !94），旧失败任务 11–14 共 4 次失败 + 1 张 `cancelled` 误派发任务。
- 需求 30（`confirmed`）：当前轮 3 次失败，无合并结果；只应保留最新的 `TASK-30-33` 为红卡，更早两次折叠。

本地构建后用 Playwright 在 3600×2200 视口拦截 `/api/**` 渲染 `/workbench`：

- `01-folded-full.png`：默认折叠态。需求 12 开发列只保留已合并任务卡 + 一行「历史失败 4 · TASK-12-14 … 展开」，4 张红卡和取消卡不再占位；需求 30 的最新失败仍单独显示红卡，更早两次汇总为「历史失败 2」。
- `02-expanded-full.png`：点击需求 12 的折叠行后展开全部 4 张历史失败红卡（每张含错误原因），再次点击「收起」恢复；需求 30 折叠行保持收起。
- `03-multi-repo-rework-regression.png`：用 `workbench-lane-fix-2026-12-23/workbench-246-snapshot.json` 的真实多仓/多轮返工数据重放，67 张卡、0 个折叠行，既有布局与连线不变。

`results.json` 记录断言：`beforeFolds[0]` 为「历史失败 4」且 `visibleCards: 0`，展开后 `visibleCards: 4`、`visibleFailedCards: 4`；`foldedErrors: []`、`regressionErrors: []`。

复现：

```bash
cd web && pnpm build
node e2e-evidence/workbench-lane-fix-2026-12-23/serve.mjs web/dist 4193
node e2e-evidence/workbench-failed-history-2026-12-25/capture.mjs http://127.0.0.1:4193
```
