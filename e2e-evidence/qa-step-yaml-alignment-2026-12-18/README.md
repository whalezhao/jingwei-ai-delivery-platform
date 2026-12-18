# QA 用例页：步骤气泡与 YAML 同行对齐 + 调试弹窗首屏可见（2026-12-18）

对应反馈 item 111：
1. 步骤气泡和 YAML 没对齐，无法判断步骤与 YAML 节点的对应关系。
2. 调试弹窗打开时看不到下方调试页面。

## 改动

### `web/src/pages/qa/QaStepYamlPanel.tsx`
- 删除左右两列各自固定 `h-[460px]` 独立滚动与按比例 `syncScroll` / `scrollLock`，改为**单个滚动容器**（`qa-steps-scroll`，`max-h-[min(72vh,720px)]`），左右内容放进同一个 `grid md:grid-cols-2 md:items-stretch` 的行里，天然同步滚动、同一行 top/bottom 等高。
- 每个 `row.step` 行左侧渲染步骤气泡（`qa-step-bubble`、`data-step`、`STEP_TONES` 左边框、`qa-step-debug`、`StepOptionsForm`），右侧渲染对应的 YAML 块（`qa-yaml-block`、`data-step`、行号、字号）；两侧显示一致的「第 N 步 + kind」徽标与同色强调。
- 非步骤 YAML 行（`beforeEach`、`cases:`、`- name:` 等）也成行展示：左侧显示用例标题或 `YAML · L1–N` 标签，右侧保留原文与行号。
- `yamlRows` 匹配失败时，未定位到 YAML 的步骤仍单独成行展示气泡，右格提示「YAML 中未定位到对应步骤」（新增 i18n `qa.case.yamlStepUnmatched`）。
- 编辑模式改为全宽 `qa-yaml-editor` textarea（保留字号设置、复制、完成）；退出编辑恢复成对视图。
- 保留全部 testid：`qa-step-yaml-panel`、`qa-steps-col`、`qa-steps-scroll`、`qa-step-bubble`、`qa-step-debug`、`qa-yaml-col`、`qa-yaml-scroll`、`qa-yaml-editor`、`qa-yaml-block`。
- 小屏（<768px）单列上下堆叠，每个步骤气泡紧跟其 YAML 块。
- 工具栏按钮加 `whitespace-nowrap shrink-0`、YAML 列头 `flex-wrap`，窄列下按钮换行不竖排。

### `web/src/pages/qa/QaDebugModal.tsx`
- 弹窗主体不再整体 `overflow-auto`，改为 `md:flex-row md:overflow-hidden`：
  - 左侧 `md:w-[300px]`：错误/状态条、prompt（`qa-debug-prompt`，内部滚动）、回放列表（`md:flex-1 min-h-0`，列表自身 `overflow-y-auto`，去掉 `max-h-[150px]`）。
  - 右侧 `md:flex-1 min-h-0`：`qa-debug-iframe` 填满剩余高度（`min-h-[320px] flex-1`），未 ready 时显示占位。
- 顶部元信息压成紧凑一行（`flex-wrap` + `truncate`）；弹窗 `h-[min(88vh,900px)] max-h-[900px] max-w-[1280px]`，footer 关闭/结束调试始终可见。
- 保留全部 testid 与现有逻辑（创建/重放/消息/postMessage/停止/继续/重试/释放）。

### `web/src/i18n/locales/{zh,en}.ts`
- 新增 `qa.case.yamlStepUnmatched`（zh：`YAML 中未定位到对应步骤`；en：`Step not located in YAML`）。

## 验证

环境说明：本机 `localhost:8180` 由旧 main 镜像的 `vega-web-1` 容器提供，未覆盖共享容器；本轮用 worktree 的 Vite dev server（`http://localhost:5173`，`/api` 代理到 8180，QA API `http://localhost:8100`）做真实浏览器验证。主会话在 Docker 重建后可在 8180 复跑同样检查。

- `pnpm --dir web build`：通过（tsc + vite build）。
- 页面：`/qa/cases/c7c8f2f1-a499-4abf-a9c7-35097ec6d84f/ai`，Playwright Chromium，视口 1280×960 / 1440×900 / 700×900。
- 对齐：4 个步骤行左右气泡与 YAML 块 `top / bottom / height` 差值均为 **0px**（初始、滚动后、字号 +2、退出编辑后）；700px 下 4 个步骤全部上下堆叠，气泡与对应 YAML 块间距 8px。
- 滚动：仅外层一个滚动容器（1280 `scrollHeight/clientHeight = 1438/689`，1440 `1159/646`）；页面无横向溢出。
- 编辑模式：`qa-yaml-editor` 宽等于面板宽度（1280: 398px，1440: 558px），等宽字体。
- 调试弹窗（ready 后）：
  - 1280×960：iframe `top=173.6 bottom=841.4 height=667.8`，完整在视口内、footer 上方且 ≥320px；主体 `scrolls=false`。
  - 1440×900：iframe `top=170 bottom=785 height=615`，完整在视口内、footer 上方且 ≥320px；主体 `scrolls=false`。
  - prompt 文本与 `qa-debug-prompt-item` 保留（1 项）；关闭/结束调试按钮可见；点击结束后弹窗关闭（`terminateClosed=true`）。
- 已知限制：测试环境缺少 `MIDSCENE_MODEL_NAME` 等模型环境变量，回放时左侧显示既有 `prefixError`（Model configuration is incomplete），与本次布局改动无关。

## 截图

- `01-paired-{1280x960,1440x900}.png`：成对视图初始状态（同色边框、一致步骤徽标、等高对齐）。
- `02-paired-scrolled-{1280x960,1440x900}.png`：外层滚动后仍对齐。
- `03-yaml-edit-{1280x960,1440x900}.png`：YAML 编辑模式全宽 textarea。
- `04-debug-preparing-{1280x960,1440x900}.png`：调试弹窗准备中（iframe 区域占位）。
- `05-debug-ready-{1280x960,1440x900}.png`：调试弹窗 ready，iframe 首屏完整可见。
- `06-mobile-700.png`：窄屏上下堆叠、步骤紧跟对应 YAML。
- `result.json`：自动化测量明细（矩形位置、滚动指标、可见性）。
