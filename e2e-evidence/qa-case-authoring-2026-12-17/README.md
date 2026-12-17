# QA AI 用例页补齐目录树 / YAML 编辑 / 节点卡片选项 — 浏览器 e2e 证据

- 时间：2026-12-17（本地开发站 http://127.0.0.1:8180）
- 页面：`/qa/cases/c7c8f2f1-a499-4abf-a9c7-35097ec6d84f/ai`（用例「缓存中心监控 Top N 切换」，功能 `f4b76000-720c-4978-8d47-175621310ca8`）
- 构建：`cd web && VITE_QA_API_BASE=http://localhost:8100 pnpm build` 通过；`docker cp web/dist/. vega-web-1:/usr/share/nginx/html/` 后验证

## 实现前 vs 实现后

| 截图 | 说明 |
|---|---|
| `01-before-ai-case-page.png` | 基线：左侧只有 AI 对话，右侧 steps 仅是原始 YAML 文本，无目录树、无节点参数、无试跑 |
| `02-after-layout.png` | 三栏：左「用例目录」树（功能/用例/数量、搜索、新建用例）+ 中 AI 对话（原草稿能力保留）+ 右用例信息与步骤区 |
| `03-step-cards.png` | 节点卡片：`aiWaitFor` 显示 timeoutMs + context；`aiAssert` 显示 message + context；`aiAct` 显示 cacheable/deepLocate/effort + context；每卡片带「试跑到这里」与折叠 YAML |
| `04-step-options-edited.png` | 在卡片上修改后的状态：`aiAct` 开启缓存/深度定位、`effort=fast`、context；`aiAssert` message；`aiWaitFor` timeoutMs=20000 |
| `05-yaml-editor.png` | 切到 YAML 页签，改动已直接写回 YAML（options.cacheable/deepLocate/effort/context，aiAssert 的 message 同级键） |
| `06-trial-running.png` | 点击第 2 步「试跑到这里」：试跑中状态条、单步 Play 按钮 |
| `07-trial-result.png` | 试跑通过：状态条「通过」、第 1 步卡片 ✓ 通过（第 2 步 step_results 也 success） |

## 操作与结果

1. 打开 AI 用例页，确认基线缺口并截图 `01-before-ai-case-page.png`。
2. 目录树：
   - 显示当前系统功能树与用例数（2 个功能节点、当前功能下 1 条用例）。
   - 选中「缓存中心监控页面」（0 用例）时展示「暂无用例」与「新建用例」；点回当前功能恢复用例列表。
   - 搜索 `性能` 命中功能名；搜索 `Top` 命中当前功能下用例名；搜索 `不存在` 显示「没有匹配的功能或用例」。
   - 点击「新建用例」进入 `/qa/cases/new/:fid`，页面正常渲染（目录树保留）。
3. 节点卡片选项写回 YAML（YAML 为唯一数据源）：
   - `aiWaitFor`：`timeoutMs=20000`、`context=等待缓存中心监控页面加载完成`
   - `aiAssert`：#1 `message` + `context`；#2 `message=切换后应显示 20 且无报错` + `context`
   - `aiAct`：`cacheable=true`、`deepLocate=true`、`effort=fast`、`context=页面顶部的 Top N 下拉选择器`
   - 切到 YAML 页签确认生成文本；随后在 textarea 里把 `timeoutMs` 改为 `25000`，切回步骤页卡片输入框同步显示 `25000`（双向同步）。
4. 保存：点击「保存修改」，PATCH `/api/cases/{cid}`（`change_source: "ai_fix"`）成功，跳到 `/qa/cases/{cid}/edit` 并提示「已保存」；刷新 `/ai` 卡片回显所有选项值。
   - 保存后 `GET /api/cases/c7c8f2f1-a499-4abf-a9c7-35097ec6d84f` 的 `yaml_content` 落盘见 `saved-case-yaml.txt`。
5. 试跑：点击第 2 步「试跑到这里」，POST `/api/features/{fid}/ai/trial-run` 创建 run `a10c6ffd-8f50-494e-9ed3-7dd9878e04aa`，页面每 2s 轮询 `/api/runs/{run_id}`，最终 `status=succeeded`, `passed=1`, `failed=0`，`step_results=[{case_index:0,step:0,status:"success"},{case_index:0,step:1,status:"success"}]`。
   - 该 run 落库的 `debug_yaml` 见 `trial-run-debug-yaml.txt`，确认执行时使用的是含 `timeoutMs: 25000`、`context`、`message` 的编辑后 YAML。

## 备注

- 本地开发库中的用例 `c7c8f2f1-a499-4abf-a9c7-35097ec6d84f` 已保存上述选项（新增一个版本），以保留可复查状态。
- 额外自检：`stepYaml` 的 `parseStepOptions`/`updateStepOption` 通过 Node 断言脚本验证（aiAct/aiWaitFor/aiAssert 读回、显式 `cacheable: false`、清空 context/message 删除键、字符串简写展开为 prompt 块、空 options 清理、整行 flow 写法 `- aiAct: { ... }` 读回并展开为块写法）。
