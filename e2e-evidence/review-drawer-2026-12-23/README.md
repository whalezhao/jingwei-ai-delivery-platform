# 方案评审抽屉：停止 / 折叠 / 重试 / 进度 e2e（item 288）

真页面 e2e：本地隔离 compose 栈（PostgreSQL + 真实 vega api + 真实 web 构建产物），
挂在当前分支源码与 `web/dist`；评审接口、停止接口（复用 main 已有 `POST /api/requirements/{req_id}/plan/reviews/{review_id}/cancel`）、事件摘要接口全部走真实 `/api/requirements/*`，
runner 侧用 HTTP 假节点按真 runner 协议调用同一组 `/api/runner/*`（heartbeat / next / events / result / state）。

## 环境

- compose 项目：`vega-e2e-288`，web `http://127.0.0.1:8290`，db 端口 `54329`。
- 复用本机已有 `vega-api:latest` / `vega-web:latest` 镜像，override 挂载 `./api/vega:/app/vega:ro` 与 `./web/dist:/usr/share/nginx/html:ro`（构建容器内 pypi 不可达，无法现建镜像）。
- `.env`/env-file 额外设置 `VEGA_EGM_AUTO_REVIEW=false`，让方案版本创建后由页面手动点「发起轻量评审」。
- 隔离库 seed（group/system 由真实接口会调 GitLab，故预置）：

```sql
INSERT INTO dev_group (name, scan_enabled, auto_webhook, created_at)
VALUES ('E2E-Review组', false, false, now()); -- id=1
INSERT INTO dev_system (group_id, gitlab_project_id, path, name, code_prefix, default_branch, mr_target_branch, created_at)
VALUES (1, 990288, 'e2e/demo', 'E2E演示系统', 'E2E', 'master', 'nightly', now()); -- id=1
```

## 运行

```bash
cd web && pnpm build
E2E_BASE=http://127.0.0.1:8290 E2E_SYSTEM_ID=1 E2E_DB_CONTAINER=vega-e2e-288-db-1 \
E2E_ADMIN_PASS=... CHROME_PATH=.../chrome-headless-shell \
node e2e-evidence/review-drawer-2026-12-23/verify.cjs
```

脚本每次新建一个 bug 需求，先清理隔离库里上一次运行遗留的 queued/claimed/running 任务。

## 覆盖与结果（25 项断言全部通过）

1. 发起轻量评审 → runner 认领并回传 4 条事件（thinking / Read tool_use / tool_result / thinking）；抽屉显示「评审进行中」+ 已运行时长 + 最后活动时间 + `共 4 条事件 · 1 次工具调用` + 实时进展列表（截图 01）。
2. 折叠：整条评审详情收起/展开、实时进展区块折叠/展开（截图 02）。
3. 长时间无新事件：把事件时间回拨 10 分钟后轮询进入 stalled，抽屉显示「长时间无响应」+ `已 10m xx s 没有新事件，可能上游无响应 · 可停止后重试`，后端 `progress.stalled=true`（截图 03）。
4. 主动停止：点「停止评审」→ 评审 `cancelled`、`progress.phase=cancelled`、RunnerTask `cancelled`（真 runner 侧 `_watch_cancel` 据此终止 claude 子进程）；再次调用 `/cancel` 幂等返回 cancelled（截图 04）。
5. 重试：cancelled 评审点「重试评审」→ 同 plan_version 同 mode 新评审 running（截图 05）。
6. 失败与重试：runner 回 `failed` → 评审 `failed`、不标 stalled，显示重试按钮（截图 06）；点重试生成第 3 条 running，同时同版本旧失败评审的重试按钮禁用并带提示（截图 07）。
7. 完成：runner 回 `done` + 报告与 2 条 Major/Nit findings（0 blocker）→ 显示已完成；报告正文默认展开；问题列表默认折叠、可展开；评审报告可折叠/展开（截图 08、09）。
8. 全程只有既有噪声 `GET /api/requirements/{id}/tests` 404（独立栈未起 qa），无其他失败请求或 console error。

结果明细见 `results.json`，截图 `00`–`09`。
