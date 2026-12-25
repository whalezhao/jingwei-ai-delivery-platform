/** 工作台流程图纯逻辑：阶段判定、任务卡分列、连线对应与阶段裁剪（无 React / i18n 依赖）。 */

export interface Mr {
  verdict: string;
  gate: string;
  pipeline_url: string | null;
  flow_state: string;
  target_branch: string;
  title?: string | null;
  summary: string | null;
  issues: number;
  blockers?: number;
  suggestions?: number;
  merge_commit_sha?: string | null;
  error: string | null;
  created_at: string | null;
  updated_at: string | null;
}
export interface CiInfo {
  status: string | null;
  pipeline_id: number | null;
  name: string | null;
  url: string | null;
  duration: number | null;
  updated_at: string | null;
  failed_jobs: { name: string | null; stage: string | null }[];
}
export interface NotifyInfo {
  at: string | null;
  ok: boolean;
  reason: string | null;
  channel: string;
}
export interface Task {
  id: number;
  code: string;
  title: string | null;
  scope: string | null;
  status: string;
  branch: string | null;
  runner_name: string | null;
  expert_name?: string | null;
  mr_iid: number | null;
  mr_url: string | null;
  error: string | null;
  outcome: string | null;
  created_at: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  updated_at: string | null;
  merged_at?: string | null;
  merge_blocker?: string | null;
  notify?: NotifyInfo | null;
  ci?: CiInfo | null;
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
  ref?: string | null;
  sha: string;
  status?: string | null;
  at: string | null;
  // 该部署环境是否配置了 QA 环境映射；false = 部署已成功但未触发测试
  mapped?: boolean;
  // 系统不支持自动部署时，MR 合并后生成的虚拟部署（视为部署成功）
  virtual?: boolean;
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
  updated_at?: string | null;
}
export interface TestSummary {
  status: string;
  pass_rate: number | null;
  task_id?: string | null;
  batch_id?: string | null;
  total?: number;
  passed?: number;
  failed?: number;
  not_run?: number;
  running?: number;
  started_at?: string | null;
  ended_at?: string | null;
  updated_at?: string | null;
  environment?: string | null;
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
  plan: { version: number; time: string | null; chars?: number | null } | null;
  plan_egm: boolean;
  // 全部方案评审（id desc）；旧接口缺省为空数组
  plan_reviews?: PlanReviewSummary[];
  review_on: boolean;
  merge_on: boolean;
  owners: string[];
  doc_agent: { id: string; name: string } | null;
  plan_agent: { id: string; name: string } | null;
  // 部署/测试泳道：系统配了环境映射或命中部署事件时画 deploy
  deploy_on: boolean;
  deploy: SysDeploy | null;
  test?: TestSummary | null;
  notify?: NotifyInfo | null;
  // 方案返工回路：round>0 即有返工；state 为空表示修订/复审已结束（进入返工开发或中止）
  rework?: { round: number; state: string | null } | null;
  // Bug 反馈链：父需求（上一轮）与轮次（0=非反馈单）
  parent_requirement_id?: number | null;
  bug_round?: number;
  // 反馈卡片字段：反馈摘要/父需求信息/父需求上线时的部署（缺就为 null，前端不显示）
  bug_summary?: string | null;
  parent_code?: string | null;
  parent_title?: string | null;
  source_deploy?: SysDeploy | null;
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
  | "test";
/** 任务收尾哨兵：无评审/无合入时任务停在 notify（不占泳道列，卡停在该仓最后一个任务阶段）。 */
export type TaskStageKey = NodeKey | "notify";
/** 泳道图固定阶段列：始终全部显示，不随需求集合增删。 */
export const LANE_ORDER: NodeKey[] = [
  "doc",
  "plan",
  "plan_review",
  "dev",
  "review",
  "ci",
  "merge",
  "deploy",
  "test",
];
export type St = "ok" | "live" | "idle" | "bad";

export function asRecord(value: unknown): Record<string, any> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, any>)
    : {};
}

export function asArray<T = any>(value: unknown): T[] {
  return Array.isArray(value) ? (value.filter((item) => item != null) as T[]) : [];
}

function asString(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : value == null ? fallback : typeof value === "object" ? fallback : String(value);
}

function asNullableString(value: unknown): string | null {
  if (value == null || value === "") return null;
  return typeof value === "string" ? value : typeof value === "object" ? null : String(value);
}

function asNumber(value: unknown, fallback = 0): number {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : fallback;
}

function asNullableNumber(value: unknown): number | null {
  if (value == null || value === "") return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

function asBool(value: unknown, fallback = false): boolean {
  return value == null ? fallback : value === true || value === "true" || value === 1;
}

function asStringList(value: unknown): string[] {
  return asArray(value)
    .filter((item) => typeof item === "string" || typeof item === "number")
    .map((item) => String(item));
}

function normalizeDeploy(value: unknown): SysDeploy | null {
  const raw = asRecord(value);
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  return {
    environment: asString(raw.environment),
    ref: asNullableString(raw.ref),
    sha: asString(raw.sha),
    status: asNullableString(raw.status),
    at: asNullableString(raw.at),
    mapped: typeof raw.mapped === "boolean" ? raw.mapped : undefined,
    virtual: raw.virtual === true ? true : undefined,
  };
}

function normalizeNotify(value: unknown): NotifyInfo | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = asRecord(value);
  return {
    at: asNullableString(raw.at),
    ok: asBool(raw.ok),
    reason: asNullableString(raw.reason),
    channel: asString(raw.channel, "octo"),
  };
}

