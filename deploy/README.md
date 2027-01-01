# vega 部署手册（Docker Compose）

仓库根 `docker-compose.yml` 定义整套编排，可部署到任意装有 Docker 的 Linux 主机，也可在本机跑。

## 组成

| 服务 | 说明 |
|---|---|
| `db` | 可选（`--profile bundled-db`）；用外部 PostgreSQL 时不启动 |
| `api` | FastAPI，容器内 8000，不对外暴露 |
| `web` | nginx 托管前端 + 反代 `/api` `/webhooks`，宿主机 `8180` |
| `runner` | 可选（`--profile runner`），执行 claude 的节点；工具链全在镜像里 |
| `preview-gateway` | 人工调整预览网关（与 `api` 同镜像，`python -m vega.preview_gateway`），宿主机发布 `18200-18299`（独立端口 = 独立 origin，仅内网）；反代到 `runner:<内部端口>` 并注入 `annotate.js` |
| `qa-api` | 测试域 API，容器内 8000，宿主机 `8100`；与 vega 共库，只建 `qa_*` 表 |
| `qa-worker` | 测试域执行器（Python + Node + Chromium），长任务，独立进程 |
| `playground` | 可选（`--profile qa-playground`），单个调试台容器（5831/19030+），bridge 网络发布端口，8G/4 核上限 |
| `playground-2` / `playground-3` | 可选扩容池成员（`--profile qa-playground-pool`，与 `qa-playground` 同开），端口 5841/19040+、5851/19050+ |

## 前置

- Docker 24+ / Compose v2.20+（`depends_on.required`），宿主机 8180 与预览端口段 `18200-18299` 空闲。人工调整预览端口只应对内网开放（预览会暴露 devserver 页面；访问需签名 token），不要映射到公网。
- 用 `remote.sh` 部署时目标机要有 `flock`（util-linux，发行版默认自带）和 `rsync`。
- PostgreSQL 17（可选）：用外部实例时把连接串写进 `.env` 的 `VEGA_DATABASE_URL`；不想准备就 `--profile bundled-db` 起内置库。
- api/runner 能访问 agent-memory（地址见 `.env` 的 `VEGA_AM_BASE_URL` / `VEGA_AM_HUB_BASE_URL`），runner 另需访问 GitLab 与 `VEGA_CRG_EMBEDDING_BASE_URL`。
- GitLab 服务器能回访 `http://<host>:8180`（配 webhook 用）。

## 远程部署脚本

`deploy/remote.sh` 在任意能 ssh 到目标机的主机上运行：rsync 同步源码 → 目标机 `docker compose build` → `up -d --no-deps`（用外部数据库时不启动 db）→ 健康检查。默认构建并启动 `api` / `web` / `runner` / `preview-gateway` 四个服务（`preview-gateway` 承载人工调整预览 18200-18299 端口）。另有 `--check`（只读）与 `--rollback`（回到上一个镜像版本）。

连接信息放本机 `~/.config/vega/remote.env`（不要提交），模板见 `deploy/remote.env.example`：

```bash
DEPLOY_SSH=user@your-host
DEPLOY_DIR=/path/to/app
DEPLOY_URL=http://your-host:8180
```

同名环境变量也可以（本地文件优先）；文件路径可用 `DEPLOY_CONF` 覆盖。缺少必填项时脚本以 2 退出并打印模板。用法：

```bash
bash deploy/remote.sh                  # 预演部署（dry-run，只打印命令）
bash deploy/remote.sh --yes            # 真正部署
bash deploy/remote.sh --check          # 只读健康检查，不动服务
bash deploy/remote.sh --rollback       # 预演回滚到上一个版本
bash deploy/remote.sh --rollback --yes # 真正回滚
bash deploy/remote.sh --yes --services web # 只重建/重启指定服务（api,web,runner,preview-gateway 逗号分隔）
bash deploy/remote.sh --yes --services preview-gateway # 只重建/重启人工调整预览网关
```

也可以直接在目标机上运行（非 macOS 时自动跳过 rsync，构建当前目录的源码）；`DEPLOY_MODE=ssh|local` 可强制模式。

