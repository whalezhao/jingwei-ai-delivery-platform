import test from "node:test";
import assert from "node:assert/strict";
import { fillDays, iso, normalizeStats, range, type Day } from "../src/pages/codeStatsModel.ts";

test("normalizeStats 拒绝非对象响应，避免统计页读到 null/字符串后渲染抛错", () => {
  for (const bad of [null, undefined, "", "oops", 123, [], true]) {
    assert.equal(normalizeStats(bad), null);
  }
});

test("normalizeStats 补齐缺失字段、过滤坏行、未知类型回落为空值", () => {
  const stats = normalizeStats({
    start: "2026-12-01",
    end: "2026-12-02",
    totals: { commits: "3", additions: null },
    people: [
      null,
      "bad",
      { person_id: "5", name: "张三", matched: true, commits: 2, additions: "7", deletions: null },
      { name: null, matched: false, commits: "NaN" },
    ],
    systems: [null, { system_id: "7", path: null, commits: 4 }, { path: "无 id" }],
    hot_files: [null, { system_id: 3, path: "a.ts", commits: 1, additions: 2 }],
    daily: [null, { date: "2026-12-01", commits: 5, additions: null }, { commits: 1 }],
  });
  assert.ok(stats);
  assert.equal(stats.start, "2026-12-01");
  assert.equal(stats.end, "2026-12-02");
  assert.deepEqual(stats.totals, { commits: 3, additions: 0, deletions: 0, people: 0, systems: 0 });
  assert.equal(stats.people.length, 2);
  assert.deepEqual(stats.people[0], {
    person_id: 5,
    name: "张三",
    matched: true,
    commits: 2,
    additions: 7,
    deletions: 0,
  });
  assert.deepEqual(stats.people[1], {
    person_id: null,
    name: "",
    matched: false,
    commits: 0,
    additions: 0,
    deletions: 0,
  });
  assert.equal(stats.systems.length, 2);
  assert.equal(stats.systems[0].path, "7");
  assert.equal(stats.systems[1].path, "无 id");
  assert.equal(stats.hot_files.length, 1);
  assert.equal(stats.hot_files[0].system, "3");
  assert.deepEqual(stats.daily, [{ date: "2026-12-01", commits: 5, additions: 0, deletions: 0 }]);
});

test("normalizeStats 对全空对象返回可安全渲染的空统计", () => {
  const stats = normalizeStats({});
  assert.ok(stats);
  assert.equal(stats.start, "");
  assert.equal(stats.end, "");
  assert.deepEqual(stats.totals, { commits: 0, additions: 0, deletions: 0, people: 0, systems: 0 });
  assert.deepEqual(stats.people, []);
  assert.deepEqual(stats.systems, []);
  assert.deepEqual(stats.hot_files, []);
  assert.deepEqual(stats.daily, []);
  assert.deepEqual(fillDays(stats.start, stats.end, stats.daily), []);
});

test("fillDays 补齐区间空日、修正坏数值，并隔离无效区间/超长区间", () => {
  const daily: Day[] = [
    { date: "2026-12-02", commits: 3, additions: 10, deletions: 2 },
    { date: "2026-12-01", commits: 1, additions: 4, deletions: NaN },
  ];
  const days = fillDays("2026-11-30", "2026-12-02", daily);
  assert.deepEqual(days, [
    { date: "2026-11-30", commits: 0, additions: 0, deletions: 0 },
    { date: "2026-12-01", commits: 1, additions: 4, deletions: 0 },
    { date: "2026-12-02", commits: 3, additions: 10, deletions: 2 },
  ]);
  assert.deepEqual(fillDays("bad", "worse", daily), []);
  assert.equal(fillDays("2026-01-01", "2026-12-31", []).length, 62);
});

test("iso 与 range 对未知区间类型回落到今天", () => {
  assert.equal(iso(new Date(2026, 11, 22)), "2026-12-22");
  const [start, end] = range("unknown");
  assert.match(start, /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(start, end);
  const [ys, ye] = range("yesterday");
  assert.match(ys, /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(ys, ye);
});