function normalizeCi(value: unknown): CiInfo | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = asRecord(value);
  return {
    status: asNullableString(raw.status),
    pipeline_id: asNullableNumber(raw.pipeline_id),
    name: asNullableString(raw.name),
    url: asNullableString(raw.url),
    duration: asNullableNumber(raw.duration),
    updated_at: asNullableString(raw.updated_at),
    failed_jobs: asArray(raw.failed_jobs)
      .filter((job) => job && typeof job === "object" && !Array.isArray(job))
      .map((job) => {
        const j = asRecord(job);
        return { name: asNullableString(j.name), stage: asNullableString(j.stage) };
      }),
  };
}

function normalizeSys(raw: unknown): Sys | null {
  const value = asRecord(raw);
  const id = asNullableNumber(value.id);
  if (id == null) return null;
  const scope = value.scope === "change" || value.scope === "no_change" ? value.scope : "unknown";
  return {
    id,
    name: asString(value.name, String(id)),
    path: asNullableString(value.path) ?? undefined,
    role: asNullableString(value.role) ?? undefined,
    review_on: asBool(value.review_on),
    merge_on: asBool(value.merge_on),
    deploy_on: asBool(value.deploy_on),
    owners: asStringList(value.owners),
    deploy: normalizeDeploy(value.deploy),
    scope,
  };
}

function normalizePlanReview(raw: unknown): PlanReviewSummary | null {
  const value = asRecord(raw);
  const id = asNullableNumber(value.id);
  if (id == null) return null;
  return {
    id,
    plan_version_id: asNullableNumber(value.plan_version_id),
    version: asNullableNumber(value.version),
    status: asString(value.status, "incomplete"),
    blockers: asNumber(value.blockers),
    mode: asNullableString(value.mode),
    created_at: asNullableString(value.created_at),
    updated_at: asNullableString(value.updated_at),
  };
}

function normalizeMr(raw: unknown): Mr | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const value = asRecord(raw);
  return {
    verdict: asString(value.verdict, "pending"),
    gate: asString(value.gate),
    pipeline_url: asNullableString(value.pipeline_url),
    flow_state: asString(value.flow_state, "opened"),
    target_branch: asString(value.target_branch),
    title: asNullableString(value.title),
    summary: asNullableString(value.summary),
    issues: asNumber(value.issues),
    blockers: asNullableNumber(value.blockers) ?? undefined,
    suggestions: asNullableNumber(value.suggestions) ?? undefined,
    merge_commit_sha: asNullableString(value.merge_commit_sha),
    error: asNullableString(value.error),
    created_at: asNullableString(value.created_at),
    updated_at: asNullableString(value.updated_at),
  };
}

function normalizeAgents(value: unknown): { sub: number; events: number } | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = asRecord(value);
  return { sub: asNumber(raw.sub), events: asNumber(raw.events) };
}

export function normalizeTask(raw: unknown): Task {
  const value = asRecord(raw);
  const sid = asNullableNumber(value.system_id);
  const systemId = sid != null && sid > 0 ? sid : undefined;
  return {
    id: asNumber(value.id),
    code: asString(value.code),
    title: asNullableString(value.title),
    scope: asNullableString(value.scope),
    status: asString(value.status, "pending"),
    branch: asNullableString(value.branch),
    runner_name: asNullableString(value.runner_name),
    expert_name: asNullableString(value.expert_name),
    mr_iid: asNullableNumber(value.mr_iid),
    mr_url: asNullableString(value.mr_url),
    error: asNullableString(value.error),
    outcome: asNullableString(value.outcome),
    created_at: asNullableString(value.created_at),
    started_at: asNullableString(value.started_at),
    finished_at: asNullableString(value.finished_at),
    updated_at: asNullableString(value.updated_at),
    merged_at: asNullableString(value.merged_at),
    merge_blocker: asNullableString(value.merge_blocker),
    notify: normalizeNotify(value.notify),
    ci: normalizeCi(value.ci),
    agents: normalizeAgents(value.agents),
    mr: normalizeMr(value.mr),
    can_open: asBool(value.can_open, true),
    system_id: systemId,
    system_name: asNullableString(value.system_name) ?? undefined,
    rework_round: asNumber(value.rework_round),
  };
}

function normalizeAgentRef(value: unknown): { id: string; name: string } | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = asRecord(value);
  return { id: asString(raw.id), name: asString(raw.name) };
}

function normalizeIterationBranches(value: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, branch] of Object.entries(asRecord(value))) {
    if (typeof branch === "string") out[key] = branch;
  }
  return out;
}

