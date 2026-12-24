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
  const seqRef = useRef(0);

  useEffect(() => {
    if (!enabled || !(ms > 0)) return;
    let cancelled = false;
    let timer: number | undefined;

    const tick = () => {
      if (cancelled || document.hidden || runningRef.current) return;
      try {
        const result = fnRef.current();
        if (result && typeof (result as Promise<void>).then === "function") {
          const seq = ++seqRef.current;
          const guardMs = Math.max(30_000, ms + 5_000);
          runningRef.current = true;
          // 单次 tick 最长耗时保险：挂起请求（例如 devtools block）不能让轮询永久锁死
          const guard = window.setTimeout(() => {
            if (seq === seqRef.current) runningRef.current = false;
          }, guardMs);
          const release = () => {
            window.clearTimeout(guard);
            if (seq === seqRef.current) runningRef.current = false;
          };
          (result as Promise<void>)
            .catch(() => {
              /* 错误由调用方在 fn 内处理，这里只防止 unhandled rejection */
            })
            .finally(release);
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
      runningRef.current = false;
      seqRef.current += 1;
      if (timer !== undefined) clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [enabled, ms, immediate]);
}
