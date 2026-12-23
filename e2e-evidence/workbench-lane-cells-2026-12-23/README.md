# 工作台泳道图空白格修复（item 281）

数据来源：246 线上库的 `/api/workbench?group_id=1` 真实响应快照（本地 vega-api 连接 246 PG 读取，只读；快照见 `workbench-246-snapshot.json`，共 12 条需求，含 Bug 34/28/13/9/8、CI 失败 33/29、多仓 24/20、多轮返工 20、deploy_on=false 等场景）。

本地构建后用 Playwright 在 3200×1700 视口渲染 `/workbench`，对比 `origin/main`（29e0416）与修复分支：

- 修复前：`before-full.png` / `before-stats.json`。固定 10 列全部显示，但行内没有节点的列直接留白：测试用例列 0 张卡、部署列 1 张、自动合并列 1 张、CI 列 4 张；Bug 需求的定稿列和未到达阶段列整片空白。
- 修复后：`after-full.png` / `after-stats.json`。仅显示当前可见需求需要的 9 列（无在线需求，测试用例列隐藏）；所有可见格均有卡片，69 张弱化占位卡区分「未开始 / 不适用 / 未启用 / 未上线 / 旧轮次 / 见返工卡」，未到达阶段统一显示「未开始」，不再出现假运行态。
- 列覆盖（按卡片中心 x 聚合）：需求列 12；文档 14、方案 14、方案评审 14、部署 14、通知 14（12 条需求行 + 2 条返工历史行，每行每格都有卡）；开发/评审/CI/自动合并各 16（含多仓行按仓库分子行的卡片）。
- 页面无 console/page error。

复现：`node e2e-evidence/workbench-lane-cells-2026-12-23/capture.mjs http://127.0.0.1:<dist静态服务端口> <输出目录> <前缀>`（静态服务需对 `/workbench` 回退到 `dist/index.html`，脚本拦截 `/api/**` 返回快照）。
