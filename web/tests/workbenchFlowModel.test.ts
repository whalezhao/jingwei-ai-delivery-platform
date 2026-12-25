import test from "node:test";
import assert from "node:assert/strict";
import {
  LANE_ORDER,
  currentFlowTasks,
  flowCls,
  filterRowStageCards,
  historicalFlowTasks,
  isCancelledTask,
  isLinkableTask,
  isOldRoundRow,
  lastLinkableTask,
  latestPlanReview,
  latestReworkRound,
  linkableTasks,
  multiStageCut,
  multiStages,
  nodeKeys,
  normalizeReq,
  planReviewMode,
  planReviewState,
  reqStages,
  reqSystems,
  resolveLatestReqNode,
  reworkPhase,
  rowHasStage,
  rowLinkableTasks,
  rowStageCards,
  rowSysStageCards,
  showStageSlot,
  stageCards,
  stageCut,
  splitFailedHistory,
  stageDeploy,
  stageLinks,
  stageReached,
  stageTransitionLinks,
  sysForkKeys,
  sysLaneEdges,
  sysStageCards,
  sysStages,
  systemCurrentRound,
  tailStageLinks,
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
  assert.deepEqual(
    cards.dev?.map((t) => t.id),
    [1, 2],
  );
  assert.deepEqual(
    cards.review?.map((t) => t.id),
    [1, 2],
  );
  assert.equal(cards.ci, undefined);
});

test("一个任务还在开发、一个在评审时，只给已推进的任务生成跨列连线", () => {
  const tasks = [makeTask(1), makeTask(2, { status: "running", mr_iid: null, mr: null })];
  const r = makeReq(tasks);
  const cards = stageCards(tasks, r);
  assert.deepEqual(
    cards.dev?.map((t) => t.id),
    [1, 2],
  );
  assert.deepEqual(
    cards.review?.map((t) => t.id),
    [1],
  );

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
  assert.deepEqual(
    links.map((l) => l.taskId),
    [1, 2],
  );
  assert.ok(links.every((l) => l.fromCard && l.toCard && l.state === "live"));

  const fanin = stageLinks({ cards: cards.review!, state: "live" }, { cards: [], state: "ok" });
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
  assert.deepEqual(visible, [
    "doc",
    "plan",
    "plan_review",
    "dev",
    "review",
    "ci",
    "merge",
    "deploy",
  ]);
});

test("已上线需求的部署环境未映射 QA 环境时 deploy 状态标记为 bad", () => {
  const tasks = [makeTask(1), makeTask(2)];
  const r = makeReq(tasks, {
    status: "online",
    deploy: {
      environment: "nightly",
      sha: "new12345",
      at: "2026-12-18T08:00:00+00:00",
      mapped: false,
    },
  });
  assert.equal(reqStages(r).find((s) => s.key === "deploy")?.state, "bad");
  const normalized = normalizeReq({
    status: "online",
    req_type: "requirement",
    deploy: { environment: "nightly", sha: "new12345", at: null, mapped: false },
    tasks: [],
  });
  assert.equal(normalized.deploy?.mapped, false);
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
    "doc",
    "plan",
    "plan_review",
    "dev",
    "review",
    "ci",
    "merge",
    "deploy",
  ]);
  assert.deepEqual(
    reqStages(r).map((s) => s.key),
    nodeKeys(r),
  );
});

test("泳道固定 9 个阶段列（不含通知负责人），不随需求集合隐藏部署/测试，Bug 无需求定稿列", () => {
  assert.deepEqual(LANE_ORDER, [
    "doc",
    "plan",
    "plan_review",
    "dev",
    "review",
    "ci",
    "merge",
    "deploy",
    "test",
  ]);
  const noOnline = makeReq([makeTask(1)], { status: "confirmed" });
  assert.equal(nodeKeys(noOnline).includes("deploy"), true);
  assert.equal(nodeKeys(noOnline).includes("test"), false);
  const bug = makeReq([], { req_type: "bug" });
  assert.equal(nodeKeys(bug).includes("doc"), false);
  assert.equal(
    reqStages(bug).some((s) => s.key === "doc"),
    false,
  );
  // 未配置评审的单仓任务走 notify 哨兵：卡片停在开发列，不改泳道列
  const noReview = makeReq([makeTask(1, { status: "done", outcome: "merged" })], {
    review_on: false,
    merge_on: false,
  });
  assert.equal(taskStage(noReview.tasks[0], noReview), "notify");
  assert.deepEqual(
    stageCards(noReview.tasks, noReview).dev?.map((t) => t.id),
    [1],
  );
  assert.equal(stageCards(noReview.tasks, noReview).merge, undefined);
  const stages = reqStages(noReview);
  assert.equal(stages[stageCut(noReview, noReview.tasks, stages)].key, "dev");
  assert.equal(
    stages.some((s) => (s.key as string) === "notify"),
    false,
  );
});

test("双仓需求：任务按 system_id 分仓，评审/CI/合并子行互不串仓", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2);
  const t1 = makeTask(1, { status: "mr_created", system_id: 1 });
  const t2 = makeTask(2, { status: "running", mr_iid: null, mr: null, system_id: 2 });
  const r = makeReq([t1, t2], { systems: [s1, s2] });

  const c1 = sysStageCards([t1], r, s1);
  const c2 = sysStageCards([t2], r, s2);
  assert.deepEqual(
    c1.dev?.map((t) => t.id),
    [1],
  );
  assert.deepEqual(
    c1.review?.map((t) => t.id),
    [1],
  );
  assert.deepEqual(
    c2.dev?.map((t) => t.id),
    [2],
  );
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
  assert.deepEqual(
    reviewCards.dev?.map((t) => t.id),
    [1],
  );
  assert.deepEqual(
    reviewCards.review?.map((t) => t.id),
    [1],
  );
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
    assert.equal(
      showStageSlot(
        key,
        mergedStates.find((s) => s.key === key)?.state || "idle",
        mergedCards[key] || [],
      ),
      true,
    );
  }
});

