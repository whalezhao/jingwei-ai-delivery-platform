#!/usr/bin/env bash
# 经纬（vega）部署到 246。
#
# 用法（默认 dry-run，只打印命令）：
#   bash deploy/246.sh                  # 预演部署
#   bash deploy/246.sh --yes            # 真正部署
#   bash deploy/246.sh --check          # 只读健康检查（不动服务，不需要 --yes）
#   bash deploy/246.sh --rollback       # 预演回滚到上一个版本
#   bash deploy/246.sh --rollback --yes # 真正回滚
#
# 在 Mac 上运行时通过 ssh 到 246 并 rsync 同步源码；在 246 本机运行时跳过同步。
#
# 关键约束（来自 246 上的 compose 与部署手册）：
# - vega 用外部 PG（192.168.254.246:5432，aster-qa 的实例），compose 里的 db 服务
#   只是本地/单机选项。启动必须 --no-deps 且绝不带 db，否则 5432 端口冲突，
#   整批容器会停在 Created。
# - runner 在 compose profile 里，命令必须带 --profile runner。
# - 246 上的项目目录不是 git 仓库，源码由本脚本从本机 rsync 过去，镜像在 246 上 build。
# - 不 sudo、不写密码、只操作本项目的 api/runner/web 三个服务。

set -Eeuo pipefail

SSH_TARGET="${VEGA_246_SSH:-ai@192.168.254.246}"
REMOTE_DIR="${VEGA_246_DIR:-/home/ai/apps/vega}"
WEB_URL="${VEGA_246_WEB_URL:-http://192.168.254.246:8180}"
DC="docker compose --profile runner"

ACTION=deploy
ASSUME_YES=0

usage() {
  sed -n '2,14p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check)    ACTION=check ;;
    --rollback) ACTION=rollback ;;
    --yes|-y)   ASSUME_YES=1 ;;
    -h|--help)  usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

# --check 只读，直接执行；部署/回滚默认 dry-run，--yes 才动手。
DRY_RUN=1
if [[ $ACTION == check || $ASSUME_YES -eq 1 ]]; then DRY_RUN=0; fi

# Mac 走 ssh；246（Linux）本机直跑。可用 VEGA_246_MODE 覆盖。
if [[ -n "${VEGA_246_MODE:-}" ]]; then
  MODE=$VEGA_246_MODE
elif [[ "$(uname -s)" == Darwin ]]; then
  MODE=ssh
else
  MODE=local
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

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

# 在 246 的项目目录里执行命令；在 246 本机跑时直接本地执行。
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
    || { note "$REMOTE_DIR/.env 不存在，先在 246 上按 deploy/README.md 建好"; exit 1; }
  capture_server "docker compose version" >/dev/null \
    || { note "246 上 docker compose 不可用"; exit 1; }
  note "246 docker compose 可用，.env 存在"
}

deploy() {
  local ts
  ts=$(date +%Y%m%d-%H%M%S)

  step "1/6 给当前镜像打回滚 tag（rollback-$ts）"
  on_server "for svc in api web runner; do if docker image inspect vega-\$svc:latest >/dev/null 2>&1; then docker tag vega-\$svc:latest vega-\$svc:rollback-$ts; fi; done"

  step "2/6 同步源码到 246"
  if [[ $MODE == ssh ]]; then
    # .env、data/ 是 246 本机资产，排除且受 --delete 保护；--delete 只清理
    # 源码目录里本机已删除的文件，避免旧文件混进镜像。
    run rsync -az --delete \
      --exclude .git --exclude .env --exclude '.env.bak.*' \
      --exclude data/ --exclude node_modules/ --exclude __pycache__/ \
      --exclude .venv/ --exclude .pytest_cache/ --exclude .ruff_cache/ \
      --exclude .serena/ --exclude .claude/ --exclude .code-review-graph/ \
      --exclude .mimocode/ --exclude .DS_Store --exclude vega.db \
      --exclude 'qa/runner/.runs/' \
      -e "ssh -o BatchMode=yes" "$ROOT/" "$SSH_TARGET:$REMOTE_DIR/"
  else
    note "在 246 本机运行，跳过同步（构建 $ROOT 的当前源码）"
  fi

  step "3/6 构建镜像（api web runner，不含 qa/db）"
  on_server "$DC build api web runner"

  step "4/6 启动（--no-deps：绝不带 db，避免 5432 冲突）"
  on_server "$DC up -d --no-deps api runner web"

  step "5/6 等待 api healthy"
  if [[ $DRY_RUN -eq 1 ]]; then
    note "[dry-run] 部署后轮询 api health，最多 180s"
  else
    wait_api_healthy || { note "可用 --rollback --yes 回到上一个版本"; exit 1; }
  fi

  step "6/6 结果"
  health_report || { note "可用 --rollback --yes 回到上一个版本"; exit 1; }
  note "若本次含 deploy/migrations 新脚本，需按 deploy/migrations/README.md 手工执行（脚本不自动跑 DDL）。"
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
  local missing=$1
  cat >&2 <<EOF

无法用镜像 tag 自动回滚（缺少 rollback tag: $missing）。
人工回滚步骤：
  1) ssh $SSH_TARGET
  2) cd $REMOTE_DIR
  3) docker images | grep -E 'vega-(api|web|runner)'   # 找上一个可用镜像 ID
  4) docker tag <旧镜像ID或tag> vega-api:latest        # web、runner 同理
  5) $DC up -d --no-deps --force-recreate api runner web
或者回到旧源码重新部署：本机 git checkout <旧 commit> && bash deploy/246.sh --yes
EOF
  exit 1
}

rollback() {
  local api_tag web_tag runner_tag missing=""
  api_tag=$(capture_server "docker images --format '{{.Tag}}' vega-api | grep '^rollback-' | sort | tail -n1" || true)
  web_tag=$(capture_server "docker images --format '{{.Tag}}' vega-web | grep '^rollback-' | sort | tail -n1" || true)
  runner_tag=$(capture_server "docker images --format '{{.Tag}}' vega-runner | grep '^rollback-' | sort | tail -n1" || true)
  [[ -n $api_tag ]]    || missing+="vega-api "
  [[ -n $web_tag ]]    || missing+="vega-web "
  [[ -n $runner_tag ]] || missing+="vega-runner "
  [[ -z $missing ]] || manual_rollback "$missing"

  step "回滚到 api:$api_tag web:$web_tag runner:$runner_tag"
  on_server "docker tag vega-api:rollback-$api_tag vega-api:latest && docker tag vega-web:rollback-$web_tag vega-web:latest && docker tag vega-runner:rollback-$runner_tag vega-runner:latest"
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
  on_server "docker rmi vega-api:rollback-$api_tag vega-web:rollback-$web_tag vega-runner:rollback-$runner_tag"
  note "已回滚。当前 latest 是旧版本；重新 --yes 部署即可回到新版本。"
}

trap 'echo "[失败] 第 $LINENO 行命令退出；已做的改动不会自动撤销。修复后可 --rollback --yes 或重新 --yes 部署。" >&2' ERR

if [[ $DRY_RUN -eq 1 && $ACTION != check ]]; then
  note "dry-run：只打印命令，不执行。确认后加 --yes。"
fi

case "$ACTION" in
  deploy)   preflight; deploy ;;
  check)    check ;;
  rollback) preflight; rollback ;;
esac