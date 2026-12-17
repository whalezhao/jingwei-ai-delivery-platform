# 需求 1 全流程工具调用错误修复实测（2026-12-17）

针对本地 Docker Compose 项目 `vega`（http://127.0.0.1:8180/reqs/1，需求 `REQ-APP_CISDIGIT-2612-001` 缓存中心监控页面性能优化）中残留的四类工具调用错误，逐项定位、修复并在真实 runner/api 容器上重跑验证。

## 1. EGM light 方案评审批量被拒 / max_turns

### 根因

- `light_review_args` 只授予 `Write({art}/**)`，但 Claude Code 2.1.351 的 Write 工具实际按 Edit 路径规则判权，导致写 `consolidated_review_report.md` 被权限拒绝（任务 27 的 `Write` 失败共 13 条 is_error）。
- `--max-turns 30` 太小，拒绝调用+反复重试耗尽轮次，以 `error_max_turns` 结束。
- 评审 prompt 未禁止 Bash；无头评审没有 Bash 写权限，读关联仓 worktree 也被工作目录白名单拦截（任务 27 的 19 次 Bash 调用失败）。
- 关联仓 worktree 未作为 `--add-dir` 传入。

### 修复

- `api/vega/claude.py:light_review_args`：allowedTools 增加 `Edit({art}/**)`（保留 Write 无害），`--max-turns` 30 → 50，新增 `extra_dirs` 透传为 `--add-dir`；`egm_review_args` 同样支持 `extra_dirs`。
- `api/vega/runner.py`：评审传入全部 `prepared` worktree 作为 `extra_dirs`；`LIGHT_REVIEW_PROMPT` 与 `EGM_REVIEW_RULES` 明确只用 Read/Grep/Glob/LS 与产品目录 Write/Edit，禁止 Bash。
- 回归测试：`api/tests/test_egm.py`、`api/tests/test_runner_review_worktree.py`。

### 实测结果（重跑需求 1 light 评审）

- 触发：`POST /api/requirements/1/plan/review {"mode":"light"}` → plan_review `3`，runner_task `42`（egm_review）。
- `runner_task 42`：`done`，无 error，16:27:52 → 16:31:47 UTC。
- `plan_event` 统计：`thinking=10, tool_use=50, tool_result=50, usage=1`；`is_error=true / permission_denied / requires approval / was blocked / max_turns` 命中 **0**。
- 写入成功：seq 109 `Write {"file_path":"/root/vega-runner/egm/req-1/review-42/consolidated_review_report.md"}`，seq 110 `tool_result is_error=false`。
- 产物：`/root/vega-runner/egm/req-1/review-42/consolidated_review_report.md`（7,216 字节，标题「评审结论（REQ-APP_CISDIGIT-2612-001 缓存中心监控页面性能优化）」，含阻塞项/建议章节）。
- `plan_review 3`：`status=done`（runner 回报 reviewed），`report_md` 4,040 字符。

> 备注：第一次重跑创建的 runner_task `40` 因另一个 worker 同时重建本地栈、runner 被重启而由 `_fail_orphan_tasks` 标记为「runner 重启，任务中断」，属环境并发冲突，非本轮修复问题；协调后停掉另一 worker 重建，任务 42 为完整成功的验证轮次。

证据文件：`req1-tool-errors-2026-12-17/egm-task42-evidence.txt`、`egm-review-42-report.md`。

## 2. mr_review 5（system 133，MR 116，sha 672a9959）失败

### 根因

- webhook `_enqueue_mr_review_if_needed` 优先使用事件 `last_commit.id`；分支被强推/删建时 reopen/close 事件携带的旧 sha 已不在分支上，而 MR 详情 `detail.sha` 才是当前真实 head。
- runner `_exec_mr_review` 在 `cat-file` 找不到 sha 后直接按「不可达」跳过（`skipped`），没有尝试 GitLab 仍支持的按 sha fetch；API 随后把 skipped 记为 `failed: commit 672a9959 不可达`。

### 修复

- `api/vega/routers/webhooks.py`：`sha = detail.get("sha") or sha or ""`，优先详情当前 head。
- `api/vega/runner.py:_exec_mr_review`：`cat-file` 失败时用带 token 的 URL 执行 `git fetch --no-tags <authed> <mr['sha']>`，再 `cat-file` 确认；仍失败才 skipped。
- `api/vega/routers/runner_api.py:_finish_mr_review`：成功落库时清空 `review.error`（修复重放成功后仍残留旧错误文案）。
- 回归测试：`api/tests/test_p4_mr_review.py`、`api/tests/test_runner_review_worktree.py`。

### 实测结果（重放原失败 sha）

- 重放前：`mr_review 5` = `failed`，`error=commit 672a9959 不可达`。
- 重放：复制原 runner_task `34` 的 payload/secrets 入队为新任务 `43`（同一 `sha=672a99592d9a417a18e767b23241fdddab771eae`，MR 116）。
- `runner_task 43`：`mr_review`，`done`，无 error，16:32:31 → 16:32:50 UTC（约 19 秒）。
- `mr_review 5` 重放后：`verdict=approve`，`error` 为空，`commented=true`，摘要「Top N 选择、其他系列排序与请求序号防抖实现逻辑正确，i18n 同步补齐，未发现逻辑错误、安全问题或明显兼容性破坏。」

证据文件：`req1-tool-errors-2026-12-17/mr-review-5-replay-evidence.txt`。

## 3. dev 任务 pre-commit 钩子失败 / 工具缺失

### 根因

