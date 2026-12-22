/** 工作台流程图纯逻辑：阶段判定、任务卡分列、连线对应与阶段裁剪（无 React / i18n 依赖）。 */

export interface Mr {
  verdict: string;
  gate: string;
  pipeline_url: string | null;
  flow_state: string;
  target_branch: string;
  summary: string | null;
  issues: number;
  error: string | null;
  created_at: string | null;
  updated_at: string | null;
}
export interface Task {
  id: number;
  code: string;
  title: string | null;
  scope: string | null;
  status: string;
  branch: string | null;
  runner_name: string | null;
  mr_iid: number | null;
  mr_url: string | null;
  error: string | null;
  outcome: string | null;
  created_at: string | null;
  updated_at: string | null;
  agents: { sub: number; events: number } | null;
  mr: Mr | null;
  can_open: boolean;
  // 任务所属仓库；老数据缺省回退需求主系统
  system_id?: number;
  system_name?: string;
  // 0 = 首轮；>0 = 返工后重新派发的任务
  rework_round?: number;
}
export interface SysDeploy {
  environment: string;
  sha: string;
  at: string | null;
}
export interface Sys {
  id: number;
  name: string;
  path?: string;
  role?: string;
  review_on: boolean;
  merge_on: boolean;
  deploy_on: boolean;
  owners?: string[];
  deploy: SysDeploy | null;
  // 方案定稿时按仓库改动点解析：no_change 的仓未建任务；缺省视为 unknown
  scope?: "change" | "no_change" | "unknown" | null;
}
export interface PlanReviewSummary {
  id: number;
  plan_version_id: number | null;
  version?: number | null;
  status: string; // running / done / incomplete / failed
  blockers: number;
  mode?: string | null; // light / egm（旧数据缺省 light）
  created_at: string | null;
}
export interface Req {
  id: number;
  code: string;
  title: string;
  req_type: "requirement" | "bug";
  status: string;
  can_open: boolean;
  claimant_name: string | null;
  created_at: string | null;
  system_id: number;
  system_name: string;
  // 多仓需求：主仓 + RequirementSystem 关联仓；单仓/旧接口缺省回退主系统
  systems?: Sys[];
  group_id: number;
  doc_final: boolean;
  plan_final: boolean;
  doc: { version: number; filename: string; time: string | null } | null;
  plan: { version: number; time: string | null } | null;
  plan_egm: boolean;
  // 最近方案评审（id desc，最多 3 条）；旧接口缺省为空数组
  plan_reviews?: PlanReviewSummary[];
  review_on: boolean;
  merge_on: boolean;
  owners: string[];
  doc_agent: { id: string; name: string } | null;
  plan_agent: { id: string; name: string } | null;
  // 部署/测试泳道：系统配了环境映射才画 deploy
  deploy_on: boolean;
  deploy: { environment: string; sha: string; at: string | null } | null;
  test?: { status: string; pass_rate: number | null } | null;
  // 方案返工回路：round>0 即有返工；state 为空表示修订/复审已结束（进入返工开发或中止）
  rework?: { round: number; state: string | null } | null;
  // Bug 反馈链：父需求（上一轮）与轮次（0=非反馈单）
  parent_requirement_id?: number | null;
  bug_round?: number;
  iteration_branches?: Record<string, string>;
  tasks: Task[];
}

export type NodeKey =
  | "doc"
  | "plan"
  | "plan_review"
  | "dev"
  | "review"
  | "ci"
  | "merge"
  | "deploy"
  | "test"
  | "notify";
export type St = "ok" | "live" | "idle" | "bad";

/** 任务卡能停靠的阶段（部署/测试是需求级节点，不挂任务卡） */
export const TASK_STAGE_KEYS: NodeKey[] = ["dev", "review", "ci", "merge", "notify"];

/** 连线与圆点的动效档位：bad 红闪 / ok 绿实线 / live 蓝虚线流动 / idle 灰静态 */
export function flowCls(task: Task): St {
  if (
    task.status === "failed" ||
    task.mr?.verdict === "failed" ||
    ["ci:failed", "ci:canceled"].includes(task.mr?.gate || "") ||
    task.mr?.flow_state === "conflict_notified"
  )
    return "bad";
  if (task.mr?.flow_state === "merged" || task.status === "done") return "ok";
  if (["queued", "running", "pushed", "reviewing", "cicd", "mr_created"].includes(task.status)) return "live";
  return "idle";
}

