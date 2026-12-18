# 需求对话 / 方案对话拆分为两个独立会话 + 全屏按钮位置优化实测（2026-12-18）

本地 Docker Compose 项目 `vega`（http://127.0.0.1:8180）真实浏览器验证（Chromium headless 1440×900，管理员会话）。后端 `plan/messages`、`plan/stream` 已按 `mode=requirement|plan` 隔离，本次只改前端 `web/src/pages/RequirementChat.tsx` 与 `web/src/global.css`（加两条 i18n 文案）。

## 改动

- **两个独立会话可切换**：新增 `viewMode` 状态与可点击的「需求讨论 / 方案讨论」分段按钮；`availableModes` 按需求状态给出可查看的会话（未定稿仅需求；文档定稿后可切回需求历史；定稿/开发阶段两段都可看）。历史加载/SSE 连接均跟随当前 `chatMode`：
  - 在途需求：SSE `GET /api/requirements/{id}/plan/stream?mode=<当前会话>`，切换时 `clearChatState()` 清空 `msgs`/流态/思考链/错误/提问/上下文并 `AbortController` 断旧流，旧流回调加 `aborted` 守卫；`streamMode = sendMode ? chatMode : null` 作为独立依赖，方案定稿时即使 `chatMode` 仍为 `plan` 也会断开 SSE 转只读拉取。
  - 定稿/开发阶段：只读拉取 `GET /api/requirements/{id}/plan/messages?mode=<当前会话>`，不再把两段合并成分组列表；两段分别完整可见（需求 4 条、方案 22 条）。
- **只读与可写分离**：只有 `writable = sendMode === chatMode` 的会话才渲染输入框、清除会话、示例问题、提问可点与「采用」按钮；文档定稿后需求会话只读回看，显示只读提示「需求讨论已定稿，仅可查看历史；切换到「方案讨论」继续对话」。
- **全屏按钮位置**：原先两个 `.rc-preview-full` 放在 `.rc-preview-head` 外（flex 换行后落在标题下方一行左侧）。现将「定稿/撤回按钮 + 全屏按钮」包进 `.rc-preview-actions`（`flex-shrink: 0; margin-left: auto`），标题 `flex: 1 1 auto` 超长省略、头部不再换行；全屏 button 固定在卡片标题行右上角（8px / 12px 内边距），全屏态仍可用 Esc 退出。

## 真实浏览器验证

### 1. 在途（claimed）需求：切换无残留（`check_two_sessions.cjs`）

临时新建并认领需求 `REQ-APP_CISDIGIT-2612-002`（验证后已通过 API 删除），在需求/方案两条会话各插入带唯一标记的两条历史消息：

| 步骤 | 标签页状态 | 消息 | 输入框 | 只读提示 |
|---|---|---|---|---|
| A 未定稿（仅需求会话） | 需求讨论 on/可用；方案讨论 disabled | 2 条，仅需求标记 | 有（1） | 无 |
| B 上传首版文档定稿后默认 | 方案讨论 on/可用；需求讨论可用 | 2 条，仅方案标记 | 有（1） | 无 |
| C 手动切到需求讨论 | 需求讨论 on | 2 条，仅需求标记 | **无（0）** | 「需求讨论已定稿，仅可查看历史…」 |
| D 切回方案讨论 | 方案讨论 on | 2 条，仅方案标记 | 有（1） | 无 |
| E 快速来回切换 3 轮后停在方案 | 方案讨论 on | 2 条，仅方案标记，无需求内容 | 有（1） | 无 |

网络请求记录：`/plan/stream` 按操作顺序分别带 `mode=requirement`、`mode=plan`、`mode=requirement`、`mode=plan`…（每次切换都按目标 mode 重连），全程无 `GET /plan/messages`（在途只走 SSE 回放）。脚本判定 `PASS`。

截图：

- `8180-claimed-unfinalized-requirement-session.png`：未定稿，仅需求讨论页签可用，方案页签置灰，有输入框。
- `8180-claimed-plan-session-default.png`：文档定稿后默认方案会话，可写。
- `8180-claimed-switch-requirement-readonly.png`：切回需求讨论，只读历史 + 只读提示，无输入框。
- `8180-claimed-switch-back-plan.png`：切回方案讨论，仅方案内容，输入框恢复。

### 2. 定稿/开发阶段需求 1：两段只读完整可见（`check_req1.cjs`，http://127.0.0.1:8180/reqs/1）

需求 1 `REQ-APP_CISDIGIT-2612-001` 状态 `online`：

- 默认「方案讨论」页：`.rc-msg` = **22**；切「需求讨论」页：`.rc-msg` = **4**（与后端 plan 22 + requirement 4 一致，两段合计 26 条完整可见）；无 `.rc-mode-divider`（不再合并分组）。
- 两个页签均可用可点击、切换后各自只显示本会话内容；`composer` = 0、textarea = 0、无只读输入框；只读提示条保留。
- 全屏按钮位于 `.rc-preview-head` 内：正常态距标题行顶 8px、距右边 12px（标题行右上角，不再换行）；点击进入 `.rc-preview.full` 全屏（`title` 变为「退出全屏」），按 Esc 退出全屏恢复。

截图：

- `8180-req1-finalized-plan-tab.png`：方案页 22 条，全屏按钮在标题行右上角。
- `8180-req1-finalized-requirement-tab.png`：需求页 4 条只读。
- `8180-req1-fullscreen.png`：全屏态（Esc 可退出）。

## 回归与构建

- `cd api && uv run pytest -q`：见 PR 说明。
- `cd web && pnpm build`：通过。
- 复验脚本：`node e2e-evidence/req-chat-two-sessions-2026-12-18/check_req1.cjs`、`node e2e-evidence/req-chat-two-sessions-2026-12-18/check_two_sessions.cjs`（需本地 8180 服务与 `/tmp/vega_tok`）。
