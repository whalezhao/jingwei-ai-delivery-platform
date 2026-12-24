import { useCallback, useEffect, useRef } from "react";
import { useBlocker, useLocation } from "react-router-dom";
import { confirmDiscard } from "../lib/dirty";

/**
 * 编辑页未保存守卫：
 * - 站内导航：React Router useBlocker 拦截，确认后离开/取消后留下；
 * - 刷新或关闭标签页：beforeunload 原生提示；
 * - 保存成功后调用 allowNext() 放行紧随其后的显式跳转。
 */
export function useUnsavedGuard(
  dirty: boolean,
  options?: {
    /** 同一路径下仅查询参数变化（如 tab 视图状态写入 URL）不算离开页面，不弹放弃确认。 */
    allowSearchChange?: boolean;
  },
) {
  const location = useLocation();
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const bypassRef = useRef(false);
  const allowSearchChangeRef = useRef(Boolean(options?.allowSearchChange));
  allowSearchChangeRef.current = Boolean(options?.allowSearchChange);

  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      dirtyRef.current &&
      !bypassRef.current &&
      (currentLocation.pathname !== nextLocation.pathname ||
        (!allowSearchChangeRef.current && currentLocation.search !== nextLocation.search)),
  );
  const blockerRef = useRef(blocker);
  blockerRef.current = blocker;
  const blocked = blocker.state === "blocked";

  useEffect(() => {
    if (!blocked) return;
    let active = true;
    void confirmDiscard().then((ok) => {
      if (!active) return;
      if (ok) blockerRef.current.proceed?.();
      else blockerRef.current.reset?.();
    });
    return () => {
      active = false;
    };
  }, [blocked]);

  useEffect(() => {
    bypassRef.current = false;
  }, [location.key]);

  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  const allowNext = useCallback(() => {
    bypassRef.current = true;
  }, []);

  return { allowNext };
}
