# 经纬AI研发交付平台

[English](README.en.md) | 简体中文

[![CI](https://github.com/whalezhao/jingwei-ai-delivery-platform/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/whalezhao/jingwei-ai-delivery-platform/actions/workflows/ci.yml)
[![license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Claude Code](https://img.shields.io/badge/Claude%20Code-D97757?logo=claude&logoColor=white)](https://claude.com/claude-code)
![Python](https://img.shields.io/badge/Python-3.12%20%2F%203.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![Docker](https://img.shields.io/badge/Docker%20Compose-2496ED?logo=docker&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white)

> 「人员 → 研发组 → 项目 → 需求 → 计划 → AI 开发任务 → MR → CI → 合入 → 功能测试 → 通知」全流程服务化系统。
> AI 认领需求、和人对齐方案、写出代码、提交 MR、通过 AI 代码评审与 CI、自动合入 nightly；测试节点再按用例把功能跑一遍。全程 octo 群播报，人只把关关键节点。

## 它解决什么问题

把散落在定时脚本里的研发自动化（MR 初审、merge 轮询、CI 失败分析、代码统计……）和另一套测试管理收敛成一个有界面、有状态机、有审计留痕的系统：

- **需求池**：上传文档 / 对话生成需求，认领后进入「AI 需求专家协写 → 定稿」；
- **方案讨论**：与 AI 方案专家多轮对话（流式），定稿成方案版本；
- **Agent 开发**：方案一键派发为开发任务，runner 节点领任务，驱动 claude 在独立 worktree 里写代码、推送分支、建 MR；
- **AI 代码评审**：MR 命中项目审计前缀即入队初审，结论（✅ 可批准 / ⚠️ 需修改 / ❌ 未通过）回帖到 GitLab 并 octo 播报；
- **CI 与自动放行**：CI 绿了按项目白名单前缀自动 FF 合入 nightly；冲突/不可合则 @负责人，绝不盲目重试；
- **功能测试**：系统 → 功能 → YAML 用例（带版本历史），需求可直接发起测试；测试节点执行浏览器用例，产出报告与截图。支持批量执行、项目环境变量、AI 生成/修复用例、覆盖率统计；
- **工作台**：需求 → 定稿 → 开发 → 评审 → CI → 合入的实时流程图（5s 刷新），任务卡带阶段信息与时间线；
- **代码统计**：按日提交 / 新增删除行 / 热点文件，人员与项目双维度落库。

## 架构

```
octo 群 ← 播报/派单 ← vega-api ← webhook ← GitLab 13.12
                        ↑  ↓ 长轮询
                 vega-runner（可多节点，每节点驱动 claude -p）
                        ↑ SSE 流式
                     vega-web（React 19 + Tailwind v4 + beUI）

                     qa-api ← vega-web
                        ↑ 派单 / 心跳
                 qa-worker（Playwright 执行浏览器用例）
```

| 组件 | 技术 | 说明 |
|---|---|---|
| `api/vega` | Python 3.12 · FastAPI · SQLAlchemy async · SQLite（开发）/ PostgreSQL（部署）· APScheduler | api 与 runner 同仓两入口 |
| `qa/` | Python 3.13 · FastAPI · SQLAlchemy async · Alembic · PostgreSQL | 测试服务 `qa-api` 与执行节点 `qa-worker`；用例、批次、环境、报告 |
| `qa/runner` | Node 20 · Playwright · YAML 用例 | worker 内按 run 生成独立子目录执行，报告转 Markdown 落产物卷 |
| `web/` | Vite 6 · React 19 · Tailwind v4 · beUI（源码内置）· motion · lucide-react | 工作台 / 需求池 / 对话 / 任务 / 测试 / 统计 |
| GitLab 集成 | 自研 httpx 薄客户端（`vega/gitlab.py`） | 适配 13.12 的坑：webhook 全局单址 + 组 secret 识别、不发 merge 事件 → `merge_poll` 10 分钟轮询兜底 |
| 通知 | octo bot API 直连（`vega/octo.py`） | @任务创建人 / 项目负责人 / 推送人 |
| LLM | 人员 → 研发组 → 项目三级配置解析（`vega/llm.py`），runner 侧 claude CLI | 需求/方案/评审/CI 分析共用一套解析链 |
| 密钥 | Fernet 对称加密落库（`VEGA_SECRET_KEY` 为唯一主密钥） | GitLab / octo / LLM token、测试环境变量均密文存储 |

定时任务（APScheduler）：GitLab 项目扫描对配（30min）、代码统计落库（每日）、MR 轮询兜底（10min）、阻塞 MR 早报（每日 9:00）、DB 备份轮转（每日 3:17）、死信重投。测试侧由 worker 心跳判活，超时任务回收。

## 目录结构

```
vega/
├── api/               # FastAPI 后端 + runner 节点（同仓两入口）
│   ├── vega/          #   models / routers / jobs / runner / gitlab / octo / autoflow ...
│   └── tests/         #   pytest
├── qa/                # 测试服务：app（qa-api）、worker、runner 脚本、Alembic 迁移
├── web/               # React 前端（beUI 组件源码内置在 src/components）
├── deploy/            # nginx.conf + 部署手册
├── docs/              # 项目介绍页
├── docker-compose.yml # db / api / web / qa-api / qa-worker / 可选 runner
├── .env.example       # 配置模板（唯一可入库的 env）
└── DESIGN.md          # 初版设计与演进记录（v3 之后前端已换 beUI 并新增测试模块，以代码为准）
```

## 快速开始

依赖：Python 3.12+（api）、Python 3.13 + uv（qa）、Node 22.18+（web pnpm；qa/runner 可用 Node 20+），以及 `claude` CLI（仅 runner 需要）。

```bash
# 1. 后端
cd api
cp ../.env.example .env          # 至少改 VEGA_SECRET_KEY / VEGA_ADMIN_PASSWORD
.venv/bin/python -m uvicorn vega.main:app --host 127.0.0.1 --port 8000

# 2. 前端
cd web && pnpm install && pnpm dev   # http://localhost:5173

# 3. 测试服务
cd qa && uv sync && uv run uvicorn app.main:app --host 127.0.0.1 --port 8100

# 4. runner 节点（另开终端）
cd api && .venv/bin/python -m vega.runner

# 测试
cd api && .venv/bin/python -m pytest tests -q
cd qa && uv run pytest -q
```

界面首次登录用 `VEGA_ADMIN_USERNAME` / `VEGA_ADMIN_PASSWORD`；之后在「集成」页填 GitLab 地址与 token，「研发组」里配 webhook secret，把 GitLab 的 webhook 指到 `<VEGA_API_URL>/webhooks/gitlab`（Push / Merge Request / Pipeline 三类事件）。

## 部署

生产用 Docker Compose（默认外接 PostgreSQL，可选内置 PG profile）：

```bash
cp .env.example .env   # 按 deploy/README.md 逐项核对
docker compose up -d --build
```

全部服务：`api` / `web` / `qa-api` / `qa-worker`；`runner` 与内置 `db` 走 profile 按需启动。完整部署手册（PG 建库、runner 注册、webhook 接线、测试节点装机、`VEGA_SECRET_KEY` 不可更换的原因、备份恢复）见 [deploy/README.md](deploy/README.md)。

## 关键设计取舍

- **webhook 全局单址**：GitLab 13.12 只配一个地址，靠 `X-Gitlab-Token` 与各组 secret 比对识别研发组。
- **merge 事件不可信**：13.12 偶发不发 merge，收尾由 `merge_poll` 轮询兜底，webhook 与轮询靠任务终态幂等去重。
- **自动放行 fail-closed**：项目没配 `auto_approve_prefixes` 就绝不自动合入，收尾改为 octo 通知项目负责人人工合入；冲突必须通知人，禁止自动解决。
- **过程留痕**：runner 回传的 claude 事件（思考/工具/结果）全量落库 `dev_task_event`，任务详情页可回放。
- **测试执行隔离**：每次执行在产物卷里生成独立 run 目录，不复制依赖；用例按快照执行，改用例不影响在跑批次。

## System Overview

经纬AI研发交付平台是一套「人员 → 研发组 → 项目 → 需求 → 方案 → AI 开发任务 → MR → CI → 合入 → 功能测试 → 通知」的服务化交付系统。运行时由四个可独立部署的单元组成：`vega-api`（FastAPI 状态机与调度）、`vega-runner`（长轮询领任务、驱动 `claude -p`）、`vega-web`（React 工作台）、`qa-api` + `qa-worker`（独立测试服务）。所有 LLM 流量统一经 agent-memory proxy 出口，GitLab 与 octo 是外部事实源与通知通道。各单元的契约见下方子目录链接；整体架构图与组件技术栈见上文「架构」。

## Local Interface & Invariants

仓库根目录只有编排与文档，没有应用源码；直接生效的文件是 Compose 编排、CI 与配置模板。

- `docker-compose.yml` 定义 `db`（`bundled-db` profile，25 行）、`api`（43 行）、`web`（70 行）、`qa-api`（86 行）、`qa-worker`（130 行）、`runner`（runner profile，168 行）。
- `api` 与 `web` 是默认常驻服务；`qa-api`/`qa-worker` 随测试模块常驻；`runner` 与内置 `db` 按 profile 启用。
- 复用外部 PostgreSQL 时不得启动内置 `db`：端口 5432 会与宿主机实例冲突，更新服务用 `docker compose up -d --no-deps <service>`。
- `.env` 是唯一运行时配置来源，且不入库；`.env.example` 是模板，新增必填项必须同步两边。
- CI 三个门：`api` 作业跑 `pytest -q`，`web` 作业跑 `pnpm build`，`qa` 作业跑 `ruff check app worker.py` + `pytest -q`（均见 [`.github/workflows/ci.yml`](.github/workflows/ci.yml)）。

## Subdirectories & System Boundaries

- [api/README.md](api/README.md) — FastAPI 服务与 runner 两个入口、镜像构建、依赖与不变量；包内契约见 [api/vega/README.md](api/vega/README.md)，路由层见 [api/vega/routers/README.md](api/vega/routers/README.md)。
- [qa/README.md](qa/README.md) — 独立测试服务：队列、worker、模型门禁、与经纬AI研发交付平台共库的边界。
- [web/README.md](web/README.md) — Vite/React SPA、同源代理约定与构建门；源码契约见 [web/src/README.md](web/src/README.md)。
- [deploy/README.md](deploy/README.md) — 部署手册、nginx 反代与数据库/卷约定；迁移脚本契约见 [deploy/migrations/README.md](deploy/migrations/README.md)。
- `docs/` — 对外介绍页与汇报材料，无代码契约；`data/` — 本地 SQLite/备份等运行时数据，不入契约。

## Global Invariants

- `VEGA_SECRET_KEY` 同时用于登录 token 签名与 GitLab/octo/LLM 密钥的 Fernet 加密，上线后不可更换；QA 服务必须使用同一把 key。
- LLM 解析链固定为「人员 → 研发组 → AM 兜底」；命中人员/组时以 `p-url` + `p-api-key` 头透传给 agent-memory proxy，未命中才走 proxy 默认上游。思考强度留空表示不下发 `--effort`，由模型自身默认决定。
- 上下文窗口按模型真实值声明（qwen4 / qwen3.8 为 256K，deepseek-v4.1-flash 为 1M），自动压缩交给 CLI 的 `auto`，不得再用单一全局常量。
- 任务与需求都有显式状态机，终态只由后端推进；runner 回传事件全量落库，前端只读投影。
- GitLab 13.12 的 webhook 是全局单址，按 `X-Gitlab-Token` 与组 secret 识别研发组；merge 事件不可信，由 `merge_poll` 轮询兜底。
- 自动合入 fail-closed：项目未配置放行前缀时绝不自动合入，冲突必须通知人处理。
- QA 与经纬AI研发交付平台共库但只写 `qa_*` 表与 `notify_log`，其余业务表只读；schema 只由 Alembic 迁移推进。

## Global Side Effects

- 共享 PostgreSQL：经纬AI研发交付平台业务表、QA 的 `qa_*` 表与 `notify_log` 同库；迁移会改动共享实例。
- 外部系统：GitLab（分支、MR、CI）、octo 群（通知与 @ 人）、agent-memory proxy（LLM 与会话记忆）、CRG 嵌入服务（代码图谱向量）。
- Runner 节点：在宿主机/worktree 写代码、推分支、创建 MR；容器卷保存 claude 配置、工作区与产物。
- 通知失败只落 `notify_log.ok=false`，不回滚业务状态。

## System Verification

- Run: `cd api && pytest -q`
- Run: `cd web && pnpm install && pnpm build`
- Run: `cd qa && uv run pytest -q`
- Compose sanity: `docker compose config`（只校验编排，不启动服务）

## 状态

内部生产使用中，随用随改。设计细节与演进记录见 [DESIGN.md](DESIGN.md)。