test("双仓部署按仓分别呈现，测试节点只出现一次且汇合在上线后", () => {
  const s1 = makeSys(1, {
    deploy: { environment: "prod-a", sha: "aaaa1111", at: "2026-12-18T08:00:00+00:00" },
  });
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
  assert.deepEqual(
    stages.map((s) => s.key),
    ["doc", "plan", "plan_review", "dev", "review", "ci", "merge", "deploy", "test"],
  );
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

  assert.deepEqual(
    visibleSystems(r).map((s) => s.id),
    [1, 3],
  );
  // 隐藏仓开启的 merge/deploy 不再撑出阶段列
  assert.deepEqual(nodeKeys(r), ["doc", "plan", "plan_review", "dev", "review", "ci"]);
  assert.deepEqual(
    multiStages(r, [t1, t3]).map((s) => s.key),
    nodeKeys(r),
  );

  // 方案标为 change 但本轮还没任务的仓仍可见；返工行只留本轮有任务的仓
  assert.deepEqual(
    visibleSystems(makeReq([t1], { systems: [s1, s2, s3, s4] })).map((s) => s.id),
    [1, 3],
  );
  assert.deepEqual(
    visibleSystems(r, [t3], true).map((s) => s.id),
    [3],
  );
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
    withReviews([
      review({ id: 2, status: "done", blockers: 1, mode: "egm" }),
      review({ id: 5, status: "running", mode: null }),
    ]),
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

  assert.deepEqual(
    visibleSystems(r).map((s) => s.id),
    [1],
  );
  assert.deepEqual(
    visibleSystems(r, [stale], true).map((s) => s.id),
    [],
  );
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
  assert.deepEqual(
    stageLinks(
      { cards: undefined as any, state: "idle" },
      { cards: undefined as any, state: "ok" },
    ),
    [{ state: "ok", fromCard: false, toCard: false }],
  );
});

