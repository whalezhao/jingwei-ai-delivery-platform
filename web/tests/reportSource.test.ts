import test from "node:test";
import assert from "node:assert/strict";
import { loadBatchReport } from "../src/pages/qa/reportSource.ts";

const report = { version: 2, kind: "batch" } as any;

function fakeGet(table: Record<string, any>) {
  const paths: string[] = [];
  const get = async <T>(path: string): Promise<T> => {
    paths.push(path);
    if (!(path in table)) throw new Error("404");
    return table[path];
  };
  return { get, paths };
}

test("uses batch report-assets when aggregated report is available", async () => {
  const { get, paths } = fakeGet({
    "/api/batches/b1/report-structured": { available: true, data: report, fallback_run_id: null },
  });
  const src = await loadBatchReport("b1", get, "http://qa");
  assert.equal(src?.report, report);
  assert.equal(
    src?.assetUrl("screenshots/a.jpeg"),
    "http://qa/api/batches/b1/report-assets/screenshots/a.jpeg",
  );
  assert.deepEqual(paths, ["/api/batches/b1/report-structured"]);
});

test("falls back to the single run report when batch aggregation is missing", async () => {
  const { get, paths } = fakeGet({
    "/api/batches/b1/report-structured": { available: false, data: null, fallback_run_id: "r1" },
    "/api/runs/r1/report-structured": { available: true, data: report },
  });
  const src = await loadBatchReport("b1", get, "");
  assert.equal(src?.report, report);
  assert.equal(src?.assetUrl("screenshots/a.jpeg"), "/reports/r1/markdown/screenshots/a.jpeg");
  assert.deepEqual(paths, ["/api/batches/b1/report-structured", "/api/runs/r1/report-structured"]);
});

test("returns null when no report exists anywhere", async () => {
  const { get } = fakeGet({
    "/api/batches/b1/report-structured": { available: false, data: null, fallback_run_id: null },
  });
  assert.equal(await loadBatchReport("b1", get), null);
});

test("returns null when fallback run report is missing or request fails", async () => {
  const { get } = fakeGet({
    "/api/batches/b1/report-structured": { available: false, data: null, fallback_run_id: "r1" },
  });
  assert.equal(await loadBatchReport("b1", get), null);

  const failing = async () => {
    throw new Error("500");
  };
  assert.equal(await loadBatchReport("b1", failing), null);
});
