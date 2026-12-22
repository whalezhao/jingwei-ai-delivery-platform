#!/usr/bin/env bash
# vega 远程部署：从本机通过 SSH 把仓库同步到任意 Docker 主机并重建服务。
#
# 用法（默认 dry-run，只打印命令）：
#   bash deploy/remote.sh                  # 预演部署
#   bash deploy/remote.sh --yes            # 真正部署
#   bash deploy/remote.sh --check          # 只读健康检查（不动服务，不需要 --yes）
#   bash deploy/remote.sh --rollback       # 预演回滚到上一个版本
#   bash deploy/remote.sh --rollback --yes # 真正回滚
#   bash deploy/remote.sh --yes --services web  # 只构建/重启指定服务（api,web,runner 逗号分隔；默认全部）
#
# 在 macOS/Linux 本机运行时通过 ssh + rsync 同步源码；直接在目标机上运行时跳过同步。
#
# 连接信息不进仓库，按以下顺序读取（先本地文件，后同名环境变量）：
#   ~/.config/vega/remote.env（KEY=VALUE，模板见 deploy/remote.env.example；路径可用 DEPLOY_CONF 覆盖）
#     DEPLOY_SSH=user@your-host
#     DEPLOY_DIR=/path/to/app
#     DEPLOY_URL=http://your-host
#   环境变量 DEPLOY_SSH / DEPLOY_DIR / DEPLOY_URL
# 缺少必填项时打印配置方法并以 2 退出。
#
# 关键约束（来自 compose 与部署手册）：
# - 使用外部数据库时不要启动 compose 里的 db 服务：启动必须 --no-deps 且不带 db，
#   否则会与外部数据库争端口，整批容器会停在 Created。
# - runner 在 compose profile 里，命令必须带 --profile runner。
# - 目标机上的项目目录不要求是 git 仓库：源码由本脚本 rsync 过去，镜像在目标机上 build。
# - 不 sudo、不写密码、只操作本项目的 api/runner/web 三个服务。
# - 构建时把本机 HEAD（短 sha，可用 DEPLOY_GIT_SHA 覆盖）作为 GIT_SHA 注入 api/web/runner
#   镜像（环境变量 VEGA_BUILD_SHA）；up 后逐个容器校验，不一致立即失败退出，不留半新半旧部署。
# - 真部署/回滚（--yes）有两级互斥锁：本机 mkdir 锁目录 + 目标机 flock .deploy.lock，
#   拿不到锁立即报错退出，避免两次部署交叉执行。

set -Eeuo pipefail

DC="docker compose --profile runner"
CONF_FILE="${DEPLOY_CONF:-$HOME/.config/vega/remote.env}"

