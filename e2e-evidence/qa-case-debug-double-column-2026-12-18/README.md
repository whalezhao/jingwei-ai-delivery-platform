# AI 用例页：步骤 / YAML 双列同步 + 步骤气泡 + 调试弹窗 — 浏览器 e2e 证据

- 时间：2026-12-18
- 页面：`/qa/cases/c7c8f2f1-a499-4abf-a9c7-35097ec6d84f/ai`（用例「缓存中心监控 Top N 切换」，功能「缓存中心监控页面性能优化」）
- 页面地址：`http://localhost:8282/qa/cases/c7c8f2f1-a499-4abf-a9c7-35097ec6d84f/ai`（最终截图轮次；此前同一构建也在 8180 验证过双列、滚动同步与调试弹窗打开）
- 驱动脚本：Playwright（Chromium headless，1280×960），完整原始结果见 `result.json`
- 截图：`01` ~ `08`

## 实现前 vs 实现后

| 项 | 实现前 | 实现后 |
|---|---|---|
| 步骤 / YAML | 页签切换，一次只看列步骤或 YAML | 左右两列同时展示（273px / 273px，间距 12px，同一行）；窄屏（<md）上下排列，各自可滚动 |
| 滚动 | 无联动 | 任一列滚动按可滚动比例同步另一列（带 80ms 回写锁避免抖动） |
| 步骤呈现 | 表单卡片 | 聊天气泡卡片（圆角气泡 + 彩色左边框 + 序号 / `aiWaitFor` 类型标签 / 中文动作名 / 步骤文本 / 节点参数表单），参考 RequirementChat 气泡样式 |
| YAML 列 | 纯 textarea | 只读着色预览（行号、步骤色块、等宽字体、可调字号 10~18px、复制、编辑切换）；编辑态仍是等宽 textarea 并参与滚动同步 |
| 步骤调试 | 每步「试跑到这里」走 `POST /api/features/{fid}/ai/trial-run`，页内轮询 run 状态 | 每步「调试」按钮打开「步骤调试」弹窗：经经纬 playground 接口创建会话，自动重放前缀到目标步骤，内嵌调试浏览器 iframe；支持停止重放 / 继续重放 / 单步重试 / 新窗口打开 / 关闭弹窗保留会话 / 结束调试释放容器 |
| 旧试跑 | 有入口与 i18n | 页面无「试跑」文案与入口；后端 trial-run 接口、schema、旧试跑逻辑与相关 i18n 已删除（仍被调试试跑统计隔离复用的 `is_debug` run 基础设施保留） |

## 截图

| 截图 | 说明 |
|---|---|
| `01-ai-case-two-columns.png` | 双列同时显示：左侧 4 个步骤气泡（含 `aiWaitFor`/`aiAssert`/`aiAct` 类型、序号、步骤文本、参数表单、每步「调试」按钮），右侧 YAML 只读着色预览（行号 + 色块） |
| `02-yaml-edit-mode.png` | 点击 YAML 列「编辑」：切换为等宽 `TEXTAREA`（`font-family` 含 monospace），字号/复制/完成工具条可用 |
| `03-steps-scroll-synced.png` | 左列（步骤）滚动到 `scrollTop=180`（max 628）→ 右列 YAML 自动到 `scrollTop=56`（max 197），比例一致 |
| `04-yaml-scroll-synced.png` | 右列（YAML）滚动到 `scrollTop=148`（max 197）→ 左列步骤自动到 `scrollTop=472`（max 628），反向同步 |
| `05-debug-modal-preparing.png` | 点击第 1 步「调试」：弹窗打开（`步骤调试`，显示功能 / 用例名 / 用例 / 第 1 步 / 起始页 / 步骤 prompt），会话准备中，未提前渲染 iframe |
| `06-debug-modal-ready.png` | 会话 `ready`：显示重放列表 + 内嵌调试浏览器 iframe（`http://localhost:19030/...`，目标页 `http://host.docker.internal:8199` 已打开，prompt 已带入输入框） |
| `07-debug-modal-progress.png` | 自动重放第 1 步 `aiWaitFor 页面加载完成，显示缓存中心监控标题` → 状态「完成」；调试浏览器内可见目标页「缓存中心监控」与按钮输入区；无失败提示 |
| `08-after-terminate.png` | 点击「结束调试」：弹窗关闭并回到双列页面（`关闭= true`） |

