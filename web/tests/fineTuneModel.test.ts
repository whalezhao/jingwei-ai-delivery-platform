import test from "node:test";
import assert from "node:assert/strict";
import {
  annotationChipLabel,
  annotationRoute,
  formatTestSummary,
  normalizeRouteInput,
  parsePreviewConfig,
  resolveActiveSystem,
  shouldShowPreviewFrame,
} from "../src/pages/fineTuneModel.ts";

test("annotationChipLabel distinguishes element and api annotations", () => {
  assert.equal(
    annotationChipLabel({ kind: "element", text: "新增按钮", note: "放到标题右侧" }),
    "「新增按钮」 · 放到标题右侧",
  );
  assert.equal(annotationChipLabel({ kind: "element", selector: "button.add" }), "button.add");
  assert.equal(
    annotationChipLabel({ kind: "api", method: "post", path: "/api/report/summary" }),
    "POST /api/report/summary",
  );
});

test("annotationChipLabel prefixes route and renders page references", () => {
  assert.equal(
    annotationChipLabel({ kind: "element", route: "#/operation-log", text: "筛选" }),
    "#/operation-log · 「筛选」",
  );
  assert.equal(
    annotationChipLabel({ kind: "page", route: "#/operation-log" }),
    "页面 #/operation-log",
  );
  assert.equal(
    annotationChipLabel({ kind: "page", route: "/list", note: "列表页" }),
    "页面 /list · 列表页",
  );
  // 无 route 的旧批注从 url 还原
  assert.equal(
    annotationChipLabel({ kind: "element", url: "http://127.0.0.1:18100/#/detail", tag: "div" }),
    "#/detail · div",
  );
});

test("annotationRoute prefers route and falls back to hash/path from url", () => {
  assert.equal(annotationRoute({ route: "#/a", url: "http://x/#/b" }), "#/a");
  assert.equal(
    annotationRoute({ url: "http://127.0.0.1:18100/#/operation-log" }),
    "#/operation-log",
  );
  assert.equal(annotationRoute({ url: "http://127.0.0.1:18100/#/" }), "/");
  assert.equal(annotationRoute({ url: "http://127.0.0.1:18100/list?page=2" }), "/list?page=2");
  assert.equal(annotationRoute({}), "");
});

test("normalizeRouteInput accepts relative routes and same-origin URLs", () => {
  assert.equal(normalizeRouteInput("/"), "/");
  assert.equal(normalizeRouteInput(" #/operation-log "), "#/operation-log");
  assert.equal(normalizeRouteInput("/operation-log?a=1"), "/operation-log?a=1");
  assert.equal(normalizeRouteInput("http://127.0.0.1:18100/#/operation-log"), "#/operation-log");
  assert.equal(normalizeRouteInput("https://example.com/list?x=1"), "/list?x=1");
  assert.equal(normalizeRouteInput(""), null);
  assert.equal(normalizeRouteInput("//evil.com/x"), null);
  assert.equal(normalizeRouteInput("/a b"), null);
  assert.equal(normalizeRouteInput("#/a\\b"), null);
  assert.equal(normalizeRouteInput("javascript:alert(1)"), null);
});

test("parsePreviewConfig validates JSON object or empty", () => {
  assert.deepEqual(parsePreviewConfig(""), { ok: true, value: null });
  assert.deepEqual(parsePreviewConfig("  "), { ok: true, value: null });
  const ok = parsePreviewConfig(
    '{"frontend":{"cmd":"pnpm dev","port":5173},"test_cmd":"pnpm test"}',
  );
  assert.equal(ok.ok, true);
  assert.equal((ok as any).value.frontend.port, 5173);
  assert.deepEqual(parsePreviewConfig("[1,2]"), { ok: false, error: "previewConfigMustBeObject" });
  assert.deepEqual(parsePreviewConfig("{bad"), { ok: false, error: "previewConfigInvalidJson" });
});

test("parsePreviewConfig validates login-state headers and cookies", () => {
  const ok = parsePreviewConfig(
    JSON.stringify({
      frontend: {
        cmd: "pnpm dev",
        port: 5173,
        headers: { Authorization: "Bearer tok", "X-Token": "x" },
        cookies: "SESSION=abc; theme=dark",
      },
      backend: { cookies: { SID: "b" } },
    }),
  );
  assert.equal(ok.ok, true);
  assert.deepEqual(parsePreviewConfig('{"frontend":{"headers":{"Authorization":"Bearer t"}}}'), {
    ok: true,
    value: { frontend: { headers: { Authorization: "Bearer t" } } },
  });
  const bad = (section: unknown) =>
    parsePreviewConfig(JSON.stringify({ frontend: section })).ok === false
      ? (parsePreviewConfig(JSON.stringify({ frontend: section })) as { error: string }).error
      : null;
  assert.equal(bad("nope"), "previewConfigSectionMustBeObject");
  assert.equal(bad({ headers: ["X"] }), "previewConfigHeadersInvalid");
  assert.equal(bad({ headers: { "Bad Name": "x" } }), "previewConfigHeadersInvalid");
  assert.equal(bad({ headers: { Authorization: 123 } }), "previewConfigHeadersInvalid");
  assert.equal(bad({ headers: { Host: "evil" } }), "previewConfigHeaderNotAllowed");
  assert.equal(bad({ headers: { "X-Forwarded-Host": "evil" } }), "previewConfigHeaderNotAllowed");
  assert.equal(bad({ headers: { Cookie: "a=1" } }), "previewConfigHeaderNotAllowed");
  assert.equal(bad({ cookies: 42 }), "previewConfigCookiesInvalid");
  assert.equal(bad({ cookies: { SID: 1 } }), "previewConfigCookiesInvalid");
  assert.equal(bad({ cookies: { SID: "a;b" } }), "previewConfigCookiesInvalid");
  assert.equal(bad({ cookies: "no-equals" }), "previewConfigCookiesInvalid");
});

test("formatTestSummary renders pass/fail/unconfigured", () => {
  assert.equal(formatTestSummary(null), "");
  assert.equal(formatTestSummary({ cmd: "pytest", ok: true, elapsed_s: 3 }), "✓ pytest (3s)");
  assert.equal(formatTestSummary({ cmd: "pytest", ok: false, exit_code: 1 }), "✗ pytest (exit 1)");
  assert.equal(formatTestSummary({ cmd: "pytest", ok: null }), "· pytest");
});

test("resolveActiveSystem keeps valid persisted system and falls back to first", () => {
  assert.equal(resolveActiveSystem([], 36), null);
  assert.equal(resolveActiveSystem([11, 36], 36), 36);
  assert.equal(resolveActiveSystem([11, 36], "11"), 11);
  assert.equal(resolveActiveSystem([11, 36], 99), 11);
  assert.equal(resolveActiveSystem([11, 36], null), 11);
  assert.equal(resolveActiveSystem([11, 36], "bad"), 11);
});

test("shouldShowPreviewFrame only renders iframe when preview is running with url", () => {
  assert.equal(shouldShowPreviewFrame("running", "http://127.0.0.1:18200/?x=1"), true);
  assert.equal(shouldShowPreviewFrame("starting", "http://127.0.0.1:18200/?x=1"), false);
  assert.equal(shouldShowPreviewFrame("failed", "http://127.0.0.1:18200/?x=1"), false);
  assert.equal(shouldShowPreviewFrame("running", ""), false);
  assert.equal(shouldShowPreviewFrame(null, "http://x"), false);
});
