/** 视图状态写回 URL 的合并式工具：保留未提及的既有参数，默认值/空值从 URL 中删除。 */
export type SearchParamValue = string | number | boolean | null | undefined;

export function mergeSearchParams(
  prev: URLSearchParams,
  patch: Record<string, SearchParamValue>,
): URLSearchParams {
  const next = new URLSearchParams(prev);
  for (const [key, value] of Object.entries(patch)) {
    if (value === undefined || value === null || value === "" || value === false) {
      next.delete(key);
    } else {
      next.set(key, String(value));
    }
  }
  return next;
}

/** 读取正整数查询参数（如分页页码）；非法或 <1 时回退默认值。 */
export function positiveIntParam(sp: URLSearchParams, key: string, fallback: number): number {
  const raw = sp.get(key);
  if (!raw || !/^\d+$/.test(raw)) return fallback;
  const n = Number(raw);
  return Number.isSafeInteger(n) && n >= 1 ? n : fallback;
}
