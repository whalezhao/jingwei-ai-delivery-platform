/** API 客户端：token 存 localStorage，401 一律踢回登录页。 */

import i18n, { getLang } from "./i18n";
import { flashBall } from "./ball";

const KEY = "vega_token";
const DEFAULT_TIMEOUT_MS = 30_000;

export const token = {
  get: () => localStorage.getItem(KEY) || "",
  set: (t: string) => localStorage.setItem(KEY, t),
  clear: () => localStorage.removeItem(KEY),
};

export type ApiErrorKind = "http" | "network" | "timeout";

export class ApiError extends Error {
  status: number;
  kind: ApiErrorKind;
  constructor(status: number, msg: string, kind: ApiErrorKind = "http") {
    super(msg);
    this.name = "ApiError";
    this.status = status;
    this.kind = kind;
  }
}

/** timeoutMs 覆盖默认 30s 超时（0 = 不限时）；调用方 signal 会与内部超时合并。 */
export type ApiOptions = RequestInit & { timeoutMs?: number };

/** FastAPI 的 detail 可能是字符串、校验错误数组或对象：统一拼成可读提示，杜绝 [object Object]。 */
export function detailText(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item: any) => {
        if (typeof item === "string") return item;
        if (item && typeof item.msg === "string") {
          const loc = Array.isArray(item.loc)
            ? item.loc.filter((x: unknown) => x !== "body").join(".")
            : "";
          return loc ? `${loc}: ${item.msg}` : item.msg;
        }
        try {
          const s = JSON.stringify(item);
          return s === "{}" ? "" : s;
        } catch {
          return "";
        }
      })
      .filter(Boolean)
      .join(getLang() === "en" ? "; " : "；");
  }
  if (detail && typeof detail === "object") {
    const o = detail as any;
    if (typeof o.message === "string") return o.message;
    if (typeof o.msg === "string") return o.msg;
    try {
      const s = JSON.stringify(detail);
      return s === "{}" ? "" : s;
    } catch {
      return "";
    }
  }
  return "";
}

/** 对外可达的 API 基地址：优先构建期 VITE_API_BASE_URL，否则当前页面同源（nginx/vite 代理 /api）。 */
export function apiBaseUrl(): string {
  const configured = import.meta.env.VITE_API_BASE_URL?.trim();
  return configured ? configured.replace(/\/+$/, "") : window.location.origin;
}

export function goLogin() {
  if (window.VEGA_HASH_ROUTER) location.hash = "#/login";
  else location.assign("/login");
}

/** 通知 App 重估登录态（token 不是 React state，得靠事件触发重渲染）。 */
export const AUTH_EVENT = "vega-auth";
export const pingAuth = () => window.dispatchEvent(new Event(AUTH_EVENT));

/** 请求结果 → 表情球反馈（情绪 ID 对照见 ball.ts / grok-ball README）。 */
function flashHttp(status: number) {
  if (status === 401 || status === 403) flashBall("38", 2600);
  else if (status === 404) flashBall("11", 2200);
  else if (status === 422) flashBall("20", 2200);
  else if (status === 400 || status === 409) flashBall("18", 2200);
  else if (status >= 500) flashBall("21", 2600);
  else flashBall("34", 2200);
}

export async function api<T = any>(path: string, opts: ApiOptions = {}): Promise<T> {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, signal, ...init } = opts;
  const headers: Record<string, string> = { ...(init.headers as any) };
  if (token.get()) headers["Authorization"] = `Bearer ${token.get()}`;
  if (init.body && !(init.body instanceof FormData)) headers["Content-Type"] = "application/json";

  const ctrl = new AbortController();
  let timedOut = false;
  let timer: number | undefined;
  if (timeoutMs > 0) {
    timer = window.setTimeout(() => {
      timedOut = true;
      ctrl.abort();
    }, timeoutMs);
  }
  const onAbort = () => ctrl.abort();
  if (signal) {
    if (signal.aborted) ctrl.abort();
    else signal.addEventListener("abort", onAbort, { once: true });
  }

  try {
    let r: Response;
    try {
      r = await fetch(path, { ...init, headers, signal: ctrl.signal });
    } catch (e) {
      if (timedOut) {
        flashBall("17", 2600); // 超时：慌张
        throw new ApiError(0, i18n.t("common.timeout"), "timeout");
      }
      if (signal?.aborted) throw e; // 调用方主动取消：原样抛出
      flashBall("17", 2600); // 网络层失败：慌张
      throw new ApiError(0, i18n.t("common.networkError"), "network");
    }
    if (r.status === 401 && !path.startsWith("/api/auth/login")) {
      flashBall("38", 2600);
      token.clear();
      goLogin();
      throw new ApiError(401, i18n.t("errors.notLoggedIn"), "http");
    }
    if (!r.ok) {
      flashHttp(r.status);
      let msg = `HTTP ${r.status}`;
      try {
        const d = await r.json();
        msg = detailText(d?.detail) || detailText(d?.message) || msg;
      } catch {
        /* 非 JSON 错误响应：保留 HTTP 状态码 */
      }
      throw new ApiError(r.status, msg, "http");
    }
    // AI 会话的 POST 是发消息，后续状态由 SSE 驱动，别让「开心」盖住「思考中」
    const method = (init.method || "GET").toUpperCase();
    if (!path.includes("/plan/")) {
      if (method === "POST") flashBall("10", 1800); // 新建/提交：开心
      else if (method !== "GET" && method !== "HEAD") flashBall("19", 1800); // 修改/删除：满意
    }
    if (r.status === 204) return undefined as T;
    try {
      return (await r.json()) as T;
    } catch (e) {
      if (timedOut) throw new ApiError(0, i18n.t("common.timeout"), "timeout");
      throw e;
    }
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
  }
}

/** 带鉴权的文件下载：fetch 成 blob 后触发浏览器保存，避免裸链接丢 Authorization。 */
export async function downloadApiFile(path: string, fallbackName: string): Promise<void> {
  const headers: Record<string, string> = {};
  if (token.get()) headers["Authorization"] = `Bearer ${token.get()}`;
  let r: Response;
  try {
    r = await fetch(path, { headers });
  } catch {
    throw new ApiError(0, i18n.t("common.networkError"), "network");
  }
  if (r.status === 401) {
    token.clear();
    goLogin();
    throw new ApiError(401, i18n.t("errors.notLoggedIn"), "http");
  }
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try {
      const d = await r.json();
      msg = detailText(d?.detail) || detailText(d?.message) || msg;
    } catch {
      /* 非 JSON 错误体 */
    }
    throw new ApiError(r.status, msg, "http");
  }
  const blob = await r.blob();
  let filename = fallbackName;
  const cd = r.headers.get("content-disposition") || "";
  const utf = cd.match(/filename\*=UTF-8''([^;]+)/i);
  const plain = cd.match(/filename="?([^";]+)"?/i);
  if (utf?.[1]) {
    try {
      filename = decodeURIComponent(utf[1]);
    } catch {
      /* 保留 fallback */
    }
  } else if (plain?.[1]) {
    filename = plain[1];
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

export const isAdmin = () => localStorage.getItem("vega_admin") === "1";

export async function login(username: string, password: string) {
  const d = await api<any>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
  token.set(d.token);
  localStorage.setItem("vega_admin", d.is_admin ? "1" : "0");
  localStorage.setItem("vega_me", String(d.person_id));
  localStorage.setItem("vega_user", username);
  pingAuth();
  return d;
}
