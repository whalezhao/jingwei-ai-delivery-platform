import test from "node:test";
import assert from "node:assert/strict";
import {
  flowCls,
  filterRowStageCards,
  isOldRoundRow,
  latestPlanReview,
  latestReworkRound,
  multiStageCut,
  multiStages,
  nodeKeys,
  normalizeReq,
  planReviewMode,
  planReviewState,
  reqStages,
  reqSystems,
  reworkPhase,
  rowHasStage,
  rowStageCards,
  rowSysStageCards,
  showStageSlot,
  stageCards,
  stageCut,
  stageLinks,
  sysForkKeys,
  sysStageCards,
  sysStages,
  taskBad,
  taskStage,
  visibleSystems,
  type NodeKey,
  type Req,
  type Sys,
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
    ["doc", "plan", "plan_review", "dev", "review"],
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
  assert.deepEqual(visible, ["doc", "plan", "plan_review", "dev", "review", "ci", "merge", "deploy"]);
});

function makeSys(id: number, over: Partial<Sys> = {}): Sys {
  return {
    id,
    name: `repo-${id}`,
    path: `team/repo-${id}`,
    role: id === 1 ? "primary" : "related",
    review_on: true,
    merge_on: true,
    deploy_on: true,
    owners: [],
    deploy: null,
    ...over,
  };
}

test("单仓需求回退到顶层系统字段，节点/阶段逻辑与旧输出一致", () => {
  const tasks = [makeTask(1)];
  const r = makeReq(tasks);
  assert.equal(reqSystems(r).length, 1);
  assert.equal(reqSystems(r)[0].id, 1);
  assert.deepEqual(nodeKeys(r), [
    "doc", "plan", "plan_review", "dev", "review", "ci", "merge", "deploy", "notify",
  ]);
  assert.deepEqual(reqStages(r).map((s) => s.key), nodeKeys(r));
});

test("双仓需求：任务按 system_id 分仓，评审/CI/合并子行互不串仓", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2);
  const t1 = makeTask(1, { status: "mr_created", system_id: 1 });
  const t2 = makeTask(2, { status: "running", mr_iid: null, mr: null, system_id: 2 });
  const r = makeReq([t1, t2], { systems: [s1, s2] });

  const c1 = sysStageCards([t1], r, s1);
  const c2 = sysStageCards([t2], r, s2);
  assert.deepEqual(c1.dev?.map((t) => t.id), [1]);
  assert.deepEqual(c1.review?.map((t) => t.id), [1]);
  assert.deepEqual(c2.dev?.map((t) => t.id), [2]);
  assert.equal(c2.review, undefined);

  assert.equal(sysStages(r, s1, [t1]).find((s) => s.key === "review")?.state, "live");
  assert.equal(sysStages(r, s2, [t2]).find((s) => s.key === "dev")?.state, "live");
  assert.equal(sysStages(r, s2, [t2]).find((s) => s.key === "review")?.state, "idle");
});

test("双仓需求一行在评审、一行已合并：评审行 CI/自动合并列只留空槽不渲染占位卡", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2);
  const reviewTask = makeTask(1, {
    system_id: 1,
    status: "mr_created",
    mr: makeMr({ verdict: "modify" }),
  });
  const mergedTask = makeTask(2, {
    system_id: 2,
    status: "done",
    outcome: "merged",
    mr: makeMr({ verdict: "approve", flow_state: "merged" }),
  });
  const r = makeReq([reviewTask, mergedTask], { systems: [s1, s2] });
  const stages = multiStages(r, [reviewTask, mergedTask]);
  assert.equal(stages[multiStageCut(r, [reviewTask, mergedTask], stages)]?.key, "merge");

  const reviewCards = sysStageCards([reviewTask], r, s1);
  const reviewStates = sysStages(r, s1, [reviewTask]);
  assert.deepEqual(reviewCards.dev?.map((t) => t.id), [1]);
  assert.deepEqual(reviewCards.review?.map((t) => t.id), [1]);
  assert.equal(reviewCards.ci, undefined);
  assert.equal(reviewCards.merge, undefined);
  for (const key of ["ci", "merge"] as const) {
    const state = reviewStates.find((s) => s.key === key)?.state || "idle";
    assert.equal(state, "idle");
    assert.equal(showStageSlot(key, state, reviewCards[key] || []), false);
  }
  assert.equal(showStageSlot("review", "live", reviewCards.review || []), true);

  const mergedCards = sysStageCards([mergedTask], r, s2);
  const mergedStates = sysStages(r, s2, [mergedTask]);
  for (const key of ["ci", "merge"] as const) {
    assert.equal(mergedCards[key]?.length, 1);
    assert.equal(showStageSlot(key, mergedStates.find((s) => s.key === key)?.state || "idle", mergedCards[key] || []), true);
  }
});

