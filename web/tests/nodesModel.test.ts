import test from "node:test";
import assert from "node:assert/strict";
import { groupProcesses, summarizeServers, type CloudServerLike } from "../src/pages/nodesModel.ts";

test("groupProcesses folds runner_task types into plan/dev/review/other", () => {
  assert.deepEqual(
    groupProcesses({ plan_turn: 1, dev_task: 2, mr_review: 1, egm_review: 1, egm_job: 1 }),
    [
      { category: "plan", n: 1 },
      { category: "dev", n: 2 },
      { category: "review", n: 2 },
      { category: "other", n: 1 },
    ],
  );
  assert.deepEqual(groupProcesses({ dev_task: 1, unknown_future_type: 3 }), [
    { category: "dev", n: 1 },
    { category: "other", n: 3 },
  ]);
  assert.deepEqual(groupProcesses({}), []);
  assert.deepEqual(groupProcesses(undefined), []);
  assert.deepEqual(groupProcesses({ dev_task: 0 }), []);
});

test("summarizeServers counts online/total, processes on online servers, and idle servers", () => {
  const rows: CloudServerLike[] = [
    { status: "online", running_tasks: 3, running_by_type: { dev_task: 2, plan_turn: 1 } },
    { status: "online", running_tasks: 0, running_by_type: {} },
    { status: "offline", running_tasks: 2, running_by_type: { dev_task: 2 } },
  ];
  assert.deepEqual(summarizeServers(rows), {
    online: 2,
    total: 3,
    runningProcesses: 3,
    idle: 1,
  });
  assert.deepEqual(summarizeServers([]), { online: 0, total: 0, runningProcesses: 0, idle: 0 });
});
