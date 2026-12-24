/** QA（aster 测试后台）客户端：独立 origin，带同一个 vega_token，401 回登录页。 */

import i18n from "./i18n";
import { detailText, goLogin, token } from "./api";
import { fmtDur } from "./lib/time";

const BASE = (
  import.meta.env.VITE_QA_API_BASE || (import.meta.env.DEV ? "http://localhost:8100" : "")
).replace(/\/+$/, "");

/** QA 服务根地址：报告截图等静态资源不走 qa()，需要自己拼绝对地址。 */
export const qaBase = BASE;

export class QaError extends Error {
  status: number;
  constructor(status: number, msg: string) {
    super(msg);
    this.status = status;
  }
}

const DEFAULT_TIMEOUT_MS = 30_000;
export type QaOptions = RequestInit & { timeoutMs?: number };

export async function qa<T = any>(path: string, opts: QaOptions = {}): Promise<T> {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, signal, ...init } = opts;
  const headers: Record<string, string> = { ...(init.headers as any) };
  if (token.get()) headers["Authorization"] = `Bearer ${token.get()}`;
  if (init.body && !(init.body instanceof FormData)) headers["Content-Type"] = "application/json";

  const ctrl = new AbortController();
  let timedOut = false;
  let timer: number | undefined;
  if (timeoutMs > 0) {
    timer = window.setTimeout(() => {
      timedOut = true;
      ctrl.abort();
    }, timeoutMs);
  }
  const onAbort = () => ctrl.abort();
  if (signal) {
    if (signal.aborted) ctrl.abort();
    else signal.addEventListener("abort", onAbort, { once: true });
  }

  try {
    let r: Response;
    try {
      r = await fetch(BASE + path, { ...init, headers, signal: ctrl.signal });
    } catch (e) {
      if (timedOut) throw new QaError(0, i18n.t("common.timeout"));
      if (signal?.aborted) throw e;
      throw new QaError(0, i18n.t("qa.unreachable"));
    }
    if (r.status === 401) {
      token.clear();
      goLogin();
      throw new QaError(401, i18n.t("errors.notLoggedIn"));
    }
    if (!r.ok) {
      let msg = `HTTP ${r.status}`;
      try {
        const d = await r.json();
        msg = detailText(d?.detail) || detailText(d?.message) || msg;
      } catch {
        /* ignore */
      }
      throw new QaError(r.status, msg);
    }
    if (r.status === 204) return undefined as T;
    try {
      return (await r.json()) as T;
    } catch (e) {
      if (timedOut) throw new QaError(0, i18n.t("common.timeout"));
      throw e;
    }
  } finally {
    if (timer !== undefined) window.clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
  }
}

/** 读 SSE：后端发 `event: delta|done|error` + 一行 JSON。 */
export async function qaStream(
  path: string,
  body: unknown,
  onEvent: (event: string, data: any) => void,
  opts: { signal?: AbortSignal } = {},
): Promise<void> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token.get()) headers["Authorization"] = `Bearer ${token.get()}`;
  const r = await fetch(BASE + path, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
    signal: opts.signal,
  });
  if (r.status === 401) {
    token.clear();
    goLogin();
    throw new QaError(401, i18n.t("errors.notLoggedIn"));
  }
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try {
      const d = await r.json();
      msg = detailText(d?.detail) || detailText(d?.message) || msg;
    } catch {
      /* ignore */
    }
    throw new QaError(r.status, msg);
  }
  const reader = r.body?.getReader();
  if (!reader) return;
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut = buffer.indexOf("\n\n");
    while (cut >= 0) {
      const frame = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      let event = "message";
      let data = "";
      for (const line of frame.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7).trim();
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (data) {
        try {
          onEvent(event, JSON.parse(data));
        } catch {
          /* 残缺帧直接丢，下一帧还能用 */
        }
      }
      cut = buffer.indexOf("\n\n");
    }
  }
}

export interface QaSystem {
  id: number;
  group_id: number;
  /** 所属项目 id（调试台按项目选环境/占槽位），未挂项目时为空 */
  project_id?: number | null;
  name: string;
  path: string;
  has_model_config: boolean;
  model_health: {
    status: string;
    model_name: string | null;
    message: string | null;
    latency_ms: number | null;
    source: string;
    checked_at: string | null;
  } | null;
}