`--services` 只 build/up 列出的服务；未列出的服务保持当前运行容器不动，部署后一致性校验按服务分别比对（重建的服务须等于本次提交，未重建的须等于其当前容器里的 `VEGA_BUILD_SHA`，未重建服务容器缺失会 fail-closed；旧部署尚未包含 `preview-gateway` 时，未选择它则按可选服务跳过校验，不阻塞 `--services web` 等三服务部分部署）。只改前端可用 `--services web`；改 `api/`（含 runner/preview-gateway 共用代码）用 `--services api,runner,preview-gateway`；改 Dockerfile/compose 建议不带 `--services` 全量。默认全量，回滚逻辑不变（`preview-gateway` 也打 `rollback-*` tag，旧部署无该服务时回滚自动跳过它）。

镜像层缓存：各 Dockerfile 的 `ARG GIT_SHA` 已移到依赖层之后，改业务代码不会让 apt/npm/uv/JDTLS 层缓存失效；首次使用新 Dockerfile 需重建一次依赖层，之后每次部署只重建代码层。

### 部署一致性与互斥

- **提交号注入与校验**：构建时把本次提交号通过 `GIT_SHA` build arg 写进镜像（api/web/runner/preview-gateway 的 Dockerfile 落成环境变量 `VEGA_BUILD_SHA`），`up` 之后 `deploy/verify-build-sha.sh` 逐个 `docker exec` 读出来和本地比对；不一致、容器没起来或 `exec` 失败都会打印 expected/actual 并以 1 退出——**api 更新了但 runner 还是旧镜像这种半吊子部署会当场失败**。`preview-gateway` 为可选校验：默认全量部署/`--services preview-gateway` 时传 `--include-preview-gateway` 校验；单独调用校验脚本时默认仍只校验 api/runner/web，以兼容旧部署。提交号取本机 `git rev-parse --short=12 HEAD`，也可用 `DEPLOY_GIT_SHA` 显式指定（目标机上直接跑、目录不是 git 仓库时必须给，否则跳过校验并提示）。
- **互斥**：只有 `--yes` 加锁。本机一把（`${TMPDIR}` 下按目标机+目录命名的 `mkdir` 原子锁，同机重复触发立即失败），目标机一把（`$DEPLOY_DIR/.deploy.lock` 上的 `flock -w 10`，由后台进程持有到部署结束，退出时写 `.deploy.lock.release` 并释放）。拿不到锁直接报错退出，不排队。`--check` 与 dry-run 不加锁。
- **部署前排空**：重启 runner 前（构建完成后、`up` 之前）通过 `docker compose exec -T api python -c …` 只读查询 `runner_task` 中 `claimed/running` 的任务；有活跃任务时默认每 `DEPLOY_DRAIN_INTERVAL=10`s 轮询等待，最长 `DEPLOY_DRAIN_TIMEOUT=600`s，超时打印任务清单并以 1 退出且不重启服务；`FORCE_DEPLOY=1` 跳过等待并打印警告。`--services web` 等不重启 runner 的子集自动跳过等待；`--check` 只读输出活跃任务不阻塞。查询失败（api 未运行/数据库不可达）只告警不阻塞，避免故障恢复被卡死。
- **runner 优雅退出与续跑**：compose 给 runner 配 `stop_grace_period: 45s`，runner 收到 SIGTERM/SIGINT 后停止认领，等待执行中任务至 `RUNNER_DRAIN_SECONDS`（默认 30s）后退出；重启后 `_fail_orphan_tasks` 把被中断的开发任务带 `resume=true` 重新入队（不消耗重试次数），runner 保留已有 worktree 进度继续跑。
- 回归测试：`bash deploy/tests/sandbox-test.sh`，用假 docker/flock/curl 在临时目录跑完整部署流程，不碰真实 Docker 与网络。

## 首次部署

```bash
cp .env.example .env
```

`.env` 里至少改三项：`VEGA_DATABASE_URL`（库名/密码，密码避开 `@ : /`）、`VEGA_SECRET_KEY`（长随机串，**上线后不可更换**：它是 token 签名与落库加密的同一主密钥）、`VEGA_ADMIN_PASSWORD`。

用外部 PG 时先在实例上建好库与角色（`CREATE DATABASE` 不能和别的语句同批）：

```bash
psql "$ADMIN_DATABASE_URL" -c "CREATE ROLE vega LOGIN PASSWORD '<与 .env 一致>'"
psql "$ADMIN_DATABASE_URL" -c "CREATE DATABASE vega OWNER vega"
```

然后启动（`db` 在 `bundled-db` profile 里，默认不启）。**用外部数据库时必须 `--no-deps` 且不要带 `db`**，否则会与外部数据库争端口、整批容器停在 `Created`：

