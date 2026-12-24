import test from "node:test";
import assert from "node:assert/strict";
import { isDeepEqual } from "../src/lib/compare.ts";

test("isDeepEqual 比较嵌套对象与数组（表单 dirty 基线）", () => {
  const base = {
    name: "a",
    tags: ["x", "y"],
    nested: { ids: [1, 2], enabled: true },
  };
  assert.equal(
    isDeepEqual(base, { ...base, tags: ["x", "y"], nested: { ids: [1, 2], enabled: true } }),
    true,
  );
  assert.equal(isDeepEqual(base, { ...base, name: "b" }), false);
  assert.equal(isDeepEqual(base, { ...base, tags: ["x"] }), false);
  assert.equal(isDeepEqual(base, { ...base, nested: { ids: [1, 3], enabled: true } }), false);
  assert.equal(isDeepEqual(null, null), true);
  assert.equal(isDeepEqual(undefined, null), false);
  assert.equal(isDeepEqual(1, "1"), false);
});
