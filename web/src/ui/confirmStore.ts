import type { ReactNode } from "react";

export type ConfirmOptions = {
  title: ReactNode;
  description?: ReactNode;
  confirmText?: string;
  cancelText?: string;
  danger?: boolean;
};

export type ConfirmState = {
  opts: ConfirmOptions;
  resolve: (ok: boolean) => void;
} | null;

let state: ConfirmState = null;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export function subscribeConfirm(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getConfirmState() {
  return state;
}

export function settleConfirm(ok: boolean) {
  const current = state;
  state = null;
  emit();
  current?.resolve(ok);
}

/** Promise 化的确认框，替代 antd Popconfirm / Modal.confirm。 */
export function confirm(opts: ConfirmOptions): Promise<boolean> {
  return new Promise((resolve) => {
    // 单例：新确认框顶掉旧的时先把旧 Promise 结算为 false，避免调用方永久挂起
    if (state) state.resolve(false);
    state = { opts, resolve };
    emit();
  });
}
