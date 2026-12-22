#!/usr/bin/env bash
# deploy 沙箱测试：用假 docker/flock/curl 在临时目录模拟一台目标机，
# 验证 remote.sh 的 GIT_SHA 注入、部署后一致性校验与两级互斥锁。
# 不 ssh、不碰真实 Docker、不访问网络。运行：
#   bash deploy/tests/sandbox-test.sh
set -uo pipefail

TESTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$TESTS_DIR/../.." && pwd)"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/vega-deploy-test.XXXXXX")
trap 'rm -rf "$WORK"' EXIT

passed=0
failed=0
ok()  { passed=$((passed + 1)); printf 'ok   %s\n' "$1"; }
bad() { failed=$((failed + 1)); printf 'FAIL %s\n' "$1"; }
check_rc() { [[ $1 -eq $2 ]] && ok "$3（退出码 $1）" || bad "$3（退出码 $1，期望 $2）"; }
check_grep() {
  if grep -qF -- "$2" "$1"; then
    ok "$3"
  else
    bad "$3"
    sed 's/^/     | /' "$1" >&2
  fi
}
check_no_grep() { grep -qF -- "$2" "$1" && bad "$3" || ok "$3"; }

# 每个场景一台「目标机」：app/ 是部署目录（带 .env 与 deploy/ 脚本），
# state/ 是假 docker 的容器与镜像状态，bin/ 放假命令。
new_sandbox() {
  local sb="$WORK/$1"
  mkdir -p "$sb/app" "$sb/state/containers" "$sb/state/sha" "$sb/bin"
  cp -R "$REPO/deploy" "$sb/app/deploy"
  : >"$sb/app/.env"
  ln -sf "$TESTS_DIR/fakes/docker" "$sb/bin/docker"
  ln -sf "$TESTS_DIR/fakes/flock" "$sb/bin/flock"
  ln -sf "$TESTS_DIR/fakes/curl" "$sb/bin/curl"
  printf '%s\n' "$sb"
}

# 本机锁路径，和 remote.sh 里的算法保持一致（local 模式 SSH_TARGET 为空）。
local_lock_path() {
  local key
  key=$(printf '%s' ":$1" | cksum | awk '{print $1}')
  printf '%s/vega-deploy-%s-%s.lock' "${TMPDIR:-/tmp}" "$(id -u)" "$key"
}

# 跑一次 remote.sh（DEPLOY_MODE=local，像在目标机上直接运行），输出留档，回显退出码。
run_deploy() {
  local sb=$1
  shift
  env PATH="$sb/bin:$PATH" \
    DEPLOY_MODE=local DEPLOY_DIR="$sb/app" DEPLOY_URL="http://127.0.0.1:1" \
    DEPLOY_GIT_SHA=deadbeefcafe DEPLOY_CONF="$sb/no-such.env" \
    FAKE_STATE="$sb/state" \
    FAKE_SKIP_RUNNER="${FAKE_SKIP_RUNNER:-0}" FAKE_EXEC_FAIL="${FAKE_EXEC_FAIL:-}" \
    FAKE_SKIP_SVC="${FAKE_SKIP_SVC:-}" \
    bash "$REPO/deploy/remote.sh" "$@" >"$sb/log" 2>&1
  echo $?
}

echo "== 语法检查 =="
bash -n "$REPO/deploy/remote.sh" && ok "remote.sh 语法" || bad "remote.sh 语法"
bash -n "$REPO/deploy/verify-build-sha.sh" && ok "verify-build-sha.sh 语法" || bad "verify-build-sha.sh 语法"
bash -n "$TESTS_DIR/fakes/docker" && ok "fake docker 语法" || bad "fake docker 语法"
bash -n "$TESTS_DIR/fakes/flock" && ok "fake flock 语法" || bad "fake flock 语法"

