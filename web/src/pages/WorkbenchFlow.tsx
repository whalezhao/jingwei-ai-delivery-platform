import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Graph as G6Graph, GraphData } from "@antv/g6";
import { useTranslation } from "react-i18next";
import {
  Bell,
  Code2,
  FileCheck2,
  FileText,
  FlaskConical,
  GitMerge,
  GitPullRequest,
  Lightbulb,
  ListChecks,
  Rocket,
  type LucideIcon,
} from "lucide-react";
import dayjs from "dayjs";
import i18n, { type MsgKey } from "../i18n";
import EgmMark from "../components/EgmMark";
import Badge, { type BadgeTone } from "../ui/Badge";
import { toast } from "../ui/toast";
import {
  flowCls,
  isMultiRepo,
  multiStageCut,
  multiStages,
  reqStages,
  reqSystems,
  reworkPhase,
  stageCards,
  stageCut,
  stageLinks,
  sysForkKeys,
  sysStageCards,
  sysStages,
  taskStage,
  taskSysId,
  type NodeKey,
  type Req,
  type StageLink,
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
const stamped = (key: MsgKey, s?: string | null) => (s ? `${i18n.t(key)} ${fmtT(s)}` : null);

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

function ciChip(task: Task) {
  const m = task.mr;
  if (!m) return null;
  if (!m.gate) return { cls: "ok", text: i18n.t("workbench.ciOk") };
  if (["ci:failed", "ci:canceled"].includes(m.gate))
    return { cls: "bad", text: i18n.t("workbench.ciFailed", { status: m.gate.slice(3) }) };
  return { cls: "wait", text: i18n.t("workbench.ciWait", { status: m.gate.slice(3) }) };
}
function mergeChip(task: Task) {
  const m = task.mr;
  if (!m) return null;
  if (m.flow_state === "merged")
    return { cls: "ok", text: i18n.t("workbench.mergedBranch", { branch: m.target_branch }) };
  if (m.flow_state === "conflict_notified") return { cls: "bad", text: i18n.t("workbench.conflict") };
  if (m.flow_state === "hold_not_mergeable") return { cls: "wait", text: i18n.t("workbench.holdMergeable") };
  return null;
}
/** 任务卡种类标签：流水线上走到哪一段（终态三分类 + 中间阶段） */
function taskPhase(task: Task, r: Req, sys?: Sys): [BadgeTone, MsgKey] {
  const reviewOn = sys ? sys.review_on : r.review_on;
  const mergeOn = sys ? sys.merge_on : r.merge_on;
  if (task.outcome === "merged") return ["success", "workbench.phase.merged"];
  if (task.outcome === "closed") return ["warning", "workbench.phase.closed"];
  if (task.outcome === "failed" || task.status === "failed") return ["danger", "workbench.phase.failed"];
  if (task.mr_iid || task.status === "pushed") {
    if (!reviewOn) return ["info", task.mr_iid ? "workbench.phase.pendingMerge" : "workbench.phase.submitting"];
    const m = task.mr;
    if (!m || m.verdict === "pending" || m.verdict === "modify") return ["info", "workbench.phase.review"];
    if (m.verdict === "failed") return ["danger", "workbench.phase.reviewFailed"];
    if (m.gate) return ["info", "workbench.phase.ci"];
    return ["info", mergeOn ? "workbench.phase.autoMerging" : "workbench.phase.pendingMerge"];
  }
  if (task.status === "pending") return ["neutral", "workbench.phase.grabbing"];
  return ["info", "workbench.phase.developing"];
}

const NODE_LABEL: Record<NodeKey, MsgKey> = {
  doc: "workbench.node.doc",
  plan: "workbench.node.plan",
  dev: "workbench.node.dev",
  review: "workbench.node.review",
  ci: "workbench.node.ci",
  merge: "workbench.node.merge",
  deploy: "workbench.node.deploy",
  test: "workbench.node.test",
  notify: "workbench.node.notify",
};

/** 需求轨道节点（带展示标签）；状态计算见 workbenchFlowModel.reqStages */
function reqNodes(r: Req): { key: NodeKey; label: MsgKey; state: St }[] {
  return reqStages(r).map((n) => ({ key: n.key, label: NODE_LABEL[n.key], state: n.state }));
}

const VERDICT: Record<string, MsgKey> = {
  approve: "workbench.verdict.approve",
  modify: "workbench.verdict.modify",
  failed: "workbench.verdict.failed",
};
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

/** 阶段卡上的核心信息：没挂任务卡时，这一格也要看出「做了什么、什么时候」 */
function nodeInfo(r: Req, key: NodeKey, state: St): { main: string; sub?: string | null; at?: string | null } {
  const first = r.tasks[0];
  const m = first?.mr || null;
  const step = i18n.t(STEP_TEXT[state]);
  if (key === "doc")
    return {
      main: r.doc ? i18n.t("workbench.docVersion", { version: r.doc.version, file: r.doc.filename }) : step,
      at: stamped("workbench.stampedDoc", r.doc?.time),
    };
  if (key === "plan")
    return state === "ok"
      ? {
          main: r.plan
            ? i18n.t("workbench.finalizedV", { version: r.plan.version })
            : i18n.t("workbench.finalized"),
          at: stamped("workbench.stampedDoc", r.plan?.time),
        }
      : { main: i18n.t("workbench.discussing") };
  if (key === "dev")
    return {
      main: r.tasks.length ? i18n.t("workbench.tasksN", { n: r.tasks.length }) : step,
      sub: first?.runner_name ? `⚡ ${first.runner_name}` : null,
      at: stamped("workbench.stampedStart", first?.created_at),
    };
  if (key === "review") {
    if (!m) return { main: step };
    return {
      main: `${VERDICT[m.verdict] ? i18n.t(VERDICT[m.verdict]) : i18n.t("workbench.verdict.pending")}${
        m.issues ? i18n.t("workbench.issues", { n: m.issues }) : ""
      }`,
      at: stamped("workbench.stampedReview", m.created_at),
    };
  }
  if (key === "ci")
    return {
      main: (first && ciChip(first)?.text) || step,
      at: stamped("workbench.stampedUpdate", m?.updated_at),
    };
  if (key === "merge")
    return {
      main: (first && mergeChip(first)?.text) || step,
      at: stamped("workbench.stampedUpdate", m?.updated_at),
    };
  return {
    main: r.owners.length
      ? i18n.t("workbench.octoOwners", { owners: r.owners.join(i18n.t("projects.listSep")) })
      : i18n.t("workbench.noOwners"),
    at: stamped("workbench.stampedMr", m?.created_at),
  };
}

/** 多仓子行的阶段信息：任务/MR/部署都只看这个仓自己的数据。 */
function sysNodeInfo(
  r: Req,
  sys: Sys,
  key: NodeKey,
  state: St,
  tasks: Task[],
): { main: string; sub?: string | null; at?: string | null } {
  const first = tasks[0];
  const m = first?.mr || null;
  const step = i18n.t(STEP_TEXT[state]);
  if (key === "dev")
    return {
      main: tasks.length ? i18n.t("workbench.tasksN", { n: tasks.length }) : step,
      sub: first?.runner_name ? `⚡ ${first.runner_name}` : null,
      at: stamped("workbench.stampedStart", first?.created_at),
    };
  if (key === "review") {
    if (!m) return { main: step };
    return {
      main: `${VERDICT[m.verdict] ? i18n.t(VERDICT[m.verdict]) : i18n.t("workbench.verdict.pending")}${
        m.issues ? i18n.t("workbench.issues", { n: m.issues }) : ""
      }`,
      at: stamped("workbench.stampedReview", m.created_at),
    };
  }
  if (key === "ci")
    return {
      main: (first && ciChip(first)?.text) || step,
      at: stamped("workbench.stampedUpdate", m?.updated_at),
    };
  if (key === "merge")
    return {
      main: (first && mergeChip(first)?.text) || step,
      at: stamped("workbench.stampedUpdate", m?.updated_at),
    };
  if (key === "deploy")
    return sys.deploy
      ? {
          main: `${sys.deploy.environment} · ${sys.deploy.sha.slice(0, 8)}`,
          at: stamped("workbench.stampedDeploy", sys.deploy.at),
        }
      : { main: step };
  const owners = sys.owners?.length ? sys.owners : r.owners;
  return {
    main: owners.length
      ? i18n.t("workbench.octoOwners", { owners: owners.join(i18n.t("projects.listSep")) })
      : i18n.t("workbench.noOwners"),
    at: stamped("workbench.stampedMr", m?.created_at),
  };
}

type FlowCtx = {
  onOpenReq: (r: Req) => void;
  onOpenTask: (task: Task) => void;
};
type LaneModel = {
  system: Sys;
  cards: Task[];
  state: St;
  expert: string | null;
  info: ReturnType<typeof nodeInfo>;
  /** 该仓本轮全部任务：各阶段列按同一顺序渲染，当前列没有卡片的任务用透明占位卡保持同行 */
  slots?: Task[];
  /** 非开发列补一个透明专家位，避免开发列的专家把卡片顶低导致跨列错位 */
  expertPad?: string | null;
  /** 该仓不参与当前分叉阶段，只占一个同高槽位维持各列仓库子行对齐 */
  spacer?: boolean;
};
type FlowStage = {
  kind: "stage";
  req: Req;
  key: NodeKey;
  label: MsgKey;
  state: St;
  cards: Task[];
  expert: string | null;
  info: ReturnType<typeof nodeInfo>;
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
};
type FlowDatum =
  | { kind: "req"; req: Req }
  | { kind: "rework"; req: Req; round: number }
  | FlowStage;

/** 任务卡：并进流程里它当前所处的阶段节点，带该阶段的必要信息 */
function TaskCard({
  task,
  r,
  sys,
  onOpen,
  ghost,
}: {
  task: Task;
  r: Req;
  sys?: Sys;
  onOpen: () => void;
  ghost?: boolean;
}) {
  const { t } = useTranslation();
  const denied = t("errors.denied");
  const cls = flowCls(task);
  const ci = ciChip(task);
  const mg = mergeChip(task);
  const phase = taskPhase(task, r, sys);
  const notified = taskStage(task, r, sys) === "notify";
  const ownerList = sys?.owners?.length ? sys.owners : r.owners;
  const status = TASK_STATUS[task.status];
  return (
    <div
      className={`wb-card wb-task ${cls}`}
      data-card-id={ghost ? undefined : task.id}
      aria-hidden={ghost || undefined}
      style={ghost ? { visibility: "hidden" } : undefined}
    >
      <div className="wb-task-head">
        <i className={`wb-dot ${cls}`} />
        <span
          className={`wb-task-title${task.can_open ? "" : " muted"}`}
          title={task.can_open ? task.scope || task.title || "" : t("workbench.scopeDenied")}
          onClick={task.can_open ? undefined : () => toast.info(denied)}
        >
          {task.title || task.code}
        </span>
        <span
          className="wb-task-time"
          title={t("workbench.createdUpdated", { created: fullT(task.created_at), updated: fullT(task.updated_at) })}
        >
          🕒 {fmtT(task.updated_at) || "—"}
        </span>
      </div>
      <div className="wb-chips">
        {/* 阶段标签放 chips 行：卡片只有 100 多像素宽，挤在标题行会被顶出卡片外 */}
        <Badge tone={phase[0]} className="wb-phase">{t(phase[1])}</Badge>
        <a
          className={`wb-chip mono${task.can_open ? "" : " muted"}`}
          title={task.can_open ? t("workbench.viewTask", { code: task.code }) : denied}
          onClick={task.can_open ? onOpen : () => toast.info(denied)}
        >
          {task.code}
        </a>
        <span className="wb-chip">
          {task.runner_name
            ? `⚡ ${task.runner_name}`
            : task.status === "queued"
              ? t("workbench.queued")
              : "·"}
        </span>
        {task.agents && task.agents.sub > 0 && (
          <a
            className={`wb-chip${cls === "live" ? " live" : ""}${task.can_open ? "" : " muted"}`}
            onClick={task.can_open ? onOpen : () => toast.info(denied)}
            title={t("workbench.eventsTip", { n: task.agents.events })}
          >
            {cls === "live"
              ? t("workbench.mainSubLive", { n: task.agents.sub })
              : t("workbench.mainSub", { n: task.agents.sub })}
          </a>
        )}
        {task.mr_iid ? (
          <span className="wb-chip">
            MR{" "}
            {task.mr_url ? (
              <a href={task.mr_url} target="_blank" rel="noreferrer" className="mono">
                !{task.mr_iid}
              </a>
            ) : (
              <span className="mono">!{task.mr_iid}</span>
            )}{" "}
            {VERDICT[task.mr?.verdict || ""] ? t(VERDICT[task.mr?.verdict || ""]) : "⏳"}
          </span>
        ) : (
          <span className="wb-chip">{status ? t(status) : task.status}</span>
        )}
        {task.mr && task.mr.issues > 0 && (
          <span className="wb-chip wait">{t("workbench.issuesShort", { n: task.mr.issues })}</span>
        )}
        {ci && (task.mr?.pipeline_url && ci.cls !== "ok" ? (
          <a className={`wb-chip ${ci.cls}`} href={task.mr.pipeline_url} target="_blank" rel="noreferrer">
            {ci.text} ↗
          </a>
        ) : (
          <span className={`wb-chip ${ci.cls}`}>{ci.text}</span>
        ))}
        {mg && <span className={`wb-chip ${mg.cls}`}>{mg.text}</span>}
      </div>
      {task.mr?.summary && (
        <div className="wb-note" title={task.mr.summary}>
          {task.mr.summary}
        </div>
      )}
      {notified && (
        <div className="wb-note">
          📣 {task.mr_iid ? t("workbench.notifiedOwners") : t("workbench.pendingNotifyOwners")}
          {ownerList.length
            ? t("workbench.ownersJoin", { owners: ownerList.join(t("projects.listSep")) })
            : t("workbench.ownersUnset")}
        </div>
      )}
      {task.error && (
        <div className="wb-error" title={task.error}>
          ⚠ {task.error}
        </div>
      )}
    </div>
  );
}

function ReqCard({ req, ctx }: { req: Req; ctx: FlowCtx }) {
  const { t } = useTranslation();
  return (
    <div
      className={`wb-card wb-req-card s-${req.status}${req.can_open ? "" : " muted-card"}`}
      title={req.can_open ? undefined : t("errors.denied")}
      onClick={() => (req.can_open ? ctx.onOpenReq(req) : toast.info(t("errors.denied")))}
    >
      <div className="wb-req-top">
        <Badge tone={REQ_STATUS[req.status]?.[0] ?? "neutral"}>
          {REQ_STATUS[req.status] ? t(REQ_STATUS[req.status][1]) : req.status}
        </Badge>
        <span className={`wb-req-type${req.req_type === "bug" ? " bug" : ""}`}>
          {t(req.req_type === "bug" ? "requirements.typeBug" : "requirements.typeRequirement")}
        </span>
        {(req.bug_round || 0) > 0 && (
          <span className="wb-req-round">{t("workbench.bugRoundBadge", { n: req.bug_round ?? 0 })}</span>
        )}
        <span className="mono wb-req-code">{req.code}</span>
      </div>
      <div className="wb-req-title" title={req.title}>
        {req.title}
      </div>
      <div className="wb-req-meta">
        {req.system_name} · {req.claimant_name || t("workbench.unclaimed")} ·{" "}
        {t("workbench.taskCount", { n: req.tasks.length })}
        {req.created_at ? ` · ${t("workbench.created", { time: fmtT(req.created_at) ?? "" })}` : ""}
      </div>
    </div>
  );
}

/** 节点内容：贴底排，专家卡在上、任务/阶段卡在下 */
function NodeBody({ datum, ctx }: { datum: FlowDatum; ctx: FlowCtx }) {
  const { t } = useTranslation();
  if (datum.kind === "req") return <ReqCard req={datum.req} ctx={ctx} />;
  if (datum.kind === "rework") {
    const round = datum.round;
    const phase = reworkPhase(datum.req, round);
    let text: string = t("workbench.reworkStopped", { n: round });
    if (phase === "planning") text = t("workbench.reworkPlanning", { n: round });
    else if (phase === "reviewing") text = t("workbench.reworkReviewing");
    else if (phase === "developing") text = t("workbench.reworkDeveloping", { n: round });
    else if (phase === "done") text = t("workbench.reworkDone", { n: round });
    return (
      <div className="wb-rework" title={t("workbench.rework")}>
        <b>{t("workbench.reworkCard", { n: round })}</b>
        <small>{text}</small>
      </div>
    );
  }
  const { req, state, cards, expert, info, label, lanes, laneSlots, taskSlots, expertPad } =
    datum as FlowStage;
  const cardSlots = (slots: Task[] | undefined, real: Task[], sys?: Sys) => {
    const ids = new Set(real.map((x) => x.id));
    return (slots || real).map((task) => (
      <TaskCard
        key={task.id}
        task={task}
        r={req}
        sys={sys}
        ghost={!ids.has(task.id)}
        onOpen={() => ctx.onOpenTask(task)}
      />
    ));
  };
  if (lanes) {
    const firstReal = lanes.findIndex((l) => !l.spacer);
    return (
      <div className={`wb-node multi ${state}`}>
        <div className="wb-lanes">
          {lanes.map((lane, li) =>
            lane.spacer ? (
              <div
                key={lane.system.id}
                className="wb-lane-spacer"
                aria-hidden
                style={{ height: laneSlots?.[lane.system.id] || 0 }}
              />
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
                      />
                    </>
                  )}
                  {lane.cards.length ? (
                    <div className="wb-cards">{cardSlots(lane.slots, lane.cards, lane.system)}</div>
                  ) : (
                    <div className={`wb-step ${lane.state}`}>
                      <b>{t(label)}</b>
                      <small title={lane.info.main}>{lane.info.main}</small>
                      {lane.info.sub && <small title={lane.info.sub}>{lane.info.sub}</small>}
                      {lane.info.at && <time>{lane.info.at}</time>}
                    </div>
                  )}
                </div>
              </div>
            ),
          )}
        </div>
      </div>
    );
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
          />
        </>
      ) : null}
      {cards.length ? (
        <div className="wb-cards">{cardSlots(taskSlots, cards)}</div>
      ) : (
        <div className={`wb-step ${state}`}>
          <b>
            {t(label)}
            {datum.key === "plan" && req.plan_egm && (
              <span className="wb-egm" title={t("workbench.egmPlan")}>
                <EgmMark size={11} />
              </span>
            )}
          </b>
          <small title={info.main}>{info.main}</small>
          {info.sub && <small title={info.sub}>{info.sub}</small>}
          {info.at && <time>{info.at}</time>}
        </div>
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
): Draft[][] {
  return orderReqs(reqs).flatMap((r) => {
    const round = Math.max(r.rework?.round ?? 0, ...r.tasks.map((t) => t.rework_round ?? 0));
    // 返工是一次新的执行：上一轮的卡片不复用，每轮各画一行
    const pass0 = round ? r.tasks.filter((t) => (t.rework_round ?? 0) === 0) : r.tasks;
    const passTasks = (n: number) => r.tasks.filter((t) => (t.rework_round ?? 0) === n);
    const project = projects.find((p) => p.id === r.system_id);
    const expertFor = (key: NodeKey) => {
      if (key === "doc") return agentLabel(agentNames, r.doc_agent?.id, r.doc_agent?.name);
      if (key === "plan") return agentLabel(agentNames, r.plan_agent?.id, r.plan_agent?.name);
      if (key === "dev") return agentLabel(agentNames, project?.am_agent_id, null);
      return null;
    };

    if (isMultiRepo(r)) {
      const systems = reqSystems(r);
      const multiStageRow = (tasks: Task[], tag: string, reworkRound: number | null): Draft[] => {
        // 返工轮只画本轮有任务的仓，不留待开发空子行
        const activeSystems =
          reworkRound === null
            ? systems
            : systems.filter((sys) => tasks.some((t) => taskSysId(t, r) === sys.id));
        const view = tasks === r.tasks ? r : { ...r, tasks };
        const rowKey = `${r.id}:${tag || "0"}`;
        const devExpert = (sys: Sys) => {
          const proj = projects.find((p) => p.id === sys.id);
          return proj?.am_agent_id ? agentLabel(agentNames, proj.am_agent_id, null) : null;
        };
        const nodes = multiStages(view, tasks).map((n) => ({ ...n, label: NODE_LABEL[n.key] }));
        const cut = multiStageCut(view, tasks, nodes);
        const out: Draft[] = [];
        nodes.forEach((n, i) => {
          // 返工行不画文档节点，方案列由返工卡代替
          if (reworkRound !== null && n.key === "doc") return;
          const keepReworkPlan = reworkRound !== null && n.key === "plan";
          if (i > cut && !keepReworkPlan) return;
          if (n.key === "plan" && reworkRound !== null) {
            out.push({
              id: `req-${r.id}-${tag}rework`,
              w: stageW,
              datum: { kind: "rework", req: r, round: reworkRound },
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
                  info: { main: "" },
                  spacer: true,
                };
              }
              const sysTasks = tasks.filter((t) => taskSysId(t, r) === sys.id);
              const cards = sysStageCards(sysTasks, view, sys)[n.key] || [];
              const laneState =
                sysStages(view, sys, sysTasks).find((s) => s.key === n.key)?.state || "idle";
              const sysExpert = devExpert(sys);
              return {
                system: sys,
                cards,
                state: laneState,
                expert: n.key === "dev" ? sysExpert : null,
                expertPad: n.key === "dev" ? null : sysExpert,
                slots: sysTasks,
                info: sysNodeInfo(view, sys, n.key, laneState, sysTasks),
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
                info: { main: "" },
                multi: true,
                rowKey,
                lanes,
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
              info: nodeInfo(view, n.key, n.state),
            },
          });
        });
        return out;
      };

      const rows: Draft[][] = [
        [
          { id: `req-${r.id}`, w: REQ_W, datum: { kind: "req", req: r } },
          ...multiStageRow(pass0, "", null),
        ],
      ];
      for (let n = 1; n <= round; n++) rows.push(multiStageRow(passTasks(n), `p${n}-`, n));
      return rows;
    }

    const stageRow = (tasks: Task[], tag: string, reworkRound: number | null): Draft[] => {
      const devExpert = expertFor("dev");
      // 每轮只看本轮的任务：卡片数、阶段状态都按这一行自己的任务算
      const view = tasks === r.tasks ? r : { ...r, tasks };
      const cardsByNode = stageCards(tasks, view);
      const nodes = reqNodes(view);
      const cut = stageCut(view, tasks, nodes);
      const out: Draft[] = [];
      nodes.forEach((n, i) => {
        // 返工行不画文档节点，方案列由返工卡代替
        if (reworkRound !== null && n.key === "doc") return;
        // 返工件本身可能在还没派发新任务时就该显示，不跟随后面的空阶段一起裁掉
        const keepReworkPlan = reworkRound !== null && n.key === "plan";
        if (i > cut && !keepReworkPlan) return;
        if (n.key === "plan" && reworkRound !== null) {
          out.push({
            id: `req-${r.id}-${tag}rework`,
            w: stageW,
            datum: { kind: "rework", req: r, round: reworkRound },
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
            info: nodeInfo(view, n.key, n.state),
            taskSlots: tasks,
            expertPad: n.key === "dev" ? null : devExpert,
          },
        });
      });
      return out;
    };

    const rows: Draft[][] = [
      [
        { id: `req-${r.id}`, w: REQ_W, datum: { kind: "req", req: r } },
        ...stageRow(pass0, "", null),
      ],
    ];
    for (let n = 1; n <= round; n++) rows.push(stageRow(passTasks(n), `p${n}-`, n));
    return rows;
  });
}

