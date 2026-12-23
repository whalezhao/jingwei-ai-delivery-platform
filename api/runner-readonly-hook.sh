#!/bin/sh
# 只读阶段 PreToolUse hook 包装：Bash 只读策略统一由 vega.readonly_guard 判定。
# 只在只读阶段（plan/EGM/评审，run_claude 按 args 设置 VEGA_READONLY_ACTIVE=1）启用；
# 开发任务走 --dangerously-skip-permissions，不启用（RTK hook 单独生效）。
case "${VEGA_READONLY_HOOK_DISABLED:-}" in
  1|true|TRUE|True|yes|on) exit 0 ;;
esac
if [ "${VEGA_READONLY_ACTIVE:-}" != "1" ]; then
  exit 0
fi
PY="${VEGA_READONLY_PYTHON:-python3}"
if [ -n "${VEGA_READONLY_PYTHONPATH:-}" ]; then
  PYTHONPATH="${VEGA_READONLY_PYTHONPATH}${PYTHONPATH:+:$PYTHONPATH}"
  export PYTHONPATH
fi
if ! out=$("$PY" -m vega.readonly_guard hook 2>/dev/null); then
  # 校验脚本自身异常也必须 fail-closed，不能让 hook 静默失效
  printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"只读权限校验脚本异常，已拒绝执行；请改用只读命令或 Read/Grep。"}}'
  exit 0
fi
if [ -n "$out" ]; then
  printf '%s\n' "$out"
fi