test("阶段卡字段归一化：CI/合并/通知/测试/Bug 来源字段兜底", () => {
  const r = normalizeReq({
    id: 9,
    code: "REQ-9",
    title: "阶段卡",
    req_type: "bug",
    review_on: true,
    merge_on: true,
    plan_final: true,
    bug_round: "2",
    bug_summary: "线上反馈",
    parent_requirement_id: "3",
    parent_code: "REQ-3",
    parent_title: "父需求",
    source_deploy: {
      environment: "test",
      ref: "main",
      sha: "a".repeat(40),
      status: "success",
      at: "2026-12-23T01:00:00Z",
    },
    plan: { version: "2", time: "2026-12-23T01:00:00Z", chars: "1200" },
    deploy: {
      environment: "prod",
      ref: "main",
      sha: "b".repeat(40),
      status: "success",
      at: "2026-12-23T02:00:00Z",
    },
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
        mr_iid: 88,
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
  assert.equal(
    stages.find((s) => s.key === "notify"),
    undefined,
  );
  assert.equal(stages[stageCut(r, r.tasks, stages)].key, "ci");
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
  assert.deepEqual(
    oldCards.dev?.map((t) => t.id),
    [1],
  );
  assert.deepEqual(
    oldCards.review?.map((t) => t.id),
    [1],
  );
  assert.equal(oldCards.ci, undefined);
  assert.equal(oldCards.merge, undefined);
  assert.equal(
    filterRowStageCards({ dev: [oldTask], ci: [oldTask], merge: [oldTask] }, 0, 1).merge,
    undefined,
  );

  const hidden: NodeKey[] = ["ci", "merge", "deploy", "test"];
  for (const key of hidden) assert.equal(rowHasStage(key, 0, 1), false);
  for (const key of ["dev", "review"] as NodeKey[]) assert.equal(rowHasStage(key, 0, 1), true);

  // 最新返工行正常显示本轮 CI/自动合并及后续阶段
  const newCards = rowStageCards(r, [newTask], 1, 1);
  assert.deepEqual(
    newCards.ci?.map((t) => t.id),
    [2],
  );
  assert.deepEqual(
    newCards.merge?.map((t) => t.id),
    [2],
  );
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
  const links = stageLinks({ cards: newCards.merge!, state: "ok" }, { cards: [], state: "ok" });
  assert.deepEqual(
    links.map((l) => l.taskId),
    [2],
  );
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
  assert.deepEqual(
    oldCards1.dev?.map((t) => t.id),
    [1],
  );
  assert.deepEqual(
    oldCards1.review?.map((t) => t.id),
    [1],
  );
  assert.equal(oldCards1.ci, undefined);
  assert.equal(oldCards1.merge, undefined);
  assert.deepEqual(
    oldCards2.dev?.map((t) => t.id),
    [2],
  );
  assert.deepEqual(
    oldCards2.review?.map((t) => t.id),
    [2],
  );
  assert.equal(oldCards2.ci, undefined);
  assert.equal(oldCards2.merge, undefined);
  assert.equal(rowHasStage("deploy", 0, 1), false);
  assert.equal(rowHasStage("test", 0, 1), false);

  const newCards1 = rowSysStageCards([new1], r, s1, 1, 1);
  assert.deepEqual(
    newCards1.merge?.map((t) => t.id),
    [3],
  );
  assert.equal(rowHasStage("deploy", 1, 1), true);
  const links = stageLinks({ cards: newCards1.merge!, state: "ok" }, { cards: [], state: "ok" });
  assert.deepEqual(
    links.map((l) => l.taskId),
    [3],
  );
  assert.ok(links.every((l) => l.fromCard && !l.toCard));
});

function mergedTask(id: number, over: Partial<Task> = {}): Task {
  return makeTask(id, {
    status: "done",
    outcome: "merged",
    mr: { ...makeMr(), verdict: "approve", flow_state: "merged" },
    ...over,
  });
}

test("需求30场景：cancelled 误派发被过滤，最新行按各仓最新有效轮次取任务（一仓返工、一仓未返工）", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2);
  const old1 = mergedTask(1, { system_id: 1, rework_round: 0, mr_iid: 69 });
  const old2 = mergedTask(2, { system_id: 2, rework_round: 0, mr_iid: 126 });
  const new1 = mergedTask(3, { system_id: 1, rework_round: 1, mr_iid: 70 });
  const cancelled = makeTask(4, {
    system_id: 2,
    rework_round: 1,
    status: "cancelled",
    mr_iid: null,
    mr: null,
    error: "返工本轮仅后端有改动（前端误派发），已停止",
  });
  const r = makeReq([old1, old2, new1, cancelled], {
    systems: [s1, s2],
    rework: { round: 1, state: null },
    status: "online",
    deploy_on: false,
    test: { status: "completed", pass_rate: 1 },
    notify: { at: "2026-12-23T09:00:00Z", ok: true, reason: null, channel: "octo" },
  });

  assert.equal(latestReworkRound(r), 1);
  assert.equal(systemCurrentRound(r, 1), 1);
  assert.equal(systemCurrentRound(r, 2), 0);
  assert.equal(isCancelledTask(cancelled), true);
  assert.equal(isLinkableTask(cancelled), false);

  // 最新行：仓1 用 round1 新任务，仓2 未返工沿用 round0 任务；cancelled 完全不出现
  assert.deepEqual(
    currentFlowTasks(r).map((t) => t.id),
    [2, 3],
  );
  // 旧行只剩被取代的历史任务
  assert.deepEqual(
    historicalFlowTasks(r, 0).map((t) => t.id),
    [1],
  );
  assert.deepEqual(
    historicalFlowTasks(r, 1).map((t) => t.id),
    [],
  );

  // 最新行各仓 merge 卡都在；旧行不渲染 CI/合入
  assert.deepEqual(
    rowSysStageCards([new1], r, s1, 1, 1).merge?.map((t) => t.id),
    [3],
  );
  assert.deepEqual(
    rowSysStageCards([old2], r, s2, 1, 1).merge?.map((t) => t.id),
    [2],
  );
  assert.equal(rowSysStageCards([old1], r, s1, 0, 1).merge, undefined);

  // 测试卡每仓各一条入边，均来自各自最新有效末卡
  const tail1 = tailStageLinks(
    { cards: rowSysStageCards([new1], r, s1, 1, 1).merge!, state: "ok" },
    { cards: [], state: "ok" },
  );
  const tail2 = tailStageLinks(
    { cards: rowSysStageCards([old2], r, s2, 1, 1).merge!, state: "ok" },
    { cards: [], state: "ok" },
  );
  assert.deepEqual(
    tail1.map((l) => l.taskId),
    [3],
  );
  assert.deepEqual(
    tail2.map((l) => l.taskId),
    [2],
  );
  assert.deepEqual(
    [...tail1, ...tail2].filter((l) => l.taskId === 4),
    [],
  );
});

test("cancelled / failed / closed / 无 MR 任务卡不参与任何连线（表驱动）", () => {
  const cases: [string, Task][] = [
    ["cancelled status", makeTask(1, { status: "cancelled" })],
    ["cancelled outcome", makeTask(2, { outcome: "cancelled" })],
    ["failed status", makeTask(3, { status: "failed" })],
    ["failed outcome", makeTask(4, { outcome: "failed" })],
    ["closed outcome", makeTask(5, { outcome: "closed" })],
    ["no mr", makeTask(6, { mr_iid: null, mr: null })],
    ["review failed", makeTask(7, { mr: { ...makeMr(), verdict: "failed" } })],
    ["ci failed", makeTask(8, { mr: { ...makeMr(), gate: "ci:failed" } })],
    ["conflict", makeTask(9, { mr: { ...makeMr(), flow_state: "conflict_notified" } })],
  ];
  for (const [name, task] of cases) {
    assert.equal(isLinkableTask(task), false, name);
    assert.deepEqual(linkableTasks([task]), [], name);
    assert.deepEqual(
      tailStageLinks({ cards: [task], state: "live" }, { cards: [], state: "ok" }),
      [],
      name,
    );
    assert.deepEqual(
      stageLinks({ cards: [task], state: "live" }, { cards: [mergedTask(99)], state: "live" }),
      [{ taskId: 99, state: "ok", fromCard: false, toCard: true }],
      name,
    );
    assert.ok(
      stageTransitionLinks(
        { kind: "stage", key: "dev", state: "live", cards: [task] },
        { kind: "stage", key: "review", state: "live", cards: [task] },
      ).every((l) => l.taskId == null),
      name,
    );
  }
});