export interface QaFeature {
  id: string;
  system_id: number;
  name: string;
  description: string | null;
  requirement_id: number | null;
  parent_id?: string | null;
  stage: string;
  released_at: string | null;
}

export interface QaCase {
  id: string;
  feature_id: string;
  name: string;
  description: string | null;
  yaml_content: string;
  priority: string | null;
  defect_ids: string | null;
  stage_override: string | null;
  is_active: boolean;
  effective_stage: string;
  system_id: number | null;
  version_no: number | null;
  steps?: {
    case: string;
    case_index: number;
    index: number;
    kind: string;
    text: string;
  }[];
}

export interface QaCaseVersion {
  id: string;
  version_no: number;
  name: string;
  yaml_content: string;
  priority: string | null;
  is_active: boolean;
  change_source: string;
  change_note: string | null;
  created_at: string;
}

export type QaVarMode = "fixed" | "random_string" | "random_number";

export interface QaVar {
  id: string;
  key: string;
  value: string | null;
  value_mode?: QaVarMode;
  random_length?: number | null;
  is_secret: boolean;
  value_set: boolean;
  description: string | null;
}

export interface QaEnv {
  id: string;
  project_id: number;
  name: string;
  /** 不可变编码；旧版 vega 没有该字段 */
  code?: string | null;
  base_url: string | null;
  /** 浏览器出站代理；由执行器使用 */
  proxy_url?: string | null;
  /** 部署配置里的网络出口 code */
  proxy_option?: string | null;
  is_default: boolean;
  variables: QaVar[];
  health_ok?: boolean | null;
  health_checked_at?: string | null;
  health_message?: string | null;
}

export interface QaModelConfig {
  configured: boolean;
  missing: string[];
  model_name: string | null;
  model_family: string | null;
  base_url: string | null;
  init_config_json: string | null;
  api_key_set: boolean;
  reasoning_enabled: boolean | null;
  token_quota: number | null;
  month_tokens_used: number;
  model_health: QaSystem["model_health"];
}

export interface QaBatch {
  id: string;
  task_id: string | null;
  task_name: string | null;
  task_type: string | null;
  task_status: string | null;
  task_feature_count: number;
  task_case_count: number;
  requirement_id?: number | null;
  requirement_code?: string | null;
  requirement_title?: string | null;
  deploy_event_id?: number | null;
  ai_status: string | null;
  ai_verdict: string | null;
  system_id: number;
  name: string;
  trigger: string;
  environment_name: string | null;
  pinned: boolean;
  parent_batch_id: string | null;
  created_at: string;
  created_by_name: string | null;
  started_at: string | null;
  ended_at: string | null;
  duration_ms: number;
  runs: number;
  total: number;
  passed: number;
  failed: number;
  excluded_runs: number;
  status: string;
  features: { feature_id: string; name: string; stage: string; total: number; passed: number; failed: number }[];
}

export interface QaTask {
  id: string;
  system_id: number;
  system_name: string | null;
  group_id: number | null;
  requirement_id: number | null;
  requirement_code: string | null;
  requirement_title: string | null;
  name: string;
  type: string;
  description: string | null;
  status: string;
  retry_count: number;
  environment_name: string | null;
  case_selection_mode: string;
  created_by: number | null;
  created_by_name: string | null;
  created_at: string | null;
  feature_count: number;
  case_count: number;
  last_batch_id: string | null;
  last_batch_status: string | null;
  last_run_at: string | null;
  environment_code?: string | null;
  gate_enabled?: boolean;
  gate_min_pass_rate?: number | null;
  gate_fail_on_p0?: boolean;
}

export interface QaTaskList {
  items: QaTask[];
  total: number;
}

export interface QaRunItem {
  id: string;
  system_id: number | null;
  system_name: string | null;
  status: string;
  total: number | null;
  passed: number | null;
  failed: number | null;
  duration_ms: number | null;
  model_name: string | null;
  failure_kind: string | null;
  environment_name: string | null;
  report_available: boolean;
  started_at: string | null;
  shard_index: number | null;
  shard_count: number | null;
}

