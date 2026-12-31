/** 微调页纯逻辑：标注芯片文案、预览配置校验、接口调试头解析与测试摘要格式化（node --test 覆盖）。 */

export type FineTuneAnnotation = {
  kind?: string;
  route?: string;
  url?: string;
  selector?: string;
  xpath?: string;
  tag?: string;
  text?: string;
  outer_html?: string;
  rect?: { x: number; y: number; w: number; h: number };
  viewport?: { w: number; h: number };
  screenshot?: string;
  screenshot_data?: string;
  note?: string;
  method?: string;
  path?: string;
  request_body?: unknown;
  expected?: string;
  actual?: string;
  status?: number | null;
  log_excerpt?: string;
};

export type TestSummary = {
  cmd?: string | null;
  ok?: boolean | null;
  exit_code?: number;
  elapsed_s?: number;
  summary?: string;
  output_tail?: string;
};

/** 批注芯片上的一句话：元素取 tag/文本/selector，接口取 method + path。 */
export function annotationChipLabel(a: FineTuneAnnotation): string {
  if (a.kind === "api" || a.method || a.path) {
    const m = (a.method || "GET").toUpperCase();
    const path = a.path || "";
    return `${m} ${path}`.trim();
  }
  const what = a.text ? `「${a.text.slice(0, 18)}」` : a.tag || a.selector || "元素";
  const note = (a.note || "").trim();
  return note ? `${what} · ${note.slice(0, 24)}` : what;
}

/** 标注是否可发送：至少要有说明（元素/接口标注都以 note 交代人类意图）。 */
export function validateAnnotation(a: FineTuneAnnotation): string | null {
  if (!(a.note || "").trim()) return "annotationNoteRequired";
  if ((a.kind === "api" || a.method || a.path) && !(a.path || "").trim()) return "apiPathRequired";
  return null;
}

/** 接口调试路径校验：只允许站内相对路径，禁止绝对 URL 与协议相对地址。 */
export function validateApiPath(path: string): string | null {
  const p = (path || "").trim();
  if (!p) return "apiPathRequired";
  if (!p.startsWith("/")) return "apiPathMustStartSlash";
  if (p.startsWith("//") || p.includes("://")) return "apiPathMustBeRelative";
  return null;
}

/** 把 "Key: Value" 多行文本解析成 headers 对象（忽略空行与 # 注释）。 */
export function parseHeaderLines(text: string): { headers: Record<string, string>; error: string | null } {
  const out: Record<string, string> = {};
  for (const raw of (text || "").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const idx = line.indexOf(":");
    if (idx <= 0) return { headers: out, error: `invalidHeaderLine:${line.slice(0, 40)}` };
    const key = line.slice(0, idx).trim();
    const val = line.slice(idx + 1).trim();
    if (!key) return { headers: out, error: `invalidHeaderLine:${line.slice(0, 40)}` };
    out[key] = val;
  }
  return { headers: out, error: null };
}

export type PreviewConfigParse =
  | { ok: true; value: Record<string, unknown> | null }
  | { ok: false; error: string };

const isPlainObject = (v: unknown): v is Record<string, unknown> =>
  !!v && typeof v === "object" && !Array.isArray(v);

const HEADER_NAME_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const PROTECTED_HEADERS = new Set(["host", "cookie", "content-length"]);

/** 校验 frontend/backend 的登录态写法：headers 为字符串键值对象，cookies 为 Cookie 字符串或字符串键值对象。 */
export function validatePreviewAuth(section: unknown): string | null {
  if (section === null || section === undefined) return null;
  if (!isPlainObject(section)) return "previewConfigSectionMustBeObject";
  const headers = section.headers;
  if (headers !== undefined && headers !== null) {
    if (!isPlainObject(headers)) return "previewConfigHeadersInvalid";
    for (const [k, v] of Object.entries(headers)) {
      if (!HEADER_NAME_RE.test(k.trim())) return "previewConfigHeadersInvalid";
      const lk = k.trim().toLowerCase();
      if (PROTECTED_HEADERS.has(lk) || lk.startsWith("x-forwarded-")) {
        return "previewConfigHeaderNotAllowed";
      }
      if (typeof v !== "string" || /[\r\n]/.test(v)) return "previewConfigHeadersInvalid";
    }
  }
  const cookies = section.cookies;
  if (cookies !== undefined && cookies !== null) {
    if (typeof cookies === "string") {
      for (const part of cookies.split(";")) {
        const seg = part.trim();
        if (!seg) continue;
        const idx = seg.indexOf("=");
        if (idx <= 0 || /[\r\n]/.test(seg.slice(idx + 1))) {
          return "previewConfigCookiesInvalid";
        }
      }
    } else if (isPlainObject(cookies)) {
      for (const [k, v] of Object.entries(cookies)) {
        if (!k.trim() || /[=; \t\r\n]/.test(k)) return "previewConfigCookiesInvalid";
        if (typeof v !== "string" || /[;\r\n]/.test(v)) return "previewConfigCookiesInvalid";
      }
    } else {
      return "previewConfigCookiesInvalid";
    }
  }
  return null;
}