test("双仓部署按仓分别呈现，测试节点只出现一次且汇合在上线后", () => {
  const s1 = makeSys(1, { deploy: { environment: "prod-a", sha: "aaaa1111", at: "2026-12-18T08:00:00+00:00" } });
  const s2 = makeSys(2);
  const t1 = makeTask(1, { status: "done", outcome: "merged", system_id: 1 });
  const t2 = makeTask(2, { status: "done", outcome: "merged", system_id: 2 });
  const r = makeReq([t1, t2], { systems: [s1, s2], status: "online" });

  assert.deepEqual(sysStages(r, s1, [t1]).find((s) => s.key === "deploy")?.state, "ok");
  assert.equal(sysStages(r, s2, [t2]).find((s) => s.key === "deploy")?.state, "idle");
  const keys = nodeKeys(r);
  assert.equal(keys.filter((k) => k === "test").length, 1);
  assert.equal(keys.filter((k) => k === "deploy").length, 1);
});

test("双仓需求测试节点只有一份：QA 状态推进 cut 到共享 test，不按仓重复", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2);
  const t1 = makeTask(1, { status: "done", outcome: "merged", system_id: 1 });
  const t2 = makeTask(2, { status: "done", outcome: "merged", system_id: 2 });
  const r = makeReq([t1, t2], {
    systems: [s1, s2],
    status: "online",
    test: { status: "completed", pass_rate: 1 },
  });
  const stages = multiStages(r, [t1, t2]);
  assert.deepEqual(stages.map((s) => s.key), [
    "doc", "plan", "plan_review", "dev", "review", "ci", "merge", "deploy", "test", "notify",
  ]);
  assert.equal(stages.filter((s) => s.key === "test").length, 1);
  const cut = multiStageCut(r, [t1, t2], stages);
  assert.equal(stages[cut].key, "test");
});

test("关联仓未启用评审时只走开发/部署子行", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2, { review_on: false, merge_on: false });
  assert.deepEqual(sysForkKeys(s2), ["dev", "deploy"]);
  const t2 = makeTask(2, { status: "mr_created", system_id: 2 });
  const r = makeReq([t2], { systems: [s1, s2] });
  assert.equal(taskStage(t2, r, s2), "notify");
  assert.deepEqual(Object.keys(sysStageCards([t2], r, s2)), ["dev"]);
});

test("返工轮次展示阶段：state 为空时按本轮任务区分开发中/已完成/未派发", () => {
  const rwTask = (over: Partial<Task> = {}) =>
    makeTask(9, { rework_round: 1, mr_iid: null, mr: null, status: "running", ...over });
  const base = makeReq([makeTask(1)]);

  assert.equal(reworkPhase({ ...base, rework: { round: 1, state: "planning" } }, 1), "planning");
  assert.equal(reworkPhase({ ...base, rework: { round: 1, state: "reviewing" } }, 1), "reviewing");
  assert.equal(
    reworkPhase({ ...base, rework: { round: 1, state: null }, tasks: [rwTask()] }, 1),
    "developing",
  );
  assert.equal(
    reworkPhase(
      {
        ...base,
        rework: { round: 1, state: null },
        tasks: [rwTask({ status: "done", outcome: "merged" })],
      },
      1,
    ),
    "done",
  );
  assert.equal(reworkPhase({ ...base, rework: { round: 1, state: null } }, 1), "stopped");
  // 跳过方案评审的返工：state 为空且不显示复审中，按本轮任务判定开发中/已完成
  assert.equal(
    reworkPhase(
      {
        ...base,
        rework: { round: 2, state: null },
        tasks: [makeTask(1), makeTask(10, { rework_round: 2, status: "running" })],
      },
      2,
    ),
    "developing",
  );
  assert.equal(
    reworkPhase(
      {
        ...base,
        rework: { round: 2, state: null },
        tasks: [makeTask(1), makeTask(10, { rework_round: 2, status: "done", outcome: "merged" })],
      },
      2,
    ),
    "done",
  );
  // 人工停止（cancelled）的本轮任务不算开发中：无其他进行中任务时返工轮显示已结束
  assert.equal(
    reworkPhase(
      {
        ...base,
        rework: { round: 1, state: null },
        tasks: [rwTask({ status: "cancelled" })],
      },
      1,
    ),
    "stopped",
  );
  // 同轮既有 cancelled 又有仍在跑的任务 → 仍算开发中
  assert.equal(
    reworkPhase(
      {
        ...base,
        rework: { round: 1, state: null },
        tasks: [rwTask({ id: 9, status: "cancelled" }), rwTask({ id: 11, status: "running" })],
      },
      1,
    ),
    "developing",
  );
});