test("旧轮次行任务卡不作为任何边端点（历史行只保留阶段节点连线）", () => {
  const oldTask = mergedTask(1, { rework_round: 0 });
  const oldRow = {
    kind: "stage" as const,
    state: "ok" as const,
    cards: [oldTask],
    historical: true,
  };
  const devToReview = stageTransitionLinks({ ...oldRow, key: "dev" }, { ...oldRow, key: "review" });
  const planToDev = stageTransitionLinks(
    { kind: "stage", key: "plan_review", state: "ok", cards: [], historical: true },
    { ...oldRow, key: "dev" },
  );
  const reworkToDev = stageTransitionLinks(
    { kind: "rework", state: "idle", cards: [], historical: true, round: 1 },
    { ...oldRow, key: "dev", cards: [mergedTask(2, { rework_round: 1 })] },
  );
  for (const links of [devToReview, planToDev, reworkToDev]) {
    assert.ok(links.length > 0);
    assert.ok(links.every((l) => l.taskId == null && !l.fromCard && !l.toCard));
  }
  // rowLinkableTasks 对历史行直接清空
  assert.deepEqual(rowLinkableTasks([oldTask], true), []);
  assert.deepEqual(
    rowLinkableTasks([oldTask], false).map((t) => t.id),
    [1],
  );
});

test("后续阶段每个仓/列只从最新末卡出一条边，不扇出全部卡", () => {
  const a = mergedTask(1);
  const b = mergedTask(2);
  const src = { cards: [a, b], state: "ok" as const };
  for (const key of ["deploy", "test"] as NodeKey[]) {
    const links = stageTransitionLinks(
      { kind: "stage", key: "merge", state: "ok", cards: [a, b] },
      { kind: "stage", key, state: "ok", cards: [] },
    );
    assert.deepEqual(links, [{ taskId: 2, state: "ok", fromCard: true, toCard: false }], key);
  }
  // 末卡不是有效卡时只取最后一个有效卡；全无有效卡则断开
  const bad = makeTask(3, { status: "failed" });
  assert.deepEqual(
    tailStageLinks({ cards: [a, b, bad], state: "ok" }, { cards: [], state: "ok" }).map(
      (l) => l.taskId,
    ),
    [2],
  );
  assert.deepEqual(
    tailStageLinks({ cards: [bad], state: "bad" }, { cards: [], state: "idle" }),
    [],
  );
  assert.equal(lastLinkableTask([a, bad, b])?.id, 2);
  assert.deepEqual(
    src.cards.map((t) => t.id),
    [1, 2],
  );
});

test("返工卡只连本轮返工任务，未返工仓的旧轮次卡不产生返工出边", () => {
  const oldRound = mergedTask(1, { rework_round: 0 });
  const newRound = mergedTask(2, { rework_round: 1 });
  const noMr = makeTask(3, { rework_round: 1, mr_iid: null, mr: null });
  const failed = makeTask(4, { rework_round: 1, status: "failed" });
  const links = stageTransitionLinks(
    { kind: "rework", state: "idle", cards: [], round: 1 },
    { kind: "stage", key: "dev", state: "live", cards: [oldRound, newRound, noMr, failed] },
  );
  assert.deepEqual(
    links.map((l) => l.taskId),
    [2],
  );
  assert.ok(links.every((l) => l.toCard && !l.fromCard));
  // 只有未返工仓任务（无本轮任务）时不连返工出边
  assert.deepEqual(
    stageTransitionLinks(
      { kind: "rework", state: "idle", cards: [], round: 1 },
      { kind: "stage", key: "dev", state: "ok", cards: [oldRound] },
    ),
    [],
  );
});

test("多轮返工 round 1,2,3：各仓最新有效轮次任务集中在最新行，旧行只留被取代任务", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2);
  const t0 = mergedTask(10, { system_id: 1, rework_round: 0 });
  const t1 = mergedTask(11, { system_id: 1, rework_round: 1 });
  const t2 = mergedTask(12, { system_id: 1, rework_round: 2 });
  const t3 = mergedTask(13, { system_id: 1, rework_round: 3 });
  const b0 = mergedTask(20, { system_id: 2, rework_round: 0 });
  const b1 = mergedTask(21, { system_id: 2, rework_round: 1 });
  const r = makeReq([t0, t1, t2, t3, b0, b1], {
    systems: [s1, s2],
    rework: { round: 3, state: null },
  });
  assert.equal(latestReworkRound(r), 3);
  assert.equal(systemCurrentRound(r, 1), 3);
  assert.equal(systemCurrentRound(r, 2), 1);
  assert.deepEqual(
    currentFlowTasks(r).map((t) => t.id),
    [13, 21],
  );
  assert.deepEqual(
    historicalFlowTasks(r, 0).map((t) => t.id),
    [10, 20],
  );
  assert.deepEqual(
    historicalFlowTasks(r, 1).map((t) => t.id),
    [11],
  );
  assert.deepEqual(
    historicalFlowTasks(r, 2).map((t) => t.id),
    [12],
  );
  // 历史行任务全部不可连线
  for (const round of [0, 1, 2]) {
    for (const t of historicalFlowTasks(r, round)) {
      assert.equal(isLinkableTask(t), true);
      assert.deepEqual(rowLinkableTasks([t], true), []);
    }
  }
});

test("同一 stage 多张卡按 task.id 稳定一一对应，尾部取最后一张不交叉", () => {
  const a = mergedTask(1);
  const b = mergedTask(2);
  const ab = stageLinks({ cards: [a, b], state: "live" }, { cards: [a, b], state: "live" });
  assert.deepEqual(
    ab.map((l) => l.taskId),
    [1, 2],
  );
  assert.ok(ab.every((l) => l.fromCard && l.toCard));
  assert.deepEqual(
    stageLinks({ cards: [a, b], state: "live" }, { cards: [b], state: "live" }).map(
      (l) => l.taskId,
    ),
    [2],
  );
  const onlyTarget = stageLinks({ cards: [a], state: "live" }, { cards: [b], state: "live" });
  assert.deepEqual(onlyTarget, [{ taskId: 2, state: "ok", fromCard: false, toCard: true }]);
});