echo "== 1. 三个容器 sha 一致：部署成功 =="
sb=$(new_sandbox ok)
rc=$(run_deploy "$sb" --yes)
check_rc "$rc" 0 "部署成功"
check_grep "$sb/log" "一致性校验通过：api/runner/web 均为 deadbeefcafe" "三容器校验通过"
check_grep "$sb/log" "git sha: deadbeefcafe" "日志打印 git sha"
check_grep "$sb/log" "本机锁已获取" "本机锁获取"
check_grep "$sb/log" "目标机锁已获取" "目标机锁获取"
check_grep "$sb/log" "结束时间" "日志打印结束时间"
[[ -f "$sb/app/.deploy.lock.release" ]] && ok "退出时写入释放标记" || bad "退出时写入释放标记"
[[ ! -d "$(local_lock_path "$sb/app")" ]] && ok "本机锁退出时释放" || bad "本机锁退出时释放"

echo "== 2. runner 未重建（旧镜像没有 VEGA_BUILD_SHA）：部署失败 =="
FAKE_SKIP_RUNNER=1
sb=$(new_sandbox stale-runner)
rc=$(run_deploy "$sb" --yes)
unset FAKE_SKIP_RUNNER
check_rc "$rc" 1 "部署失败退出"
check_grep "$sb/log" "runner MISMATCH" "指出 runner 不一致"
check_grep "$sb/log" "actual=<empty>" "打印 actual"
check_grep "$sb/log" "校验失败" "校验失败提示"
check_grep "$sb/log" "容器内代码与本次提交不一致" "remote.sh 给出修复提示"

echo "== 3. 容器内 docker exec 失败：部署失败 =="
FAKE_EXEC_FAIL=web
sb=$(new_sandbox exec-fail)
rc=$(run_deploy "$sb" --yes)
unset FAKE_EXEC_FAIL
check_rc "$rc" 1 "部署失败退出"
check_grep "$sb/log" "web    EXECFAIL" "指出 web exec 失败"

echo "== 4. 目标机锁被占用：立即失败、不构建 =="
sb=$(new_sandbox server-lock-busy)
mkdir -p "$sb/app/.deploy.lock.sandbox-lock"
rc=$(run_deploy "$sb" --yes)
check_rc "$rc" 1 "锁被占用退出"
check_grep "$sb/log" "目标机部署锁获取失败" "提示目标机锁占用"
[[ ! -e "$sb/state/containers/api" ]] && ok "未开始构建/启动" || bad "未开始构建/启动"

echo "== 5. 本机锁被占用：立即失败 =="
sb=$(new_sandbox local-lock-busy)
ld=$(local_lock_path "$sb/app")
mkdir -p "$ld"
echo $$ >"$ld/pid"
rc=$(run_deploy "$sb" --yes)
rm -rf "$ld"
check_rc "$rc" 1 "本机锁占用退出"
check_grep "$sb/log" "本机已有部署在进行" "提示本机锁占用"

echo "== 6. dry-run：不加锁、不动容器 =="
sb=$(new_sandbox dry-run)
rc=$(run_deploy "$sb")
check_rc "$rc" 0 "dry-run 成功"
check_grep "$sb/log" "[dry-run]" "打印 dry-run 计划"
check_no_grep "$sb/log" "目标机锁已获取" "dry-run 不获取锁"
[[ ! -e "$sb/state/containers/api" ]] && ok "dry-run 不启动容器" || bad "dry-run 不启动容器"
[[ ! -d "$(local_lock_path "$sb/app")" ]] && ok "dry-run 不留本机锁" || bad "dry-run 不留本机锁"

echo "== 7. --check：只读、不加锁 =="
sb=$(new_sandbox check)
# 模拟一台已经在跑的目标机（--check 只读，不需要部署）
touch "$sb/state/containers/api" "$sb/state/containers/runner" "$sb/state/containers/web"
rc=$(run_deploy "$sb" --check)
check_rc "$rc" 0 "--check 成功"
check_no_grep "$sb/log" "目标机锁已获取" "--check 不获取锁"
check_no_grep "$sb/log" "部署锁" "--check 不进入加锁步骤"

echo "== 8. 上次异常退出留下的释放文件：不影响本次加锁 =="
sb=$(new_sandbox stale-release)
: >"$sb/app/.deploy.lock.release"
rc=$(run_deploy "$sb" --yes)
check_rc "$rc" 0 "带残留释放文件仍部署成功"
check_grep "$sb/log" "一致性校验通过" "带残留释放文件仍完成校验"

