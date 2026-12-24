# App Components

## Overview
应用级可复用部件：Agent-Memory 选择器、头像选择/渲染、需求文档预览、EGM 品牌标识与报告抽屉、AI 情绪球、语言切换、品牌 Logo、个人资料弹窗、轮询状态条。多数组件自行调用 `api()` 并注册轮询或全局监听。

## Interface
- `AmSelect`：`kind`（team/agent）、`teamId`、`value`、`onChange`、`onLabelChange`、`size` 等；正常渲染 `SearchSelect`，失败时降级为普通 `Input` — [AmSelect.tsx:AmSelect]
- `AvatarPicker`：受控 `value`/`onChange`，渲染 `PRESET_AVATARS` 预设 — [AvatarPicker.tsx:AvatarPicker]
- `DocPreview`：`{reqId, doc}`；按扩展名分派 Markdown/纯文本/docx（懒加载 `MarkdownBody` / `DocxRenderer`），其余格式提示下载——`DocMeta` 同时导出 — [DocPreview.tsx:DocPreview], [DocPreview.tsx:DocMeta]
- `MarkdownBody`：`{children: string}`；懒加载 `react-markdown` + `remark-gfm`，避免不需要 Markdown 的页面 chunk 静态连带 `vendor-markdown` — [MarkdownBody.tsx:MarkdownBody]
- `DocxRenderer`：`{url}`；带 Bearer 下载 docx 字节，用 `docx-preview` 按页面宽度连续排版，窄容器按 `ResizeObserver` 等比 `zoom` — [DocxRenderer.tsx:DocxRenderer]
- `EgmMark`：纯装饰 SVG，`aria-hidden="true"` — [EgmMark.tsx:EgmMark]
- `EgmReportsDrawer`：`{system, onClose}`；`EgmSystem` 为 `{id, path}` — [EgmReportsDrawer.tsx:EgmReportsDrawer], [EgmReportsDrawer.tsx:EgmSystem]
- `GrokBall`：无 props，宿主尺寸随侧栏折叠在 36/112 间切换 — [GrokBall.tsx:GrokBall]
- `LangSwitch`：无 props，zh/EN 两个按钮 — [LangSwitch.tsx:LangSwitch]
- `Logo`/`LogoMark`：`size`、`onDark`、`showCategory` 等 — [Logo.tsx:Logo], [Logo.tsx:LogoMark]
- `PersonAvatar`：`name`、`avatar`、`size`；导出 `PRESET_AVATARS` 与 `avatarSrc(key)` — [PersonAvatar.tsx:PersonAvatar], [PersonAvatar.tsx:PRESET_AVATARS]
- `ProfileModal`：`{open, me, onClose}`；`Me` 接口导出 — [ProfileModal.tsx:ProfileModal], [ProfileModal.tsx:Me]
- `StatusBar`：无 props，展示 runner/队列/AM 状态 — [StatusBar.tsx:StatusBar]

## Invariants
- `AmSelect` 的 `kind="agent"` 且无 `teamId` 时提示先选团队，不发请求；任何请求失败都降级为 Input，后续成功再恢复下拉 — [AmSelect.tsx:onOpen], [AmSelect.tsx:fallback]
- `AvatarPicker` 完全受控，从不保存自身值 — [AvatarPicker.tsx:onClick]
- `DocPreview` 在 effect 开始时清空旧内容，并用 `alive` 丢弃迟到结果；docx 由 `DocxRenderer` 渲染，卸载或换文档时清空容器 — [DocPreview.tsx:useEffect], [DocxRenderer.tsx:useEffect]
- `EgmReportsDrawer` 仅在存在 `running` 报告时每 8s 静默轮询；删除/清空需 `confirm` 确认，运行中的单条不可删 — [EgmReportsDrawer.tsx:useEffect], [EgmReportsDrawer.tsx:removeOne]
- `GrokBall` 情绪优先级 hover > 失焦休眠 > 空闲 > 当前情绪；脚本只加载一次，失败后清缓存以便重试 — [GrokBall.tsx:shown], [GrokBall.tsx:loadEngine]
- `PersonAvatar` 只对白名单 avatar key 渲染图片，否则回退首字母，缺名显示 `?` — [PersonAvatar.tsx:avatarSrc]
- `ProfileModal` 每次打开都重置表单，密钥字段默认留空；保存时仅在非空时提交 `llm_api_key`/`am_user_key` — [ProfileModal.tsx:useEffect], [ProfileModal.tsx:save]
- `StatusBar` 用停止标记避免卸载后 setState，任何失败进入 down 状态 — [StatusBar.tsx:useEffect]

## Side Effects
- `AmSelect` 请求 `/api/am/teams` 或 `/api/am/agents?team_id=...`，失败弹 toast — [AmSelect.tsx:fetchOptions]
- `DocPreview` 通过 `api()` 取 md/txt 内容，markdown 正文懒加载 `MarkdownBody`；docx 由 `DocxRenderer` 走带 Bearer 的 `fetch` 下载原字节，动态导入 `docx-preview` 渲染 — [DocPreview.tsx:api], [DocxRenderer.tsx:renderAsync]
- `EgmReportsDrawer` 调用 `/api/systems/{id}/egm-reports` 与 `/egm-jobs`（GET/POST/DELETE） — [EgmReportsDrawer.tsx:load], [EgmReportsDrawer.tsx:run]
- `GrokBall` 向 `document.head` 注入 `/grok-ball.f2686c92a7.js`，注册 window pointer/key/blur/focus 监听与 5s 空闲定时器 — [GrokBall.tsx:loadEngine], [GrokBall.tsx:listeners]
- `ProfileModal` PUT `/api/people/{id}`、POST `/api/auth/password`，成功后派发 `vega-me-updated`；「连接测试」POST `/api/llm/test` 只读表单当前值，不落库 — [ProfileModal.tsx:save], [ProfileModal.tsx:changePw], [ProfileModal.tsx:testLlm]
- `StatusBar` 每 15s GET `/api/status` — [StatusBar.tsx:load]
- `LangSwitch` 调用 `setLang` 修改全局 i18n 语言 — [LangSwitch.tsx:onClick]

## Subdirectories
- motion: [./motion/README.md](./motion/README.md) — beUI 动效组件库及其子包。

## Verification
- Run: `pnpm build`（在 `web/` 下执行）