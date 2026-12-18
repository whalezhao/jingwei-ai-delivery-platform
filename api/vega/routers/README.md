# vega-api 路由层（`api/vega/routers`）

## Overview

FastAPI `APIRouter` 模块集合，由 `api/vega/main.py` 的 `create_app` 遍历本包并
`include_router(r.router)` 自动挂载（`am.py` 另有 `panel_router` 需单独 include）。
每个模块声明自己的 URL 前缀与鉴权依赖，业务逻辑大多下沉到 `jobs`、`queue`、`notify`、
`autoflow`、`rework`、`llm` 等模块；本目录负责 HTTP 契约、权限判定与请求/响应塑形。
无子目录，本文件即该包的完整契约。

## Interface

共享塑形函数：

- `person_to_out(p)` — `Person` → 前端字典，LLM/AM 密钥只暴露 `has_*` 布尔 —— `[__init__.py:8]`
- `group_to_out` / `system_to_out` / `task_to_out` — 组/系统/任务输出模型 —— `[groups.py:59]` `[systems.py:38]` `[tasks.py:51]`
- `enqueue_dev_task(db, task, req, project, group)` — 建分支名、拼提示词、入队 `dev_task` —— `[tasks.py:284]`
- `enqueue_project_egm_job(db, project, kind, person=None)` / `egm_drift_sweep(db)` — 项目级 EGM 任务 —— `[systems.py:261]` `[systems.py:324]`
- `am_enabled` / `hub_base_url` / `apply_proxy_url` / `env_proxy_url` / `am_names` —— `[am.py:37-57]` `[am.py:144]`
- `scrub_token` / `parse_findings` — 抹除 URL 中的 `oauth2:<token>`；解析 Goldfish 报告 —— `[runner_api.py:55]` `[runner_api.py:437]`
- `HEARTBEAT_OFFLINE_S = 90` — 节点离线阈值，被 `status.py` 复用 —— `[nodes.py:20]`

路由清单（前缀 → 职责 / 关键端点）：

| 模块 | 前缀 | 端点 |
|---|---|---|
| `auth.py` | `/api/auth` | `POST /login`、`POST /password`（校验旧密码）`[auth.py:14,20]` |
| `setup.py` | `/api/setup` | `GET ""` 初始化 checklist（GitLab/系统/AM/runner/人员）`[setup.py:18]` |
| `status.py` | `/api/status` | `GET ""` 在线节点数、队列计数、AM 开关 `[status.py:23]` |
| `people.py` | `/api/people` | CRUD；`/{id}/gitlab-accounts` 增删查（token 现场 whoami 校验）`[people.py:49-223]` |
| `llm.py` | `/api/llm` | `GET /options` 模型/上下文窗口选项；`POST /test` 当前登录人 LLM 连通性试连（表单值优先、留空回落已保存配置，不写库）`[llm.py:20,30]` |
| `projects.py` | `/api/projects` | 项目 CRUD，删除前要求解绑研发组 `[projects.py:30-95]` |
| `nodes.py` | `/api/runner-nodes` | 节点列表/创建（token 只返回一次）/删除 `[nodes.py:32,61,75]` |
| `groups.py` | `/api/groups` | 研发组 CRUD；`code-report`、`octo-test`、成员/账号、octo/GitLab 对配、`scan` `[groups.py:172-653]` |
| `systems.py` | `/api/systems` | 系统 CRUD、`gitlab-environments`、EGM `egm-jobs` / `egm-reports` `[systems.py:65-441]` |
| `requirements.py` | `/api/requirements` | 需求 CRUD/标签/认领、文档上传/定稿/撤回、方案版本、`plan/messages`、`plan/stream`(SSE)、评审、停止/清除、建任务 `[requirements.py:142-1508]` |
| `tasks.py` | `/api/dev-tasks` | 任务列表/详情/事件回放、`POST /{id}/dispatch` `[tasks.py:92-399]` |
| `runner_api.py` | `/api/runner` | 心跳、长轮询 `/next`、文档/附件下载、`events`、`state`、`result` `[runner_api.py:82-773]` |
| `webhooks.py` | `/webhooks/gitlab` | 单入口 webhook，按 `X-Gitlab-Token` 识别租户 `[webhooks.py:64]` |
| `integrations.py` | `/api/integrations` | octo/AM/AI 球配置、事件/通知/MR 评审历史 `[integrations.py:34-305]` |
| `am.py` | `/api/am` + 无前缀 `panel_router` | 状态、免登会话、团队/专家下拉；`/am/*`、`/api/v1/*`、`/assets/*`、`/logo.png` 反代 `[am.py:84-261]` |
| `code_stats.py` | `/api/code-stats` | 区间统计查询；`POST /collect` 管理员手动补采（≤31 天）`[code_stats.py:19,40]` |
| `workbench.py` | `/api/workbench` | `GET ""` 需求→任务→MR/CI/合并全链路快照 `[workbench.py:69]` |