export function taskBad(task: Task): boolean {
  return (
    task.status === "failed" ||
    task.outcome === "failed" ||
    task.mr?.verdict === "failed" ||
    ["ci:failed", "ci:canceled"].includes(task.mr?.gate || "") ||
    task.mr?.flow_state === "conflict_notified"
  );
}

/** 测试批次状态 → 泳道节点状态 */
export function testState(s?: string | null): St {
  if (s === "completed") return "ok";
  if (s === "completed_with_failures" || s === "failed" || s === "cancelled") return "bad";
  if (s === "queued" || s === "running") return "live";
  return "idle";
}

/** 最新一条方案评审（旧接口/无评审为 null）。 */
export function latestPlanReview(r: Req): PlanReviewSummary | null {
  const list = r.plan_reviews;
  if (!list?.length) return null;
  return list.reduce((latest, item) => (item.id > latest.id ? item : latest));
}

/** 方案评审归一化模式：旧数据缺省 light，避免误显示成完整 EGM 评审。 */
export function planReviewMode(review?: PlanReviewSummary | null): "light" | "egm" {
  return review?.mode === "egm" ? "egm" : "light";
}

/** 方案评审节点状态：通过=ok，阻塞/失败=bad，进行中=live，无评审/未完成=idle。 */
export function planReviewState(r: Req): St {
  const review = latestPlanReview(r);
  if (!review) return "idle";
  if (review.status === "running") return "live";
  if (review.status === "failed") return "bad";
  if (review.status === "done") return (review.blockers || 0) > 0 ? "bad" : "ok";
  return "idle";
}

export function reqSystems(r: Req): Sys[] {
  if (r.systems?.length) return r.systems;
  return [
    {
      id: r.system_id,
      name: r.system_name,
      role: "primary",
      review_on: r.review_on,
      merge_on: r.merge_on,
      deploy_on: r.deploy_on,
      owners: r.owners,
      deploy: r.deploy,
    },
  ];
}

export function isMultiRepo(r: Req): boolean {
  return reqSystems(r).length > 1;
}

/** 工作台实际展示的关联仓：定稿后 no_change 仓即使有历史任务也隐藏；其余定稿后或已有任务时，
 *  只留有任务或方案标为 change 的仓；定稿前且无任务保持全部关联仓（返工行只留本轮有任务的仓）。 */
export function visibleSystems(r: Req, tasks: Task[] = r.tasks, tasksOnly = false): Sys[] {
  let systems = reqSystems(r);
  if (r.plan_final) systems = systems.filter((sys) => sys.scope !== "no_change");
  if (tasksOnly) return systems.filter((sys) => tasks.some((t) => taskSysId(t, r) === sys.id));
  if (!r.plan_final && !r.tasks.length) return systems;
  return systems.filter(
    (sys) => sys.scope === "change" || tasks.some((t) => taskSysId(t, r) === sys.id),
  );
}

export function taskSysId(task: Task, r: Req): number {
  return task.system_id ?? r.system_id;
}

export function taskSys(task: Task, r: Req): Sys {
  const systems = visibleSystems(r);
  return systems.find((s) => s.id === taskSysId(task, r)) || systems[0];
}

/** 单个仓参与的任务阶段（不含 deploy：部署是需求上线后的独立事件）。 */
export function sysTaskKeys(sys: Sys): NodeKey[] {
  const keys: NodeKey[] = ["dev"];
  if (sys.review_on) keys.push("review", "ci");
  if (sys.review_on && sys.merge_on) keys.push("merge");
  return keys;
}

/** 单个仓在泳道图里的全部阶段，含部署。 */
export function sysForkKeys(sys: Sys): NodeKey[] {
  const keys = sysTaskKeys(sys);
  if (sys.deploy_on) keys.push("deploy");
  return keys;
}

/** 多仓需求分叉阶段的并集（任一可见仓启用就画该列）。 */
export function forkKeys(r: Req): NodeKey[] {
  const systems = visibleSystems(r);
  const keys: NodeKey[] = ["dev"];
  if (systems.some((s) => s.review_on)) keys.push("review", "ci");
  if (systems.some((s) => s.review_on && s.merge_on)) keys.push("merge");
  if (systems.some((s) => s.deploy_on)) keys.push("deploy");
  return keys;
}

