# 人工微调 AI 结果（Fine-tune）P0 + P1 验收证据 · 2026-12-31

本目录记录方案 v3（item 337）P0+P1 的本地实测证据：**真 API 进程 + 真 Runner（`vega.runner`）+ 真 git 裸仓 +
真 devserver/FastAPI 后端预览 + 真 Preview Gateway（18100 端口段、token→cookie、HTML 注入、WebSocket 代理）**
全链路跑通。按约束未部署 246、未触碰线上数据；GitLab 用内存 mock（本机无内网 GitLab）。

## 目录

| 文件 | 说明 |
|---|---|
| `run_local_e2e.py` | 端到端脚本：建线程→发消息（文字+元素标注）→真实 runner 执行 claude stub（改代码/提交/推送）→更新 Draft MR→跑测试摘要→前端/后端预览→Gateway 注入与 HMR→api-call→失败降级→完成微调去 Draft/标签 |
| `take_screenshots.mjs` | Playwright 截图脚本（大屏 1440px + 窄屏 430px，含注入 annotate 工具栏的预览 iframe） |
| `logs/real-api-flow.log` | 本次真实 API 流程日志（逐步断言结果） |
| `logs/summary.json` | 关键结果摘要：commit、changed files、test summary、预览端口、api-call 响应、降级文案、完成微调后 MR 状态 |
| `logs/screenshots.log` | 截图脚本日志（iframe 内页面文本 = 样例应用 + 新增按钮） |
| `logs/annotate-flow.log` | Playwright 实测：iframe 内注入的 annotate 工具栏选中元素→写批注（自动附图）→添加到会话→父页面收到 postMessage 并上传截图附件生成标注芯片 |
| `screenshots/fine-tune-desktop.png` | 大屏截图（微调页签：对话/回合结果/预览/接口调试） |
| `screenshots/fine-tune-narrow.png` | 窄屏截图 |
| `screenshots/fine-tune-annotation-chip.png` | 浏览器交互后：标注芯片出现在输入区 |
| `screenshots/*-viewport.png` | 一屏视口截图 |

## 实测结论（对应 `logs/summary.json`）

1. **分支 / MR 规则**：原开发 MR !501 仍打开 → 线程复用 `feature/dev`（`strategy=reuse_open`），会话创建即设为
   `Draft: feat: 原开发结果` + `vega-fine-tune` 标签；完成后 MR !503 的 Draft 前缀与标签被去掉（`feat: 完成微调示例` / `["ai-gen"]`）。
   合并 / 关闭 / 中途合并切 `f{n+1}`、多仓按系统拆 job、认领人/管理员权限在 `api/tests/test_fine_tune.py` 覆盖。
2. **Runner 微调回合**：真实 `Runner` 在 `worktrees/ft-{thread}-{system}` 上执行 claude stub，修改 `app/main.py` +
   `server.mjs` 并提交，推送回裸仓 `feature/dev`；`commit_sha=d329c090…`，`changed_files=["app/main.py","server.mjs"]`；
   `test_summary.ok=true`（`python -m pytest -q`，1 passed，2.1s）；MR 保持 Draft + `vega-fine-tune` 标签；assistant 回合回填结果。
3. **前端预览（自动识别）**：`package.json` 有 `scripts.dev` 且无系统 frontend 配置 → runner 自动识别 `pnpm run dev`
   （Vite/常见端口规则在 `api/vega/preview_runner.py`）；自动识别预览由 runner 分配空闲内部端口（本次环境 5173/5174 被占 → 分配 5175）→ Gateway 对外 18100。
   - token 换取 HttpOnly cookie 并 302 跳转（去 `__vega_token`）；
   - HTML 响应强制 identity 并注入 `/__vega/annotate.js` + `/__vega/html2canvas.min.js` + `window.__VEGA_PREVIEW__`，
     剥离 `Content-Security-Policy` / `X-Frame-Options`；
   - `/__vega/annotate.js` 可达（14.5KB），截图里可见 iframe 内悬浮工具栏「经纬微调批注 · 前端 · 选择元素 / 添加到会话」。
4. **WebSocket HMR**：经 Gateway `ws://127.0.0.1:{public_port}/hmr?__vega_token=…` 握手成功（101）并转发到 runner 内网端口。
5. **后端预览 + 接口调试 + 测试摘要**：系统 `preview_config.backend` 起 FastAPI（uvicorn，端口 18055 → Gateway 18101）；
   `POST /preview/api-call GET /api/report/summary?month=2026-12` 真实经 Gateway 返回
   `HTTP 200 {"month":"2026-12","totalAmount":42}`（118ms）。测试摘要见上。
