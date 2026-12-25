import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent, ReactNode } from "react";
import type { Graph as G6Graph, GraphData } from "@antv/g6";
import { useTranslation } from "react-i18next";
import {
  Bug,
  ClipboardCheck,
  Code2,
  FileCheck2,
  FileText,
  FlaskConical,
  GitMerge,
  GitPullRequest,
  Lightbulb,
  ListChecks,
  Rocket,
  RotateCcw,
  type LucideIcon,
} from "lucide-react";
import dayjs from "dayjs";
import i18n, { type MsgKey } from "../i18n";
import EgmMark from "../components/EgmMark";
import Badge, { type BadgeTone } from "../ui/Badge";
import { toast } from "../ui/toast";
import {
  LANE_ORDER,
  flowCls,
  currentFlowTasks,
  historicalFlowTasks,
  isCancelledTask,
  isMultiRepo,
  normalizeReq,
  latestPlanReview,
  latestReworkRound,
  multiStageCut,
  multiStages,
  reqStages,
  reqSystems,
  resolveLatestReqNode,
  reworkPhase,
  rowHasStage,
  rowLinkableTasks,
  rowStageCards,
  rowSysStageCards,
  showStageSlot,
  splitFailedHistory,
  stageCut,
  stageDeploy,
  stageReached,
  stageTransitionLinks,
  sysForkKeys,
  sysLaneEdges,
  sysStages,
  taskLaneStage,
  taskSys,
  taskSysId,
  visibleSystems,
  type NodeKey,
  type PlanReviewSummary,
  type Req,
  type StageFlowRef,
  type St,
  type Sys,
  type Task,
} from "./workbenchFlowModel";

export type { Mr, Req, Task } from "./workbenchFlowModel";

/**
 * 工作台流程图：G6 5 画布 + React 节点。
 * 每个需求一行：需求卡 → 阶段卡/任务卡（任务并进它当前所处的阶段），
 * 阶段按节点状态给连线上色、流动。位置由本文件手算（按行、贴底对齐），
 * 高度先离屏量一次真实 DOM，避免卡片被裁；5s 轮询只换数据，视图不跳。
 */

const fmtT = (s?: string | null) => (s ? dayjs(s).format("MM-DD HH:mm") : null);
const fullT = (s?: string | null) => (s ? dayjs(s).format("YYYY-MM-DD HH:mm:ss") : "—");
const REQ_STATUS: Record<string, [BadgeTone, MsgKey]> = {
  pool: ["neutral", "workbench.reqStatus.pool"],
  claimed: ["info", "workbench.reqStatus.claimed"],
  confirmed: ["success", "workbench.reqStatus.confirmed"],
  archived: ["neutral", "workbench.reqStatus.archived"],
  online: ["violet", "workbench.reqStatus.online"],
};
const TASK_STATUS: Record<string, MsgKey> = {
  pending: "workbench.taskStatus.pending",
  queued: "workbench.taskStatus.queued",
  running: "workbench.taskStatus.running",
  pushed: "workbench.taskStatus.pushed",
  mr_created: "workbench.taskStatus.mr_created",
  reviewing: "workbench.taskStatus.reviewing",
  cicd: "workbench.taskStatus.cicd",
  done: "workbench.taskStatus.done",
  failed: "workbench.taskStatus.failed",
};

const NODE_LABEL: Record<NodeKey, MsgKey> = {
  doc: "workbench.node.doc",
  plan: "workbench.node.plan",
  plan_review: "workbench.node.plan_review",
  dev: "workbench.node.dev",
  review: "workbench.node.review",
  ci: "workbench.node.ci",
  merge: "workbench.node.merge",
  deploy: "workbench.node.deploy",
  test: "workbench.node.test",
};

/** 需求轨道节点（带展示标签）；状态计算见 workbenchFlowModel.reqStages */
function reqNodes(r: Req): { key: NodeKey; label: MsgKey; state: St }[] {
  return reqStages(r).map((n) => ({ key: n.key, label: NODE_LABEL[n.key], state: n.state }));
}

const STEP_TEXT: Record<string, MsgKey> = {
  ok: "workbench.step.ok",
  live: "workbench.step.live",
  bad: "workbench.step.bad",
  idle: "workbench.step.idle",
};
/** 专家卡片的角色说明 */
const EXPERT_ROLE: Record<string, MsgKey> = {
  doc: "workbench.expert.doc",
  plan: "workbench.expert.plan",
  dev: "workbench.expert.dev",
};

/** 方案评审的展示文案：状态 + 模式（旧数据缺省轻量评审）。 */
function reviewResultText(review: PlanReviewSummary | null): string {
  if (!review) return i18n.t("workbench.planReview.none");
  if (review.status === "running") return i18n.t("workbench.planReview.running");
  if (review.status === "done")
    return (Number(review.blockers) || 0) > 0
      ? i18n.t("workbench.planReview.blockers", { n: review.blockers, count: review.blockers })
      : i18n.t("workbench.planReview.passed");
  if (review.status === "failed") return i18n.t("workbench.planReview.failed");
  return i18n.t("workbench.planReview.incomplete");
}
function reviewModeText(review: PlanReviewSummary | null): string {
  return i18n.t(
    review?.mode === "egm" ? "workbench.planReview.modeEgm" : "workbench.planReview.modeLight",
  );
}

const stageTone = (state: St): BadgeTone =>
  state === "ok" ? "success" : state === "live" ? "info" : state === "bad" ? "danger" : "neutral";
const joinParts = (...parts: (string | null | undefined | false)[]): string | null => {
  const list = parts.filter(Boolean) as string[];
  return list.length ? list.join(" · ") : null;
};
const fmtDur = (sec?: number | null): string | null => {
  if (sec == null || !Number.isFinite(sec) || sec < 0) return null;
  const s = Math.round(sec);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
};
const spanDur = (a?: string | null, b?: string | null): string | null => {
  if (!a || !b) return null;
  const ms = dayjs(b).valueOf() - dayjs(a).valueOf();
  return Number.isFinite(ms) && ms >= 0 ? fmtDur(ms / 1000) : null;
};
const fmtPct = (rate?: number | null): string | null => {
  if (rate == null || !Number.isFinite(rate)) return null;
  return `${Math.round(rate * 100)}%`;
};
const shortSha = (sha?: string | null, n = 8): string | null => (sha ? sha.slice(0, n) : null);

/** 每个错误只在所属阶段卡显示一次：CI 门禁失败→CI，评审未过→评审，关单→合并，其余→开发 */
function errorStage(task: Task, r: Req, sys?: Sys): NodeKey | null {
  if (!task.error) return null;
  const gate = typeof task.mr?.gate === "string" ? task.mr.gate : "";
  if (gate === "ci:failed" || gate === "ci:canceled") return "ci";
  if (task.mr?.verdict === "failed" || task.mr?.verdict === "modify") return "review";
  if (task.mr?.flow_state === "conflict_notified") return "merge";
  const lane = () => taskLaneStage(task, r, sys || taskSys(task, r));
  if (task.outcome === "closed") return lane();
  const reviewOn = sys ? sys.review_on : r.review_on;
  if (task.mr_iid && reviewOn) return "review";
  if (task.mr_iid) return lane();
  return "dev";
}

/** 自动合并卡点原因（后端已给 merge_blocker；旧接口缺省时按现有字段回退） */
function mergeBlockerKey(task: Task): string | null {
  if (task.merge_blocker) return task.merge_blocker;
  const m = task.mr;
  if (!m) return null;
  if (m.flow_state === "conflict_notified") return "conflict";
  if (m.flow_state === "hold_not_mergeable") return "hold";
  if (m.flow_state === "empty_mr_skipped") return "empty_mr";
  if (task.outcome === "closed") return "closed";
  if (m.verdict === "failed") return "review_failed";
  if (m.verdict === "modify") return "review_modify";
  if (m.verdict === "pending" || !m.verdict) return "review_pending";
  if (m.gate) return m.gate;
  if (m.error) return "error";
  return null;
}
function mergeBlockerLabel(blocker: string): string {
  if (blocker.startsWith("ci:")) {
    return i18n.t("workbench.stage.ciNotGreen", { status: blocker.slice(3) });
  }
  const map: Record<string, MsgKey> = {
    closed: "workbench.stage.blockerClosed",
    conflict: "workbench.stage.blockerConflict",
    hold: "workbench.stage.blockerHold",
    empty_mr: "workbench.stage.blockerEmptyMr",
    review_failed: "workbench.stage.blockerReviewFailed",
    review_modify: "workbench.stage.blockerReviewModify",
    review_pending: "workbench.stage.blockerReviewPending",
    error: "workbench.stage.blockerError",
  };
  return map[blocker] ? i18n.t(map[blocker]) : blocker;
}
function ciStatusOf(task: Task): string | null {
  const ci = task.ci;
  if (ci?.status) return ci.status;
  const m = task.mr;
  const gate = typeof m?.gate === "string" ? m.gate : "";
  if (gate.startsWith("ci:")) return gate.slice(3);
  // 初审 gate 为空且当时有流水线，说明已绿（与后端 ci 口径一致）
  if (m && !gate && m.pipeline_url && ["approve", "modify"].includes(m.verdict)) return "success";
  return null;
}

type FlowCtx = {
  onOpenReq: (r: Req) => void;
  onOpenTask: (task: Task) => void;
  /** Bug 反馈卡里的父需求链接 */
  onOpenReqById?: (id: number) => void;
  /** 测试用例阶段卡跳 QA 详情 */
  onOpenQa?: (r: Req) => void;
  /** 多仓部署阶段卡跳该系统部署页 */
  onOpenDeploy?: (sys: Sys) => void;
  /** 展开/收起开发列里折叠的历史失败任务 */
  onToggleFold?: (key: string) => void;
};
type LaneModel = {
  system: Sys;
  cards: Task[];
  state: St;
  expert: string | null;
  /** 该仓本轮全部任务：各阶段列按同一顺序渲染，当前列没有卡片的任务用透明占位卡保持同行 */
  slots?: Task[];
  /** 非开发列补一个透明专家位，避免开发列的专家把卡片顶低导致跨列错位 */
  expertPad?: string | null;
  /** 该仓不参与当前分叉阶段，只占一个同高槽位维持各列仓库子行对齐 */
  spacer?: boolean;
  /** 被取代/旧轮次的历史失败任务：默认折叠成一行汇总，不占主流程红卡 */
  foldedTasks?: Task[];
  foldOpen?: boolean;
  foldKey?: string;
};
type FlowStage = {
  kind: "stage";
  req: Req;
  key: NodeKey;
  label: MsgKey;
  state: St;
  cards: Task[];
  expert: string | null;
  /** 多仓需求的分叉阶段：同一阶段节点内按仓库分子行 */
  multi?: boolean;
  lanes?: LaneModel[];
  /** 行标识：多仓子行槽高按行统计，返工轮之间不互相撑高 */
  rowKey?: string;
  /** 各仓子行的统一高度：同一行内取该仓各阶段最高值，保证子行跨阶段对齐 */
  laneSlots?: Record<number, number>;
  /** 每个任务卡中心在本节点内的归一化 y（0..1），用来挂一一对应的连线端口 */
  cardPorts?: Record<number, number>;
  /** 每个任务卡底边在本节点内的归一化 y（0..1），用来把返工回返箭头锚到卡片底边 */
  cardBottoms?: Record<number, number>;
  /** 单仓行本轮全部任务：有卡片的列按同一顺序渲染，缺失任务用透明占位卡保持同行 */
  taskSlots?: Task[];
  /** 单仓行非开发列补透明专家位 */
  expertPad?: string | null;
  /** 每个仓子行中心在本节点内的归一化 y（0..1） */
  lanePorts?: Record<number, number>;
  /** 历史/被取代轮次行：卡片仅作历史展示，不参与任何连线 */
  historical?: boolean;
  /** 单仓开发列折叠的历史失败任务 */
  foldedTasks?: Task[];
  foldOpen?: boolean;
  foldKey?: string;
};
type FlowDatum =
  | { kind: "req"; req: Req }
  | { kind: "rework"; req: Req; round: number; historical?: boolean }
  | FlowStage;

