# i18n Locales

## Overview
中英两份约 1.3k 行的翻译对象。`zh.ts` 是 `as const` 的源语言与类型来源，`en.ts` 用 `satisfies SameShape<typeof zh>` 在编译期校验结构一致。

## Interface
- `zh`：`as const` 导出的中文文案对象，覆盖 26 个顶层命名空间（app、nav、reqChat、qa、taskDetail、integrations 等） — [zh.ts:export const zh]
- `en`：英文镜像，类型只从 `zh` 导入（`import type`），运行时无依赖 — [en.ts:export const en], [en.ts:import type]
- 命名空间示例：`app`、`reqChat.tool`（bash/write/edit/read/grep/glob/task/webFetch/webSearch/ask/exitPlan）、`qa`、`taskDetail`、`events`、`integrations`、`codeStats`、`login` — [en.ts:reqChat], [en.ts:qa]

## Invariants
- 两份文件的 key 路径逐条对齐（各 2179 条），新增文案必须同时改 `zh.ts` 与 `en.ts` — [zh.ts:1], [en.ts:4]
- `SameShape` 只校验结构与“字符串叶子”形状，不保证占位符或非空；`{{...}}` 占位符需人工保持一一对应（各 314 处）
- 可数名词用 i18next 复数后缀 `_one`/`_other`（en 的 one/other 文案不同，zh 两个 key 保持同文以通过 SameShape）；调用方必须传 `count` 触发选形，插值仍用 `{{n}}`/`{{projects}}` 等具名占位符
- `en.ts` 的值可为空字符串而不触发类型错误，评审时需检查语义完整
- **组件不得内嵌自然语言**：共享组件（`components/`、`ui/`）里的 aria-label、title、占位符、默认文案一律走 `useTranslation()` 与语言包 key，不在组件源码里写死中英文；组件默认标签也必须提供 i18n 兜底

## Side Effects
- 无。两份文件均为纯对象字面量，不读写 DOM、存储或网络。

## Verification
- Run: `pnpm build`（在 `web/` 下执行；`satisfies` 校验在 `tsc -b` 阶段生效）