import test from "node:test";
import assert from "node:assert/strict";
import {
  annotationChipLabel,
  apiAnnotationSummary,
  formatTestSummary,
  openApiEndpoints,
  parseHeaderLines,
  parsePreviewConfig,
  parseQueryInput,
  truncateText,
  validateAnnotation,
  validateApiPath,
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

test("validateAnnotation requires note and api path", () => {
  assert.equal(validateAnnotation({ kind: "element", selector: "a" }), "annotationNoteRequired");
  assert.equal(
    validateAnnotation({ kind: "api", method: "GET", path: "/x", note: "缺字段" }),
    null,
  );
  assert.equal(
    validateAnnotation({ kind: "api", method: "GET", path: "", note: "x" }),
    "apiPathRequired",
  );
});

test("validateApiPath blocks absolute and protocol-relative URLs", () => {
  assert.equal(validateApiPath("/api/x"), null);
  assert.equal(validateApiPath(""), "apiPathRequired");
  assert.equal(validateApiPath("api/x"), "apiPathMustStartSlash");
  assert.equal(validateApiPath("//evil.com/x"), "apiPathMustBeRelative");
  assert.equal(validateApiPath("/x?u=http://evil.com"), "apiPathMustBeRelative");
});

test("parseHeaderLines parses valid lines and rejects malformed", () => {
  const ok = parseHeaderLines("X-A: 1\n# comment\n\nContent-Type: application/json");
  assert.equal(ok.error, null);
  assert.deepEqual(ok.headers, { "X-A": "1", "Content-Type": "application/json" });
  const bad = parseHeaderLines("no-colon-line");
  assert.ok(bad.error);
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

test("truncateText and parseQueryInput", () => {
  assert.deepEqual(truncateText("abc", 10), { text: "abc", truncated: false });
  const t = truncateText("abcdefghij", 3);
  assert.equal(t.truncated, true);
  assert.ok(t.text.startsWith("abc"));
  assert.deepEqual(parseQueryInput(""), { value: null, error: null });
  assert.deepEqual(parseQueryInput("?month=2026-12"), { value: "month=2026-12", error: null });
  assert.deepEqual(parseQueryInput('{"a":"1"}'), { value: { a: "1" }, error: null });
  assert.ok(parseQueryInput("{bad").error);
});

test("apiAnnotationSummary and openApiEndpoints", () => {
  assert.equal(
    apiAnnotationSummary({ status: 200, expected: "totalAmount", actual: "{}" }),
    "HTTP 200 · 期望：totalAmount · 实际：{}",
  );
  const eps = openApiEndpoints({
    paths: {
      "/api/report/summary": { get: {}, post: {} },
      "/health": { get: {} },
      "/x": { parameters: [] },
    },
  });
  assert.deepEqual(eps, [
    { method: "GET", path: "/api/report/summary" },
    { method: "POST", path: "/api/report/summary" },
    { method: "GET", path: "/health" },
  ]);
});
