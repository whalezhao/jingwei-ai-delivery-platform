#!/bin/sh
# RTK PreToolUse hook 包装：只在开发任务（--dangerously-skip-permissions）启用。
# 只读/方案/评审阶段关闭重写：updatedInput 会按 --allowedTools 重新判权，
# 重写后的 `rtk ...` 不在只读白名单里，放行又会放宽白名单（rtk 可执行 curl 等）。
case "${VEGA_RTK_DISABLED:-}" in
  1|true|TRUE|True|yes|on) exit 0 ;;
esac
if [ "${VEGA_RTK_ACTIVE:-}" != "1" ]; then
  exit 0
fi
if ! command -v rtk >/dev/null 2>&1; then
  exit 0
fi
exec rtk hook claude