/** 系统管理「预览配置」文本框校验：空串 = 未配置（返回 null）；非空必须是 JSON 对象，并校验登录态字段类型。 */
export function parsePreviewConfig(text: string): PreviewConfigParse {
  const raw = (text || "").trim();
  if (!raw) return { ok: true, value: null };
  try {
    const parsed = JSON.parse(raw);
    if (parsed === null) return { ok: true, value: null };
    if (typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ok: false, error: "previewConfigMustBeObject" };
    }
    for (const kind of ["frontend", "backend"]) {
      const err = validatePreviewAuth((parsed as Record<string, unknown>)[kind]);
      if (err) return { ok: false, error: err };
    }
    return { ok: true, value: parsed as Record<string, unknown> };
  } catch {
    return { ok: false, error: "previewConfigInvalidJson" };
  }
}

/** 每轮测试摘要一行文案（用于回合卡片）：通过/失败/未配置。 */
export function formatTestSummary(ts: TestSummary | null | undefined): string {
  if (!ts) return "";
  const cmd = ts.cmd || "";
  if (ts.ok === true) return `✓ ${cmd || "test"}${ts.elapsed_s ? ` (${ts.elapsed_s}s)` : ""}`;
  if (ts.ok === false) return `✗ ${cmd || "test"} (exit ${ts.exit_code ?? "?"})`;
  return cmd ? `· ${cmd}` : "";
}

/** 响应体展示截断：超过 max 字符截断并标记。 */
export function truncateText(text: string, max = 64 * 1024): { text: string; truncated: boolean } {
  if ((text || "").length <= max) return { text: text || "", truncated: false };
  return { text: `${(text || "").slice(0, max)}\n…（已截断）`, truncated: true };
}

/** 把 form 里的 query 文本（a=1&b=2 或 JSON 对象）转成 dict/string 传给后端。 */
export function parseQueryInput(text: string): { value: Record<string, string> | string | null; error: string | null } {
  const raw = (text || "").trim();
  if (!raw) return { value: null, error: null };
  if (raw.startsWith("{")) {
    try {
      const obj = JSON.parse(raw);
      if (obj && typeof obj === "object" && !Array.isArray(obj)) {
        return { value: obj as Record<string, string>, error: null };
      }
    } catch {
      return { value: null, error: "invalidQueryJson" };
    }
    return { value: null, error: "invalidQueryJson" };
  }
  return { value: raw.replace(/^\?/, ""), error: null };
}

/** 接口标注的期望 vs 实际摘要。 */
export function apiAnnotationSummary(a: FineTuneAnnotation): string {
  const parts: string[] = [];
  if (a.status != null) parts.push(`HTTP ${a.status}`);
  if (a.expected) parts.push(`期望：${a.expected.slice(0, 60)}`);
  if (a.actual) parts.push(`实际：${a.actual.slice(0, 60)}`);
  return parts.join(" · ");
}

/** 从 OpenAPI paths 生成可选接口列表。 */
export function openApiEndpoints(doc: unknown): { method: string; path: string }[] {
  const paths = (doc as { paths?: Record<string, unknown> } | null)?.paths;
  if (!paths || typeof paths !== "object") return [];
  const out: { method: string; path: string }[] = [];
  for (const [path, methods] of Object.entries(paths)) {
    if (!methods || typeof methods !== "object") continue;
    for (const m of Object.keys(methods as Record<string, unknown>)) {
      const method = m.toUpperCase();
      if (["GET", "POST", "PUT", "PATCH", "DELETE"].includes(method)) out.push({ method, path });
    }
  }
  return out.sort((a, b) => a.path.localeCompare(b.path) || a.method.localeCompare(b.method));
}
