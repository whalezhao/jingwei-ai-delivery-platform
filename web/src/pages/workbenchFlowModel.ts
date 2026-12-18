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
  // 0 = 首轮；>0 = 返工后重新派发的任务
  rework_round?: number;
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
  group_id: number;
  doc_final: boolean;
  plan_final: boolean;
  doc: { version: number; filename: string; time: string | null } | null;
  plan: { version: number; time: string | null } | null;
  plan_egm: boolean;
  review_on: boolean;
  merge_on: boolean;
  owners: string[];
  doc_agent: { id: string; name: string } | null;
  plan_agent: { id: string; name: string } | null;
  // 部署/测试泳道：系统配了环境映射才画 deploy
  deploy_on: boolean;
  deploy: { environment: string; sha: string; at: string | null } | null;
  test?: { status: string; pass_rate: number | null } | null;
  // 方案返工回路：非空表示正在由方案专家修订 / 等复审
  rework?: { round: number; state: string } | null;
  tasks: Task[];
}

export type NodeKey =
  | "doc"
  | "plan"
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

/** 项目配置决定轨道长度：评审/CI 看 audit_prefixes，自动合并看 auto_approve_prefixes；
 *  缺哪段就在 MR 建好后交给负责人（octo 通知），不再画空节点。 */
export function nodeKeys(r: Req): NodeKey[] {
  // Bug 没有需求文档阶段，轨道从方案开始
  const keys: NodeKey[] = r.req_type === "bug" ? ["plan", "dev"] : ["doc", "plan", "dev"];
  if (r.review_on) keys.push("review", "ci");
  if (r.review_on && r.merge_on) keys.push("merge");
  // 部署泳道只给配了环境映射的系统画；测试只在需求上线后才有意义
  if (r.deploy_on) keys.push("deploy");
  if (r.status === "online") keys.push("test");
  keys.push("notify");
  return keys;
}

/** 任务当前所处阶段；终态任务停在收尾（合入/通知）或它失败的那一段 */
export function taskStage(task: Task, r: Req): NodeKey {
  const last: NodeKey = r.review_on && r.merge_on ? "merge" : "notify";
  if (task.outcome === "merged" || task.outcome === "closed") return last;
  if (task.outcome === "failed" || task.status === "failed") {
    if (task.mr?.gate?.startsWith("ci:")) return "ci";
    if (!task.mr_iid) return "dev";
    return r.review_on ? "review" : "notify";
  }
  if (!task.mr_iid && task.status !== "pushed") return "dev";
  if (!r.review_on) return "notify"; // 项目没配 AI 评审：MR 建好就交给负责人
  const m = task.mr;
  if (!m || ["pending", "modify", "failed"].includes(m.verdict)) return "review";
  if (m.gate) return "ci";
  return r.merge_on ? "merge" : "notify";
}

/**
 * 需求轨道节点状态：以「最落后的未终态任务」为当前节点，之前的都已完成、之后都未开始。
 * 部署/测试按需求作用域判定：只有需求已上线且本需求命中了合并后的部署事件才亮 ok。
 */
export function reqStages(r: Req): { key: NodeKey; state: St }[] {
  const keys = nodeKeys(r);
  const state: Record<string, St> = { plan: r.plan_final ? "ok" : "live" };
  if (r.req_type !== "bug") state.doc = "ok";
  const open = r.tasks.filter((task) => !task.outcome && task.status !== "failed");
  if (r.plan_final && open.length) {
    const at = (task: Task) => keys.indexOf(taskStage(task, r));
    const cur = Math.max(keys.indexOf("dev"), Math.min(...open.map(at)));
    const bad = open.some((task) => at(task) === cur && taskBad(task));
    keys.forEach((k, i) => {
      state[k] = i < cur ? "ok" : i === cur ? (bad ? "bad" : "live") : "idle";
    });
  }
  if (r.deploy_on) state.deploy = r.deploy && r.status === "online" ? "ok" : "idle";
  if (keys.includes("test")) state.test = testState(r.test?.status);
  return keys.map((k) => ({ key: k, state: state[k] || "idle" }));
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
  return cut;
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