export interface QaBatchDetail extends QaBatch {
  run_items: QaRunItem[];
}

export interface QaSummary {
  requirement_id: number;
  status: string;
  task_id: string | null;
  batch_id: string | null;
  total: number;
  passed: number;
  failed: number;
  not_run: number;
  running: number;
  pass_rate: number | null;
  started_at: string | null;
  ended_at: string | null;
  updated_at: string | null;
}

/** 需求卡里的执行记录（run 维度） */
export interface QaTestRun {
  run_id: string;
  batch_id: string;
  task_id: string;
  name: string | null;
  trigger: string | null;
  environment_name: string | null;
  status: string;
  total: number;
  passed: number;
  failed: number;
  created_at: string | null;
  started_at: string | null;
  ended_at: string | null;
}

export interface QaWorkerStatus {
  workers: {
    id: string;
    hostname: string | null;
    pid: number | null;
    slots: number;
    started_at: string | null;
    heartbeat_at: string | null;
    age_seconds: number;
    active_runs: number;
  }[];
  stale_workers: number;
  queued_runs: number;
  active_runs: number;
  max_concurrent_runs: number;
  worker_stale_seconds: number;
  avg_duration_ms: number | null;
  oldest_queue_seconds: number | null;
}

export interface QaPreflight {
  checks: {
    key: string;
    ok: boolean;
    severity: string;
    message: string;
    overridable: boolean;
    system_id: number | null;
    system_name: string | null;
  }[];
  can_run: boolean;
  environment_name: string;
}

/** 百分比展示：0.8734 → 87.3%；null → — */
export const pct = (v: number | null | undefined) =>
  v == null ? "—" : `${(v * 100).toFixed(1)}%`;

/** 毫秒 → 时长文本（与 kit.fmtDur 统一：12s / 1m 05s / 1h 02m） */
export const dur = fmtDur;

// ------------------------------------------------------------ 执行报告（v2 结构）

export interface QaReportKeyframe {
  id: string;
  url: string;
  time: number | null;
  label: string;
  kind: string;
}

export interface QaReportTask {
  index: number;
  type: string;
  subType: string;
  title: string;
  detail: string;
  status: string;
  durationMs: number | null;
  start: number | null;
  end: number | null;
  error: string | null;
  thought: string;
  reasoning: string;
  usage: unknown;
  param: unknown;
  output: unknown;
  log: unknown;
}

export interface QaReportExecution {
  id: string;
  name: string;
  status: string;
  start: number | null;
  end: number | null;
  durationMs: number | null;
  tasks: QaReportTask[];
}

export interface QaReportStep {
  id: string;
  index: number;
  phase: string;
  node: string;
  title: string;
  status: string;
  durationMs: number | null;
  startedAt: string | null;
  endedAt: string | null;
  summary: string;
  thought: string;
  error: string | null;
  notRunReason: string;
  continuedAfterError: boolean;
  synthetic: boolean;
  keyframes: QaReportKeyframe[];
  executions: QaReportExecution[];
  param: unknown;
  outputData: unknown;
  metrics: unknown;
}

export interface QaReportAttempt {
  index: number;
  status: string;
  durationMs: number | null;
  startedAt: string | null;
  endedAt: string | null;
}

export interface QaReportCase {
  id: string;
  name: string;
  caseIndex: number;
  caseUuid: string | null;
  runId: string | null;
  status: string;
  durationMs: number | null;
  attemptCount: number;
  attempts: QaReportAttempt[];
  steps: QaReportStep[];
}

export interface QaReportProject {
  id: string;
  name: string;
  projectName: string;
  runId: string | null;
  status: string;
  durationMs: number | null;
  shardIndex: number | null;
  shardCount: number | null;
  cases: QaReportCase[];
}

export interface QaReportModel {
  model: string;
  description: string;
  calls: number;
  promptTokens: number;
  cachedInput: number;
  completionTokens: number;
  totalTokens: number;
  timeCost: number;
}

export interface QaReportSource {
  runId: string | null;
  projectName: string;
  status: string;
  startedAt: string | null;
  durationMs: number | null;
  shardIndex: number | null;
  shardCount: number | null;
}

