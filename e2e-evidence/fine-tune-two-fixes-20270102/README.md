# 人工调整预览修复（item 350）验证记录 · 2027-01-02

## 问题与根因

### 1. 预览卡在 `starting`、无反馈 / 空白破损图标

- **真实前端仓库** `/Users/han/pansoft/fe-cisdigital-cap-audit-center`：
  - `.npmrc` 指向内网 `registry=http://nexus.cisdigital.cn/repository/npm/`；
  - `package.json` 声明 `packageManager: pnpm@10.13.1`，runner 镜像自带 pnpm 10.4.1 → pnpm 启动时自动下载 10.13.1；
  - 根 `prepare` 脚本 `node scripts/check-git.js && pre-commit clean && pre-commit install --install-hooks && pre-commit autoupdate` 会访问内网 `git.cisdigital.cn`，在容器里长时间卡住/极慢。
  - 本地复现安装耗时 ~1m15s（`--prefer-offline --ignore-scripts` 后稳定成功，`node_modules/.bin/vite` 存在）。
- **UI**：`start_preview` 立即返回 `url`，前端在 `starting` 时就渲染 iframe；渲染优先级 `frontUrl ? iframe : failed : starting` 导致 starting/failed 时仍是 iframe（空/破损图标），错误永远不显示。starting 时没有取消按钮、步骤、耗时、日志。
- **悬挂兜底**：runner 的 `_watch_cancel` 每秒调 `/state` 持续续约任务租约，`sweep_stale_tasks` 无法兜住“活 runner 卡死任务”；`_exec_preview_start` 没有整体超时；`preview_start` 期间没有任何进展事件。
- **额外根因（Vite SFC 样式请求）**：预览网关 `_strip_token_query` 用 `parse_qsl + urlencode` 重组 query，把无值参数 `?vue&type=style&lang.css` 改成 `?vue=&type=style&lang.css=`，Vite 6 因此返回 CSS 原文且 `content-type: text/javascript`，浏览器报 `Uncaught SyntaxError: Unexpected token '.'`，页面空白。改为按 `&` 拆段只摘 `__vega_token`，其余原样透传。

### 2. 多系统需求无系统选择

- 需求 45 关联两个系统：`11 fe-cisdigital-cap-audit-center`（前端）、`36 app-cisdigital-cap-audit-center`（后端）。
- 原 `start_preview` 默认 `branches[0]`；页面只显示一个系统名；后端分支是否参与不明确；没有按 `system_id` 区分的预览状态；不可预览系统也能误启动。

## 修复

- **runner 安装阶段可读/可取消/超时**
  - 安装命令加 `--ignore-scripts` / `--prefer-offline` / `--reporter=append-only`（pnpm、yarn、npm 均适配）；环境固定 `npm_config_manage_package_manager_versions=false`、`npm_config_fetch_timeout=20000`、`npm_config_fetch_retries=1`，避免 pnpm 自下载版本与联网无限等待。
  - `preview_install_timeout_s`（默认 300s）与 `preview_starting_timeout_s`（默认 600s）可配置。
  - 安装过程每 2s 上报 `preview_progress`（phase=install/command/log_tail），启动 dev server 后上报 phase=start；API 落库到预览并实时推给前端。
  - 取消/停止时标记 tag、杀掉安装进程组，runner 尽快结束并落 `stopped`。
- **超时/失败落库**
  - 预览失败（安装/健康检查）错误写入 `FineTunePreview.error` + `log_tail`。
  - API 定时清扫 `starting` 超过 `preview_starting_timeout_s` 的预览：置 `failed` + 可读超时错误，取消旧 `RunnerTask`，必要时补发 `preview_stop`；旧任务结果不再覆盖已失败的预览。
- **UI**
  - 仅 `status=running` 且网关端口探测就绪后才渲染 iframe；`running` 后先探测网关再加载，避免连接拒绝错误页。
  - `starting` 显示步骤、日志尾、已等待秒数、取消按钮；`failed` 显示错误、执行命令、日志尾与重试按钮。
  - 线程头新增系统选择器（持久化到 localStorage，按需求维度记住；刷新不丢）；分支 pill 带系统名；不可预览系统（仅配置 backend 等）标注「不可预览」并展示原因、隐藏启动按钮；后端接口校验 `system_id` 属于线程且系统可预览（400/409）。
  - 启动/停止/重试均传所选 `system_id`，预览状态按 `system_id:kind` 区分。

## 测试

- `api/tests/test_fine_tune.py`、`api/tests/test_preview_runner.py`：40 passed（多系统选择、不可预览系统拒绝、错误 system_id、失败/超时错误落库、旧任务不覆盖失败、进度落库、安装取消/超时杀进程、网关 query 原样透传）。
- 全量 `cd api && uv run pytest -q`：**1045 passed**。
- web：`pnpm test` 82 passed、`pnpm build` 0、`pnpm lint` 0 errors（21 既有 warnings）、`pnpm format:check` 0。

## 本地全栈真浏览器 e2e

环境：临时 SQLite + 真 uvicorn API（18220）+ 真 runner 循环 + 真预览网关（18100-18199）+ GitLab mock；真实前端仓库 `fe-cisdigital-cap-audit-center`（克隆自本机 `/Users/han/pansoft/fe-cisdigital-cap-audit-center`，分支 `feature/dev`）；后端系统 `app-cisdigital-cap-audit-center` 仅配置 `preview_config.backend`；失败演示需求 `REQ-FT-FAIL-001` 配置会输出 `INSTALL_BOOM_FOR_E2E: fake registry 403` 并退出 3 的安装命令。

- 脚本：`run_local_e2e.py`（起全栈并 seed 需求 45 样式双系统需求 + 失败需求）、`browser_check.mjs`（Playwright Chromium 真浏览器）。
- 结果（`logs/browser.log`）：
  - 系统选择器显示两个系统，后端系统标「不可预览」并展示原因；
  - 启动预览经过 starting（步骤/已等待/取消）→ running，真实前端页面（操作日志）在 iframe 加载；
  - 选中元素批注「这个区域需要调整」→ 添加到会话，父页面出现批注 chip；
  - 刷新后系统选择保留、重新打开运行中预览；
  - UI 停止、再启动成功；
  - 失败需求显示可读错误 `依赖安装失败（exit 3）… INSTALL_BOOM_FOR_E2E: fake registry 403` + 日志尾，API 落库 `status=failed`，点击重试后再次展示错误；
  - `BROWSER E2E PASSED`。
- 截图（`screenshots/`）：
  - `01-backend-system-disabled.png` 后端系统不可预览提示
  - `03-preview-starting.png` starting 步骤/耗时/取消按钮
  - `04-preview-running.png` 真实前端页面运行中 + 批注工具栏
  - `05-annotation-added.png` 批注添加到会话
  - `06-after-reload-open-preview.png` 刷新后系统选择持久化并重新打开
  - `07-preview-stopped.png` / `08-preview-restarted.png` 停止与重启
  - `09-preview-failed-error.png` 失败可读 error + 日志 + 重试
  - `10-preview-retry-failed.png` 重试后错误展示
