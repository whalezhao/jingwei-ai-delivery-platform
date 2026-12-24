# Web App Source

## Overview
Vite + React 19 SPA 的应用根层：挂载入口、路由与认证守卫、全局壳层（侧栏/顶栏/状态条）、两个后端客户端（vega 与 qa）、跨页共享的筛选上下文与开关缓存，以及 claude 事件流到思考链/表情球的映射。页面组件在 `pages/`，通用部件在 `components/` 与 `ui/`。

## Interface
- 入口：`main.tsx` 导入字体与样式；`await initI18n()` 只动态加载当前语言包后 `createRoot(...).render(<App />)` — [main.tsx:1-15]
- `App`：按 `window.VEGA_HASH_ROUTER` 选择 `HashRouter`/`BrowserRouter`；`/login` 在守卫外，其余路径进 `Guard` — [App.tsx:App]
- `Guard`：`token.get()` 有值才渲染 `GroupProvider + Shell`，否则 `<Navigate to="/login">`；订阅 `AUTH_EVENT` 重估登录态 — [App.tsx:Guard]
- `Shell`：11 项 `MENU`（delivery/org/ops 三组）与全部路由表；`/` 与 `*` 均重定向 `/workbench` — [App.tsx:MENU], [App.tsx:Shell]
- `Page.tsx`：旧导入路径兼容，仅转出 `./ui/Page` — [Page.tsx:1]
- `api.ts`：`token`（`vega_token`）、`ApiError`、`api()`、`detailText()`、`goLogin()`、`AUTH_EVENT`/`pingAuth()`、`login()`、`isAdmin()`、`apiBaseUrl()` — [api.ts:token], [api.ts:api], [api.ts:login]
- `qa.ts`：`qaBase`、`QaError`、`qa()`、`qaStream()`（SSE `event: delta|done|error`）、`pct()`、`dur()`，以及 `QaSystem`/`QaTask`/`QaBatch`/`QaReportData` 等接口类型 — [qa.ts:qa], [qa.ts:qaStream], [qa.ts:QaReportData]
- `group.tsx`：`GroupProvider`、`useGroup()`（`projects`/`projectId`/`groups`/`groupId`/`systems`/`refreshSystems`）、`ScopeSystem` — [group.tsx:GroupProvider], [group.tsx:useGroup]
- `am.ts`：`useAmEnabled()`、`refreshAmEnabled()`，查 `/api/am/status` — [am.ts:useAmEnabled]
- `aiball.ts`：`useAiBallEnabled()`、`refreshAiBallEnabled()`，查 `/api/integrations/ai-ball` — [aiball.ts:useAiBallEnabled]
- `ball.ts`：`setBallBase()`、`flashBall()`、`ballForAgentEvent()`、`getBallEmotion()`、`useBallEmotion()` — [ball.ts:setBallBase], [ball.ts:flashBall], [ball.ts:ballForAgentEvent]
- `eventNodes.tsx`：`ChainNode` 类型与 `rawNode(ev, key)`，把 claude `raw` 事件转成思考链节点；注释声明归一化事件（thinking/tool_use/tool_result）不在此处理 — [eventNodes.tsx:ChainNode], [eventNodes.tsx:rawNode]
- `global.css`：未迁移的旧样式（纸色/墨色变量、登录页、侧栏织纹等）；注释要求新组件改用 `styles/theme.css` 的 token — [global.css:1]
- `vite-env.d.ts`：Vite 客户端类型引用 — [vite-env.d.ts:1]
- 子目录约定：[components](./components/README.md)（应用级部件）、[ui](./ui/README.md)（基础控件与 toast/confirm/form）、[pages](./pages/README.md)（路由页面）、[lib](./lib/README.md)（动效/手势工具）、[i18n](./i18n/README.md)（文案与 `MsgKey`）、[styles](./styles/README.md)（Tailwind token 层）