export interface QaReportData {
  version: number;
  kind: string;
  legacy: boolean;
  generatedAt: string;
  group: { name: string; description: string; sdkVersion: string; deviceType: string };
  stats: {
    projects: number;
    cases: number;
    passed: number;
    failed: number;
    notRun: number;
    steps: number;
    keyframes: number;
    start: number | null;
    end: number | null;
    durationMs: number | null;
    modelCallTimeMs: number;
    tokens: { prompt: number; cached: number; completion: number; total: number };
    models: QaReportModel[];
  };
  sources: QaReportSource[];
  projects: QaReportProject[];
}

/** 报告页头部需要的执行元信息（/api/runs/{id}） */
export interface QaRunDetail {
  id: string;
  task_id?: string | null;
  batch_id: string | null;
  system_id?: number;
  status: string;
  midscene_status?: string | null;
  exit_code?: number | null;
  model_name: string | null;
  report_available: boolean;
  report_url?: string | null;
  environment_id?: string | null;
  environment_name: string | null;
  environment_base_url?: string | null;
  started_at: string | null;
  ended_at: string | null;
  duration_ms: number | null;
  total: number | null;
  passed: number | null;
  failed: number | null;
  not_run?: number | null;
  passed_after_retry?: number | null;
  final_pass_rate?: number | null;
  first_pass_rate?: number | null;
  error_message?: string | null;
  failure_kind?: string | null;
  work_dir?: string | null;
  ai_calls?: number;
  ai_total_tokens?: number;
  ai_cost_ms?: number;
  progress?: { done: number; total: number; percent: number };
}

export interface QaRunCase {
  id: string;
  test_case_id: string | null;
  source_path: string | null;
  name: string | null;
  case_index: number;
  status: string;
  attempt_count: number;
  passed_after_retry: boolean;
}

// ============================================================================
// 以下是 2026-11 从 aster-qa 同步过来的能力：流程编排 / 调试台 / 项目设置。
// 契约保持 aster 的路径（去掉了 team 维度）；vega 的 project 是数字 id，
// 流程、用例、环境等实体仍是 UUID 字符串。
// ============================================================================

/** 项目 id：vega 的 project.id 是数字，后端也可能以字符串返回。 */
export type QaProjectId = number | string;

/** 流转响应体没有 JSON 时（下载、上传）也走同一套鉴权与错误处理。 */
async function qaRaw(path: string, opts: RequestInit = {}): Promise<Response> {
  const headers: Record<string, string> = { ...(opts.headers as any) };
  if (token.get()) headers["Authorization"] = `Bearer ${token.get()}`;
  if (opts.body && !(opts.body instanceof FormData)) headers["Content-Type"] = "application/json";
  let r: Response;
  try {
    r = await fetch(BASE + path, { ...opts, headers });
  } catch {
    throw new QaError(0, i18n.t("qa.unreachable"));
  }
  if (r.status === 401) {
    token.clear();
    goLogin();
    throw new QaError(401, i18n.t("errors.notLoggedIn"));
  }
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try {
      const d = await r.json();
      msg = detailText(d?.detail) || detailText(d?.message) || msg;
    } catch {
      /* 非 JSON 错误体 */
    }
    throw new QaError(r.status, msg);
  }
  return r;
}

async function qaUpload<T>(path: string, form: FormData): Promise<T> {
  const r = await qaRaw(path, { method: "POST", body: form });
  return (await r.json()) as T;
}

// ---------------------------------------------------------------- 流程编排

export interface QaFlowEdge {
  case_id: string;
  depends_on_case_id: string;
}

export type QaFlowConditionOp = "eq" | "ne" | "contains" | "gt" | "lt";

export interface QaFlowCondition {
  variable: string;
  op: QaFlowConditionOp;
  value: string | number | boolean;
}

/** 项目下可编排的用例叶子。 */
export interface QaCaseOption {
  id: string;
  feature_id: string;
  name: string;
  priority: string | null;
}

/** 只用来把用例按功能分组显示；后端没有该接口时前端降级为平铺。 */
export interface QaProjectFeature {
  id: string;
  name: string;
  parent_id?: string | null;
}