/** 接口数据兜底归一化：任何字段缺失/null/类型不符/未知枚举都不应让页面渲染抛错。 */
export function normalizeReq(raw: unknown): Req {
  const value = asRecord(raw);
  const rawDoc = asRecord(value.doc);
  const rawPlan = asRecord(value.plan);
  const doc =
    value.doc && typeof value.doc === "object" && !Array.isArray(value.doc)
      ? {
          version: asNumber(rawDoc.version),
          filename: asString(rawDoc.filename),
          time: asNullableString(rawDoc.time),
        }
      : null;
  const plan =
    value.plan && typeof value.plan === "object" && !Array.isArray(value.plan)
      ? {
          version: asNumber(rawPlan.version),
          time: asNullableString(rawPlan.time),
          chars: asNullableNumber(rawPlan.chars),
        }
      : null;
  const rawTest = asRecord(value.test);
  const test =
    value.test && typeof value.test === "object" && !Array.isArray(value.test)
      ? {
          status: asString(rawTest.status),
          pass_rate: asNullableNumber(rawTest.pass_rate),
          task_id: asNullableString(rawTest.task_id),
          batch_id: asNullableString(rawTest.batch_id),
          total: asNullableNumber(rawTest.total) ?? undefined,
          passed: asNullableNumber(rawTest.passed) ?? undefined,
          failed: asNullableNumber(rawTest.failed) ?? undefined,
          not_run: asNullableNumber(rawTest.not_run) ?? undefined,
          running: asNullableNumber(rawTest.running) ?? undefined,
          started_at: asNullableString(rawTest.started_at),
          ended_at: asNullableString(rawTest.ended_at),
          updated_at: asNullableString(rawTest.updated_at),
          environment: asNullableString(rawTest.environment),
        }
      : null;
  const rawRework = asRecord(value.rework);
  const reworkRound = asNumber(rawRework.round);
  const rework =
    value.rework && typeof value.rework === "object" && !Array.isArray(value.rework) && reworkRound > 0
      ? { round: reworkRound, state: asNullableString(rawRework.state) }
      : null;
  const systems = asArray(value.systems)
    .map(normalizeSys)
    .filter((sys): sys is Sys => sys != null);
  return {
    id: asNumber(value.id),
    code: asString(value.code),
    title: asString(value.title),
    req_type: value.req_type === "bug" ? "bug" : "requirement",
    status: asString(value.status, "claimed"),
    can_open: asBool(value.can_open, true),
    claimant_name: asNullableString(value.claimant_name),
    created_at: asNullableString(value.created_at),
    system_id: asNumber(value.system_id),
    system_name: asString(value.system_name),
    systems,
    group_id: asNumber(value.group_id),
    doc_final: asBool(value.doc_final),
    plan_final: asBool(value.plan_final),
    doc,
    plan,
    plan_egm: asBool(value.plan_egm),
    plan_reviews: asArray(value.plan_reviews)
      .map(normalizePlanReview)
      .filter((review): review is PlanReviewSummary => review != null),
    review_on: asBool(value.review_on),
    merge_on: asBool(value.merge_on),
    owners: asStringList(value.owners),
    doc_agent: normalizeAgentRef(value.doc_agent),
    plan_agent: normalizeAgentRef(value.plan_agent),
    deploy_on: asBool(value.deploy_on),
    deploy: normalizeDeploy(value.deploy),
    test,
    notify: normalizeNotify(value.notify),
    rework,
    parent_requirement_id: asNullableNumber(value.parent_requirement_id),
    bug_round: asNumber(value.bug_round),
    bug_summary: asNullableString(value.bug_summary),
    parent_code: asNullableString(value.parent_code),
    parent_title: asNullableString(value.parent_title),
    source_deploy: normalizeDeploy(value.source_deploy),
    iteration_branches: normalizeIterationBranches(value.iteration_branches),
    tasks: asArray(value.tasks)
      .filter((item) => item && typeof item === "object" && !Array.isArray(item))
      .map(normalizeTask),
  };
}

/** 任务卡能停靠的阶段（部署/测试是需求级节点，不挂任务卡） */
export const TASK_STAGE_KEYS: NodeKey[] = ["dev", "review", "ci", "merge"];
/** 任务阶段列（开发/评审/CI/自动合并）未到达且无卡片时只留空槽，不画占位卡 */
export const TASK_COLUMN_KEYS: NodeKey[] = ["dev", "review", "ci", "merge"];
export function showStageSlot(stage: NodeKey, state: St, cards: Task[]): boolean {
  if (asArray(cards).length > 0) return true;
  return !(TASK_COLUMN_KEYS.includes(stage) && state === "idle");
}

/** 连线与圆点的动效档位：bad 红闪 / ok 绿实线 / live 蓝虚线流动 / idle 灰静态 */
export function flowCls(task: Task): St {
  if (!task) return "idle";
  if (
    task.status === "failed" ||
    task.mr?.verdict === "failed" ||
    ["ci:failed", "ci:canceled"].includes(typeof task.mr?.gate === "string" ? task.mr.gate : "") ||
    task.mr?.flow_state === "conflict_notified"
  )
    return "bad";
  if (task.mr?.flow_state === "merged" || task.status === "done") return "ok";
  if (["queued", "running", "pushed", "reviewing", "cicd", "mr_created"].includes(task.status)) return "live";
  return "idle";
}

export function taskBad(task: Task): boolean {
  if (!task) return false;
  return (
    task.status === "failed" ||
    task.outcome === "failed" ||
    task.mr?.verdict === "failed" ||
    ["ci:failed", "ci:canceled"].includes(typeof task.mr?.gate === "string" ? task.mr.gate : "") ||
    task.mr?.flow_state === "conflict_notified"
  );
}

/** 被人工/系统取消的任务不参与流程展示与轮次判定（误派发任务不应多出一排卡）。 */
export function isCancelledTask(task: Task): boolean {
  return task?.status === "cancelled" || task?.outcome === "cancelled";
}

