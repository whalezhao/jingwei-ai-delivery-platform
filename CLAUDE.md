# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 系统概览

经纬 / JINGWEI（仓库与服务名沿用 vega）：AI 研发交付平台。主链路是
需求 → AI 方案讨论 → 开发任务（runner 驱动 `claude -p` 写码、建 MR）→ AI 代码评审 → CI/自动合入 → 部署触发功能测试 → octo 群通知。

四个部署单元，同一仓库：

| 单元 | 位置 | 说明 |
|---|---|---|
| vega-api | `api/vega` | FastAPI + async SQLAlchemy + APScheduler，任务派发与所有业务状态机 |
| vega-runner | `api/vega/runner.py` | 与 api 同包的另一入口，长轮询领任务，本地执行 `claude -p` |
| qa-api / qa-worker | `qa/app`、`qa/worker.py` | 独立测试服务，**与 vega 共库**（只拥有 `qa_*` 表），浏览器用例执行 |
| web | `web/` | Vite + React 19 + Tailwind v4 SPA |

## 常用命令

```bash
# vega api（Python 3.12，uv；在 api/ 下运行，配置读 api/.env，变量前缀 VEGA_）
cd api
uv sync
uv run uvicorn vega.main:app --host 127.0.0.1 --port 8000
uv run python -m vega.runner                  # runner 节点（需 VEGA_API_URL / VEGA_RUNNER_TOKEN）
uv run pytest -q                              # 全量（asyncio_mode=auto）
uv run pytest tests/test_queue.py -q          # 单文件
uv run pytest tests/test_queue.py::test_claim -q

# qa（Python 3.13，uv；在 qa/ 下运行，配置读 qa/.env）
cd qa
uv sync
uv run uvicorn app.main:app --host 127.0.0.1 --port 8100   # 启动时自动 alembic upgrade head
uv run python worker.py                                     # 执行 worker，必须独立进程
uv run pytest -q
uv run pytest tests/test_core.py -q
uv run ruff check app worker.py               # ruff 已配置（line-length 100）

# web（Node >=22.18，pnpm）
cd web
pnpm install
pnpm dev        # :5173；/api /webhooks /am 代理到 127.0.0.1:8180（compose 的 nginx），不是 :8000
pnpm build      # tsc -b && vite build
pnpm test       # node --test tests/*.test.ts
pnpm lint       # ESLint + jsx-a11y
pnpm format:check

# 全栈
cp .env.example .env
docker compose up -d --build
docker compose --profile runner up -d --build runner
docker compose --profile bundled-db up -d --build      # 用内置 PG 时
```

CI（`.github/workflows/ci.yml`）跑 api pytest、web `build/test/lint/format:check` + 3 条键盘冒烟，以及 qa `ruff + pytest`。
本地想关定时任务：`VEGA_DISABLE_SCHEDULER=1`（api 测试 conftest 已设）。

## 架构要点

### 任务派发（api ↔ runner）

- 队列就是 DB 表 `runner_task`（不引入 MQ）：`api/vega/queue.py` 入队，runner 长轮询认领。
- 认领 SQL 有 PG（`FOR UPDATE SKIP LOCKED`）和 SQLite 两套，**改一套必须同步另一套**。
- 认领顺序是业务语义：`mr_review` 插队（MR 开着等结论）> `plan_turn` > `egm_review`（全局同时只跑一个）> 开发任务/EGM 项目任务。
- `payload.sticky_runner_id` 做粘性路由（方案会话要落在有 claude 会话文件的节点）；secrets（git token、claude env）单独 Fernet 加密存 `runner_task.secrets`。
- runner 在 `~/vega-workspace/<repo>` 保持常驻 clone，任务在独立 worktree 执行；`api/vega/claude.py` 把 `claude -p` 的 stream-json 归一化成事件流回传，全量落 `dev_task_event` 供任务页回放。

### MR 评审与自动放行