export interface QaFlowNode {
  case_id: string;
  name: string;
  feature_id: string;
  feature_name: string;
  priority: string | null;
  position: number;
  x: number | null;
  y: number | null;
  condition: QaFlowCondition | null;
  repeat_count: number;
  depends_on: string[];
}

export interface QaFlowNodeInput {
  case_id: string;
  x?: number | null;
  y?: number | null;
  condition?: QaFlowCondition | null;
  repeat_count?: number;
}

export interface QaFlowSummary {
  id: string;
  project_id: QaProjectId;
  name: string;
  description: string | null;
  node_count: number;
  edge_count: number;
  current_version_no: number;
  updated_at: string;
}

export interface QaFlowDetail {
  id: string;
  project_id: QaProjectId;
  name: string;
  description: string | null;
  current_version_no: number;
  nodes: QaFlowNode[];
  edges: QaFlowEdge[];
  layers: string[][];
}

export interface QaFlowInput {
  name: string;
  description?: string | null;
  nodes: QaFlowNodeInput[];
  edges: QaFlowEdge[];
}

export type QaFlowChangeSource = "create" | "manual" | "rollback";

export interface QaFlowVersion {
  version_no: number;
  name: string;
  change_source: QaFlowChangeSource;
  change_note: string | null;
  created_at: string;
  node_count: number;
  edge_count: number;
}

export interface QaFlowRunResult {
  task_id: string;
  batches: { batch_id: string; environment_name: string | null; run_ids: string[] }[];
}

const pid = (projectId: QaProjectId) => encodeURIComponent(String(projectId));

export const listQaFlows = (projectId: QaProjectId) =>
  qa<QaFlowSummary[]>(`/api/projects/${pid(projectId)}/case-flows`);

export const getQaFlow = (flowId: string) => qa<QaFlowDetail>(`/api/case-flows/${flowId}`);

export const createQaFlow = (projectId: QaProjectId, input: QaFlowInput) =>
  qa<QaFlowSummary>(`/api/projects/${pid(projectId)}/case-flows`, {
    method: "POST",
    body: JSON.stringify(input),
  });

export const updateQaFlow = (flowId: string, input: QaFlowInput) =>
  qa<QaFlowSummary>(`/api/case-flows/${flowId}`, {
    method: "PUT",
    body: JSON.stringify(input),
  });

export const deleteQaFlow = (flowId: string) =>
  qa<void>(`/api/case-flows/${flowId}`, { method: "DELETE" });

export const listQaFlowVersions = (flowId: string) =>
  qa<QaFlowVersion[]>(`/api/case-flows/${flowId}/versions`);

export const rollbackQaFlow = (flowId: string, versionNo: number) =>
  qa<QaFlowSummary>(`/api/case-flows/${flowId}/rollback/${versionNo}`, { method: "POST" });

/** 空数组表示用项目所有已启用环境。 */
export const runQaFlow = (flowId: string, environmentNames: string[] = []) =>
  qa<QaFlowRunResult>(`/api/case-flows/${flowId}/run`, {
    method: "POST",
    body: JSON.stringify({ environment_names: environmentNames }),
  });

export const listQaProjectCases = (projectId: QaProjectId) =>
  qa<QaCaseOption[]>(`/api/projects/${pid(projectId)}/cases`);

export const listQaProjectFeatures = (projectId: QaProjectId) =>
  qa<QaProjectFeature[]>(`/api/projects/${pid(projectId)}/features`);

// ---------------------------------------------------------------- 调试台

export interface QaPlaygroundPrompt {
  node: string;
  type: string;
  prompt?: string;
  ms?: number;
  params?: Record<string, unknown>;
  reason?: string;
}

export interface QaPlaygroundPrefix {
  yaml: string;
  caseIndex: number;
  /** 目标步骤的 1-based 序号 */
  stepNo: number;
}

export interface QaPlaygroundSessionInput {
  projectId: QaProjectId;
  environmentId?: string | null;
  pageUrl?: string | null;
  prefix?: QaPlaygroundPrefix | null;
  /** 同一个用例/草稿的标识：重复点调试时复用未结束的会话 */
  contextKey?: string | null;
}

export interface QaPlaygroundSessionRef {
  id: string;
  /** 该会话独占的 Playground UI 地址（容器池分配） */
  url: string;
}

