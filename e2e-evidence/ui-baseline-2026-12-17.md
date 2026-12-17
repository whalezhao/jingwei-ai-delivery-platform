# 经纬（vega）UI/可用性/性能 现状基线（优化前）— 2026-12-17

- 时间：2026-12-17 09:10–09:40 CST
- 代码版本：main `b04ebbe`（web 容器 `vega-web-1` 创建于 08:49，晚于该 commit；api/qa 为 12-16 镜像）
- 环境：本机 Docker compose 项目 `vega`，`http://127.0.0.1:8180`（web+api 同源 nginx）、`http://127.0.0.1:8100`（qa-api）
- 账号：本机 admin（`person_id=1`，admin 角色），token 由 `/api/auth/login` 获取并注入 `localStorage.vega_token`
- 工具：`agent-browser`（交互/截图/网络排查）+ Playwright（headless chromium，**每条路由新建 browser context = 冷缓存** 采集性能数据）
- 原始数据：`e2e-evidence/ui-baseline-2026-12-17/baseline-desktop.json`、`baseline-mobile.json`
- 复测脚本：`e2e-evidence/ui-baseline-2026-12-17/measure.cjs`（用法见文末）
- 截图：`e2e-evidence/ui-baseline-2026-12-17/*.png`（桌面 `cold-*.png`，窄屏 `m2-*.png` / `m-*.png`，交互 `inter-*.png`）

## 一、结论摘要（先行）

1. **有 2 个页面当前直接报 500 且界面误显示为「空数据」**：`/workbench`（`GET /api/workbench` 500）与 `/tasks`（`GET /api/dev-tasks` 500）。
   根因是本机 vega 库缺列 `dev_task.dispatch_error`（`deploy/migrations/2026-12-02-dispatch-error.sql` 未在本机库执行；`api/vega/models.py:388` 已有该字段），不是前端代码问题。
   但前端把 500 吞掉后展示了「暂无进行中的需求 / 暂无数据」，用户无法区分「没有数据」和「接口失败」——错误态缺失，需在优化中补错误提示。
2. **单包未压缩、无缓存头的首次加载成本高**：首屏冷加载固定 ~1.9 MB（`script 1634KB` + `link 134KB` + `css(font) 52KB` + `fetch 88KB`）。
   - `index-CL9OqdmC.js` 1,554,058 B（gzip 458 KB）/ `index-CTxK5Ipg.css` 137,095 B（gzip 25 KB），**所有路由打成一个 bundle，无路由级分包**；
   - nginx（`deploy/nginx.conf`）**未开启 gzip/br，也没有 `Cache-Control`**（仅 ETag/Last-Modified），`/grok-ball.js`（118 KB，`web/src/components/GrokBall.tsx:28`）每次整包重新下载；
   - 本机 loopback 下 DCL 45–89ms、LCP 88–220ms；真实网络下 1.9 MB 未压缩体积会直接放大首屏。
3. **N+1 请求严重**：`/systems` 与 `/qa/features` 对**全部 71 个系统**逐个请求 `/api/systems/{id}/features/case-counts`（`web/src/pages/Systems.tsx:144`、`web/src/pages/qa/QaFeatures.tsx:63`）。
   实测 `/systems` 82 次 API（71 次 case-counts），`/qa/features` 151 次 API（case-counts 被触发 142 次，effect 重复执行）；应改为服务端批量接口或一次聚合。
4. **多页重复拉同一份全量列表**：几乎所有页面都会额外请求 `/api/people`（41KB）、`/api/systems`（31KB），部分页面这两个接口还**各打 2 次**（如 `/systems`、`/people`，实测 `2 200 /api/people`、`2 200 /api/systems`），且无客户端缓存。
5. **表格横向溢出**（1440×900 下需横向滚动，右侧列被藏）：
   - `/reqs` 表宽 1515 / 容器 1154；`/systems` 1720 / 1154（14 列）；`/qa/tasks` 1570 / 1154；`/qa/executions` 1640 / 1154；`/groups` 1250 / 1154；`/tasks` 1272 / 1154。
