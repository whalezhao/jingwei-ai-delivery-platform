# 工作台泳道图恢复固定阶段列、移除占位卡与通知负责人列（item 285）

数据来源：246 线上库 `/api/workbench?group_id=1` 真实响应快照（12 条需求，含 Bug、CI 失败、多仓、多轮返工、`deploy_on=true/false` 等场景，见 `workbench-246-snapshot.json`）。本地构建后用 Playwright 在 3200×1700 视口渲染 `/workbench`。

- 修复前（`before-full.png` / `before-stats.json`）：`main` 4827577（PR #133）的渲染结果，保存在原 `e2e-evidence/workbench-lane-cells-2026-12-23/` 的 after 产物中。固定列被裁成 9 个阶段列（无在线需求时隐藏「测试用例」），共 146 张卡，其中 69 张弱化占位卡（未开始/到达后自动展示、不适用/Bug 无需求定稿、未启用、旧轮次、见返工卡），并有「通知负责人」列。
- 修复后（`after-full.png` / `after-stats.json`）：
  - 表头固定 10 列：需求 → 需求定稿 → 技术方案 → 方案评审 → Agent 开发 → 代码评审 → CI → 自动合并 → 部署 → 测试用例；不再有「通知负责人」列。
  - `placeholderCount: 0`，无任何占位卡/占位文案（未开始、到达后自动展示、不适用、未启用、未上线、旧轮次、见返工卡、通知负责人命中数 0）。
  - 无 online 需求：部署、测试用例列表头仍显示，格内为空白（0 张真实卡）；不再渲染「未部署/未测试」类填充卡。
  - Bug 需求定稿列为空白：需求定稿列 8 张卡对应 8 条非 Bug 需求，4 条 Bug 需求该列无卡片。
  - 已到达阶段卡正常：需求 12、技术方案 14、方案评审 12、Agent 开发 8、代码评审 8、CI 4、自动合并 1（与 PR #121 真实卡片一致），返工/多仓子行与连线保持原语义。
  - 页面 `pageerror` / console error 为空，`errors: []`。

复现：

```bash
cd web && pnpm build
# 用任意支持 /workbench SPA 回退到 index.html 的静态服务托管 web/dist，例如
node e2e-evidence/workbench-lane-fix-2026-12-23/serve.mjs web/dist 4181
node e2e-evidence/workbench-lane-fix-2026-12-23/capture.mjs http://127.0.0.1:4181 <输出目录> after
```

脚本拦截 `/api/**` 返回快照（`/api/status` 返回最小合法聚合对象），依赖 `playwright-core` 与本机 Chromium；可用 `PW_CHROMIUM` 指定浏览器可执行文件。