- `_exec_dev_task` 每次创建临时 HOME，pre-commit 看不到 `/root/.cache/pre-commit`，每次重新初始化钩子环境；Maven 看不到 `/root/.m2`，`spotless:check --offline` 找不到 parent POM；pnpm 缓存同理。
- runner 镜像只有 temurin **JRE 25**，缺 `jdk.compiler`，spotless 报 `NoClassDefFoundError: com/sun/source/tree/Tree`。
- 镜像缺 `xmllint`（`libxml2-utils`）、`mvn`（`maven`）、`pnpm`；前端 worktree 无 `node_modules`，`npx vue-tsc` / `npx eslint` 失败；后端执行器会用 `mvn` 命令。

### 修复

- `api/Dockerfile`：apt 增加 `libxml2-utils maven`；Java 从 `25-jre-jammy` 换 `25-jdk-jammy`；全局安装 `pnpm@10.4.1`。
- `api/vega/runner.py`：
  - `_dev_cache_env`：共享 `PRE_COMMIT_HOME`、`MAVEN_USER_HOME`、`MAVEN_OPTS -Dmaven.repo.local=...`、`npm_config_store_dir`（位于持久卷 `/root/vega-runner/.cache`），`npm_config_userconfig=/root/.npmrc`。
  - `_prepare_dev_workspace`：含 `pnpm-lock.yaml` + `package.json` 时执行 `pnpm install --frozen-lockfile --prefer-offline`；含 `mvnw` 且 `.pre-commit-config.yaml` 有 `spotless-check` 时在线预热 `./mvnw -B spotless:check -Drevision=nightly-SNAPSHOT -DratchetFrom=HEAD -q`（失败仅告警不阻断）。
  - `_install_precommit_hooks`：只装 `commit-msg`/`pre-commit` 钩子并清理 `pre-push`。
- 回归测试：`api/tests/test_dev_task_flow.py`。

### 实测结果

后端 worktree（`app-cisdigital-cap-cache-center`）在临时 HOME + 共享缓存下真实提交：

```text
COMMIT_RC= 0
[detached HEAD 1a283f3] feat(#1): verify pre-commit hooks
JAVA代码风格是否符合规范.................................................Passed
GIT防止提交大文件........................................................Passed
确保文本文件以单个换行符结尾.............................................Passed
检查json文件是否可以被解析...........................(no files to check)Skipped
检查xml文件是否可以被解析............................(no files to check)Skipped
检查yaml文件是否可以被解析...........................(no files to check)Skipped
GIT提交信息是否符合规范..................................................Passed
```

前端 worktree（`fe-cisdigital-cap-cache-center`）在临时 HOME 下真实提交：

```text
COMMIT_RC= 0
前端代码规范检查.........................................................Passed
GIT防止提交大文件........................................................Passed
GIT提交信息是否符合规范..................................................Passed
```

前端工具直接复现验证：

```text
node_modules exists: True
CMD npx vue-tsc --noEmit -p tsconfig.app.json RC= 0
CMD npx eslint --version RC= 0   (v9.39.4)
CMD pnpm --version RC= 0         (10.4.1)
```

镜像工具版本：

```text
/usr/bin/xmllint
/usr/bin/mvn        Apache Maven 3.9.9
/usr/local/bin/pnpm 10.4.1
openjdk version "25.0.5.1" 2026-11-17 LTS (Eclipse Adoptium, /opt/java/openjdk)
```

证据文件：`req1-tool-errors-2026-12-17/verify-app-precommit.log`、`verify-fe-precommit.log`、`verify-fe-tools.log`。

## 4. 单测

```text
cd api && uv run pytest -q
342 passed in 25.33s
```

## 证据文件

| 文件 | 内容 |
|---|---|
| `req1-tool-errors-2026-12-17/egm-task42-evidence.txt` | 任务 42/plan_review 3/事件统计/Write 事件与错误计数查询结果 |
| `req1-tool-errors-2026-12-17/egm-review-42-report.md` | 重跑生成的 consolidated_review_report.md 原文 |
| `req1-tool-errors-2026-12-17/mr-review-5-replay-evidence.txt` | MR 116 原失败记录与重放任务 43 后的 approve 结果 |
| `req1-tool-errors-2026-12-17/verify-app-precommit.log` | 后端 worktree 真实 git commit + pre-commit 钩子输出 |
| `req1-tool-errors-2026-12-17/verify-fe-precommit.log` | 前端 worktree 真实 git commit + pre-commit 钩子输出 |
| `req1-tool-errors-2026-12-17/verify-fe-tools.log` | 前端 `npx vue-tsc` / `npx eslint` / `pnpm` 实测输出 |

## 复现命令

```bash
# 容器与工具
docker inspect vega-runner-1 --format '{{.Image}} {{.Created}}'
docker exec vega-runner-1 sh -c 'command -v xmllint; command -v mvn; command -v pnpm'

# EGM 评审重跑
docker exec vega-db-1 psql -U vega -d vega -Atc \
  "select id,type,status,coalesce(error,''),finished_at from runner_task where id=42;"
docker exec vega-db-1 psql -U vega -d vega -Atc \
  "select id,status,runner_task_id,length(report_md) from plan_review where id=3;"
docker exec vega-db-1 psql -U vega -d vega -Atc \
  "select count(*) from plan_event where runner_task_id=42 and payload::text ~* 'is_error.*true|permission_denied|requires approval|was blocked|max_turns';"

# MR 评审重放
docker exec vega-db-1 psql -U vega -d vega -Atc \
  "select id,status,error,finished_at from runner_task where id=43;"
docker exec vega-db-1 psql -U vega -d vega -Atc \
  "select id,system_id,mr_iid,left(head_sha,12),verdict,error,commented from mr_review where id=5;"
```
