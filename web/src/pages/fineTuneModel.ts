/** 人工调整页纯逻辑：标注芯片文案、预览配置校验与测试摘要格式化（node --test 覆盖）。 */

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

/** 批注所属页面 route：优先 annotation.route，其次从 url 还原（hash 路由取 #/...）。 */
export function annotationRoute(a: FineTuneAnnotation): string {
  if (a.route) return a.route;
  const url = a.url || "";
  if (!url) return "";
  try {
    const u = new URL(url);
    if (u.hash === "#/" || u.hash === "#") return "/";
    if (u.hash.startsWith("#/")) return u.hash;
    return u.pathname + u.search;
  } catch {
    return "";
  }
}

/** 把用户输入的路径/URL 归一成可发给预览页的相对 route；非法返回 null。 */
export function normalizeRouteInput(raw: string): string | null {
  const s = (raw || "").trim();
  if (!s) return null;
  if (s === "/") return "/";
  if (s.startsWith("#/")) return /[\\\s]/.test(s) ? null : s;
  if (s.startsWith("/")) return s.startsWith("//") || /[\\\s]/.test(s) ? null : s;
  try {
    const u = new URL(s);
    if (u.protocol !== "http:" && u.protocol !== "https:") return null;
    if (u.hash === "#/" || u.hash === "#") return "/";
    if (u.hash.startsWith("#/")) return u.hash;
    return u.pathname + u.search;
  } catch {
    return null;
  }
}

/** 批注芯片上的一句话：页引用取 route，元素取 tag/文本/selector，接口取 method + path；带页面时前缀 route。 */
export function annotationChipLabel(a: FineTuneAnnotation): string {
  const route = annotationRoute(a);
  const note = (a.note || "").trim();
  if (a.kind === "page") {
    const base = `页面 ${route || a.url || ""}`.trim();
    return note ? `${base} · ${note.slice(0, 24)}` : base;
  }
  if (a.kind === "api" || a.method || a.path) {
    const m = (a.method || "GET").toUpperCase();
    const path = a.path || "";
    return `${m} ${path}`.trim();
  }
  const what = a.text ? `「${a.text.slice(0, 18)}」` : a.tag || a.selector || "元素";
  const base = note ? `${what} · ${note.slice(0, 24)}` : what;
  return route ? `${route} · ${base}` : base;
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

/** 当前系统选择：优先沿用持久化且仍在线程分支里的 system_id，否则回退第一个系统。 */
export function resolveActiveSystem(systemIds: number[], stored: unknown): number | null {
  if (!systemIds.length) return null;
  const n = typeof stored === "number" ? stored : Number(stored);
  return Number.isFinite(n) && systemIds.includes(n) ? n : systemIds[0];
}

/** 预览 iframe 只在 preview 真正 running 且有 URL 时渲染；starting/failed 走状态面板。 */
export function shouldShowPreviewFrame(status: string | null | undefined, url: string): boolean {
  return status === "running" && !!url;
}

export type PreviewPresetGroup = "responsive" | "desktop" | "tablet" | "mobile";
export type PreviewPreset = {
  id: string;
  group: PreviewPresetGroup;
  width: number;
  height: number;
};

/** 预览分辨率预设：responsive 铺满容器；其余为固定视口尺寸（宽×高），用于设备视口模拟。 */
export const PREVIEW_PRESETS: PreviewPreset[] = [
  { id: "responsive", group: "responsive", width: 0, height: 0 },
  { id: "desktop-1440", group: "desktop", width: 1440, height: 900 },
  { id: "desktop-1280", group: "desktop", width: 1280, height: 800 },
  { id: "tablet-820", group: "tablet", width: 820, height: 1180 },
  { id: "tablet-768", group: "tablet", width: 768, height: 1024 },
  { id: "mobile-390", group: "mobile", width: 390, height: 844 },
  { id: "mobile-375", group: "mobile", width: 375, height: 812 },
];

export const PREVIEW_PRESET_GROUPS: PreviewPresetGroup[] = [
  "responsive",
  "desktop",
  "tablet",
  "mobile",
];

/** 持久化的预设 id 不存在/非法时回退到响应式。 */
export function resolvePreviewPreset(stored: unknown): PreviewPreset {
  const id = typeof stored === "string" ? stored : "";
  return PREVIEW_PRESETS.find((p) => p.id === id) || PREVIEW_PRESETS[0];
}

export function presetsInGroup(group: PreviewPresetGroup): PreviewPreset[] {
  return PREVIEW_PRESETS.filter((p) => p.group === group);
}

export function defaultPresetForGroup(group: PreviewPresetGroup): PreviewPreset {
  return presetsInGroup(group)[0] || PREVIEW_PRESETS[0];
}

/** 固定尺寸等比缩小到容器内（不放大），响应式/容器未就绪时返回 1。 */
export function computePreviewScale(
  containerW: number,
  containerH: number,
  width: number,
  height: number,
  padding = 16,
): number {
  if (!width || !height || containerW <= 0 || containerH <= 0) return 1;
  const availW = Math.max(1, containerW - padding * 2);
  const availH = Math.max(1, containerH - padding * 2);
  return Math.min(1, availW / width, availH / height);
}

export const SPLIT_MIN_PCT = 25;
export const SPLIT_MAX_PCT = 75;
export const SPLIT_DEFAULT_PCT = 58;

/** 左右分栏里左侧（预览）百分比，限制在 25%–75% 防止拖没。 */
export function clampSplitPct(value: number): number {
  if (!Number.isFinite(value)) return SPLIT_DEFAULT_PCT;
  return Math.min(SPLIT_MAX_PCT, Math.max(SPLIT_MIN_PCT, value));
}

export function parseStoredSplit(raw: unknown): number {
  if (raw === null || raw === undefined || raw === "") return SPLIT_DEFAULT_PCT;
  const n = typeof raw === "number" ? raw : Number(raw);
  return Number.isFinite(n) ? clampSplitPct(n) : SPLIT_DEFAULT_PCT;
}

export type AnnotationGroup = {
  route: string;
  items: { annotation: FineTuneAnnotation; index: number }[];
};

/** 草稿批注按所属页面 route 分组（保留原始下标以便单条删除）。 */
export function groupAnnotationsByRoute(annotations: FineTuneAnnotation[]): AnnotationGroup[] {
  const groups: AnnotationGroup[] = [];
  const byRoute = new Map<string, AnnotationGroup>();
  annotations.forEach((annotation, index) => {
    const route = annotationRoute(annotation);
    let g = byRoute.get(route);
    if (!g) {
      g = { route, items: [] };
      byRoute.set(route, g);
      groups.push(g);
    }
    g.items.push({ annotation, index });
  });
  return groups;
}