test("定稿后 4 系统只保留有任务或方案标明改动的仓，无改动仓不参与列布局", () => {
  const s1 = makeSys(1, { scope: "change", merge_on: false, deploy_on: false });
  const s2 = makeSys(2, { scope: "no_change", deploy_on: true });
  const s3 = makeSys(3, { scope: "change", merge_on: false, deploy_on: false });
  const s4 = makeSys(4, { scope: "no_change", deploy_on: true });
  const t1 = makeTask(1, { system_id: 1 });
  const t3 = makeTask(3, { system_id: 3 });
  const r = makeReq([t1, t3], { systems: [s1, s2, s3, s4] });

  assert.deepEqual(visibleSystems(r).map((s) => s.id), [1, 3]);
  // 隐藏仓开启的 merge/deploy 不再撑出阶段列
  assert.deepEqual(nodeKeys(r), ["doc", "plan", "plan_review", "dev", "review", "ci", "notify"]);
  assert.deepEqual(multiStages(r, [t1, t3]).map((s) => s.key), nodeKeys(r));

  // 方案标为 change 但本轮还没任务的仓仍可见；返工行只留本轮有任务的仓
  assert.deepEqual(visibleSystems(makeReq([t1], { systems: [s1, s2, s3, s4] })).map((s) => s.id), [1, 3]);
  assert.deepEqual(visibleSystems(r, [t3], true).map((s) => s.id), [3]);
});

test("定稿前没有任务时保留全部关联仓展示", () => {
  const systems = [1, 2, 3, 4].map((id) => makeSys(id));
  assert.deepEqual(
    visibleSystems(makeReq([], { plan_final: false, systems })).map((s) => s.id),
    [1, 2, 3, 4],
  );
});

test("方案评审节点：无评审/运行中/通过/有阻塞/未完成的状态与最新记录选择", () => {
  const base = makeReq([makeTask(1)]);
  assert.equal(planReviewState(base), "idle");
  assert.equal(latestPlanReview(base), null);

  const review = (over: Record<string, unknown>) => ({
    id: 1,
    plan_version_id: 10,
    version: 1,
    status: "done",
    blockers: 0,
    mode: "light",
    created_at: null,
    ...over,
  });
  const withReviews = (list: any[]) => ({ ...base, plan_reviews: list });

  assert.equal(planReviewState(withReviews([review({ status: "running" })])), "live");
  assert.equal(planReviewState(withReviews([review({})])), "ok");
  assert.equal(planReviewState(withReviews([review({ blockers: 2 })])), "bad");
  assert.equal(planReviewState(withReviews([review({ status: "incomplete" })])), "idle");
  assert.equal(planReviewState(withReviews([review({ status: "failed" })])), "bad");

  // 最新按 id 最大取值，不依赖返回顺序；mode 缺省按 light
  const latest = latestPlanReview(
    withReviews([review({ id: 2, status: "done", blockers: 1, mode: "egm" }), review({ id: 5, status: "running", mode: null })]),
  );
  assert.equal(latest?.id, 5);
  assert.equal(planReviewMode(latest), "light");
  assert.equal(planReviewMode(review({ mode: "egm" })), "egm");

  // 方案节点出现时，方案评审节点随之保留，即使「无评审」
  const stages = reqStages(base);
  assert.equal(stages.find((s) => s.key === "plan_review")?.state, "idle");
  const cut = stageCut(base, base.tasks, stages);
  assert.ok(cut >= stages.findIndex((s) => s.key === "plan_review"));
});