test("Bug 反馈多轮：source/target 均解析到最新轮次行节点，不回退旧轮次", () => {
  const nodes = [
    { id: "req-1-deploy", reqId: 1, key: "deploy", row: 0 },
    { id: "req-1-plan", reqId: 1, key: "plan", row: 0 },
    { id: "req-1-p1-deploy", reqId: 1, key: "deploy", row: 1 },
    { id: "req-1-p1-merge", reqId: 1, key: "merge", row: 1 },
    { id: "req-2-plan", reqId: 2, key: "plan", row: 2 },
    { id: "req-2-p1-rework", reqId: 2, key: "rework", row: 3 },
  ];
  assert.equal(
    resolveLatestReqNode(nodes, 1, ["deploy", "merge", "test", "rework", "plan"]),
    "req-1-p1-deploy",
  );
  // 父需求最新行无 deploy/merge 时，取最新行的 rework/plan，而不是旧行 deploy
  const partial = [
    { id: "req-1-deploy", reqId: 1, key: "deploy", row: 0 },
    { id: "req-1-p1-rework", reqId: 1, key: "rework", row: 1 },
  ];
  assert.equal(
    resolveLatestReqNode(partial, 1, ["deploy", "merge", "test", "rework", "plan"]),
    "req-1-p1-rework",
  );
  // 子 Bug 需求有返工时，反馈链指向最新行返工卡而不是旧 plan
  assert.equal(resolveLatestReqNode(nodes, 2, ["plan", "rework"]), "req-2-p1-rework");
});

test("方案评审修订与 QA 重试：阶段链顺序与 QA 单节点汇入保持一致", () => {
  // plan → plan_review → dev 顺序：任务卡接在 dev，历史行不挂卡片
  const t = mergedTask(1);
  const planReviewToDev = stageTransitionLinks(
    { kind: "stage", key: "plan_review", state: "ok", cards: [] },
    { kind: "stage", key: "dev", state: "ok", cards: [t] },
  );
  assert.deepEqual(planReviewToDev, [{ taskId: 1, state: "ok", fromCard: false, toCard: true }]);

  // QA 失败重试仍共用唯一 test 节点：merge 末卡 → test 一条，泳道不再包含通知负责人列
  const r = makeReq([t], {
    status: "online",
    deploy_on: false,
    test: { status: "completed_with_failures", pass_rate: 0.5 },
    notify: { at: "2026-12-23T09:00:00Z", ok: true, reason: null, channel: "octo" },
  });
  const stages = reqStages(r);
  assert.equal(stages.filter((s) => s.key === "test").length, 1);
  assert.equal(stages.find((s) => s.key === "test")?.state, "bad");
  assert.deepEqual(
    stageTransitionLinks(
      { kind: "stage", key: "merge", state: "ok", cards: [t] },
      { kind: "stage", key: "test", state: "bad", cards: [] },
    ).map((l) => l.taskId),
    [1],
  );
  assert.equal(
    nodeKeys(r).some((k) => (k as string) === "notify"),
    false,
  );
  assert.equal(nodeKeys(r).at(-1), "test");
});

test("多仓两仓都返工：旧行保留两仓历史任务，最新行两仓任务各产生独立末卡", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2);
  const old1 = mergedTask(1, { system_id: 1, rework_round: 0 });
  const old2 = mergedTask(2, { system_id: 2, rework_round: 0 });
  const new1 = mergedTask(3, { system_id: 1, rework_round: 1 });
  const new2 = mergedTask(4, { system_id: 2, rework_round: 1 });
  const r = makeReq([old1, old2, new1, new2], {
    systems: [s1, s2],
    rework: { round: 1, state: null },
  });
  assert.deepEqual(
    currentFlowTasks(r).map((t) => t.id),
    [3, 4],
  );
  assert.deepEqual(
    historicalFlowTasks(r, 0).map((t) => t.id),
    [1, 2],
  );
  const tail1 = rowSysStageCards([new1], r, s1, 1, 1).merge || [];
  const tail2 = rowSysStageCards([new2], r, s2, 1, 1).merge || [];
  assert.deepEqual(tailLinkIds(tail1), [3]);
  assert.deepEqual(tailLinkIds(tail2), [4]);
});

function tailLinkIds(cards: Task[]): number[] {
  return tailStageLinks({ cards, state: "ok" }, { cards: [], state: "ok" })
    .map((l) => l.taskId)
    .filter((id): id is number => id != null);
}