6. **窄屏（390×844）**：`/qa` 整页横向溢出（`scrollWidth 588 > 390`，QA 顶部 tab 行不换行/不滚动）；状态栏右侧「Agent-Memory 已启用」被裁切；其余页面页面级无溢出，但大表格只能内部横向滚动。
7. **侧栏 1440×900 下 17 项菜单放不下**：导航区可滚动（scrollHeight 804 / clientHeight 679），首屏只看到「项目」，`研发组/系统/人员` 在滚动区外，且左下角 AI 表情球占据侧栏底部约 110px。
8. **可读性/文案截断**：多处表头/单元格被省略号截断（`/tasks` 表头「任…」、`/qa/tasks`「功能 / …」、`/qa/workers`「执行中…」、`/qa/executions`「无需 AI 分…」、`/people` GitLab 用户名/LLM 列、`/reqs` 迭代版本列被挤出视口）。
9. **`/qa/stats` 默认选中系统的数据恒为空**：默认取 `/api/systems` 返回的第一个系统（`app-cisdigital-base-adapter`，无任何执行记录），进入统计页全是 0/「—」（`web/src/pages/qa/QaStats.tsx:131`）。
10. **导航冗余**：侧栏已有「测试」8 项，每个 QA 页面顶部又重复一套相同的 tab（总览/功能/测试任务/执行记录/统计/流程编排/调试器/执行器），占用首屏高度。
11. **安全提示**：`/integrations` 凭证页直接以明文展示各研发组 Webhook Secret（有复制按钮），属管理员页可接受但建议默认掩码（P2，仅提示，未做改动）。

## 二、冷缓存逐路由性能基线（桌面 1440×900，新建 context 每次）

采集方式：Playwright `chromium` headless，每条路由新建 `browserContext`（空缓存），`addInitScript` 注入 token 与 LCP/CLS observer，`goto(route, waitUntil='load')` 后等待 2.2s 读取 Navigation Timing / Resource Timing / DOM 统计；截图在等待后抓取（视口）。（脚本 `measure.cjs`，JSON 见 `baseline-desktop.json`。）

| 路由 | TTFB ms | DCL ms | load ms | LCP ms | 资源数 | 传输 KB | API 次数/字节 | DOM 节点 | 失败请求 | 页面错误 |
|---|---|---|---|---|---|---|---|---|---|---|
| /workbench | 9 | 68 | 69 | 180 | 18 | 1973 | 12 / 149KB | 1838 | **500 /api/workbench** | H2: HTTP 500 |
| /reqs | 4 | 47 | 47 | 96 | 16 | 1909 | 10 / 88KB | 1303 | - | - |
| /reqs/13 | 4 | 43 | 43 | 220 | 19 | 1937 | 13 / 113KB | 1079 | - | - |
| /tasks | 4 | 50 | 50 | 104 | 14 | 1895 | 8 / 72KB | 944 | **500 /api/dev-tasks** | H2: HTTP 500 |
| /qa | 3 | 45 | 45 | 164 | 16 | 1894 | 10 / 83KB | 643 | - | - |
| /qa/features | 4 | 50 | 50 | 104 | 157 | 1894 | **151** / 85KB | 953 | - | - |
| /qa/features/:fid | 5 | 48 | 48 | 152 | 17 | 1894 | 11 / 75KB | 574 | - | - |
| /qa/tasks | 5 | 47 | 47 | 96 | 14 | 1894 | 8 / 74KB | 669 | - | - |
| /qa/executions | 5 | 47 | 47 | 104 | 15 | 1894 | 9 / 93KB | 1487 | - | - |
| /qa/executions/:bid | 5 | 47 | 47 | 164 | 15 | 1894 | 9 / 74KB | 581 | - | - |
| /qa/flows | 3 | 43 | 43 | 88 | 13 | 1894 | 7 / 72KB | 444 | - | - |
| /qa/debuggers | 4 | 49 | 49 | 116 | 13 | 1894 | 7 / 72KB | 653 | - | - |
| /qa/workers | 5 | 64 | 64 | 120 | 14 | 1894 | 8 / 72KB | 523 | - | - |
| /qa/stats | 11 | 89 | 89 | 192 | 21 | 1894 | 15 / 85KB | 1202 | - | - |
| /projects | 6 | 51 | 51 | 108 | 16 | 1936 | 10 / 113KB | 505 | - | - |
| /groups | 7 | 50 | 51 | 104 | 18 | 1938 | 12 / 114KB | 509 | - | - |
| /systems | 3 | 45 | 46 | 96 | **88** | 1966 | **82** / 144KB | 1076 | - | - |
| /people | 7 | 46 | 46 | 92 | 25 | 1942 | 8 / 112KB | 1116 | - | - |
| /nodes | 6 | 51 | 51 | 100 | 14 | 1895 | 8 / 72KB | 481 | - | - |
| /integrations | 5 | 52 | 53 | 144 | 19 | 1961 | 13 / 137KB | 746 | - | - |