test("no_change 仓即使带历史任务也被过滤，且不影响阶段状态与裁剪", () => {
  const s1 = makeSys(1, { scope: "change" });
  const s2 = makeSys(2, { scope: "no_change" });
  const t1 = makeTask(1, { system_id: 1, status: "running", mr_iid: null, mr: null });
  const stale = makeTask(2, { system_id: 2, status: "done", outcome: "merged" });
  const r = makeReq([t1, stale], { systems: [s1, s2] });

  assert.deepEqual(visibleSystems(r).map((s) => s.id), [1]);
  assert.deepEqual(visibleSystems(r, [stale], true).map((s) => s.id), []);
  const stages = multiStages(r, [t1, stale]);
  assert.equal(stages.find((s) => s.key === "merge")?.state, "idle");
  const cut = multiStageCut(r, [t1, stale], stages);
  assert.equal(stages[cut].key, "dev");
});

test("normalizeReq 兜底缺失/null/类型不符/未知枚举，模型函数不抛错", () => {
  const malformed = normalizeReq({
    id: "7",
    title: null,
    req_type: "unknown-type",
    status: null,
    systems: [
      null,
      { id: 2, name: null, scope: "whatever", review_on: "yes", merge_on: 1, deploy_on: true },
      { name: "缺少 id" },
    ],
    owners: "not-an-array",
    deploy: { environment: "prod", sha: null, at: 123 },
    test: { status: 1, pass_rate: "x" },
    rework: { round: "2", state: 99 },
    plan_reviews: [null, { id: "3", status: "weird", blockers: "2", created_at: 5 }],
    iteration_branches: { a: 1, b: "main" },
    tasks: [
      null,
      "bad-task",
      {
        id: 1,
        code: 99,
        status: "weird-status",
        mr: { verdict: {}, gate: 123, issues: "x" },
        agents: "oops",
        system_id: "2",
        rework_round: "1",
      },
    ],
  });
  assert.equal(malformed.id, 7);
  assert.equal(malformed.title, "");
  assert.equal(malformed.req_type, "requirement");
  assert.equal(malformed.status, "claimed");
  assert.equal(malformed.owners.length, 0);
  assert.equal(malformed.systems?.length, 1);
  assert.equal(malformed.systems?.[0].scope, "unknown");
  assert.equal(malformed.deploy?.sha, "");
  assert.equal(malformed.test?.status, "1");
  assert.equal(malformed.test?.pass_rate, null);
  assert.deepEqual(malformed.rework, { round: 2, state: "99" });
  assert.equal(malformed.plan_reviews?.length, 1);
  assert.equal(malformed.plan_reviews?.[0].status, "weird");
  assert.equal(malformed.plan_reviews?.[0].blockers, 2);
  assert.deepEqual(malformed.iteration_branches, { b: "main" });
  assert.equal(malformed.tasks.length, 1);
  const task = malformed.tasks[0];
  assert.equal(task.code, "99");
  assert.equal(task.status, "weird-status");
  assert.equal(task.mr?.verdict, "pending");
  assert.equal(task.mr?.gate, "123");
  assert.equal(task.mr?.issues, 0);
  assert.equal(task.agents, null);
  assert.equal(task.system_id, 2);
  assert.equal(task.rework_round, 1);
  assert.equal(taskStage(task, malformed), "dev");
  assert.equal(flowCls(task), "idle");
  assert.equal(latestPlanReview(malformed)?.id, 3);
  assert.equal(planReviewState(malformed), "idle");
  assert.doesNotThrow(() => reqStages(malformed));
  assert.doesNotThrow(() => multiStages(malformed, malformed.tasks));
  assert.doesNotThrow(() => stageCut(malformed, malformed.tasks, reqStages(malformed)));
  assert.doesNotThrow(() => stageCards(malformed.tasks, malformed));
  assert.doesNotThrow(() => reworkPhase(malformed, 2));
  assert.doesNotThrow(() => visibleSystems(malformed));
});

test("模型函数面对缺失 tasks/systems、坏 gate 值与非对象任务不崩溃", () => {
  const r = makeReq([], {
    tasks: undefined as any,
    systems: [null as any, { id: 1, review_on: true } as any],
    owners: undefined as any,
  });
  assert.doesNotThrow(() => nodeKeys(r));
  assert.doesNotThrow(() => reqStages(r));
  assert.doesNotThrow(() => reqSystems(r));
  assert.doesNotThrow(() => visibleSystems(r));
  assert.equal(reqSystems(r).length, 1);
  const badTask = { mr: { gate: 123 }, status: "failed" } as any;
  assert.equal(taskStage(badTask, r), "dev");
  assert.equal(flowCls(badTask), "bad");
  assert.equal(taskBad(badTask), true);
  assert.deepEqual(taskStage(null as any, r), "dev");
  assert.equal(flowCls(null as any), "idle");
  assert.equal(latestPlanReview({ ...r, plan_reviews: [null as any] }), null);
  assert.equal(planReviewState({ ...r, plan_reviews: [null as any] }), "idle");
  assert.deepEqual(stageLinks({ cards: undefined as any, state: "idle" }, { cards: undefined as any, state: "ok" }), [
    { state: "ok", fromCard: false, toCard: false },
  ]);
});

