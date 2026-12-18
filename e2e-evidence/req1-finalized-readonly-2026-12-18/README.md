# 定稿/开发阶段只读历史对话实测（2026-12-18）

需求 1（`REQ-APP_CISDIGIT-2612-001` 缓存中心监控页面性能优化，状态 `online`，已定稿/开发阶段）在本地 Docker Compose 项目 `vega`（http://127.0.0.1:8180/reqs/1）上的真实浏览器验证。

## 现象与根因

- 改前：`RequirementChat.tsx` 只在 `req.status === "claimed"` 时进入对话 UI；`confirmed/archived/online` 落入 `.chat-empty` 定稿提示，同时 `chatMode = null` 让 SSE effect 直接 return，`msgs` 永远为空。
- 后端无需改动：`GET /api/requirements/1/plan/messages`（不传 `mode`）只做可见性校验，返回需求 + 方案两段全部历史（实测 26 条：`plan` 22 条 + `requirement` 4 条，按 id 升序）；`POST /plan/messages` 对 `confirmed/archived/online` 已返回 400「需求已定稿」。

## 修复

- `web/src/pages/RequirementChat.tsx`：
  - 定稿/开发阶段单独 effect 拉取 `GET /api/requirements/${reqId}/plan/messages` 填充 `msgs`，不再依赖 SSE。
  - 渲染分支由「仅居中提示」改为：顶部只读提示条（保留原文案）+ 可滚动 `rc-msgs` 历史消息列表；不渲染输入框、提问入口、模式切换、清除会话与「采用」按钮（`canPick={false}`、不传 `onAdopt/onAdoptDoc`）。
  - `MsgList` 支持 `showMode`，在两段历史 `mode` 变化处插入「需求讨论 / 方案讨论」分组标题（复用现有 `reqChat.tabReq/tabPlan` 文案）。
- `web/src/global.css`：新增 `.rc-readonly-banner`、`.rc-mode-divider` 样式。

## 真实浏览器验证（http://127.0.0.1:8180/reqs/1）

视口 1440×900，管理员会话，页面脚本检查结果：

- `.rc-readonly-banner` 显示「方案已定稿 · 开发阶段 / 需求与方案不再支持讨论和修改；AI 已开始开发，进度可在「开发任务」页跟踪」。
- `.rc-msg` 数量 = **26**，`.rc-mode-divider` = **["方案讨论", "需求讨论", "方案讨论"]**。
- `.rc-composer` 不存在；页面无 textarea / contenteditable；仅剩顶栏「全部项目」「全部研发组」两个筛选输入框。
- `.rc-plan-head button`（采用/采用为文档）= **0**；`.rc-ask-opt:not([disabled])`（可点提问选项）= **0**（历史里的 2 个 ask 块均禁用）。
- 消息区可上下滚动，自动停在最新消息；滚到中部可见「需求讨论」分组及定稿过程消息（见第二张截图）。

截图：

- `8180-req1-history-bottom.png`：只读提示条 + 最新方案历史消息，无输入框。
- `8180-req1-requirement-history.png`：「需求讨论」分组与历史消息，无输入框。

## 回归与构建

- `cd api && uv run pytest -q`：**350 passed**（后端未改动）。
- `cd web && pnpm build`：通过。
- `claimed`（对话中）与 `pool`（需求池）分支代码未改动，SSE 仅在 `chatMode` 非空时连接，定稿态 effect 仅在 `FINAL_STATUSES` 时运行。