说明：
- `/code-stats` 不是独立路由（`web/src/App.tsx:570-614` 无此 Route），访问会被 `*` 重定向到 `/workbench`，已从清单剔除。
- 传输体积中每次冷加载固定包含：`index-*.js` 1518KB + `index-*.css` 134KB + `grok-ball.js` 116KB + 字体 52KB（合计 ~1.8MB），再叠加各页 API 响应；nginx 未压缩，实际传输即此大小（无 `Content-Encoding`）。
- `/qa` 页的 QA API 走 `http://localhost:8100`（构建时 `VITE_QA_API_BASE=http://localhost:8100` 写死在 web bundle 中，见 `web/Dockerfile:7` 与 `docker-compose.yml:124`）。

### 静态资源与缓存头实测

| 资源 | 原始大小 | gzip 后 | 响应头 |
|---|---|---|---|
| `/assets/index-CL9OqdmC.js` | 1,554,058 B | 458,547 B | 无 `Content-Encoding`、无 `Cache-Control`，仅 `ETag`/`Last-Modified` |
| `/assets/index-CTxK5Ipg.css` | 137,095 B | 25,377 B | 同上 |
| `/grok-ball.js` | 118,518 B | 41,793 B | 同上；**每次页面加载都会整包重下 116KB**（Resource Timing `transferSize=118818`） |
| `/`（index.html） | 686 B | - | 无 `Cache-Control` |

（`curl -D - -H 'Accept-Encoding: gzip'` 请求上述地址均无 `Content-Encoding`；`deploy/nginx.conf` 全文无 gzip/cache 配置。）

### API 直连耗时基线（`/api` 经 nginx，3 次取最小/均值）

| 接口 | 状态 | 最小 ms | 均值 ms | 响应体 |
|---|---|---|---|---|
| `/api/workbench` | **500** | 33.1 | 45.5 | - |
| `/api/dev-tasks` | **500** | 4.9 | 8.9 | - |
| `/api/requirements` | 200 | 16.8 | 29.9 | 14,107 B |
| `/api/people` | 200 | 6.8 | 8.2 | 41,542 B |
| `/api/projects` | 200 | 7.2 | 11.2 | 108 B |
| `/api/groups` | 200 | 6.2 | 7.4 | 449 B |
| `/api/systems` | 200 | 30.4 | 49.8 | 31,119 B |
| `/api/runner-nodes` | 200 | 5.4 | 6.4 | 118 B |
| `/api/integrations/summary` | 200 | 4.6 | 5.2 | 230 B |
| `/api/integrations/events` | 200 | 8.4 | 9.8 | 56,209 B |
| `/api/integrations/notify-logs` | 200 | 6.5 | 8.0 | 8,231 B |
| `/api/integrations/mr-reviews` | 200 | 7.5 | 7.6 | 2,015 B |
| `/api/status` | 200 | 4.6 | 5.8 | 77 B |
| `/api/setup` | 200 | 8.0 | 9.1 | 67 B |
| `/api/am/status` | 200 | 4.4 | 5.2 | 16 B |
| `/api/code-stats` | 200 | 11.6 | 20.1 | 62,621 B |

QA API（`:8100`，3 次最小）：`/api/systems` 17.3ms/12KB、`/api/features` 15.0ms/752B、`/api/runs` 22.7ms/13KB、`/api/batches` 25.9ms/9KB、`/api/systems/3/features/case-counts` 11.7ms/124B、`/api/tasks` 17.3ms/2KB。
注意 case-counts 单次仅 ~12ms，但 X71 并发 = 71 个请求（体积不大但连接/序列化开销与后端压力明显）。

