#!/usr/bin/env bash
# 部署后一致性校验（在目标机执行）：api/runner/web（以及可选的 preview-gateway）容器里注入的
# 构建提交（环境变量 VEGA_BUILD_SHA，构建时由 GIT_SHA 写入镜像）必须等于本次部署的提交。
# 防止「api 换了新代码、runner 还是旧镜像」这类交叉/漏构建。
#
#   bash deploy/verify-build-sha.sh <期望的短 sha>
#   bash deploy/verify-build-sha.sh <期望的短 sha> --include-preview-gateway
#   bash deploy/verify-build-sha.sh <期望的短 sha> --expect 'api=<sha> web=<sha> runner=<sha> preview-gateway=<sha>'
#     --expect 用于只重建部分服务（remote.sh --services）：重建的服务填新 sha，
#     未重建的服务填它当前运行镜像的 sha；没列出的服务仍按第一个参数的期望校验。
#     preview-gateway 是可选校验：传 --include-preview-gateway 或 --expect 里含 preview-gateway=<sha>
#     时才校验它；默认仍只校验 api/runner/web（不破坏旧部署三服务校验）。
#
# 任一容器缺失、docker exec 失败或 sha 不一致：打印 expected/actual 与镜像信息，
# 以 1 退出（fail-closed）。由 deploy/remote.sh 在 up -d 之后调用。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

EXPECTED=${1:-}
if [[ -z $EXPECTED ]]; then
  echo "用法: bash deploy/verify-build-sha.sh <期望的 git sha> [--include-preview-gateway] [--expect 'api=... web=... runner=... preview-gateway=...']" >&2
  exit 2
fi
shift

EXPECT_MAP=""
INCLUDE_PREVIEW_GATEWAY=0
while [[ $# -gt 0 ]]; do
  case $1 in
    --expect)
      if [[ $# -lt 2 || -z $2 ]]; then
        echo "--expect 需要 'api=<sha> web=<sha> runner=<sha>' 形式的参数" >&2
        exit 2
      fi
      EXPECT_MAP=$2
      shift 2
      ;;
    --include-preview-gateway)
      INCLUDE_PREVIEW_GATEWAY=1
      shift
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 2
      ;;
  esac
done
# 兼容：--expect 里显式带了 preview-gateway= 时也自动校验它
if [[ " $EXPECT_MAP " == *" preview-gateway="* ]]; then
  INCLUDE_PREVIEW_GATEWAY=1
fi

# 取某个服务的期望 sha：--expect 里显式给出的优先，否则用全局 EXPECTED。
expect_for() {
  local svc=$1 kv
  for kv in $EXPECT_MAP; do
    if [[ $kv == "$svc="* ]]; then
      printf '%s' "${kv#*=}"
      return 0
    fi
  done
  printf '%s' "$EXPECTED"
}

DC="docker compose --profile runner"
fail=0

check_service() {
  local svc=$1 want id actual rc image created
  want=$(expect_for "$svc")
  id=$($DC ps -q "$svc" 2>/dev/null | head -n1)
  if [[ -z $id ]]; then
    printf '   %-6s %-9s %s\n' "$svc" MISSING "容器不存在"
    fail=1
    return
  fi
  actual=$(docker exec "$id" sh -c 'printf %s "${VEGA_BUILD_SHA:-}"' 2>/dev/null)
  rc=$?
  image=$(docker inspect -f '{{.Image}}' "$id" 2>/dev/null | cut -c1-19)
  created=$(docker inspect -f '{{.Created}}' "$id" 2>/dev/null)
  if [[ $rc -ne 0 ]]; then
    printf '   %-6s %-9s expected=%s 原因=docker exec 失败\n' "$svc" EXECFAIL "$want"
    fail=1
  elif [[ $actual != "$want" ]]; then
    printf '   %-6s %-9s expected=%s actual=%s\n' "$svc" MISMATCH "$want" "${actual:-<empty>}"
    fail=1
  else
    printf '   %-6s %-9s %s\n' "$svc" OK "$actual"
  fi
  printf '          image=%s created=%s\n' "${image:-unknown}" "${created:-unknown}"
}

for svc in api runner web; do
  check_service "$svc"
done
if (( INCLUDE_PREVIEW_GATEWAY )); then
  check_service preview-gateway
fi

if (( fail )); then
  echo "   校验失败：容器内代码与本次部署期望不一致，部署不算完成。" >&2
  echo "   常见原因：某个镜像没重建（例如 runner 未 build）、或手工 build 时没传 GIT_SHA；" >&2
  echo "   或 --services 跳过的服务容器已丢失/被替换，请改用全量构建。" >&2
  echo "   修复：GIT_SHA=$EXPECTED docker compose --profile runner build <服务> 后 up -d --no-deps 重建该服务。" >&2
  exit 1
fi

all_same=1
for svc in api runner web; do
  [[ $(expect_for "$svc") == "$EXPECTED" ]] || all_same=0
done
if (( all_same )); then
  echo "   一致性校验通过：api/runner/web 均为 $EXPECTED"
else
  detail=""
  for svc in api runner web; do
    detail+="${detail:+ }$svc=$(expect_for "$svc")"
  done
  echo "   一致性校验通过（按服务）：$detail"
fi
if (( INCLUDE_PREVIEW_GATEWAY )); then
  echo "   preview-gateway 一致性校验通过：$(expect_for preview-gateway)"
fi