/** 项目配置决定轨道长度：评审/CI 看 audit_prefixes，自动合并看 auto_approve_prefixes；
 *  缺哪段就在 MR 建好后交给负责人（octo 通知），不再画空节点。 */
export function nodeKeys(r: Req): NodeKey[] {
  // Bug 没有需求文档阶段，轨道从方案开始
  const keys: NodeKey[] = r.req_type === "bug" ? ["plan", "plan_review"] : ["doc", "plan", "plan_review"];
  if (isMultiRepo(r)) {
    keys.push(...forkKeys(r));
  } else {
    keys.push("dev");
    if (r.review_on) keys.push("review", "ci");
    if (r.review_on && r.merge_on) keys.push("merge");
    // 部署泳道只给配了环境映射的系统画；测试只在需求上线后才有意义
    if (r.deploy_on) keys.push("deploy");
  }
  if (r.status === "online") keys.push("test");
  keys.push("notify");
  return keys;
}

/** 任务当前所处阶段；终态任务停在收尾（合入/通知）或它失败的那一段。
 *  多仓时按任务所属仓的 review_on/merge_on 判定。 */
export function taskStage(task: Task, r: Req, sys?: Sys): NodeKey {
  const reviewOn = sys ? sys.review_on : r.review_on;
  const mergeOn = sys ? sys.merge_on : r.merge_on;
  const last: NodeKey = reviewOn && mergeOn ? "merge" : "notify";
  if (task.outcome === "merged" || task.outcome === "closed") return last;
  if (task.outcome === "failed" || task.status === "failed") {
    if (task.mr?.gate?.startsWith("ci:")) return "ci";
    if (!task.mr_iid) return "dev";
    return reviewOn ? "review" : "notify";
  }
  if (!task.mr_iid && task.status !== "pushed") return "dev";
  if (!reviewOn) return "notify"; // 项目没配 AI 评审：MR 建好就交给负责人
  const m = task.mr;
  if (!m || ["pending", "modify", "failed"].includes(m.verdict)) return "review";
  if (m.gate) return "ci";
  return mergeOn ? "merge" : "notify";
}

/**
 * 需求轨道节点状态：以「最落后的未终态任务」为当前节点，之前的都已完成、之后都未开始。
 * 部署/测试按需求作用域判定：只有需求已上线且本需求命中了合并后的部署事件才亮 ok。
 */
export function reqStages(r: Req): { key: NodeKey; state: St }[] {
  const keys = nodeKeys(r);
  const state: Record<string, St> = { plan: r.plan_final ? "ok" : "live" };
  state.plan_review = planReviewState(r);
  if (r.req_type !== "bug") state.doc = "ok";
  const open = r.tasks.filter((task) => !task.outcome && task.status !== "failed");
  if (r.plan_final && open.length) {
    const at = (task: Task) => keys.indexOf(taskStage(task, r));
    const cur = Math.max(keys.indexOf("dev"), Math.min(...open.map(at)));
    const bad = open.some((task) => at(task) === cur && taskBad(task));
    keys.forEach((k, i) => {
      if (k === "plan_review") return; // 评审里程碑状态由方案评审记录决定，不随开发进度覆盖
      state[k] = i < cur ? "ok" : i === cur ? (bad ? "bad" : "live") : "idle";
    });
  }
  if (r.deploy_on) state.deploy = r.deploy && r.status === "online" ? "ok" : "idle";
  if (keys.includes("test")) state.test = testState(r.test?.status);
  return keys.map((k) => ({ key: k, state: state[k] || "idle" }));
}

function aggregateStates(states: St[]): St {
  if (!states.length) return "idle";
  if (states.includes("bad")) return "bad";
  if (states.includes("live")) return "live";
  if (states.some((s) => s === "ok")) return "ok";
  return "idle";
}