### 500 根因（环境，不是代码回归）

```
sqlalchemy.exc.ProgrammingError: column dev_task.dispatch_error does not exist
[SQL: SELECT ... dev_task.dispatch_error FROM dev_task ORDER BY dev_task.id DESC]
```
- `api/vega/models.py:388` 定义了 `dispatch_error`；迁移脚本 `deploy/migrations/2026-12-02-dispatch-error.sql`（`ALTER TABLE dev_task ADD COLUMN IF NOT EXISTS dispatch_error TEXT`）**未在本机 vega 库执行**（`\d dev_task` 无此列）。
- `/api/workbench`（`api/vega/routers/workbench.py`）与 `/api/dev-tasks`（`api/vega/routers/tasks.py`）都会查询 `dev_task`，因此同时 500；`web/src/pages/Workbench.tsx:52` 的 `catch` 吞掉异常后 `setReqs([])`，页面显示「暂无进行中的需求」，`/tasks` 显示「暂无数据」。
- 本机修复动作（**需协调器/PM 决定，本次未做**）：对本地 vega 库执行该幂等迁移（不新增迁移脚本、不改表结构定义）；或重建本地 vega 数据卷。属于本地验证环境问题，不涉及 246 生产。

## 三、冷缓存窄屏基线（390×844）

| 路由 | 页面 scrollWidth | 溢出 | 表格宽/容器宽 | 截图 |
|---|---|---|---|---|
| /workbench | 390 | 否 | - | `m2-workbench.png` |
| /reqs | 390 | 否 | 1515 / 356（内部横滚） | `m2-reqs.png` |
| /reqs/13 | 390 | 否 | 178 / 292 | `m2-req-detail.png` |
| /qa | **588** | **是（+198px）** | - | `m2-qa-home.png` |
| /qa/features | 390 | 否 | 774 / 356 | `m2-qa-features.png` |
| /systems | 390 | 否 | 1720 / 356 | `m2-systems.png` |
| /people | 390 | 否 | 1065 / 356 | `m2-people.png` |
| /integrations | 390 | 否 | 322 / 322 | `m2-integrations.png` |

- `/qa` 溢出定位：QA 页顶部 tab 条（总览/功能/测试任务/执行记录/统计/流程编排/调试器/执行器）在 390 宽不换行也不滚动，把整页撑到 588px；同时底部状态栏「Agent-Memory 已启用」在 390 下被裁切。
- 移动端顶部：汉堡菜单 + Logo + 语言/主题/头像占两行，项目筛选单独一行；`/workbench` 3 张指标卡在 390 下勉强并排（每张 ~110px）。

## 四、交互与布局走查发现（基线）

