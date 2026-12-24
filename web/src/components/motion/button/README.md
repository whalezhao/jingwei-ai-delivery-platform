# Motion Button

## Overview
动效按钮，基于 `motion/react` 包装原生 `button`/`a`。提供基础按钮与链接按钮两类，统一处理按压缩放、hover 缩放与 reduced-motion 降级。

## Interface
- `Button` / `ButtonProps`：`forwardRef` 的 `motion.button`，默认 `type="button"`；支持 `variant`（primary/secondary/ghost/outline）、`size`（sm/md/lg/icon）、`pressScale`（默认 0.93）、`ripple` — [base.tsx:Button], [base.tsx:ButtonProps]
- `ButtonLink` / `ButtonLinkProps`：同款外观的 `motion.a`，不支持 ripple — [base.tsx:ButtonLink]
- 桶导出：`Button`、`ButtonLink` 及 Props 类型 — [index.tsx:export]

## Invariants
- reduced motion 开启时禁用 `whileTap`/`whileHover` 缩放；hover 缩放还要求设备具备 hover 能力 — [base.tsx:whileTap], [base.tsx:whileHover]
- ripple 仅在 `ripple` 为真且未开启 reduced motion 时生成，波纹尺寸取按钮宽高较大者的两倍并以指针位置为圆心 — [base.tsx:handlePointerDown]

## Side Effects
- `Button` 内部维护 ripple 列表与递增 id，动画完成后移除波纹 — [base.tsx:useState], [base.tsx:AnimatePresence]
- 无网络、定时器、portal 或全局监听。

## Verification
- Run: `pnpm build`（在 `web/` 下执行；CI 关卡，无单元测试）