test("需求34场景：多仓前端仓停在代码评审，未到达的 CI/自动合并空列不画悬空边", () => {
  const backend = makeSys(1, { deploy_on: false });
  const frontend = makeSys(2, { deploy_on: false });
  const reviewTask = makeTask(35, {
    system_id: 2,
    status: "mr_created",
    mr_iid: 261,
    mr: makeMr({ verdict: "modify" }),
  });
  const mergedTaskB = mergedTask(36, { system_id: 1, mr_iid: 200 });
  const r = makeReq([reviewTask, mergedTaskB], {
    id: 34,
    title: "文件中心文件元数据慢查询优化",
    req_type: "bug",
    systems: [backend, frontend],
    deploy_on: false,
  });

  const stages = multiStages(r, [reviewTask, mergedTaskB]);
  assert.equal(stages[multiStageCut(r, [reviewTask, mergedTaskB], stages)].key, "merge");

  // 前端仓行：评审有 MR 卡，CI/自动合并为空且 idle（不可见占位）
  const frontCards = rowSysStageCards([reviewTask], r, frontend, 0, 0);
  const frontStates = sysStages(r, frontend, [reviewTask]);
  const frontState = (key: NodeKey) => frontStates.find((s) => s.key === key)?.state ?? "idle";
  assert.deepEqual(
    frontCards.review?.map((t) => t.id),
    [35],
  );
  assert.equal(frontCards.ci, undefined);
  assert.equal(frontCards.merge, undefined);
  assert.equal(frontState("ci"), "idle");
  assert.equal(frontState("merge"), "idle");
  for (const key of ["ci", "merge"] as NodeKey[]) {
    assert.equal(showStageSlot(key, frontState(key), frontCards[key] || []), false);
  }

  // 多仓渲染层（WorkbenchFlow.tsx multiRowEdges）按仓用 stageLinks 连接相邻阶段
  const laneLink = (a: NodeKey, b: NodeKey) =>
    stageLinks(
      { cards: rowLinkableTasks(frontCards[a] || [], false), state: frontState(a) },
      { cards: rowLinkableTasks(frontCards[b] || [], false), state: frontState(b) },
    );
  assert.deepEqual(
    laneLink("dev", "review").map((l) => l.taskId),
    [35],
  );
  assert.deepEqual(laneLink("review", "ci"), []);
  assert.deepEqual(laneLink("ci", "merge"), []);

  // 单仓渲染层（stageTransitionLinks）同一规则
  const frontRef = (key: NodeKey, cards: Task[]) => ({
    kind: "stage" as const,
    key,
    state: frontState(key),
    cards,
  });
  assert.deepEqual(
    stageTransitionLinks(frontRef("review", frontCards.review || []), frontRef("ci", [])),
    [],
  );
  assert.deepEqual(stageTransitionLinks(frontRef("ci", []), frontRef("merge", [])), []);

  // 后端仓已推进到合并：正常卡片连线不受影响
  const backCards = rowSysStageCards([mergedTaskB], r, backend, 0, 0);
  const backStates = sysStages(r, backend, [mergedTaskB]);
  const backState = (key: NodeKey) => backStates.find((s) => s.key === key)?.state ?? "idle";
  const backCiToMerge = stageLinks(
    { cards: rowLinkableTasks(backCards.ci || [], false), state: backState("ci") },
    { cards: rowLinkableTasks(backCards.merge || [], false), state: backState("merge") },
  );
  assert.deepEqual(
    backCiToMerge.map((l) => l.taskId),
    [36],
  );
  assert.ok(backCiToMerge.every((l) => l.fromCard && l.toCard));
});

test("目标阶段未到达时不产生悬空边，已到达阶段的列级连线保持不变", () => {
  const t = makeTask(1);
  const okColumn = { cards: [], state: "ok" as const };
  assert.deepEqual(stageLinks(okColumn, okColumn), [
    { state: "ok", fromCard: false, toCard: false },
  ]);
  // 两侧空且目标 idle：不画灰线
  assert.deepEqual(stageLinks({ cards: [], state: "idle" }, { cards: [], state: "idle" }), []);
  // 有卡到未到达空列：不画悬空出边
  assert.deepEqual(stageLinks({ cards: [t], state: "live" }, { cards: [], state: "idle" }), []);
  // 有卡到已到达空列：保留列级落点
  assert.deepEqual(stageLinks({ cards: [t], state: "live" }, { cards: [], state: "ok" }), [
    { taskId: 1, state: "live", fromCard: true, toCard: false },
  ]);
  // 后续阶段（部署/测试）：末卡入边同样只指向已到达阶段
  assert.deepEqual(
    tailStageLinks({ cards: [mergedTask(2)], state: "ok" }, { cards: [], state: "idle" }),
    [],
  );
  assert.deepEqual(
    tailStageLinks({ cards: [mergedTask(2)], state: "ok" }, { cards: [], state: "ok" }).map(
      (l) => l.taskId,
    ),
    [2],
  );
  // 方案 → 方案评审：方案评审已到达（live/ok）保留列级箭头，idle 未到达不画
  const plan = { kind: "stage" as const, key: "plan" as NodeKey, state: "ok" as const, cards: [] };
  assert.deepEqual(
    stageTransitionLinks(plan, { kind: "stage", key: "plan_review", state: "live", cards: [] }),
    [{ state: "live", fromCard: false, toCard: false }],
  );
  assert.deepEqual(
    stageTransitionLinks(plan, { kind: "stage", key: "plan_review", state: "idle", cards: [] }),
    [],
  );
  // 审核 → CI：CI 已到达但无卡时保留卡到列连线；CI 未到达时不画
  const review = {
    kind: "stage" as const,
    key: "review" as NodeKey,
    state: "live" as const,
    cards: [t],
  };
  assert.deepEqual(
    stageTransitionLinks(review, { kind: "stage", key: "ci", state: "ok", cards: [] }),
    [{ taskId: 1, state: "live", fromCard: true, toCard: false }],
  );
  assert.deepEqual(
    stageTransitionLinks(review, { kind: "stage", key: "ci", state: "idle", cards: [] }),
    [],
  );
  // 返工卡 → 未到达空开发列也不画悬空线
  assert.deepEqual(
    stageTransitionLinks(
      { kind: "rework", state: "idle", cards: [], round: 1 },
      { kind: "stage", key: "dev", state: "idle", cards: [] },
    ),
    [],
  );
  assert.equal(stageReached({ cards: [], state: "idle" }), false);
  assert.equal(stageReached({ cards: [], state: "ok" }), true);
  assert.equal(stageReached({ cards: [t], state: "idle" }), true);
});