/** 阶段泳道按固定顺序排列，全部始终显示；列宽等分容器宽度 */
const LANE_ORDER: NodeKey[] = [
  "doc",
  "plan",
  "dev",
  "review",
  "ci",
  "merge",
  "deploy",
  "test",
  "notify",
];
const LANE_HEAD_H = 30;
/** 阶段图标：与侧栏菜单同一套 lucide 线性图标 */
const LANE_ICON: Record<NodeKey, LucideIcon> = {
  doc: FileCheck2,
  plan: Lightbulb,
  dev: Code2,
  review: GitPullRequest,
  ci: FlaskConical,
  merge: GitMerge,
  deploy: Rocket,
  test: ListChecks,
  notify: Bell,
};
/** 阶段列最窄宽度：再窄就没法读，改为整体缩放 */
const MIN_STAGE_W = 104;

/** 阶段列等分容器宽度（留出需求列、列间距与两侧留白） */
function stageWidth(availW: number): number {
  if (!availW) return CARD_W;
  const n = LANE_ORDER.length;
  return Math.max(MIN_STAGE_W, (availW - PAD * 2 - REQ_W - GAP * n) / n);
}

/** 多仓行连线：共享方案扇出到各仓开发子行，各仓阶段独立串联，最后汇入一个共享测试/通知节点。 */
function multiRowEdges(row: Draft[]): any[] {
  const edges: any[] = [];
  const drafts = row.filter((d) => d.datum.kind === "stage") as (Draft & { datum: FlowStage })[];
  if (!drafts.length) return edges;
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
  if (reqDraft && reqDraft.datum.kind === "req" && reqDraft.id !== first.id) {
    push(reqDraft, first, first.datum.state, "out", "in", "stage");
  }
  const shared = new Set<NodeKey>(["doc", "plan", "test", "notify"]);
  for (let i = 0; i < drafts.length - 1; i++) {
    const a = drafts[i];
    const b = drafts[i + 1];
    if (shared.has(a.datum.key) && shared.has(b.datum.key)) {
      push(a, b, b.datum.state, "out", "in", "stage");
    }
  }

  // 返工行的方案列是返工卡（不是 stage），同样要扇出到各仓开发子行
  const planD = byKey.get("plan") || row.find((d) => d.datum.kind === "rework");
  const devD = byKey.get("dev");
  if (planD && devD?.datum.lanes) {
    for (const lane of devD.datum.lanes) {
      const sid = lane.system.id;
      if (lane.cards.length) {
        for (const task of lane.cards) {
          push(planD, devD, flowCls(task), "out", `in-${task.id}`, `s${sid}-t${task.id}`);
        }
      } else {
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
    for (let i = 0; i < active.length - 1; i++) {
      const ka = active[i];
      const kb = active[i + 1];
      const da = byKey.get(ka)!;
      const db = byKey.get(kb)!;
      const la = lanes.get(ka)!;
      const lb = lanes.get(kb)!;
      for (const link of stageLinks(
        { cards: la.cards, state: la.state },
        { cards: lb.cards, state: lb.state },
      )) {
        const sourcePort = link.fromCard ? `out-${link.taskId}` : `out-lane-${sys.id}`;
        const targetPort = link.toCard ? `in-${link.taskId}` : `in-lane-${sys.id}`;
        const tag = link.taskId != null ? `s${sys.id}-t${link.taskId}` : `s${sys.id}-l`;
        push(da, db, link.state, sourcePort, targetPort, tag);
      }
    }
    const lastKey = active[active.length - 1];
    if (!lastKey) continue;
    const lastDraft = byKey.get(lastKey)!;
    const lastLane = lanes.get(lastKey)!;
    const lastIdx = row.indexOf(lastDraft);
    const nextShared = row
      .slice(lastIdx + 1)
      .find((d) => d.datum.kind === "stage" && ["test", "notify"].includes((d.datum as FlowStage).key));
    if (!nextShared) continue;
    if (lastLane.cards.length && lastKey !== "deploy") {
      for (const task of lastLane.cards) {
        push(lastDraft, nextShared, flowCls(task), `out-${task.id}`, "in", `s${sys.id}-t${task.id}`);
      }
    } else {
      const nextState =
        nextShared.datum.kind === "stage" ? (nextShared.datum as FlowStage).state : "idle";
      push(lastDraft, nextShared, nextState, `out-lane-${sys.id}`, "in", `s${sys.id}-l`);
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
): { data: GraphData; width: number; height: number } {
  const nodes: any[] = [];
  const edges: any[] = [];

  const keys = LANE_ORDER;
  const rowBands: { top: number; bottom: number; req: Req | null }[] = [];
  const nodePos = new Map<string, { x: number; y: number; w: number; h: number; row: number }>();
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
        datum.lanes!.forEach((lane) => {
          const measured = ly[String(lane.system.id)];
          lanePorts[lane.system.id] =
            typeof measured === "number" ? Math.max(0.02, Math.min(0.98, measured)) : 0.5;
          allCards.push(...lane.cards);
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
        // 多仓行：分叉列按顶部对齐让各仓子行跨阶段连成直线；共享节点（需求/文档/方案/测试/通知）垂直居中
        nodeData = { ...(nodeData as any), centerPort: true } as FlowDatum;
      }
      const y = multiRow ? (forkStage ? top + h / 2 : top + rowH / 2) : top + rowH - h / 2;
      nodes.push({
        id: d.id,
        data: nodeData,
        style: { x: nx + w / 2, y, size: [w, h] },
      });
      nodePos.set(d.id, { x: nx + w / 2, y, w, h, row: ri });
      if (i > 0 && !multiRow) {
        const prev = row[i - 1];
        const prevDatum = prev.datum as FlowDatum;
        const links: StageLink[] =
          datum.kind === "stage" && prevDatum.kind === "stage"
            ? stageLinks(prevDatum, datum)
            : datum.kind === "stage" && prevDatum.kind === "rework"
              ? stageLinks({ cards: [], state: "idle" }, datum)
              : [
                  {
                    state: datum.kind === "stage" ? datum.state : "idle",
                    fromCard: false,
                    toCard: false,
                  },
                ];
        links.forEach((link) => {
          edges.push({
            // 任务/状态进 id：对应关系或状态一变就重建边，蚂蚁线动画才会重启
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
      // 上一行（首轮是主链路行，后续是上一轮返工行）的评审 → 本轮返工卡（打回）
      const prevRow = rows[ri - 1] || [];
      const prevReview =
        prevRow.find((d) => d.datum.kind === "stage" && (d.datum as FlowStage).key === "review") ||
        [...prevRow].reverse().find((d) => d.datum.kind === "stage");
      const reviewId = prevReview?.id;
      const from = reviewId ? nodes.find((n) => n.id === reviewId) : undefined;
      if (from && reviewId && prevReview) {
        // 走两行之间的空隙折返，不压任何卡片：对应任务卡底 → 行间 → 返工卡顶
        const prevDatum = from.data as FlowStage;
        const reworkRound = (rework.datum as { round: number }).round;
        const r = (rework.datum as { req: Req }).req;
        const prevRoundTask = r.tasks.find(
          (t) => (t.rework_round ?? 0) === Math.max(0, reworkRound - 1),
        );
        const roundTask =
          prevRoundTask || r.tasks.find((t) => (t.rework_round ?? 0) === reworkRound);
        const roundSys = roundTask ? taskSysId(roundTask, r) : undefined;
        let srcTask: Task | undefined;
        if (prevDatum.lanes) {
          const lane =
            (roundSys != null
              ? prevDatum.lanes.find((l) => l.system.id === roundSys && l.cards.length)
              : undefined) || prevDatum.lanes.find((l) => l.cards.length);
          srcTask =
            lane?.cards.find((t) => (t.rework_round ?? 0) === Math.max(0, reworkRound - 1)) ||
            lane?.cards[0];
        } else {
          srcTask =
            prevDatum.cards.find((t) => (t.rework_round ?? 0) === Math.max(0, reworkRound - 1)) ||
            prevDatum.cards[0];
        }
        const bottomNorm = srcTask ? prevDatum.cardBottoms?.[srcTask.id] : undefined;
        const srcX = from.style.x;
        const nodeBottom = from.style.y + from.style.size[1] / 2;
        const srcBottom =
          typeof bottomNorm === "number"
            ? from.style.y - from.style.size[1] / 2 + bottomNorm * from.style.size[1]
            : nodeBottom;
        // 行间走线带：上一行底与当前行顶的正中
        const bandY = top - REWORK_GAP / 2;
        const reviewKey = (prevReview.datum as FlowStage).key;
        const via: [number, number][] = [];
        const sourcePort = srcTask && typeof bottomNorm === "number" ? `down-${srcTask.id}` : "down";
        if (srcBottom < nodeBottom - 2 && colX[reviewKey]) {
          // 发起点上方还有同列卡片：贴卡底横向让到列间空隙，再沿空隙下到行间折回，避免竖线穿卡
          const gutterX = colX[reviewKey] + stageW + GAP / 2;
          const turnY = srcBottom + 4;
          via.push([srcX, turnY], [gutterX, turnY], [gutterX, bandY], [reworkX, bandY]);
        } else {
          via.push([srcX, bandY], [reworkX, bandY]);
        }
        edges.push({
          id: `e-rework-in-${rework.id}`,
          source: reviewId,
          target: rework.id,
          data: { state: "rework", via },
          style: { sourcePort, targetPort: "up" },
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

  // Bug 反馈链：父需求 deploy 节点（无 deploy 时退到 merge / plan）→ 子需求 plan 卡片
  rowBands.forEach((band) => {
    const child = band.req;
    const parentId = child?.parent_requirement_id;
    if (!child || !parentId) return;
    const targetId = `req-${child.id}-plan`;
    const dst = nodePos.get(targetId);
    if (!dst) return;
    const candidates = [`req-${parentId}-deploy`, `req-${parentId}-merge`, `req-${parentId}-plan`];
    let srcId = candidates.find((id) => nodePos.has(id));
    if (!srcId) {
      for (const id of nodePos.keys()) {
        if (id.startsWith(`req-${parentId}-`) && id.endsWith("-deploy")) {
          srcId = id;
          break;
        }
      }
    }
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

  const height = Math.max(top, 1);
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
}: {
  reqs: Req[];
  projects: any[];
  agentNames: Record<string, string>;
  onOpenReq: (r: Req) => void;
  onOpenTask: (task: Task) => void;
}) {
  const { t } = useTranslation();
  const hostRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLDivElement>(null);
  const graphRef = useRef<G6Graph | null>(null);
  const builtRef = useRef<ReturnType<typeof layout> | null>(null);
  /** 上次适配时的画布尺寸与内容宽度；一致就不动相机，保住用户的缩放/平移 */
  const viewRef = useRef({ w: 0, h: 0, cw: 0 });
  const ctxRef = useRef<FlowCtx>({ onOpenReq, onOpenTask });
  ctxRef.current = { onOpenReq, onOpenTask };
  const [zoom, setZoom] = useState(1);
  const [hint, setHint] = useState(false);
  const zoomApi = useRef<{ by: (ratio: number) => void; reset: () => void }>({ by: () => {}, reset: () => {} });
  /** 容器宽度：泳道按它铺满，跟着浏览器宽度重排 */
  const [availW, setAvailW] = useState(0);

  const stageW = stageWidth(availW);
  const rows = useMemo(
    () => buildRows(reqs, projects, agentNames, stageW),
    [reqs, projects, agentNames, stageW, i18n.language],
  );
  const [heights, setHeights] = useState<Record<string, number>>({});
  const [cardYs, setCardYs] = useState<
    Record<string, Record<number, { y: number; bottom: number }>>
  >({});
  const [laneYs, setLaneYs] = useState<Record<string, Record<string, number>>>({});
  const [laneSlots, setLaneSlots] = useState<Record<string, Record<number, number>>>({});
  const [viewH, setViewH] = useState(0);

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
        const lr = laneEl.getBoundingClientRect();
        const rowKey = laneEl.dataset.rowKey;
        const sid = Number(laneEl.dataset.laneId);
        if (rowKey && sid) {
          const m = (nextSlots[rowKey] ||= {});
          if (lr.height > (m[sid] || 0)) m[sid] = Math.ceil(lr.height);
        }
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
    () => layout(sizedRows, heights, stageW, cardYs, laneYs),
    [sizedRows, heights, stageW, cardYs, laneYs],
  );
  builtRef.current = built;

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
    const h = Math.max(1, Math.ceil(b.height * scale));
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
  }, []);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let disposed = false;
    let wheel: ((e: WheelEvent) => void) | undefined;
    let ro: ResizeObserver | undefined;
    let detachPan: (() => void) | undefined;
    let hintTimer: number | undefined;
    (async () => {
      const [{ Graph, ExtensionCategory, register, Line }, { ReactNode }] = await Promise.all([
        import("@antv/g6"),
        import("@antv/g6-extension-react"),
      ]);
      if (disposed) return;

      if (!registered) {
        registered = true;
        register(ExtensionCategory.NODE, "workbench-node", ReactNode);

        class FlowEdge extends Line {
          onCreate() {
            // 元素属性里只有 style，状态靠 style.wbState 带进来
            const state = (this as any).attributes?.wbState;
            if (state !== "live" && state !== "bad") return;
            if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
            // lineDashOffset 变小，虚线才沿路径向前走（变大就退回去了）；-16 = 两个周期，循环无跳变
            (this as any).shapeMap?.key?.animate?.(
              [{ lineDashOffset: 0 }, { lineDashOffset: -16 }],
              { duration: 700, iterations: Infinity },
            );
          }
        }
        register(ExtensionCategory.EDGE, "workbench-edge", FlowEdge);
      }

      const graph = new Graph({
        container: host,
        width: built.width,
        height: built.height,
        data: { nodes: [], edges: [] },
        zoomRange: [0.2, 2],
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
          // 返工回路 / Bug 反馈链用折线走两行之间的空隙：直连会把中间的卡片划穿
          type: (d: any) =>
            d.data?.state === "rework" || d.data?.state === "bug" ? "polyline" : "workbench-edge",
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
                wbState: "bug",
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
              wbState: state,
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

      // 视口宽度变化（窗口/侧栏折叠）时重新适配
      ro = new ResizeObserver(() => {
        if (graphRef.current === graph) apply(graph);
      });
      ro.observe(host);
    })();

    return () => {
      disposed = true;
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
      <div ref={hostRef} style={{ width: "100%", height: viewH || built.height, overflow: "hidden" }} />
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