/** 失败/关闭/无 MR 的任务卡不挂任何连线；未取消的仍可作为独立卡展示。 */
export function isLinkableTask(task: Task): boolean {
  if (!task || isCancelledTask(task)) return false;
  if (
    task.status === "failed" ||
    task.outcome === "failed" ||
    task.outcome === "closed" ||
    task.mr?.verdict === "failed" ||
    ["ci:failed", "ci:canceled"].includes(typeof task.mr?.gate === "string" ? task.mr.gate : "") ||
    task.mr?.flow_state === "conflict_notified"
  )
    return false;
  return task.mr_iid != null;
}

/** 过滤出可连线任务卡（保持原有顺序，不改变同列多卡顺序）。 */
export function linkableTasks(tasks: Task[]): Task[] {
  return asArray<Task>(tasks).filter(isLinkableTask);
}

/** 旧轮次行的任务卡不参与任何连线；其余行只保留可连线任务卡。 */
export function rowLinkableTasks(tasks: Task[], historical: boolean): Task[] {
  return historical ? [] : linkableTasks(tasks);
}

export function lastLinkableTask(tasks: Task[]): Task | undefined {
  const list = linkableTasks(tasks);
  return list.length ? list[list.length - 1] : undefined;
}

export interface StageEnd {
  cards?: Task[] | null;
  state?: St;
}

/** 阶段是否已到达：有可显示卡片或状态非 idle。空列/未到达占位不能成为连线终点。 */
export function stageReached(end?: StageEnd | null): boolean {
  return asArray<Task>(end?.cards).length > 0 || (end?.state ?? "idle") !== "idle";
}

/** 后续阶段（部署/测试/通知）入口：每仓/列只取最新有效末卡一条；无有效卡片不连线。 */
export function tailStageLinks(
  source: { cards: Task[]; state: St },
  target: { cards: Task[]; state: St },
): StageLink[] {
  const last = lastLinkableTask(source?.cards);
  if (!last) return [];
  if (!stageReached(target)) return [];
  return [{ taskId: last.id, state: flowCls(last), fromCard: true, toCard: false }];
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
  const list = asArray<PlanReviewSummary>(r?.plan_reviews).filter(
    (item) => item && typeof item === "object" && typeof item.id === "number",
  );
  if (!list.length) return null;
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
  const systems = asArray(r?.systems).filter(
    (sys): sys is Sys => !!sys && typeof sys === "object" && sys.id != null,
  );
  if (systems.length) return systems;
  return [
    {
      id: r?.system_id ?? 0,
      name: r?.system_name ?? "",
      role: "primary",
      review_on: !!r?.review_on,
      merge_on: !!r?.merge_on,
      deploy_on: !!r?.deploy_on,
      owners: asStringList(r?.owners),
      deploy: r?.deploy ?? null,
    },
  ];
}

export function isMultiRepo(r: Req): boolean {
  return reqSystems(r).length > 1;
}

/**
 * 阶段卡展示的部署事件：
 * - 多仓需求每个系统行只认自己的 deploy，未部署就是 null，绝不回退到顶层 req.deploy
 *   （顶层是任一仓的最新部署汇总，回退会把别仓的部署显示到未部署仓上）；
 * - 单仓需求保持原行为：优先系统自己的 deploy，旧接口没有 systems 时回退顶层 req.deploy。
 */
export function stageDeploy(r: Req, sys?: Sys): SysDeploy | null {
  if (isMultiRepo(r)) return sys?.deploy ?? null;
  return sys?.deploy ?? r?.deploy ?? null;
}

/** 工作台实际展示的关联仓：定稿后 no_change 仓即使有历史任务也隐藏；其余定稿后或已有任务时，
 *  只留有任务或方案标为 change 的仓；定稿前且无任务保持全部关联仓（返工行只留本轮有任务的仓）。 */
export function visibleSystems(r: Req, tasks: Task[] = r?.tasks, tasksOnly = false): Sys[] {
  let systems = reqSystems(r);
  const currentTasks = asArray<Task>(tasks).filter(Boolean);
  if (r?.plan_final) systems = systems.filter((sys) => sys.scope !== "no_change");
  if (tasksOnly) return systems.filter((sys) => currentTasks.some((t) => taskSysId(t, r) === sys.id));
  if (!r?.plan_final && !asArray<Task>(r?.tasks).length) return systems;
  return systems.filter(
    (sys) => sys.scope === "change" || currentTasks.some((t) => taskSysId(t, r) === sys.id),
  );
}

export function taskSysId(task: Task, r: Req): number {
  return task?.system_id ?? r?.system_id ?? 0;
}

export function taskSys(task: Task, r: Req): Sys {
  const systems = visibleSystems(r);
  return systems.find((s) => s.id === taskSysId(task, r)) || systems[0] || reqSystems(r)[0];
}

/** 单个仓参与的任务阶段（不含 deploy：部署是需求上线后的独立事件）。 */
export function sysTaskKeys(sys: Sys): NodeKey[] {
  const keys: NodeKey[] = ["dev"];
  if (sys?.review_on) keys.push("review", "ci");
  if (sys?.review_on && sys?.merge_on) keys.push("merge");
  return keys;
}

