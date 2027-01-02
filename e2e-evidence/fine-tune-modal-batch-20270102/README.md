# 人工调整弹出框 / 左右分栏 / 分辨率预设 / 批量批注（item 354）验证记录 · 2027-01-02

验证目标：人工调整默认以最大化弹框打开（左预览、右对话、可拖动分隔手柄并持久化百分比）；预览支持响应式 / 电脑 / 平板 / 手机预设且切换不重载 iframe、不丢待发送批注；预览端待发送列表与父页草稿按页面分组，支持连续多选、单条删除、清空、跨页批量加入会话并一次发送。

## 环境与命令

- 本地全栈：`cd api && uv run python ../e2e-evidence/fine-tune-modal-batch-20270102/run_local_e2e.py --hold`
- web dev：`cd web && VEGA_DEV_PROXY_TARGET=http://127.0.0.1:18220 pnpm dev --host 127.0.0.1 --port 5175`
- 真实浏览器 e2e（Playwright Chromium，viewport 2560×1440）：`cd web && node ../e2e-evidence/fine-tune-modal-batch-20270102/browser_check.mjs`
- 结果日志：`logs/browser.log`（`BROWSER E2E PASSED`）、`logs/stack.log`、`logs/stack.out`、`logs/web.out`、`logs/fine-tune-prompt.txt`
- 截图：`screenshots/01-modal-default-maximized.png` … `19-modal-reopened.png`

## 覆盖场景与结果

1. 打开人工调整：默认最大化弹框（`fine-tune-modal` 占满 2560×1440 视口，`role="dialog"` + `aria-modal="true"`），预览在左、对话在右，分隔手柄位于两者之间，初始比例 58%（`01`）。
2. 启动预览：响应式铺满容器（`02`），批注工具条与页面路由栏可用。
3. 拖动 `split-handle` 到约 68%：`localStorage.vf_split_pct=68`，预览区明显变宽，画布仍居中不溢出（`03`）。
4. 刷新父页并重新打开预览：分栏比例 68% 保留，布局一致（`04`）。
5. 预览端待发送：清空（1→0，发送按钮禁用）；同页连续选 2 个元素（选择模式保持、计数 2，`05`）；父页导航到 `#/report` 再选 1 个元素，共 3 条，列表带 route 与摘要、按钮「批量添加到会话 (3)」（`06`）。
6. 单条删除（4→3），预览后退回 `#/operation-log` 后待发送仍为 3。
7. 分辨率切换：`desktop-1440`（1440×900，`07`）、`desktop-1280`（1280×800，`08`）、`tablet-820`（820×1180，`09`）、`tablet-768`（768×1024，`10`）、`mobile-390`（390×844，`11`/`12`）、`mobile-375`（375×812，`13`），切回响应式恢复铺满（`14`）。每次切换 iframe `innerWidth/innerHeight` 精确变化、画布居中不溢出、探针 `window.__presetProbe` 证明 iframe 未重载、待发送 3 条保留。
8. 手机尺寸：工具条自动折叠为「批注 待发送 3 条 展开」，展开后 `.vega-tb-body` 可见、3 条待发送项、边界不超出 390×844。
9. 点「批量添加到会话 (3)」：父页草稿按页面分组（`#/operation-log` 2 条 + `#/report` 1 条），计数 3（`15`）；再加 1 条临时批注达 4 条并单条删除回 3（`16`）。
10. 点「发送全部批注」：回合 chip 含 3 条并带路由前缀（`17`），API 回合 annotations 为 3 条、routes 含两页、kind 均为 element；捕获的 prompt 含对应页面信息。
11. 还原普通视图（`18`，iframe 保留）→ 重新最大化（`19`）→ ESC 还原 → 关闭按钮还原；最终 `localStorage.vf_preview_preset=responsive`。

## 自动化检查

- `cd api && uv run pytest -q` → 1046 passed
- `cd web && pnpm test` → 89 passed（其中 `tests/fineTuneModel.test.ts` 13 passed）
- `cd web && pnpm build` → 通过
- `cd web && pnpm lint` → 0 errors（21 条既有 warnings）
- `cd web && pnpm format:check` → 通过

注：本次不部署 246 环境。