6. **失败降级**：故意配错前端启动命令（exit 2）→ 预览 `failed`，错误 `预览进程提前退出（exit 2）`，
   `log_tail="missing env FOO: devserver exited"`；页面展示失败原因与日志尾部，文字/附件/接口调试仍可用。
7. **安全**：预览进程只拿到白名单基础环境 + `preview_config.env`（`VEGA_SECRET_KEY` / `ANTHROPIC_API_KEY` /
   `DATABASE_URL` 等被剔除，单测 `test_preview_runner_spec_sources_and_env_whitelist`）；Gateway 未授权 401、无效/过期/
   已停止/线程结束 token 403；平台 `Authorization` 头不随 api-call 透出。

## 本地复现

```bash
# 1) 真实 API 流程（约 15s；GitLab 用内存 mock，其余真实执行）
cd api
uv run python ../e2e-evidence/fine-tune-20261231/run_local_e2e.py

# 2) 截图（保持流程服务 + Vite dev）
cd api && uv run python ../e2e-evidence/fine-tune-20261231/run_local_e2e.py --hold &
cd web && VEGA_DEV_PROXY_TARGET=http://127.0.0.1:18210 VITE_QA_API_BASE=http://127.0.0.1:18210 \
  pnpm dev --host 127.0.0.1 --port 5175 &
VEGA_WEB_BASE=http://127.0.0.1:5175 node ../e2e-evidence/fine-tune-20261231/take_screenshots.mjs
```

截图环境说明：需要 Playwright Chromium（脚本优先用 `PLAYWRIGHT_CHROMIUM_PATH`，否则回退本机缓存
`~/.cache/ms-playwright/chromium-1148/chrome-linux/chrome`）；`VITE_QA_API_BASE` 指向本地 API 避免 QA 未启动
时 401 踢登录页（与微调功能无关）。默认 `API_PORT=18210`、Vite `5175`，`VEGA_PREVIEW_WEB_ORIGIN` 用于 annotate
`postMessage` 的精确 targetOrigin（不用 `*`）。

## 自动化测试

```bash
cd api && uv run pytest -q tests/test_fine_tune.py   # 15 个单测/集成（含真实 runner 回合、Gateway/WS、迁移幂等）
cd api && uv run pytest -q                            # 全量
cd web && pnpm test && pnpm build && pnpm lint && pnpm format:check
cd qa && uv run ruff check app worker.py && uv run pytest -q
```

`api/tests/test_fine_tune.py` 覆盖：迁移幂等（新表 + `dev_system.preview_config`）、打开 MR 复用 + Draft/标签、
已合并/已关闭拉 `fine-tune/{code}/f1`、中途合并切 `f2`、多仓按系统拆 job、认领人/管理员权限（只读用户）、
完成微调去 Draft/标签并恢复自动流、autoflow 对活跃线程和 `vega-fine-tune`/Draft 的显式跳过、runner
`fine_tune_turn` payload/回调（真 git 裸仓 + claude stub + 跨轮保留 worktree + 第二轮 `resume=true`）、
preview start/stop/api-call、Gateway token→cookie/注入/代理/WebSocket/DB 撤销、预览配置优先级/自动识别/
env 白名单/真实进程健康检查与失败日志。

## 未做 / 限制

- 未部署 246、未在线上库/真实 GitLab/真实 LLM 上跑破坏性操作；方案中的 P2（多 runner 隧道、浏览器扩展、
  接口期望沉淀回归测试、撤销上一轮、`data-vega-source` 源码映射）未做。
- Preview Gateway 的 HMR/WS 依赖 devserver 绑定 `0.0.0.0`（自动识别的 vite/next/uvicorn 已显式加 `--host 0.0.0.0`；
  自定义 `preview_config.cmd` 需自行绑定 `0.0.0.0`）；容器部署时 `preview-gateway` 与 `runner` 同 compose 网络。
- 预览截图库 `html2canvas@1.4.1` 已 vendor 到 `api/vega/static/html2canvas.min.js`（随镜像打包，不进 web 主包），
  `annotate.js` 不写入业务仓库。