/** 统一阶段卡骨架：阶段色左框 + 阶段图标 + 状态 badge + 右上本阶段时间 + 主行 + 专属行 + 底部主操作 */
type CardStage = NodeKey | "req" | "rework" | "bug";
type CardAction = {
  label: string;
  href?: string;
  onClick?: () => void;
  denied?: boolean;
  title?: string;
};
function CardShell({
  stage,
  state,
  badge,
  time,
  timeTitle,
  main,
  mainTitle,
  rows,
  error,
  action,
  onClick,
  cardId,
  ghost,
  className,
  title,
}: {
  stage: CardStage;
  state: St;
  badge: ReactNode;
  time?: string | null;
  timeTitle?: string;
  main: ReactNode;
  mainTitle?: string;
  rows?: (ReactNode | null | undefined | false)[];
  error?: string | null;
  action?: CardAction | null;
  onClick?: () => void;
  cardId?: number;
  ghost?: boolean;
  className?: string;
  title?: string;
}) {
  const Icon =
    stage === "req" ? FileText : stage === "rework" ? RotateCcw : stage === "bug" ? Bug : LANE_ICON[stage];
  const rowList = (rows || []).filter(
    (row) => row !== null && row !== undefined && row !== false && row !== "",
  );
  const onKeyDown = onClick
    ? (e: ReactKeyboardEvent<HTMLDivElement>) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onClick();
        }
      }
    : undefined;
  const runAction = () => {
    if (action?.denied) {
      toast.info(i18n.t("errors.denied"));
      return;
    }
    action?.onClick?.();
  };
  return (
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- 仅 onClick 存在时通过展开属性设 role=button/tabIndex=0，并配 Enter/Space 处理
    <div
      className={`wb-card wb-stage st-${stage} s-${state}${className ? ` ${className}` : ""}`}
      data-card-id={ghost ? undefined : cardId}
      aria-hidden={ghost || undefined}
      style={ghost ? { visibility: "hidden" } : undefined}
      title={title}
      {...(onClick ? { role: "button", tabIndex: 0 } : {})}
      aria-label={
        onClick
          ? (title ?? mainTitle ?? (typeof main === "string" ? main : undefined))
          : undefined
      }
      onClick={
        onClick
          ? (event) => {
              if ((event.target as HTMLElement).closest("a,button")) return;
              onClick();
            }
          : undefined
      }
      onKeyDown={onKeyDown}
    >
      <div className="wb-stage-head">
        <span className="wb-stage-id">
          <Icon className="wb-stage-icon" size={12} strokeWidth={1.9} aria-hidden />
          <Badge tone={stageTone(state)} className="wb-stage-badge">
            {badge}
          </Badge>
        </span>
        {time && (
          <span className="wb-stage-time" title={timeTitle ?? fullT(time)}>
            {fmtT(time)}
          </span>
        )}
      </div>
      <div
        className="wb-stage-main"
        title={mainTitle ?? (typeof main === "string" ? main : undefined)}
      >
        {main}
      </div>
      {rowList.map((row, i) => (
        <div className="wb-stage-row" key={i} title={typeof row === "string" ? row : undefined}>
          {row}
        </div>
      ))}
      {error && (
        <div className="wb-error" title={error}>
          ⚠ {error}
        </div>
      )}
      {action && (
        <div className="wb-stage-action">
          {action.href ? (
            <a
              className="wb-stage-link"
              href={action.href}
              target="_blank"
              rel="noreferrer"
              title={action.title}
              onClick={(e) => e.stopPropagation()}
            >
              {action.label} ↗
            </a>
          ) : (
            <button
              type="button"
              className="wb-stage-link"
              title={action.title}
              onClick={(e) => {
                e.stopPropagation();
                runAction();
              }}
            >
              {action.label}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** 任务卡：按所在列渲染本阶段专属字段；跨阶段信息不再重复贴 chip */
function TaskStageCard({
  task,
  stage,
  r,
  sys,
  ctx,
  ghost,
}: {
  task: Task;
  stage: NodeKey;
  r: Req;
  sys?: Sys;
  ctx: FlowCtx;
  ghost?: boolean;
}) {
  const { t } = useTranslation();
  const openTask = () => (task.can_open ? ctx.onOpenTask(task) : toast.info(t("errors.denied")));
  const err = errorStage(task, r, sys) === stage ? task.error : null;
  const timeTitle = t("workbench.createdUpdated", {
    created: fullT(task.created_at),
    updated: fullT(task.updated_at),
  });

  if (stage === "dev") {
    const failed = task.status === "failed" || task.outcome === "failed";
    const closed = task.outcome === "closed";
    const done = task.outcome === "merged" || task.status === "done";
    const st: St = failed
      ? "bad"
      : closed
        ? "idle"
        : done
          ? "ok"
          : ["queued", "running", "pushed", "reviewing", "cicd", "mr_created"].includes(task.status)
            ? "live"
            : "idle";
    const badge = failed
      ? t("workbench.stage.devFailed")
      : closed
        ? t("workbench.stage.devCancelled")
        : done
          ? t("workbench.stage.devDone")
          : task.status === "pending"
            ? t("workbench.stage.devPending")
            : task.status === "queued"
              ? t("workbench.stage.devQueued")
              : t("workbench.stage.devRunning");
    const startT = task.started_at || task.created_at;
    const endT = task.finished_at || (done || failed || closed ? task.updated_at : null);
    const dur = spanDur(startT, endT);
    return (
      <CardShell
        stage="dev"
        state={st}
        badge={badge}
        time={startT || task.updated_at}
        timeTitle={timeTitle}
        main={
          <>
            <span className="mono">{task.code}</span>
            {task.title ? ` · ${task.title}` : ""}
          </>
        }
        mainTitle={task.scope || task.title || task.code}
        rows={[
          joinParts(
            task.branch ? `${t("workbench.stage.branch")} ${task.branch}` : null,
            task.expert_name ? `${t("workbench.stage.expert")} ${task.expert_name}` : null,
          ),
          joinParts(
            task.runner_name
              ? `runner ${task.runner_name}`
              : ["pending", "queued"].includes(task.status)
                ? t("workbench.queued")
                : null,
            dur ? `${t("workbench.stage.duration")} ${dur}` : null,
          ),
          task.agents
            ? `${t("workbench.stage.agents")} ${t("workbench.stage.events", {
                sub: task.agents.sub,
                events: task.agents.events,
              })}`
            : null,
        ]}
        error={err}
        action={{ label: t("workbench.stage.openTask"), onClick: openTask, denied: !task.can_open }}
        onClick={openTask}
        cardId={task.id}
        ghost={ghost}
      />
    );
  }

  if (stage === "review") {
    const m = task.mr;
    const hasMr = !!task.mr_iid || !!m;
    const st: St = !hasMr
      ? "idle"
      : !m
        ? "live"
        : m.verdict === "approve"
          ? "ok"
          : ["modify", "failed"].includes(m.verdict)
            ? "bad"
            : "live";
    const badge = !m
      ? hasMr
        ? t("workbench.stage.reviewPending")
        : t("workbench.stage.reviewNone")
      : m.verdict === "approve"
        ? t("workbench.stage.reviewApprove")
        : m.verdict === "modify"
          ? t("workbench.stage.reviewModify")
          : m.verdict === "failed"
            ? t("workbench.stage.reviewFailed")
            : t("workbench.stage.reviewPending");
    const total = m?.issues ?? 0;
    const blockers = m?.blockers ?? 0;
    const suggestions = m?.suggestions ?? Math.max(0, total - blockers);
    const openMr = () => {
      if (task.mr_url) window.open(task.mr_url, "_blank", "noreferrer");
      else openTask();
    };
    const action: CardAction | null = m
      ? task.mr_url
        ? { label: t("workbench.stage.openMr"), href: task.mr_url }
        : { label: t("workbench.stage.reviewReport"), onClick: openTask, denied: !task.can_open }
      : null;
    return (
      <CardShell
        stage="review"
        state={st}
        badge={badge}
        time={m?.updated_at || m?.created_at || task.updated_at}
        timeTitle={timeTitle}
        main={
          hasMr ? (
            <>
              <span className="mono">MR !{task.mr_iid}</span>
              {m?.title || task.title ? ` · ${m?.title || task.title}` : ""}
            </>
          ) : (
            t("workbench.stage.mrNone")
          )
        }
        rows={
          m
            ? [
                t("workbench.stage.issueCounts", { total, blockers, suggestions }),
                m.summary,
                joinParts(
                  m.created_at ? `${t("workbench.stage.submittedAt")} ${fmtT(m.created_at)}` : null,
                  m.updated_at ? `${t("workbench.stage.doneAt")} ${fmtT(m.updated_at)}` : null,
                ),
              ]
            : []
        }
        error={err}
        action={action}
        onClick={hasMr ? openMr : openTask}
        cardId={task.id}
        ghost={ghost}
      />
    );
  }

  if (stage === "ci") {
    const ci = task.ci;
    const m = task.mr;
    const status = ciStatusOf(task);
    const failed = ["failed", "canceled"].includes(status || "");
    const liveStatus = [
      "running",
      "pending",
      "created",
      "preparing",
      "waiting_for_resource",
      "manual",
      "scheduled",
    ].includes(status || "");
    const st: St = !status
      ? "idle"
      : status === "success"
        ? "ok"
        : failed
          ? "bad"
          : liveStatus
            ? "live"
            : "idle";
    const badge = !status
      ? t("workbench.stage.ciNone")
      : status === "success"
        ? t("workbench.stage.ciSuccess")
        : failed
          ? t("workbench.stage.ciFailed")
          : liveStatus
            ? t("workbench.stage.ciRunning")
            : status;
    const url = ci?.url || m?.pipeline_url || null;
    const main = ci?.name
      ? ci.name
      : ci?.pipeline_id != null
        ? t("workbench.stage.pipelineNo", { id: ci.pipeline_id })
        : url
          ? t("workbench.stage.pipeline")
          : t("workbench.stage.noPipeline");
    const failJobs = (ci?.failed_jobs || [])
      .map((job) => [job.stage, job.name].filter(Boolean).join("/"))
      .filter(Boolean);
    return (
      <CardShell
        stage="ci"
        state={st}
        badge={badge}
        time={ci?.updated_at || m?.updated_at}
        timeTitle={timeTitle}
        main={main}
        rows={[
          failJobs.length ? `${t("workbench.stage.failedJob")} ${failJobs.join("、")}` : null,
          ci?.duration != null
            ? `${t("workbench.stage.duration")} ${fmtDur(ci.duration) || `${ci.duration}s`}`
            : null,
          ci?.updated_at ? `${t("workbench.stage.updated")} ${fmtT(ci.updated_at)}` : null,
        ]}
        error={err}
        action={url ? { label: t("workbench.stage.openPipeline"), href: url } : null}
        onClick={url ? () => window.open(url, "_blank", "noreferrer") : undefined}
        cardId={task.id}
        ghost={ghost}
      />
    );
  }

  if (stage === "merge") {
    const m = task.mr;
    const hasMr = !!task.mr_iid;
    const blocker = mergeBlockerKey(task);
    const merged =
      m?.flow_state === "merged" || task.outcome === "merged" || (!!task.merged_at && !blocker);
    const liveBlocker =
      blocker === "hold" ||
      blocker === "review_pending" ||
      (!!blocker &&
        blocker.startsWith("ci:") &&
        !["ci:failed", "ci:canceled"].includes(blocker));
    const st: St = merged
      ? "ok"
      : !hasMr
        ? "idle"
        : !blocker && m
          ? "live"
          : liveBlocker
            ? "live"
            : "bad";
    const badge = merged
      ? t("workbench.stage.merged")
      : !hasMr
        ? t("workbench.stage.mergeOff")
        : !m || blocker
          ? t("workbench.stage.waitingMerge")
          : t("workbench.stage.autoReleased");
    const sha = m?.merge_commit_sha;
    const openMr = () => {
      if (task.mr_url) window.open(task.mr_url, "_blank", "noreferrer");
      else openTask();
    };
    const action: CardAction | null = task.mr_url
      ? { label: t("workbench.stage.openMr"), href: task.mr_url }
      : hasMr
        ? { label: t("workbench.stage.openTask"), onClick: openTask, denied: !task.can_open }
        : null;
    return (
      <CardShell
        stage="merge"
        state={st}
        badge={badge}
        time={task.merged_at || m?.updated_at}
        timeTitle={timeTitle}
        main={
          hasMr ? (
            <>
              <span className="mono">MR !{task.mr_iid}</span> → {m?.target_branch || "—"}
            </>
          ) : (
            t("workbench.stage.mergeOffMain")
          )
        }
        rows={[
          sha ? (
            <>
              {t("workbench.stage.commit")}{" "}
              <span className="mono" title={sha}>
                {shortSha(sha)}
              </span>
            </>
          ) : null,
          task.merged_at ? `${t("workbench.stage.mergedAt")} ${fmtT(task.merged_at)}` : null,
          blocker ? `${t("workbench.stage.blocker")} ${mergeBlockerLabel(blocker)}` : null,
        ]}
        error={err && blocker !== "closed" ? err : null}
        action={action}
        onClick={hasMr ? openMr : undefined}
        cardId={task.id}
        ghost={ghost}
      />
    );
  }

  return null;
}

/** 需求级阶段卡（定稿/方案/方案评审/部署/测试）与任务阶段空槽共用同一骨架 */
function StageCard({
  stage,
  req,
  sys,
  state,
  tasks = [],
  ctx,
}: {
  stage: NodeKey;
  req: Req;
  sys?: Sys;
  state: St;
  tasks?: Task[];
  ctx: FlowCtx;
}) {
  const { t } = useTranslation();
  const openReq = () => (req.can_open ? ctx.onOpenReq(req) : toast.info(t("errors.denied")));
  const reqAction = (label: string): CardAction => ({
    label,
    onClick: openReq,
    denied: !req.can_open,
  });

  if (stage === "doc") {
    const doc = req.doc;
    const st: St = doc ? "ok" : "idle";
    return (
      <CardShell
        stage="doc"
        state={st}
        badge={doc ? t("workbench.finalized") : t("workbench.stage.pendingFinal")}
        time={doc?.time}
        main={doc?.filename || t("workbench.node.doc")}
        rows={[
          doc
            ? joinParts(
                doc.version ? `v${doc.version}` : null,
                doc.time ? `${t("workbench.stage.finalizedAt")} ${fmtT(doc.time)}` : null,
              )
            : null,
        ]}
        action={reqAction(t("workbench.stage.viewDoc"))}
        onClick={openReq}
      />
    );
  }

  if (stage === "plan") {
    const plan = req.plan;
    const finalized = req.plan_final || !!plan;
    const st: St = state === "live" ? "live" : finalized ? "ok" : "idle";
    const mode = req.plan_egm ? t("workbench.stage.planModeEgm") : t("workbench.stage.planModeLight");
    const rounds = Array.isArray(req.plan_reviews) ? req.plan_reviews.length : 0;
    return (
      <CardShell
        stage="plan"
        state={st}
        badge={finalized ? t("workbench.finalized") : t("workbench.discussing")}
        time={plan?.time}
        main={
          plan ? (
            <>
              {t("workbench.stage.planV", { v: plan.version })} · {mode}
              {req.plan_egm && (
                <span className="wb-egm" title={t("workbench.egmPlan")}>
                  <EgmMark size={11} />
                </span>
              )}
            </>
          ) : (
            t("workbench.node.plan")
          )
        }
        rows={[
          joinParts(
            plan?.time ? `${t("workbench.stage.finalizedAt")} ${fmtT(plan.time)}` : null,
            rounds ? `${t("workbench.stage.reviewRounds", { n: rounds })}` : null,
          ),
          plan?.chars != null ? `${t("workbench.stage.planChars", { n: plan.chars })}` : null,
        ]}
        action={reqAction(t("workbench.stage.viewPlan"))}
        onClick={openReq}
      />
    );
  }

  if (stage === "plan_review") {
    const review = latestPlanReview(req);
    const rounds = Array.isArray(req.plan_reviews) ? req.plan_reviews.length : 0;
    const mode = reviewModeText(review);
    return (
      <CardShell
        stage="plan_review"
        state={state}
        badge={reviewResultText(review)}
        time={review?.updated_at || review?.created_at}
        main={
          review
            ? `${mode}${review.version != null ? ` v${review.version}` : ""}`
            : t("workbench.node.plan_review")
        }
        rows={
          review
            ? [
                joinParts(
                  review.created_at
                    ? `${t("workbench.stage.submittedAt")} ${fmtT(review.created_at)}`
                    : null,
                  review.updated_at ? `${t("workbench.stage.doneAt")} ${fmtT(review.updated_at)}` : null,
                ),
                joinParts(
                  `${t("workbench.stage.blockerCount", { n: review.blockers })}`,
                  rounds ? `${t("workbench.stage.reviewRounds", { n: rounds })}` : null,
                ),
              ]
            : []
        }
        action={reqAction(t("workbench.stage.viewReport"))}
        onClick={openReq}
      />
    );
  }

  if (stage === "deploy") {
    const dep = stageDeploy(req, sys);
    const raw = (dep?.status || "").toLowerCase();
    const failed = ["failed", "error", "canceled"].includes(raw);
    const live = ["running", "pending", "created", "in_progress"].includes(raw);
    const virtual = dep?.virtual === true;
    const unmapped = dep?.mapped === false && !virtual;
    const st: St = dep
      ? failed || unmapped
        ? "bad"
        : live
          ? "live"
          : "ok"
      : state === "bad"
        ? "bad"
        : state === "live"
          ? "live"
          : "idle";
    const badge = dep
      ? failed
        ? t("workbench.stage.deployFailed")
        : live
          ? t("workbench.stage.deploying")
          : virtual
            ? t("workbench.stage.virtualDeploy")
            : unmapped
              ? t("workbench.stage.deployUnmapped")
              : t("workbench.stage.deployed")
      : state === "bad"
        ? t("workbench.stage.deployFailed")
        : state === "live"
          ? t("workbench.stage.deploying")
          : t("workbench.stage.notDeployed");
    const sha = dep?.sha || null;
    const result =
      raw === "success"
        ? t("workbench.stage.resultSuccess")
        : failed
          ? t("workbench.stage.resultFailed")
          : raw || null;
    const action: CardAction =
      sys && ctx.onOpenDeploy
        ? { label: t("workbench.stage.viewDeploy"), onClick: () => ctx.onOpenDeploy?.(sys) }
        : reqAction(t("workbench.stage.viewDeploy"));
    const deployRow =
      dep && (dep.ref || sha) ? (
        <>
          {dep.ref ? `${t("workbench.stage.ref")} ${dep.ref}` : null}
          {dep.ref && sha ? " · " : null}
          {sha ? (
            <>
              {t("workbench.stage.commitShort")}{" "}
              <span className="mono" title={sha}>
                {shortSha(sha)}
              </span>
            </>
          ) : null}
        </>
      ) : null;
    return (
      <CardShell
        stage="deploy"
        state={st}
        badge={badge}
        time={dep?.at}
        main={
          virtual
            ? t("workbench.stage.virtualDeployMain")
            : dep?.environment || t("workbench.stage.notDeployed")
        }
        rows={
          dep
            ? [
                deployRow,
                dep.at ? `${t("workbench.stage.deployAt")} ${fmtT(dep.at)}` : null,
                result ? `${t("workbench.stage.result")} ${result}` : null,
              ]
            : []
        }
        error={unmapped ? t("workbench.stage.deployUnmappedHint") : undefined}
        action={action}
        onClick={openReq}
      />
    );
  }

  if (stage === "test") {
    const ts = req.test;
    const passed = ts?.passed;
    const total = ts?.total;
    const st: St = ts
      ? ts.status === "completed"
        ? "ok"
        : ["completed_with_failures", "failed", "cancelled"].includes(ts.status)
          ? "bad"
          : ["queued", "running"].includes(ts.status)
            ? "live"
            : "idle"
      : "idle";
    const badge = !ts
      ? t("workbench.stage.testIdle")
      : ts.status === "completed"
        ? passed != null && total != null
          ? t("workbench.stage.testPass", { passed, total })
          : t("workbench.stage.ciSuccess")
        : ["completed_with_failures", "failed", "cancelled"].includes(ts.status)
          ? t("workbench.stage.testFail")
          : ["queued", "running"].includes(ts.status)
            ? t("workbench.stage.testRunning")
            : t("workbench.stage.testIdle");
    const range = joinParts(
      ts?.started_at ? fmtT(ts.started_at) : null,
      ts?.ended_at ? fmtT(ts.ended_at) : null,
    );
    const rate = fmtPct(ts?.pass_rate);
    const action: CardAction = ctx.onOpenQa
      ? { label: t("workbench.stage.viewQa"), onClick: () => ctx.onOpenQa?.(req) }
      : reqAction(t("workbench.stage.viewQa"));
    return (
      <CardShell
        stage="test"
        state={st}
        badge={badge}
        time={ts?.ended_at || ts?.updated_at || ts?.started_at}
        main={ts?.environment || t("workbench.stage.testNotRunMain")}
        rows={
          ts
            ? [
                joinParts(
                  rate ? t("workbench.stage.testRate", { rate }) : null,
                  ts.failed != null || ts.not_run != null
                    ? t("workbench.stage.testCounts", {
                        failed: ts.failed ?? 0,
                        notRun: ts.not_run ?? 0,
                      })
                    : null,
                ),
                range ? t("workbench.stage.testTime", { range: range.replace(" · ", " - ") }) : null,
              ]
            : []
        }
        action={action}
        onClick={openReq}
      />
    );
  }

  // 任务阶段暂无卡片时的空槽：按阶段给出明确状态，而不是整列共用一段文案
  if (stage === "dev") {
    return (
      <CardShell
        stage="dev"
        state={state}
        badge={i18n.t(STEP_TEXT[state])}
        main={tasks.length ? t("workbench.tasksN", { n: tasks.length, count: tasks.length }) : t("workbench.step.idle")}
        rows={[
          joinParts(
            tasks[0]?.runner_name ? `runner ${tasks[0].runner_name}` : null,
            tasks[0]?.expert_name ? `${t("workbench.stage.expert")} ${tasks[0].expert_name}` : null,
          ),
        ]}
        onClick={openReq}
      />
    );
  }
  if (stage === "review") {
    return (
      <CardShell
        stage="review"
        state={state}
        badge={t("workbench.stage.reviewNone")}
        main={t("workbench.stage.mrNone")}
        onClick={openReq}
      />
    );
  }
  if (stage === "ci") {
    return (
      <CardShell
        stage="ci"
        state="idle"
        badge={t("workbench.stage.ciNone")}
        main={t("workbench.stage.noPipeline")}
      />
    );
  }
  if (stage === "merge") {
    return (
      <CardShell
        stage="merge"
        state="idle"
        badge={t("workbench.stage.mergeOff")}
        main={t("workbench.stage.mergeOffMain")}
      />
    );
  }
  return null;
}

/** 需求状态 → 统一状态色（绿=完成，蓝=进行中，灰=未开始） */
function reqState(status: string): St {
  if (status === "confirmed" || status === "online") return "ok";
  if (status === "claimed") return "live";
  return "idle";
}
function reqStatusText(req: Req): string {
  const entry = REQ_STATUS[req.status];
  return entry ? i18n.t(entry[1]) : req.status;
}

function ReqCard({ req, ctx }: { req: Req; ctx: FlowCtx }) {
  const { t } = useTranslation();
  const open = () => (req.can_open ? ctx.onOpenReq(req) : toast.info(t("errors.denied")));
  const state = reqState(req.status);
  if (req.req_type === "bug") {
    const parentId = req.parent_requirement_id;
    const parentLabel = req.parent_code || (parentId ? `#${parentId}` : null);
    const dep = req.source_deploy;
    const parentRow = parentLabel ? (
      <>
        {t("workbench.stage.parent")}{" "}
        {parentId && ctx.onOpenReqById ? (
          <button
            type="button"
            className="wb-inline-link"
            onClick={(e) => {
              e.stopPropagation();
              ctx.onOpenReqById?.(parentId);
            }}
          >
            {parentLabel}
          </button>
        ) : (
          <span className="mono">{parentLabel}</span>
        )}
      </>
    ) : null;
    return (
      <CardShell
        stage="bug"
        state={state}
        badge={t("workbench.stage.bugRound", { n: req.bug_round || 1 })}
        time={req.created_at}
        main={req.bug_summary || req.title}
        mainTitle={req.title}
        rows={[
          parentRow,
          dep
            ? joinParts(
                `${t("workbench.stage.sourceDeploy")} ${dep.environment || "—"}`,
                shortSha(dep.sha),
              )
            : null,
          `${t("workbench.stage.childStatus")} ${reqStatusText(req)}`,
        ]}
        action={{ label: t("workbench.stage.openChild"), onClick: open, denied: !req.can_open }}
        onClick={open}
        className="wb-req-card wb-bug-card"
      />
    );
  }
  const tasks = Array.isArray(req.tasks) ? req.tasks : [];
  return (
    <CardShell
      stage="req"
      state={state}
      badge={reqStatusText(req)}
      time={req.created_at}
      main={
        <>
          <span className="mono">{req.code}</span> · {req.title}
        </>
      }
      mainTitle={req.title}
      rows={[
        `${t("workbench.stage.claimant")} ${req.claimant_name || t("workbench.unclaimed")}`,
        joinParts(
          `${t("workbench.stage.tasksLine", { n: tasks.length })}`,
          req.created_at ? t("workbench.stage.createdAt", { time: fmtT(req.created_at) ?? "" }) : null,
        ),
      ]}
      action={{ label: t("workbench.stage.enterReq"), onClick: open, denied: !req.can_open }}
      onClick={open}
      className="wb-req-card"
    />
  );
}

/** 返工轮卡：原因/来源评审/对应任务状态 */
function ReworkCard({ req, round, ctx }: { req: Req; round: number; ctx: FlowCtx }) {
  const { t } = useTranslation();
  const phase = reworkPhase(req, round);
  const review = latestPlanReview(req);
  const roundTasks = (req.tasks || []).filter(
    (task) => (task.rework_round ?? 0) === round && !isCancelledTask(task),
  );
  const state: St =
    phase === "done" ? "ok" : phase === "stopped" ? "bad" : "live";
  const badge =
    phase === "planning"
      ? t("workbench.stage.reworkPlanning")
      : phase === "reviewing"
        ? t("workbench.stage.reworkReviewing")
        : phase === "developing"
          ? t("workbench.stage.reworkDeveloping")
          : phase === "done"
            ? t("workbench.stage.reworkDone")
            : t("workbench.stage.reworkStopped");
  const blockerCount = review?.blockers || 0;
  const reasonText = blockerCount > 0
    ? t("workbench.stage.reasonBlockers", { n: blockerCount })
    : review
      ? reviewResultText(review)
      : t("workbench.rework");
  const taskText = roundTasks.length
    ? roundTasks
        .map((task) => {
          const key = TASK_STATUS[task.status];
          return key ? t(key) : task.status;
        })
        .join("、")
    : t("workbench.stage.noTasks");
  const openReq = () => (req.can_open ? ctx.onOpenReq(req) : toast.info(t("errors.denied")));
  const firstTask = roundTasks.find((task) => task.can_open) || roundTasks[0];
  const openTask = firstTask
    ? () => (firstTask.can_open ? ctx.onOpenTask(firstTask) : toast.info(t("errors.denied")))
    : null;
  const open = openTask || openReq;
  const reviewLabel = review
    ? `${reviewModeText(review)}${review.version != null ? ` v${review.version}` : ""}${
        review.created_at ? ` · ${fmtT(review.created_at)}` : ""
      }`
    : null;
  return (
    <CardShell
      stage="rework"
      state={state}
      badge={badge}
      time={review?.updated_at || review?.created_at || firstTask?.updated_at}
      main={t("workbench.stage.reworkRound", { n: round })}
      rows={[
        `${t("workbench.stage.reason")} ${reasonText}`,
        reviewLabel ? (
          <>
            {t("workbench.stage.sourceReview")}{" "}
            {req.can_open ? (
              <button
                type="button"
                className="wb-inline-link"
                onClick={(e) => {
                  e.stopPropagation();
                  ctx.onOpenReq(req);
                }}
              >
                {reviewLabel}
              </button>
            ) : (
              reviewLabel
            )}
          </>
        ) : null,
        `${t("workbench.stage.taskState")} ${taskText}`,
      ]}
      action={
        openTask
          ? { label: t("workbench.stage.openTask"), onClick: openTask, denied: !firstTask?.can_open }
          : { label: t("workbench.stage.openReq"), onClick: openReq, denied: !req.can_open }
      }
      onClick={open}
      className="wb-rework-card"
    />
  );
}

/** 历史失败折叠卡：默认一行汇总，展开后按红卡显示全部历史失败任务 */
function FoldedHistoryCard({
  tasks,
  open,
  onToggle,
  r,
  sys,
  ctx,
}: {
  tasks: Task[];
  open: boolean;
  onToggle?: () => void;
  r: Req;
  sys?: Sys;
  ctx: FlowCtx;
}) {
  const { t } = useTranslation();
  const latest = [...tasks].sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""))[0];
  return (
    <div className="wb-fold">
      <button
        type="button"
        className="wb-fold-toggle"
        aria-expanded={open}
        disabled={!onToggle}
        onClick={onToggle}
      >
        <span className="wb-fold-title">{t("workbench.stage.failedHistory", { n: tasks.length })}</span>
        {latest && (
          <span className="wb-fold-sub" title={latest.error || latest.code}>
            {latest.code}
            {latest.title ? ` · ${latest.title}` : ""}
          </span>
        )}
        <span className="wb-fold-action">
          {open ? t("workbench.stage.hideHistory") : t("workbench.stage.showHistory")}
        </span>
      </button>
      {open && (
        <div className="wb-fold-list">
          {tasks.map((task) => (
            <TaskStageCard key={task.id} task={task} stage="dev" r={r} sys={sys} ctx={ctx} />
          ))}
        </div>
      )}
    </div>
  );
}

/** 节点内容：贴底排，专家卡在上、任务/阶段卡在下 */
function NodeBody({ datum, ctx }: { datum: FlowDatum; ctx: FlowCtx }) {
  const { t } = useTranslation();
  if (datum.kind === "req") return <ReqCard req={datum.req} ctx={ctx} />;
  if (datum.kind === "rework") {
    return <ReworkCard req={datum.req} round={datum.round} ctx={ctx} />;
  }
  const { req, state, cards, expert, lanes, laneSlots, taskSlots, expertPad } = datum as FlowStage;
  const cardSlots = (slots: Task[] | undefined, real: Task[], stage: NodeKey, sys?: Sys) => {
    const realTasks = Array.isArray(real) ? real : [];
    const ids = new Set(realTasks.map((x) => x.id));
    return (Array.isArray(slots) ? slots : realTasks).map((task) => (
      <TaskStageCard
        key={task.id}
        task={task}
        stage={stage}
        r={req}
        sys={sys}
        ctx={ctx}
        ghost={!ids.has(task.id)}
      />
    ));
  };
  if (Array.isArray(lanes)) {
    const foldedOf = (lane: LaneModel) => (datum.key === "dev" ? lane.foldedTasks || [] : []);
    const hiddenIdle = lanes.map(
      (lane) =>
        !lane.spacer && !showStageSlot(datum.key, lane.state, lane.cards) && !foldedOf(lane).length,
    );
    const firstReal = lanes.findIndex((lane, li) => !lane.spacer && !hiddenIdle[li]);
    return (
      <div className={`wb-node multi ${state}`}>
        <div className="wb-lanes">
          {lanes.map((lane, li) =>
            lane.spacer || hiddenIdle[li] ? (
              <div
                key={lane.system.id}
                className="wb-lane-spacer"
                data-lane-id={hiddenIdle[li] ? lane.system.id : undefined}
                data-row-key={hiddenIdle[li] ? datum.rowKey : undefined}
                aria-hidden
                style={{ height: laneSlots?.[lane.system.id] || 0 }}
              >
                {hiddenIdle[li] && (
                  <div
                    data-lane-anchor={lane.system.id}
                    style={{
                      height: `calc(100% - ${li === 0 ? 0 : 8}px)`,
                      marginTop: li === 0 ? 0 : 8,
                    }}
                  />
                )}
              </div>
            ) : (
              <div
                className={`wb-lane${lane.cards.length ? "" : " no-cards"}${li === firstReal ? " first" : ""}`}
                data-lane-id={lane.system.id}
                data-row-key={datum.rowKey}
                key={lane.system.id}
                style={
                  laneSlots?.[lane.system.id] ? { minHeight: laneSlots[lane.system.id] } : undefined
                }
              >
                <div className="wb-lane-body" data-lane-anchor={lane.system.id}>
                  <div className="wb-repo-head">
                    <span className="wb-repo-badge" title={lane.system.path || lane.system.name}>
                      {lane.system.name}
                    </span>
                  </div>
                  {(lane.expert || (lane.expertPad && lane.cards.length > 0)) && (
                    <>
                      <div
                        className="wb-expert"
                        style={lane.expert ? undefined : { visibility: "hidden" }}
                        aria-hidden={lane.expert ? undefined : true}
                      >
                        <span>{t(EXPERT_ROLE[lane.expert ? datum.key : "dev"])}</span>
                        <b title={lane.expert || undefined}>{lane.expert || lane.expertPad}</b>
                      </div>
                      <i
                        className={`wb-vlink ${lane.expert ? lane.state : "idle"}`}
                        style={lane.expert ? undefined : { visibility: "hidden" }}
                        aria-hidden
                      >
                        <span className="wb-vlink-dash" />
                      </i>
                    </>
                  )}
                  {lane.cards.length || foldedOf(lane).length ? (
                    <div className="wb-cards">
                      {cardSlots(lane.slots, lane.cards, datum.key, lane.system)}
                      {foldedOf(lane).length > 0 && (
                        <FoldedHistoryCard
                          tasks={foldedOf(lane)}
                          open={!!lane.foldOpen}
                          onToggle={
                            lane.foldKey && ctx.onToggleFold
                              ? () => ctx.onToggleFold!(lane.foldKey!)
                              : undefined
                          }
                          r={req}
                          sys={lane.system}
                          ctx={ctx}
                        />
                      )}
                    </div>
                  ) : (
                    <StageCard
                      stage={datum.key}
                      req={req}
                      sys={lane.system}
                      state={lane.state}
                      tasks={lane.slots || []}
                      ctx={ctx}
                    />
                  )}
                </div>
              </div>
            ),
          )}
        </div>
      </div>
    );
  }
  const folded = datum.key === "dev" ? datum.foldedTasks || [] : [];
  if (!showStageSlot(datum.key, state, cards) && !folded.length) {
    return <div className="wb-node" aria-hidden />;
  }
  return (
    <div className={`wb-node ${state}`}>
      {expert || (expertPad && cards.length > 0) ? (
        <>
          <div
            className="wb-expert"
            style={expert ? undefined : { visibility: "hidden" }}
            aria-hidden={expert ? undefined : true}
          >
            <span>{t(EXPERT_ROLE[expert ? datum.key : "dev"])}</span>
            <b title={expert || undefined}>{expert || expertPad}</b>
          </div>
          <i
            className={`wb-vlink ${expert ? state : "idle"}`}
            style={expert ? undefined : { visibility: "hidden" }}
            aria-hidden
          >
            <span className="wb-vlink-dash" />
          </i>
        </>
      ) : null}
      {cards.length || folded.length ? (
        <div className="wb-cards">
          {cardSlots(taskSlots, cards, datum.key)}
          {folded.length > 0 && (
            <FoldedHistoryCard
              tasks={folded}
              open={!!datum.foldOpen}
              onToggle={
                datum.foldKey && ctx.onToggleFold
                  ? () => ctx.onToggleFold!(datum.foldKey!)
                  : undefined
              }
              r={req}
              sys={reqSystems(req)[0]}
              ctx={ctx}
            />
          )}
        </div>
      ) : (
        <StageCard
          stage={datum.key}
          req={req}
          sys={reqSystems(req)[0]}
          state={state}
          tasks={taskSlots || cards}
          ctx={ctx}
        />
      )}
    </div>
  );
}

const FORK_STAGE_KEYS: NodeKey[] = ["dev", "review", "ci", "merge", "deploy"];
const REQ_W = 232;
/** 还没量到容器宽度时用的阶段列宽 */
const CARD_W = 252;
const GAP = 34;
const ROW_GAP = 26;
/** 两轮之间留出走线空间，返工回返箭头折在这条空隙里 */
const REWORK_GAP = 64;
/** 表格边框与首/末列卡片之间的留白 */
const PAD = 16;
/** 连线接在卡片底部往上 26px 处（与旧流程板一致） */
const PORT_UP = 26;

type Draft = { id: string; datum: FlowDatum; w: number };

function agentLabel(agentNames: Record<string, string>, id?: string | null, name?: string | null) {
  return id ? agentNames[id] || (name && name !== id ? name : id) : null;
}

/** 父需求排在子 Bug 反馈需求前面，保证 deploy→plan 连线从上一行拉向下一行 */
function orderReqs(reqs: Req[]): Req[] {
  const ids = new Set(reqs.map((r) => r.id));
  const children = new Map<number, Req[]>();
  for (const r of reqs) {
    const p = r.parent_requirement_id;
    if (p && ids.has(p)) {
      const arr = children.get(p) || [];
      arr.push(r);
      children.set(p, arr);
    }
  }
  const out: Req[] = [];
  const seen = new Set<number>();
  const visit = (r: Req, depth = 0) => {
    if (seen.has(r.id) || depth > 100) return;
    seen.add(r.id);
    out.push(r);
    for (const c of children.get(r.id) || []) visit(c, depth + 1);
  };
  for (const r of reqs) {
    const p = r.parent_requirement_id;
    if (!p || !ids.has(p)) visit(r);
  }
  for (const r of reqs) visit(r);
  return out;
}

/** 每行 = 需求卡 + 已到达的阶段；未开始的尾段不画，中间空节点保留保证轨道不断 */
function buildRows(
  reqs: Req[],
  projects: any[],
  agentNames: Record<string, string>,
  stageW: number,
  expandedFolds?: ReadonlySet<string>,
): Draft[][] {
  return orderReqs(reqs).flatMap((r) => {
    const round = latestReworkRound(r);
    // 返工是一次新的执行：本轮行放各仓「最新有效轮次」任务（未返工仓沿用上一轮），
    // 更早轮次只画被取代的历史卡片；cancelled 误派发任务直接过滤，不参与行/状态/连线。
    const currentTasks = currentFlowTasks(r);
    const project = projects.find((p) => p.id === r.system_id);
    const expertFor = (key: NodeKey) => {
      if (key === "doc") return agentLabel(agentNames, r.doc_agent?.id, r.doc_agent?.name);
      if (key === "plan") return agentLabel(agentNames, r.plan_agent?.id, r.plan_agent?.name);
      if (key === "dev") return agentLabel(agentNames, project?.am_agent_id, null);
      return null;
    };

    if (isMultiRepo(r)) {
      const multiStageRow = (
        tasks: Task[],
        tag: string,
        reworkRound: number | null,
        historical: boolean,
      ): Draft[] => {
        const rowRound = reworkRound ?? 0;
        const { active, folded } = splitFailedHistory(tasks, r, historical);
        const view = tasks === r.tasks ? r : { ...r, tasks };
        // 返工/历史行只画有本轮任务的仓，不留待开发空子行；无返工行隐藏定稿后的无改动仓
        const activeSystems = visibleSystems(view, tasks, historical || reworkRound !== null);
        const rowKey = `${r.id}:${tag || "0"}`;
        const devExpert = (sys: Sys) => {
          const proj = projects.find((p) => p.id === sys.id);
          return proj?.am_agent_id ? agentLabel(agentNames, proj.am_agent_id, null) : null;
        };
        const nodes = multiStages(view, tasks).map((n) => ({ ...n, label: NODE_LABEL[n.key] }));
        const cut = multiStageCut(view, tasks, nodes);
        const out: Draft[] = [];
        nodes.forEach((n, i) => {
          // 返工行不画文档节点，方案列由返工卡代替（评审结论标在返工卡上）
          if (reworkRound !== null && (n.key === "doc" || n.key === "plan_review")) return;
          // 旧轮次行只保留历史开发/评审；CI/合入与后续阶段归最新返工轮行
          if (!rowHasStage(n.key, rowRound, round)) return;
          const keepReworkPlan = reworkRound !== null && n.key === "plan";
          if (i > cut && !keepReworkPlan) return;
          if (n.key === "plan" && reworkRound !== null) {
            out.push({
              id: `req-${r.id}-${tag}rework`,
              w: stageW,
              datum: { kind: "rework", req: r, round: reworkRound, historical },
            });
            return;
          }
          if (FORK_STAGE_KEYS.includes(n.key)) {
            // 所有分叉列都按 activeSystems 顺序渲染：不参与该阶段的仓用占位槽，各列子行才对得齐
            const lanes: LaneModel[] = activeSystems.map((sys) => {
              if (!sysForkKeys(sys).includes(n.key)) {
                return {
                  system: sys,
                  cards: [],
                  state: "idle",
                  expert: null,
                  spacer: true,
                };
              }
              const sysTasks = tasks.filter((t) => taskSysId(t, r) === sys.id);
              const sysActive = active.filter((t) => taskSysId(t, r) === sys.id);
              const sysFolded = folded.filter((t) => taskSysId(t, r) === sys.id);
              const cards =
                rowSysStageCards(sysActive, r, sys, rowRound, round)[n.key] || [];
              const laneState =
                sysStages(view, sys, sysActive.length ? sysActive : sysTasks).find(
                  (s) => s.key === n.key,
                )?.state || "idle";
              const sysExpert = devExpert(sys);
              const foldKey = `${rowKey}:${sys.id}:dev`;
              return {
                system: sys,
                cards,
                state: laneState,
                expert: n.key === "dev" ? sysExpert : null,
                expertPad: n.key === "dev" ? null : sysExpert,
                slots: sysActive,
                foldedTasks: n.key === "dev" ? sysFolded : undefined,
                foldOpen: expandedFolds?.has(foldKey),
                foldKey: n.key === "dev" ? foldKey : undefined,
              };
            });
            out.push({
              id: `req-${r.id}-${tag}${n.key}`,
              w: stageW,
              datum: {
                kind: "stage",
                req: r,
                key: n.key,
                label: n.label,
                state: n.state,
                cards: [],
                expert: null,
                multi: true,
                rowKey,
                lanes,
                historical,
              },
            });
            return;
          }
          out.push({
            id: `req-${r.id}-${tag}${n.key}`,
            w: stageW,
            datum: {
              kind: "stage",
              req: r,
              key: n.key,
              label: n.label,
              state: n.state,
              cards: [],
              expert: expertFor(n.key),
              historical,
            },
          });
        });
        return out;
      };

      const rows: Draft[][] = [];
      if (round > 0) {
        rows.push([
          { id: `req-${r.id}`, w: REQ_W, datum: { kind: "req", req: r } },
          ...multiStageRow(historicalFlowTasks(r, 0), "", null, true),
        ]);
        for (let n = 1; n < round; n++) {
          const hist = historicalFlowTasks(r, n);
          if (!hist.length) continue;
          rows.push(multiStageRow(hist, `p${n}-`, n, true));
        }
        rows.push(multiStageRow(currentTasks, `p${round}-`, round, false));
      } else {
        rows.push([
          { id: `req-${r.id}`, w: REQ_W, datum: { kind: "req", req: r } },
          ...multiStageRow(currentTasks, "", null, false),
        ]);
      }
      return rows;
    }

    const stageRow = (
      tasks: Task[],
      tag: string,
      reworkRound: number | null,
      historical: boolean,
    ): Draft[] => {
      const rowRound = reworkRound ?? 0;
      const devExpert = expertFor("dev");
      // 每轮只看本轮的任务：卡片数、阶段状态都按这一行自己的任务算
      const view = tasks === r.tasks ? r : { ...r, tasks };
      const { active, folded } = splitFailedHistory(tasks, r, historical);
      const cardsByNode = rowStageCards(r, active, rowRound, round);
      const nodes = reqNodes(view);
      const cut = stageCut(view, tasks, nodes);
      const foldKey = `${r.id}:${tag || "0"}:dev`;
      const out: Draft[] = [];
      nodes.forEach((n, i) => {
        // 返工行不画文档节点，方案列由返工卡代替（评审结论标在返工卡上）
        if (reworkRound !== null && (n.key === "doc" || n.key === "plan_review")) return;
        // 旧轮次行只保留历史开发/评审；CI/合入与后续阶段归最新返工轮行
        if (!rowHasStage(n.key, rowRound, round)) return;
        // 返工件本身可能在还没派发新任务时就该显示，不跟随后面的空阶段一起裁掉
        const keepReworkPlan = reworkRound !== null && n.key === "plan";
        if (i > cut && !keepReworkPlan) return;
        if (n.key === "plan" && reworkRound !== null) {
          out.push({
            id: `req-${r.id}-${tag}rework`,
            w: stageW,
            datum: { kind: "rework", req: r, round: reworkRound, historical },
          });
          return;
        }
        out.push({
          id: `req-${r.id}-${tag}${n.key}`,
          w: stageW,
          datum: {
            kind: "stage",
            req: r,
            key: n.key,
            label: n.label,
            state: n.state,
            cards: cardsByNode[n.key] || [],
            expert: expertFor(n.key),
            taskSlots: active,
            expertPad: n.key === "dev" ? null : devExpert,
            historical,
            foldedTasks: n.key === "dev" ? folded : undefined,
            foldOpen: expandedFolds?.has(foldKey),
            foldKey: n.key === "dev" ? foldKey : undefined,
          },
        });
      });
      return out;
    };

    const rows: Draft[][] = [];
    if (round > 0) {
      rows.push([
        { id: `req-${r.id}`, w: REQ_W, datum: { kind: "req", req: r } },
        ...stageRow(historicalFlowTasks(r, 0), "", null, true),
      ]);
      for (let n = 1; n < round; n++) {
        const hist = historicalFlowTasks(r, n);
        if (!hist.length) continue;
        rows.push(stageRow(hist, `p${n}-`, n, true));
      }
      rows.push(stageRow(currentTasks, `p${round}-`, round, false));
    } else {
      rows.push([
        { id: `req-${r.id}`, w: REQ_W, datum: { kind: "req", req: r } },
        ...stageRow(currentTasks, "", null, false),
      ]);
    }
    return rows;
  });
}

const LANE_HEAD_H = 30;
/** 阶段图标：与侧栏菜单同一套 lucide 线性图标 */
const LANE_ICON: Record<NodeKey, LucideIcon> = {
  doc: FileCheck2,
  plan: Lightbulb,
  plan_review: ClipboardCheck,
  dev: Code2,
  review: GitPullRequest,
  ci: FlaskConical,
  merge: GitMerge,
  deploy: Rocket,
  test: ListChecks,
};
/** 阶段列最窄宽度：再窄就没法读，改为整体缩放 */
const MIN_STAGE_W = 104;

/** 阶段列等分容器宽度（留出需求列、列间距与两侧留白） */
function stageWidth(availW: number): number {
  if (!availW) return CARD_W;
  const n = LANE_ORDER.length;
  return Math.max(MIN_STAGE_W, (availW - PAD * 2 - REQ_W - GAP * n) / n);
}

/** 多仓行连线：共享方案扇出到各仓开发子行，各仓阶段独立串联，最后每仓各一条汇入共享测试。 */
function multiRowEdges(row: Draft[]): any[] {
  const edges: any[] = [];
  const drafts = row.filter((d) => d.datum.kind === "stage") as (Draft & { datum: FlowStage })[];
  if (!drafts.length) return edges;
  const historical = drafts.some((d) => !!d.datum.historical);
  const byKey = new Map<NodeKey, Draft & { datum: FlowStage }>();
  for (const d of drafts) byKey.set(d.datum.key, d);
  const push = (
    src: Draft,
    dst: Draft,
    state: St,
    sourcePort: string,
    targetPort: string,
    tag: string,
  ) => {
    edges.push({
      id: `e-${src.id}-${dst.id}-${tag}-${state}`,
      source: src.id,
      target: dst.id,
      data: { state },
      style: { sourcePort, targetPort },
    });
  };

  const first = drafts[0];
  const reqDraft = row[0];
  if (
    reqDraft &&
    reqDraft.datum.kind === "req" &&
    reqDraft.id !== first.id &&
    stageReached({ cards: first.datum.cards, state: first.datum.state })
  ) {
    push(reqDraft, first, first.datum.state, "out", "in", "stage");
  }
  const shared = new Set<NodeKey>(["doc", "plan", "plan_review", "test"]);
  for (let i = 0; i < drafts.length - 1; i++) {
    const a = drafts[i];
    const b = drafts[i + 1];
    if (
      shared.has(a.datum.key) &&
      shared.has(b.datum.key) &&
      stageReached({ cards: b.datum.cards, state: b.datum.state })
    ) {
      push(a, b, b.datum.state, "out", "in", "stage");
    }
  }

  // 方案评审列（有则从它扇出）；返工行的方案列是返工卡（不是 stage），只扇出到本轮返工的仓
  const planD =
    byKey.get("plan_review") ||
    byKey.get("plan") ||
    row.find((d) => d.datum.kind === "rework");
  const planIsRework = planD?.datum.kind === "rework";
  const reworkRound = planIsRework ? (planD!.datum as { round: number }).round : null;
  const devD = byKey.get("dev");
  if (planD && devD?.datum.lanes) {
    for (const lane of devD.datum.lanes) {
      const sid = lane.system.id;
      const allCards = Array.isArray(lane.slots) ? lane.slots : lane.cards;
      if (reworkRound != null && !allCards.some((t) => (t.rework_round ?? 0) === reworkRound))
        continue;
      const cards = rowLinkableTasks(lane.cards, historical).filter(
        (t) => reworkRound == null || (t.rework_round ?? 0) === reworkRound,
      );
      if (cards.length) {
        for (const task of cards) {
          push(planD, devD, flowCls(task), "out", `in-${task.id}`, `s${sid}-t${task.id}`);
        }
      } else if (stageReached({ cards: lane.cards, state: lane.state })) {
        push(planD, devD, lane.state, "out", `in-lane-${sid}`, `s${sid}-l`);
      }
    }
  }

  const sysLanes = new Map<number, { sys: Sys; lanes: Map<NodeKey, LaneModel> }>();
  for (const d of drafts) {
    for (const lane of d.datum.lanes || []) {
      let entry = sysLanes.get(lane.system.id);
      if (!entry) {
        entry = { sys: lane.system, lanes: new Map() };
        sysLanes.set(lane.system.id, entry);
      }
      entry.lanes.set(d.datum.key, lane);
    }
  }
  for (const { sys, lanes } of sysLanes.values()) {
    const active = sysForkKeys(sys).filter((k) => lanes.has(k) && byKey.has(k));
    const lastKey = active[active.length - 1];
    const lastDraft = lastKey ? byKey.get(lastKey) : undefined;
    const lastIdx = lastDraft ? row.indexOf(lastDraft) : -1;
    const nextShared =
      lastIdx >= 0
        ? row
            .slice(lastIdx + 1)
            .find((d) => d.datum.kind === "stage" && (d.datum as FlowStage).key === "test")
        : undefined;
    const nextSharedReached =
      nextShared?.datum.kind === "stage" &&
      stageReached({ cards: nextShared.datum.cards, state: nextShared.datum.state });
    const nextSharedState =
      nextShared?.datum.kind === "stage" ? (nextShared.datum as FlowStage).state : "idle";
    const laneEnds = new Map(
      [...lanes.entries()].map(([key, lane]) => [key, { cards: lane.cards, state: lane.state }]),
    );
    for (const link of sysLaneEdges(sys, laneEnds, {
      historical,
      testReached: !!nextSharedReached,
      testState: nextSharedState,
    })) {
      const da = byKey.get(link.from);
      if (!da) continue;
      const db = link.to === "test" ? nextShared : byKey.get(link.to);
      if (!db) continue;
      const sourcePort = link.fromCard ? `out-${link.taskId}` : `out-lane-${sys.id}`;
      const targetPort =
        link.to === "test"
          ? "in"
          : link.toCard
            ? `in-${link.taskId}`
            : `in-lane-${sys.id}`;
      const tag = link.taskId != null ? `s${sys.id}-t${link.taskId}` : `s${sys.id}-l`;
      push(da, db, link.state, sourcePort, targetPort, tag);
    }
  }
  return edges;
}

/** 按测出的高度排版：列按阶段固定，行内贴底对齐，行高取该行最高的节点 */
function layout(
  rows: Draft[][],
  heights: Record<string, number>,
  stageW: number,
  cardYs: Record<string, Record<number, { y: number; bottom: number }>>,
  laneYs: Record<string, Record<string, number>>,
  targetHeight = 0,
): { data: GraphData; width: number; height: number; contentHeight: number } {
  const nodes: any[] = [];
  const edges: any[] = [];

  const keys = LANE_ORDER;
  const rowBands: { top: number; bottom: number; req: Req | null }[] = [];
  const nodePos = new Map<string, { x: number; y: number; w: number; h: number; row: number }>();
  const nodeMeta = new Map<string, { reqId?: number; key: string; row: number }>();
  const colX: Record<string, number> = {};
  let x = PAD + REQ_W + GAP;
  keys.forEach((k) => {
    colX[k] = x;
    x += stageW + GAP;
  });
  const width = Math.max(x - GAP + PAD, 1);

  let top = LANE_HEAD_H + 8;
  rows.forEach((row, ri) => {
    const rework = row.find((d) => (d.datum as any).kind === "rework");
    const hs = row.map((d) => heights[d.id] || 80);
    const reworkH = rework ? heights[rework.id] || 60 : 0;
    const rowH = Math.max(...hs);
    const multiRow = row.some((d) => d.datum.kind === "stage" && (d.datum as FlowStage).multi);

    row.forEach((d, i) => {
      if ((d.datum as any).kind === "rework") return; // 单独定位，不按泳道排
      const h = hs[i];
      const w = i === 0 ? REQ_W : stageW;
      const datum = d.datum as FlowDatum;
      const nx = i === 0 ? PAD : colX[(datum as FlowStage).key];
      let nodeData: FlowDatum = datum;
      const forkStage = datum.kind === "stage" && datum.multi && !!datum.lanes;
      if (forkStage) {
        const ly = laneYs[d.id] || {};
        const lanePorts: Record<number, number> = {};
        const allCards: Task[] = [];
        (Array.isArray(datum.lanes) ? datum.lanes : []).forEach((lane) => {
          const sid = lane?.system?.id;
          if (sid == null) return;
          const measured = ly[String(sid)];
          lanePorts[sid] =
            typeof measured === "number" ? Math.max(0.02, Math.min(0.98, measured)) : 0.5;
          allCards.push(...(Array.isArray(lane.cards) ? lane.cards : []));
        });
        let cardPorts: Record<number, number> | undefined;
        let cardBottoms: Record<number, number> | undefined;
        if (allCards.length) {
          const anchors = cardYs[d.id] || {};
          cardPorts = {};
          cardBottoms = {};
          allCards.forEach((task) => {
            const m = anchors[task.id];
            cardPorts![task.id] =
              typeof m?.y === "number" ? Math.max(0.02, Math.min(0.98, m.y)) : 1 - PORT_UP / h;
            cardBottoms![task.id] =
              typeof m?.bottom === "number" ? Math.max(0.02, Math.min(1, m.bottom)) : 1;
          });
        }
        nodeData = { ...datum, lanePorts, cardPorts, cardBottoms };
      } else if (datum.kind === "stage" && datum.cards.length) {
        const anchors = cardYs[d.id] || {};
        const cardPorts: Record<number, number> = {};
        const cardBottoms: Record<number, number> = {};
        datum.cards.forEach((task) => {
          const m = anchors[task.id];
          cardPorts[task.id] =
            typeof m?.y === "number" ? Math.max(0.02, Math.min(0.98, m.y)) : 1 - PORT_UP / h;
          cardBottoms[task.id] =
            typeof m?.bottom === "number" ? Math.max(0.02, Math.min(1, m.bottom)) : 1;
        });
        nodeData = { ...datum, cardPorts, cardBottoms };
      }
      if (multiRow && !forkStage) {
        // 多仓行：分叉列按顶部对齐让各仓子行跨阶段连成直线；共享节点（需求/文档/方案/测试）垂直居中
        nodeData = { ...(nodeData as any), centerPort: true } as FlowDatum;
      }
      const y = multiRow ? (forkStage ? top + h / 2 : top + rowH / 2) : top + rowH - h / 2;
      nodes.push({
        id: d.id,
        data: nodeData,
        style: { x: nx + w / 2, y, size: [w, h] },
      });
      nodePos.set(d.id, { x: nx + w / 2, y, w, h, row: ri });
      const reqId =
        (nodeData as any)?.req?.id ??
        ((d.datum as any)?.req?.id as number | undefined);
      const metaKey =
        d.datum.kind === "stage" ? d.datum.key : d.datum.kind === "req" ? "req" : "rework";
      if (reqId != null) nodeMeta.set(d.id, { reqId, key: metaKey, row: ri });
      if (i > 0 && !multiRow) {
        const prev = row[i - 1];
        const prevDatum = prev.datum as FlowDatum;
        const toRef = (d: FlowDatum): StageFlowRef =>
          d.kind === "stage"
            ? {
                kind: "stage",
                key: d.key,
                state: d.state,
                cards: d.cards,
                historical: !!d.historical,
              }
            : d.kind === "rework"
              ? {
                  kind: "rework",
                  state: "idle",
                  cards: [],
                  historical: !!d.historical,
                  round: d.round,
                }
              : { kind: "req", state: "idle", cards: [] };
        const targetRef = toRef(datum);
        const links = stageTransitionLinks(toRef(prevDatum), targetRef);
        links.forEach((link) => {
          // 目标阶段未到达（idle 空槽/占位）时不画悬空边；单仓/多仓同一规则
          if (!link.toCard && !stageReached(targetRef)) return;
          edges.push({
            // 任务/状态进 id：对应关系或状态一变就重建边，虚线样式跟着刷新
            id: `e-${prev.id}-${d.id}-${link.taskId ?? "stage"}-${link.state}`,
            source: prev.id,
            target: d.id,
            data: { state: link.state },
            style: {
              sourcePort: link.fromCard ? `out-${link.taskId}` : "out",
              targetPort: link.toCard ? `in-${link.taskId}` : "in",
            },
          });
        });
      }
    });

    if (multiRow) edges.push(...multiRowEdges(row));

    if (rework) {
      const reworkX = colX.plan + stageW / 2;
      // 返工卡与开发列首个任务卡同行，返工→开发/评审的连线才能水平落在卡片边缘
      const devDraft = row.find(
        (d) => d.datum.kind === "stage" && (d.datum as FlowStage).key === "dev",
      ) as (Draft & { datum: FlowStage }) | undefined;
      let refCardCenterY: number | undefined;
      if (devDraft) {
        const refTask = devDraft.datum.lanes
          ? devDraft.datum.lanes.flatMap((l) => l.cards)[0]
          : devDraft.datum.cards[0];
        const devNode = nodes.find((n) => n.id === devDraft.id);
        const portY = refTask ? devNode?.data?.cardPorts?.[refTask.id] : undefined;
        if (devNode && typeof portY === "number") {
          refCardCenterY =
            devNode.style.y - devNode.style.size[1] / 2 + portY * devNode.style.size[1];
        }
      }
      const reworkY =
        refCardCenterY ?? (multiRow ? top + rowH / 2 : top + rowH - reworkH / 2);
      const reworkData = ({ ...(rework.datum as any), centerPort: true } as FlowDatum);
      nodes.push({
        id: rework.id,
        data: reworkData,
        style: { x: reworkX, y: reworkY, size: [stageW, reworkH] },
      });
      nodeMeta.set(rework.id, {
        reqId: (rework.datum as { req: Req }).req.id,
        key: "rework",
        row: ri,
      });
      // 上一行（首轮是主链路行，后续是上一轮返工行）的评审列 → 本轮返工卡（打回）。
      // 从评审列底边挂线，不锚到被取代的旧 MR 卡，避免旧卡片产生出边。
      const prevRow = rows[ri - 1] || [];
      const prevReview =
        prevRow.find((d) => d.datum.kind === "stage" && (d.datum as FlowStage).key === "review") ||
        [...prevRow].reverse().find((d) => d.datum.kind === "stage");
      const reviewId = prevReview?.id;
      const from = reviewId ? nodes.find((n) => n.id === reviewId) : undefined;
      if (from && reviewId && prevReview) {
        const srcX = from.style.x;
        const bandY = top - REWORK_GAP / 2;
        const via: [number, number][] = [
          [srcX, bandY],
          [reworkX, bandY],
        ];
        edges.push({
          id: `e-rework-in-${rework.id}`,
          source: reviewId,
          target: rework.id,
          data: { state: "rework", via },
          style: { sourcePort: "down", targetPort: "up" },
        });
      }
    }
    // 下一行是本需求的返工段时，多留一条带子给回返箭头
    const nextIsRework = (rows[ri + 1] || []).some((d) => (d.datum as any).kind === "rework");
    const reqDraft = row.find((d) => d.datum.kind === "req");
    rowBands[ri] = {
      top,
      bottom: top + rowH,
      req: reqDraft?.datum.kind === "req" ? reqDraft.datum.req : null,
    };
    top += rowH + (nextIsRework ? REWORK_GAP : ROW_GAP);
  });

  // Bug 反馈链：父需求最新有效轮的末节点（deploy/merge 等，旧轮次不作为 source）→ 子需求 plan/rework
  const allMeta = [...nodeMeta.entries()].map(([id, meta]) => ({
    id,
    reqId: meta.reqId ?? -1,
    key: meta.key,
    row: meta.row,
  }));
  rowBands.forEach((band) => {
    const child = band.req;
    const parentId = child?.parent_requirement_id;
    if (!child || !parentId) return;
    const targetId = resolveLatestReqNode(allMeta, child.id, ["plan", "rework"]);
    const dst = targetId ? nodePos.get(targetId) : undefined;
    if (!targetId || !dst) return;
    const srcId = resolveLatestReqNode(
      allMeta,
      parentId,
      ["deploy", "merge", "test", "rework", "plan"],
    );
    const src = srcId ? nodePos.get(srcId) : undefined;
    if (!src || !srcId) return;
    const srcBand = rowBands[src.row];
    const dstBand = rowBands[dst.row];
    const bandY =
      src.row < dst.row
        ? (srcBand.bottom + dstBand.top) / 2
        : src.y + src.h / 2 + ROW_GAP / 2;
    const round = child.bug_round || 1;
    edges.push({
      id: `e-bug-${parentId}-${child.id}-${round}`,
      source: srcId,
      target: targetId,
      data: { state: "bug", via: [[src.x, bandY], [dst.x, bandY]], round },
      style: { sourcePort: "down", targetPort: "up" },
    });
  });

  const contentHeight = Math.max(top, 1);
  // 画布可用高度大于内容高度时，泳道表格本体（外框/列分隔线）向下延伸到画布底部；
  // contentHeight 保持自然内容高度，供画布高度/最小高度计算，避免把撑开后的高度再喂回去
  const height = Math.max(contentHeight, targetHeight);
  // 泳道：表头下沿一条渐隐细线 + 贯穿到底的列分隔线，压在连线和卡片下面（zIndex 低于边的 -1）
  nodes.push({
    id: "lane-header-rule",
    data: { kind: "laneRule" },
    style: { x: width / 2, y: LANE_HEAD_H - 0.5, size: [width, 1], zIndex: -2 },
  });
  const line = (id: string, x: number, y: number, size: [number, number]) =>
    nodes.push({ id, data: { kind: "lane", variant: "sep" }, style: { x, y, size, zIndex: -2 } });
  // 外框收边，让泳道读成一张表
  line("lane-frame-l", 0.5, height / 2, [1, height]);
  line("lane-frame-r", width - 0.5, height / 2, [1, height]);
  line("lane-frame-b", width / 2, height - 0.5, [width, 1]);
  keys.forEach((k) => {
    nodes.push({
      id: `lane-sep-${k}`,
      data: { kind: "lane", variant: "sep" },
      // zIndex 写在数据里：G6 只在新增元素时读 datum.style.zIndex 决定绘制层级
      style: { x: colX[k] - GAP / 2, y: height / 2, size: [1, height], zIndex: -2 },
    });
    nodes.push({
      id: `lane-head-${k}`,
      data: { kind: "laneHead", text: i18n.t(NODE_LABEL[k]), icon: LANE_ICON[k] },
      style: { x: colX[k] + stageW / 2, y: LANE_HEAD_H / 2, size: [stageW, LANE_HEAD_H] },
    });
  });
  nodes.push({
    id: "lane-head-req",
    data: { kind: "laneHead", text: i18n.t("workbench.node.req"), icon: FileText },
    style: { x: PAD + REQ_W / 2, y: LANE_HEAD_H / 2, size: [REQ_W, LANE_HEAD_H] },
  });

  return {
    data: { nodes, edges },
    width,
    height,
    contentHeight,
  };
}

/** 图数据稳定签名：节点 id/state/位置/尺寸/内容 + 边 id/端点；相同则不重绘 */
function graphSig(data: GraphData): string {
  const nodes = (data.nodes || []) as any[];
  const edges = (data.edges || []) as any[];
  const ns = nodes.map((n) => {
    let content = "";
    try {
      content = JSON.stringify(n.data ?? null) ?? "";
    } catch {
      content = "";
    }
    const size = Array.isArray(n.style?.size) ? n.style.size.join("x") : "";
    return `${n.id}|${n.data?.state ?? ""}|${n.style?.x},${n.style?.y}|${size}|${content}`;
  });
  const es = edges.map((e) => `${e.id}>${e.source}>${e.target}`);
  return `${ns.join("\n")}\n#${es.join(",")}`;
}

const EDGE_COLOR: Record<string, string> = {
  ok: "#1e8a5b",
  live: "#2b4acb",
  bad: "#c23934",
  idle: "#bfc3ca",
};

let registered = false;

export default function WorkbenchFlow({
  reqs,
  projects,
  agentNames,
  onOpenReq,
  onOpenTask,
  onOpenReqById,
  onOpenQa,
  onOpenDeploy,
}: {
  reqs: Req[];
  projects: any[];
  agentNames: Record<string, string>;
  onOpenReq: (r: Req) => void;
  onOpenTask: (task: Task) => void;
  onOpenReqById?: (id: number) => void;
  onOpenQa?: (r: Req) => void;
  onOpenDeploy?: (sys: Sys) => void;
}) {
  const { t } = useTranslation();
  const safeReqs = useMemo(
    () => (Array.isArray(reqs) ? reqs : []).map((r) => normalizeReq(r)),
    [reqs],
  );
  const safeProjects = useMemo(
    () => (Array.isArray(projects) ? projects.filter((p) => p && typeof p === "object") : []),
    [projects],
  );
  const safeAgentNames = agentNames && typeof agentNames === "object" ? agentNames : {};
  const hostRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLDivElement>(null);
  const graphRef = useRef<G6Graph | null>(null);
  const builtRef = useRef<ReturnType<typeof layout> | null>(null);
  /** 上次适配时的画布尺寸与内容宽度；一致就不动相机，保住用户的缩放/平移 */
  const viewRef = useRef({ w: 0, h: 0, cw: 0 });
  const [expandedFolds, setExpandedFolds] = useState<ReadonlySet<string>>(() => new Set());
  const toggleFold = useCallback((key: string) => {
    setExpandedFolds((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);
  const ctxRef = useRef<FlowCtx>({
    onOpenReq,
    onOpenTask,
    onOpenReqById,
    onOpenQa,
    onOpenDeploy,
    onToggleFold: toggleFold,
  });
  ctxRef.current = {
    onOpenReq,
    onOpenTask,
    onOpenReqById,
    onOpenQa,
    onOpenDeploy,
    onToggleFold: toggleFold,
  };
  const [zoom, setZoom] = useState(1);
  const [hint, setHint] = useState(false);
  const zoomApi = useRef<{ by: (ratio: number) => void; reset: () => void }>({ by: () => {}, reset: () => {} });
  /** 容器宽度：泳道按它铺满，跟着浏览器宽度重排 */
  const [availW, setAvailW] = useState(0);

  const stageW = stageWidth(availW);
  const rows = useMemo(
    () => buildRows(safeReqs, safeProjects, safeAgentNames, stageW, expandedFolds),
    [safeReqs, safeProjects, safeAgentNames, stageW, i18n.language, expandedFolds],
  );
  const [heights, setHeights] = useState<Record<string, number>>({});
  const [cardYs, setCardYs] = useState<
    Record<string, Record<number, { y: number; bottom: number }>>
  >({});
  const [laneYs, setLaneYs] = useState<Record<string, Record<string, number>>>({});
  const [laneSlots, setLaneSlots] = useState<Record<string, Record<number, number>>>({});
  const [viewH, setViewH] = useState(0);
  /** 泳道表格撑满画布时的内容坐标目标高度；可用高度不大于内容高度时保持 0、按自然内容高度排版 */
  const [targetH, setTargetH] = useState(0);

  // 同一行内每个仓取各阶段子行最高值为统一槽高，子行才能跨阶段水平对齐
  const sizedRows = useMemo(
    () =>
      rows.map((row) =>
        row.map((d) => {
          const datum = d.datum;
          if (datum.kind !== "stage" || !datum.multi || !datum.rowKey) return d;
          const slots = laneSlots[datum.rowKey];
          return slots ? { ...d, datum: { ...datum, laneSlots: slots } } : d;
        }),
      ),
    [rows, laneSlots],
  );

  // 先量真实 DOM 高度与任务卡/仓库子行中线再排版，避免按估算尺寸把卡片裁掉（只在节点内容变化时量）
  useLayoutEffect(() => {
    const host = measureRef.current;
    if (!host) return;
    const next: Record<string, number> = {};
    const nextYs: Record<string, Record<number, { y: number; bottom: number }>> = {};
    const nextLaneYs: Record<string, Record<string, number>> = {};
    const nextSlots: Record<string, Record<number, number>> = {};
    host.querySelectorAll<HTMLElement>("[data-wb-id]").forEach((el) => {
      const id = el.dataset.wbId!;
      const rect = el.getBoundingClientRect();
      next[id] = Math.ceil(rect.height);
      if (!rect.height) return;
      el.querySelectorAll<HTMLElement>("[data-card-id]").forEach((cardEl) => {
        const cr = cardEl.getBoundingClientRect();
        (nextYs[id] ||= {})[Number(cardEl.dataset.cardId)] = {
          y: (cr.top + cr.height / 2 - rect.top) / rect.height,
          bottom: (cr.bottom - rect.top) / rect.height,
        };
      });
      el.querySelectorAll<HTMLElement>("[data-lane-id]").forEach((laneEl) => {
        const rowKey = laneEl.dataset.rowKey;
        const sid = Number(laneEl.dataset.laneId);
        // 占位槽高度由 laneSlots 反推，量它只会把上一轮高度再喂回来；只量真实仓库子行的内容
        if (!rowKey || !sid || laneEl.classList.contains("wb-lane-spacer")) return;
        const body = laneEl.querySelector<HTMLElement>(".wb-lane-body");
        if (!body) return;
        const br = body.getBoundingClientRect();
        if (!br.height) return;
        // 量内容高度而非 .wb-lane 自身：.wb-lane 带 minHeight=laneSlots，直接量它会形成
        // 「量高 → minHeight 取整 → 再量更高」的正反馈（ceil 每轮 +1px，最终无限 setState）。
        const cs = getComputedStyle(laneEl);
        const extra = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.borderTopWidth) || 0);
        const m = (nextSlots[rowKey] ||= {});
        const h = Math.ceil(br.height + extra);
        if (h > (m[sid] || 0)) m[sid] = h;
      });
      el.querySelectorAll<HTMLElement>("[data-lane-anchor]").forEach((anchorEl) => {
        const ar = anchorEl.getBoundingClientRect();
        (nextLaneYs[id] ||= {})[String(anchorEl.dataset.laneAnchor)] =
          (ar.top + ar.height / 2 - rect.top) / rect.height;
      });
    });
    setHeights((prev) => {
      const ids = Object.keys(next);
      if (ids.length === Object.keys(prev).length && ids.every((id) => prev[id] === next[id])) return prev;
      return next;
    });
    setCardYs((prev) => (JSON.stringify(prev) === JSON.stringify(nextYs) ? prev : nextYs));
    setLaneYs((prev) => (JSON.stringify(prev) === JSON.stringify(nextLaneYs) ? prev : nextLaneYs));
    setLaneSlots((prev) => (JSON.stringify(prev) === JSON.stringify(nextSlots) ? prev : nextSlots));
  }, [sizedRows]);

  const built = useMemo(
    () => layout(sizedRows, heights, stageW, cardYs, laneYs, targetH),
    [sizedRows, heights, stageW, cardYs, laneYs, targetH],
  );
  builtRef.current = built;

  // 画布占位高度：按「铺满当前宽度」缩放后的自然内容高度（不含画布撑高），
  // 避免占位高度反过来把 .wb-flow 撑大或形成高度测量正反馈
  const placeholderH = availW
    ? Math.max(1, Math.ceil(built.contentHeight * Math.min(1, availW / built.width)))
    : 0;

  // .wb-flow 的最小高度 = 内容高度 + 自身 padding/border：flex-basis 0 + 动态 min-height，
  // 视口变矮时能缩回内容高度（不会因画布曾撑高而滞留在旧高度），内容更高时仍由页面滚动。
  const syncFlowMinHeight = useCallback((contentH: number) => {
    const flow = hostRef.current?.parentElement;
    if (!flow || contentH <= 0) return;
    const cs = getComputedStyle(flow);
    const extra =
      (parseFloat(cs.paddingTop) || 0) +
      (parseFloat(cs.paddingBottom) || 0) +
      (parseFloat(cs.borderTopWidth) || 0) +
      (parseFloat(cs.borderBottomWidth) || 0);
    const next = `${Math.ceil(contentH + extra)}px`;
    if (flow.style.minHeight !== next) flow.style.minHeight = next;
  }, []);

  // 图尚未加载时也先量一次容器宽度，让占位高度与最终画布一致
  useLayoutEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const w = host.clientWidth;
    if (!w) return;
    setAvailW((prev) => (Math.abs(prev - w) < 2 ? prev : w));
  }, []);

  useLayoutEffect(() => {
    if (placeholderH) syncFlowMinHeight(placeholderH);
  }, [placeholderH, syncFlowMinHeight]);

  /** 上次真正 setData/render 时的数据签名：每 5s 轮询数据没变就跳过 G6 全量重绘 */
  const dataSigRef = useRef("");

  /**
   * 把最新布局应用到画布：宽度变化时按「刚好铺满视口」重算缩放与高度，
   * 否则只换数据——5s 轮询不能把用户手动缩放/平移的视角顶回去。
   */
  const apply = useCallback((graph: G6Graph) => {
    const b = builtRef.current!;
    const w = hostRef.current?.clientWidth || b.width;
    // 2px 死区：滚动条出现/消失导致的抖动不触发重排
    setAvailW((prev) => (Math.abs(prev - w) < 2 ? prev : w));
    const scale = Math.min(1, w / b.width); // 只缩不放：装得下就保持 1:1
    const contentH = Math.max(1, Math.ceil(b.contentHeight * scale));
    syncFlowMinHeight(contentH);
    // 宿主容器（.wb-flow）已撑开时，画布高度跟着撑满可用高度；内容更高时保持内容高度、页面滚动
    let availableH = 0;
    const parent = hostRef.current?.parentElement;
    if (parent) {
      const pcs = getComputedStyle(parent);
      const pr = parent.getBoundingClientRect();
      const inner =
        pr.height -
        (parseFloat(pcs.borderTopWidth) || 0) -
        (parseFloat(pcs.borderBottomWidth) || 0) -
        (parseFloat(pcs.paddingTop) || 0) -
        (parseFloat(pcs.paddingBottom) || 0);
      // 向下取到 0.01px：宿主高度不超过内容区高度，避免小数像素向上取整后撑出内部滚动条
      if (inner > 0) availableH = Math.floor(inner * 100) / 100;
    }
    const h = Math.max(contentH, availableH);
    // 可用高度大于内容高度时，布局在内容坐标系里把泳道外框/分隔线延伸到画布底部；
    // 内容高于可用高度时保持 0，布局高度严格等于自然内容高度
    const nextTargetH = availableH > contentH ? h / scale : 0;
    setTargetH((prev) => (Math.abs(prev - nextTargetH) < 0.01 ? prev : nextTargetH));
    const v = viewRef.current;
    let resized = false;
    if (v.w !== w || v.h !== h || v.cw !== b.width) {
      resized = true;
      graph.resize(w, h);
      // resize 会把相机恢复到旧尺寸下的位置。g6 的 translateTo 以画布中心为基准，
      // 所以按 scale 补偿后画布原点才真正落在左上角
      graph.zoomTo(scale, false, [0, 0]);
      graph.translateTo([(w / 2) * (scale - 1), (h / 2) * (scale - 1)]);
      viewRef.current = { w, h, cw: b.width };
      setViewH(h);
      setZoom(graph.getZoom());
    }
    const sig = graphSig(b.data);
    if (!resized && sig === dataSigRef.current) return;
    graph.setData(b.data);
    graph.render();
    dataSigRef.current = sig;
  }, [syncFlowMinHeight]);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let disposed = false;
    let wheel: ((e: WheelEvent) => void) | undefined;
    let ro: ResizeObserver | undefined;
    let detachPan: (() => void) | undefined;
    let hintTimer: number | undefined;
    let io: IntersectionObserver | undefined;
    let resolveVisible: (() => void) | undefined;
    (async () => {
      // G6 整包约 1.4MB：画布滚进视口才动态 import，首屏/视口外不下载也不建图
      await new Promise<void>((resolve) => {
        if (typeof IntersectionObserver === "undefined") {
          resolve();
          return;
        }
        resolveVisible = resolve;
        io = new IntersectionObserver((entries) => {
          if (!entries.some((e) => e.isIntersecting)) return;
          io?.disconnect();
          io = undefined;
          resolve();
        });
        io.observe(host);
      });
      if (disposed) return;
      const [{ Graph, ExtensionCategory, register }, { ReactNode }] = await Promise.all([
        import("@antv/g6"),
        import("@antv/g6-extension-react"),
      ]);
      if (disposed) return;

      if (!registered) {
        registered = true;
        register(ExtensionCategory.NODE, "workbench-node", ReactNode);
      }

      const graph = new Graph({
        container: host,
        width: built.width,
        height: built.height,
        data: { nodes: [], edges: [] },
        zoomRange: [0.2, 2],
        // G6 默认分 background/main/label/transient 四层画布，每层都跑一条常驻 rAF 渲染循环；
        // 这里只画节点/连线，合并成单层可省 3 份整幅画布显存与合成层
        canvas: { enableMultiLayer: false },
        node: {
          // 泳道底用内置 rect，其余走 React 节点；G6 的类型以这里为准，datum.type 会被忽略
          type: (d: any) => (d.data?.kind === "lane" ? "rect" : "workbench-node"),
          style: (d: any) => {
            const [w, h] = (d.style?.size as [number, number] | undefined) ?? [100, 80];
            if (d.data?.kind === "laneHead") {
              const Ic = d.data.icon as LucideIcon | undefined;
              return {
                size: [w, h],
                dx: -w / 2,
                dy: -h / 2,
                component: (
                  <div className="wb-lane-head">
                    {Ic && <Ic className="wb-lane-icon" strokeWidth={1.8} aria-hidden />}
                    <span className="wb-lane-text">{d.data.text}</span>
                  </div>
                ),
              };
            }
            if (d.data?.kind === "laneRule") {
              return {
                size: [w, h],
                dx: -w / 2,
                dy: -h / 2,
                component: <div className="wb-lane-rule" />,
              };
            }
            if (d.data?.kind === "lane") {
              return {
                size: [w, h],
                radius: 0,
                fill: "rgba(20,23,28,0.15)",
                stroke: "transparent",
                lineWidth: 0,
              };
            }
            return {
              size: [w, h],
              dx: -w / 2,
              dy: -h / 2,
              component: <NodeBody datum={d.data as FlowDatum} ctx={ctxRef.current} />,
              ports: [
                { key: "in", placement: [0, (d.data as any)?.centerPort ? 0.5 : 1 - PORT_UP / h] },
                { key: "out", placement: [1, (d.data as any)?.centerPort ? 0.5 : 1 - PORT_UP / h] },
                // 返工回返箭头专用：从卡片底边下、顶边上，避开 bbox 取交点的偏移
                { key: "down", placement: [0.5, 1] },
                { key: "up", placement: [0.5, 0] },
                // 每个任务卡在列内的中线端口：多卡时按 task.id 一一对接连线
                ...Object.entries(
                  (d.data?.cardPorts as Record<string, number> | undefined) || {},
                ).flatMap(([tid, y]) => [
                  { key: `in-${tid}`, placement: [0, y] as [number, number] },
                  { key: `out-${tid}`, placement: [1, y] as [number, number] },
                ]),
                // 任务卡底边端口：返工回返箭头从对应任务卡底边出发
                ...Object.entries(
                  (d.data?.cardBottoms as Record<string, number> | undefined) || {},
                ).map(([tid, b]) => ({
                  key: `down-${tid}`,
                  placement: [0.5, b] as [number, number],
                })),
                // 多仓子行中心端口：同一仓跨阶段连线、汇入共享测试节点都按子行走
                ...Object.entries(
                  (d.data?.lanePorts as Record<string, number> | undefined) || {},
                ).flatMap(([sid, y]) => [
                  { key: `in-lane-${sid}`, placement: [0, y] as [number, number] },
                  { key: `out-lane-${sid}`, placement: [1, y] as [number, number] },
                ]),
              ],
            };
          },
        },
        edge: {
          // 连线保持静态虚线：G6 画布一旦有常驻属性动画就会每帧整幅重绘，静置时也持续吃 GPU
          // 返工回路 / Bug 反馈链用折线走两行之间的空隙：直连会把中间的卡片划穿
          type: (d: any) =>
            d.data?.state === "rework" || d.data?.state === "bug" ? "polyline" : "line",
          style: (d: any) => {
            const state = (d.data?.state as string) || "idle";
            if (state === "rework") {
              return {
                stroke: "#d97706",
                lineWidth: 1.8,
                lineDash: [6, 4],
                endArrow: true,
                endArrowType: "triangle",
                endArrowSize: 9,
                controlPoints: d.data?.via,
                radius: 10,
              };
            }
            if (state === "bug") {
              return {
                stroke: "#7c3aed",
                lineWidth: 1.8,
                endArrow: true,
                endArrowType: "triangle",
                endArrowSize: 8,
                controlPoints: d.data?.via,
                radius: 10,
                labelText: i18n.t("workbench.bugFeedbackRound", { n: d.data?.round ?? 1 }),
                labelFill: "#6d28d9",
                labelFontSize: 11,
                labelBackground: true,
                labelBackgroundFill: "#f5f3ff",
                labelBackgroundRadius: 4,
                labelPadding: [2, 6],
              };
            }
            return {
              stroke: EDGE_COLOR[state] || EDGE_COLOR.idle,
              lineWidth: 1.5,
              // 只有进行中/失败才走虚线，静态链路保持实线，箭头方向一眼可读
              lineDash: state === "live" || state === "bad" ? [4, 4] : undefined,
              endArrow: true,
              endArrowType: "triangle",
              endArrowSize: 8,
            };
          },
        },
        animation: false,
      });

      graphRef.current = graph;
      await graph.render();
      if (disposed) return;
      apply(graph);

      // 普通滚轮留给页面滚动；Ctrl/⌘ + 滚轮（含触控板双指捏合）才缩放
      const showHint = () => {
        setHint(true);
        window.clearTimeout(hintTimer);
        hintTimer = window.setTimeout(() => setHint(false), 1800);
      };
      const syncZoom = () => setZoom(graph.getZoom());
      zoomApi.current = {
        by: (ratio) => {
          graph.zoomBy(ratio);
          syncZoom();
        },
        reset: () => {
          viewRef.current = { w: 0, h: 0, cw: 0 };
          apply(graph);
        },
      };
      wheel = (e: WheelEvent) => {
        if (!e.ctrlKey && !e.metaKey) {
          showHint();
          return;
        }
        e.preventDefault();
        const rect = host.getBoundingClientRect();
        graph.zoomBy(e.deltaY > 0 ? 0.9 : 1.1, false, [e.clientX - rect.left, e.clientY - rect.top]);
        syncZoom();
      };
      host.addEventListener("wheel", wheel, { passive: false });

      // 卡片是真实 DOM 盖在画布上，G6 的 drag-canvas 只能拖空白处；
      // 这里在容器上接管指针，整块都能拖（超过 6px 才算拖，点卡片仍是点击）
      let pan: { x: number; y: number } | null = null;
      let moved = false;
      const onDown = (e: PointerEvent) => {
        if (e.button !== 0) return;
        pan = { x: e.clientX, y: e.clientY };
        moved = false;
      };
      const onMove = (e: PointerEvent) => {
        if (!pan) return;
        const dx = e.clientX - pan.x;
        const dy = e.clientY - pan.y;
        if (!moved && Math.abs(dx) + Math.abs(dy) < 6) return;
        if (!moved) {
          moved = true;
          host.style.userSelect = "none";
        }
        pan = { x: e.clientX, y: e.clientY };
        graph.translateBy([dx, dy]);
      };
      const onUp = () => {
        pan = null;
        if (moved) host.style.userSelect = "";
      };
      // 拖完松手时浏览器还会补一个 click，别让它顺手点开卡片
      const onClickCapture = (e: MouseEvent) => {
        if (moved) {
          moved = false;
          e.stopPropagation();
          e.preventDefault();
        }
      };
      // 双击空白处复位到适配视图
      const onDblClick = (e: MouseEvent) => {
        if (e.target instanceof HTMLCanvasElement) zoomApi.current.reset();
      };
      host.addEventListener("pointerdown", onDown);
      host.addEventListener("pointermove", onMove);
      host.addEventListener("pointerup", onUp);
      host.addEventListener("pointercancel", onUp);
      host.addEventListener("click", onClickCapture, true);
      host.addEventListener("dblclick", onDblClick);
      detachPan = () => {
        host.removeEventListener("pointerdown", onDown);
        host.removeEventListener("pointermove", onMove);
        host.removeEventListener("pointerup", onUp);
        host.removeEventListener("pointercancel", onUp);
        host.removeEventListener("click", onClickCapture, true);
        host.removeEventListener("dblclick", onDblClick);
      };

      // 视口宽度/高度变化（窗口/侧栏折叠/页面撑开）时重新适配
      ro = new ResizeObserver(() => {
        if (graphRef.current === graph) apply(graph);
      });
      ro.observe(host);
      if (host.parentElement) ro.observe(host.parentElement);
    })();

    return () => {
      disposed = true;
      io?.disconnect();
      resolveVisible?.();
      ro?.disconnect();
      detachPan?.();
      window.clearTimeout(hintTimer);
      zoomApi.current = { by: () => {}, reset: () => {} };
      if (wheel) host.removeEventListener("wheel", wheel);
      graphRef.current?.destroy();
      graphRef.current = null;
      viewRef.current = { w: 0, h: 0, cw: 0 };
      dataSigRef.current = "";
    };
  }, [apply]);

  // 轮询、语言切换、筛选：只换数据；宽度或内容尺寸变了才重新适配
  useEffect(() => {
    const graph = graphRef.current;
    if (graph) apply(graph);
  }, [built, apply]);

  return (
    <>
      <div
        ref={hostRef}
        style={{ width: "100%", height: viewH || placeholderH, overflow: "hidden" }}
      />
      <div className="wb-zoom">
        <button type="button" onClick={() => zoomApi.current.by(1 / 1.2)} title={t("workbench.zoomOut")} aria-label={t("workbench.zoomOut")}>
          −
        </button>
        <button type="button" onClick={() => zoomApi.current.reset()} title={t("workbench.zoomReset")} aria-label={t("workbench.zoomReset")}>
          {Math.round(zoom * 100)}%
        </button>
        <button type="button" onClick={() => zoomApi.current.by(1.2)} title={t("workbench.zoomIn")} aria-label={t("workbench.zoomIn")}>
          +
        </button>
      </div>
      {hint && <div className="wb-hint" role="status">{t("workbench.zoomHint")}</div>}
      <div
        ref={measureRef}
        aria-hidden
        style={{ position: "absolute", left: -99999, top: 0, visibility: "hidden", pointerEvents: "none" }}
      >
        {sizedRows.map((row) =>
          row.map((d) => (
            <div
              key={d.id}
              data-wb-id={d.id}
              className={d.datum.kind === "stage" ? `wb-node ${d.datum.state}` : undefined}
              style={{ width: d.w }}
            >
              <NodeBody datum={d.datum} ctx={ctxRef.current} />
            </div>
          )),
        )}
      </div>
    </>
  );
}
