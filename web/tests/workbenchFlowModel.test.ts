import test from "node:test";
import assert from "node:assert/strict";
import {
  reqStages,
  stageCards,
  stageCut,
  stageLinks,
  taskStage,
  type Req,
  type Task,
} from "../src/pages/workbenchFlowModel.ts";

function makeMr(over: Partial<Task["mr"] & {}> = {}): NonNullable<Task["mr"]> {
  return {
    verdict: "pending",
    gate: "",
    pipeline_url: null,
    flow_state: "opened",
    target_branch: "main",
    summary: null,
    issues: 0,
    error: null,
    created_at: null,
    updated_at: null,
    ...over,
  };
}

function makeTask(id: number, over: Partial<Task> = {}): Task {
  return {
    id,
    code: `TASK-${id}`,
    title: `任务 ${id}`,
    scope: null,
    status: "mr_created",
    branch: null,
    runner_name: "mac-docker",
    mr_iid: 60 + id,
    mr_url: null,
    error: null,
    outcome: null,
    created_at: null,
    updated_at: null,
    agents: null,
    mr: makeMr(),
    can_open: true,
    rework_round: 0,
    ...over,
  };
}

function makeReq(tasks: Task[], over: Partial<Req> = {}): Req {
  return {
    id: 5,
    code: "REQ-APP-002",
    title: "缓存中心",
    req_type: "requirement",
    status: "confirmed",
    can_open: true,
    claimant_name: "张三",
    created_at: null,
    system_id: 1,
    system_name: "repo",
    group_id: 1,
    doc_final: true,
    plan_final: true,
    doc: null,
    plan: null,
    plan_egm: false,
    review_on: true,
    merge_on: true,
    owners: [],
    doc_agent: null,
    plan_agent: null,
    deploy_on: true,
    deploy: null,
    tasks,
    ...over,
  };
}

test("两个任务进入代码评审后，Agent 开发列仍保留 2 张任务卡", () => {
  const tasks = [makeTask(1), makeTask(2)];
  const r = makeReq(tasks);
  assert.equal(taskStage(tasks[0], r), "review");
  assert.equal(taskStage(tasks[1], r), "review");

  const cards = stageCards(tasks, r);
  assert.deepEqual(cards.dev?.map((t) => t.id), [1, 2]);
  assert.deepEqual(cards.review?.map((t) => t.id), [1, 2]);
  assert.equal(cards.ci, undefined);
});

test("一个任务还在开发、一个在评审时，只给已推进的任务生成跨列连线", () => {
  const tasks = [makeTask(1), makeTask(2, { status: "running", mr_iid: null, mr: null })];
  const r = makeReq(tasks);
  const cards = stageCards(tasks, r);
  assert.deepEqual(cards.dev?.map((t) => t.id), [1, 2]);
  assert.deepEqual(cards.review?.map((t) => t.id), [1]);

  const links = stageLinks(
    { cards: cards.dev!, state: "ok" },
    { cards: cards.review!, state: "live" },
  );
  assert.equal(links.length, 1);
  assert.equal(links[0].taskId, 1);
  assert.equal(links[0].fromCard, true);
  assert.equal(links[0].toCard, true);
});

test("两张任务卡一一对应生成 2 条连线，不交叉且不重复", () => {
  const tasks = [makeTask(1), makeTask(2)];
  const r = makeReq(tasks);
  const cards = stageCards(tasks, r);
  const links = stageLinks(
    { cards: cards.dev!, state: "ok" },
    { cards: cards.review!, state: "live" },
  );
  assert.deepEqual(links.map((l) => l.taskId), [1, 2]);
  assert.ok(links.every((l) => l.fromCard && l.toCard && l.state === "live"));

  const fanin = stageLinks(
    { cards: cards.review!, state: "live" },
    { cards: [], state: "ok" },
  );
  assert.equal(fanin.length, 2);
  assert.ok(fanin.every((l) => l.fromCard && !l.toCard));
});

test("未上线需求的部署事件不点亮部署节点，尾段不显示、连线不跨空阶段", () => {
  const tasks = [makeTask(1), makeTask(2)];
  const r = makeReq(tasks, {
    deploy: { environment: "test", sha: "old12345", at: "2026-12-17T08:00:00+00:00" },
  });
  const stages = reqStages(r);
  assert.equal(stages.find((s) => s.key === "deploy")?.state, "idle");
  const cut = stageCut(r, tasks, stages);
  assert.deepEqual(
    stages.slice(0, cut + 1).map((s) => s.key),
    ["doc", "plan", "dev", "review"],
  );
});

test("已上线需求命中部署后 deploy 亮 ok，中间空阶段保留保证连线连续", () => {
  const tasks = [makeTask(1), makeTask(2)];
  const r = makeReq(tasks, {
    status: "online",
    deploy: { environment: "test", sha: "new12345", at: "2026-12-18T08:00:00+00:00" },
  });
  const stages = reqStages(r);
  assert.equal(stages.find((s) => s.key === "deploy")?.state, "ok");
  const cut = stageCut(r, tasks, stages);
  const visible = stages.slice(0, cut + 1).map((s) => s.key);
  assert.deepEqual(visible, ["doc", "plan", "dev", "review", "ci", "merge", "deploy"]);
});
