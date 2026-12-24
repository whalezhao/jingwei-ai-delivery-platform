import test from "node:test";
import assert from "node:assert/strict";
import { mergeSearchParams, positiveIntParam } from "../src/lib/searchParams.ts";

test("mergeSearchParams 保留其余参数并写回非默认值", () => {
  const prev = new URLSearchParams("group=10&project=2&q=old");
  const next = mergeSearchParams(prev, { q: "new", trigger: "manual" });
  assert.equal(next.get("group"), "10");
  assert.equal(next.get("project"), "2");
  assert.equal(next.get("q"), "new");
  assert.equal(next.get("trigger"), "manual");
  assert.equal(prev.get("q"), "old", "不得原地修改 prev");
});

test("mergeSearchParams 空值/默认值删除对应键", () => {
  const prev = new URLSearchParams("tab=history&case=abc&frame=3&requirement_id=7");
  const next = mergeSearchParams(prev, { tab: null, case: "", frame: undefined });
  assert.equal(next.has("tab"), false);
  assert.equal(next.has("case"), false);
  assert.equal(next.has("frame"), false);
  assert.equal(next.get("requirement_id"), "7");
});

test("mergeSearchParams false 删除、true 写字符串", () => {
  const next = mergeSearchParams(new URLSearchParams("a=1&b=2"), { a: false, b: true });
  assert.equal(next.has("a"), false);
  assert.equal(next.get("b"), "true");
});

test("positiveIntParam 仅接受 >=1 的整数", () => {
  const sp = new URLSearchParams("page=3&bad=0&neg=-2&float=1.5&text=x");
  assert.equal(positiveIntParam(sp, "page", 1), 3);
  assert.equal(positiveIntParam(sp, "bad", 1), 1);
  assert.equal(positiveIntParam(sp, "neg", 1), 1);
  assert.equal(positiveIntParam(sp, "float", 1), 1);
  assert.equal(positiveIntParam(sp, "text", 1), 1);
  assert.equal(positiveIntParam(sp, "missing", 1), 1);
});