test("阶段卡字段归一化：CI/合并/通知/测试/Bug 来源字段兜底", () => {
  const r = normalizeReq({
    id: 9,
    code: "REQ-9",
    title: "阶段卡",
    req_type: "bug",
    bug_round: "2",
    bug_summary: "线上反馈",
    parent_requirement_id: "3",
    parent_code: "REQ-3",
    parent_title: "父需求",
    source_deploy: { environment: "test", ref: "main", sha: "a".repeat(40), status: "success", at: "2026-12-23T01:00:00Z" },
    plan: { version: "2", time: "2026-12-23T01:00:00Z", chars: "1200" },
    deploy: { environment: "prod", ref: "main", sha: "b".repeat(40), status: "success", at: "2026-12-23T02:00:00Z" },
    notify: { at: "2026-12-23T03:00:00Z", ok: true, reason: "mr_merged", channel: "octo" },
    test: {
      status: "completed_with_failures",
      pass_rate: "0.8",
      total: "5",
      passed: "4",
      failed: "1",
      not_run: "0",
      running: "0",
      started_at: "2026-12-23T02:01:00Z",
      ended_at: "2026-12-23T02:05:00Z",
      environment: "测试环境",
      batch_id: "batch-1",
    },
    plan_reviews: [{ id: "4", status: "done", blockers: "1", created_at: "x", updated_at: "y" }],
    tasks: [
      {
        id: 11,
        code: "TASK-11",
        title: "任务",
        status: "running",
        expert_name: "张三",
        started_at: "2026-12-23T01:00:00Z",
        finished_at: "2026-12-23T01:30:00Z",
        merged_at: "2026-12-23T02:00:00Z",
        merge_blocker: "ci:failed",
        notify: { at: "2026-12-23T02:10:00Z", ok: false, reason: "ci_failed" },
        ci: {
          status: "failed",
          pipeline_id: "78",
          name: "verify",
          url: "http://gitlab.test/p/78",
          duration: "300",
          updated_at: "2026-12-23T02:00:00Z",
          failed_jobs: [{ name: "unit-test", stage: "test" }, null, "bad"],
        },
        mr: {
          verdict: "approve",
          gate: "ci:failed",
          title: "MR 标题",
          issues: "3",
          blockers: "2",
          suggestions: "1",
          merge_commit_sha: "c".repeat(40),
        },
      },
    ],
  });
  assert.equal(r.bug_summary, "线上反馈");
  assert.equal(r.parent_code, "REQ-3");
  assert.equal(r.parent_title, "父需求");
  assert.equal(r.source_deploy?.environment, "test");
  assert.equal(r.plan?.chars, 1200);
  assert.equal(r.deploy?.ref, "main");
  assert.equal(r.deploy?.status, "success");
  assert.equal(r.notify?.ok, true);
  assert.equal(r.notify?.channel, "octo");
  const stages = reqStages(r);
  assert.equal(stages.find((s) => s.key === "notify")?.state, "ok");
  assert.notEqual(stages.find((s) => s.key === "notify")?.state, "idle");
  assert.equal(stages[stageCut(r, r.tasks, stages)].key, "notify");
  assert.equal(r.test?.status, "completed_with_failures");
  assert.equal(r.test?.total, 5);
  assert.equal(r.test?.passed, 4);
  assert.equal(r.test?.failed, 1);
  assert.equal(r.test?.not_run, 0);
  assert.equal(r.test?.environment, "测试环境");
  assert.equal(r.test?.batch_id, "batch-1");
  assert.equal(r.plan_reviews?.[0].updated_at, "y");
  const task = r.tasks[0];
  assert.equal(task.expert_name, "张三");
  assert.equal(task.started_at, "2026-12-23T01:00:00Z");
  assert.equal(task.finished_at, "2026-12-23T01:30:00Z");
  assert.equal(task.merged_at, "2026-12-23T02:00:00Z");
  assert.equal(task.merge_blocker, "ci:failed");
  assert.equal(task.notify?.ok, false);
  assert.equal(task.ci?.status, "failed");
  assert.equal(task.ci?.pipeline_id, 78);
  assert.equal(task.ci?.duration, 300);
  assert.deepEqual(task.ci?.failed_jobs, [{ name: "unit-test", stage: "test" }]);
  assert.equal(task.mr?.title, "MR 标题");
  assert.equal(task.mr?.blockers, 2);
  assert.equal(task.mr?.suggestions, 1);
  assert.equal(task.mr?.merge_commit_sha, "c".repeat(40));

  const bad = normalizeReq({
    id: 10,
    tasks: [{ id: 12, ci: "bad", notify: 3, mr: { blockers: "x", suggestions: null } }],
    plan: { version: 1, chars: "nope" },
    source_deploy: { environment: "test" },
  });
  assert.equal(bad.tasks[0].ci, null);
  assert.equal(bad.tasks[0].notify, null);
  assert.equal(bad.tasks[0].mr?.blockers, undefined);
  assert.equal(bad.tasks[0].mr?.suggestions, undefined);
  assert.equal(bad.plan?.chars, null);
  assert.equal(bad.source_deploy?.environment, "test");
  assert.equal(bad.source_deploy?.sha, "");
});