/** 单仓的阶段状态：只看该仓自己的任务/部署，避免未开始的仓把别人拖成 live。 */
export function sysStages(r: Req, sys: Sys, tasks: Task[]): { key: NodeKey; state: St }[] {
  const keys = sysForkKeys(sys);
  const taskKeys = sysTaskKeys(sys);
  const state: Record<string, St> = {};
  const open = tasks.filter((task) => !task.outcome && task.status !== "failed");
  if (r.plan_final && open.length) {
    const at = (task: Task) => {
      const st = taskStage(task, r, sys);
      if (st === "notify") return taskKeys.length;
      const idx = keys.indexOf(st);
      return idx < 0 ? taskKeys.length : idx;
    };
    const cur = Math.max(keys.indexOf("dev"), Math.min(...open.map(at)));
    const bad = open.some((task) => at(task) === cur && taskBad(task));
    keys.forEach((k, i) => {
      if (k === "deploy") return;
      state[k] = i < cur ? "ok" : i === cur ? (bad ? "bad" : "live") : "idle";
    });
  }
  if (sys.deploy_on) state.deploy = sys.deploy && r.status === "online" ? "ok" : "idle";
  return keys.map((k) => ({ key: k, state: state[k] || "idle" }));
}

/** 多仓需求的阶段状态：分叉列取各仓聚合，测试/通知/文档/方案仍是共享节点。 */
export function multiStages(r: Req, tasks: Task[]): { key: NodeKey; state: St }[] {
  const systems = visibleSystems(r, tasks);
  const visibleIds = new Set(systems.map((sys) => sys.id));
  const visibleTasks = tasks.filter((t) => visibleIds.has(taskSysId(t, r)));
  const keys = nodeKeys(r);
  const state: Record<string, St> = { plan: r.plan_final ? "ok" : "live" };
  state.plan_review = planReviewState(r);
  if (r.req_type !== "bug") state.doc = "ok";
  for (const key of forkKeys(r)) {
    const laneStates = systems
      .filter((sys) => sysForkKeys(sys).includes(key))
      .map((sys) => {
        const sysTasks = visibleTasks.filter((t) => taskSysId(t, r) === sys.id);
        return sysStages(r, sys, sysTasks).find((s) => s.key === key)?.state || "idle";
      });
    state[key] = aggregateStates(laneStates);
  }
  const open = visibleTasks.filter((task) => !task.outcome && task.status !== "failed");
  if (r.plan_final && open.length) {
    const atNotify = open.filter((task) => taskStage(task, r, taskSys(task, r)) === "notify");
    if (atNotify.length) state.notify = atNotify.some(taskBad) ? "bad" : "live";
  }
  if (keys.includes("test")) state.test = testState(r.test?.status);
  return keys.map((k) => ({ key: k, state: state[k] || "idle" }));
}

/** 任务在该仓分叉列里最远到达的任务阶段（notify 映射到该仓最后一个任务阶段）。 */
export function taskLaneStage(task: Task, r: Req, sys: Sys): NodeKey {
  const st = taskStage(task, r, sys);
  if (st !== "notify") return st;
  const taskKeys = sysTaskKeys(sys);
  return taskKeys[taskKeys.length - 1];
}

/** 单仓的任务卡分列：开发列保留本轮全部任务卡，后续列保留推进到该阶段的任务卡。 */
export function sysStageCards(tasks: Task[], r: Req, sys: Sys): Partial<Record<NodeKey, Task[]>> {
  const taskKeys = sysTaskKeys(sys);
  const out: Partial<Record<NodeKey, Task[]>> = {};
  for (const task of tasks) {
    const to = taskKeys.indexOf(taskLaneStage(task, r, sys));
    if (to < 0) continue;
    for (let i = 0; i <= to; i++) (out[taskKeys[i]] ||= []).push(task);
  }
  return out;
}

/** 多仓需求的可见阶段裁剪：按各仓任务进度 + 非 idle 节点取连续前缀。 */
export function multiStageCut(
  r: Req,
  tasks: Task[],
  stages: { key: NodeKey; state: St }[],
): number {
  const keys = stages.map((s) => s.key);
  const visibleIds = new Set(visibleSystems(r, tasks).map((sys) => sys.id));
  let cut = -1;
  for (const task of tasks) {
    if (!visibleIds.has(taskSysId(task, r))) continue;
    const sys = taskSys(task, r);
    if (!sys) continue;
    const key = taskLaneStage(task, r, sys);
    const idx = keys.indexOf(key);
    if (idx > cut) cut = idx;
  }
  stages.forEach((s, i) => {
    if (s.state !== "idle" && i > cut) cut = i;
  });
  // 方案节点出现时一并展示紧随其后的方案评审里程碑（即使当前「无评审」）
  const planIdx = keys.indexOf("plan");
  const reviewIdx = keys.indexOf("plan_review");
  if (reviewIdx >= 0 && planIdx >= 0 && cut >= planIdx) cut = Math.max(cut, reviewIdx);
  return cut;
}

