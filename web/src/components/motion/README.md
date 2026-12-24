# Motion Components

## Overview
基于 `motion/react` 与 React 19 的无头动效组件库（beUI 风格）。覆盖布局壳（侧栏、Drawer、Modal）、表单控件（Input、Switch、Checkbox、Combobox/MultiSelect）、导航（Tabs、Pagination）、反馈（Alert、Toast、Loader）与浮层（Popover、Tooltip）等。统一约定：受控/非受控双模式、`useReducedMotion` 降级、`AnimatePresence`/`PresenceGate` 处理退出期交互、浮层 portal 到 `document.body`、键盘与 ARIA 支持。

## Interface
- 布局：`AnimatedSidebarProvider`、`AnimatedSidebar`、`AnimatedSidebarTrigger`、`AnimatedSidebarMenu`、`AnimatedSidebarMenuButton` 等 — [animated-sidebar.tsx:AnimatedSidebarProvider], [animated-sidebar.tsx:AnimatedSidebar]
- 浮层：`Drawer`、`CenterMorphModal`、`Popover`、`Tooltip`、`TooltipProvider` — [drawer.tsx:Drawer], [center-morph-modal.tsx:CenterMorphModal], [popover.tsx:Popover], [tooltip.tsx:Tooltip]
- 表单：`Input`、`Checkbox`、`Switch` — [input.tsx:Input], [checkbox.tsx:Checkbox], [switch.tsx:Switch]
- 反馈：`Alert`/`useAlert`、`useAnimatedToastStack`/`AnimatedToastStack`、`Loader` — [alert.tsx:Alert], [animated-toast-stack.tsx:useAnimatedToastStack], [loader.tsx:Loader]
- 导航与装饰：`Tabs`/`TabsList`/`TabsTrigger`/`TabsContent`、`Pagination`/`paginationRange`、`SharedLayoutBg` — [tabs.tsx:Tabs], [pagination.tsx:Pagination], [shared-layout-bg.tsx:SharedLayoutBg]
- 底层辅助：`Popover` 定位 hook `usePopoverPortalPosition`、Tooltip 定位模块（`tooltip/`） — [popover-position.ts:usePopoverPortalPosition]
- 子包：`button/`、`combobox/`、`multi-select/`、`table/`、`tooltip/`（见下）

## Invariants
- 浮层在退出动画开始的同一提交内变为 inert 且不接收指针事件，而不是等动画结束 — [../lib/presence-gate.tsx:PresenceGate]
- 全库遵循 reduced motion：关闭位移/缩放/形变，仅保留透明度或静态状态 — [drawer.tsx:Drawer], [loader.tsx:Loader]
- 打开类浮层会锁定 body 滚动并在关闭/卸载时恢复原值；焦点陷阱按 LIFO 只由最内层响应 — [drawer.tsx:Drawer], [../lib/hooks/use-focus-trap.ts:useFocusTrap]
- Tabs 只保留一个 tab stop（选中项，否则首个可用项），禁用项 `tabIndex=-1`；非激活面板保持挂载但隐藏 — [tabs.tsx:tabStop], [tabs.tsx:TabsContent]
- Tooltip 全局同一时刻只允许一个打开，并通过安全走廊保持从触发器到浮层的悬停 — [tooltip.tsx:current], [tooltip/grace.ts:graceArea]
- Toast 定时器以 `createdAt:duration` 签名管理，重复渲染不重建；`duration<=0` 永久保留 — [animated-toast-stack.tsx:useAnimatedToastStack]
- `Combobox` 关闭时清空 query 或交还焦点，避免下次打开残留搜索词 — [combobox/context.tsx:updateOpen]

## Side Effects
- 侧栏与移动面板操作 `document.body` 样式、`window.scrollTo`、`Cmd/Ctrl+B` 快捷键与 `matchMedia` 订阅 — [animated-sidebar.tsx:MobileSidebar], [animated-sidebar.tsx:useIsMobile]
- Toast 栈、Popover、Tooltip、Combobox 内容均 portal 到 `document.body` — [animated-toast-stack.tsx:AnimatedToastStack], [popover.tsx:PopoverContent], [tooltip.tsx:TooltipContent]
- 多个组件注册 window/document 级 `pointerdown`、`keydown`、`scroll`、`resize` 监听并在卸载时移除 — [tooltip.tsx:TooltipRoot], [tabs.tsx:measure]
- Tooltip 使用 `@floating-ui/dom` 的 `autoUpdate` 与 `computePosition` 直接写浮层样式 — [tooltip/use-position.ts:useTooltipPosition]
- Loader 的 ASCII/Scramble/Percent 变体使用全局 `setInterval`，卸载时清理 — [loader.tsx:Scramble]

## Subdirectories
- button: [./button/README.md](./button/README.md) — 动效按钮（基础按钮与链接按钮）。
- combobox: [./combobox/README.md](./combobox/README.md) — 单选 Combobox 复合组件。
- multi-select: [./multi-select/README.md](./multi-select/README.md) — 多选复合组件。
- table: [./table/README.md](./table/README.md) — 虚拟滚动数据表格。
- tooltip: [./tooltip/README.md](./tooltip/README.md) — Tooltip 定位与安全走廊底座。

## Verification
- Run: `pnpm build`（在 `web/` 下执行）