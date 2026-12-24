import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { EASE_DRAWER, EASE_IN_OUT, EASE_OUT, EASE_OUT_CSS } from "../src/lib/ease.ts";

const css = readFileSync(new URL("../src/styles/theme.css", import.meta.url), "utf8");

function cssEase(name: string): string {
  const m = css.match(new RegExp(`--ease-${name}:\\s*([^;]+);`));
  return m ? m[1].trim() : "";
}

test("theme.css 与 lib/ease.ts 的缓动曲线保持同一份定义", () => {
  assert.equal(cssEase("out"), EASE_OUT_CSS);
  assert.equal(cssEase("out"), `cubic-bezier(${EASE_OUT.join(", ")})`);
  assert.equal(cssEase("in-out"), `cubic-bezier(${EASE_IN_OUT.join(", ")})`);
  assert.equal(cssEase("drawer"), `cubic-bezier(${EASE_DRAWER.join(", ")})`);
});
