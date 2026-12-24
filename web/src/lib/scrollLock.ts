/**
 * 锁 body 滚动并补偿滚动条宽度（避免弹层打开时页面横向跳动）。
 * 可嵌套：引用计数归零时恢复原样式；同时用 html[data-scroll-locked]
 * 冻结壳层内滚动区 [data-app-scroll]（见 styles/legacy/shell.css）。
 */
let locks = 0;
let previous: { overflow: string; paddingRight: string } | null = null;

export function lockBodyScroll(): () => void {
  const body = document.body;
  if (locks === 0) {
    const scrollbar = Math.max(0, window.innerWidth - document.documentElement.clientWidth);
    const computedPad = Number.parseFloat(getComputedStyle(body).paddingRight) || 0;
    previous = { overflow: body.style.overflow, paddingRight: body.style.paddingRight };
    body.style.overflow = "hidden";
    if (scrollbar > 0) body.style.paddingRight = `${computedPad + scrollbar}px`;
    document.documentElement.dataset.scrollLocked = "true";
  }
  locks += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    locks = Math.max(0, locks - 1);
    if (locks === 0 && previous) {
      body.style.overflow = previous.overflow;
      body.style.paddingRight = previous.paddingRight;
      delete document.documentElement.dataset.scrollLocked;
      previous = null;
    }
  };
}