## Invariants
- `initI18n()` 必须先完成再渲染 `App`：语言包按当前语言动态 import，首屏只加载一份；切语言由 `setLang` 异步加载另一份 — [main.tsx:initI18n]
- token 不是 React state：登录/登出/401 只能靠 `AUTH_EVENT` 触发重渲染 — [api.ts:AUTH_EVENT], [App.tsx:Guard]
- `api()` 遇 401（登录接口除外）先清 token、`goLogin()` 再抛错；`qa()` 遇 401 同样清 `vega_token` 并回登录页 — [api.ts:52-57], [qa.ts:31-35]
- 路由模式由 `VEGA_HASH_ROUTER` 统一决定，`goLogin()` 相应写 `#/login` 或整页跳 `/login` — [App.tsx:581-589], [api.ts:goLogin]
- 登录态、管理员标记与当前人员分别落在 `vega_token`、`vega_admin`、`vega_me`、`vega_user`；登出清 `vega_admin`/`vega_user`/`tdai-panel.session` — [api.ts:login], [App.tsx:logout]
- 顶栏筛选持久化在 `vega_project`/`vega_group`；已删项目或已不属于当前项目的组会自动回退为“全部” — [group.tsx:KEY_PROJECT], [group.tsx:87-111]
- `am.ts` 请求失败默认 `false`（隐藏入口）；`aiball.ts` 失败默认 `true`（不隐藏球），两者都是一次请求全站共享 — [am.ts:load], [aiball.ts:load]
- 表情球：`flash` 未过期时压过 `base`；同一情绪 4 秒内重复触发被忽略；球自身的悬停/失焦/空闲优先级更高 — [ball.ts:19-21], [ball.ts:36-39]
- `/plan/` 路径的 POST 不触发“开心”表情，避免盖住思考态 — [api.ts:69-74]
- `rawNode` 对认不出的 subtype 也返回一行可读节点（JSON 折叠），不把整段 JSON 直接铺开；`init`/`thinking_tokens`/`hook_progress` 返回 null — [eventNodes.tsx:350-372], [eventNodes.tsx:131-136]
- 非 AI 页面回到侧栏待机表情；`/reqs/*` 与 `/tasks/*` 自行接管 `setBallBase` — [App.tsx:349-353]

## Side Effects
- vega API：`/api/people`、`/api/projects`、`/api/groups`、`/api/systems`、`/api/am/status`、`/api/am/panel-session`、`/api/integrations/ai-ball`、`/api/auth/login` — [App.tsx:334-343], [group.tsx:75-85], [am.ts:load], [aiball.ts:load]
- 登录成功后写 localStorage 并 `pingAuth()`；`AgentMemoryLink` 预写同源面板会话 `tdai-panel.session` 并打开 `/am/` — [api.ts:login], [App.tsx:AgentMemoryLink]
- window 事件：`vega-auth`（认证变化）、`vega-me-updated`（人员资料更新） — [api.ts:pingAuth], [App.tsx:345]
- 全局挂载 `Toaster`、`ConfirmHost`、`StatusBar`、`GrokBall`；`GrokBall` 仅在 AI 球开启时渲染 — [App.tsx:441-446], [App.tsx:545-546]
- `qaStream()` 以 `fetch` 流式读取 SSE，按 `\n\n` 分帧并逐帧 `JSON.parse`，坏帧直接丢弃 — [qa.ts:49-104]

## Subdirectories
- components: [./components/README.md](./components/README.md) — Logo、头像、GrokBall、状态条及 motion 子库。
- ui: [./ui/README.md](./ui/README.md) — 基础控件（Select/Table/Badge 等）与 toast/confirm/form。
- pages: [./pages/README.md](./pages/README.md) — 20 个路由页面（需求、任务、QA、组织配置、登录）。
- lib: [./lib/README.md](./lib/README.md) — 缓动/弹簧 token、存在性门控、触摸手势、`cn`。
- i18n: [./i18n/README.md](./i18n/README.md) — i18next 初始化、`Lang`/`MsgKey`、中英文案。
- styles: [./styles/README.md](./styles/README.md) — Tailwind v4 语义 token 与玻璃/动画工具类。

## Verification
- Run: `pnpm build && pnpm test && pnpm lint && pnpm format:check`（在 `web/` 下执行）
