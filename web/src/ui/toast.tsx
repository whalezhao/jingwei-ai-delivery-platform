import { useSyncExternalStore, type ReactNode } from "react";
import {
  AnimatedToastStack,
  type AnimatedToast,
  type ToastStatus,
} from "../components/motion/animated-toast-stack";

/**
 * 模块级 toast：让任意页面直接 import { toast } 使用（antd message 的替代），
 * <Toaster/> 在 Shell 里挂一次。数组不可变替换，满足 useSyncExternalStore 的快照约定。
 */
let items: AnimatedToast[] = [];
let seed = 0;
const listeners = new Set<() => void>();
type TimerEntry = {
  timer: number | null;
  remaining: number;
  startedAt: number;
};
const timers = new Map<string, TimerEntry>();

const emit = () => listeners.forEach((l) => l());

function armTimer(id: string, remaining: number) {
  if (remaining <= 0) {
    dismiss(id);
    return;
  }
  const startedAt = Date.now();
  const timer = window.setTimeout(() => dismiss(id), remaining);
  timers.set(id, { timer, remaining, startedAt });
}

/** 悬停 / 聚焦暂停：记录剩余时间并停表。 */
function pause(id: string) {
  const entry = timers.get(id);
  if (!entry || entry.timer === null) return;
  window.clearTimeout(entry.timer);
  const elapsed = Date.now() - entry.startedAt;
  timers.set(id, {
    timer: null,
    remaining: Math.max(entry.remaining - elapsed, 0),
    startedAt: Date.now(),
  });
}

/** 离开悬停 / 失焦后从剩余时间继续计时。 */
function resume(id: string) {
  const entry = timers.get(id);
  if (!entry || entry.timer !== null) return;
  armTimer(id, entry.remaining);
}

function dismiss(id: string) {
  const entry = timers.get(id);
  if (entry?.timer != null) window.clearTimeout(entry.timer);
  timers.delete(id);
  items = items.filter((t) => t.id !== id);
  emit();
}

function show(
  status: ToastStatus,
  title: ReactNode,
  description?: ReactNode,
  duration = 4200,
) {
  const id = `toast-${Date.now()}-${seed++}`;
  items = [...items, { id, title, description, status, duration }];
  emit();
  if (duration > 0) armTimer(id, duration);
  return id;
}

export const toast = {
  success: (title: ReactNode, description?: ReactNode) =>
    show("success", title, description),
  // 错误 toast：概要放 title、详情放 description；默认常驻，手动关闭
  error: (title: ReactNode, description?: ReactNode) =>
    show("error", title, description, 0),
  info: (title: ReactNode, description?: ReactNode) =>
    show("info", title, description),
  warning: (title: ReactNode, description?: ReactNode) =>
    show("warning", title, description),
  dismiss,
};

export function Toaster() {
  const toasts = useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => items,
  );
  return (
    <AnimatedToastStack
      toasts={toasts}
      onDismiss={dismiss}
      onToastPause={pause}
      onToastResume={resume}
      position="bottom-right"
      fixed
    />
  );
}