```bash
docker compose up -d --build --no-deps api web preview-gateway
docker compose --profile runner up -d --build --no-deps runner
```

内置 PG：`.env` 改 `...@db:5432/vega`、设 `POSTGRES_PASSWORD`，`docker compose --profile bundled-db up -d --build`。

登录 `http://<host>:8180`，用 `VEGA_ADMIN_USERNAME`/`VEGA_ADMIN_PASSWORD`（首次启动自动建档，之后改 env 不重置已有账号）。

之后「集成」页填 GitLab 地址与 token，「研发组」为每组配 webhook secret；地址为 `<VEGA_API_URL>/webhooks/gitlab`（`VEGA_API_URL` 填 GitLab 能访问的基地址）。

## 人工调整预览（preview-gateway）

「人工调整」页签的前端预览由 `preview-gateway` 以独立端口暴露（每活跃预览占一个端口 = 独立 origin，默认宿主机与容器侧均为 `18200-18299`）。compose 的宿主机与容器侧端口映射统一读 `VEGA_PREVIEW_PORT_START/END`（默认 18200/18299），网关/API 也按同一组变量分配端口。端口段冲突时在 `.env` 改 `VEGA_PREVIEW_PORT_START`/`VEGA_PREVIEW_PORT_END` 为空闲段即可（两侧同步生效，不要再单独配 `VEGA_PREVIEW_PORTS`）。网关与 api/runner 同 compose 网络，反代到 `runner:<预览内部端口>`；容器内自动识别的预览会由 runner 分配空闲内部端口（并发上限 `VEGA_PREVIEW_MAX_CONCURRENT`，默认 3；空闲 `VEGA_PREVIEW_IDLE_MINUTES` 默认 15 分钟自动停），自定义 `preview_config` 仍按其 `port`。

- 浏览器访问人工调整预览需放行主机 `18200-18299`（只在内网/办公网开放；不要暴露公网）。
- 经反向代理/域名访问时，在 `.env` 设置 `VEGA_PREVIEW_PUBLIC_HOST`（浏览器可达主机名）与 `VEGA_PREVIEW_WEB_ORIGIN`（Vega web origin，预览 `postMessage` 精确 targetOrigin，不用 `*`）；`VEGA_PREVIEW_RUNNER_HOST` 默认 `runner`。
- 预览 token 由 API 用 `VEGA_SECRET_KEY` 签发，绑定 user+thread+system+kind，停止/完成人工调整即失效。

## runner 节点

1. 界面「节点」新建，复制发放 token；2. `.env` 写 `VEGA_RUNNER_TOKEN=…`（`VEGA_RUNNER_NAME` 可改）；3. `docker compose --profile runner up -d --build runner`（内置 PG 再加 `--profile bundled-db`）。节点页显示在线即通。

镜像内置：claude CLI、LSP（Python `pyright-langserver` / TypeScript `typescript-language-server` / Java `jdtls` + JRE 25）、code-review-graph、serena、ast-grep、git、Anthropic document-skills（`xlsx` / `docx` / `pptx` / `pdf`，vendor 在 `api/vendor/document-skills`，镜像内 `/opt/document-skills`）及其运行时依赖：apt `pandoc`、`poppler-utils`（pdftotext/pdftoppm）、`qpdf`、`libreoffice-writer/calc/impress`（`soffice`）、`tesseract-ocr`；Python（`/app/.venv`）`openpyxl`、`pandas`、`markitdown`、`python-pptx`、`Pillow`、`defusedxml`、`lxml`、`pypdf`、`pdfplumber`、`pypdfium2`、`pytesseract`、`pdf2image`；npm 全局 `docx`、`pptxgenjs`、`react`、`react-dom`、`react-icons`、`sharp`（`NODE_PATH=/usr/local/lib/node_modules`）。code-review-graph 与 serena 的 MCP 条目在 runner 启动时按 `.env` 写入 `CLAUDE_CONFIG_DIR/.claude.json`（即 `/root/.claude-vega/.claude.json`）；document-skills 在 runner 启动时从 `/opt/document-skills` 幂等同步到 `/root/.claude-vega/skills/<name>/`。全局提示词在 `api/runner-claude.md`，构建时放到 `/opt/runner-claude.md`，runner 启动时从那里幂等同步到 `/root/.claude-vega/CLAUDE.md`。

## 测试域（qa-api / qa-worker / 调试台）

