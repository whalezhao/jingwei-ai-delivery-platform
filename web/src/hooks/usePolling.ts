import { useEffect, useRef } from "react";

export type PollingOptions = {
  /** false 时停止轮询。默认 true。 */
  enabled?: boolean;
  /** 挂载/启用后是否立即先跑一次。默认 false。 */
  immediate?: boolean;
};

/**
 * 定时轮询：页面不可见时跳过 tick，上一次异步未完成时不重入，
 * 重新可见时立即补跑一次，卸载时清理；fn 始终使用最新闭包。
 */
export function usePolling(
  fn: () => void | Promise<void>,
  ms: number,
  opts: PollingOptions = {},
): void {
  const { enabled = true, immediate = false } = opts;
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const runningRef = useRef(false);

  useEffect(() => {
    if (!enabled || !(ms > 0)) return;
    let cancelled = false;
    let timer: number | undefined;

    const tick = () => {
      if (cancelled || document.hidden || runningRef.current) return;
      try {
        const result = fnRef.current();
        if (result && typeof (result as Promise<void>).then === "function") {
          runningRef.current = true;
          (result as Promise<void>)
            .catch(() => {
              /* 错误由调用方在 fn 内处理，这里只防止 unhandled rejection */
            })
            .finally(() => {
              runningRef.current = false;
            });
        }
      } catch {
        /* fn 同步抛错不应终止后续 tick */
      }
    };

    const schedule = () => {
      if (timer !== undefined) clearTimeout(timer);
      timer = window.setTimeout(() => {
        tick();
        schedule();
      }, ms);
    };

    const onVisibility = () => {
      if (cancelled || document.hidden) return;
      tick(); // 重新可见：立即补跑一次并重置节奏
      schedule();
    };

    document.addEventListener("visibilitychange", onVisibility);
    if (immediate) tick();
    schedule();

    return () => {
      cancelled = true;
      if (timer !== undefined) clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [enabled, ms, immediate]);
}