function laneEnds(r: Req, sys: Sys, tasks: Task[]) {
  const cards = sysStageCards(tasks, r, sys);
  const states = sysStages(r, sys, tasks);
  return new Map(
    sysForkKeys(sys).map((key) => [
      key,
      {
        cards: cards[key] || [],
        state: states.find((s) => s.key === key)?.state || ("idle" as const),
      },
    ]),
  );
}

test("需求34场景：两仓仅后端已部署，前端部署卡不借用后端部署，未部署不连线/已部署才连", () => {
  const backendDeploy = {
    environment: "nightly",
    ref: "release/app",
    sha: "5e290d1" + "a".repeat(33),
    status: "success",
    at: "2026-12-23T09:15:00+00:00",
    mapped: true,
  };
  const backend = makeSys(63, { name: "app", deploy: backendDeploy, deploy_on: true });
  const frontend = makeSys(59, { name: "fe", deploy: null, deploy_on: true });
  const backendTask = mergedTask(35, { system_id: 63, mr_iid: 103 });
  const frontendTask = mergedTask(36, { system_id: 59, mr_iid: 261 });
  // 后端接口顶层 deploy 是各仓最新部署汇总（这里是后端系统的部署）
  const r = makeReq([backendTask, frontendTask], {
    id: 34,
    systems: [backend, frontend],
    status: "online",
    deploy: backendDeploy,
    deploy_on: true,
  });

  // 前端行只能看自己的 sys.deploy：后端部署不能错配到前端行
  assert.equal(stageDeploy(r, frontend), null);
  assert.equal(stageDeploy(r, backend)?.sha, backendDeploy.sha);
  assert.equal(
    sysStages(r, frontend, [frontendTask]).find((s) => s.key === "deploy")?.state,
    "idle",
  );
  assert.equal(sysStages(r, backend, [backendTask]).find((s) => s.key === "deploy")?.state, "ok");

  // 前端仓未部署：合入→部署不画悬空线，即使共享测试已到达也不能从空部署节点拉线到测试
  const frontEdges = sysLaneEdges(frontend, laneEnds(r, frontend, [frontendTask]), {
    testReached: true,
    testState: "ok",
  });
  assert.equal(
    frontEdges.some((e) => e.to === "deploy"),
    false,
  );
  assert.equal(
    frontEdges.some((e) => e.from === "deploy"),
    false,
  );
  assert.deepEqual(
    stageTransitionLinks(
      { kind: "stage", key: "merge", state: "ok", cards: [frontendTask] },
      { kind: "stage", key: "deploy", state: "idle", cards: [] },
    ),
    [],
  );

  // 后端仓已部署：合入末卡 → 部署一条绿色边，再汇入共享测试
  const backEdges = sysLaneEdges(backend, laneEnds(r, backend, [backendTask]), {
    testReached: true,
    testState: "ok",
  });
  const mergeToDeploy = backEdges.find((e) => e.from === "merge" && e.to === "deploy");
  assert.deepEqual(mergeToDeploy, {
    from: "merge",
    to: "deploy",
    taskId: 35,
    state: "ok",
    fromCard: true,
    toCard: false,
  });
  const deployToTest = backEdges.find((e) => e.from === "deploy" && e.to === "test");
  assert.ok(deployToTest);
  assert.equal(deployToTest.state, "ok");
  assert.equal(deployToTest.fromCard, false);

  // 前端仓后来也部署了：部署卡切到自己的部署，合入卡 → 部署连线出现
  const frontendDeploy = {
    environment: "nightly",
    ref: "release/fe",
    sha: "9f8e7d6",
    status: "success",
    at: "2026-12-23T10:30:00+00:00",
    mapped: true,
  };
  const frontendDeployed = makeSys(59, { name: "fe", deploy: frontendDeploy, deploy_on: true });
  const rDeployed = { ...r, systems: [backend, frontendDeployed], deploy: frontendDeploy };
  assert.equal(stageDeploy(rDeployed, frontendDeployed)?.sha, frontendDeploy.sha);
  assert.equal(
    sysStages(rDeployed, frontendDeployed, [frontendTask]).find((s) => s.key === "deploy")?.state,
    "ok",
  );
  const deployedEdges = sysLaneEdges(
    frontendDeployed,
    laneEnds(rDeployed, frontendDeployed, [frontendTask]),
    { testReached: true, testState: "ok" },
  );
  assert.deepEqual(
    deployedEdges.find((e) => e.from === "merge" && e.to === "deploy"),
    {
      from: "merge",
      to: "deploy",
      taskId: 36,
      state: "ok",
      fromCard: true,
      toCard: false,
    },
  );
  assert.ok(deployedEdges.some((e) => e.from === "deploy" && e.to === "test"));
});