`deploy/remote.sh` 只管 vega 主链路的 api/web/runner/preview-gateway（第 3 步 `docker compose build api web runner preview-gateway`），**测试域三件套不在自动部署范围内**，要单独构建与启动。原因：测试域和 vega 共库，qa 侧迁移一执行就动生产表结构，必须由人确认时机。

```bash
cd <部署目录>
bash deploy/remote.sh --yes                      # 先按常规流程部署 vega（可选）
docker compose build qa-api qa-worker            # 首次/升级测试域时构建；worker 镜像约 1.5GB
docker compose up -d qa-api qa-worker            # qa-api 起来时自动 alembic upgrade head
docker compose logs -f qa-api | head -50         # 看迁移与启动日志
docker compose --profile qa-playground up -d     # 需要调试台时只起 playground 一个（5831）
# 需要三台调试台（5831/5841/5851）时两个 profile 一起带：
docker compose --profile qa-playground --profile qa-playground-pool up -d
```

构建期如果机器上开了代理（`~/.docker/config.json` 里有 `proxies.default`），docker 会把它注入构建容器；代理监听 `127.0.0.1` 时构建容器里连不通，表现为 `pip install uv` / `apt-get update` 全部 `Connection refused`。绕法：临时用一份去掉了 `proxies` 的 docker 配置构建，例如 `cp -R ~/.docker /tmp/dockercfg`、删掉 `/tmp/dockercfg/config.json` 的 `proxies` 键，再 `DOCKER_CONFIG=/tmp/dockercfg docker compose build qa-api qa-worker`。

卷与共享要求（两容器必须挂同一份，否则功能静默失效）：

| 卷 | 挂载点 | 说明 |
|---|---|---|
| `qa-run-artifacts` | `/app/runner/.runs` | 执行产物是权威，qa-api 托管报告与截图 |
| `qa-midscene` | `/app/runner/midscene_run` | AI 缓存，跨 run 共享，playground 也挂 |
| `qa-test-assets` | `/app/assets` | 测试文件库：上传的附件执行时按名字取 |

端口：`8100`（qa-api）、`5831`（`playground` 控制端口）与 `19030+`（每个容器 10 个槽位的 UI 端口）；扩容池成员 `playground-2/3` 另占 `5841/5851` 与 `19040+/19050+`。调试台用 bridge 网络并发布端口（qa-api 经 `host.docker.internal` 访问控制端口），每台 8G 内存 / 4 核上限，三台全开最多约 24G 内存与 12 核；机器扛不住时用 `PLAYGROUND_MEM_LIMIT` / `PLAYGROUND_CPUS` 调小，或 `docker compose --profile qa-playground --profile qa-playground-pool down` 两套 profile 一起关。

配置要点：

- `QA_ENVIRONMENT_SECRET_KEY` 是测试环境变量的加密密钥，**上线后不可更换**（换了已存的环境密钥全解不开）；vega 侧另有 `VEGA_SECRET_KEY`，两边要一致。
- `QA_PUBLIC_BASE_URL` 填浏览器能访问到的 qa-api 地址（报告/附件链接用它拼绝对地址）。
- `PLAYGROUND_POOL` 默认 `5831:19030,5841:19040,5851:19050`；qa-api 逐个探测列出的成员，连不上的自动跳过（不报错，池页面标为离线），qa-worker 不读该变量。本地只起 `playground` 一个容器时其余两个端口未监听会立即跳过；想避免池页面出现离线槽位可在 `.env` 设 `PLAYGROUND_POOL=5831:19030`。三台全开时保持默认值即可。
- `PLAYGROUND_TOKEN` 控制端口共享令牌；留空则不校验，仅适合内网自用。
- `MAX_UPLOAD_BYTES` / `MAX_PROJECT_ASSETS_BYTES` / `MAX_DOWNLOAD_BYTES` 按需要调，默认 20MB / 100MB / 50MB。
- 调试台容器不接数据库：登录/检查用例的配置由 qa-api 随请求传进来。

回滚：

```bash
docker images | grep aster-qa-(api|worker)        # 找回上一个镜像 ID
docker tag <旧镜像ID> aster-qa-api:vega            # worker 同理
docker compose up -d --no-deps qa-api qa-worker    # 只重建这两个，不动 vega 主链路
```

镜像回滚**不会回滚已经执行的 alembic 迁移**。测试域升级前先备份：

```bash
pg_dump -h <db-host> -U <user> vega | gzip > vega-$(date +%F)-pre-qa-upgrade.sql.gz
```

