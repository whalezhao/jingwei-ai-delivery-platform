#!/usr/bin/env bash
# 部署后一致性校验（在目标机执行）：api/runner/web 容器里注入的构建提交
# （环境变量 VEGA_BUILD_SHA，构建时由 GIT_SHA 写入镜像）必须等于本次部署的提交。
# 防止「api 换了新代码、runner 还是旧镜像」这类交叉/漏构建。
#
#   bash deploy/verify-build-sha.sh <期望的短 sha>
#
# 任一容器缺失、docker exec 失败或 sha 不一致：打印 expected/actual 与镜像信息，
# 以 1 退出（fail-closed）。由 deploy/remote.sh 在 up -d 之后调用。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

EXPECTED=${1:-}
if [[ -z $EXPECTED ]]; then
  echo "用法: bash deploy/verify-build-sha.sh <期望的 git sha>" >&2
  exit 2
fi

DC="docker compose --profile runner"
fail=0

for svc in api runner web; do
  id=$($DC ps -q "$svc" 2>/dev/null | head -n1)
  if [[ -z $id ]]; then
    printf '   %-6s %-9s %s\n' "$svc" MISSING "容器不存在"
    fail=1
    continue
  fi
  actual=$(docker exec "$id" sh -c 'printf %s "${VEGA_BUILD_SHA:-}"' 2>/dev/null)
  rc=$?
  image=$(docker inspect -f '{{.Image}}' "$id" 2>/dev/null | cut -c1-19)
  created=$(docker inspect -f '{{.Created}}' "$id" 2>/dev/null)
  if [[ $rc -ne 0 ]]; then
    printf '   %-6s %-9s expected=%s 原因=docker exec 失败\n' "$svc" EXECFAIL "$EXPECTED"
    fail=1
  elif [[ $actual != "$EXPECTED" ]]; then
    printf '   %-6s %-9s expected=%s actual=%s\n' "$svc" MISMATCH "$EXPECTED" "${actual:-<empty>}"
    fail=1
  else
    printf '   %-6s %-9s %s\n' "$svc" OK "$actual"
  fi
  printf '          image=%s created=%s\n' "${image:-unknown}" "${created:-unknown}"
done

if (( fail )); then
  echo "   校验失败：容器内代码与本次提交（${EXPECTED}）不一致，部署不算完成。" >&2
  echo "   常见原因：某个镜像没重建（例如 runner 未 build）、或手工 build 时没传 GIT_SHA。" >&2
  echo "   修复：GIT_SHA=$EXPECTED docker compose --profile runner build <服务> 后 up -d --no-deps 重建该服务。" >&2
  exit 1
fi
echo "   一致性校验通过：api/runner/web 均为 $EXPECTED"