# 模拟已有运行中的三个容器，sha 均为指定值（用于 --services 部分构建场景）。
seed_running() {
  local sb=$1 sha=$2 svc
  for svc in api runner web; do
    touch "$sb/state/containers/$svc"
    printf '%s\n' "$sha" >"$sb/state/sha/$svc"
  done
}

echo "== 9. --services web：只构建/重启 web，其余按当前 sha 校验 =="
sb=$(new_sandbox partial-web)
seed_running "$sb" 1111111111
rc=$(run_deploy "$sb" --yes --services web)
check_rc "$rc" 0 "部分构建成功"
check_grep "$sb/log" "构建服务: web" "打印构建服务"
check_grep "$sb/log" "sandbox compose build: web (GIT_SHA=deadbeefcafe)" "只 build web"
check_grep "$sb/log" "sandbox compose up: -d --no-deps web" "只 up web"
check_grep "$sb/log" "一致性校验通过（按服务）：api=1111111111 runner=1111111111 web=deadbeefcafe" "按服务校验通过"
[[ $(cat "$sb/state/sha/api") == 1111111111 && $(cat "$sb/state/sha/web") == deadbeefcafe ]] \
  && ok "未重建服务镜像未变" || bad "未重建服务镜像未变"

echo "== 10. --services web 但未重建容器缺失：构建前 fail-closed =="
sb=$(new_sandbox partial-missing)
seed_running "$sb" 1111111111
rm -f "$sb/state/containers/api" "$sb/state/sha/api"
rc=$(run_deploy "$sb" --yes --services web)
check_rc "$rc" 1 "缺未重建容器时失败"
check_grep "$sb/log" "未构建 api，但它的容器缺失或没有 VEGA_BUILD_SHA" "指出缺失服务"
check_no_grep "$sb/log" "sandbox compose build" "失败前不构建"
[[ $(cat "$sb/state/sha/web") == 1111111111 ]] && ok "失败前未改动 web" || bad "失败前未改动 web"

echo "== 11. --services 非法/空服务名：参数校验失败、不部署 =="
sb=$(new_sandbox bad-services)
rc=$(run_deploy "$sb" --yes --services foo)
check_rc "$rc" 2 "未知服务名退出码 2"
check_grep "$sb/log" "未知服务: foo" "指出非法服务名"
rc=$(run_deploy "$sb" --yes --services=)
check_rc "$rc" 2 "空 --services 退出码 2"
check_grep "$sb/log" "至少包含一个服务" "指出空服务列表"
check_no_grep "$sb/log" "部署锁" "参数错误不进入部署"

echo "== 12. --services 部分构建但重建服务校验失败：fail-closed =="
sb=$(new_sandbox partial-mismatch)
seed_running "$sb" 1111111111
FAKE_SKIP_SVC=web
rc=$(run_deploy "$sb" --yes --services web)
unset FAKE_SKIP_SVC
check_rc "$rc" 1 "部分构建校验失败退出"
check_grep "$sb/log" "web    MISMATCH" "指出 web 不一致"
check_grep "$sb/log" "expected=deadbeefcafe actual=1111111111" "按服务期望值校验"

echo "== 13. --services dry-run：打印部分校验计划、不获取锁 =="
sb=$(new_sandbox partial-dry-run)
rc=$(run_deploy "$sb" --services web)
check_rc "$rc" 0 "部分 dry-run 成功"
check_grep "$sb/log" "verify-build-sha.sh 'deadbeefcafe' --expect 'api=<当前值> web=deadbeefcafe runner=<当前值>'" "dry-run 打印 --expect 占位"
check_grep "$sb/log" "期望 VEGA_BUILD_SHA（按服务）：api=<当前值> web=deadbeefcafe runner=<当前值>" "dry-run 按服务期望列表"
check_no_grep "$sb/log" "目标机锁已获取" "部分 dry-run 不获取锁"

echo
printf '通过 %d，失败 %d\n' "$passed" "$failed"
(( failed == 0 )) || exit 1