# 只解析 KEY=VALUE，不认识的行忽略；同 key 后出现的覆盖先出现的。
conf_value() {
  [[ -f $CONF_FILE ]] || return 0
  local key val found=''
  while IFS='=' read -r key val || [[ -n $key ]]; do
    key=${key#"${key%%[![:space:]]*}"}
    key=${key%"${key##*[![:space:]]}"}
    [[ -z $key || $key == \#* || $key != "$1" ]] && continue
    val=${val%$'\r'}
    val=${val#"${val%%[![:space:]]*}"}
    val=${val%"${val##*[![:space:]]}"}
    val=${val#\"}; val=${val%\"}
    val=${val#\'}; val=${val%\'}
    found=$val
  done <"$CONF_FILE"
  printf '%s' "$found"
}

ACTION=deploy
ASSUME_YES=0
SERVICES_ARG=""
SERVICES_SET=0

usage() {
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "${BASH_SOURCE[0]}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check)    ACTION=check ;;
    --rollback) ACTION=rollback ;;
    --yes|-y)   ASSUME_YES=1 ;;
    --services)
      [[ $# -ge 2 ]] || { echo "参数 --services 需要一个值（如 api,web）" >&2; exit 2; }
      SERVICES_ARG=$2; SERVICES_SET=1; shift ;;
    --services=*) SERVICES_ARG=${1#*=}; SERVICES_SET=1 ;;
    -h|--help)  usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

# --services：逗号分隔的服务子集；默认全部。校验后按 api web runner 固定顺序去重。
SELECTED=()
if [[ $SERVICES_SET -eq 1 ]]; then
  for svc in $(printf '%s' "$SERVICES_ARG" | tr ',' ' '); do
    case $svc in
      api|web|runner) ;;
      *) echo "未知服务: ${svc}（可选 api,web,runner）" >&2; exit 2 ;;
    esac
  done
  for svc in api web runner; do
    for req in $(printf '%s' "$SERVICES_ARG" | tr ',' ' '); do
      if [[ $req == "$svc" ]]; then SELECTED+=("$svc"); break; fi
    done
  done
  if (( ${#SELECTED[@]} == 0 )); then
    echo "--services 至少包含一个服务（api,web,runner）" >&2
    exit 2
  fi
else
  SELECTED=(api web runner)
fi

# --check 只读，直接执行；部署/回滚默认 dry-run，--yes 才动手。
DRY_RUN=1
if [[ $ACTION == check || $ASSUME_YES -eq 1 ]]; then DRY_RUN=0; fi

# 本机是 macOS 时走 ssh；在目标机（Linux）上直接本地跑。可用 DEPLOY_MODE 覆盖。
if [[ -n "${DEPLOY_MODE:-}" ]]; then
  MODE=$DEPLOY_MODE
elif [[ "$(uname -s)" == Darwin ]]; then
  MODE=ssh
else
  MODE=local
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# 连接信息：本地配置文件优先，其次同名环境变量。
SSH_TARGET="$(conf_value DEPLOY_SSH)"
REMOTE_DIR="$(conf_value DEPLOY_DIR)"
WEB_URL="$(conf_value DEPLOY_URL)"
SSH_TARGET="${SSH_TARGET:-${DEPLOY_SSH:-}}"
REMOTE_DIR="${REMOTE_DIR:-${DEPLOY_DIR:-}}"
WEB_URL="${WEB_URL:-${DEPLOY_URL:-}}"

# 在目标机本机运行时不需要 ssh，目录默认取仓库根。
if [[ $MODE == local ]]; then
  REMOTE_DIR="${REMOTE_DIR:-$ROOT}"
fi

# 本次部署的提交号：优先 DEPLOY_GIT_SHA（目标机本机跑、目录不是 git 仓库时），
# 否则取本机仓库 HEAD。两者都没有时为空，校验步骤会明确提示并跳过（保持旧行为）。
GIT_SHA="$(conf_value DEPLOY_GIT_SHA)"
GIT_SHA="${GIT_SHA:-${DEPLOY_GIT_SHA:-}}"
if [[ -z $GIT_SHA ]]; then
  GIT_SHA="$(git -C "$ROOT" rev-parse --short=12 HEAD 2>/dev/null || true)"
fi

missing=()
if [[ $MODE == ssh && -z $SSH_TARGET ]]; then missing+=(DEPLOY_SSH); fi
if [[ -z $REMOTE_DIR ]]; then missing+=(DEPLOY_DIR); fi
if [[ -z $WEB_URL ]]; then missing+=(DEPLOY_URL); fi
if (( ${#missing[@]} )); then
  cat >&2 <<EOF
缺少配置：${missing[*]}
请写入 ${CONF_FILE}（KEY=VALUE，模板见 deploy/remote.env.example）：
  DEPLOY_SSH=user@your-host
  DEPLOY_DIR=/path/to/app
  DEPLOY_URL=http://your-host
或设置同名环境变量后重试。
EOF
  exit 2
fi

step() { printf '\n== %s ==\n' "$*"; }
note() { printf '   %s\n' "$*"; }

# 执行并打印；dry-run 只打印。
run() {
  if [[ $DRY_RUN -eq 1 ]]; then
    printf '  [dry-run] %s\n' "$*"
    return 0
  fi
  printf '  + %s\n' "$*"
  "$@"
}

# 在目标机的项目目录里执行命令；本机就是目标机时直接本地执行。
on_server() {
  local cmd="cd $REMOTE_DIR && $1"
  if [[ $MODE == ssh ]]; then
    run ssh -o BatchMode=yes -o ConnectTimeout=10 "$SSH_TARGET" "$cmd"
  else
    run bash -c "$cmd"
  fi
}

# 只读采集（不打印、不 dry-run 分支），用于健康轮询。
capture_server() {
  local cmd="cd $REMOTE_DIR && $1"
  if [[ $MODE == ssh ]]; then
    ssh -o BatchMode=yes -o ConnectTimeout=10 "$SSH_TARGET" "$cmd"
  else
    bash -c "$cmd"
  fi
}

# 读取某服务当前运行容器里的 VEGA_BUILD_SHA（--services 部分重建时校验未重建服务保持不变）。
service_build_sha() {
  local svc=$1
  capture_server "id=\$($DC ps -q $svc 2>/dev/null | head -n1); if [ -n \"\$id\" ]; then docker exec \$id sh -c 'printf %s \"\${VEGA_BUILD_SHA:-}\"'; fi" 2>/dev/null || true
}

is_selected() {
  local svc=$1 s
  for s in "${SELECTED[@]}"; do
    [[ $s == "$svc" ]] && return 0
  done
  return 1
}

# ---- 部署互斥锁 ----
# 目标机用 flock 把整个部署串行化（曾发生两次部署交叉执行：rollback tag 相邻几分钟）。
# 锁由一个后台进程持有：拿到锁先打印 LOCKED，然后轮询 .deploy.lock.release 文件，
# 该文件出现（脚本退出时 touch）或超过 1 小时就退出，flock 随进程退出自动释放。
# 用释放文件而不是杀进程组，是因为 macOS/GNU 的 kill/flock/setsid 语义不一致；
# 本机（macOS 自带 BSD 工具，没有 flock）另用 mkdir 原子目录加锁，目录里的 pid 识别陈旧锁。
SERVER_LOCK_PID=''
SERVER_LOCK_HELD=0
SERVER_LOCK_OUT=''
LOCAL_LOCK_DIR=''

cleanup_locks() {
  if [[ $SERVER_LOCK_HELD -eq 1 ]]; then
    capture_server "touch .deploy.lock.release" 2>/dev/null || true
    kill "$SERVER_LOCK_PID" 2>/dev/null || true
    wait "$SERVER_LOCK_PID" 2>/dev/null || true
    SERVER_LOCK_HELD=0
  fi
  [[ -z $SERVER_LOCK_OUT ]] || rm -f "$SERVER_LOCK_OUT"
  if [[ -n $LOCAL_LOCK_DIR && -d $LOCAL_LOCK_DIR \
        && "$(cat "$LOCAL_LOCK_DIR/pid" 2>/dev/null)" == "$$" ]]; then
    rm -rf "$LOCAL_LOCK_DIR"
  fi
}

acquire_local_lock() {
  local key dir opid
  key=$(printf '%s' "$SSH_TARGET:$REMOTE_DIR" | cksum | awk '{print $1}')
  dir="${TMPDIR:-/tmp}/vega-deploy-$(id -u)-$key.lock"
  if ! mkdir "$dir" 2>/dev/null; then
    opid=$(cat "$dir/pid" 2>/dev/null || true)
    if [[ -n $opid ]] && kill -0 "$opid" 2>/dev/null; then
      note "本机已有部署在进行（pid ${opid}，锁 ${dir}），拒绝并发部署"
      exit 1
    fi
    note "清理陈旧本机锁 ${dir}（原 pid ${opid:-未知} 已退出）"
    rm -rf "$dir"
    mkdir "$dir" 2>/dev/null || { note "无法创建本机锁 $dir"; exit 1; }
  fi
  echo "$$" >"$dir/pid"
  LOCAL_LOCK_DIR=$dir
  note "本机锁已获取：$dir"
}

acquire_server_lock() {
  local holder i
  SERVER_LOCK_OUT=$(mktemp "${TMPDIR:-/tmp}/vega-deploy-flock.XXXXXX")
  # flock 命令形式：拿到锁才执行子命令。清残留释放文件必须在拿到锁之后（子命令第一句），
  # 否则会和「上一次部署正在退出」抢：它 touch 的释放文件被我们删掉，它的 holder 要等满
  # 1 小时；反过来我们拿到锁时又会看到它的释放文件而立即退出。
  holder="cd $REMOTE_DIR && flock -w 10 .deploy.lock sh -c 'rm -f .deploy.lock.release; echo LOCKED; n=0; while [ ! -e .deploy.lock.release ] && [ \$n -lt 7200 ]; do sleep 1; n=\$((n+1)); done'"
  if [[ $MODE == ssh ]]; then
    ssh -o BatchMode=yes -o ConnectTimeout=10 "$SSH_TARGET" "$holder" >"$SERVER_LOCK_OUT" 2>&1 &
  else
    bash -c "$holder" >"$SERVER_LOCK_OUT" 2>&1 &
  fi
  SERVER_LOCK_PID=$!
  # 最多等约 15s：flock -w 10 到点会自己退出，这里只等首行 LOCKED 或进程退出。
  for i in $(seq 1 50); do
    if grep -q LOCKED "$SERVER_LOCK_OUT" 2>/dev/null; then
      SERVER_LOCK_HELD=1
      break
    fi
    kill -0 "$SERVER_LOCK_PID" 2>/dev/null || break
    sleep 0.3
  done
  if [[ $SERVER_LOCK_HELD -ne 1 ]]; then
    note "目标机部署锁获取失败：$(tr '\n' ' ' <"$SERVER_LOCK_OUT" 2>/dev/null)"
    note "通常是有另一次部署正在进行；确认无人部署后重试。锁文件：$REMOTE_DIR/.deploy.lock"
    note "若确认是上次异常退出留下的锁：touch $REMOTE_DIR/.deploy.lock.release 后重试。"
    exit 1
  fi
  note "目标机锁已获取：$REMOTE_DIR/.deploy.lock（后台进程 $SERVER_LOCK_PID 持有）"
}

# --check 只读；dry-run 只打印，都不加锁。
acquire_locks() {
  [[ $DRY_RUN -eq 1 ]] && return 0
  step "部署锁"
  acquire_local_lock
  acquire_server_lock
}

trap cleanup_locks EXIT

api_health_state() {
  capture_server "id=\$(docker compose ps -q api | head -n1); [[ -n \$id ]] && docker inspect -f '{{.State.Health.Status}}' \$id" 2>/dev/null || true
}

runner_state() {
  capture_server "id=\$(docker compose --profile runner ps -q runner | head -n1); [[ -n \$id ]] && docker inspect -f '{{.State.Status}}' \$id" 2>/dev/null || true
}

api_openapi_code() {
  capture_server "docker compose exec -T api python -c 'import urllib.request;print(urllib.request.urlopen(\"http://127.0.0.1:8000/openapi.json\", timeout=3).status)'" 2>/dev/null || true
}

web_code() {
  curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$WEB_URL/" 2>/dev/null || true
}

wait_api_healthy() {
  local i state=''
  for i in $(seq 1 90); do
    state=$(api_health_state)
    if [[ $state == healthy ]]; then
      note "api healthy"
      return 0
    fi
    sleep 2
  done
  note "api 未在 180s 内 healthy（最后状态: ${state:-unknown}）"
  return 1
}

health_report() {
  step "健康检查"
  if [[ $DRY_RUN -eq 1 ]]; then
    note "[dry-run] 部署后检查：$WEB_URL/ == 200；api 容器 health（仓库端点 /openapi.json）；runner 容器 running"
    return 0
  fi
  local web api openapi runner rc=0
  web=$(web_code)
  api=$(api_health_state)
  openapi=$(api_openapi_code)
  runner=$(runner_state)
  printf '   %-8s %-10s %s\n' web  "HTTP $web"      "$WEB_URL/"
  printf '   %-8s %-10s %s\n' api  "${api:-unknown}" "compose healthcheck（/openapi.json）"
  printf '   %-8s %-10s %s\n' "api/GET" "${openapi:-fail}" "/openapi.json"
  printf '   %-8s %-10s %s\n' runner "${runner:-absent}" "容器状态"
  [[ $web == 200 ]]       || { note "web 非 200"; rc=1; }
  [[ $api == healthy ]]   || { note "api 非 healthy"; rc=1; }
  [[ $openapi == 200 ]]   || { note "api /openapi.json 非 200"; rc=1; }
  [[ $runner == running ]] || { note "runner 非 running"; rc=1; }
  return $rc
}

preflight() {
  step "预检"
  if [[ $MODE == ssh ]]; then
    command -v rsync >/dev/null || { note "本机缺少 rsync"; exit 1; }
    ssh -o BatchMode=yes -o ConnectTimeout=5 "$SSH_TARGET" true \
      || { note "无法免密 ssh $SSH_TARGET"; exit 1; }
    note "ssh $SSH_TARGET 连通"
  fi
  capture_server "test -f .env" \
    || { note "$REMOTE_DIR/.env 不存在，先在目标机上按 deploy/README.md 建好"; exit 1; }
  capture_server "docker compose version" >/dev/null \
    || { note "目标机上 docker compose 不可用"; exit 1; }
  note "docker compose 可用，.env 存在"
}

deploy() {
  local ts svc sha partial=0 expect_str=""
  ts=$(date +%Y%m%d-%H%M%S)

  for svc in api web runner; do
    is_selected "$svc" || partial=1
  done

  step "部署信息"
  note "git sha: ${GIT_SHA:-<未知>}"
  note "构建服务: ${SELECTED[*]}"
  if (( partial )); then
    # 未重建服务按当前容器里的 VEGA_BUILD_SHA 校验，先确认有值再动手（失败前不改任何状态）。
    if [[ -n $GIT_SHA ]]; then
      for svc in api web runner; do
        if is_selected "$svc"; then
          sha=$GIT_SHA
        else
          sha=$(service_build_sha "$svc")
          if [[ -z $sha ]]; then
            if [[ $DRY_RUN -eq 1 ]]; then
              sha="<当前值>"
            else
              note "未构建 ${svc}，但它的容器缺失或没有 VEGA_BUILD_SHA；请去掉 --services 做全量构建"
              exit 1
            fi
          fi
        fi
        expect_str+="${expect_str:+ }$svc=$sha"
      done
    fi
    note "其余服务保持当前运行版本（--services 只构建/重启上面列出的服务）"
  fi
  note "开始时间: $(date '+%F %T')"

  step "1/7 给当前镜像打回滚 tag（rollback-${ts}）"
  on_server "for svc in api web runner; do if docker image inspect vega-\$svc:latest >/dev/null 2>&1; then docker tag vega-\$svc:latest vega-\$svc:rollback-$ts; fi; done"

  step "2/7 同步源码到目标机"
  if [[ $MODE == ssh ]]; then
    # .env、data/ 与 .deploy.lock* 是目标机本机资产，排除且受 --delete 保护；--delete 只清理
    # 源码目录里本机已删除的文件，避免旧文件混进镜像。锁文件必须排除，否则 --delete
    # 会在部署途中删掉正被 flock 的 inode，互斥就失效了。
    run rsync -az --delete \
      --exclude .git --exclude .env --exclude '.env.bak.*' \
      --exclude '.deploy.lock*' --exclude data/ --exclude node_modules/ --exclude __pycache__/ \
      --exclude .venv/ --exclude .pytest_cache/ --exclude .ruff_cache/ \
      --exclude .serena/ --exclude .claude/ --exclude .code-review-graph/ \
      --exclude .mimocode/ --exclude .DS_Store --exclude vega.db \
      --exclude 'qa/runner/.runs/' \
      -e "ssh -o BatchMode=yes" "$ROOT/" "$SSH_TARGET:$REMOTE_DIR/"
  else
    note "在目标机本机运行，跳过同步（构建 $ROOT 的当前源码）"
  fi

  step "3/7 构建镜像（${SELECTED[*]}，不含 qa/db；GIT_SHA 经 compose build args 注入镜像）"
  on_server "GIT_SHA='$GIT_SHA' $DC build ${SELECTED[*]}"

  step "4/7 启动（--no-deps：不启动 db 等依赖，避免与外部数据库冲突）"
  on_server "$DC up -d --no-deps ${SELECTED[*]}"

  step "5/7 校验容器内代码与本次提交一致"
  if [[ -z $GIT_SHA ]]; then
    note "未取得本地 git sha（非 git 目录且未设 DEPLOY_GIT_SHA），跳过一致性校验"
  else
    if (( partial )); then
      note "期望 VEGA_BUILD_SHA（按服务）：$expect_str"
      on_server "bash deploy/verify-build-sha.sh '$GIT_SHA' --expect '$expect_str'" \
        || { note "容器内代码与本次提交不一致（见上方 expected/actual）；修复后重试，或 --rollback --yes 回滚"; exit 1; }
    else
      note "期望 VEGA_BUILD_SHA=$GIT_SHA"
      on_server "bash deploy/verify-build-sha.sh '$GIT_SHA'" \
        || { note "容器内代码与本次提交不一致（见上方 expected/actual）；修复后重试，或 --rollback --yes 回滚"; exit 1; }
    fi
  fi

  step "6/7 等待 api healthy"
  if [[ $DRY_RUN -eq 1 ]]; then
    note "[dry-run] 部署后轮询 api health，最多 180s"
  else
    wait_api_healthy || { note "可用 --rollback --yes 回到上一个版本"; exit 1; }
  fi

  step "7/7 结果"
  health_report || { note "可用 --rollback --yes 回到上一个版本"; exit 1; }
  note "若本次含 deploy/migrations 新脚本，需按 deploy/migrations/README.md 手工执行（脚本不自动跑 DDL）。"
  note "结束时间: $(date '+%F %T')"
}

check() {
  local web api openapi runner rc=0
  step "容器状态"
  on_server "$DC ps"
  step "镜像"
  on_server "docker images --format '{{.Repository}}:{{.Tag}}  {{.CreatedSince}}  {{.ID}}' | grep -E '^vega-(api|web|runner):' || true"

  web=$(web_code)
  api=$(api_health_state)
  openapi=$(api_openapi_code)
  runner=$(runner_state)
  step "健康检查"
  printf '   %-8s %-10s %s\n' web  "HTTP $web"      "$WEB_URL/"
  printf '   %-8s %-10s %s\n' api  "${api:-unknown}" "compose healthcheck（/openapi.json）"
  printf '   %-8s %-10s %s\n' "api/GET" "${openapi:-fail}" "/openapi.json"
  printf '   %-8s %-10s %s\n' runner "${runner:-absent}" "容器状态"
  [[ $web == 200 ]]       || { note "web 非 200"; rc=1; }
  [[ $api == healthy ]]   || { note "api 非 healthy"; rc=1; }
  [[ $openapi == 200 ]]   || { note "api /openapi.json 非 200"; rc=1; }
  [[ $runner == running ]] || { note "runner 非 running"; rc=1; }
  return $rc
}

manual_rollback() {
  local missing=$1 step1
  if [[ $MODE == ssh ]]; then
    step1="ssh $SSH_TARGET"
  else
    step1="在目标机本机执行（无需 ssh）"
  fi
  cat >&2 <<EOF

无法用镜像 tag 自动回滚（缺少 rollback tag: ${missing}）。
人工回滚步骤：
  1) $step1
  2) cd $REMOTE_DIR
  3) docker images | grep -E 'vega-(api|web|runner)'   # 找上一个可用镜像 ID
  4) docker tag <旧镜像ID或tag> vega-api:latest        # web、runner 同理
  5) $DC up -d --no-deps --force-recreate api runner web
或者回到旧源码重新部署：本机 git checkout <旧 commit> && bash deploy/remote.sh --yes
EOF
  exit 1
}

rollback() {
  local api_tag web_tag runner_tag missing=""
  api_tag=$(capture_server "docker images --format '{{.Tag}}' vega-api | grep '^rollback-' | sort | tail -n1" || true)
  web_tag=$(capture_server "docker images --format '{{.Tag}}' vega-web | grep '^rollback-' | sort | tail -n1" || true)
  runner_tag=$(capture_server "docker images --format '{{.Tag}}' vega-runner | grep '^rollback-' | sort | tail -n1" || true)
  note "解析到的 rollback tag：api=${api_tag:-<无>} web=${web_tag:-<无>} runner=${runner_tag:-<无>}"
  [[ -n $api_tag ]]    || missing+="vega-api "
  [[ -n $web_tag ]]    || missing+="vega-web "
  [[ -n $runner_tag ]] || missing+="vega-runner "
  [[ -z $missing ]] || manual_rollback "$missing"

  step "回滚到 api:$api_tag web:$web_tag runner:$runner_tag"
  note "把这三个 rollback tag 重新打成 :latest，再 --no-deps 重建 api/runner/web（不启动 db）"
  on_server "docker tag vega-api:$api_tag vega-api:latest && docker tag vega-web:$web_tag vega-web:latest && docker tag vega-runner:$runner_tag vega-runner:latest"
  on_server "$DC up -d --no-deps --force-recreate api runner web"

  step "等待 api healthy"
  if [[ $DRY_RUN -eq 1 ]]; then
    note "[dry-run] 回滚后轮询 api health，最多 180s"
  else
    wait_api_healthy || { note "回滚后 api 未 healthy，检查 docker compose logs api"; exit 1; }
  fi

  step "结果"
  health_report || exit 1
  # 用掉的 rollback tag 删掉，下次 --rollback 继续回上一个版本。
  on_server "docker rmi vega-api:$api_tag vega-web:$web_tag vega-runner:$runner_tag"
  note "已回滚。当前 latest 是旧版本；重新 --yes 部署即可回到新版本。"
}

trap 'echo "[失败] 第 $LINENO 行命令退出；已做的改动不会自动撤销。修复后可 --rollback --yes 或重新 --yes 部署。" >&2' ERR

if [[ $DRY_RUN -eq 1 && $ACTION != check ]]; then
  note "dry-run：只打印命令，不执行。确认后加 --yes。"
fi

case "$ACTION" in
  deploy)   preflight; acquire_locks; deploy ;;
  check)    check ;;
  rollback) preflight; acquire_locks; rollback ;;
esac