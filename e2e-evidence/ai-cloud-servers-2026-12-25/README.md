# AI 云服务器：页面改名与节点 / Claude 进程状态展示（item 330）

真实链路：临时 SQLite + 真实 `uvicorn vega.main:app`（`seed.py` 写入 4 台云服务器、9 个运行中任务 + 若干非运行态任务），`web` 用 `pnpm build` 产物，`serve.mjs` 托管 `web/dist` 并把 `/api` 代理到真实后端；`capture.mjs` 用 Playwright 以管理员登录后访问 `/nodes`。

## 产物

- `zh-nodes.png`：中文页（概览卡 + 4 行服务器 + 进程分类型标签）
- `en-nodes.png`：英文页（AI Cloud Servers / Server / Status / Claude processes / Last heartbeat / Actions）
- `zh-create-modal.png`：新建云服务器弹窗（标题、名称标签已改「云服务器」）
- `stats.json`：DOM 提取结果（概览卡数值、表头、每行文本、弹窗文案）+ `errors: []`（无 pageerror / console error）

## 数据与断言

`seed.py` 种子数据（`ai-cloud-4` 状态写 online 但心跳停在 10 分钟前，验证后端 90s 超时兜底判离线）：

| 服务器 | 状态 | 运行中任务（claimed/running） | 页面 Claude 进程列 |
|---|---|---|---|
| ai-cloud-1 | 在线 | plan_turn 1、dev_task 2、mr_review 1、egm_review 1、egm_job 1（另有 done/queued 各 1 不计） | 运行中 6 个 · 方案 1 · 开发 2 · 评审 2 · 其他 1 |
| ai-cloud-2 | 在线 | dev_task 1 | 运行中 1 个 · 开发 1 |
| ai-cloud-3 | 在线 | 无 | — |
| ai-cloud-4 | 离线 | dev_task 2 | 运行中 2 个 · 开发 2 |

概览卡（zh / en 一致）：在线服务器 `3 / 4`、运行中 Claude 进程 `7`（只统计在线服务器；离线 ai-cloud-4 的 2 个不计入）、空闲服务器 `1`（在线且 running=0）。

页面断言：标题「AI 云服务器」/「AI Cloud Servers」；表头 `服务器 / 状态 / Claude 进程 / 最近心跳 / 操作`（en：`Server / Status / Claude processes / Last heartbeat / Actions`）；`errors` 为空。

## 复现

```bash
cd web && pnpm build && cd ..
rm -rf /tmp/vega-cs-e2e && mkdir -p /tmp/vega-cs-e2e
export VEGA_DATABASE_URL="sqlite+aiosqlite:////tmp/vega-cs-e2e/e2e.db"
export VEGA_SECRET_KEY="$(python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')"
export VEGA_DISABLE_SCHEDULER=1 VEGA_ADMIN_USERNAME=admin VEGA_ADMIN_PASSWORD='<自定管理员密码>'
export VEGA_EGM_AUTO_REVIEW=0 VEGA_EGM_AUTO_DRIFT=0 VEGA_PLAN_CRG_HTTP=0
export VEGA_OCTO_API_URL="" VEGA_OCTO_BOT_TOKEN=""
export VEGA_RUNNER_HOME=/tmp/vega-cs-e2e/runner-home VEGA_WORKSPACE_HOME=/tmp/vega-cs-e2e/ws
unset NO_PROXY no_proxy
cd api && uv run python ../e2e-evidence/ai-cloud-servers-2026-12-25/seed.py
uv run uvicorn vega.main:app --host 127.0.0.1 --port 8199 &
cd .. && node e2e-evidence/ai-cloud-servers-2026-12-25/serve.mjs web/dist 4182 http://127.0.0.1:8199 &
cd web
VEGA_ADMIN_USERNAME=admin VEGA_ADMIN_PASSWORD='<自定管理员密码>' \
  PW_CHROMIUM="$HOME/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell" \
  node ../e2e-evidence/ai-cloud-servers-2026-12-25/capture.mjs \
  http://127.0.0.1:4182 http://127.0.0.1:8199 ../e2e-evidence/ai-cloud-servers-2026-12-25
```

注意：`seed.py` 的在线服务器心跳是写入时刻，需在 90 秒内完成截图，否则会被后端判离线；重跑前重灌数据库即可。