/**
 * 任务卡按「已到达的阶段」分列：开发列始终保留本轮全部任务卡（开发完成后不塌成汇总卡），
 * 后续阶段保留推进到该阶段的任务卡，同一任务在相邻阶段按 task.id 一一对应。
 */
export function stageCards(tasks: Task[], r: Req): Partial<Record<NodeKey, Task[]>> {
  const keys = nodeKeys(r);
  const from = keys.indexOf("dev");
  const out: Partial<Record<NodeKey, Task[]>> = {};
  for (const task of tasks) {
    const to = keys.indexOf(taskStage(task, r));
    if (from < 0 || to < from) continue;
    for (let i = from; i <= to; i++) {
      const key = keys[i];
      if (!TASK_STAGE_KEYS.includes(key)) continue;
      (out[key] ||= []).push(task);
    }
  }
  return out;
}

/**
 * 当前行可见阶段的最远下标：到最远任务阶段或最远非 idle 节点为止的连续前缀。
 * 只裁掉尾段；中间空阶段保留，避免连线跨过空阶段。
 */
export function stageCut(
  r: Req,
  tasks: Task[],
  stages: { key: NodeKey; state: St }[],
): number {
  const keys = stages.map((s) => s.key);
  let cut = -1;
  for (const task of tasks) {
    const idx = keys.indexOf(taskStage(task, r));
    if (idx > cut) cut = idx;
  }
  stages.forEach((s, i) => {
    if (s.state !== "idle" && i > cut) cut = i;
  });
  // 方案节点出现时一并展示紧随其后的方案评审里程碑（即使当前「无评审」）
  const planIdx = keys.indexOf("plan");
  const reviewIdx = keys.indexOf("plan_review");
  if (reviewIdx >= 0 && planIdx >= 0 && cut >= planIdx) cut = Math.max(cut, reviewIdx);
  return cut;
}

export type ReworkPhase = "planning" | "reviewing" | "developing" | "done" | "stopped";

/** 返工轮次的展示阶段：state 非空按修订/复审；state 为空时看本轮任务判断开发中/已完成/未派发。 */
export function reworkPhase(r: Req, round: number): ReworkPhase {
  const state = r.rework?.round === round ? r.rework.state : null;
  if (state === "planning" || state === "reviewing") return state;
  const tasks = r.tasks.filter((t) => (t.rework_round ?? 0) === round);
  if (!tasks.length) return "stopped";
  if (tasks.some((t) => !t.outcome && t.status !== "failed")) return "developing";
  return tasks.every((t) => t.outcome === "failed" || t.status === "failed") ? "stopped" : "done";
}

export interface StageLink {
  taskId?: number;
  state: St;
  fromCard: boolean;
  toCard: boolean;
}

/** 相邻两列之间的连线：两侧都有任务卡时按 task.id 一一对接，否则按卡连到列通道。 */
export function stageLinks(
  source: { cards: Task[]; state: St },
  target: { cards: Task[]; state: St },
): StageLink[] {
  const src = source.cards;
  const tgt = target.cards;
  if (src.length && tgt.length) {
    const srcIds = new Set(src.map((t) => t.id));
    const tgtIds = new Set(tgt.map((t) => t.id));
    const shown = new Set<number>();
    const links: StageLink[] = [];
    for (const t of src) {
      if (!tgtIds.has(t.id)) continue;
      shown.add(t.id);
      links.push({ taskId: t.id, state: flowCls(t), fromCard: true, toCard: true });
    }
    for (const t of tgt) {
      if (srcIds.has(t.id) || shown.has(t.id)) continue;
      links.push({ taskId: t.id, state: flowCls(t), fromCard: false, toCard: true });
    }
    if (links.length) return links;
    return [{ state: target.state, fromCard: false, toCard: false }];
  }
  if (src.length) {
    return src.map((t) => ({ taskId: t.id, state: flowCls(t), fromCard: true, toCard: false }));
  }
  if (tgt.length) {
    return tgt.map((t) => ({ taskId: t.id, state: flowCls(t), fromCard: false, toCard: true }));
  }
  return [{ state: target.state, fromCard: false, toCard: false }];
}