| 级别 | 问题 | 证据 / 复现 |
|---|---|---|
| P0 | `/workbench`、`/tasks` 接口 500 却显示空状态，无错误提示/重试 | 冷加载 `failed: 500 /api/workbench`、`500 /api/dev-tasks`，`pageerror: H2: HTTP 500`；截图 `cold-workbench.png`、`cold-tasks.png`；`web/src/pages/Workbench.tsx:52` catch 吞错 |
| P0 | 本地库缺 `dev_task.dispatch_error` 列导致工作台/任务页不可用 | 见上节 500 根因 |
| P1 | 单 bundle 1.55MB 未压缩、无缓存头、`grok-ball.js` 每次 116KB 重下 | 见静态资源表；`deploy/nginx.conf` |
| P1 | `/systems`、`/qa/features` N+1 case-counts 请求（71 / 142 次） | `web/src/pages/Systems.tsx:144`、`web/src/pages/qa/QaFeatures.tsx:63`；`baseline-desktop.json` apiUrls |
| P1 | 多页重复请求 `/api/people`(41KB)、`/api/systems`(31KB)，部分页各 2 次；无跨页缓存 | `/systems`、`/people` 实测 `200 /api/people`×2、`200 /api/systems`×2 |
| P1 | 多处表格横向溢出需横滚，右侧列首屏不可见 | `/reqs` 1515/1154、`/systems` 1720/1154、`/qa/tasks` 1570/1154、`/qa/executions` 1640/1154、`/tasks` 1272/1154、`/groups` 1250/1154 |
| P1 | `/qa` 窄屏整页横向溢出 588>390 | 见窄屏表；`m2-qa-home.png` |
| P1 | `/qa/stats` 默认系统无数据，首屏全 0 | `web/src/pages/qa/QaStats.tsx:131` 取 `systems[0]`；`cold-qa-stats.png` |
| P2 | 1440×900 侧栏 17 项放不下，需滚动且无可见提示；AI 球占侧栏底部 ~110px | `weave` scrollHeight 804 / clientHeight 679；`cold-workbench.png` |
| P2 | 表头/单元格截断：`/tasks`「任…」、`/qa/tasks`「功能 / …」、`/qa/workers`「执行中…」、`/qa/executions`「无需 AI 分…」、`/people` LLM/GitLab 列 | 见对应 `cold-*.png` |
| P2 | QA 页面顶部重复一套与侧栏完全相同的 tab 导航 | 所有 `cold-qa-*.png`；`web/src/pages/qa/` 各页 |
| P2 | `/integrations` Webhook Secret 明文展示 | `cold-integrations.png` |
| P2 | `/qa/features` 150+ 请求里含 effect 重复触发（同一批 case-counts 71×2） | `baseline-desktop.json`（case-counts 142） |
| 交互正常 | `/reqs` 搜索框输入「README」正确过滤为 3 条；「新建需求」弹窗可打开可取消 | `inter-req-new-dialog.png` |
| 交互正常 | 侧栏 17 项路由可点击跳转、页面渲染无 console error（除上述两页 500） | 逐路由冷加载 `pageErrors` 仅 workbench/tasks |

## 五、截图清单（`e2e-evidence/ui-baseline-2026-12-17/`）

- 桌面冷加载（20 张）：`cold-workbench.png`、`cold-reqs.png`、`cold-req-detail.png`、`cold-tasks.png`、`cold-qa-home.png`、`cold-qa-features.png`、`cold-qa-feature.png`、`cold-qa-tasks.png`、`cold-qa-executions.png`、`cold-qa-execution.png`、`cold-qa-flows.png`、`cold-qa-debuggers.png`、`cold-qa-workers.png`、`cold-qa-stats.png`、`cold-projects.png`、`cold-groups.png`、`cold-systems.png`、`cold-people.png`、`cold-nodes.png`、`cold-integrations.png`
- 窄屏 390 冷加载（8 张）：`m2-workbench.png`、`m2-reqs.png`、`m2-req-detail.png`、`m2-qa-home.png`、`m2-qa-features.png`、`m2-systems.png`、`m2-people.png`、`m2-integrations.png`
- 交互：`inter-req-new-dialog.png`
- 早期 agent-browser 暖缓存复测（辅助）：`workbench.png`、`reqs.png`、`qa-home.png`、`systems.png`、`tasks.png`、`m-*.png` 等（数值以 `cold-*` / JSON 为准）

## 六、优化后如何复测（同一口径对比）

```bash
# 1) 重建本机 vega 容器（web/api/qa 视改动而定）并确认 http://127.0.0.1:8180 可用，登录拿 token 写入 /tmp/vega_tok
# 2) 用同一脚本、同一路由表跑冷缓存基线（覆盖上一轮 JSON 前先备份）
node e2e-evidence/ui-baseline-2026-12-17/measure.cjs \
  e2e-evidence/ui-baseline-2026-12-17-after desktop \
  '[{"route":"/workbench","name":"cold-workbench"}, ...]'
# 3) 对比指标：transferKB、resCount、apiCount、LCP、失败请求数、页面错误数、scrollWidth、表格宽/容器宽
```

对比验收目标建议：
- 同路由冷加载 `transferKB` 明显下降（gzip/缓存头/分包后应 < 600KB）；
- `/systems`、`/qa/features` API 次数从 82/151 降到个位数（批量接口）；
- `/workbench`、`/tasks` 0 个 5xx / 0 pageError（需先解决本机迁列）；
- `/qa` 390 宽 `scrollWidth == 390`；
- 关键表在 1440 宽无需横向滚动或至少首屏列完整；
- 500 时页面显示错误态+重试而不是空状态。
