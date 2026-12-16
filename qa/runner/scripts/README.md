# runner/scripts — 执行器节点、报告 CLI 与调试台

## Overview

平台在 `qa/runner/scripts/` 自带三类脚本：midscene 用例可 import 的自定义节点（接口 / 数据库 / 文件）、批次结束后的报告 CLI，以及调试台容器池的控制服务。前两类由 worker 在 `node` 子进程里调用，第三类由可选的 `playground*` 容器启动。

## Interface

自定义节点（生成的用例按 `../../scripts/<name>` 相对路径 import）：

- `api-nodes.ts` — `createApiNodes()`，节点 `apiRequest`：method/url/headers/query/body，`{{VAR}}` 插值，`expect`（status/headers/body/jsonpath/durationMsLte）与 `capture`。环境变量 `QA_FLOW_INPUTS`、`QA_FLOW_OUTPUT`、`QA_BASE_URL`。
- `db-nodes.ts` — `createDbNodes()`，节点 `dbAssert` 与 `capture`（`sql` 形式）。只允许单条只读 SELECT/WITH；数据源由 `QA_DATASOURCES` 传入（mysql / oceanbase / postgres），驱动 mysql2 与 pg。
- `file-nodes.ts` — `createFileNodes(getAgent)`，节点 `upload` / `download`。待上传文件由 `QA_FILES` 传入、暂存在 `QA_FILES_DIR`；下载落到 `QA_DOWNLOADS_DIR`，上限 `QA_MAX_DOWNLOAD_BYTES`（默认 50MB）。
- `api-nodes.test.mjs` — 节点的单元测试（`node:test`），直接 import `./api-nodes.ts`，需要 Node 22+ 的原生 TS 支持。

报告与探针：

- `merge-reports.mjs` — `node scripts/merge-reports.mjs '<manifestJson>' <outputDir>`：合并多个 run 报告到 `<outputDir>/batch-report`，并生成 Markdown 到 `<outputDir>/markdown`。
- `report-to-markdown.mjs` — `node scripts/report-to-markdown.mjs <htmlPath> <outputDir>`：把单个 midscene HTML 报告转成 Markdown、截图与 `report.json`。
- `probe-url.mjs` — `node scripts/probe-url.mjs <url> [proxy]`：用执行器同款 Chromium 探一次 URL，输出单行 JSON（`ok/status/title/bodyLen/finalUrl/error`），供后端的「探测地址」功能调用。
- `sample-case.yaml` — 探针/示例用例，含 `${BASE_URL}` 与 aiAct 提示。
- lib: [./lib/README.md](./lib/README.md) — v2 报告 schema 与转换实现。

调试台（`playground*` 容器，host 网络）：

- `playground-server.mjs` — 控制服务：`/health`、`/sessions`、`/history`、`/login-session`，每个槽位一个公网网关反代到容器内的 midscene UI 端口。环境变量 `PLAYGROUND_CONTROL_PORT`(5831)、`PLAYGROUND_UI_PORT_BASE`(19030)、`PLAYGROUND_SLOTS`(10)、`PLAYGROUND_TOKEN`、`PLAYGROUND_*_TIMEOUT_MS`、`PLAYGROUND_PYTHON`。
- `playground-session.mjs` — 单个调试会话子进程，从 `@midscene/playground` 起 UI，就绪后向父进程打 `{"event":"ready"}`。
- `patch-playground.mjs` — 构建期脚本（Dockerfile.worker 里 `npm ci` 之后跑）：去掉开源 Playground UI 的品牌展示，并给 midscene 的 `/execute` 注入文件上传入参。

## Invariants

- manifest 必须是 JSON 数组，否则 stderr + exit 2；`htmlPath` 不存在的条目被跳过 [merge-reports.mjs:main]。
- 没有任何有效来源时输出 `{merged:0,reason:'no report html files'}` 并 exit 0，不生成假报告 [merge-reports.mjs:main]。
- 单 run 转换至少产出一个 Markdown 文件，否则 `no markdown generated` + exit 3 [report-to-markdown.mjs:main]。
- 输出路径固定：批次为 `batch-report/index.html`、`batch-report/markdown/{report.md,report.json,screenshots/}` [merge-reports.mjs:main]。
- 项目标签只在 manifest 数量与报告项目数一致时使用，否则留空避免错配 [lib/report-v2.mjs:buildReport]。
- `dbAssert` 只发只读 SQL：去字面量后必须是以单条 SELECT/WITH 开头，出现 insert/update/delete/ddl 关键字、多条语句或超长 SQL 一律报错 [db-nodes.ts]。
- 接口节点报告里 `authorization` / `cookie` 等头一律打码成 `***`，响应体截断 8000 字 [api-nodes.ts]。
- `patch-playground.mjs` 的替换锚点丢失会直接抛错，让镜像构建失败——这是升级 midscene 的金丝雀，不要吞异常。

## Side Effects

- 读取 HTML 报告与截图目录；写入 `report.json`、合并 HTML、Markdown 与截图文件。
- 节点会真实发 HTTP 请求、连数据库（只读）、上传/下载文件；调试台会启动浏览器与本地端口。
- 成功时向 stdout 打印 JSON 摘要；失败写 stderr 并以非零码退出。

## Verification

- `cd qa/runner && npm ci && node --test scripts/api-nodes.test.mjs`（需 Node 22+）
- `cd qa/runner && npm test`（即 `midscene-test`，需要可执行的用例与模型环境）
- `node --check scripts/*.mjs` 语法检查；`npm run` 里没有 lint
