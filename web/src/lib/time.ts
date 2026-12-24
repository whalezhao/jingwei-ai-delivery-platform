/** 后端时间统一按 UTC 存储（可能是 naive "YYYY-MM-DD HH:mm:ss" 或带偏移的 ISO），展示转本地时区。 */
export type TimeValue = string | number | Date | null | undefined;

export function parseTime(value: TimeValue): Date | null {
  if (value == null || value === "") return null;
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  if (typeof value === "number") {
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  let s = String(value).trim();
  if (!s) return null;
  // 无时区的日期时间串由后端按 UTC 写入；有 Z / ±hh:mm 的保持原语义
  const naive = /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;
  if (naive.test(s)) s = `${s.replace(" ", "T")}Z`;
  else if (/^\d{4}-\d{2}-\d{2}$/.test(s)) s = `${s}T00:00:00Z`;
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

const pad = (n: number) => String(n).padStart(2, "0");

/** 本地时区时间：同年 MM-DD HH:mm，跨年带年份；无效 → "—"。 */
export function fmtTime(value: TimeValue): string {
  const d = parseTime(value);
  if (!d) return "—";
  const sameYear = d.getFullYear() === new Date().getFullYear();
  const date = `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return sameYear ? date : `${d.getFullYear()}-${date}`;
}

/** 悬停 title 用的完整 ISO 时间（UTC）。 */
export function timeTitle(value: TimeValue): string | undefined {
  const d = parseTime(value);
  return d ? d.toISOString() : undefined;
}

/** 本地时区时钟 HH:mm:ss（报告回放等只关心时刻的位置）。 */
export function fmtClock(value: TimeValue): string {
  const d = parseTime(value);
  if (!d) return "—";
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** 可选的相对时间展示，基于 Intl.RelativeTimeFormat（默认跟随浏览器语言）。 */
export function fmtRelative(value: TimeValue, now = Date.now(), locale?: string): string {
  const d = parseTime(value);
  if (!d) return "—";
  const diffSec = Math.round((d.getTime() - now) / 1000);
  const rtf = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  const abs = Math.abs(diffSec);
  if (abs < 60) return rtf.format(diffSec, "second");
  if (abs < 3600) return rtf.format(Math.round(diffSec / 60), "minute");
  if (abs < 86400) return rtf.format(Math.round(diffSec / 3600), "hour");
  return rtf.format(Math.round(diffSec / 86400), "day");
}

/** 毫秒 → 1.2s / 3m 05s / 1h 02m（qa.ts 的 dur 与 kit.fmtDur 统一到这里）。 */
export function fmtDur(ms?: number | null): string {
  if (ms == null || ms < 0) return "—";
  if (ms < 1000) return `${ms}ms`;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rs = s % 60;
  if (m < 60) return `${m}m ${String(rs).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${String(m % 60).padStart(2, "0")}m`;
}