test("有返工轮时旧轮次行隐藏 CI/合入与后续阶段卡片，返工行保留本轮 CI/合入卡", () => {
  const oldTask = makeTask(1, {
    status: "done",
    outcome: "merged",
    mr: { ...makeMr(), verdict: "approve", flow_state: "merged" },
  });
  const newTask = makeTask(2, {
    rework_round: 1,
    status: "done",
    outcome: "merged",
    mr: { ...makeMr(), verdict: "approve", flow_state: "merged" },
  });
  const r = makeReq([oldTask, newTask], {
    rework: { round: 1, state: null },
    status: "online",
    deploy: { environment: "test", sha: "abc12345", at: "2026-12-23T08:00:00Z" },
    test: { status: "completed", pass_rate: 1 },
    notify: { at: "2026-12-23T09:00:00Z", ok: true, reason: null, channel: "octo" },
  });

  assert.equal(latestReworkRound(r), 1);
  assert.equal(isOldRoundRow(0, 1), true);
  assert.equal(isOldRoundRow(1, 1), false);

  const oldCards = rowStageCards(r, [oldTask], 0, 1);
  assert.deepEqual(oldCards.dev?.map((t) => t.id), [1]);
  assert.deepEqual(oldCards.review?.map((t) => t.id), [1]);
  assert.equal(oldCards.ci, undefined);
  assert.equal(oldCards.merge, undefined);
  assert.equal(filterRowStageCards({ dev: [oldTask], ci: [oldTask], merge: [oldTask] }, 0, 1).merge, undefined);

  const hidden: NodeKey[] = ["ci", "merge", "deploy", "test", "notify"];
  for (const key of hidden) assert.equal(rowHasStage(key, 0, 1), false);
  for (const key of ["dev", "review"] as NodeKey[]) assert.equal(rowHasStage(key, 0, 1), true);

  // 最新返工行正常显示本轮 CI/自动合并及后续阶段
  const newCards = rowStageCards(r, [newTask], 1, 1);
  assert.deepEqual(newCards.ci?.map((t) => t.id), [2]);
  assert.deepEqual(newCards.merge?.map((t) => t.id), [2]);
  for (const key of hidden) assert.equal(rowHasStage(key, 1, 1), true);
});

test("返工后后续阶段连线从最新返工轮末卡出发，不再从旧轮次行出发", () => {
  const oldTask = makeTask(1, {
    status: "done",
    outcome: "merged",
    mr: { ...makeMr(), verdict: "approve", flow_state: "merged" },
  });
  const newTask = makeTask(2, {
    rework_round: 1,
    status: "done",
    outcome: "merged",
    mr: { ...makeMr(), verdict: "approve", flow_state: "merged" },
  });
  const r = makeReq([oldTask, newTask], {
    rework: { round: 1, state: null },
    status: "online",
    deploy: { environment: "test", sha: "abc12345", at: "2026-12-23T08:00:00Z" },
    test: { status: "completed", pass_rate: 1 },
    notify: { at: "2026-12-23T09:00:00Z", ok: true, reason: null, channel: "octo" },
  });

  // 旧行已没有合入卡，无法作为后续阶段的连线起点
  const oldCards = rowStageCards(r, [oldTask], 0, 1);
  assert.equal(oldCards.merge, undefined);

  const newCards = rowStageCards(r, [newTask], 1, 1);
  const links = stageLinks(
    { cards: newCards.merge!, state: "ok" },
    { cards: [], state: "ok" },
  );
  assert.deepEqual(links.map((l) => l.taskId), [2]);
  assert.ok(links.every((l) => l.fromCard && !l.toCard));
});