/** 单个仓在泳道图里的全部阶段，含部署。 */
export function sysForkKeys(sys: Sys): NodeKey[] {
  const keys = sysTaskKeys(sys);
  if (sys?.deploy_on) keys.push("deploy");
  return keys;
}

/** 多仓需求分叉阶段的并集（任一可见仓启用就画该列）。 */
export function forkKeys(r: Req): NodeKey[] {
  const systems = visibleSystems(r);
  const keys: NodeKey[] = ["dev"];
  if (systems.some((s) => !!s.review_on)) keys.push("review", "ci");
  if (systems.some((s) => !!s.review_on && !!s.merge_on)) keys.push("merge");
  if (systems.some((s) => !!s.deploy_on)) keys.push("deploy");
  return keys;
}

/** 全部开发任务已合入（未终态 online 之前，部署/测试阶段仍要显示）。 */
function allTasksMerged(r: Req): boolean {
  const tasks = asArray<Task>(r?.tasks);
  return tasks.length > 0 && tasks.every((t) => t.outcome === "merged");
}
/** 部署/测试阶段对「全部任务已合入」的 confirmed 需求与 online 需求可见。 */
function deployTestOpen(r: Req): boolean {
  return r?.status === "online" || (r?.status === "confirmed" && allTasksMerged(r));
}
/** 项目配置决定轨道长度：评审/CI 看 audit_prefixes，自动合并看 auto_approve_prefixes；
 *  缺哪段就在 MR 建好后交给负责人（octo 通知），不再画空节点。 */
export function nodeKeys(r: Req): NodeKey[] {
  // Bug 没有需求文档阶段，轨道从方案开始
  const keys: NodeKey[] = r?.req_type === "bug" ? ["plan", "plan_review"] : ["doc", "plan", "plan_review"];
  if (isMultiRepo(r)) {
    keys.push(...forkKeys(r));
  } else {
    keys.push("dev");
    if (r?.review_on) keys.push("review", "ci");
    if (r?.review_on && r?.merge_on) keys.push("merge");
    // 部署泳道：配了环境映射或命中部署事件时画；测试在全部任务合入后才有意义
    if (r?.deploy_on) keys.push("deploy");
  }
  if (deployTestOpen(r)) keys.push("test");
  return keys;
}

/** 任务当前所处阶段；终态任务停在收尾（合入或 notify 哨兵）或它失败的那一段。
 *  多仓时按任务所属仓的 review_on/merge_on 判定。 */
