# 人工调整多页批量批注闭环（item 352）验证记录 · 2027-01-02

验证目标：真实前端 hash 路由下连续选择多个元素、跨页累积待发送批注、父页刷新后恢复草稿、引用当前页面、批量加入会话、点击会话中的批注/页面引用跳回对应预览页，以及 AI prompt 中带 route/url。

## 环境与命令

- 本地全栈：`cd api && uv run python ../e2e-evidence/fine-tune-annotation-loop-20270102/run_local_e2e.py --hold`
- 真实浏览器 e2e（Playwright Chromium，viewport 2560×1440）：`cd web && node ../e2e-evidence/fine-tune-annotation-loop-20270102/browser_check.mjs`
- 结果日志：`logs/browser.log`（`BROWSER E2E PASSED`）、`logs/stack.log`、`logs/fine-tune-prompt.txt`
- 截图：`screenshots/01-preview-initial.png` … `09-click-page-ref.png`

## 覆盖场景与结果

1. 在 `#/operation-log` 进入选择模式，连续选 2 个元素并填批注，选择模式保持开启，待发送计数 2。
2. 父页面输入 `#/report` 导航到第二页，选择模式与待发送列表保留，再选 1 个元素，计数 3 且列表带 `#/operation-log`、`#/report` 路由前缀。
3. 点预览后退按钮回到 `#/operation-log`，待发送仍为 3。
4. 刷新父页面后重新打开运行中的预览，iframe sessionStorage 恢复待发送 3 条；新增临时批注并删除，仍为 3 条。
5. 点「引用当前页面」生成页面引用 chip；点「添加到会话」批量同步 3 条元素批注，父页草稿 chip 带路由前缀。
6. 刷新父页后草稿 chip 仍在；发送回合后，回合 chip 含 4 条（页面引用 + 3 条元素批注），API 回合 annotations 的 route/url/kind 正确。
7. 点击回合中的 `#/report` 批注与「页面 #/operation-log」引用，预览分别切到对应页面。
8. 捕获的 AI prompt 包含两页 route、页面 url 以及「类型: 页面引用」。

## 自动化检查

- `cd api && uv run pytest -q` → 1046 passed
- `cd web && pnpm test -- fineTuneModel.test.ts` → 85 passed
- `cd web && pnpm build` → 通过
- `cd web && pnpm lint` → 0 errors（仅既有 hooks 警告）
- `cd web && pnpm format:check` → 通过

注：本次不部署 246 环境。