## 操作与结果（对应 `result.json`）

1. 打开 AI 用例页，等待 `qa-step-yaml-panel` 与步骤气泡渲染：
   - 页面文本无「试跑」/「试跑到这里」（`initial.hasTrialText=false`）；
   - 步骤气泡 4 个（`qa-step-bubble`），「调试」按钮 4 个（`qa-step-debug`），YAML 块 6 个（`qa-yaml-block`）；
   - 布局：`sameRow=true`，步骤列宽 273、YAML 列宽 273、间距 12，均在视口内。
2. 滚动同步：
   - 左列 `scrollTop=180 / max 628` → 右列 `56 / 197`（约 0.287，符合比例）；
   - 右列 `scrollTop=148 / max 197` → 左列 `472 / 628`（约 0.752，符合比例）。
3. YAML 编辑态：点击「编辑」，`qa-yaml-editor` 可见且为 `TEXTAREA`、计算样式等宽（`yamlEdit.visible=true, tag=TEXTAREA, monospace=true`），再切回预览。
4. 调试弹窗：
   - 点击第 1 步「调试」→ 弹窗打开；准备中阶段 `hasIframeBeforeReady=false`（旧版本在 `ready` 前渲染 iframe 会拿到 502「调试台未就绪」并一直停在错误页，已修复为只在 `ready` 后渲染）；
   - `ready` 后：重放列表 1 项，iframe 存在且 src 指向 playground（`qa_token` 已脱敏），iframe 内为 midscene 调试台（“开始调试 / 在这里用自然语言操作当前页面…”）；
   - 自动重放：第 1 步状态「完成」，弹窗无失败提示；
   - 点击「结束调试」：弹窗关闭，成功释放 playground 会话。
5. 接口记录：会话创建 `POST /api/playground/sessions` → `ready` → 重放完成后 `POST .../complete` → 结束调试 `DELETE .../sessions/{id}`（单次释放）。

## 环境与备注

- 该轮最终截图的 web 由当前 worktree 构建（`docker build -f web/Dockerfile --build-arg VITE_QA_API_BASE=http://localhost:8100`，产物 chunk `QaCaseDraft-CiE2Wczu.js`），以独立容器 `vega-web:bob` 挂在 `vega_default` 网络的 8282 端口，避免与共用本地 compose（`/Users/han/github/vega` 的 `vega-web-1`/8180）互相覆盖；QA API 仍是 worktree 构建的 `aster-qa-api:vega`（`localhost:8100`），调试台 `vega-playground-1`（`localhost:19030`）。
- 调试重放使用环境变量里的 `MIDSCENE_MODEL_*`；本用例所属功能的环境默认没有任何变量，e2e 期间临时把系统 140 的模型配置（`MIDSCENE_MODEL_NAME/FAMILY/BASE_URL/API_KEY`，`API_KEY` 加密入库）写入该环境，验证完成后已删除，环境恢复为空。
- 若页面用 `127.0.0.1` 打开而调试台 iframe 在 `localhost:19030`，两侧不同站会导致网关 cookie 被拦截并 401；请统一用 `http://localhost:...` 打开（与既有 QaPlayground 页面一致）。
- 浏览器控制台仅有 3 条既有 playground 前端自身的非阻塞报错（一个 404、两条 `Session setup is not available for this playground`），不影响会话、重放与截图。
- 自动化验证：`cd qa && uv run pytest -q`（108 passed）、`uv run ruff check app worker.py tests` 通过；`cd api && uv run pytest -q`（350 passed）；`cd web && VITE_QA_API_BASE=http://localhost:8100 pnpm build` 通过。
