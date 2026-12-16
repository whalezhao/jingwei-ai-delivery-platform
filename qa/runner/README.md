# runner — midscene 执行器

## Overview

Node 侧的执行器与报告工具，是 worker 子进程的实际执行目录。平台每次执行在 `.runs/<run_id>/` 生成私有运行目录，不复制 `node_modules`。模型配置故意不放在这里：模型名/接入地址/API Key 由后端按项目从数据库解密后注入子进程环境，没有全局兜底。除 midscene 自带节点外，平台在这里提供接口 / 数据库 / 文件三类自定义节点，以及可选的调试台容器池。

## Interface

- `package.json` — `aster-qa-runner`（ESM，private）。依赖 `@midscene/{core,shared,test,web}` 1.18.2、`@playwright/test` / `playwright` 1.64.1、`mysql2 ^3.24.6`、`pg ^8.23.1`（数据库节点驱动）；devDependency `@types/pg`。`scripts.test = midscene-test`。
- `package.json:overrides` — 固定 `js-yaml 4.3.2`、`sharp 0.35.5`、`uuid 11.1.1`、`glob 11.1.0`、`basic-ftp 6.2.1`、`@puppeteer/browsers 3.2.5`。
- `.env.example` — 非模型配置：`MIDSCENE_CACHE=1`、`MIDSCENE_PREFERRED_LANGUAGE=Chinese`、`HEADLESS=true`、`MIDSCENE_RUN_DIR=midscene_run`。
- `scripts/api-nodes.ts` / `db-nodes.ts` / `file-nodes.ts` — 用例可 import 的自定义节点（`apiRequest`、`dbAssert`/`capture`、`upload`/`download`），约定见 [./scripts/README.md](./scripts/README.md)。
- `scripts/merge-reports.mjs`、`scripts/report-to-markdown.mjs` — 批次报告合并与 Markdown 转换 CLI，见 [./scripts/README.md](./scripts/README.md)。
- `scripts/playground-server.mjs`、`playground-session.mjs`、`patch-playground.mjs` — 调试台控制服务与构建期补丁，`playground*` 容器用同一镜像启动。
- `scripts/probe-url.mjs` — 后端的 URL 探测入口（执行器同款浏览器）。

## Invariants

- 平台每次执行会覆盖 `MIDSCENE_RUN_DIR` 为 run 私有目录，执行器不得写共享目录 [.env.example:MIDSCENE_RUN_DIR]；只有 AI 缓存 `midscene_run/cache/<project_id>/` 跨 run 共享。
- 模型配置必须是项目级明确决定：项目没配好模型就不允许执行，禁止静默继承全局配置 [.env.example:1-7]。
- 依赖版本被 overrides 锁定，升级 midscene/playwright 必须整组同步，避免浏览器与驱动版本错配 [package.json:overrides]。
- 运行目录只包含平台生成的 YAML 与配置，不复制 `node_modules` [package.json:description]。
- `@midscene/playground` 不在 package.json 里，靠 `@midscene/web` 传递依赖（1.18.2），升级时要确认它仍在。

## Side Effects

- 启动 Chromium/Playwright 访问被测环境与模型服务。
- 读写 `.runs/<run_id>/` 下的配置、截图、报告与日志；自定义节点会发 HTTP 请求、连数据库（只读）、上传下载文件。
- 报告脚本会读写 `batch-report/` 与 `markdown/` 目录。
- 调试台容器会占用宿主机控制端口 5801/5811/5821 与 UI 端口 19000+。

## Verification

- Run: `cd qa/runner && npm ci && npm test`（即 `midscene-test`，需要可执行的用例与模型环境）
- 节点单测：`cd qa/runner && node --test scripts/api-nodes.test.mjs`（直接 import `.ts`，需要 Node 22+；镜像与 CI 用的 Node 20 跑不了）
- 调试台补丁：`cd qa/runner && node scripts/patch-playground.mjs`（镜像构建时执行，锚点丢失会失败）

## Known limitations

- `scripts/playground-server.mjs` 相对 aster 有两处本地硬化（修 CodeQL）：登录超时统一经 `loginTimeoutMs()` 夹到 30s–20min、500 响应不回传 `error.message` 只进日志。后续从 aster 同步该文件时要保留这两处。
- 报告转换依赖 HTML 里的执行 dump：只有 `apiRequest` 步骤、完全没起浏览器/模型的 run，1.18.2 生成的单文件报告里没有 `midscene_web_dump` 段，`report-to-markdown.mjs` 会报 `No report dump scripts found`（v2 结构化同样失败），前端退回原始 HTML。带浏览器或 AI 步骤的 run 不受影响。