export function taskStage(task: Task, r: Req, sys?: Sys): TaskStageKey {
  if (!task) return "dev";
  const reviewOn = sys ? sys.review_on : r?.review_on;
  const mergeOn = sys ? sys.merge_on : r?.merge_on;
  const last: TaskStageKey = reviewOn && mergeOn ? "merge" : "notify";
  if (task.outcome === "merged" || task.outcome === "closed") return last;
  if (task.outcome === "failed" || task.status === "failed") {
    if (typeof task.mr?.gate === "string" && task.mr.gate.startsWith("ci:")) return "ci";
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
  const state: Record<string, St> = { plan: r?.plan_final ? "ok" : "live" };
  state.plan_review = planReviewState(r);
  if (r?.req_type !== "bug") state.doc = "ok";
  const open = asArray<Task>(r?.tasks).filter((task) => !task.outcome && task.status !== "failed");
  if (r?.plan_final && open.length) {
    // notify 哨兵表示任务链已走完，映射到末尾之后：所有已配置阶段都算完成
    const at = (task: Task) => {
      const st = taskStage(task, r);
      return st === "notify" ? keys.length : keys.indexOf(st);
    };
    const cur = Math.max(keys.indexOf("dev"), Math.min(...open.map(at)));
    const bad = open.some((task) => at(task) === cur && taskBad(task));
    keys.forEach((k, i) => {
      if (k === "plan_review") return; // 评审里程碑状态由方案评审记录决定，不随开发进度覆盖
      state[k] = i < cur ? "ok" : i === cur ? (bad ? "bad" : "live") : "idle";
    });
  }
  if (r?.deploy_on) {
    state.deploy =
      r.deploy && deployTestOpen(r)
        ? r.deploy.mapped === false && !r.deploy.virtual
          ? "bad"
          : "ok"
        : "idle";
  }
  if (keys.includes("test")) state.test = testState(r?.test?.status);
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
  const open = asArray<Task>(tasks).filter((task) => !task.outcome && task.status !== "failed");
  if (r?.plan_final && open.length) {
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
  if (sys.deploy_on) {
    state.deploy =
      sys.deploy && deployTestOpen(r)
        ? sys.deploy.mapped === false && !sys.deploy.virtual
          ? "bad"
          : "ok"
        : "idle";
  }
  return keys.map((k) => ({ key: k, state: state[k] || "idle" }));
}

/** 多仓需求的阶段状态：分叉列取各仓聚合，测试/文档/方案仍是共享节点。 */
export function multiStages(r: Req, tasks: Task[]): { key: NodeKey; state: St }[] {
  const taskList = asArray<Task>(tasks);
  const systems = visibleSystems(r, taskList);
  const visibleIds = new Set(systems.map((sys) => sys.id));
  const visibleTasks = taskList.filter((t) => visibleIds.has(taskSysId(t, r)));
  const keys = nodeKeys(r);
  const state: Record<string, St> = { plan: r?.plan_final ? "ok" : "live" };
  state.plan_review = planReviewState(r);
  if (r?.req_type !== "bug") state.doc = "ok";
  for (const key of forkKeys(r)) {
    const laneStates = systems
      .filter((sys) => sysForkKeys(sys).includes(key))
      .map((sys) => {
        const sysTasks = visibleTasks.filter((t) => taskSysId(t, r) === sys.id);
        return sysStages(r, sys, sysTasks).find((s) => s.key === key)?.state || "idle";
      });
    state[key] = aggregateStates(laneStates);
  }
  if (keys.includes("test")) state.test = testState(r?.test?.status);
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
  for (const task of asArray<Task>(tasks)) {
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
  const taskList = asArray<Task>(tasks);
  const keys = stages.map((s) => s.key);
  const visibleIds = new Set(visibleSystems(r, taskList).map((sys) => sys.id));
  let cut = -1;
  for (const task of taskList) {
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

/** 任务阶段在 nodeKeys 里的下标；notify 哨兵落到本需求最后一个任务阶段（merge/ci/dev）。 */
function taskStageIndex(task: Task, r: Req, keys: NodeKey[]): number {
  const st = taskStage(task, r);
  if (st !== "notify") return keys.indexOf(st);
  for (const k of ["merge", "ci", "review", "dev"] as NodeKey[]) {
    const i = keys.indexOf(k);
    if (i >= 0) return i;
  }
  return -1;
}

/**
 * 任务卡按「已到达的阶段」分列：开发列始终保留本轮全部任务卡（开发完成后不塌成汇总卡），
 * 后续阶段保留推进到该阶段的任务卡，同一任务在相邻阶段按 task.id 一一对应。
 */
export function stageCards(tasks: Task[], r: Req): Partial<Record<NodeKey, Task[]>> {
  const keys = nodeKeys(r);
  const from = keys.indexOf("dev");
  const out: Partial<Record<NodeKey, Task[]>> = {};
  for (const task of asArray<Task>(tasks)) {
    const to = taskStageIndex(task, r, keys);
    if (from < 0 || to < from) continue;
    for (let i = from; i <= to; i++) {
      const key = keys[i];
      if (!TASK_STAGE_KEYS.includes(key)) continue;
      (out[key] ||= []).push(task);
    }
  }
  return out;
}

/** 旧轮次行（有返工且本行轮次早于最新轮次）隐藏的阶段：
 *  CI/自动合并已被新轮次 MR 取代，部署/测试等后续阶段归最新轮次行。 */
export const OLD_ROUND_HIDDEN_STAGES: NodeKey[] = ["ci", "merge", "deploy", "test"];

/** 需求最新执行轮次：方案返工轮次与任务 rework_round 取最大（0=未返工；忽略 cancelled 任务）。 */
export function latestReworkRound(r: Req): number {
  const taskRounds = asArray<Task>(r?.tasks)
    .filter((t) => !isCancelledTask(t))
    .map((t) => (t?.rework_round ?? 0) || 0);
  return Math.max(asNumber(r?.rework?.round), ...taskRounds);
}

/** 单个仓的最新有效轮次：忽略 cancelled 误派发任务；该仓无任务时回退 0。 */
export function systemCurrentRound(r: Req, systemId: number): number {
  const rounds = asArray<Task>(r?.tasks)
    .filter((t) => !isCancelledTask(t) && taskSysId(t, r) === systemId)
    .map((t) => (t?.rework_round ?? 0) || 0);
  return rounds.length ? Math.max(...rounds) : 0;
}

/** 最新一轮行里每仓的当前任务：取该仓「最新有效轮次」任务（未返工仓仍保留其上一轮任务）。 */
export function currentFlowTasks(r: Req): Task[] {
  return asArray<Task>(r?.tasks).filter(
    (t) =>
      !isCancelledTask(t) &&
      (t.rework_round ?? 0) === systemCurrentRound(r, taskSysId(t, r)),
  );
}

/** 旧轮次行里的历史任务：只含早于该仓最新有效轮次的非取消任务。 */
export function historicalFlowTasks(r: Req, rowRound: number): Task[] {
  return asArray<Task>(r?.tasks).filter((t) => {
    if (isCancelledTask(t)) return false;
    const taskRound = t.rework_round ?? 0;
    return taskRound === rowRound && rowRound < systemCurrentRound(r, taskSysId(t, r));
  });
}

function isFailedTask(task: Task): boolean {
  return task?.status === "failed" || task?.outcome === "failed";
}

/**
 * 把历史失败任务从主流程卡片里拆出来（同仓同轮已有非失败任务/更晚尝试，或本身就在旧轮次行）。
 * 当前轮唯一/最新的失败仍保留主卡，保证失败可见可处理；取消任务已由调用方过滤。
 */
export function splitFailedHistory(
  tasks: Task[],
  r: Req,
  historical: boolean,
): { active: Task[]; folded: Task[] } {
  const list = asArray<Task>(tasks).filter((t) => !isCancelledTask(t));
  if (!list.some(isFailedTask)) return { active: list, folded: [] };
  const scopeOf = (t: Task) => `${taskSysId(t, r)}:${t.rework_round ?? 0}`;
  const newerAttempt = (t: Task, o: Task) => {
    const a = t.updated_at || "";
    const b = o.updated_at || "";
    return b > a || (b === a && (o.id ?? 0) > (t.id ?? 0));
  };
  const active = list.filter((t) => {
    if (!isFailedTask(t)) return true;
    if (historical) return false;
    const scope = scopeOf(t);
    return !list.some(
      (o) =>
        o.id !== t.id &&
        scopeOf(o) === scope &&
        (!isFailedTask(o) || newerAttempt(t, o)),
    );
  });
  const folded = list.filter((t) => isFailedTask(t) && !active.includes(t));
  return { active, folded };
}

/** 该轮次行是否已被后续轮次取代（仅存在返工时成立）。 */
export function isOldRoundRow(rowRound: number, latestRound: number): boolean {
  return latestRound > 0 && rowRound < latestRound;
}

/** 该阶段在指定轮次行是否应渲染：旧轮次行只保留历史开发/评审，后续阶段归最新轮次行。 */
export function rowHasStage(key: NodeKey, rowRound: number, latestRound: number): boolean {
  return !(isOldRoundRow(rowRound, latestRound) && OLD_ROUND_HIDDEN_STAGES.includes(key));
}

/** 按轮次裁掉旧轮次行的阶段卡片（单仓/多仓共用）。 */
export function filterRowStageCards<T>(
  cards: Partial<Record<NodeKey, T>>,
  rowRound: number,
  latestRound: number,
): Partial<Record<NodeKey, T>> {
  if (!isOldRoundRow(rowRound, latestRound)) return cards;
  const out: Partial<Record<NodeKey, T>> = {};
  for (const [key, value] of Object.entries(cards)) {
    if (rowHasStage(key as NodeKey, rowRound, latestRound)) out[key as NodeKey] = value;
  }
  return out;
}

/** 单仓行按轮次过滤后的任务卡分列。 */
export function rowStageCards(
  r: Req,
  tasks: Task[],
  rowRound: number,
  latestRound: number = latestReworkRound(r),
): Partial<Record<NodeKey, Task[]>> {
  const view = tasks === r?.tasks ? r : { ...r, tasks };
  return filterRowStageCards(stageCards(tasks, view), rowRound, latestRound);
}

/** 多仓某仓行按轮次过滤后的任务卡分列。 */
export function rowSysStageCards(
  tasks: Task[],
  r: Req,
  sys: Sys,
  rowRound: number,
  latestRound: number = latestReworkRound(r),
): Partial<Record<NodeKey, Task[]>> {
  return filterRowStageCards(sysStageCards(tasks, r, sys), rowRound, latestRound);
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
  for (const task of asArray<Task>(tasks)) {
    const idx = taskStageIndex(task, r, keys);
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
  const state = r?.rework?.round === round ? r.rework.state : null;
  if (state === "planning" || state === "reviewing") return state;
  const tasks = asArray<Task>(r?.tasks).filter((t) => (t.rework_round ?? 0) === round);
  if (!tasks.length) return "stopped";
  // 人工停止（cancelled）与失败同样算已结束，不能一直显示开发中
  const ended = (t: Task) => t.status === "failed" || t.status === "cancelled";
  if (tasks.some((t) => !t.outcome && !ended(t))) return "developing";
  return tasks.every((t) => t.outcome === "failed" || ended(t)) ? "stopped" : "done";
}

export interface StageLink {
  taskId?: number;
  state: St;
  fromCard: boolean;
  toCard: boolean;
}

/** 相邻两列之间的连线：两侧都有有效任务卡时按 task.id 一一对接，否则按卡连到列通道。
 *  cancelled / failed / 无 MR / 冲突等任务卡不参与任何连线。 */
export function stageLinks(
  source: { cards: Task[]; state: St },
  target: { cards: Task[]; state: St },
): StageLink[] {
  const src = linkableTasks(source?.cards);
  const tgt = linkableTasks(target?.cards);
  const targetReached = stageReached(target);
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
    return [{ state: target?.state ?? "idle", fromCard: false, toCard: false }];
  }
  if (src.length) {
    // 有卡到空列：目标阶段未到达（空槽/占位）时不画悬空出边
    if (!targetReached) return [];
    return src.map((t) => ({ taskId: t.id, state: flowCls(t), fromCard: true, toCard: false }));
  }
  if (tgt.length) {
    return tgt.map((t) => ({ taskId: t.id, state: flowCls(t), fromCard: false, toCard: true }));
  }
  // 两侧都无有效卡：只保留已到达阶段的列级连线
  if (!targetReached) return [];
  return [{ state: target?.state ?? "idle", fromCard: false, toCard: false }];
}

export interface SysLaneEdge extends StageLink {
  from: NodeKey;
  /** 同仓下一阶段，或共享测试节点（"test"） */
  to: NodeKey;
}

/**
 * 多仓某仓子行的连线（纯函数）：
 * - 同仓相邻阶段串联：进入 deploy 时只从合入末卡连一条，目标阶段未到达（idle 占位）不画悬空边；
 * - 末阶段汇入共享测试节点：末阶段是 deploy 但该仓尚未部署（deploy 未到达）时不产生出边，
 *   避免未部署仓凭空拉一条线到测试；部署到达后从上游合入末卡接出（无有效末卡仍断开）。
 */
export function sysLaneEdges(
  sys: Sys,
  lanes: Map<NodeKey, { cards: Task[]; state: St }>,
  opts: { historical?: boolean; testReached?: boolean; testState?: St } = {},
): SysLaneEdge[] {
  const edges: SysLaneEdge[] = [];
  const historical = !!opts.historical;
  const active = sysForkKeys(sys).filter((key) => lanes.has(key));
  for (let i = 0; i < active.length - 1; i++) {
    const from = active[i];
    const to = active[i + 1];
    const la = lanes.get(from)!;
    const lb = lanes.get(to)!;
    const laCards = rowLinkableTasks(la.cards, historical);
    const lbCards = rowLinkableTasks(lb.cards, historical);
    const source = { cards: laCards, state: la.state };
    const target = { cards: lbCards, state: lb.state };
    const links = to === "deploy" ? tailStageLinks(source, target) : stageLinks(source, target);
    for (const link of links) {
      if (!link.toCard && !stageReached({ cards: lb.cards, state: lb.state })) continue;
      edges.push({ from, to, ...link });
    }
  }
  const lastKey = active[active.length - 1];
  if (!lastKey || historical || !opts.testReached) return edges;
  const lastLane = lanes.get(lastKey)!;
  if (lastKey !== "deploy") {
    const lastTask = lastLinkableTask(lastLane.cards);
    if (!lastTask) return edges; // 无最新有效末卡不接后续阶段
    edges.push({
      from: lastKey,
      to: "test",
      taskId: lastTask.id,
      state: flowCls(lastTask),
      fromCard: true,
      toCard: false,
    });
    return edges;
  }
  if (!stageReached({ cards: lastLane.cards, state: lastLane.state })) return edges;
  const taskKeys = sysForkKeys(sys).filter((key) => key !== "deploy" && lanes.has(key));
  const terminalKey = taskKeys[taskKeys.length - 1];
  const terminalTask = terminalKey ? lastLinkableTask(lanes.get(terminalKey)!.cards) : undefined;
  if (!terminalTask) return edges; // 上游无最新有效末卡不接后续阶段
  edges.push({
    from: lastKey,
    to: "test",
    state: opts.testState ?? "idle",
    fromCard: false,
    toCard: false,
  });
  return edges;
}

export interface StageFlowRef {
  kind: "stage" | "rework" | "req";
  key?: NodeKey;
  state: St;
  cards: Task[];
  historical?: boolean;
  round?: number;
}

export interface ReqFlowNodeMeta {
  id: string;
  reqId: number;
  key: string;
  row: number;
}

/** 需求在图中最新轮次行里指定优先级的节点（Bug 反馈链 source/target 解析）。
 *  先取最大行号，再按 preferred 顺序取，绝不回退到更早历史行。 */
export function resolveLatestReqNode(
  nodes: ReqFlowNodeMeta[],
  reqId: number,
  preferred: string[],
): string | undefined {
  let best: { id: string; row: number; rank: number } | undefined;
  for (const meta of asArray<ReqFlowNodeMeta>(nodes)) {
    if (!meta || meta.reqId !== reqId) continue;
    const rank = preferred.indexOf(meta.key);
    if (rank < 0) continue;
    if (!best || meta.row > best.row || (meta.row === best.row && rank < best.rank)) {
      best = { id: meta.id, row: meta.row, rank };
    }
  }
  return best?.id;
}

/**
 * 单仓行相邻节点的连线规则（纯函数）：
 * - 历史/旧轮次行：只保留阶段节点连线，任何任务卡都不作为端点；
 * - 普通阶段：按 task.id 一一对接，cancelled/failed/无 MR 卡被过滤；
 * - 后续阶段（deploy/test）：只取上一阶段最后一张有效末卡一条；
 * - 返工卡→开发：只连本轮返工任务，未返工仓/其他轮次卡不接返工出边。
 */
export function stageTransitionLinks(prev: StageFlowRef, next: StageFlowRef): StageLink[] {
  if (next.kind !== "stage") return [];
  const historical = !!prev.historical || !!next.historical;
  if (prev.kind === "stage") {
    const prevCards = rowLinkableTasks(prev.cards, historical);
    const targetCards = rowLinkableTasks(next.cards, historical);
    const prevIsTailStage = prev.key === "deploy" || prev.key === "test";
    const targetIsTail = next.key === "deploy" || next.key === "test";
    if (targetIsTail && !prevIsTailStage && !historical) {
      return tailStageLinks(
        { cards: prevCards, state: prev.state },
        { cards: targetCards, state: next.state },
      );
    }
    return stageLinks(
      { cards: prevCards, state: prev.state },
      { cards: targetCards, state: next.state },
    );
  }
  if (prev.kind === "rework") {
    const rwRound = prev.round ?? 0;
    const roundCards = rowLinkableTasks(next.cards, historical).filter(
      (t) => (t.rework_round ?? 0) === rwRound,
    );
    const hasRoundTasks = asArray<Task>(next.cards).some(
      (t) => (t.rework_round ?? 0) === rwRound,
    );
    if (roundCards.length && !historical) {
      return stageLinks({ cards: [], state: "idle" }, { cards: roundCards, state: next.state });
    }
    if (!stageReached(next)) return [];
    return hasRoundTasks || !asArray<Task>(next.cards).length
      ? [{ state: next.state, fromCard: false, toCard: false }]
      : [];
  }
  return stageReached(next) ? [{ state: next.state, fromCard: false, toCard: false }] : [];
}