升级后若要真的退回旧 schema，只能用备份恢复（或手写 downgrade SQL），别指望重建旧镜像。升级前把 qa-worker 停掉、等手头 run 结束（`stop_grace_period` 900s），避免旧代码写新表。

## 数据与备份

卷：`pgdata`（仅内置 PG）、`claude-config`（claude 会话/插件/全局提示词）、`runner-home`、`runner-workspace`（常驻仓库与 worktree）、`qa-run-artifacts`、`qa-midscene`、`qa-test-assets`（测试域，见上节）。

用外部 PG 时，vega 的数据在数据库主机的卷里，备份也在那边做（连接信息见部署机的 `.env`）：

```bash
pg_dump -h <db-host> -U <user> vega | gzip > vega-$(date +%F).sql.gz
```

内置 PG：`docker compose exec -T db pg_dump -U vega vega | gzip > …`。

共用数据库实例时要接受它的生命周期：对方 `docker compose down -v` 会把 vega 库一起删掉。

SQLite 模式（`VEGA_DATABASE_URL=sqlite+aiosqlite:////data/vega.db`）直接备份 `./data/vega.db`。

## 升级

`docker compose up -d --build`，或 `deploy/remote.sh --yes`（会先给当前镜像打 `rollback-<时间戳>` tag，失败可 `--rollback`）。要点：

- 建表用 `create_all`：**只建新表，不会给已有表加列**；新增字段需先手工 `ALTER TABLE`（旧数据保留），后续接 Alembic 版本化。
- `VEGA_SECRET_KEY` 保持不变，否则已存 token 全解不开、只能重录。
- 手工迁移脚本不随 api 启动执行，按 `./migrations/README.md` 的日期顺序执行。
- LSP 插件构建时装进镜像，`claude-config` 卷只在首次创建时从镜像播种；全局提示词（`/root/.claude-vega/CLAUDE.md`）与 document-skills 一样，由 runner 每次启动时从镜像 `/opt/runner-claude.md` 幂等同步，**已有卷升级后不需要删卷**；LSP 插件若需重建则 `docker compose rm -sf runner && docker volume rm vega_claude-config`（会丢 claude 本地会话记忆）。
- `claude-config` 卷里的 document-skills（`/root/.claude-vega/skills/<name>/`）由 runner 每次启动时从镜像 `/opt/document-skills` 幂等同步（新增记 installed、内容变化覆盖记 updated、未变跳过），**已有卷升级后不需要删卷**；镜像更新技能版本后重启 runner 即生效。

## 构建平台与代理

- 镜像按构建机架构出（例如 Apple Silicon 上是 arm64、amd64 服务器上是 amd64）。要么直接在目标服务器上构建，要么在别的机器上指定平台：

```bash
DOCKER_DEFAULT_PLATFORM=linux/amd64 docker compose build
```

- 手工构建（不经 `remote.sh`）时带上提交号，之后才能通过一致性校验：`GIT_SHA=$(git rev-parse --short=12 HEAD) docker compose build`。

- runner 构建需 `download.eclipse.org`（jdtls，48MB）。claude 官方插件市场三个 LSP 插件已内置 `api/vendor/claude-plugins`（市场名 `vega-plugins`），不依赖 GitHub。
- 默认国内镜像作为 build args 透传：`PIP_INDEX_URL`（清华）、`NPM_REGISTRY`（npmmirror）、`APT_MIRROR`（清华）。
- 慢网 jdtls 可本地起 HTTP 服务覆盖：`JDTLS_URL=http://<host>:18099/jdtls.tar.gz docker compose --profile runner build runner`。
- rtk 默认从 GitHub Releases 下载，超时/被墙可覆盖为镜像前缀（保留路径）：`RTK_BASE_URL=https://gh-proxy.com/https://github.com/rtk-ai/rtk/releases/download docker compose --profile runner build runner`（写进 `.env` 亦可）。
- rtk 版本默认 `1.4.0`（`RTK_VERSION` 透传）。v1.2.0+ 的 x86_64 musl 二进制含未保护的 AVX2 指令，无 AVX2 的老 CPU（如 Intel Xeon E5-2620 v2）运行会 `Illegal instruction`；这类机器设 `RTK_VERSION=1.1.0` 重新构建即可（上游 issue #5043/#5115/#5526）。
- 代理坑：宿主 `http_proxy=http://127.0.0.1:…`（mihomo）与 `~/.docker/config.json` 的 `proxies` 会被注入构建容器，`127.0.0.1` 指向容器自身导致 pip/npm 连不上。清掉 `proxies` 段或换可达地址，并：