test("无返工需求保持现有阶段卡片与裁剪行为不变", () => {
  const task = makeTask(1, {
    status: "done",
    outcome: "merged",
    mr: { ...makeMr(), verdict: "approve", flow_state: "merged" },
  });
  const r = makeReq([task], {
    status: "online",
    deploy: { environment: "test", sha: "abc12345", at: "2026-12-23T08:00:00Z" },
    test: { status: "completed", pass_rate: 1 },
    notify: { at: "2026-12-23T09:00:00Z", ok: true, reason: null, channel: "octo" },
  });

  assert.equal(latestReworkRound(r), 0);
  assert.equal(isOldRoundRow(0, 0), false);
  const cards = rowStageCards(r, [task], 0, 0);
  assert.deepEqual(cards, stageCards([task], r));
  for (const key of nodeKeys(r)) assert.equal(rowHasStage(key, 0, 0), true);

  // 旧接口仅任务带 rework_round 时也能识别最新轮次
  const taskRound = makeReq([makeTask(2, { rework_round: 2 })]);
  assert.equal(latestReworkRound(taskRound), 2);
  assert.equal(isOldRoundRow(1, 2), true);
  assert.equal(isOldRoundRow(2, 2), false);
});

test("多仓返工：旧轮次各仓行隐藏 CI/合入与后续阶段，最新轮次仓行保留并连向后续阶段", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2);
  const old1 = makeTask(1, {
    system_id: 1,
    status: "done",
    outcome: "merged",
    mr: { ...makeMr(), verdict: "approve", flow_state: "merged" },
  });
  const old2 = makeTask(2, {
    system_id: 2,
    status: "done",
    outcome: "merged",
    mr: { ...makeMr(), verdict: "approve", flow_state: "merged" },
  });
  const new1 = makeTask(3, {
    system_id: 1,
    rework_round: 1,
    status: "done",
    outcome: "merged",
    mr: { ...makeMr(), verdict: "approve", flow_state: "merged" },
  });
  const r = makeReq([old1, old2, new1], {
    systems: [s1, s2],
    rework: { round: 1, state: null },
    status: "online",
    deploy: { environment: "test", sha: "abc12345", at: "2026-12-23T08:00:00Z" },
    test: { status: "completed", pass_rate: 1 },
    notify: { at: "2026-12-23T09:00:00Z", ok: true, reason: null, channel: "octo" },
  });

  const oldCards1 = rowSysStageCards([old1], r, s1, 0, 1);
  const oldCards2 = rowSysStageCards([old2], r, s2, 0, 1);
  assert.deepEqual(oldCards1.dev?.map((t) => t.id), [1]);
  assert.deepEqual(oldCards1.review?.map((t) => t.id), [1]);
  assert.equal(oldCards1.ci, undefined);
  assert.equal(oldCards1.merge, undefined);
  assert.deepEqual(oldCards2.dev?.map((t) => t.id), [2]);
  assert.deepEqual(oldCards2.review?.map((t) => t.id), [2]);
  assert.equal(oldCards2.ci, undefined);
  assert.equal(oldCards2.merge, undefined);
  assert.equal(rowHasStage("deploy", 0, 1), false);
  assert.equal(rowHasStage("test", 0, 1), false);
  assert.equal(rowHasStage("notify", 0, 1), false);

  const newCards1 = rowSysStageCards([new1], r, s1, 1, 1);
  assert.deepEqual(newCards1.merge?.map((t) => t.id), [3]);
  assert.equal(rowHasStage("deploy", 1, 1), true);
  const links = stageLinks(
    { cards: newCards1.merge!, state: "ok" },
    { cards: [], state: "ok" },
  );
  assert.deepEqual(links.map((l) => l.taskId), [3]);
  assert.ok(links.every((l) => l.fromCard && !l.toCard));
});