export interface QaPlaygroundSessionResult {
  ok: boolean;
  existing?: boolean;
  replay?: { prompts: QaPlaygroundPrompt[] } | null;
  session?: QaPlaygroundSessionRef | null;
}

export interface QaPlaygroundSessionStatus {
  status: "idle" | "starting" | "ready" | "failed";
  id?: string | null;
  error?: string | null;
  started_at?: string | null;
}

export interface QaPlaygroundDebugger {
  container: number;
  slot: number;
  control_port: number;
  ui_port?: number | null;
  status: "idle" | "busy" | "failed" | "offline";
  label?: string | null;
  started_at?: string | null;
  error?: string | null;
  duration_ms?: number | null;
  owner?: string | null;
  project_id?: QaProjectId | null;
  can_release?: boolean;
}

export interface QaPlaygroundHistory {
  container: number;
  slot: number;
  id: string;
  label?: string | null;
  startedAt: string | null;
  endedAt: string | null;
  reason: string | null;
}

export interface QaPlaygroundPool {
  total: number;
  busy: number;
  idle: number;
  offline: number;
  debuggers: QaPlaygroundDebugger[];
  recent: QaPlaygroundHistory[];
}

export const createQaPlaygroundSession = (input: QaPlaygroundSessionInput) =>
  qa<QaPlaygroundSessionResult>("/api/playground/sessions", {
    method: "POST",
    body: JSON.stringify({
      project_id: input.projectId,
      environment_id: input.environmentId ?? null,
      url: input.pageUrl?.trim() || null,
      prefix_yaml: input.prefix?.yaml ?? null,
      case_index: input.prefix?.caseIndex ?? null,
      step_no: input.prefix?.stepNo ?? null,
      context_key: input.contextKey ?? null,
    }),
  });

export const getQaPlaygroundSession = (sessionId: string) =>
  qa<QaPlaygroundSessionStatus>(`/api/playground/sessions/${encodeURIComponent(sessionId)}`);

export const keepaliveQaPlaygroundSession = (sessionId: string) =>
  qa<void>(`/api/playground/sessions/${encodeURIComponent(sessionId)}/keepalive`, {
    method: "POST",
  });

export const completeQaPlaygroundSession = (sessionId: string) =>
  qa<void>(`/api/playground/sessions/${encodeURIComponent(sessionId)}/completed`, {
    method: "POST",
  });