```bash
env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY docker compose build
```

## 已知限制

- CORS 目前 `*` + credentials，内部试用期可用；对外前必须收紧到实际域名（`api/vega/main.py`）。
- api/web/runner 日志走 json-file，单文件 20MB × 5。

## Interface

编排由仓库根 `docker-compose.yml` 定义；本目录提供 nginx 站点配置、远程部署脚本与手工 SQL 迁移。

| 路径 | 作用 |
|---|---|
| `remote.sh` | 远程部署 / 健康检查 / 回滚（SSH + rsync + docker compose） |
| `verify-build-sha.sh` | 部署后校验 api/runner/web（可选 `--include-preview-gateway`）容器内 `VEGA_BUILD_SHA` 与本次提交一致 |
| `tests/sandbox-test.sh` | 上述两者的沙箱回归测试（假 docker/flock/curl） |
| `remote.env.example` | `remote.sh` 的连接信息模板 |
| `nginx.conf` | web 容器站点配置：托管前端静态文件并反代 API |
| `./migrations/README.md` | 数据库手工迁移脚本契约（按日期顺序执行） |

`nginx.conf` 路由 [nginx.conf:location]：`= /am` → 302 `/am/`；`/am/` 反代 `http://api:8000` 仅设 Host；`/api/v1/` 反代 api，`client_max_body_size 32m`、`proxy_read_timeout 600s`；`/assets/` `try_files $uri @am`（本地优先，未命中回源 api）；`@am` 反代 `http://api:8000`；`= /logo.png` 反代 api；`~ ^/grok-ball\.[0-9a-f]+\.js$`、`/avatars/`、`= /favicon.svg` 为 public 静态资源并显式设 `Cache-Control`（哈希 grok-ball 一年 immutable，头像/favicon 一周）；`/api/` 反代 api，SSE 关缓冲/缓存，读写超时 3600s；`/webhooks/` 反代 api 透传客户端 IP；`/` `try_files $uri $uri/ /index.html`。

## Invariants

- 全局 `client_max_body_size 20m`；`/api/v1/` 提到 32m，与 hub `MEMORY_MAX_BODY_BYTES` 对齐 [nginx.conf:client_max_body_size]。
- `/api/` 必须保持 `proxy_http_version 1.1`、`Connection ""`、`proxy_buffering off`、`proxy_cache off`，SSE 才能逐条下发；3600s 超时防默认 60s 掐断 [nginx.conf:proxy_buffering]。
- `/api/v1/` 是更长前缀，**不继承** `/api/` 的 SSE 设置（只设 Host，默认缓冲、600s 读超时）——需流式的接口不要挂 `/api/v1/` 下。
- `public/` 下的 `/avatars/` 与 `/favicon.svg` 固定文件名给 7 天缓存；`grok-ball` 以内容哈希命名（`web/public/grok-ball.<hash>.js`）给一年 immutable，内容变更必须同时改文件名与 `GrokBall.tsx` 引用。
- `/assets/` 本地优先经 `@am` 回源，避免面板静态资源与 VEGA `/assets` 冲突 [nginx.conf:try_files $uri @am]。
- 精确匹配 `= /am`、`= /logo.png` 优先于前缀；`/` 兜底 index.html [nginx.conf:location = /logo.png]。
- 只有 `/api/` 与 `/webhooks/` 设 `X-Real-IP`/`X-Forwarded-For`；其余反代只有 Host。
- 迁移脚本不随 api 启动执行，必须按 `./migrations/README.md` 日期顺序手工执行；是 `create_all` 不加列的补偿机制。

## Side Effects

对 `api:8000` 建上游连接（`/am/`、`/api/v1/`、`@am`、`/logo.png`、`/api/`、`/webhooks/`）[nginx.conf:proxy_pass http://api:8000]；从 `/usr/share/nginx/html` 读静态文件 [nginx.conf:root]；`/am` 返回 302；`/webhooks/` 把 GitLab webhook 暴露到宿主 8180；请求体上限默认 20m、`/api/v1/` 32m；迁移脚本执行 DDL 与数据回填并向 psql 输出报告，执行前必须备份。

## Verification

```bash
docker compose exec web nginx -t
curl -sI http://127.0.0.1:8180/am | head -1        # 期望 302
curl -s  http://127.0.0.1:8180/ | head -1          # 期望 index.html
```

迁移与备份命令见 `./migrations/README.md`。