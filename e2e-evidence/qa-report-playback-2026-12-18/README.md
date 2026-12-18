# 执行报告页恢复「关键帧回放」与「AI 执行明细」— 真实浏览器验收

日期：2026-12-18　分支：`feature/fix-qa-report-keyframes`

## 根因（两条链路都断了）

1. **前端批次报告页从未接入**：从执行列表/执行详情「报告」进入的是 `/qa/executions/:bid/report`
   （`web/src/pages/qa/QaBatchReport.tsx`，PR #38 新增的 5 张卡），它只调用 `/api/batches/{bid}`、
   `/ai-check`、`/report-signoff`，从未请求 `/report-structured`，因此没有关键帧播放器和 AI 执行细节；
   旧 run 报告页 `/qa/runs/:rid/report`（`web/src/pages/QaReport.tsx`）一直保留完整实现，但新 run 的报告入口
   依赖 `run.report_available`。
2. **后端报告落盘被 midscene 1.18 打坏**：`@midscene/test` 1.18.2（`49602f2` 升级）把 `projectRoot`
   定为 config 所在目录（`<runner_root>/.runs/<run_id>`），而 `MIDSCENE_RUN_DIR` 还是相对路径
   `.runs/<run_id>/midscene_run`（`qa/app/runner/staging.py` `runner_relative_run_dir`），
   `path.resolve(projectRoot, ...)` 产出双重嵌套
   `<work_dir>/.runs/<run_id>/midscene_run/report/midscene-e2e-<id>.html`。
   `relocate_report` 只查 `<runner_root>/midscene_run/report/`，`_report_html` 只查
   `<work_dir>/midscene_run/report/midscene-e2e-*/index.html` 与 `playwright-*.html`，
   于是 `run.report_html_path` 恒为 NULL → 不生成 `markdown/report.json` →
   `/api/runs/{id}/report-structured` 404、`/api/batches/{bid}/report-structured` `available=false`，
   批次聚合报告 `merge-reports.mjs` 也无输入可用。

## 改动

- **后端**（`qa/app/runner/staging.py`、`qa/worker.py`、`qa/scripts/probe_run.py`）
  - `runner_relative_run_dir` → `midscene_run_dir(staged)`，返回绝对路径 `str(staged.run_dir)`；
    1.18 的 `projectRoot` 解析与旧版 cwd 解析都接受绝对路径。
  - `relocate_report` 同时扫描 `staged.report_dir` 与 legacy `<runner_root>/midscene_run/report`，
    兼容 `midscene-e2e-<id>.html` 单文件与 `<id>/index.html` 目录，且幂等（源即目标时不重复移动）。
  - `_report_html` 兜底匹配 `midscene-e2e-*.html`。
  - 单测：`qa/tests/test_features.py` 新增 3 条（1.18 布局搬迁、已就位目录幂等、绝对路径）。
- **前端**
  - `web/src/pages/QaReport.tsx` 抽出 `QaReportView({ report, assetUrl })`（回放/灯光箱/AI 明细、
    步骤展开、用量折叠），资源 URL 通过 `assetUrl` 注入，原 run 报告页行为不变。
  - 新增 `web/src/pages/qa/reportSource.ts`：`loadBatchReport` 依次尝试批次聚合
    `/api/batches/{bid}/report-structured` → 单 run `fallback_run_id` → `/api/runs/{fid}/report-structured`，
    返回对应资源前缀（`/api/batches/{bid}/report-assets/` 或 `/reports/{fid}/markdown/`）。
  - `web/src/pages/qa/QaBatchReport.tsx` 在「执行明细」后插入「关键帧回放与 AI 执行细节」卡，
    刷新按钮联动；无报告时不渲染，原页面功能不变。
  - i18n：zh/en 新增 `qa.report.secPlayback`。
  - 单测：`web/tests/reportSource.test.ts` 4 条（node:test）。

## 验收环境

- 真实浏览器：agent-browser（Chrome）打开 worktree Vite dev `http://localhost:5173`；
  `qa-api` 为本机 compose 的 `:8100`（未改任何容器、未改 DB、无迁移）。
- 页面：`http://localhost:5173/qa/executions/72479411-5bc7-4d14-a7ab-1f3cc7b640f8/report`
  （name `REQ-APP_CISDIGIT-2612-002`，本地最新批次，唯一 run `0e5da3bc-c444-483c-af8e-7383b329597c`）。
- 数据来源：该 run 受 1.18 路径 bug 影响，真实报告停在
  `/app/runner/.runs/0e5da3bc-.../.runs/0e5da3bc-.../midscene_run/report/midscene-e2e-20261218042433-13fa6b71.html`
  （`report_html_path` 仍为 NULL，未动数据库）。为验证批次报告链路，在 `vega-qa-worker-1` 容器内用真实
  runner 脚本对这份真实 HTML 执行：
  `cd /app/runner && node scripts/report-to-markdown.mjs <html> /tmp/qa-report-test`，
  再把产物复制到该批次的
  `/app/runner/.runs/0e5da3bc-.../batch-report/markdown/{report.json,report.md,screenshots/}`
  （`_batch_report_dir` 正是从这里读）。产物内容为真实的 1 条用例、5 步骤、11 关键帧、4 次执行明细。

## 验证结果

| 检查 | 结果 |
|---|---|
| `GET /api/batches/72479411.../report-structured` | `available=true`，stats：cases 1 / steps 5 / keyframes 11 |
| 图片资源 `/api/batches/.../report-assets/screenshots/*.jpeg` | 200，页面内 12 张图（11 帧 + 灯箱）均 `naturalWidth=1280` |
| 自动播放 | 播放索引自动推进到 `11 / 11`（4x，225ms/帧） |
| 暂停 / 上一帧 / 下一帧 | 暂停停在 `11 / 11`，上一帧 → `10 / 11`；播放/暂停按钮 aria-label 正确切换 |
| 灯箱 | 点击主图打开 `role=dialog[aria-modal=true]`，`Esc` 关闭；左右键/关闭按钮沿用既有实现 |
| AI 明细 | 点击「AI 明细」tab `aria-selected=true`；5 个步骤的「执行明细」按钮；点击第 1 步展开显示「收起明细」、参数、输出 |
| 模型用量 | 折叠行「模型用量 · 6 调用 · 21,944 Token 合计 · 13.7s」 |
| 既有卡片 | 概况/范围/执行明细/失败与 AI 诊断/签章均正常显示，无回退 |

截图：

- `01-playback-paused.png` — 回放 tab：暂停在 10/11，步骤 chips、缩略图胶片条、主图。
- `02-ai-detail-expanded.png` — AI 明细 tab：第 1 步展开「收起明细 / 参数 / 输出」，其余步骤含 thought 与「在回放中查看」。
- `03-playback-card.png` — 「关键帧回放与 AI 执行细节」卡片整体（回放中，11/11）。

## 本地命令（已通过）

```bash
cd qa && uv run pytest -q                  # 111 passed
cd qa && uv run ruff check app worker.py scripts/probe_run.py tests/test_features.py   # No issues
cd web && pnpm test                        # 9 passed（4 新 + 5 旧）
cd web && pnpm build                       # tsc -b && vite build 成功
```