export const closeQaPlaygroundSession = (sessionId: string) =>
  qa<void>(`/api/playground/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });

export const releaseMyQaPlaygroundSessions = () =>
  qa<{ released: number }>("/api/playground/sessions/release-mine", { method: "POST" });

export const getQaPlaygroundPool = () => qa<QaPlaygroundPool>("/api/playground/pool");

export const releaseQaPlaygroundSlot = (container: number, slot: number) =>
  qa<void>(`/api/playground/pool/${container}/${slot}/release`, { method: "POST" });

// ---------------------------------------------------------------- 环境

export interface QaProxyOption {
  code: string;
  name: string;
}

export interface QaEnvironmentInput {
  name: string;
  base_url?: string | null;
  proxy_url?: string | null;
  proxy_option?: string | null;
}

export interface QaVarInput {
  key: string;
  value?: string | null;
  value_mode?: QaVarMode;
  random_length?: number | null;
  is_secret?: boolean;
  description?: string | null;
  clear?: boolean;
}

export interface QaProbeResult {
  ok: boolean;
  message: string;
  checked_at: string | null;
  http_status: number | null;
  title: string | null;
}

export const getQaProxyOptions = () => qa<QaProxyOption[]>("/api/proxy-options");

export const listQaEnvironments = (projectId: QaProjectId) =>
  qa<QaEnv[]>(`/api/projects/${pid(projectId)}/environments`);

export const createQaEnvironment = (projectId: QaProjectId, input: QaEnvironmentInput) =>
  qa<QaEnv>(`/api/projects/${pid(projectId)}/environments`, {
    method: "POST",
    body: JSON.stringify(input),
  });

export const updateQaEnvironment = (environmentId: string, input: Partial<QaEnvironmentInput>) =>
  qa<QaEnv>(`/api/environments/${environmentId}`, {
    method: "PATCH",
    body: JSON.stringify(input),
  });

export const deleteQaEnvironment = (environmentId: string) =>
  qa<void>(`/api/environments/${environmentId}`, { method: "DELETE" });

export const setQaEnvironmentVariables = (environmentId: string, variables: QaVarInput[]) =>
  qa<QaEnv>(`/api/environments/${environmentId}/variables`, {
    method: "PUT",
    body: JSON.stringify({ variables }),
  });

export const probeQaEnvironment = (environmentId: string) =>
  qa<QaProbeResult>(`/api/environments/${environmentId}/probe`, { method: "POST" });

// ---------------------------------------------------------------- 数据源

export type QaDataSourceDialect = "mysql" | "oceanbase" | "postgres";

export interface QaEnvironmentDataSource {
  id: string;
  environment_id: string;
  name: string;
  dialect: QaDataSourceDialect;
  host: string;
  port: number;
  database: string;
  username: string;
  ssl: boolean;
  charset: string;
  connect_timeout_ms: number;
  statement_timeout_ms: number;
  max_rows: number;
  password_set: boolean;
}

export interface QaProjectDataSource extends QaEnvironmentDataSource {
  environment_name: string;
}

export interface QaDataSourceInput {
  name: string;
  dialect: QaDataSourceDialect;
  host: string;
  port: number;
  database: string;
  username: string;
  password?: string | null;
  ssl: boolean;
  charset: string;
  connect_timeout_ms: number;
  statement_timeout_ms: number;
  max_rows: number;
}

export interface QaDataSourceTestResult {
  ok: boolean;
  latency_ms: number | null;
  server_version: string | null;
  message: string | null;
}

export const listQaProjectDataSources = (projectId: QaProjectId) =>
  qa<QaProjectDataSource[]>(`/api/projects/${pid(projectId)}/datasources`);

export const listQaEnvironmentDataSources = (environmentId: string) =>
  qa<QaEnvironmentDataSource[]>(`/api/environments/${environmentId}/datasources`);

export const createQaEnvironmentDataSource = (
  environmentId: string,
  input: QaDataSourceInput,
) =>
  qa<QaEnvironmentDataSource>(`/api/environments/${environmentId}/datasources`, {
    method: "POST",
    body: JSON.stringify(input),
  });

export const updateQaEnvironmentDataSource = (
  environmentId: string,
  dataSourceId: string,
  input: QaDataSourceInput,
) =>
  qa<QaEnvironmentDataSource>(
    `/api/environments/${environmentId}/datasources/${dataSourceId}`,
    { method: "PUT", body: JSON.stringify(input) },
  );

export const deleteQaEnvironmentDataSource = (environmentId: string, dataSourceId: string) =>
  qa<void>(`/api/environments/${environmentId}/datasources/${dataSourceId}`, {
    method: "DELETE",
  });

/** id 有值表示测试已保存的数据源；否则用表单里的值直接测。 */
export const testQaEnvironmentDataSource = (
  environmentId: string,
  input: QaDataSourceInput & { id?: string },
) =>
  qa<QaDataSourceTestResult>(`/api/environments/${environmentId}/datasources/test`, {
    method: "POST",
    body: JSON.stringify(input),
  });

// ---------------------------------------------------------------- 文件/资产

export interface QaProjectFile {
  id: string;
  project_id: QaProjectId;
  environment_id: string;
  key: string;
  original_name: string;
  content_type: string | null;
  size: number;
  sha256: string;
  description: string | null;
  created_by_name: string | null;
  created_at: string;
  updated_at: string;
  can_delete: boolean;
}

export interface QaProjectFilePage {
  items: QaProjectFile[];
  total: number;
}

export const listQaEnvironmentFiles = (
  environmentId: string,
  params: { limit: number; offset: number },
) =>
  qa<QaProjectFilePage>(
    `/api/environments/${environmentId}/files?limit=${params.limit}&offset=${params.offset}`,
  );

export const uploadQaEnvironmentFile = (
  environmentId: string,
  input: { key: string; file: File; description?: string; replace?: boolean },
) => {
  const form = new FormData();
  form.append("key", input.key);
  form.append("file", input.file);
  if (input.description) form.append("description", input.description);
  if (input.replace) form.append("replace", "true");
  return qaUpload<QaProjectFile>(`/api/environments/${environmentId}/files`, form);
};

export const deleteQaEnvironmentFile = (environmentId: string, fileId: string) =>
  qa<void>(`/api/environments/${environmentId}/files/${fileId}`, { method: "DELETE" });

/** 下载要带 Authorization，不能用裸 <a href>。 */
export async function downloadQaEnvironmentFile(
  environmentId: string,
  file: QaProjectFile,
): Promise<void> {
  const r = await qaRaw(`/api/environments/${environmentId}/files/${file.id}`);
  const blob = await r.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = file.original_name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

// ---------------------------------------------------------------- 项目级模型配置

/** 与系统级配置同构；后端没有项目级接口时会 404，页面据此引导到系统级配置。 */
export const getQaProjectModelConfig = (projectId: QaProjectId) =>
  qa<QaModelConfig>(`/api/projects/${pid(projectId)}/model-config`);

export const saveQaProjectModelConfig = (
  projectId: QaProjectId,
  input: Partial<QaModelConfig> & {
    api_key?: string;
    clear_api_key?: boolean;
    clear_reasoning?: boolean;
    clear_token_quota?: boolean;
  },
) =>
  qa<QaModelConfig>(`/api/projects/${pid(projectId)}/model-config`, {
    method: "PUT",
    body: JSON.stringify(input),
  });

export const testQaProjectModelConfig = (
  projectId: QaProjectId,
  input: { model_name?: string | null; base_url?: string | null; api_key?: string },
) =>
  qa<{ ok: boolean; message: string; latency_ms: number }>(
    `/api/projects/${pid(projectId)}/model-config/test`,
    { method: "POST", body: JSON.stringify(input) },
  );

// ---------------------------------------------------------------- OpenAPI 导入

export interface QaOpenApiOperation {
  id: string;
  method: string;
  path: string;
  summary: string | null;
  feature: string;
  existing: boolean;
  changes: string[];
}

export interface QaOpenApiPreview {
  title: string;
  version: string | null;
  total: number;
  existing: number;
  operations: QaOpenApiOperation[];
}

export interface QaOpenApiImportResult {
  /** 后端若返回变更明细则优先使用；否则页面回退展示预览里的 changes */
  changes?: string[];
  feature_id: string | null;
  feature_name: string | null;
  features_created: number;
  cases_created: number;
  cases_updated: number;
  cases_skipped: number;
}

export const previewQaOpenApi = (projectId: QaProjectId, spec: string) =>
  qa<QaOpenApiPreview>(`/api/projects/${pid(projectId)}/openapi/preview`, {
    method: "POST",
    body: JSON.stringify({ spec }),
  });

export const importQaOpenApi = (
  projectId: QaProjectId,
  spec: string,
  operationIds: string[],
  featureId?: string | null,
  generateNegative = false,
) =>
  qa<QaOpenApiImportResult>(`/api/projects/${pid(projectId)}/openapi/import`, {
    method: "POST",
    body: JSON.stringify({
      spec,
      operation_ids: operationIds,
      feature_id: featureId ?? null,
      generate_negative: generateNegative,
    }),
  });

// ---------------------------------------------------------------- 定时任务

export interface QaTaskSchedule {
  id: string;
  task_id: string;
  cron: string;
  timezone: string;
  enabled: boolean;
  next_run_at: string | null;
  last_run_at: string | null;
  last_batch_id: string | null;
  last_status: "queued" | "skipped_overlap" | "failed" | null;
  last_error: string | null;
  overlap_skipped: number;
}

export const getQaTaskSchedule = (taskId: string) =>
  qa<QaTaskSchedule | null>(`/api/tasks/${taskId}/schedule`);

export const saveQaTaskSchedule = (
  taskId: string,
  input: { cron: string; timezone: string; enabled: boolean },
) =>
  qa<QaTaskSchedule>(`/api/tasks/${taskId}/schedule`, {
    method: "PUT",
    body: JSON.stringify(input),
  });

export const deleteQaTaskSchedule = (taskId: string) =>
  qa<void>(`/api/tasks/${taskId}/schedule`, { method: "DELETE" });