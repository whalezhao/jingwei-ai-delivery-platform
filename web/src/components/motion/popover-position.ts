"use client";

import { autoUpdate } from "@floating-ui/dom";
import {
  type MutableRefObject,
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

export type PortalLayout = {
  trigger: {
    left: number;
    top: number;
    width: number;
    height: number;
  };
  content: {
    width: number;
    height: number;
  };
};

function sameLayout(a: PortalLayout | null, b: PortalLayout) {
  return (
    a?.trigger.left === b.trigger.left &&
    a.trigger.top === b.trigger.top &&
    a.trigger.width === b.trigger.width &&
    a.trigger.height === b.trigger.height &&
    a.content.width === b.content.width &&
    a.content.height === b.content.height
  );
}

/**
 * 测量触发器与 portal 面板在视口中的坐标。
 * 用 floating-ui 的 autoUpdate（含 layoutShift 检测、祖先滚动容器尺寸监听）替代手写 scroll/resize：
 * 之前 DataTable 异步撑高表格时分页按钮位置移动了，但按钮宽高不变，手写监听收不到信号，
 * 导致首次打开「每页条数」等 Popover/下拉框时读取到旧坐标、弹到页面上方甚至 (0,0)。
 */
export function usePopoverPortalPosition<
  TriggerElement extends HTMLElement,
  ContentElement extends HTMLElement,
>(
  triggerRef: MutableRefObject<TriggerElement | null>,
  contentRef: MutableRefObject<ContentElement | null>,
  active: boolean,
  open = true,
) {
  const [layout, setLayout] = useState<PortalLayout | null>(null);
  const layoutRef = useRef<PortalLayout | null>(null);

  const update = useCallback(() => {
    const trigger = triggerRef.current;
    const content = contentRef.current;
    if (!trigger || !content) return;

    const rect = trigger.getBoundingClientRect();
    const next: PortalLayout = {
      trigger: {
        left: rect.left,
        top: rect.top,
        width: rect.width,
        height: rect.height,
      },
      content: {
        width: content.offsetWidth,
        height: content.offsetHeight,
      },
    };
    if (!sameLayout(layoutRef.current, next)) {
      layoutRef.current = next;
      setLayout(next);
    }
  }, [contentRef, triggerRef]);

  // 首次挂载及每次打开时：在浏览器绘制前同步计算一次，保证首帧坐标就是当前真实位置
  useLayoutEffect(() => {
    update();
  }, [active, open, update]);

  useLayoutEffect(() => {
    const trigger = triggerRef.current;
    const content = contentRef.current;
    if (!trigger || !content) return;
    update();
    if (!active) return;

    // autoUpdate 默认监听：祖先滚动、window resize、触发器/浮层尺寸变化、IntersectionObserver 布局偏移（layoutShift）
    return autoUpdate(trigger, content, update, {
      animationFrame: open, // 仅在浮层打开期间按帧跟随（动画/布局过渡中也绝不跑偏），关闭后靠事件与 layoutShift 维持
    });
  }, [active, open, contentRef, triggerRef, update]);

  return layout;
}
