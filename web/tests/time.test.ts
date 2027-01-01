import test from "node:test";
import assert from "node:assert/strict";
import { fmtDur, fmtTime, parseTime, timeTitle } from "../src/lib/time.ts";
import { intersectEnvNames } from "../src/lib/qaEnvs.ts";
import { isActiveTaskStatus } from "../src/lib/qaStatus.ts";

test("parseTime treats naive datetime as UTC and keeps offsets", () => {
  assert.equal(parseTime("2026-12-23 02:00:00")?.toISOString(), "2026-12-23T02:00:00.000Z");
  assert.equal(parseTime("2026-12-23T02:00:00Z")?.toISOString(), "2026-12-23T02:00:00.000Z");
  assert.equal(parseTime("2026-12-23T10:00:00+08:00")?.toISOString(), "2026-12-23T02:00:00.000Z");
  assert.equal(parseTime("bad"), null);
  assert.equal(parseTime(null), null);
});

test("fmtTime renders local time and title carries full ISO", () => {
  const local = new Date("2026-12-23T02:00:00Z");
  const md = `${String(local.getMonth() + 1).padStart(2, "0")}-${String(local.getDate()).padStart(2, "0")} ${String(local.getHours()).padStart(2, "0")}:${String(local.getMinutes()).padStart(2, "0")}`;
  const expected =
    local.getFullYear() === new Date().getFullYear() ? md : `${local.getFullYear()}-${md}`;
  assert.equal(fmtTime("2026-12-23 02:00:00"), expected);
  // 同年不带年份、跨年带年份，不依赖运行时的当前年份
  const now = new Date().getFullYear();
  assert.equal(fmtTime(new Date(now, 11, 23, 10, 0, 0).getTime()), "12-23 10:00");
  assert.equal(fmtTime(new Date(now - 1, 11, 23, 10, 0, 0).getTime()), `${now - 1}-12-23 10:00`);
  assert.equal(timeTitle("2026-12-23 02:00:00"), "2026-12-23T02:00:00.000Z");
  assert.equal(fmtTime("not-a-date"), "—");
  assert.equal(timeTitle("not-a-date"), undefined);
});

test("fmtDur matches kit format", () => {
  assert.equal(fmtDur(null), "—");
  assert.equal(fmtDur(-1), "—");
  assert.equal(fmtDur(500), "500ms");
  assert.equal(fmtDur(12_400), "12s");
  assert.equal(fmtDur(65_000), "1m 05s");
  assert.equal(fmtDur(3_720_000), "1h 02m");
});

test("intersectEnvNames returns common non-default names", () => {
  const lists = [
    [{ name: "默认" }, { name: "staging" }, { name: "prod" }],
    [{ name: "默认" }, { name: "staging" }],
  ];
  assert.deepEqual(intersectEnvNames(lists), ["staging"]);
  assert.deepEqual(intersectEnvNames([]), []);
  assert.deepEqual(intersectEnvNames([[{ name: "默认" }]]), []);
});

test("isActiveTaskStatus covers queued/running only", () => {
  assert.equal(isActiveTaskStatus("queued"), true);
  assert.equal(isActiveTaskStatus("running"), true);
  assert.equal(isActiveTaskStatus("active"), false);
  assert.equal(isActiveTaskStatus("draft"), false);
  assert.equal(isActiveTaskStatus("completed"), false);
});