## Invariants

- **鉴权分层**：普通接口依赖 `current_person`；管理操作依赖 `require_admin`；runner 侧接口用
  `Authorization: Bearer <token>` 的 SHA-256 与 `RunnerNode.token_hash` 比对，失败 401 —— `[runner_api.py:69]`
- **webhook 单地址识别租户**：token 逐组比对 `DevGroup.webhook_secret`，不匹配即 403；
  处理异常只记日志仍返回 200，避免 GitLab 重试风暴 —— `[webhooks.py:64]`
- **需求两段式认领**：普通需求未定稿由 `product` 认领、定稿后由 `dev` 认领；`bug` 跳过文档直接 `dev`；
  管理员不受角色限制 —— `[requirements.py:111,606]`
- **详情可见性**：已认领需求只有认领人/管理员可打开；已移交待开发时仅对 `dev` 开放 —— `[requirements.py:122]`
- **状态门禁**：`confirmed/archived/online` 的需求禁止改需求内容、上传文档/附件、继续对话；
  仅方案定稿会置 `confirmed` 并自动建一个 `DevTask` —— `[requirements.py:239,1440]`
- **粘性 runner**：`plan_turn` 认领即把 `plan_runner_id` 写回需求；后续轮次 payload 带
  `sticky_runner_id`；节点删除时解绑并要求重新会话 —— `[runner_api.py:112]` `[nodes.py:75]` `[requirements.py:1002]`
- **在线节点前置**：没有 90s 内心跳的节点（或绑定节点离线）时消息直接 409，不制造永久 queued —— `[requirements.py:760]`
- **模式约束**：文档未定稿只能 `requirement` 模式，定稿后只能 `plan`；EGM 技能仅 `plan` 可用 —— `[requirements.py:791]`
- **单飞约束**：同一需求同时只允许一轮 Goldfish 评审运行；同一系统同时只允许一个 EGM 任务；
  停止/清除会话前要求先停生成 —— `[requirements.py:1133,1232]` `[systems.py:272]`
- **幂等收尾**：`post_result` 对已 `cancelled` 的任务直接返回；MR 评审按
  `(system_id, mr_iid, head_sha)` 落库；webhook 合并收尾对 `done` 任务幂等 —— `[runner_api.py:315,703]` `[webhooks.py:397]`
- **敏感信息**：GitLab/octo/LLM/AM 密钥统一 Fernet 加密（`VEGA_SECRET_KEY`）；错误文本入库/通知前
  必须 `scrub_token` 抹掉远端 URL 中的 token —— `[runner_api.py:55,592]`
- **事件噪声过滤**：逐 token 的 `thinking_tokens` 与 `init` 不落库；SSE 直播帧按 `mode` 隔离 —— `[runner_api.py:59,184]`
- **标签格式**：逗号分隔、去重、单个 ≤32 字符、最多 10 个 —— `[requirements.py:67]`
- **附件限制**：单文件 ≤10MB、一次最多 10 个，且只能绑定本人未发送的附件 —— `[requirements.py:1270,817]`

## Side Effects

- **数据库写入**：需求/文档/方案版本/消息/事件/评审/任务/节点/组/系统/AppSetting 等表；
  删除需求会显式清理其文档、方案、消息、事件、附件、`RunnerTask`（无级联）`[requirements.py:280]`
- **任务入队**：`plan_turn`、`dev_task`、`egm_review`、`egm_job`、`mr_review` 写 `runner_task`
  并携带独立 Fernet 加密的 `secrets`（`claude_env`、`git_token`）`[requirements.py:1014]` `[systems.py:312]`
- **GitLab 调用**：验证个人 token、拉成员/环境、建 MR（开发任务与 EGM bootstrap）、MR 评论/流水线门禁
  `[people.py:191]` `[runner_api.py:608,735]` `[webhooks.py:158]`
- **octo 通知**：任务失败/MR 创建/评审结论/EGM 完成/代码报表/测试消息，按负责人 @ —— `[runner_api.py:572-691]` `[groups.py:251,275]`
- **后台任务**：保存研发组后自动扫项目/同步群成员（独立 DB session）—— `[groups.py:141-169]`
- **外部反向代理**：`/am/*`、`/api/v1/*`、面板静态资源流式转发到 agent-memory hub（去逐跳头）—— `[am.py:204-261]`
- **SSE 广播**：`bus.publish` 推送 `plan_text` / `plan_raw` / `plan_usage` / `plan_done` / `dev_raw`
  等帧给 `/api/requirements/{id}/plan/stream` 订阅者 —— `[runner_api.py:241]` `[requirements.py:1353]`

## Verification

- Run: `cd api && uv run pytest -q`
- 相关单测：`uv run pytest tests/test_webhook.py tests/test_queue.py tests/test_plan_flow.py tests/test_dev_task_flow.py tests/test_workbench.py -q`