test("单仓需求部署卡与连线保持原行为：顶层/系统 deploy 生效，未部署不连，已部署从合入连到部署", () => {
  const deploy = {
    environment: "test",
    ref: "main",
    sha: "abc12345",
    status: "success",
    at: "2026-12-23T08:00:00+00:00",
    mapped: true,
  };
  const sys = makeSys(1, { deploy });
  const task = mergedTask(1, { system_id: 1, mr_iid: 61 });
  const r = makeReq([task], { systems: [sys], status: "online", deploy, deploy_on: true });

  assert.equal(stageDeploy(r, sys)?.sha, deploy.sha);
  assert.equal(stageDeploy(r, undefined)?.sha, deploy.sha);
  assert.equal(sysStages(r, sys, [task]).find((s) => s.key === "deploy")?.state, "ok");

  // 旧接口未下发 systems 时 reqSystems 兜底合成系统，部署仍取顶层 req.deploy
  const legacy = makeReq([task], { status: "online", deploy, deploy_on: true });
  assert.equal(reqSystems(legacy).length, 1);
  assert.equal(stageDeploy(legacy, reqSystems(legacy)[0])?.sha, deploy.sha);
  assert.equal(stageDeploy(legacy, undefined)?.sha, deploy.sha);

  const links = stageTransitionLinks(
    { kind: "stage", key: "merge", state: "ok", cards: [task] },
    { kind: "stage", key: "deploy", state: "ok", cards: [] },
  );
  assert.deepEqual(links, [{ taskId: 1, state: "ok", fromCard: true, toCard: false }]);

  // 单仓未部署：部署卡无事件，合入→部署不画悬空线
  const notDeployedSys = makeSys(1, { deploy: null });
  const pending = makeReq([task], {
    systems: [notDeployedSys],
    status: "online",
    deploy: null,
    deploy_on: true,
  });
  assert.equal(stageDeploy(pending, notDeployedSys), null);
  assert.equal(stageDeploy(pending, undefined), null);
  assert.equal(
    sysStages(pending, notDeployedSys, [task]).find((s) => s.key === "deploy")?.state,
    "idle",
  );
  assert.deepEqual(
    stageTransitionLinks(
      { kind: "stage", key: "merge", state: "ok", cards: [task] },
      { kind: "stage", key: "deploy", state: "idle", cards: [] },
    ),
    [],
  );
});

test("历史失败折叠：同仓同轮已合入时旧失败与取消收进汇总，只留合入卡", () => {
  const tasks = [
    makeTask(10, { status: "done", outcome: "merged", mr_iid: 94 }),
    makeTask(11, { status: "failed", mr_iid: null, mr: null, error: "git fetch 失败" }),
    makeTask(12, { status: "failed", mr_iid: null, mr: null, error: "超时" }),
    makeTask(13, { status: "cancelled", mr_iid: null, mr: null }),
    makeTask(14, { status: "failed", mr_iid: null, mr: null, error: "runner 重启" }),
  ];
  const r = makeReq(tasks);
  const { active, folded } = splitFailedHistory(tasks, r, false);
  assert.deepEqual(
    active.map((t) => t.id),
    [10],
  );
  assert.deepEqual(
    folded.map((t) => t.id),
    [11, 12, 14],
  );
});

test("历史失败折叠：当前轮唯一失败仍是主卡，可继续处理", () => {
  const tasks = [makeTask(11, { status: "failed", mr_iid: null, mr: null, error: "超时" })];
  const r = makeReq(tasks);
  const { active, folded } = splitFailedHistory(tasks, r, false);
  assert.deepEqual(
    active.map((t) => t.id),
    [11],
  );
  assert.deepEqual(folded, []);
});

test("历史失败折叠：同轮多次失败无活跃任务时，只留最新一次在主卡", () => {
  const tasks = [
    makeTask(11, { status: "failed", mr_iid: null, mr: null, updated_at: "2026-12-22T01:00:00Z" }),
    makeTask(12, { status: "failed", mr_iid: null, mr: null, updated_at: "2026-12-22T03:00:00Z" }),
    makeTask(13, { status: "failed", mr_iid: null, mr: null, updated_at: "2026-12-22T02:00:00Z" }),
  ];
  const r = makeReq(tasks);
  const { active, folded } = splitFailedHistory(tasks, r, false);
  assert.deepEqual(
    active.map((t) => t.id),
    [12],
  );
  assert.deepEqual(
    folded.map((t) => t.id),
    [11, 13],
  );
});

test("历史失败折叠：旧轮次行全部 failed 折进汇总，不再铺红卡", () => {
  const tasks = [
    makeTask(11, { status: "failed", mr_iid: null, mr: null }),
    makeTask(12, { status: "mr_created" }),
  ];
  const r = makeReq(tasks);
  const { active, folded } = splitFailedHistory(tasks, r, true);
  assert.deepEqual(
    active.map((t) => t.id),
    [12],
  );
  assert.deepEqual(
    folded.map((t) => t.id),
    [11],
  );
});

test("历史失败折叠：不同仓/不同返工轮互不折叠，活跃 sibling 会把失败挤进汇总", () => {
  const s1 = makeSys(1);
  const s2 = makeSys(2);
  const r = makeReq([], { systems: [s1, s2] });
  const crossRepo = [
    makeTask(11, { status: "failed", system_id: 1, mr_iid: null, mr: null }),
    makeTask(12, { status: "failed", system_id: 2, mr_iid: null, mr: null }),
  ];
  assert.deepEqual(
    splitFailedHistory(crossRepo, r, false).active.map((t) => t.id),
    [11, 12],
  );
  assert.deepEqual(splitFailedHistory(crossRepo, r, false).folded, []);

  const crossRound = [
    makeTask(11, { status: "failed", rework_round: 0, mr_iid: null, mr: null }),
    makeTask(12, { status: "mr_created", rework_round: 1 }),
  ];
  const split = splitFailedHistory(crossRound, r, false);
  assert.deepEqual(
    split.active.map((t) => t.id),
    [11, 12],
  );
  assert.deepEqual(split.folded, []);

  const withActive = [
    makeTask(11, { status: "failed", system_id: 1, mr_iid: null, mr: null }),
    makeTask(12, { status: "running", system_id: 1, mr_iid: null, mr: null }),
  ];
  const s = splitFailedHistory(withActive, r, false);
  assert.deepEqual(
    s.active.map((t) => t.id),
    [12],
  );
  assert.deepEqual(
    s.folded.map((t) => t.id),
    [11],
  );
});
