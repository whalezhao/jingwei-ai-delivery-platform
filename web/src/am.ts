import { useEffect, useState } from "react";
import { api } from "./api";

/** agent-memory 启用态：一次请求全站共享，集成中心保存后 refresh 通知已挂载页面。 */
let cache: boolean | null = null;
let inflight: Promise<boolean> | null = null;
let ctrl: AbortController | null = null;
const listeners = new Set<(v: boolean) => void>();

function load(): Promise<boolean> {
  if (!inflight) {
    const ac = new AbortController();
    ctrl = ac;
    inflight = (async () => {
      try {
        const s = await api<{ enabled: boolean }>("/api/am/status", { signal: ac.signal });
        if (ac.signal.aborted) throw new DOMException("Aborted", "AbortError");
        cache = s.enabled;
        return cache;
      } catch (e) {
        if (ac.signal.aborted) throw e;
        cache = false;
        return false;
      } finally {
        if (ctrl === ac) {
          ctrl = null;
          inflight = null;
        }
      }
    })();
  }
  return inflight;
}

export function refreshAmEnabled() {
  ctrl?.abort();
  cache = null;
  inflight = null;
  ctrl = null;
  void load().then(
    (v) => listeners.forEach((fn) => fn(v)),
    () => {}
  );
}

/** null = 还在加载；调用方据此先隐藏，避免入口闪一下又消失。 */
export function useAmEnabled(): boolean | null {
  const [v, setV] = useState<boolean | null>(cache);
  useEffect(() => {
    listeners.add(setV);
    if (cache == null) void load().then(setV, () => {});
    return () => {
      listeners.delete(setV);
      // effect 级取消：最后一个订阅者卸载时中止还在飞的共享请求，再挂载会重新发起
      if (listeners.size === 0) ctrl?.abort();
    };
  }, []);
  return v;
}