- GitLab 走自研 httpx 薄客户端 `api/vega/gitlab.py`（适配 13.12）。
- webhook 是**全实例单地址**，靠 `X-Gitlab-Token` 与各研发组 secret 比对来识别租户。
- 13.12 偶发不发 merge 事件，合并收尾由 `jobs.merge_poll`（10 分钟）轮询兜底，与 webhook 靠任务终态幂等去重。
- 自动放行在 `api/vega/autoflow.py`，**fail-closed**：未配 `auto_approve_prefixes` 或任一改动文件不命中 → 不放行；CI 必须绿；MR head sha 必须仍是初审时的 sha；冲突只通知负责人，禁止自动解决。

### 测试域（qa）

- qa-api 与 vega 共库：只写 `qa_*` 表，对 `person` / `dev_group` / `dev_system` / `requirement` 只读。
- 认证只认 Vega 签发的 HMAC token（`person_id.exp.sig`，共享 `VEGA_SECRET_KEY`），无本地用户体系。
- `qa/worker.py` 刻意独立于 uvicorn（`--reload` 会杀掉几十分钟的执行）：DB 认领 + advisory lock 数全局并发（AppSetting `max_concurrent_runs`）+ `worker_heartbeats` 判活，超时只回收失联 worker 的 run。
- 每次执行在 `qa/runner/.runs/<run_id>/` 生成独立目录，Node 侧 `qa/runner`（midscene + Playwright）按 YAML 用例跑，报告转 Markdown 落产物卷；用例按快照执行。

### 前端

- 两个客户端：`web/src/api.ts`（同源 `/api`，vega）与 `web/src/qa.ts`（`VITE_QA_API_BASE`，qa；dev 默认 `http://localhost:8100`）。
- token 存 localStorage `vega_token`，两个服务都用 `Authorization: Bearer`；401 统一踢回登录页。
- beUI 组件是源码内置在 `web/src/components` 的，不是 npm 依赖；国际化在 `web/src/i18n`（zh/en 两份要同步改）。

## 改代码前必看的约束

1. **`VEGA_SECRET_KEY` 是唯一主密钥**：既签登录 token（HMAC），又做落库 Fernet 加密（GitLab/octo/LLM token）。api 与 qa-api 必须一致；上线后更换 = 所有会话失效 + 已存密钥全部解不开。qa 的测试环境变量另用 `ENVIRONMENT_SECRET_KEY`，同样不可随意更换。
2. **两套 schema 迁移机制**：vega 用 `create_all`，只建缺失的表、**从不给已有表加列**——加字段必须写 `deploy/migrations/*.sql` 并在升级时手工执行。qa 用 Alembic（`qa/migrations/versions`），启动自动 upgrade，改 qa 模型必须新增 revision。
3. **LLM 流量不直连**：统一走 agent-memory proxy（`VEGA_AM_*`），模型解析链是 人员 → 研发组 → 项目（`api/vega/llm.py`）；proxy 不认 claude 原生模型名，兜底模型名必须显式配置。
4. **runner 安全边界**：`claude -p` 只加载用户级设置（`--setting-sources user`），防止 clone 来的仓库用 `.claude/settings.json` 注入 hooks；git 只放行只读子命令。
5. **qa worker 不要并回 api 进程**，也不要用 `--reload` 跑它。
6. **api 测试的 env 必须在 import vega 前设置**：`api/tests/conftest.py` 用临时 SQLite、固定密钥、关调度器，并预置一个在线 runner 节点（后端拒收无在线节点的会话请求）。新测试沿用这套 fixture。

## 文档索引

- `README.md`：功能与部署总览（最新）
- `deploy/README.md`：部署、runner 装机、备份与升级注意事项
- `DESIGN.md`：v3 设计记录；前端后来换成 beUI/React 19，过时处以代码为准
- `CASE-AUTHORING.md`、`CD-AUTOTEST.md`、`EGM-INTEGRATION.md`：测试用例、部署触发测试、EGM 集成的模块设计
- `api/runner-claude.md`：构建进 runner 镜像的全局提示词（四个只读能力的用法约定）