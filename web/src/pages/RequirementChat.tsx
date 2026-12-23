import { Fragment, memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import Page from "../Page";
import {
  ArrowUp,
  Bot,
  Bug,
  ClipboardCheck,
  Building2,
  Check,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleHelp,
  CircleStop,
  Brain,
  CircleX,
  Clock,
  Code2,
  Eraser,
  FileSearch,
  FileText,
  Globe,
  Inbox,
  Lightbulb,
  ListChecks,
  LoaderCircle,
  Maximize2,
  MessageSquare,
  Minimize2,
  PanelRightClose,
  PanelRightOpen,
  Paperclip,
  Pencil,
  PenLine,
  RotateCcw,
  Search,
  ShieldCheck,
  Sparkles,
  Target,
  Trash2,
  Users,
  Wrench,
  X,
} from "lucide-react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useTranslation } from "react-i18next";
import AmSelect from "../components/AmSelect";
import { useAmEnabled } from "../am";
import PersonAvatar from "../components/PersonAvatar";
import { LogoMark } from "../components/Logo";
import DocPreview from "../components/DocPreview";
import EgmMark from "../components/EgmMark";
import { rawNode } from "../eventNodes";
import { api, isAdmin, token } from "../api";
import { ballForAgentEvent, flashBall, setBallBase } from "../ball";
import i18n, { type MsgKey } from "../i18n";
import { qa, type QaEnv, type QaTestRun } from "../qa";
import { TriggerBadge } from "./qa/kit";
import { reviewHasBlockers } from "./planReviewModel";
import { Button } from "../components/motion/button/index";
import ErrorState from "../ui/ErrorState";
import { usePolling } from "../hooks/usePolling";
import { Drawer } from "../components/motion/drawer";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
import { Popover, PopoverTrigger, PopoverContent } from "../components/motion/popover";
import Badge, { type BadgeTone } from "../ui/Badge";
import { Chain, FileChip, type ChainItem } from "../ui/Chain";
import SearchSelect from "../ui/SearchSelect";
import { confirm } from "../ui/confirm";
import { toast } from "../ui/toast";
import { effectiveTeam, useGroup } from "../group";
import { Input } from "../components/motion/input";
import Textarea from "../ui/Textarea";

/** token 数缩写：34.2k / 1M（1M 窗口下再显示 1048.6k 不好读）。 */
const fmtTok = (n: number) =>
  n >= 1_000_000 ? `${+(n / 1_000_000).toFixed(1)}M` : n >= 1000 ? `${+(n / 1000).toFixed(1)}k` : String(n);

/** 待发附件（本地文件 → 发送时逐个上传） */
type LocalFile = { uid: string; name: string; originFileObj?: File };

/** EGM 悬浮菜单项（本地菜单，替代 antd Dropdown 的 MenuProps） */
type EgmItem = {
  key: string;
  icon?: React.ReactNode;
  label?: React.ReactNode;
  disabled?: boolean;
  onClick?: () => void;
  divider?: boolean;
  dot?: boolean;
};

interface Msg {
  id: number;
  role: string;
  /** 所属讨论阶段（定稿后合并拉取两段历史时用于分组标注） */
  mode?: "requirement" | "plan" | null;
  content: string;
  /** 该轮用户选的团队/专家（仅 user 消息有；刷新后输入框按它恢复） */
  team_id?: string | null;
  agent_id?: string | null;
  /** 该轮 AI 的思考/工具过程（后端随消息回放，刷新后思考链不丢） */
  events?: any[];
  /** 该轮用户上传的附件（后端回放；乐观气泡先用本地文件名） */
  attachments?: { id: number; filename: string; mime?: string }[];
  /** user 消息的真实作者；历史消息没有作者（null），气泡回退当前登录人 */
  author_id?: number | null;
  author_name?: string | null;
  author_avatar?: string | null;
}

const MAX_ATTACHMENTS = 10;
const MAX_ATTACHMENT_MB = 10;

/** 回复里带可点提问块（最后一条可点的 ask 消息判定用）。 */
const ASK_BLOCK_RE = /<!--\s*vega:ask:begin\s*-->/i;

/** 问答选择框（Claude ask 的前端呈现）：一个问题 + 若干可点选项，悬在输入框上方。 */
interface Ask {
  title: string;
  options: { label: string; desc?: string; run: () => void }[];
}

const STATUS: Record<string, [BadgeTone, MsgKey]> = {
  pool: ["neutral", "requirements.status.pool"],
  claimed: ["info", "requirements.status.claimed"],
  confirmed: ["success", "requirements.status.confirmed"],
  archived: ["neutral", "requirements.status.archived"],
  online: ["violet", "requirements.status.online"],
};

/** 已定稿/开发阶段：不再能对话，只读回看历史 */
const FINAL_STATUSES = ["confirmed", "archived", "online"];

interface BugRound {
  id: number;
  code: string;
  title: string;
  plan_title: string;
  status: string;
  bug_round: number;
  created_at: string | null;
  task_id: number | null;
  task_code: string | null;
}


/** 需求卡里的执行记录状态：与 QaExecution 的 run 标签保持一致 */
const QA_RUN_ST: Record<string, [BadgeTone, MsgKey]> = {
  queued: ["neutral", "qa.status.queued"],
  preparing: ["info", "qa.runStatus.preparing"],
  running: ["info", "qa.status.running"],
  parsing: ["info", "qa.runStatus.parsing"],
  succeeded: ["success", "qa.runStatus.succeeded"],
  failed: ["danger", "qa.status.failed"],
  cancelled: ["neutral", "qa.status.cancelled"],
  timed_out: ["danger", "qa.runStatus.timed_out"],
};

/** 执行时间压到「月/日 时:分」，0.3 米宽的侧栏里放得下 */
const fmtQaTime = (iso: string | null) =>
  iso
    ? new Date(iso).toLocaleString(undefined, {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "";
/** 空对话时的起手示例（按当前讨论模式给，比一个光标干等着好）。 */
/** claude 的权限模式，逐轮下发；default 不传 flag（对话态）。
 *  plan 由服务端用追加系统提示实现（只读调研后出方案），不透传 CLI 的 plan flag。 */
const PERM_MODES = ["default", "plan", "acceptEdits", "bypassPermissions"] as const;

/** 思考级别：follow = 跟随人员/研发组配置（不覆盖本轮） */
const EFFORTS = ["follow", "low", "medium", "high", "xhigh", "max"] as const;

const examplesFor = (mode: "requirement" | "plan") =>
  mode === "requirement"
    ? [i18n.t("reqChat.exampleReq1"), i18n.t("reqChat.exampleReq2"), i18n.t("reqChat.exampleReq3")]
    : [i18n.t("reqChat.examplePlan1"), i18n.t("reqChat.examplePlan2"), i18n.t("reqChat.examplePlan3")];

/** 服务端每 15s 发一跳 keepalive。vite/nginx 等反代在上游断开时不会掐断
 *  下游连接，read() 会永远挂着 —— 超过这个时限没收到任何字节就判死重连。 */
const STALE_MS = 40_000;

/** 右侧文档栏宽度（像素），拖动分隔条调整；主区（AI 对话）至少保留 MAIN_MIN。 */
// EGM 评审状态：incomplete 是「自报未完成」，不能画成绿色通过
const REVIEW_ST: Record<string, { tone: BadgeTone; text: MsgKey }> = {
  running: { tone: "info", text: "reqChat.reviewRunning" },
  done: { tone: "success", text: "reqChat.reviewDone" },
  incomplete: { tone: "warning", text: "reqChat.reviewIncomplete" },
  failed: { tone: "danger", text: "reqChat.reviewFailed" },
  cancelled: { tone: "neutral", text: "reqChat.reviewCancelled" },
};

/** 失败 / 取消 / 未完成的评审可重试（同方案版本 + 同 mode 重新发起）。 */
const REVIEW_RETRYABLE = new Set(["failed", "cancelled", "incomplete"]);

const fmtDuration = (sec?: number | null): string => {
  const s = Math.max(0, Math.floor(sec ?? 0));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
};

/** 后端 progress.phase → 展示文案；终态直接复用评审状态文案。 */
const reviewPhaseKey = (r: any): MsgKey => {
  if (r?.status !== "running") return REVIEW_ST[r?.status]?.text ?? "reqChat.reviewRunning";
  switch (r?.progress?.phase) {
    case "queued":
      return "reqChat.reviewPhaseQueued";
    case "preparing":
      return "reqChat.reviewPhasePreparing";
    case "stalled":
      return "reqChat.reviewPhaseStalled";
    default:
      return "reqChat.reviewPhaseRunning";
  }
};

const reviewEventLabel = (e: any): string =>
  e?.tool || e?.subtype || (e?.kind === "thinking" ? "thinking" : e?.kind || "event");

const reviewElapsedSec = (r: any): number | null => {
  if (typeof r?.progress?.elapsed_seconds === "number") return r.progress.elapsed_seconds;
  if (r?.status === "running" && r?.created_at) {
    const t = new Date(r.created_at).getTime();
    if (!Number.isNaN(t)) return Math.max(0, (Date.now() - t) / 1000);
  }
  return null;
};

/** 评审模式：旧数据缺省 light（单评委轻量评审），避免误显示为完整 EGM 评审。 */
const reviewModeOf = (r: any): "light" | "egm" => (r?.mode === "egm" ? "egm" : "light");
const reviewModeKey = (r: any): MsgKey =>
  reviewModeOf(r) === "egm" ? "reqChat.reviewModeEgm" : "reqChat.reviewModeLight";

/** 取某方案版本（或全部）最新一条评审：按 id 最大，兼容接口/SSE 任意插入顺序。 */
function latestReviewFor(list: any[], versionId?: number | null): any | null {
  let latest: any = null;
  for (const r of list) {
    if (versionId != null && r?.plan_version_id !== versionId) continue;
    if (!latest || (r?.id ?? 0) > (latest?.id ?? 0)) latest = r;
  }
  return latest;
}

/** 从 findings 抽全部阻塞项标题（与 reviewHasBlockers 同口径，只认 Blocker）。 */
function reviewBlockerTitles(review: any): string[] {
  const findings = Array.isArray(review?.findings) ? review.findings : [];
  return findings
    .filter((f: any) => String(f?.severity || "").toLowerCase() === "blocker")
    .map((f: any) => String(f?.title || f?.description || "").trim())
    .filter(Boolean);
}

/** 删除某个评审 id 的本地 UI 状态（折叠/展开/事件缓存），避免残留到后续列表。 */
function omitKey<T>(m: Record<number, T>, key: number): Record<number, T> {
  if (!(key in m)) return m;
  const next = { ...m };
  delete next[key];
  return next;
}

/** 评审批注：把 finding 的 Affected Scope 对到方案章节上。 */
interface Finding {
  title?: string;
  severity?: string;
  scope?: string;
  description?: string;
  recommendation?: string;
}

const SEV_ST: Record<string, { tone: BadgeTone; rank: number; icon: string }> = {
  Blocker: { tone: "danger", rank: 0, icon: "🔴" },
  Major: { tone: "warning", rank: 1, icon: "🟡" },
  Nit: { tone: "neutral", rank: 2, icon: "🟢" },
};

const sevOf = (f: Finding) => SEV_ST[f.severity || ""] || SEV_ST.Nit;
const normText = (s: string) => s.replace(/[`*#\s]/g, "").toLowerCase();

/** react-markdown 的 children 里抠纯文本（标题匹配用）。 */
function textOf(node: any): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  return node?.props?.children ? textOf(node.props.children) : "";
}

/** 方案里的标题和起始行（1-based）。 */
function planHeadings(content: string): { line: number; text: string }[] {
  return content.split("\n").flatMap((l, i) => {
    const m = l.match(/^#{1,6}\s+(.+?)\s*$/);
    return m ? [{ line: i + 1, text: m[1] }] : [];
  });
}

/** 方案的二级标题（仓章节）：生成锚点 chips 用。 */
/** 方案的仓覆盖情况：后端实际返回数组，旧形状是按 system_id 索引的对象，两种都兼容。 */
type PlanCoverage =
  | Array<{ system_id: number; covered: boolean; needs_iteration?: boolean }>
  | Record<number, boolean>;
function coverageOf(pc: PlanCoverage | null | undefined, id: number): boolean | undefined {
  if (!pc) return undefined;
  if (Array.isArray(pc)) return pc.find((c) => c.system_id === id)?.covered;
  return (pc as Record<number, boolean>)[id];
}
/** 定稿是否为该仓建开发任务；旧后端没有该字段时返回 undefined（按旧行为计入）。 */
function needsIterationOf(pc: PlanCoverage | null | undefined, id: number): boolean | undefined {
  if (!Array.isArray(pc)) return undefined;
  return pc.find((c) => c.system_id === id)?.needs_iteration;
}
function planH2(content: string): string[] {
  return content.split("\n").flatMap((l) => {
    const m = l.match(/^##\s+(.+?)\s*$/);
    return m ? [m[1]] : [];
  });
}
/** finding.scope → 章节标题：先按行号落到所在章节，再按标题文本互相包含匹配。 */
function resolveScope(content: string, scope?: string): string | null {
  const s = (scope || "").trim();
  if (!s) return null;
  const heads = planHeadings(content);
  const nums = s.match(/(\d+)\s*[-–—~至]\s*(\d+)/) || s.match(/(?:lines?|行)\s*(\d+)/i);
  if (nums) {
    const start = Number(nums[1]);
    let hit: string | null = null;
    for (const h of heads) {
      if (h.line <= start) hit = h.text;
      else break;
    }
    if (hit) return hit;
  }
  const ns = normText(s);
  let best: string | null = null;
  for (const h of heads) {
    const nh = normText(h.text);
    if (nh && (ns.includes(nh) || nh.includes(ns)) && (!best || h.text.length > best.length)) best = h.text;
  }
  return best;
}

/** 报告条目 → 章节分组 + 对不上章节的文档级条目。 */
function groupFindings(content: string, findings: Finding[]) {
  const byHeading = new Map<string, Finding[]>();
  const docLevel: Finding[] = [];
  for (const f of findings) {
    const h = resolveScope(content, f.scope);
    if (!h) docLevel.push(f);
    else byHeading.set(normText(h), [...(byHeading.get(normText(h)) || []), f]);
  }
  return { byHeading, docLevel };
}

function FindingCard({ f }: { f: Finding }) {
  const sev = sevOf(f);
  return (
    <div style={{ maxWidth: 420 }}>
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge tone={sev.tone}>{sev.icon} {f.severity || "Nit"}</Badge>
        {f.title && <strong>{f.title}</strong>}
      </div>
      {f.description && <div style={{ marginTop: 6, fontSize: 12 }}>{f.description}</div>}
      {f.recommendation && (
        <div style={{ marginTop: 6, fontSize: 12, color: "var(--muted)" }}>
          {i18n.t("reqChat.advice")}
          {f.recommendation}
        </div>
      )}
      {f.scope && (
        <div style={{ marginTop: 6, fontSize: 11, opacity: 0.6 }}>
          {i18n.t("reqChat.scope")}
          {f.scope}
        </div>
      )}
    </div>
  );
}

/** 章节标题右边的批注角标：点开看该章节的全部问题。 */
function AnnoBadge({
  hits,
  open,
  onOpenChange,
}: {
  hits: Finding[];
  open: boolean;
  onOpenChange: (v: boolean) => void;
}) {
  const worst = hits.reduce((a, b) => (sevOf(a).rank <= sevOf(b).rank ? a : b));
  const sev = sevOf(worst);
  return (
    <Popover trigger="click" open={open} onOpenChange={onOpenChange} side="bottom" align="start">
      <PopoverTrigger>
        <button type="button" className="ml-2 inline-flex align-middle" aria-label={i18n.t("reqChat.annoTitle", { n: hits.length })}>
          <Badge tone={sev.tone}>
            {sev.icon}
            {hits.length > 1 ? ` ${hits.length}` : ""}
          </Badge>
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-[440px] max-w-[88vw]">
        <div className="mb-2 text-xs font-semibold">{i18n.t("reqChat.annoTitle", { n: hits.length })}</div>
        {hits.map((f, i) => (
          <div key={i} style={{ marginBottom: i === hits.length - 1 ? 0 : 12 }}>
            <FindingCard f={f} />
          </div>
        ))}
      </PopoverContent>
    </Popover>
  );
}

/** 带批注的标题渲染器（react-markdown components）。 */
function headingWithAnno(
  Tag: any,
  byHeading: Map<string, Finding[]>,
  openKey: string | null,
  onOpenChange: (k: string | null) => void,
) {
  return function AnnotatedHeading({ children }: any) {
    const key = normText(textOf(children));
    const hits = byHeading.get(key);
    return (
      <Tag>
        {children}
        {hits?.length ? (
          <AnnoBadge
            hits={hits}
            open={openKey === key}
            onOpenChange={(v) => onOpenChange(v ? key : null)}
          />
        ) : null}
      </Tag>
    );
  };
}

const DOCK_MIN = 300;
const DOCK_DEFAULT = 400;
// 左栏保底 460：右栏再宽也不会把对话压到读不了；低于 1100 窗口时整页改上下堆叠
const MAIN_MIN = 460;
const SPLIT_W = 14;

/** SSE：fetch 流式读 /plan/stream（EventSource 带不了 Authorization 头）。 */
export async function openStream(
  reqId: number,
  signal: AbortSignal,
  on: (evt: any) => void,
  mode?: "requirement" | "plan",
): Promise<void> {
  const q = mode ? `?mode=${mode}` : "";
  const r = await fetch(`/api/requirements/${reqId}/plan/stream${q}`, {
    headers: { Authorization: `Bearer ${token.get()}` },
    signal,
  });
  if (!r.ok || !r.body) throw new Error(`stream ${r.status}`);
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  try {
    while (!signal.aborted) {
      const readP = reader.read();
      readP.catch(() => {}); // 输给看门狗后被 cancel 的 read，别变成 unhandled rejection
      let timer: number | undefined;
      let res: ReadableStreamReadResult<Uint8Array>;
      try {
        res = await Promise.race([
          readP,
          new Promise<never>((_, rej) => {
            timer = window.setTimeout(() => rej(new Error("stale")), STALE_MS);
          }),
        ]);
      } finally {
        clearTimeout(timer);
      }
      const { done, value } = res;
      if (done) return;
      buf += dec.decode(value, { stream: true });
      let i: number;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const block = buf.slice(0, i);
        buf = buf.slice(i + 2);
        for (const line of block.split("\n")) {
          if (line.startsWith("data: ")) {
            try {
              on(JSON.parse(line.slice(6)));
            } catch {
              /* 跳过坏帧 */
            }
          }
        }
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}

/** 预览目标：需求文档版本 或 方案版本 */
type Preview = { type: "doc" | "plan"; data: any } | null;

// ---------- 思考链节点（需求对话 / 任务详情共用，对齐官方 ThoughtChain demo 的分类型展示） ----------

/** 工具 → 类型图标 + 人话标签 + 关键入参字段（动作行展示用） */
const TOOL_META: Record<string, { icon: React.ReactNode; label: MsgKey; arg?: string }> = {
  Bash: { icon: <Code2 size={14} />, label: "reqChat.tool.bash", arg: "command" },
  Write: { icon: <PenLine size={14} />, label: "reqChat.tool.write", arg: "file_path" },
  Edit: { icon: <Pencil size={14} />, label: "reqChat.tool.edit", arg: "file_path" },
  Read: { icon: <FileText size={14} />, label: "reqChat.tool.read", arg: "file_path" },
  Grep: { icon: <Search size={14} />, label: "reqChat.tool.grep", arg: "pattern" },
  Glob: { icon: <FileSearch size={14} />, label: "reqChat.tool.glob", arg: "pattern" },
  Task: { icon: <Bot size={14} />, label: "reqChat.tool.task", arg: "description" },
  WebFetch: { icon: <Globe size={14} />, label: "reqChat.tool.webFetch", arg: "url" },
  WebSearch: { icon: <Globe size={14} />, label: "reqChat.tool.webSearch", arg: "query" },
  AskUserQuestion: { icon: <CircleHelp size={14} />, label: "reqChat.tool.ask", arg: "question" },
  ExitPlanMode: { icon: <Check size={14} />, label: "reqChat.tool.exitPlan", arg: "plan" },
};

export function toolMeta(name?: string) {
  const m = TOOL_META[name || ""];
  return m
    ? { icon: m.icon, label: i18n.t(m.label), arg: m.arg }
    : { icon: <Wrench size={14} />, label: name || i18n.t("reqChat.tool.fallback"), arg: undefined };
}

/** 从工具入参 JSON 里挑人话字段（命令/文件路径/描述…），截断 JSON 退回首行 */
export function toolArg(name: string | undefined, input: string): string {
  try {
    const obj = JSON.parse(input || "{}");
    // AskUserQuestion 的 questions 是「JSON 字符串套数组」，取首个问题的正文
    if (name === "AskUserQuestion") {
      const q = typeof obj.questions === "string" ? JSON.parse(obj.questions) : obj.questions;
      const first = Array.isArray(q) ? q[0]?.question : "";
      if (typeof first === "string" && first) return first;
    }
    const arg = TOOL_META[name || ""]?.arg;
    if (arg) {
      const v = obj[arg];
      if (typeof v === "string" && v) return v;
    }
  } catch {
    /* 截断过的坏 JSON */
  }
  return (input || "").split("\n")[0];
}

/** AskUserQuestion 的入参 → 可点选项（CLI 用 label/description，文本提问块用 label/desc）。 */
function toolAsk(input: string): AskQuestion | null {
  try {
    const obj = JSON.parse(input || "{}");
    const q = typeof obj.questions === "string" ? JSON.parse(obj.questions) : obj.questions;
    const first = Array.isArray(q) ? q[0] : null;
    const options = (Array.isArray(first?.options) ? first.options : [])
      .filter((o: any) => o && typeof o.label === "string")
      .map((o: any) => ({
        label: o.label,
        desc: typeof o.description === "string" ? o.description : undefined,
      }));
    if (typeof first?.question === "string" && options.length) {
      return { question: first.question, options };
    }
  } catch {
    /* 流式半截 JSON */
  }
  return null;
}

/** 某个泳道里还挂着没结果的 AskUserQuestion（被拒的也算有了结局）。 */
function pendingAsk(evts: any[], tid: string): AskQuestion | null {
  const done = new Set(evts.filter((e) => e.kind === "tool_result").map((e) => e.tool_use_id));
  const denied = new Set(
    evts.filter((e) => e.subtype === "permission_denied").map((e) => e.tool_use_id || ""),
  );
  const lane = evts.filter((e) => (e.parent || "") === tid);
  for (let i = lane.length - 1; i >= 0; i--) {
    const e = lane[i];
    if (e.kind !== "tool_use" || e.name !== "AskUserQuestion") continue;
    if (done.has(e.id) || denied.has(e.id)) continue;
    return toolAsk(e.input || "");
  }
  return null;
}

/** 官方 demo 同款动作行：灰底圆角 + 类型图标 + 等宽参数 */
export function actionRow(icon: React.ReactNode, text: string, tone?: "ok" | "err", label?: string) {
  return (
    <div className={`tc-action${tone ? ` ${tone}` : ""}`}>
      <span className="tc-action-ico">{icon}</span>
      {label && <span className="tc-action-label">{label}</span>}
      <code>{text}</code>
    </div>
  );
}

/** 思考正文块：左侧细竖线（官方 demo「深度思考」样式） */
export function thinkBlock(text: string) {
  return <div className="tc-think-block">{text}</div>;
}

/** 思考链展开态：活跃末节点自动展开，用户点过的节点以手动选择为准。
 *  state（manual）必须挂在组件顶部无条件调用；expandedKeys 渲染期纯计算，
 *  避免在渲染路径里 setState（ThoughtChain 受控模式会告警）。 */
export function chainExpandedKeys(manual: Record<string, boolean>, lastKey?: string): string[] {
  const keys = Object.entries(manual)
    .filter(([, v]) => v)
    .map(([k]) => k);
  if (lastKey && manual[lastKey] === undefined) keys.push(lastKey);
  return keys;
}

export function chainExpandSetter(
  setManual: React.Dispatch<React.SetStateAction<Record<string, boolean>>>,
  prevKeys: string[],
) {
  return (keys: string[]) =>
    // ThoughtChain 在自家 state updater 里回调 onExpand，同步写父组件 state 会触发
    // 「渲染过程中更新其他组件」告警；丢到微任务里等本次渲染结束再写
    queueMicrotask(() =>
      setManual((m) => {
        const next = { ...m };
        keys.filter((k) => !prevKeys.includes(k)).forEach((k) => (next[k] = true));
        prevKeys.filter((k) => !keys.includes(k)).forEach((k) => (next[k] = false));
        return next;
      }),
    );
}

export type SubItem = {
  key: string;
  desc: string;
  subagent_type: string;
  tool_uses: number;
  total_tokens: number;
};

/** 单条 task_progress 事件 → 子代理节点 */
export function subItem(e: any): SubItem {
  return {
    key: e.tool_use_id || String(Date.now()),
    desc: e.description || "",
    subagent_type: e.subagent_type || "",
    tool_uses: e.usage?.tool_uses || 0,
    total_tokens: e.usage?.total_tokens || 0,
  };
}

/** 事件流里的 task_progress → 子代理节点（同一 tool_use 后到覆盖先到） */
export function deriveSubs(evts: any[]): SubItem[] {
  const map = new Map<string, SubItem>();
  for (const e of evts) {
    if (e.subtype !== "task_progress") continue;
    const item = {
      key: e.tool_use_id || String(map.size),
      desc: e.description || "",
      subagent_type: e.subagent_type || "",
      tool_uses: e.usage?.tool_uses || 0,
      total_tokens: e.usage?.total_tokens || 0,
    };
    map.set(item.key, item);
  }
  return [...map.values()];
}

type ChainNode = ChainItem & {
  kind: "think" | "tool" | "sub" | "raw" | "text";
  toolName?: string;
  arg?: string;
  text?: string;
  /** 子代理节点的派发 id（= Agent 工具的 tool_use id），用来挂嵌套链和进度 */
  tid?: string;
  /** 工具调用的 tool_use id：并行调用时结果靠它对回原节点 */
  toolId?: string;
};

/** Agent / Task 工具调用：标题取子代理类型，描述取本次派发说明 */
function agentMeta(name: string, input: string) {
  if (name !== "Agent" && name !== "Task") return null;
  let obj: any = {};
  try {
    obj = JSON.parse(input || "{}");
  } catch {
    /* 流式半截 JSON */
  }
  return { type: obj.subagent_type || "", desc: obj.description || "" };
}

export type AgentState = "work" | "wait" | "block" | "done" | "error";

export type AgentRow = {
  key: string;
  /** Agent 派发 id（主会话为空串），用来取它的嵌套会话 */
  tid: string;
  name: string;
  state: AgentState;
  /** 当前动作 / 卡在哪 */
  action: string;
  /** 有没有可展开的会话记录（旧数据或流被截断时没有） */
  canOpen: boolean;
};

const AGENT_ST: Record<AgentState, { text: MsgKey; short: MsgKey }> = {
  work: { text: "reqChat.agentState.work", short: "reqChat.agentState.workShort" },
  wait: { text: "reqChat.agentState.wait", short: "reqChat.agentState.waitShort" },
  block: { text: "reqChat.agentState.block", short: "reqChat.agentState.blockShort" },
  done: { text: "reqChat.agentState.done", short: "reqChat.agentState.doneShort" },
  error: { text: "reqChat.agentState.error", short: "reqChat.agentState.errorShort" },
};

const AGENT_ICON: Record<AgentState, React.ReactNode> = {
  work: <LoaderCircle size={14} className="animate-spin" />,
  wait: <Clock size={14} />,
  block: <CircleStop size={14} />,
  done: <CircleCheck size={14} />,
  error: <CircleX size={14} />,
};

/** 子代理类型展示名：去掉插件命名空间（egm:egm-zoom-out → egm-zoom-out） */
function shortAgentName(name: string) {
  return name.includes(":") ? name.split(":").pop() || name : name;
}

/** 把实时事件流归纳成主/子代理状态行：谁在工作、谁在等人、谁被权限拦住。
 *  Agent 工具的 tool_use 是子代理的锚点，任务生命周期与 task_progress 都归到它名下；
 *  permission_denied 只带被拒工具的 id，靠 tool_use 的 parent 反查归属。 */
export function agentBoard(evts: any[], live: boolean): AgentRow[] {
  const mainLane = evts.filter((e) => !e.parent);
  const rows = new Map<string, AgentRow>();
  const order: string[] = [];
  const ensure = (tid: string, name: string, desc = "") => {
    let r = rows.get(tid);
    if (!r) {
      r = { key: tid, tid, name: name || i18n.t("reqChat.subAgent"), state: "work", action: desc, canOpen: false };
      rows.set(tid, r);
      order.push(tid);
    }
    return r;
  };

  // 派发点：Agent/Task 工具调用；task_started 兜底（流被截断时工具事件可能没到）
  for (const e of mainLane) {
    if (e.kind !== "tool_use") continue;
    const ag = agentMeta(e.name, e.input || "");
    if (ag) ensure(e.id, ag.type, ag.desc);
  }
  const taskToTid = new Map<string, string>();
  for (const e of evts) {
    if (e.subtype !== "task_started" || !e.task_id) continue;
    if (e.tool_use_id) taskToTid.set(e.task_id, e.tool_use_id);
    const r = ensure(e.tool_use_id || e.task_id, e.subagent_type || "", e.description || "");
    if (e.subagent_type) r.name = e.subagent_type;
  }
  for (const s of deriveSubs(evts)) {
    const r = rows.get(s.key) || ensure(s.key, s.subagent_type, s.desc);
    if (s.subagent_type) r.name = s.subagent_type;
    if (s.desc) r.action = s.desc;
  }
  rows.forEach((r) => {
    r.name = shortAgentName(r.name);
    r.canOpen = evts.some((e) => (e.parent || "") === r.tid);
  });

  // 终态：Agent 工具结果 / 任务生命周期（task_updated 无 tool_use_id，用 task_id 映射回派发 id）
  for (const e of mainLane) {
    if (e.kind === "tool_result" && e.tool_use_id) {
      const r = rows.get(e.tool_use_id);
      if (r) r.state = e.is_error ? "error" : "done";
    }
  }
  for (const e of evts) {
    if (e.subtype !== "task_updated" && e.subtype !== "task_notification") continue;
    const r = rows.get(e.tool_use_id || taskToTid.get(e.task_id) || "");
    if (!r) continue;
    const st = e.subtype === "task_updated" ? e.patch?.status : e.status;
    if (st === "completed") r.state = "done";
    else if (st === "failed" || st === "error" || st === "killed") {
      r.state = "error";
      // 失败通知带原因（API 断网、提前终止…），比停留在最后一个动作有用
      if (typeof e.summary === "string" && e.summary) r.action = e.summary;
    }
  }

  // 权限拦截：raw 事件只带被拒工具的 id，用 tool_use 事件反查它属于主会话还是哪个子代理
  const owner = new Map<string, string>();
  for (const e of evts) if (e.kind === "tool_use") owner.set(e.id, e.parent || "");
  const denied = new Map<string, string>();
  const deniedIds = new Set<string>();
  // 被拒后这条泳道只要再有事件，就说明模型继续跑了（被拒的工具常常不回 tool_result）
  const deniedAt = new Map<string, number>();
  const laneLast = new Map<string, number>();
  evts.forEach((e, i) => {
    laneLast.set(e.parent || "", i);
    if (e.subtype !== "permission_denied") return;
    deniedIds.add(e.tool_use_id || "");
    const own = owner.get(e.tool_use_id) || "";
    denied.set(own, e.tool_name || i18n.t("reqChat.tool.fallback"));
    deniedAt.set(own, i);
  });
  const stillBlocked = (own: string) =>
    deniedAt.has(own) && (laneLast.get(own) ?? -1) <= deniedAt.get(own)!;

  // 各泳道里还没回结果的工具：「向你确认 / 提交方案」意味着这一层在等人
  const pending = (lane: any[]) => {
    const done = new Set(lane.filter((e) => e.kind === "tool_result").map((e) => e.tool_use_id));
    // 被拒也是终态：CLI 不一定会为它回 tool_result
    return lane.filter(
      (e) => e.kind === "tool_use" && !done.has(e.id) && !deniedIds.has(e.id),
    );
  };
  rows.forEach((r) => {
    if (r.state === "done" || r.state === "error") return;
    if (!live) {
      // 本轮已结束：没等到终态的（流被截断/旧记录）不再冒充还在跑
      r.state = "done";
      r.action = i18n.t("reqChat.actionEnded");
      return;
    }
    const lane = evts.filter((e) => (e.parent || "") === r.tid);
    const lanePend = pending(lane);
    const ask = lanePend.find((e) => e.name === "AskUserQuestion" || e.name === "ExitPlanMode");
    if (deniedIds.has(r.tid) || stillBlocked(r.tid)) {
      r.state = "block";
      r.action = i18n.t("reqChat.notAuthorized", {
        tool: denied.get(r.tid) || i18n.t("reqChat.tool.fallback"),
      });
    } else if (ask) {
      r.state = "wait";
      r.action = toolArg(ask.name, ask.input || "") || i18n.t("reqChat.waitingConfirm");
    } else {
      r.state = "work";
    }
  });

  // 主会话：等人 > 被权限拦 > 等子代理 / 执行当前工具 > 思考；本轮结束即完成
  const mainPend = pending(mainLane).filter((e) => !agentMeta(e.name, e.input || ""));
  const mainAsk = mainPend.find((e) => e.name === "AskUserQuestion" || e.name === "ExitPlanMode");
  // 主会话等的是一切没落终态的子代理：阻塞/等确认的也算它还在跑
  const running = order.filter((k) => !["done", "error"].includes(rows.get(k)!.state));
  const main: AgentRow = {
    key: "__main__",
    tid: "",
    name: i18n.t("reqChat.mainAgent"),
    state: live ? "work" : "done",
    action: live ? i18n.t("reqChat.thinking") : i18n.t("reqChat.turnEnded"),
    canOpen: true,
  };
  // 主会话被拒且之后没有任何新事件，才算它还卡在授权上
  const mainDenied = live && stillBlocked("");
  if (mainAsk) {
    main.state = "wait";
    main.action = i18n.t("reqChat.waitingConfirmArg", {
      arg: toolArg(mainAsk.name, mainAsk.input || ""),
    });
  } else if (mainDenied) {
    main.state = "block";
    main.action = i18n.t("reqChat.notAuthorized", {
      tool: denied.get("") || i18n.t("reqChat.tool.fallback"),
    });
  } else if (live && running.length) {
    main.action = i18n.t("reqChat.waitingSubs", { n: running.length });
  } else if (live && mainPend.length) {
    const p = mainPend[mainPend.length - 1];
    main.action = `${toolMeta(p.name).label} · ${toolArg(p.name, p.input || "")}`;
  }
  return [main, ...order.map((k) => rows.get(k)!)];
}

/** 子代理会话：嵌在派生它的 Agent 节点里（Claude 式），展开才看它的思考与工具调用，
 *  子代理的正文/工具行不再混进主会话的链。 */
function SubChain({
  evts,
  parentId,
  prefix,
  live,
  follow,
}: {
  evts: any[];
  parentId: string;
  prefix: string;
  live?: boolean;
  /** 状态板里看单个代理时自动展开最新一步；嵌在主链里的子会话保持全折叠 */
  follow?: boolean;
}) {
  const [manual, setManual] = useState<Record<string, boolean>>({});
  const items = buildChain(evts, { prefix, rootParent: parentId, showText: true, live });
  if (!items.length) return null;
  const lastKey = items[items.length - 1]?.key;
  const expandedKeys = chainExpandedKeys(manual, follow && live ? lastKey : undefined);
  return (
    <div className="rc-subchain">
      <Chain items={items} expandedKeys={expandedKeys} onExpand={chainExpandSetter(setManual, expandedKeys)} />
    </div>
  );
}

/** 状态板里选中的代理记录：内容长了跟着最新事件滚，别让人手动追 */
function BoardChain({ evts, parentId, live }: { evts: any[]; parentId: string; live: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (el && live) el.scrollTop = el.scrollHeight;
  }, [evts.length, live]);
  return (
    <div className="rc-ag-view" ref={ref}>
      <SubChain
        evts={evts}
        parentId={parentId}
        prefix={`board-${parentId || "main"}`}
        live={live}
        follow
      />
    </div>
  );
}

/** 一轮内的主/子代理总览：状态一行一个，点开就地看该代理的实时记录。 */
export function AgentBoard({
  rows,
  evts,
  live,
  onAnswer,
}: {
  rows: AgentRow[];
  evts: any[];
  live: boolean;
  /** 点选项 = 把答案作为下一轮发言（与文本提问块同一路径） */
  onAnswer?: (text: string) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(true);
  const [sel, setSel] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  // 选中后列表变矮，保证被点的那一行仍在可视区
  useEffect(() => {
    const list = listRef.current;
    const el = sel ? list?.querySelector<HTMLElement>(`[data-ag="${sel}"]`) : null;
    if (!list || !el) return;
    if (el.offsetTop < list.scrollTop) list.scrollTop = el.offsetTop;
    else if (el.offsetTop + el.offsetHeight > list.scrollTop + list.clientHeight)
      list.scrollTop = el.offsetTop + el.offsetHeight - list.clientHeight;
  }, [sel]);
  const subs = rows.filter((r) => r.tid);
  const cur = rows.find((r) => r.key === sel);
  const cnt = (s: AgentState) => subs.filter((r) => r.state === s).length;
  const summary = [
    subs.length ? t("reqChat.subsCount", { n: subs.length }) : t("reqChat.mainSession"),
    ...(["work", "wait", "block", "error", "done"] as AgentState[])
      .map((s) => (cnt(s) ? `${cnt(s)} ${t(AGENT_ST[s].short)}` : ""))
      .filter(Boolean),
  ].join(" · ");
  return (
    <div className="rc-agents">
      <button type="button" className="rc-agents-head" onClick={() => setOpen((v) => !v)}>
        <b>{t("reqChat.boardTitle")}</b>
        <span className="rc-agents-sum">{summary}</span>
        <span className="rc-agents-fold">{open ? t("reqChat.fold") : t("reqChat.unfold")}</span>
      </button>
      {open && (
        <div className={`rc-agents-list${cur ? " compact" : ""}`} ref={listRef}>
          {rows.map((r) => {
            const on = sel === r.key;
            // 等人拍板的代理直接把选项铺出来，别让人再去找哪里能点
            const ask = r.state === "wait" ? pendingAsk(evts, r.tid) : null;
            return (
              <div key={r.key} data-ag={r.key}>
                <button
                  type="button"
                  className={`rc-ag${on ? " on" : ""}`}
                  title={`${r.name} · ${t(AGENT_ST[r.state].text)}${r.action ? ` · ${r.action}` : ""}`}
                  aria-pressed={on}
                  onClick={() => r.canOpen && setSel(on ? null : r.key)}
                >
                  <span className={`rc-ag-state ${r.state}`}>{AGENT_ICON[r.state]}</span>
                  <span className="rc-ag-name">{r.name}</span>
                  <span className={`rc-ag-tag ${r.state}`}>{t(AGENT_ST[r.state].text)}</span>
                  <span className="rc-ag-act">{r.action || "—"}</span>
                  {r.canOpen && (
                    <span className="rc-ag-more">{on ? t("reqChat.fold") : t("reqChat.view")}</span>
                  )}
                </button>
                {ask && (
                  <div className="rc-ag-ask">
                    {ask.options.map((o, j) => (
                      <button
                        key={j}
                        type="button"
                        className="rc-ask-opt"
                        disabled={!onAnswer}
                        title={onAnswer ? undefined : t("reqChat.answerAfterTurn")}
                        onClick={() => onAnswer?.(o.label)}
                      >
                        <span className="rc-ask-num">{j + 1}</span>
                        <span className="rc-ask-label">{o.label}</span>
                        {o.desc && <span className="rc-ask-desc">{o.desc}</span>}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
      {open && cur?.canOpen && (
        <div className="rc-ag-view-wrap">
          <div className="rc-ag-view-head">
            <span>
              {cur.name} · {t(AGENT_ST[cur.state].text)} · {t("reqChat.liveRecord")}
            </span>
            <button type="button" onClick={() => setSel(null)}>
              {t("reqChat.fold")}
            </button>
          </div>
          <BoardChain evts={evts} parentId={cur.tid} live={live} />
        </div>
      )}
    </div>
  );
}

/** 一轮过程事件 → 思考链节点：每次思考可折叠连成链、工具按类型出动作行、
 *  子代理（Agent/Task）收成一个节点，它自己的事件作为嵌套链挂在下面。
 *  prefix 区分不同回合，避免多轮节点 key 撞车串展开态；rootParent 让同一函数
 *  复用于任意一层子会话（parent 为空 = 主会话）。 */
export function buildChain(
  evts: any[],
  opts: {
    prefix: string;
    live?: boolean;
    thinkTokens?: number;
    subs?: SubItem[];
    rootParent?: string;
    showText?: boolean;
  },
): ChainNode[] {
  const { prefix, live, thinkTokens, subs, showText } = opts;
  const rootParent = opts.rootParent ?? "";
  // 先按 parent 分流：本层只画直接事件，派生出的事件留给 Agent 节点嵌套
  const items: ChainNode[] = [];
  const lane = evts.filter((e) => (e.parent || "") === rootParent);
  lane.forEach((e, i) => {
    if (e.kind === "thinking") {
      items.push({
        kind: "think",
        key: `${prefix}-think-${e.id || i}`,
        icon: <Lightbulb size={14} />,
        title: i18n.t("taskDetail.thinking"),
        collapsible: true,
        content: thinkBlock(e.text || ""),
      });
    } else if (e.kind === "tool_use") {
      const ag = agentMeta(e.name, e.input || "");
      if (ag) {
        // 子代理：主链上只留一个节点，它自己的会话嵌在下面（Claude 的 Task 行）
        items.push({
          kind: "sub",
          key: `${prefix}-agent-${e.id || i}`,
          icon: <Bot size={14} />,
          title: ag.type || i18n.t("reqChat.subAgent"),
          description: ag.desc,
          status: "loading",
          tid: e.id,
          toolId: e.id,
        });
        return;
      }
      const m = toolMeta(e.name);
      const arg = toolArg(e.name, e.input || "");
      items.push({
        kind: "tool",
        key: `${prefix}-${e.id || i}`,
        title: m.label,
        status: "loading",
        collapsible: true,
        toolName: e.name,
        toolId: e.id,
        arg,
        content: actionRow(m.icon, arg || "…"),
      });
    } else if (e.kind === "tool_result") {
      // 并行工具/子代理的结果可能乱序回来：优先按 tool_use_id 精确配对，
      // 旧数据没有 id 才退回流序里最近的待定节点
      const pending = (n: ChainNode) =>
        (n.kind === "tool" || n.kind === "sub") && n.status === "loading";
      const it = e.tool_use_id
        ? items.find((n) => n.toolId === e.tool_use_id && pending(n))
        : [...items].reverse().find(pending);
      if (!it) return;
      if (it.kind === "sub") {
        // 子代理结束：嵌套链里已有它的全部过程，这里只翻状态
        it.status = e.is_error ? "error" : "success";
        return;
      }
      const m = toolMeta(it.toolName);
      const line = (e.content || "").split("\n")[0];
      it.status = e.is_error ? "error" : "success";
      it.content = (
        <>
          {actionRow(m.icon, it.arg || "…")}
          {actionRow(
            e.is_error ? <X size={14} /> : <Check size={14} />,
            line || i18n.t("events.noOutput"),
            e.is_error ? "err" : "ok",
            e.is_error ? i18n.t("taskDetail.execError") : i18n.t("taskDetail.done"),
          )}
          {e.is_error && <pre className="tc-body tc-err">{e.content}</pre>}
        </>
      );
    } else if (e.kind === "text") {
      // 只有子代理会话画正文（主会话正文走消息气泡）；连续片段并成一段
      if (!showText || !(e.text || "").trim()) return;
      const prev = items[items.length - 1];
      if (prev?.kind === "text") {
        prev.text = (prev.text || "") + e.text;
        prev.content = <div className="tc-sub-text">{prev.text}</div>;
      } else {
        items.push({
          kind: "text",
          key: `${prefix}-text-${e.id || i}`,
          // 有图标才不会退化成思维链的序号，看起来像正文
          icon: <MessageSquare size={14} />,
          text: e.text,
          content: <div className="tc-sub-text">{e.text}</div>,
        });
      }
    } else if (e.kind === "raw") {
      // task_progress 已由下面的子代理节点承接，再画一遍就重复了
      if (e.subtype === "task_progress") return;
      // 其余 system 事件（子任务/压缩/重试/拒答…）统一由 eventNodes 出节点，认不出才折叠 JSON
      const node = rawNode(e, `${prefix}-raw-${e.uuid || i}`);
      if (node) items.push(node);
    }
  });
  // 子代理节点：挂嵌套会话 + 用最新 task_progress 补标题/当前动作/用量
  const metrics = new Map(deriveSubs(evts).map((s) => [s.key, s]));
  items.forEach((n) => {
    if (n.kind !== "sub" || !n.tid) return;
    const s = metrics.get(n.tid);
    if (s) {
      if (s.subagent_type) n.title = s.subagent_type;
      if (s.desc) n.description = s.desc;
      n.footer = i18n.t("reqChat.toolUsage", {
        n: s.tool_uses,
        tokens: (s.total_tokens / 1000).toFixed(1),
      });
    }
    // 没有子事件（旧数据 / 回放只存了主会话）就不给可展开的空壳
    if (evts.some((e) => (e.parent || "") === n.tid)) {
      n.collapsible = true;
      n.content = (
        <SubChain
          evts={evts}
          parentId={n.tid}
          prefix={`${prefix}-${n.tid}`}
          live={!!live && n.status === "loading"}
        />
      );
    }
  });
  // 没有对应的 Agent 事件（旧数据 / 事件被截断）才退回末尾的进展芯片
  if (rootParent === "") {
    const shown = new Set(items.filter((n) => n.tid).map((n) => n.tid));
    (subs ?? deriveSubs(evts)).forEach((s) => {
      if (shown.has(s.key)) return;
      items.push({
        kind: "sub",
        key: `${prefix}-sub-${s.key}`,
        icon: <Bot size={14} />,
        title: s.subagent_type || i18n.t("reqChat.subAgent"),
        description: s.desc,
        footer: i18n.t("reqChat.toolUsage", {
          n: s.tool_uses,
          tokens: (s.total_tokens / 1000).toFixed(1),
        }),
        status: live ? "loading" : undefined,
      });
    });
  }
  const last = items.length - 1;
  items.forEach((n, i) => {
    const isLast = i === last;
    n.blink = false;
    if (n.kind === "think") {
      // 思考中 = 转圈（status 压过灯泡图标）+ token 计数；结束回落灯泡
      if (live && isLast) {
        n.status = "loading";
        n.description =
          thinkTokens == null
            ? i18n.t("reqChat.thinking")
            : i18n.t("reqChat.thinkingTokens", { n: thinkTokens });
        n.blink = true;
      } else {
        n.status = undefined;
        n.description = undefined;
      }
    } else if (n.status === "loading" && !live) {
      // 本轮结束仍未回结果：子代理回落图标，工具标中止
      n.status = n.kind === "sub" ? undefined : "abort";
    }
    if (live && isLast && n.status === "loading") n.blink = true;
  });
  return items;
}

/** 方案块标记：AI 按提示词把真正的方案包在 HTML 注释里（Markdown 渲染时不可见）。 */
interface AskQuestion {
  question: string;
  options: { label: string; desc?: string }[];
}
type Block = { kind: "text" | "plan" | "ask" | "doc"; body: string; open?: boolean; ask?: AskQuestion };

/** 提问块正文是 JSON（模型偶尔包一层 ```json 围栏，去掉再解析）。 */
function parseAskQuestion(body: string): AskQuestion | null {
  const raw = body.trim().replace(/^```(?:json)?\s*/i, "").replace(/```$/, "");
  try {
    const q = JSON.parse(raw);
    const options = (Array.isArray(q?.options) ? q.options : [])
      .filter((o: any) => o && typeof o.label === "string")
      .map((o: any) => ({ label: o.label, desc: typeof o.desc === "string" ? o.desc : undefined }));
    if (typeof q?.question === "string" && options.length) return { question: q.question, options };
  } catch {
    // 流式半截 JSON 解析失败是正常现象，交给调用方决定展示
  }
  return null;
}

/** 按标记切分 AI 回复：方案 / 需求文档 / 提问块渲染成卡片，其余是普通对话。
 *  流式未闭合时尾巴算未完成块（按钮禁用）；模型偶尔改用 ```plan / ```doc 围栏，没有注释标记时兼容识别。 */
export function splitPlanBlocks(text: string): Block[] {
  let src = text;
  if (!/vega:(plan|doc):begin/i.test(src)) {
    src = src
      .replace(
        /```plan[^\n]*\n([\s\S]*?)```/gi,
        (_, body) => `<!-- vega:plan:begin -->\n${body}<!-- vega:plan:end -->`,
      )
      .replace(
        /```doc[^\n]*\n([\s\S]*?)```/gi,
        (_, body) => `<!-- vega:doc:begin -->\n${body}<!-- vega:doc:end -->`,
      );
  }
  const out: Block[] = [];
  const re = /<!--\s*vega:(plan|ask|doc):begin\s*-->([\s\S]*?)(?:<!--\s*vega:\1:end\s*-->|$)/gi;
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(src))) {
    if (m.index > last) out.push({ kind: "text", body: src.slice(last, m.index) });
    const kind = m[1].toLowerCase();
    const open = !new RegExp(`<!--\\s*vega:${kind}:end\\s*-->\\s*$`, "i").test(m[0]);
    if (kind === "ask") {
      const ask = parseAskQuestion(m[2]);
      // 解析失败且已闭合：按原文展示，别把内容吞掉
      out.push(ask || open ? { kind: "ask", body: m[2], open, ask: ask ?? undefined } : { kind: "text", body: m[2] });
    } else {
      out.push({ kind: kind === "doc" ? "doc" : "plan", body: m[2], open });
    }
    last = m.index + m[0].length;
  }
  if (last < src.length) out.push({ kind: "text", body: src.slice(last) });
  return out;
}

/** SSE 重连的全量回放 → 状态：按消息 id 复用未变化的对象，未变的历史消息
 *  保持引用，memo 边界才不会因一次重连把所有 Markdown/思考链全部重渲。
 *  shortcut: 只比浅字段（内容/事件数/附件数）；后端消息创建后不再改写才成立。 */
export function mergeReplay(prev: Msg[], replay: Msg[]): Msg[] {
  const byId = new Map(prev.map((m) => [m.id, m]));
  let changed = prev.length !== replay.length;
  const out = replay.map((m, i) => {
    const p = byId.get(m.id);
    const same =
      p &&
      p.role === m.role &&
      p.content === m.content &&
      (p.events?.length ?? 0) === (m.events?.length ?? 0) &&
      (p.attachments?.length ?? 0) === (m.attachments?.length ?? 0) &&
      p.team_id === m.team_id &&
      p.agent_id === m.agent_id &&
      p.author_id === m.author_id;
    if (same) {
      // 顺序也一致时整条数组可以直接复用，让 React 的 setState 直接 bail out
      if (prev[i] !== p) changed = true;
      return p;
    }
    changed = true;
    return m;
  });
  return changed ? out : prev;
}

/** AI 回复正文：方案 / 需求文档块渲染成卡片（带「采用」按钮），提问块渲染成可选项卡片。 */
const AssistantBody = memo(function AssistantBody({
  text,
  onAdopt,
  onAdoptDoc,
  onPick,
}: {
  text: string;
  onAdopt?: (md: string) => Promise<void>;
  onAdoptDoc?: (md: string) => Promise<void>;
  onPick?: (label: string) => void;
}) {
  const { t } = useTranslation();
  const [adopting, setAdopting] = useState(false);
  return (
    <div className="md-body">
      {splitPlanBlocks(text).map((b, i) => {
        if (b.kind === "ask") {
          return (
            <div className="rc-ask" key={i}>
              <div className="rc-ask-title">{b.ask?.question ?? t("reqChat.organizing")}</div>
              {b.ask?.options.map((o, j) => (
                <button
                  key={j}
                  className="rc-ask-opt"
                  disabled={b.open || !onPick}
                  onClick={() => onPick?.(o.label)}
                >
                  <span className="rc-ask-num">{j + 1}</span>
                  <span className="rc-ask-label">{o.label}</span>
                  {o.desc && <span className="rc-ask-desc">{o.desc}</span>}
                </button>
              ))}
            </div>
          );
        }
        if (b.kind === "text") return <Markdown remarkPlugins={[remarkGfm]} key={i}>{b.body}</Markdown>;
        const isDoc = b.kind === "doc";
        const adopt = isDoc ? onAdoptDoc : onAdopt;
        return (
          <div className="rc-plan-block" key={i}>
            <div className="rc-plan-head">
              <span className="rc-plan-title">{isDoc ? t("reqChat.blockDoc") : t("reqChat.blockPlan")}</span>
              {adopt && (
                <Button
                  size="sm"
                  className="rounded-lg"
                  disabled={b.open || adopting}
                  onClick={async () => {
                    setAdopting(true);
                    try {
                      await adopt(b.body);
                    } catch (e: any) {
                      toast.error(e.message);
                    } finally {
                      setAdopting(false);
                    }
                  }}
                >
                  {adopting && <LoaderCircle size={12} className="animate-spin" />}
                  {isDoc ? t("reqChat.adoptDoc") : t("reqChat.adoptPlan")}
                </Button>
              )}
            </div>
            <Markdown remarkPlugins={[remarkGfm]}>{b.body}</Markdown>
          </div>
        );
      })}
    </div>
  );
});

/** 等待首字节的加载泡：超过 3 秒显示已等待时长，长时间思考时不像卡死。 */
function LoadingWait() {
  const { t } = useTranslation();
  const [sec, setSec] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSec((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <div className="rc-load">
      <span />
      <span />
      <span />
      {sec >= 3 && <em className="rc-load-sec">{t("reqChat.waited", { sec })}</em>}
    </div>
  );
}

/** 单轮思考链：自持展开态（多轮历史各展开各的） */
export const TurnChain = memo(function TurnChain({
  evts,
  live,
  prefix,
  subs,
  thinkTokens,
}: {
  evts: any[];
  live?: boolean;
  prefix: string;
  subs?: SubItem[];
  thinkTokens?: number;
}) {
  useTranslation(); // 语言切换时链上的标签跟着重渲
  const [manual, setManual] = useState<Record<string, boolean>>({});
  const items = buildChain(evts, { prefix, live, thinkTokens, subs });
  const lastKey = items[items.length - 1]?.key;
  const expandedKeys = chainExpandedKeys(manual, live ? lastKey : undefined);
  const onExpand = chainExpandSetter(setManual, expandedKeys);
  return (
    <div className="rc-process">
      <Chain items={items} expandedKeys={expandedKeys} onExpand={onExpand} />
    </div>
  );
});

/** user 气泡显示的身份：真实作者 > 历史消息「未记录」 > 当前登录人（乐观气泡）。
 *  历史消息指后端返回且 author_id 为 NULL 的行；调整回退策略只改这里。 */
function userBubbleWho(
  me: { name: string; avatar: string | null } | null,
  author: { name: string | null; avatar: string | null } | null | undefined,
  legacy: boolean,
  unknownName: string,
): { name: string; avatar: string | null } | null {
  if (author?.name) return { name: author.name, avatar: author.avatar ?? null };
  if (legacy) return { name: unknownName, avatar: null };
  return me;
}

/** 消息气泡外壳：历史与实时气泡共用，头像/名字/气泡结构保持一致。 */
function MsgShell({
  role,
  me,
  author,
  legacy,
  children,
}: {
  role: string;
  me: { name: string; avatar: string | null } | null;
  /** user 气泡的发言者；为空（历史消息 / 乐观气泡）时按 legacy 区分 */
  author?: { name: string | null; avatar: string | null } | null;
  /** 历史消息（author_id 为 NULL）：显示「未记录」，不回退当前登录人 */
  legacy?: boolean;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const who =
    role === "user" ? userBubbleWho(me, author, !!legacy, t("reqChat.authorUnknown")) : me;
  return (
    <div className={`rc-msg ${role}`}>
      <span className="rc-msg-avatar">
        {role === "user" ? (
          <PersonAvatar name={who?.name} avatar={who?.avatar} size={26} />
        ) : (
          <LogoMark size={26} simplified />
        )}
      </span>
      <div className="rc-msg-body">
        <div className="rc-bubble-name">
          {role === "assistant"
            ? t("reqChat.aiName")
            : who?.name || localStorage.getItem("vega_user") || ""}
        </div>
        <div className="rc-msg-content">{children}</div>
      </div>
    </div>
  );
}

type MsgRowProps = {
  m: Msg;
  canPick: boolean;
  onPick: (label: string) => void;
  onAdopt?: (md: string) => Promise<void>;
  onAdoptDoc?: (md: string) => Promise<void>;
  me: { name: string; avatar: string | null } | null;
};

/** 单条历史消息：memo 到消息级，流式增量与实时事件不再重渲历史。
 *  回调必须传父组件的稳定引用（pickStable / adoptPlanStable），memo 才生效。 */
const MsgRow = memo(function MsgRow({ m, canPick, onPick, onAdopt, onAdoptDoc, me }: MsgRowProps) {
  return (
    <MsgShell
      role={m.role}
      me={me}
      author={m.author_name ? { name: m.author_name, avatar: m.author_avatar ?? null } : null}
      legacy={m.author_id === null}
    >
      {m.role === "assistant" ? (
        <>
          {!!m.events?.length && <TurnChain evts={m.events} prefix={`m${m.id}`} />}
          <AssistantBody
            text={m.content}
            onAdopt={onAdopt}
            onAdoptDoc={onAdoptDoc}
            onPick={canPick ? onPick : undefined}
          />
        </>
      ) : (
        <div>
          {m.content}
          {!!m.attachments?.length && (
            <div style={{ marginTop: 6, display: "flex", gap: 4, flexWrap: "wrap" }}>
              {m.attachments.map((a, i) => (
                <Badge key={`${a.id}-${a.filename}-${i}`} tone="neutral">
                  <Paperclip size={12} />
                  {a.filename}
                </Badge>
              ))}
            </div>
          )}
        </div>
      )}
    </MsgShell>
  );
});

/** 历史消息列表：msgs 及其标量开关不变时整段跳过渲染，
 *  流式 tick / 实时事件 / 工具进度只更新它们自己的状态。 */
const MsgList = memo(function MsgList({
  msgs,
  askId,
  canPick,
  onPick,
  onAdopt,
  onAdoptDoc,
  me,
}: {
  msgs: Msg[];
  askId?: number;
  canPick: boolean;
  onPick: (label: string) => void;
  onAdopt?: (md: string) => Promise<void>;
  onAdoptDoc?: (md: string) => Promise<void>;
  me: { name: string; avatar: string | null } | null;
}) {
  return (
    <>
      {msgs.map((m) => (
        <Fragment key={m.id}>
          <MsgRow
            m={m}
            canPick={canPick && m.id === askId}
            onPick={onPick}
            onAdopt={onAdopt}
            onAdoptDoc={onAdoptDoc}
            me={me}
          />
        </Fragment>
      ))}
    </>
  );
});

/** 右侧方案预览正文：memo 住 react-markdown，流式 tick / 实时事件
 *  不再重解析整份方案（内容与批注 components 不变就跳过）。 */
const PreviewMarkdown = memo(function PreviewMarkdown({
  content,
  components,
}: {
  content: string;
  components?: any;
}) {
  return (
    <div className="md-body">
      <Markdown remarkPlugins={[remarkGfm]} components={components}>
        {content}
      </Markdown>
    </div>
  );
});

export default function RequirementChat() {
  const { t } = useTranslation();
  const { id } = useParams();
  const reqId = Number(id);
  const nav = useNavigate();
  const amOn = useAmEnabled();
  const { groups, systems } = useGroup();

  const [req, setReq] = useState<any>(null);
  const [loadErr, setLoadErr] = useState("");
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [streaming, setStreaming] = useState("");
  const [busy, setBusy] = useState(false);
  const [docs, setDocs] = useState<any[]>([]);
  const [planVers, setPlanVers] = useState<any[]>([]);
  // EGM Goldfish 评审：报告留库，抽屉里回看；resolve 时引用其中一份
  const [reviews, setReviews] = useState<any[]>([]);
  const [reviewOpen, setReviewOpen] = useState(false);
  // 当前展开的批注角标 key（章节规范化标题或 "doc"）；方案一滚动就收起
  const [annoOpen, setAnnoOpen] = useState<string | null>(null);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [reviewStopping, setReviewStopping] = useState<number | null>(null);
  const [reviewDeleting, setReviewDeleting] = useState<number | null>(null);
  const [reviewCollapsed, setReviewCollapsed] = useState<Record<number, boolean>>({});
  const [reviewReportOpen, setReviewReportOpen] = useState<Record<number, boolean>>({});
  const [reviewFindingsOpen, setReviewFindingsOpen] = useState<Record<number, boolean>>({});
  const [reviewEventsOpen, setReviewEventsOpen] = useState<Record<number, boolean>>({});
  const [reviewEvents, setReviewEvents] = useState<Record<number, any[]>>({});
  // 测试域：需求关联的最新几条执行记录（QA 后台不可达时保持空，不阻塞页面）
  const [qaRuns, setQaRuns] = useState<QaTestRun[]>([]);
  const [bugRounds, setBugRounds] = useState<BugRound[]>([]);
  const [bugOpen, setBugOpen] = useState(false);
  const [bugText, setBugText] = useState("");
  const [bugBusy, setBugBusy] = useState(false);
  const [qaEnvs, setQaEnvs] = useState<QaEnv[]>([]);
  const [qaOpen, setQaOpen] = useState(false);
  const [qaEnv, setQaEnv] = useState<string | undefined>();
  const [qaBusy, setQaBusy] = useState(false);
  const [qaAi, setQaAi] = useState<{
    batch_id: string;
    status: string;
    verdict: string | null;
    summary: string | null;
    reasons: string[];
    diagnoses: { case?: string; owner?: string; cause?: string; action?: string }[];
  } | null>(null);
  const [preview, setPreview] = useState<Preview>(null);
  const [previewFull, setPreviewFull] = useState(false);
  // 需求信息编辑：标题 / 描述 / 关联系统
  const [infoEdit, setInfoEdit] = useState(false);
  const [infoTitle, setInfoTitle] = useState("");
  const [infoDesc, setInfoDesc] = useState("");
  const [infoSystemIds, setInfoSystemIds] = useState<number[]>([]);
  const [infoSaving, setInfoSaving] = useState(false);
  // 手动切到需求/方案哪个会话（null = 跟随当前阶段）
  const [viewMode, setViewMode] = useState<"requirement" | "plan" | null>(null);
  // 气泡头像与顶栏同源：vega_me → /api/people
  const [me, setMe] = useState<{ name: string; avatar: string | null } | null>(null);
  const [err, setErr] = useState("");
  const [input, setInput] = useState("");
  // EGM 托管：第一步只出待确认问题，用户回答后自动接手起草。只在内存里
  // shortcut: 托管态不落库，刷新后回退为从 EGM 菜单手动选「起草设计」
  const [hostAsk, setHostAsk] = useState(false);
  // 未发送的附件：点发送时先逐个上传，再把 id 绑到这条消息上
  const [files, setFiles] = useState<LocalFile[]>([]);
  const attRef = useRef<HTMLInputElement>(null);
  const assetsRef = useRef<HTMLDivElement>(null);
  const msgsRef = useRef<HTMLDivElement>(null);
  // 流式正文按 100ms 攒批刷新：每个 SSE 事件都 setStreaming 会整页重渲，
  // 正文越长（Markdown 每次全量重解析）越卡
  const streamBuf = useRef("");
  const streamTimer = useRef<number | null>(null);
  const flushStream = () => {
    streamTimer.current = null;
    setStreaming(streamBuf.current);
  };
  const pushStreamText = (text: string) => {
    streamBuf.current += text;
    if (streamTimer.current == null) streamTimer.current = window.setTimeout(flushStream, 100);
  };
  const resetStream = () => {
    if (streamTimer.current != null) window.clearTimeout(streamTimer.current);
    streamTimer.current = null;
    streamBuf.current = "";
    setStreaming("");
  };
  const [ask, setAsk] = useState<Ask | null>(null);
  // claude 上下文用量（plan_usage 直播帧 / 历史回放里的 usage 事件）；null = 本轮还没跑过
  const [ctxUsage, setCtxUsage] = useState<{
    input: number;
    cache_read: number;
    cache_create: number;
    output: number;
    window: number;
  } | null>(null);
  // 输入框里的 "/" 快捷指令：null 关闭；有值时按下标过滤面盘
  const [slash, setSlash] = useState<string | null>(null);
  // 本轮 plan 会话过程（主会话思考/工具事件，SSE plan_raw 实时流入；下一轮发送时清空）
  const [liveEvts, setLiveEvts] = useState<any[]>([]);
  const [thinkTokens, setThinkTokens] = useState(0);
  // 子代理实时进展（claude task_progress 事件按 tool_use_id 分组，即会话树的子节点）
  const [subs, setSubs] = useState<
    { key: string; desc: string; subagent_type: string; tool_uses: number; total_tokens: number }[]
  >([]);
  // 清除会话后 +1 强制重连 SSE：回放空历史，顺带清掉所有实时态
  const [streamNonce, setStreamNonce] = useState(0);
  // 输入框里的团队/专家：每轮随消息下发，切换后下一轮的 claude 请求头即生效
  const [teamId, setTeamId] = useState<string | null>(null);
  const [agentId, setAgentId] = useState<string | null>(null);
  // claude 权限模式：逐轮随消息下发，选择记在本地（换机器/换人各自保留）
  const [permMode, setPermMode] = useState<(typeof PERM_MODES)[number]>(() => {
    const saved = localStorage.getItem("vega.permMode") as (typeof PERM_MODES)[number] | null;
    return saved && PERM_MODES.includes(saved) ? saved : "default";
  });
  const [effortMode, setEffortMode] = useState<(typeof EFFORTS)[number]>(() => {
    const saved = localStorage.getItem("vega.effort") as (typeof EFFORTS)[number] | null;
    return saved && EFFORTS.includes(saved) ? saved : "follow";
  });
  // 列表里解析出的名字：选过专家后按钮直接显示专家名，不再只是"团队 / 专家"
  const [teamName, setTeamName] = useState<string>();
  const [agentName, setAgentName] = useState<string>();
  // 主区（AI 对话）与右侧文档栏之间的分隔条：宽度可拖，记住上次位置
  const [dockW, setDockW] = useState<number>(() => {
    const v = Number(localStorage.getItem("vega.dockW"));
    return v >= DOCK_MIN ? v : DOCK_DEFAULT;
  });
  const [dragging, setDragging] = useState(false);
  // 右栏可整体收起；收起后对话占满整行，选择记住
  const [dockOpen, setDockOpen] = useState(() => localStorage.getItem("vega.dockOpen") !== "0");
  const shellRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<{ x: number; w: number; max: number } | null>(null);
  // 方案正文滚动容器：仓锚点 chips 点了滚到对应二级标题
  const planBodyRef = useRef<HTMLDivElement>(null);
  const busyRef = useRef(false);

  // 切换会话/模式时清掉旧会话的消息与流式/直播态，避免旧内容残留到新会话
  const clearChatState = () => {
    setMsgs([]);
    resetStream();
    setLiveEvts([]);
    setSubs([]);
    setThinkTokens(0);
    setErr("");
    setAsk(null);
    setCtxUsage(null);
    setSlash(null);
    setBusy(false);
    busyRef.current = false;
  };

  // 当前阶段后端允许发送的模式（未认领/已定稿为 null）：Bug 直接聊方案；
  // 普通需求文档定稿前只能聊需求，定稿后进入方案讨论
  const sendMode: "requirement" | "plan" | null =
    req && req.status === "claimed"
      ? req.req_type === "bug" || docs.some((d) => d.is_final)
        ? "plan"
        : "requirement"
      : null;
  const finalized = !!req && FINAL_STATUSES.includes(req.status);
  // 需求会话与方案会话相互独立：定稿后可切回需求会话只读回看；
  // 开发阶段（定稿/归档/上线）两段历史都只读可见
  const availableModes: ("requirement" | "plan")[] = !req
    ? []
    : req.req_type === "bug"
      ? req.status === "claimed" || finalized
        ? ["plan"]
        : []
      : finalized
        ? ["requirement", "plan"]
        : req.status === "claimed"
          ? docs.some((d) => d.is_final)
            ? ["requirement", "plan"]
            : ["requirement"]
          : [];
  // 当前展示的会话：默认跟随当前阶段，手动切换只在本需求可用模式内生效；
  // 提到 SSE effect 之前，effect 才能依赖它按 mode 重连
  const chatMode: "requirement" | "plan" | null =
    viewMode && availableModes.includes(viewMode)
      ? viewMode
      : sendMode ?? availableModes[availableModes.length - 1] ?? null;
  // 已认领需求只对认领人/管理员开放对话；其他人只读查看，不连流也不显示输入框
  const canChat =
    isAdmin() || (req != null && req.claimant_id != null && req.claimant_id === Number(localStorage.getItem("vega_me")));
  // 只有当前阶段允许发送的会话才有输入框；切回只读历史会话时不能继续发消息
  const writable = canChat && !!sendMode && chatMode === sendMode;
  // 手动切换需求/方案会话：先同步清掉旧会话内容，再由 effect 按新 mode 拉取/连流
  const switchMode = (mode: "requirement" | "plan") => {
    if (mode === chatMode || !availableModes.includes(mode)) return;
    clearChatState();
    setViewMode(mode);
  };
  // 只有当前阶段可写时才连 SSE；定稿/开发阶段和非认领人走只读拉取。
  // 单独作为依赖：方案定稿时 chatMode 仍是 plan，但必须断开旧流。
  const streamMode = writable ? chatMode : null;

  const refreshReviews = useCallback(async () => {
    try {
      const list = await api<any[]>(`/api/requirements/${reqId}/plan/reviews`);
      setReviews(list);
      return list;
    } catch {
      return null;
    }
  }, [reqId]);

  const fetchReviewEvents = useCallback(
    async (reviewId: number) => {
      try {
        const res = await api<any>(
          `/api/requirements/${reqId}/plan/reviews/${reviewId}/events?limit=50`,
        );
        setReviewEvents((m) => ({ ...m, [reviewId]: res?.events ?? [] }));
      } catch {
        // 单次拉取失败忽略，轮询/下次打开抽屉会重试
      }
    },
    [reqId],
  );

  /** 本地移除一条评审并清掉它的抽屉/批注展开状态；预览结论由 reviews 派生自动回退。 */
  const removeReviewLocal = useCallback((reviewId: number) => {
    setReviews((list) => list.filter((r) => r.id !== reviewId));
    setReviewCollapsed((m) => omitKey(m, reviewId));
    setReviewReportOpen((m) => omitKey(m, reviewId));
    setReviewFindingsOpen((m) => omitKey(m, reviewId));
    setReviewEventsOpen((m) => omitKey(m, reviewId));
    setReviewEvents((m) => omitKey(m, reviewId));
    setAnnoOpen(null);
  }, []);

  const anyReviewRunning = reviews.some((r) => r.status === "running");

  const reload = async () => {
    try {
      // 一起取完再落状态：req 先到、docs 后到会让「当前模式」闪一下需求讨论
      const [r, d] = await Promise.all([
        api<any>(`/api/requirements/${reqId}`),
        api<any[]>(`/api/requirements/${reqId}/docs`),
      ]);
      setReq(r);
      setDocs(d);
      setLoadErr("");
    } catch (e: any) {
      setLoadErr(e?.message || i18n.t("common.loadFailed"));
      return;
    }
    api<any[]>(`/api/requirements/${reqId}/plan-versions`).then(setPlanVers).catch(() => setPlanVers([]));
    refreshReviews().then((list) => {
      if (list === null) setReviews([]);
    });
    api<BugRound[]>(`/api/requirements/${reqId}/bug-rounds`)
      .then(setBugRounds)
      .catch(() => setBugRounds([]));
  };
  useEffect(() => {
    reload();
    setPreview(null);
    setPreviewFull(false);
    setInfoEdit(false);
    setViewMode(null);
    setAsk(null);
    setReviewStopping(null);
    setReviewDeleting(null);
    setReviewCollapsed({});
    setReviewReportOpen({});
    setReviewFindingsOpen({});
    setReviewEventsOpen({});
    setReviewEvents({});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reqId]);

  // 运行中的评审每 5s 刷新进度；抽屉打开时同步刷新最近事件摘要（含无 SSE 的只读用户）
  usePolling(
    async () => {
      const list = await refreshReviews();
      if (!reviewOpen || !list) return;
      await Promise.all(
        list
          .filter((r) => r.status === "running" && r.runner_task_id)
          .map((r) => fetchReviewEvents(r.id)),
      );
    },
    5000,
    { enabled: anyReviewRunning },
  );

  useEffect(() => {
    if (!reviewOpen) return;
    for (const r of reviews) {
      if (r.runner_task_id && reviewEvents[r.id] === undefined) void fetchReviewEvents(r.id);
    }
  }, [reviewOpen, reviews, reviewEvents, fetchReviewEvents]);

  useEffect(() => {
    if (!previewFull) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setPreviewFull(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [previewFull]);

  useEffect(() => {
    const load = () =>
      api<any[]>("/api/people")
        .then((ps) => {
          const p = ps.find((x) => String(x.id) === localStorage.getItem("vega_me"));
          if (p) setMe({ name: p.name, avatar: p.avatar || null });
        })
        .catch(() => {});
    load();
    window.addEventListener("vega-me-updated", load);
    return () => window.removeEventListener("vega-me-updated", load);
  }, []);

  const loadQaAi = async (batchId: string) => {
    try {
      let a = await qa<any>(`/api/batches/${batchId}/ai-check`);
      if (a.status === "none" || a.status === "empty" || !a.status) {
        a = await qa<any>(`/api/batches/${batchId}/ai-check`, { method: "POST", body: "{}" });
      }
      setQaAi({
        batch_id: batchId,
        status: a.status,
        verdict: a.verdict ?? null,
        summary: a.summary ?? null,
        reasons: a.reasons ?? [],
        diagnoses: a.diagnoses ?? [],
      });
    } catch {
      setQaAi((prev) => (prev?.batch_id === batchId ? prev : null));
    }
  };

  const loadQa = () =>
    qa<QaTestRun[]>(`/api/requirements/${reqId}/tests`)
      .then((runs) => {
        setQaRuns(runs);
        // 失败批次自动取 AI 失败原因（部署自动触发或手动发起都会走到这里）
        const failedLatest = runs.find((r) => r.failed > 0 || r.status === "failed");
        if (failedLatest) void loadQaAi(failedLatest.batch_id);
        else setQaAi(null);
      })
      .catch(() => setQaRuns([]));
  useEffect(() => {
    loadQa();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reqId]);

  const qaActive =
    qaRuns.some((r) => ["pending", "queued", "running", "preparing", "parsing"].includes(r.status)) ||
    qaAi?.status === "pending";
  usePolling(loadQa, 4000, { enabled: qaActive });

  const rerunQa = async (batchId: string) => {
    setQaBusy(true);
    try {
      const r = await qa<{ case_count?: number }>(`/api/batches/${batchId}/rerun-failed`, {
        method: "POST",
        body: "{}",
      });
      toast.success(t("qa.req.rerunStarted", { n: r?.case_count ?? 0 }));
      loadQa();
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setQaBusy(false);
    }
  };

  const submitBugFeedback = async () => {
    if (!canChat) return;
    const content = bugText.trim();
    if (!content) return;
    setBugBusy(true);
    try {
      const res = await api<{ requirement: { id: number }; message_error?: string | null }>(
        `/api/requirements/${reqId}/bug-feedback`,
        { method: "POST", body: JSON.stringify({ content }) },
      );
      if (res.message_error) toast.error(res.message_error);
      setBugOpen(false);
      setBugText("");
      nav(`/reqs/${res.requirement.id}`);
    } catch (e: any) {
      toast.error(e?.message || t("common.loadFailed"));
    } finally {
      setBugBusy(false);
    }
  };

  const openQa = async () => {
    setQaOpen(true);
    if (!req?.system_id) return;
    try {
      setQaEnvs(await qa<QaEnv[]>(`/api/systems/${req.system_id}/environments`));
    } catch {
      setQaEnvs([]);
    }
  };

  const startQa = async () => {
    setQaBusy(true);
    try {
      const r = await qa<{ task_id: string; batch_id: string; case_count: number }>(
        `/api/requirements/${reqId}/run`,
        { method: "POST", body: JSON.stringify({ environment_name: qaEnv || null }) },
      );
      toast.success(t("qa.req.started", { n: r.case_count }));
      setQaOpen(false);
      loadQa();
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setQaBusy(false);
    }
  };

  useEffect(() => {
    // 自动选中右侧预览：优先最新方案快照，无方案再取定稿文档
    setPreview((p) => {
      if (p) return p;
      if (planVers.length) return { type: "plan", data: planVers[planVers.length - 1] };
      if (docs.length) return { type: "doc", data: docs.find((d) => d.is_final) || docs[docs.length - 1] };
      return p;
    });
  }, [planVers, docs]);

  // 切模式/换需求：输入框的团队/专家先归零，再由该模式的历史回放恢复上次选择
  useEffect(() => {
    setTeamId(null);
    setAgentId(null);
  }, [reqId, chatMode]);

  useEffect(() => {
    localStorage.setItem("vega.dockW", String(Math.round(dockW)));
  }, [dockW]);

  useEffect(() => {
    localStorage.setItem("vega.dockOpen", dockOpen ? "1" : "0");
  }, [dockOpen]);

  // 新消息 / 流式增量到达时跟到底部（替代 Bubble.List 的 autoScroll）；
  // 用户往上翻看历史时不再强行拽回底部，只有接近底部才跟随
  const stickRef = useRef(true);
  const onMsgsScroll = () => {
    const el = msgsRef.current;
    if (el) stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };
  useEffect(() => {
    stickRef.current = true;
  }, [reqId, chatMode]);
  useEffect(() => {
    const el = msgsRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [msgs.length, streaming, liveEvts.length, busy]);

  useEffect(() => {
    // 定稿/开发阶段没有 SSE（走下面的只读拉取）；在途需求按当前会话 mode 连流
    if (!streamMode) return;
    // 切换会话：旧会话的消息与流式/直播态全部清掉，历史由新连接的 ready 回放重建
    clearChatState();
    const mode = streamMode;
    // SSE：连接 → 历史回放（ready 前的 message 全量重建）→ 实时事件。
    // 断线自动重连：连接被掐时 fetch/read 立刻报错；反代吞掉上游断开时
    // 由 openStream 的心跳看门狗判死。重连后的全量回放会补上断线期间
    // 已落库的 AI 回复 —— 否则 busy 永远不清，看起来像 AI 不回复。
    const ac = new AbortController();
    let failures = 0;
    // 只在本次连接的首个 ready 恢复选择：重连不清掉用户刚改、还没发的选择
    let pickerRestored = false;
    const run = async () => {
      while (!ac.signal.aborted) {
        const replay: Msg[] = [];
        try {
          await openStream(
            reqId,
            ac.signal,
            (evt) => {
              if (ac.signal.aborted) return; // 已切走/卸载：旧流的尾帧不再写进新会话
              failures = 0;
              if (evt.type === "message") replay.push(evt);
              else if (evt.type === "ready") {
                // 增量合并：重连回来的消息内容没变就沿用旧对象，不把整段历史重新渲染
                setMsgs((prev) => mergeReplay(prev, replay));
                setErr("");
                // 上下文环：回放里最后一条 usage 事件即本模式最新的用量
                let lastUsage: any = null;
                for (let i = replay.length - 1; i >= 0 && !lastUsage; i--) {
                  const evs = replay[i].events || [];
                  for (let j = evs.length - 1; j >= 0; j--) {
                    if (evs[j]?.kind === "usage") {
                      lastUsage = evs[j];
                      break;
                    }
                  }
                }
                setCtxUsage(
                  lastUsage ? { ...lastUsage.usage, window: lastUsage.window || 0 } : null,
                );
                if (!pickerRestored) {
                  pickerRestored = true;
                  const lastUser = [...replay].reverse().find((m) => m.role === "user");
                  setTeamId(lastUser?.team_id ?? null);
                  setAgentId(lastUser?.agent_id ?? null);
                }
                // 断线期间回复可能已生成落库：最后一条是 assistant 就解除等待态；
                // 反之最后一条是 user 说明本轮还在跑（刷新/重连后恢复等待态，思考块才可见）
                const last = replay[replay.length - 1];
                if (replay.length > 0) flashBall("37", 2400); // 复述回忆：回放历史
                if (last && last.role === "assistant") {
                  setBallBase("35");
                  resetStream();
                  // 回放里已带该轮过程事件，实时态清空避免同一条链画两遍
                  setLiveEvts([]);
                  setSubs([]);
                  setThinkTokens(0);
                  setBusy(false);
                  busyRef.current = false;
                } else if (last && last.role === "user") {
                  setBallBase("32");
                  setBusy(true);
                  busyRef.current = true;
                  // 本轮已经跑出来的过程事件随 ready 补发：重连/刷新后思考链不空白
                  const pend: any[] = Array.isArray(evt.pending_events) ? evt.pending_events : [];
                  // 本轮对象已经跑出 usage（比如刚结束、还没落成消息）也立刻恢复圆环
                  const pendUsage = [...pend].reverse().find((e) => e?.kind === "usage");
                  if (pendUsage) setCtxUsage({ ...pendUsage.usage, window: pendUsage.window || 0 });
                  setLiveEvts(pend.filter((e) => e && e.kind));
                  setSubs(pend.filter((e) => e && e.subtype === "task_progress").map(subItem));
                }
              } else if (evt.type === "plan_raw") {
                const e = evt.event || {};
                const emo = ballForAgentEvent(e);
                if (emo) setBallBase(emo);
                if (e.subtype === "thinking_tokens") {
                  // 每 token 一跳，按 32 token 一档节流，避免每秒几十次重渲
                  const n = e.estimated_tokens || 0;
                  setThinkTokens((p) => (Math.floor(n / 32) !== Math.floor(p / 32) ? n : p));
                } else if (e.subtype === "task_progress") {
                  const item = subItem(e);
                  setSubs((list) => {
                    const i = list.findIndex((s) => s.key === item.key);
                    return i >= 0 ? list.map((s, j) => (j === i ? item : s)) : [...list, item];
                  });
                } else if (e.kind === "text_delta" || e.kind === "thinking_delta") {
                  // 增量帧并进同 parent 的上一个同类节点：一个 token 一个节点会把链撑爆
                  const kind = e.kind === "text_delta" ? "text" : "thinking";
                  const p = e.parent || "";
                  setLiveEvts((l) => {
                    let i = l.length - 1;
                    while (i >= 0 && (l[i].parent || "") !== p) i--;
                    if (i >= 0 && l[i].live && l[i].kind === kind) {
                      const next = l.slice();
                      next[i] = { ...next[i], text: (next[i].text || "") + (e.text || "") };
                      return next;
                    }
                    return [...l, { kind, text: e.text || "", parent: p, live: true }];
                  });
                } else {
                  // 归一化块（thinking / tool_use / tool_result）自带 kind；system 事件
                  //（task_started / hook_* / api_retry …）只有 type/subtype，补 raw 才能进链
                  setLiveEvts((l) => [...l, e.kind ? e : { ...e, kind: "raw" }]);
                }
              } else if (evt.type === "plan_usage") {
                setCtxUsage({ ...(evt.usage || {}), window: evt.window || 0 });
              } else if (evt.type === "plan_text") {
                setBallBase("39"); // 输出回复
                pushStreamText(evt.text);
              } else if (evt.type === "plan_done") {
                flashBall("33", 2600); // 任务完成
                setBallBase("35"); // 回到等待输入
                resetStream();
                // 消息自带本轮过程事件 → 链随消息渲染；实时态清掉，避免重复
                setMsgs((m) => [...m, evt.message]);
                setLiveEvts([]);
                setSubs([]);
                setThinkTokens(0);
                setBusy(false);
                busyRef.current = false;
              } else if (evt.type === "plan_error") {
                flashBall("34", 3200); // 出错
                setBallBase("35");
                resetStream();
                setErr(evt.error || i18n.t("reqChat.execFailed"));
                setBusy(false);
                busyRef.current = false;
              } else if (evt.type === "plan_review_done") {
                // 评审是独立任务，不影响主对话的等待态；报告直接进抽屉列表
                const r = evt.review;
                setReviews((list) => {
                  const prev = list.find((x) => x.id === r.id);
                  // SSE 载荷不带 progress：保留上一次轮询的进度，等 refreshReviews 覆盖终态值
                  const merged = prev?.progress && !r.progress ? { ...r, progress: prev.progress } : r;
                  return [merged, ...list.filter((x) => x.id !== r.id)];
                });
                // 立刻拉一次列表，拿终态耗时/模式等权威进度
                void refreshReviews();
                // 评审是独立任务：完成时给一次性反馈，主状态仍等用户 / 主对话
                if (r.status === "done") {
                  flashBall(r.blockers ? "34" : "33", 2600);
                  if (r.blockers)
                    toast.warning(i18n.t("reqChat.reviewDoneBlockers", { n: r.blockers }));
                  else toast.success(i18n.t("reqChat.reviewDoneOk"));
                } else if (r.status === "cancelled") {
                  toast.info(i18n.t("reqChat.reviewCancelledToast"));
                } else if (r.status !== "running") {
                  flashBall("34", 2600);
                  const stText = REVIEW_ST[r.status]
                    ? i18n.t(REVIEW_ST[r.status].text)
                    : r.status;
                  toast.warning(i18n.t("reqChat.reviewUnfinished", { status: stText }));
                }
              } else if (evt.type === "plan_review_deleted") {
                // 其它标签页/人删除了评审：同步移除，预览结论随之回退或清空
                const rid = Number(evt.review_id ?? evt.id);
                if (Number.isFinite(rid)) removeReviewLocal(rid);
              }
            },
            mode,
          );
        } catch {
          if (ac.signal.aborted) return; // 组件卸载，安静退出
        }
        if (ac.signal.aborted) return;
        failures += 1;
        flashBall("36", 3000); // 联网加载：断线重连中
        if (failures >= 2 && streamBuf.current === "") setErr(i18n.t("reqChat.connLost"));
        await new Promise((r) => setTimeout(r, 2000));
      }
    };
    run();
    return () => {
      ac.abort();
      if (streamTimer.current != null) window.clearTimeout(streamTimer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reqId, streamMode, streamNonce]);

  // 没有 SSE 的只读场景（定稿/开发阶段、非认领人）：按当前会话 mode 拉取历史
  useEffect(() => {
    if (streamMode || !chatMode) return;
    let cancelled = false;
    clearChatState();
    api<Msg[]>(`/api/requirements/${reqId}/plan/messages?mode=${chatMode}`)
      .then((list) => {
        if (!cancelled) setMsgs(list);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [reqId, streamMode, chatMode]);

  // 进入这个页面默认在等用户发话；后续由 SSE 状态接管
  useEffect(() => {
    setBallBase("35");
  }, [reqId]);

  /** 逐个上传待发附件；任何一个失败就整轮不发，已传的留作下次重试（会重复，但不会丢内容）。 */
  const uploadFiles = async (list: LocalFile[]): Promise<number[]> => {
    const ids: number[] = [];
    for (const f of list) {
      const raw = f.originFileObj as File | undefined;
      if (!raw) continue;
      const fd = new FormData();
      fd.append("file", raw, f.name);
      const d = await api<{ id: number }>(`/api/requirements/${reqId}/plan/attachments`, {
        method: "POST",
        body: fd,
      });
      ids.push(d.id);
    }
    return ids;
  };

  /** 收下待发附件：超限的直接拒收并提示，总数截到 MAX_ATTACHMENTS。 */
  const addFiles = (list: FileList | File[]) => {
    const add = Array.from(list).filter((f) => {
      if (f.size > MAX_ATTACHMENT_MB * 1024 * 1024) {
        toast.error(t("reqChat.attachTooLarge", { name: f.name, mb: MAX_ATTACHMENT_MB }));
        return false;
      }
      return true;
    });
    if (!add.length) return;
    setFiles((prev) =>
      [
        ...prev,
        ...add.map((f) => ({
          uid: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
          name: f.name || "screenshot.png",
          originFileObj: f,
        })),
      ].slice(0, MAX_ATTACHMENTS),
    );
  };

  /** 上传需求文档（原 antd Upload 的 customRequest 逻辑）。 */
  const uploadDoc = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    try {
      const up = await api<{ is_final: boolean }>(`/api/requirements/${reqId}/docs`, {
        method: "POST",
        body: fd,
      });
      toast.success(up.is_final ? t("reqChat.uploadedFinal") : t("reqChat.uploaded"));
      try {
        await api(`/api/requirements/${reqId}`);
      } catch {
        nav("/reqs");
        return;
      }
      reload();
    } catch (err: any) {
      toast.error(err.message);
    }
  };

  const send = async (
    text: string,
    egm?: "brainstorm" | "draft" | "resolve",
    reviewId?: number,
  ) => {
    if (!writable) return false;
    setErr("");
    stickRef.current = true; // 自己发言：重新跟随底部
    setAsk(null); // 直接发言视为「继续聊」，收起选择框
    setSlash(null);
    // 托管第二段：回答第一段的提问时，这条消息直接交给 egm-draft（显式指定的技能优先）
    const hosting = hostAsk && !egm && writable && chatMode === "plan";
    // 托管态用掉即结束；显式点了别的 EGM 动作也算改主意
    if (hostAsk) setHostAsk(false);
    setLiveEvts([]);
    setSubs([]);
    setThinkTokens(0);
    const sending = files;
    let attachmentIds: number[] = [];
    if (sending.length) {
      try {
        attachmentIds = await uploadFiles(sending);
      } catch (e: any) {
        setErr(e.message); // 附件没传成，消息不发，输入框内容保留
        return false;
      }
    }
    const optimisticId = -Date.now();
    setMsgs((m) => [
      ...m,
      {
        id: optimisticId,
        role: "user",
        content: text,
        attachments: sending.map((f) => ({ id: 0, filename: f.name })),
      },
    ]);
    setBusy(true);
    busyRef.current = true;
    setBallBase("30"); // 思考中
    try {
      await api(`/api/requirements/${reqId}/plan/messages`, {
        method: "POST",
        body: JSON.stringify({
          content: text,
          attachment_ids: attachmentIds,
          mode: sendMode,
          permission_mode: permMode,
          effort: effortMode === "follow" ? null : effortMode,
          team_id: teamId,
          agent_id: agentId,
          egm: hosting ? "draft" : egm,
          review_id: reviewId,
        }),
      });
      // 发送成功后只清掉这一批，期间新加的附件保留
      setFiles((prev) => prev.filter((f) => !sending.some((s) => s.uid === f.uid)));
      return true;
    } catch (e: any) {
      // 服务端拒收（如另一标签页已把阶段推进）时收回乐观气泡
      setMsgs((m) => m.filter((x) => x.id !== optimisticId));
      setBusy(false);
      busyRef.current = false;
      setErr(e.message);
      if (hosting) setHostAsk(true); // 出稿没发出去，保持托管态等重发
      return false;
    }
  };

  /** EGM 托管第一步：只让它出待确认问题，人回答后由 send() 自动接手出稿。 */
  const startHost = () => {
    if (busy || !writable || chatMode !== "plan") return;
    // 第一步真正发出去了才进入托管态；没发出去就别让下一条消息被当成回答
    void send(t("reqChat.hostPrompt"), "brainstorm").then((ok) => ok && setHostAsk(true));
  };

  /** 清除会话（类似 /clear）：清空当前模式聊天记录并换新 claude session；文档与方案不动。 */
  const clearSession = async () => {
    if (!chatMode || !writable) return;
    try {
      await api(`/api/requirements/${reqId}/plan/clear`, {
        method: "POST",
        body: JSON.stringify({ mode: chatMode }),
      });
      setStreamNonce((n) => n + 1);
      toast.success(t("reqChat.sessionCleared"));
    } catch (e: any) {
      toast.error(e.message);
    }
  };

  /** 停止本轮：后端立即落「已停止」消息并让 runner 杀掉 claude，plan_done 会清等待态。 */
  const stop = async () => {
    flashBall("41", 2600); // 停止终止
    setBallBase("35");
    try {
      await api(`/api/requirements/${reqId}/plan/stop`, { method: "POST" });
    } catch (e: any) {
      // 已经没有在跑的任务：本地也把等待态收掉
      setBusy(false);
      busyRef.current = false;
      resetStream();
      toast.info(e.message);
    }
  };

  /** 发起方案评审：零上下文的独立任务；缺省评审最新一版方案，也可指定版本。 */
  const runReview = async (
    mode: "light" | "egm" = "light",
    versionId?: number,
    opts?: { autoFinalize?: boolean },
  ) => {
    const targetVersionId = versionId ?? planVers[planVers.length - 1]?.id;
    if (!targetVersionId) {
      toast.info(t("reqChat.reviewNeedPlan"));
      return;
    }
    // 同版本同模式已有进行中评审：后端也会去重返回那条，这里直接提示避免误以为新起了一轮
    if (
      reviews.some(
        (r) =>
          r.status === "running" &&
          r.plan_version_id === targetVersionId &&
          reviewModeOf(r) === mode,
      )
    ) {
      toast.info(t("reqChat.reviewAlreadyRunning"));
      return;
    }
    setReviewBusy(true);
    try {
      const r = await api<any>(`/api/requirements/${reqId}/plan/review`, {
        method: "POST",
        body: JSON.stringify({
          plan_version_id: targetVersionId,
          mode,
        }),
      });
      // 兼容尚未返回 mode 的后端：本地按本次请求的 mode 补齐，旧数据展示仍缺省 light
      const review = { ...r, mode: r?.mode ?? mode };
      setReviews((list) => [review, ...list.filter((x) => x.id !== review.id)]);
      // 上一轮评审的过程事件还留在实时区的话，先清掉，别让两轮子代理混在同一张状态板
      if (!busy && !streaming) {
        setLiveEvts([]);
        setSubs([]);
        setThinkTokens(0);
      }
      toast.success(
        t(
          opts?.autoFinalize
            ? "reqChat.reviewAutoSubmitted"
            : mode === "egm"
              ? "reqChat.reviewSubmittedEgm"
              : "reqChat.reviewSubmitted",
        ),
      );
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setReviewBusy(false);
    }
  };

  const stopReview = async (r: any) => {
    if (reviewStopping !== null) return;
    setReviewStopping(r.id);
    try {
      const updated = await api<any>(
        `/api/requirements/${reqId}/plan/reviews/${r.id}/cancel`,
        { method: "POST" },
      );
      setReviews((list) =>
        list.map((x) =>
          x.id === updated.id
            ? {
                ...x,
                ...updated,
                mode: updated?.mode ?? x.mode,
                progress: updated.progress ?? x.progress,
              }
            : x,
        ),
      );
      void refreshReviews();
      if (r.runner_task_id) void fetchReviewEvents(r.id);
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setReviewStopping(null);
    }
  };

  const retryReview = async (r: any) => {
    if (reviewBusy || reviewStopping !== null) return;
    if (reviews.some((x) => x.status === "running" && x.plan_version_id === r.plan_version_id)) {
      toast.info(t("reqChat.reviewRetryRunningHint"));
      return;
    }
    await runReview(reviewModeOf(r), r.plan_version_id ?? undefined);
  };
  /** 删除一条已结束的评审记录：二次确认后调接口，本地移除并同步刷新。 */
  const deleteReview = async (r: any) => {
    if (r.status === "running" || reviewDeleting !== null) return;
    const ok = await confirm({
      title: t("reqChat.reviewDeleteConfirm"),
      confirmText: t("common.delete"),
      danger: true,
    });
    if (!ok) return;
    setReviewDeleting(r.id);
    try {
      await api(`/api/requirements/${reqId}/plan/reviews/${r.id}`, { method: "DELETE" });
      toast.success(t("reqChat.reviewDeleted"));
      removeReviewLocal(r.id);
      void refreshReviews();
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setReviewDeleting(null);
    }
  };

  const finalizeDoc = async (doc: any) => {
    try {
      await api(`/api/requirements/${reqId}/docs/${doc.id}/finalize`, { method: "POST" });
      toast.success(t("reqChat.docFinalized", { version: doc.version }));
      // 定稿即移交：自己不是开发的话这一刻就失去详情访问，直接回需求池，
      // 否则留在页面上只会看到 403 提示
      try {
        await api(`/api/requirements/${reqId}`);
      } catch {
        toast.info(t("reqChat.handedOver"));
        nav("/reqs");
        return;
      }
      // 定稿后默认切到方案会话（不被之前手动切回的需求会话粘住）
      setViewMode(null);
      await reload();
      setPreview({ type: "doc", data: { ...doc, is_final: true } });
    } catch (e: any) {
      toast.error(e.message);
    }
  };

  /** 撤回需求文档定稿：方案未定稿前可回退，回到需求讨论。 */
  const unfinalizeDoc = async (doc: any) => {
    try {
      await api(`/api/requirements/${reqId}/docs/${doc.id}/unfinalize`, { method: "POST" });
      toast.success(t("reqChat.docUnfinalized", { version: doc.version }));
      // 撤回定稿回到需求讨论，清掉手动模式选择
      setViewMode(null);
      await reload();
      setPreview({ type: "doc", data: { ...doc, is_final: false } });
    } catch (e: any) {
      toast.error(e.message);
    }
  };

  /** 进入需求信息编辑态：带上当前标题、描述、关联系统。 */
  const startEditInfo = () => {
    if (!req) return;
    setInfoTitle(req.title || "");
    setInfoDesc(req.description || "");
    setInfoSystemIds(
      (req.systems || [])
        .filter((s: any) => s.id !== req.system_id)
        .map((s: any) => s.id),
    );
    setInfoEdit(true);
  };

  const saveInfo = async () => {
    const title = infoTitle.trim();
    if (!title) {
      toast.error(t("reqChat.titleRequired"));
      return;
    }
    setInfoSaving(true);
    try {
      await api(`/api/requirements/${reqId}`, {
        method: "PUT",
        body: JSON.stringify({
          title,
          description: infoDesc.trim() || null,
          system_ids: infoSystemIds,
        }),
      });
      toast.success(t("reqChat.infoSaved"));
      setInfoEdit(false);
      await reload();
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setInfoSaving(false);
    }
  };

  /** 删除需求文档版本；删的是当前预览就一并收起。 */
  const deleteDoc = async (doc: any) => {
    const ok = await confirm({
      title: t("reqChat.deleteDocConfirm", { version: doc.version, filename: doc.filename }),
      confirmText: t("common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await api(`/api/requirements/${reqId}/docs/${doc.id}`, { method: "DELETE" });
      toast.success(t("reqChat.docDeleted", { version: doc.version }));
      if (preview?.type === "doc" && preview.data?.id === doc.id) {
        setPreview(null);
        setPreviewFull(false);
      }
      await reload();
    } catch (e: any) {
      toast.error(e.message);
    }
  };

  /** 采用对话里的方案块：人点了才落成方案版本（重复点同内容不会重复成版）。 */
  const adoptPlan = async (content: string) => {
    const d = await api<{ id: number; version: number; created: boolean }>(
      `/api/requirements/${reqId}/plan-versions`,
      { method: "POST", body: JSON.stringify({ content }) },
    );
    toast.success(
      d.created
        ? t("reqChat.planAdopted", { version: d.version })
        : t("reqChat.planAdoptedSame", { version: d.version }),
    );
    const list = await api<any[]>(`/api/requirements/${reqId}/plan-versions`);
    setPlanVers(list);
    // 采用会触发自动评审：立刻把 running 的评审拉回来，子代理状态板才知道这批事件还在跑
    api<any[]>(`/api/requirements/${reqId}/plan/reviews`)
      .then(setReviews)
      .catch(() => {});
    const v = list.find((x) => x.id === d.id);
    if (v) setPreview({ type: "plan", data: v });
    // 采用后追问：按此方案执行（定稿入任务池）还是继续聊
    if (v && !v.is_final) {
      setAsk({
        title: t("reqChat.planAskTitle", { version: v.version }),
        options: [
          {
            label: t("reqChat.planAskRun"),
            desc: t("reqChat.planAskRunDesc"),
            run: () => finalizePlan(v),
          },
          {
            label: t("reqChat.planAskChat"),
            desc: t("reqChat.planAskChatDesc"),
            run: () => {},
          },
        ],
      });
    }
  };

  /** 采用对话里的需求文档块：人点了才落成新版本（非定稿），定稿仍走预览区。 */
  const adoptDoc = async (content: string) => {
    const d = await api<{ id: number; filename: string; version: number; is_final: boolean; created: boolean }>(
      `/api/requirements/${reqId}/docs/from-ai`,
      { method: "POST", body: JSON.stringify({ content }) },
    );
    toast.success(
      d.created
        ? t("reqChat.docAdopted", { version: d.version })
        : t("reqChat.docAdoptedSame", { version: d.version }),
    );
    const list = await api<any[]>(`/api/requirements/${reqId}/docs`);
    setDocs(list);
    const doc = list.find((x) => x.id === d.id);
    if (doc) setPreview({ type: "doc", data: doc });
  };

  // 传给消息气泡的回调保持同一引用，AssistantBody 的 memo 才能在流式期间跳过历史消息
  const adoptPlanRef = useRef(adoptPlan);
  adoptPlanRef.current = adoptPlan;
  const adoptPlanStable = useCallback((c: string) => adoptPlanRef.current(c), []);
  const adoptDocRef = useRef(adoptDoc);
  adoptDocRef.current = adoptDoc;
  const adoptDocStable = useCallback((c: string) => adoptDocRef.current(c), []);
  // 「点提问选项 = 发言」同理：回调不稳定的那一轮会让全部历史气泡的 memo 失效
  const sendRef = useRef(send);
  sendRef.current = send;
  const pickStable = useCallback((label: string) => {
    void sendRef.current(label);
  }, []);

  // 以下 hook 必须在所有 early return 之前执行：首屏 req 未到会提前 return，
  // 若 hook 排在 return 之后，数据到达时 hook 数量变化会触发 React #310。
  // 只有最后一条带提问的 AI 回复可点：之后的失败提示等消息不该把还挂着的提问锁死。
  // 每条内容可达 1MB，不能每次流式 tick 都正则在全部历史上扫一遍。
  const lastAskId = useMemo(() => {
    for (let i = msgs.length - 1; i >= 0; i--) {
      const m = msgs[i];
      if (m.role === "assistant" && ASK_BLOCK_RE.test(m.content || "")) return m.id;
    }
    return undefined;
  }, [msgs]);
  // 评审是独立任务：主对话的 busy 不亮，靠 running 的评审记录判断这批事件还在跑
  const reviewRunning = reviews.some((r) => r.status === "running");
  const liveTurn = !!(busy || streaming || (reviewRunning && liveEvts.length > 0));
  // 主/子代理状态板：本轮有子代理才占地方；只有主会话时仅在被拦/等人时露出
  const agentRows = useMemo(
    () => agentBoard(liveEvts, liveTurn),
    // 事件与等待态之外，语言切换也要重算（标签是翻译文案）
    [liveEvts, liveTurn, i18n.language],
  );
  const previewPlan = preview?.type === "plan" ? preview.data : null;
  // 当前预览版本的最近一次完成评审 → 文档批注；范围对不上章节的归入文档级。
  const annoReview = previewPlan
    ? reviews.find(
        (r) =>
          r.status === "done" &&
          r.plan_version_id === previewPlan.id &&
          Array.isArray(r.findings) &&
          r.findings.length > 0,
      )
    : null;
  // 方案正文可能上百万字符：批注分组与 components 都按内容/展开态缓存，
  // 否则每次流式 tick 都会让右侧 react-markdown 重解析整份方案
  const planAnno = useMemo(
    () => (annoReview ? groupFindings(previewPlan.content, annoReview.findings as Finding[]) : null),
    [annoReview, previewPlan?.content],
  );
  const annoComponents = useMemo(
    () =>
      planAnno
        ? {
            h1: headingWithAnno("h1", planAnno.byHeading, annoOpen, setAnnoOpen),
            h2: headingWithAnno("h2", planAnno.byHeading, annoOpen, setAnnoOpen),
            h3: headingWithAnno("h3", planAnno.byHeading, annoOpen, setAnnoOpen),
            h4: headingWithAnno("h4", planAnno.byHeading, annoOpen, setAnnoOpen),
          }
        : undefined,
    [planAnno, annoOpen],
  );
  // 方案里的仓章节：每个二级标题一个锚点
  const planAnchors = useMemo(() => planH2(previewPlan?.content || ""), [previewPlan?.content]);
  // 预览版本的评审优先；该版本还没评审时回落到全局最新一条，供结论卡片展示
  const previewVersionReview = previewPlan ? latestReviewFor(reviews, previewPlan.id) : null;
  const previewReview = previewVersionReview ?? latestReviewFor(reviews);
  const previewBlockerTitles = previewReview ? reviewBlockerTitles(previewReview) : [];
  const previewFinalizeBlock = (() => {
    if (!previewPlan || previewPlan.is_final) return null;
    if (previewVersionReview?.status === "running") return "running" as const;
    if (
      previewVersionReview?.status === "done" &&
      (previewVersionReview.blockers || 0) > 0
    )
      return { blockers: previewVersionReview.blockers || 0 };
    return null;
  })();
  const previewFinalizeHint =
    previewFinalizeBlock === "running"
      ? t("reqChat.planReviewRunningHint")
      : previewFinalizeBlock
        ? t("reqChat.planReviewBlockedHint", { n: previewFinalizeBlock.blockers })
        : null;

  const doFinalizePlan = async (v: any) => {
    try {
      await api(`/api/requirements/${reqId}/plan-versions/${v.id}/finalize`, { method: "POST" });
      toast.success(t("reqChat.planFinalized", { version: v.version }));
      await reload();
      setPreview({ type: "plan", data: { ...v, is_final: true } });
    } catch (e: any) {
      toast.error(e.message);
    }
  };

  /** 定稿门禁：评审中/有阻塞时禁用；没有有效评审则先自动发起轻量评审，通过后再定稿。 */
  const finalizePlan = async (v: any) => {
    const latest = latestReviewFor(reviews, v.id);
    if (latest?.status === "running") {
      toast.info(t("reqChat.planReviewRunningHint"));
      return;
    }
    if (latest?.status === "done" && (latest.blockers || 0) > 0) {
      toast.error(t("reqChat.planReviewBlockedHint", { n: latest.blockers || 0 }));
      return;
    }
    if (!latest || latest.status !== "done") {
      // 没有评审（或上次未完成/失败）时，点击定稿自动发起轻量评审，不直接定稿
      await runReview("light", v.id, { autoFinalize: true });
      return;
    }
    await doFinalizePlan(v);
  };

  if (!req) {
    if (loadErr)
      return (
        <Page title={t("reqChat.detailTitle")} desc={t("reqChat.detailDesc")}>
          <ErrorState message={loadErr} onRetry={() => { setLoadErr(""); reload(); }} />
        </Page>
      );
    return (
      <div className="flex justify-center pt-20">
        <LoaderCircle size={22} className="animate-spin text-muted-foreground" />
      </div>
    );
  }
  const st = STATUS[req.status];
  const chatable = req.status === "claimed";
  // 阶段：需求文档未定稿 → 需求讨论（AI 可改文档）；已定稿 → 方案讨论；方案定稿 → 开发阶段
  const planFinal = FINAL_STATUSES.includes(req.status);
  // 多仓：后端未上线时退回主系统一条；plan_coverage 缺失就不提示未覆盖
  const reqSystems: { id: number; name: string; role?: string }[] =
    req.systems && req.systems.length
      ? req.systems
      : [{ id: req.system_id, name: req.system_name || `#${req.system_id}`, role: "main" }];
  const myId = Number(localStorage.getItem("vega_me"));
  // 与后端 PUT 权限一致：认领人或管理员；未认领且无提出人的池中需求后端也允许任何登录人改
  const canEditInfo =
    !planFinal &&
    (isAdmin() ||
      req.claimant_id === myId ||
      (req.claimant_id == null && req.proposer_id == null));
  const canDeleteDoc = !planFinal && (isAdmin() || req.claimant_id === myId);
  const mainSystem = systems.find((s) => s.id === req.system_id);
  const mainSystemName = req.system_name || mainSystem?.name || `#${req.system_id}`;
  // 关联系统候选口径与后端 _resolve_systems 一致：同研发组 + 同有效 AM 团队
  const linkedOptions = mainSystem
    ? systems.filter(
        (s) =>
          s.id !== mainSystem.id &&
          s.group_id === mainSystem.group_id &&
          effectiveTeam(s, groups) === effectiveTeam(mainSystem, groups),
      )
    : [];
  // 单仓存量需求不提示：老方案未必按仓写章节，会误报未覆盖
  const uncovered =
    reqSystems.length > 1
      ? reqSystems.filter(
          (s) =>
            coverageOf(req.plan_coverage, s.id) === false &&
            needsIterationOf(req.plan_coverage, s.id) !== false,
        )
      : [];
  // 方案明确标注无改动的仓：定稿不建任务
  const noChangeSystems =
    reqSystems.length > 1
      ? reqSystems.filter((s) => needsIterationOf(req.plan_coverage, s.id) === false)
      : [];
  const taskSystemCount = reqSystems.filter(
    (s) => needsIterationOf(req.plan_coverage, s.id) !== false,
  ).length;
  const examples = examplesFor(chatMode ?? "plan");
  // 池中却认领不了 = 角色不对：文档已定稿该开发上，没定稿该产品上
  const claimHint =
    req.req_type === "bug"
      ? t("reqChat.claimHintBug")
      : docs.some((d) => d.is_final)
        ? t("reqChat.claimHintFinalized")
        : t("reqChat.claimHintUnfinalized");

  // EGM 能力收进输入框旁的悬浮下拉：每项一个独立图标，不再占一整行
  const latestDoneReview = reviews.find((r) => r.status === "done");
  const egmMenu: EgmItem[] = [
    {
      key: "host",
      icon: <Sparkles size={14} />,
      label: t("reqChat.hostEgm"),
      disabled: busy,
      onClick: startHost,
    },
    { key: "divider", divider: true },
    {
      key: "brainstorm",
      icon: <Lightbulb size={14} />,
      label: t("reqChat.brainstorm"),
      disabled: busy,
      onClick: () => send(t("reqChat.brainstormPrompt"), "brainstorm"),
    },
    {
      key: "draft",
      icon: <Pencil size={14} />,
      label: t("reqChat.draft"),
      disabled: busy,
      onClick: () => send(t("reqChat.draftPrompt"), "draft"),
    },
    { key: "divider", divider: true },
    {
      key: "review",
      icon: <ClipboardCheck size={14} />,
      label: t("reqChat.startReview"),
      disabled: !planVers.length || reviewBusy,
      onClick: () => runReview("light"),
    },
    {
      key: "review-egm",
      icon: <ClipboardCheck size={14} />,
      label: t("reqChat.startReviewEgm"),
      disabled: !planVers.length || reviewBusy,
      onClick: () => runReview("egm"),
    },
    {
      key: "revise",
      icon: <Wrench size={14} />,
      label: t("reqChat.reviseByVerdict"),
      disabled: busy || !latestDoneReview,
      onClick: () => latestDoneReview && send(t("reqChat.revisePrompt"), "resolve", latestDoneReview.id),
    },
    {
      key: "reports",
      icon: <FileText size={14} />,
      label: `${t("reqChat.reports")}${reviews.length ? ` (${reviews.length})` : ""}`,
      dot: reviews.some((r) => r.status === "done" && r.blockers > 0),
      onClick: () => setReviewOpen(true),
    },
  ];
  // "/" 快捷指令：只留 EGM 四件事（这个对话只做需求/方案/技术方案讨论与评审），
  // 执行的是与下拉菜单同一批 handler；只在 plan 模式、空闲时可用
  const slashDefs = [
    {
      key: "brainstorm",
      icon: <Lightbulb size={14} />,
      label: t("reqChat.brainstorm"),
      ok: !busy,
      run: () => send(t("reqChat.brainstormPrompt"), "brainstorm"),
    },
    {
      key: "draft",
      icon: <Pencil size={14} />,
      label: t("reqChat.draft"),
      ok: !busy,
      run: () => send(t("reqChat.draftPrompt"), "draft"),
    },
    {
      key: "review",
      icon: <ClipboardCheck size={14} />,
      label: t("reqChat.startReview"),
      ok: !!planVers.length && !reviewBusy,
      run: () => runReview("light"),
    },
    {
      key: "review-egm",
      icon: <ClipboardCheck size={14} />,
      label: t("reqChat.startReviewEgm"),
      ok: !!planVers.length && !reviewBusy,
      run: () => runReview("egm"),
    },
    {
      key: "revise",
      icon: <Wrench size={14} />,
      label: t("reqChat.reviseByVerdict"),
      ok: !!latestDoneReview,
      run: () => latestDoneReview && send(t("reqChat.revisePrompt"), "resolve", latestDoneReview.id),
    },
  ];
  const slashReady = writable && chatMode === "plan" && !busy && !streaming && !reviewRunning;
  const slashItems =
    slashReady && slash !== null
      ? slashDefs
          .filter(
            (d) =>
              d.ok &&
              (!slash ||
                d.key.includes(slash.toLowerCase()) ||
                d.label.toLowerCase().includes(slash.toLowerCase())),
          )
          .map((d) => ({ value: d.key, label: d.label, icon: d.icon }))
      : [];
  const runSlash = (key: string) => {
    setSlash(null);
    setInput("");
    slashDefs.find((d) => d.key === key)?.run();
  };
  // 上下文环：input 不含缓存部分，四项相加才是实际占用的上下文
  const ctxUsed = ctxUsage
    ? ctxUsage.input + ctxUsage.cache_read + ctxUsage.cache_create + ctxUsage.output
    : 0;
  const ctxPct = ctxUsage?.window ? Math.min(100, Math.round((ctxUsed / ctxUsage.window) * 100)) : 0;
  // 采用回调按当前阶段固定引用；流式/实时事件期间不变，历史消息的 memo 才不失效
  const msgOnAdopt = writable && chatMode === "plan" ? adoptPlanStable : undefined;
  const msgOnAdoptDoc = writable && chatMode === "requirement" ? adoptDocStable : undefined;

  const showAgentBoard =
    chatable &&
    liveEvts.length > 0 &&
    (agentRows.length > 1 || agentRows[0]?.state === "wait" || agentRows[0]?.state === "block");

  const previewDoc = preview?.type === "doc" ? preview.data : null;

  // 注入 AI 上下文的文件卡片：定稿文档（无定稿取最新版）+ 最新方案快照
  const ctxDoc = docs.find((d) => d.is_final) || docs[docs.length - 1];
  const ctxPlan = planVers[planVers.length - 1];

  // ---- 分隔条拖拽：右侧文档栏取 px 宽度，主区吃掉剩余空间 ----
  const dockMax = () => {
    const shellW = shellRef.current?.clientWidth ?? 0;
    return Math.max(DOCK_MIN, shellW - MAIN_MIN - SPLIT_W);
  };
  const splitDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    const el = e.currentTarget.nextElementSibling as HTMLElement | null;
    // 窗口缩小后 CSS 会把文档栏压到比 dockW 更窄，先以实际宽度对齐，避免拖一下跳一截
    const w = Math.round(el?.getBoundingClientRect().width || dockW);
    setDockW(w);
    dragRef.current = { x: e.clientX, w, max: dockMax() };
    setDragging(true);
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // 合成事件没有活动指针可捕获；真实拖拽不会走到这里
    }
  };
  const splitMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    if (!d) return;
    setDockW(Math.min(d.max, Math.max(DOCK_MIN, d.w - (e.clientX - d.x))));
  };
  const splitUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragRef.current) return;
    dragRef.current = null;
    setDragging(false);
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
  };

  return (
    <div className="req-page">
      <div className="rc-shell" ref={shellRef}>
      <main className="rc-main page-card">
        <div className="rc-main-head">
          <div className="rc-main-title">
            <span>{t("reqChat.convTitle")}</span>
            <span className="mono" style={{ fontSize: 13, color: "var(--muted)" }}>
              {req.code}
            </span>
            <Badge tone={st?.[0] ?? "neutral"}>{st ? t(st[1]) : req.status}</Badge>
          </div>
          <div className="ml-auto flex items-center gap-3 text-[13px]">
            <Link to="/reqs" className="text-primary hover:underline">
              {t("reqChat.backToPool")}
            </Link>
            <Button
              size="icon"
              variant="ghost"
              className="rounded-lg"
              aria-label={t(dockOpen ? "reqChat.dockCollapse" : "reqChat.dockExpand")}
              title={t(dockOpen ? "reqChat.dockCollapse" : "reqChat.dockExpand")}
              onClick={() => setDockOpen((v) => !v)}
            >
              {dockOpen ? <PanelRightClose size={16} /> : <PanelRightOpen size={16} />}
            </Button>
          </div>
          <div className="rc-main-sub">{req.title}</div>
        </div>

        {loadErr && (
          <div className="rc-error" role="alert">
            <span>{loadErr}</span>
            <button type="button" onClick={() => { setLoadErr(""); reload(); }}>
              {t("common.retry")}
            </button>
          </div>
        )}

        <details className="panel rc-info-strip">
            <summary>
              {t("reqChat.reqInfo")}
              {canEditInfo && !infoEdit && (
                <button
                  type="button"
                  className="ml-auto inline-flex items-center gap-1 text-xs font-normal text-primary hover:underline"
                  title={t("reqChat.editInfo")}
                  onClick={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    (e.currentTarget.closest("details") as HTMLDetailsElement | null)?.setAttribute("open", "");
                    startEditInfo();
                  }}
                >
                  <Pencil size={13} />
                  {t("common.edit")}
                </button>
              )}
            </summary>
            {infoEdit ? (
              <div className="flex flex-col gap-3">
                <Input
                  label={t("reqChat.fTitle")}
                  value={infoTitle}
                  onChange={setInfoTitle}
                  classNames={{ field: "rounded-lg" }}
                />
                <Textarea label={t("reqChat.fDesc")} rows={3} value={infoDesc} onChange={setInfoDesc} />
                <div className="flex flex-col gap-1.5">
                  <span className="px-1 text-sm font-medium text-foreground">{t("reqChat.fProject")}</span>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="inline-flex items-center gap-1 rounded-full border border-primary/40 bg-primary/5 px-2 py-0.5 text-[11.5px]">
                      {mainSystemName}
                      <span className="text-primary">{t("reqChat.repoMain")}</span>
                    </span>
                    {linkedOptions.map((s) => {
                      const on = infoSystemIds.includes(s.id);
                      return (
                        <button
                          key={s.id}
                          type="button"
                          onClick={() =>
                            setInfoSystemIds((cur) =>
                              cur.includes(s.id) ? cur.filter((x) => x !== s.id) : [...cur, s.id],
                            )
                          }
                          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11.5px] transition-colors ${
                            on
                              ? "border-primary bg-primary/10 text-primary"
                              : "border-border bg-card text-muted-foreground hover:border-primary/50"
                          }`}
                        >
                          {s.name}
                          {on && <Check size={12} />}
                        </button>
                      );
                    })}
                    {linkedOptions.length === 0 && (
                      <span className="text-xs text-muted-foreground">{t("reqChat.infoNoLinked")}</span>
                    )}
                  </div>
                </div>
                <div className="flex justify-end gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    className="rounded-lg"
                    disabled={infoSaving}
                    onClick={() => setInfoEdit(false)}
                  >
                    {t("common.cancel")}
                  </Button>
                  <Button
                    size="sm"
                    className="rounded-lg"
                    disabled={infoSaving || !infoTitle.trim()}
                    onClick={() => void saveInfo()}
                  >
                    {infoSaving ? t("common.saving") : t("common.save")}
                  </Button>
                </div>
              </div>
            ) : (
              <dl className="rc-desc">
                <div><dt>{t("reqChat.fDesc")}</dt><dd>{req.description || "—"}</dd></div>
                <div>
                  <dt>{t("reqChat.fType")}</dt>
                  <dd>{req.req_type === "bug" ? t("requirements.typeBug") : t("requirements.typeRequirement")}</dd>
                </div>
                <div>
                  <dt>{t("reqChat.fProject")}</dt>
                  <dd className="flex flex-wrap items-center gap-1">
                    {reqSystems.map((s) => (
                      <span
                        key={s.id}
                        className="inline-flex items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-[11.5px]"
                      >
                        {s.name}
                        {s.id === req.system_id && (
                          <span className="text-primary">{t("reqChat.repoMain")}</span>
                        )}
                      </span>
                    ))}
                  </dd>
                </div>
                <div><dt>{t("reqChat.fClaimant")}</dt><dd>{req.claimant_name || "—"}</dd></div>
                <div><dt>{t("reqChat.fProposer")}</dt><dd>{req.proposer_name || "—"}</dd></div>
                <div>
                  <dt>{t("reqChat.fCreated")}</dt>
                  <dd><span className="mono">{(req.created_at || "").slice(0, 19)}</span></dd>
                </div>
              </dl>
            )}
          </details>

        <div className="rc-main-body">
          <div className="rc-grid">
            {/* 主区：AI 对话（页面主体）；文档预览在右侧停靠栏 */}
            <div className="rc-chatcol">
          <div className="rc-dock-head">
            <span className="rc-dock-title">
              <Bot size={15} className="text-primary" />
              {t("reqChat.aiChat")}
            </span>
            {availableModes.length > 0 && (
              // 需求/方案是两个独立会话，可切换回看；当前阶段不允许的模式置灰
              <div className="rc-mode-seg">
                {(req.req_type === "bug"
                  ? [["plan", t("reqChat.tabPlan")] as const]
                  : [
                      ["requirement", t("reqChat.tabReq")] as const,
                      ["plan", t("reqChat.tabPlan")] as const,
                    ]
                ).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={chatMode === value ? "on" : ""}
                    disabled={!availableModes.includes(value)}
                    onClick={() => switchMode(value)}
                  >
                    {value === "plan" ? <ClipboardCheck size={12} /> : <PenLine size={12} />}
                    {label}
                  </button>
                ))}
              </div>
            )}
            {(busy || streaming) && <i className="sess-live" />}
            {writable && (
              <Button
                size="icon"
                variant="ghost"
                className="ml-auto rounded-lg"
                aria-label={t("reqChat.clearSession")}
                title={t("reqChat.clearSession")}
                onClick={async () => {
                  const ok = await confirm({
                    title: t("reqChat.clearConfirm"),
                    description: t("reqChat.clearDesc"),
                    confirmText: t("reqChat.clear"),
                    cancelText: t("reqChat.cancel"),
                  });
                  if (ok) clearSession();
                }}
              >
                <Eraser size={14} />
              </Button>
            )}
          </div>
        <div className="chat-box">
          <span className="chat-glow" aria-hidden />
          {(ctxDoc || ctxPlan) && req.status !== "pool" && (
            <div className="rc-filecards">
              <span className="rc-filecards-label">{t("reqChat.introduced")}</span>
              {ctxDoc && (
                <FileChip
                  name={ctxDoc.filename}
                  description={`v${ctxDoc.version}${ctxDoc.is_final ? ` · ${t("reqChat.finalMark")}` : ""}`}
                  onClick={() => setPreview({ type: "doc", data: ctxDoc })}
                />
              )}
              {ctxPlan && (
                <FileChip
                  name={t("reqChat.planFileName", { version: ctxPlan.version })}
                  description={ctxPlan.is_final ? t("reqChat.finalMark") : t("reqChat.snapshot")}
                  onClick={() => setPreview({ type: "plan", data: ctxPlan })}
                />
              )}
            </div>
          )}
          {showAgentBoard && (
            <AgentBoard
              rows={agentRows}
              evts={liveEvts}
              live={liveTurn}
              // 评审是独立任务：它跑着的时候发言会开一条并行 plan 轮，事件会混在一起
              onAnswer={
                writable && !busy && !streaming && !reviewRunning ? (text) => send(text) : undefined
              }
            />
          )}
          {req.status === "pool" ? (
            <div className="chat-empty">
              <h5 className="rc-empty-title">{req.title}</h5>
              <div className="muted">{t("reqChat.claimToChat")}</div>
              {req.can_claim ? (
                <Button
                  className="rounded-lg"
                  onClick={async () => {
                    try {
                      await api(`/api/requirements/${reqId}/claim`, { method: "POST" });
                      reload();
                    } catch (e: any) {
                      toast.error(e.message);
                    }
                  }}
                >
                  {t("reqChat.claimReq")}
                </Button>
              ) : (
                <div className="muted">{claimHint}</div>
              )}
            </div>
          ) : chatable ? (
            <>
              {msgs.length === 0 && !busy && !streaming && (
                writable ? (
                  <div className="rc-examples">
                    <div className="rc-examples-title">{t("reqChat.tryThese")}</div>
                    <div className="rc-example-grid">
                      {examples.map((e, i) => {
                        const Icon = [Target, ListChecks, FileText][i] ?? Lightbulb;
                        return (
                          <button key={i} type="button" className="rc-example" onClick={() => send(e)}>
                            <span className="rc-example-icon">
                              <Icon size={14} />
                            </span>
                            <span className="rc-example-row">{e}</span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                ) : (
                  <div className="chat-empty">
                    <div className="muted">{t("reqChat.noMessages")}</div>
                  </div>
                )
              )}
              {(msgs.length > 0 || busy || streaming) && (
                <div className="rc-msgs" ref={msgsRef} onScroll={onMsgsScroll}>
                  <MsgList
                    msgs={msgs}
                    askId={lastAskId}
                    canPick={writable && !busy && !streaming}
                    onPick={pickStable}
                    onAdopt={msgOnAdopt}
                    onAdoptDoc={msgOnAdoptDoc}
                    me={me}
                  />
                  {/* 本轮直播：等待首字节 / 流式回答 / 实时思考链同处一个气泡，
                      答案直接长在链下面；plan_done 后清空实时态，改由落库事件回放 */}
                  {(busy || streaming || liveEvts.length > 0 || subs.length > 0) && (
                    <MsgShell role="assistant" me={me}>
                      {(liveEvts.length > 0 || subs.length > 0) && (
                        <TurnChain
                          evts={liveEvts}
                          prefix="live"
                          live={liveTurn}
                          subs={subs}
                          thinkTokens={thinkTokens}
                        />
                      )}
                      {streaming ? (
                        <AssistantBody
                          text={streaming}
                          onAdopt={msgOnAdopt}
                          onAdoptDoc={msgOnAdoptDoc}
                        />
                      ) : (
                        busy && <LoadingWait />
                      )}
                    </MsgShell>
                  )}
                </div>
              )}
              {err && (
                <div className="rc-error" role="alert">
                  <span>{err}</span>
                  <button type="button" aria-label={t("common.close")} onClick={() => setErr("")}>
                    <X size={14} />
                  </button>
                </div>
              )}
              {ask && (
                <div className="rc-ask">
                  <div className="rc-ask-title">{ask.title}</div>
                  {ask.options.map((o, i) => (
                    <button
                      key={i}
                      className="rc-ask-opt"
                      onClick={() => {
                        setAsk(null);
                        o.run();
                      }}
                    >
                      <span className="rc-ask-num">{i + 1}</span>
                      <span className="rc-ask-label">{o.label}</span>
                      {o.desc && <span className="rc-ask-desc">{o.desc}</span>}
                    </button>
                  ))}
                </div>
              )}
              {writable ? (
<div className="rc-composer">
              {slash !== null && slashItems.length > 0 && (
                <div className="rc-slash">
                  {slashItems.map((it) => (
                    <button
                      key={it.value}
                      type="button"
                      className="rc-slash-item"
                      onClick={() => runSlash(it.value)}
                    >
                      {it.icon}
                      {it.label}
                    </button>
                  ))}
                </div>
              )}
              {files.length > 0 && (
                <div className="rc-attach-row">
                  {files.map((f) => (
                    <span className="rc-attach-chip" key={f.uid}>
                      <Paperclip size={12} />
                      <span title={f.name}>{f.name}</span>
                      <button
                        type="button"
                        aria-label={t("common.delete")}
                        onClick={() => setFiles((prev) => prev.filter((x) => x.uid !== f.uid))}
                      >
                        <X size={12} />
                      </button>
                    </span>
                  ))}
                </div>
              )}
              {hostAsk && writable && chatMode === "plan" && (
                <div className="rc-host-tip">
                  <EgmMark size={12} />
                  <span>{t("reqChat.hostPhase2")}</span>
                  <button type="button" onClick={() => setHostAsk(false)}>
                    {t("common.cancel")}
                  </button>
                </div>
              )}
              <textarea
                className="rc-composer-input"
                rows={3}
                value={input}
                placeholder={
                  chatMode === "requirement"
                    ? t("reqChat.placeholderReq")
                    : t("reqChat.placeholderPlan")
                }
                onChange={(e) => {
                  const v = e.target.value;
                  setInput(v);
                  // 开头或空白后的 "/" 唤起快捷指令；只取到下一个空白为止
                  const m = /(?:^|\s)\/(\S*)$/.exec(v);
                  setSlash(m ? m[1] : null);
                }}
                onFocus={() => setBallBase("16")} // 专注
                onBlur={() => !busyRef.current && setBallBase("35")}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    setSlash(null);
                    return;
                  }
                  if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
                  e.preventDefault();
                  // 面板打开时回车选中首项：列表随输入过滤，首项即键盘默认高亮项
                  if (slash !== null && slashItems.length) {
                    runSlash(slashItems[0].value);
                    return;
                  }
                  if (!input.trim() || busy) return;
                  send(input);
                  setInput("");
                  setSlash(null);
                }}
                onPaste={(e) => {
                  if (e.clipboardData.files.length) {
                    e.preventDefault();
                    addFiles(e.clipboardData.files);
                  }
                }}
              />
              <div className="rc-composer-tools">
                <input
                  ref={attRef}
                  type="file"
                  hidden
                  multiple
                  accept="image/*,.md,.markdown,.txt,.docx,.pdf,.log,.json,.csv,.xls,.xlsx,.zip"
                  onChange={(e) => {
                    if (e.target.files) addFiles(e.target.files);
                    e.target.value = "";
                  }}
                />
                <button
                  type="button"
                  className="rc-tool-btn"
                  title={t("reqChat.attach")}
                  aria-label={t("reqChat.attach")}
                  disabled={busy}
                  onClick={() => attRef.current?.click()}
                >
                  <Paperclip size={14} />
                </button>
                {amOn && (
                  <Popover trigger="hover" side="top" align="start" sideOffset={8}>
                    <PopoverTrigger>
                      <button type="button" className={`rc-tool-btn${teamId || agentId ? " on" : ""}`}>
                        <Users size={14} />
                        <span>{agentName || teamName || t("reqChat.assets")}</span>
                      </button>
                    </PopoverTrigger>
                    <PopoverContent className="w-[280px] p-3">
                      <div className="rc-assets" ref={assetsRef}>
                        <AmSelect
                          kind="team"
                          size="small"
                          style={{ width: 240 }}
                          prefix={<Building2 size={14} />}
                          value={teamId}
                          onLabelChange={setTeamName}
                          onChange={(v) => {
                            setTeamId(v ?? null);
                            setAgentId(null); // 专家属于团队：换团队后旧专家不再适用
                          }}
                          placeholder={t("reqChat.teamDefault")}
                        />
                        <AmSelect
                          kind="agent"
                          size="small"
                          teamId={teamId ?? undefined}
                          style={{ width: 240 }}
                          prefix={<Bot size={14} />}
                          value={agentId}
                          onLabelChange={setAgentName}
                          onChange={(v) => setAgentId(v ?? null)}
                          placeholder={t("reqChat.agentDefault")}
                        />
                        <div className="rc-assets-tip">{t("reqChat.senderTip")}</div>
                      </div>
                    </PopoverContent>
                  </Popover>
                )}
                <Popover trigger="hover" side="top" align="start" sideOffset={8}>
                  <PopoverTrigger>
                    <button
                      type="button"
                      className={`rc-tool-btn${effortMode !== "follow" ? " on" : ""}`}
                      title={t("reqChat.effortMode")}
                    >
                      <Brain size={14} />
                      <span>{t(`reqChat.effort.${effortMode}.label`)}</span>
                    </button>
                  </PopoverTrigger>
                  <PopoverContent className="p-1.5">
                    <div className="rc-egm-menu rc-perm-menu">
                      {EFFORTS.map((m) => (
                        <button
                          key={m}
                          type="button"
                          className={effortMode === m ? "on" : ""}
                          onClick={() => {
                            setEffortMode(m);
                            localStorage.setItem("vega.effort", m);
                          }}
                        >
                          <b>{t(`reqChat.effort.${m}.label`)}</b>
                          <em>{t(`reqChat.effort.${m}.desc`)}</em>
                        </button>
                      ))}
                    </div>
                  </PopoverContent>
                </Popover>
                <Popover trigger="hover" side="top" align="start" sideOffset={8}>
                  <PopoverTrigger>
                    <button
                      type="button"
                      className={`rc-tool-btn${permMode !== "default" ? " on" : ""}`}
                      title={t("reqChat.permMode")}
                    >
                      <ShieldCheck size={14} />
                      <span>{t(`reqChat.perm.${permMode}.label`)}</span>
                    </button>
                  </PopoverTrigger>
                  <PopoverContent className="p-1.5">
                    <div className="rc-egm-menu rc-perm-menu">
                      {PERM_MODES.map((m) => (
                        <button
                          key={m}
                          type="button"
                          className={permMode === m ? "on" : ""}
                          onClick={() => {
                            setPermMode(m);
                            localStorage.setItem("vega.permMode", m);
                          }}
                        >
                          <b>{t(`reqChat.perm.${m}.label`)}</b>
                          <em>{t(`reqChat.perm.${m}.desc`)}</em>
                        </button>
                      ))}
                    </div>
                  </PopoverContent>
                </Popover>
                {chatMode === "plan" && (
                  <Popover trigger="hover" side="top" align="start" sideOffset={8}>
                    <PopoverTrigger>
                      <button type="button" className="rc-tool-btn">
                        <EgmMark />
                        <span>{t("reqChat.egm")}</span>
                      </button>
                    </PopoverTrigger>
                    <PopoverContent className="p-1.5">
                      <div className="rc-egm-menu">
                        {egmMenu.map((it, i) =>
                          it.divider ? (
                            <hr key={`${it.key}-${i}`} />
                          ) : (
                            <button key={`${it.key}-${i}`} type="button" disabled={it.disabled} onClick={it.onClick}>
                              {it.icon}
                              {it.label}
                              {it.dot && <span className="rc-egm-dot" />}
                            </button>
                          ),
                        )}
                      </div>
                    </PopoverContent>
                  </Popover>
                )}
                {/* 上下文环放在输入框内部右下角：发送按钮旁 */}
                <div className="rc-ctx-row">
                  <Popover trigger="hover" side="top" align="end" sideOffset={8}>
                    <PopoverTrigger>
                      <button type="button" className="rc-ctx-ring" aria-label={t("reqChat.context")}>
                        <svg width={22} height={22} viewBox="0 0 22 22" aria-hidden="true">
                          <circle cx={11} cy={11} r={8.5} fill="none" stroke="var(--line)" strokeWidth={3} />
                          <circle
                            cx={11}
                            cy={11}
                            r={8.5}
                            fill="none"
                            stroke={
                              ctxPct >= 85 ? "var(--danger)" : ctxPct >= 60 ? "var(--warning)" : "var(--primary)"
                            }
                            strokeWidth={3}
                            strokeLinecap="round"
                            pathLength={100}
                            strokeDasharray={`${ctxPct} ${100 - ctxPct}`}
                            transform="rotate(-90 11 11)"
                          />
                        </svg>
                      </button>
                    </PopoverTrigger>
                    <PopoverContent className="w-[280px] p-3">
                      <div className="rc-ctx-pop">
                        <div className="rc-ctx-title">{t("reqChat.context")}</div>
                        {ctxUsage ? (
                          <>
                            <div>
                              {t("reqChat.contextUsed", {
                                used: fmtTok(ctxUsed),
                                total: fmtTok(ctxUsage.window),
                                pct: ctxPct,
                              })}
                            </div>
                            <div className="rc-ctx-sub">
                              {t("reqChat.contextBreakdown", {
                                input: fmtTok(ctxUsage.input),
                                read: fmtTok(ctxUsage.cache_read),
                                write: fmtTok(ctxUsage.cache_create),
                                output: fmtTok(ctxUsage.output),
                              })}
                            </div>
                          </>
                        ) : (
                          <div className="rc-ctx-sub">{t("reqChat.contextNone")}</div>
                        )}
                      </div>
                    </PopoverContent>
                  </Popover>
                  {ctxUsage && <span className="rc-ctx-pct">{ctxPct}%</span>}
                </div>
                {busy ? (
                  <button
                    type="button"
                    className="rc-send stop"
                    onClick={stop}
                    title={t("reqChat.stop")}
                    aria-label={t("reqChat.stop")}
                  >
                    <CircleStop size={16} />
                  </button>
                ) : (
                  <button
                    type="button"
                    className="rc-send"
                    disabled={!input.trim()}
                    onClick={() => {
                      send(input);
                      setInput("");
                      setSlash(null);
                    }}
                    title={t("reqChat.send")}
                    aria-label={t("reqChat.send")}
                  >
                    <ArrowUp size={16} />
                  </button>
                )}
              </div>
            </div>
              ) : (
                // 已定稿后的需求会话或非认领人只读查看：保留历史，不提供输入框
                <div className="rc-readonly-banner">
                  <div className="muted">
                    {canChat ? t("reqChat.reqReadonlyNote") : t("reqChat.onlyClaimantChat")}
                  </div>
                </div>
              )}
            </>
          ) : (
            <>
              <div className="rc-readonly-banner">
                <div className="rc-empty-title">{t("reqChat.finalizedBanner")}</div>
                <div className="muted">{t("reqChat.finalizedBannerDesc")}</div>
              </div>
              {msgs.length > 0 ? (
                <div className="rc-msgs" ref={msgsRef} onScroll={onMsgsScroll}>
                  <MsgList
                    msgs={msgs}
                    canPick={false}
                    onPick={pickStable}
                    me={me}
                  />
                </div>
              ) : (
                chatMode && (
                  <div className="chat-empty">
                    <div className="muted">{t("reqChat.noMessages")}</div>
                  </div>
                )
              )}
            </>
          )}
        </div>
            </div>
          </div>
        </div>
      </main>

      {dockOpen && (
        <>
      <div
        className={`rc-split${dragging ? " on" : ""}`}
        role="separator"
          aria-orientation="vertical"
          aria-label={t("reqChat.resizeAria")}
          aria-valuenow={Math.round(dockW)}
          aria-valuemin={DOCK_MIN}
          tabIndex={0}
          title={t("reqChat.resizeTitle")}
          onPointerDown={splitDown}
          onPointerMove={splitMove}
          onPointerUp={splitUp}
          onPointerCancel={splitUp}
          onDoubleClick={() => setDockW(DOCK_DEFAULT)}
          onKeyDown={(e) => {
            if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
            e.preventDefault();
            const step = e.key === "ArrowLeft" ? 32 : -32;
            setDockW((w) => Math.min(dockMax(), Math.max(DOCK_MIN, w + step)));
          }}
        />
      <aside
        className="rc-dock rc-docdock"
        style={{ flex: `0 0 clamp(${DOCK_MIN}px, ${dockW}px, calc(100% - ${MAIN_MIN + SPLIT_W}px))` }}
      >
              {(req.req_type !== "bug" || planVers.length > 0) && (
              <div className="panel rc-files">
                {req.req_type !== "bug" && (
                  <>
                    <h4>
                      {t("reqChat.docSection")}{" "}
                      {!planFinal && canChat && (
                        <label className="inline-flex cursor-pointer items-center gap-1 text-xs font-normal text-primary hover:underline">
                          <Inbox size={14} />
                          {t("reqChat.upload")}
                          <input type="file" className="hidden" onChange={uploadDoc} />
                        </label>
                      )}
                    </h4>
                    {docs.length === 0 && (
                      <span className="muted text-xs">{t("reqChat.noDocs")}</span>
                    )}
                    {docs.map((d) => (
                      <div
                        key={d.id}
                        className={`rc-file${previewDoc?.id === d.id ? " on" : ""}`}
                        onClick={() => setPreview({ type: "doc", data: d })}
                        title={t("reqChat.clickPreview")}
                      >
                        <span className="rc-file-name">{d.is_final && <span className="ver-final">🎯 </span>}{d.filename}</span>
                        <span className="rc-file-ver">v{d.version}</span>
                        {canDeleteDoc && (
                          <button
                            type="button"
                            className="shrink-0 rounded p-0.5 text-muted-foreground transition-colors hover:text-destructive"
                            title={t("reqChat.deleteDoc")}
                            aria-label={t("reqChat.deleteDoc")}
                            onClick={(e) => {
                              e.stopPropagation();
                              void deleteDoc(d);
                            }}
                          >
                            <Trash2 size={13} />
                          </button>
                        )}
                      </div>
                    ))}
                  </>
                )}
                {planVers.length > 0 && (
                  <>
                    <h4 style={{ marginTop: 12 }}>{t("reqChat.planVersions")}</h4>
                    {planVers.map((v) => (
                      <div
                        key={v.id}
                        className={`rc-file${previewPlan?.id === v.id ? " on" : ""}`}
                        onClick={() => setPreview({ type: "plan", data: v })}
                        title={t("reqChat.clickPreview")}
                      >
                        <span className="rc-file-name">{v.is_final && <span className="ver-final">🎯 </span>}{t("reqChat.planSnapshot")}</span>
                        <span className="rc-file-ver">v{v.version} · {(v.created_at || "").slice(5, 10)}</span>
                      </div>
                    ))}
                  </>
                )}
              </div>
              )}

            <div className={`rc-preview${previewFull ? " full" : ""}`}>
              {previewDoc ? (
                <>
                  <div className="rc-preview-head">
                    <span className="rc-preview-title">
                      📄 {previewDoc.filename}
                      <Badge className="ml-2">v{previewDoc.version}</Badge>
                      {previewDoc.is_final && <Badge tone="success">{t("reqChat.finalTag")}</Badge>}
                    </span>
                    <div className="rc-preview-actions">
                      {!previewDoc.is_final && !planFinal && canChat && (
                        <Button size="sm" className="rounded-lg" onClick={() => finalizeDoc(previewDoc)}>
                          {t("reqChat.setFinal")}
                        </Button>
                      )}
                      {previewDoc.is_final && !planFinal && canChat && (
                        <Button
                          size="sm"
                          variant="outline"
                          className="rounded-lg"
                          onClick={async () => {
                            const ok = await confirm({
                              title: t("reqChat.unfinalizeConfirm"),
                              confirmText: t("reqChat.unfinalize"),
                            });
                            if (ok) unfinalizeDoc(previewDoc);
                          }}
                        >
                          {t("reqChat.unfinalize")}
                        </Button>
                      )}
                      {canDeleteDoc && (
                        <Button
                          size="sm"
                          variant="outline"
                          className="rounded-lg text-destructive"
                          onClick={() => void deleteDoc(previewDoc)}
                        >
                          <Trash2 size={14} />
                          {t("reqChat.deleteDoc")}
                        </Button>
                      )}
                      <button
                        type="button"
                        className="rc-preview-full"
                        title={previewFull ? t("reqChat.previewExitFull") : t("reqChat.previewFull")}
                        onClick={() => setPreviewFull(!previewFull)}
                      >
                        {previewFull ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
                      </button>
                    </div>
                  </div>
                  <div className="rc-preview-body">
                    <DocPreview reqId={reqId} doc={previewDoc} />
                  </div>
                </>
              ) : previewPlan ? (
                <>
                  <div className="rc-preview-head">
                    <span className="rc-preview-title">
                      📋 {t("reqChat.planSnapshot")}
                      <Badge className="ml-2">v{previewPlan.version}</Badge>
                      {previewPlan.is_final && <Badge tone="success">{t("reqChat.finalTag")}</Badge>}
                    </span>
                    <div className="rc-preview-actions">
                      {canChat && sendMode === "plan" && !previewPlan.is_final && previewFinalizeHint && (
                        <span className="rc-finalize-hint" title={previewFinalizeHint}>
                          {previewFinalizeHint}
                        </span>
                      )}
                      {canChat && sendMode === "plan" && !previewPlan.is_final && (
                        <Button
                          size="sm"
                          className="rounded-lg"
                          disabled={!!previewFinalizeBlock || reviewBusy}
                          title={previewFinalizeHint || undefined}
                          onClick={() => finalizePlan(previewPlan)}
                        >
                          {t("reqChat.finalizePlanBtn")}
                        </Button>
                      )}
                      <button
                        type="button"
                        className="rc-preview-full"
                        title={previewFull ? t("reqChat.previewExitFull") : t("reqChat.previewFull")}
                        onClick={() => setPreviewFull(!previewFull)}
                      >
                        {previewFull ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
                      </button>
                    </div>
                  </div>
                  {(planAnchors.length > 0 ||
                    uncovered.length > 0 ||
                    noChangeSystems.length > 0 ||
                    (canChat && sendMode === "plan" && !previewPlan.is_final)) && (
                    // 仓锚点：方案二级标题即仓章节，点了滚到对应段落
                    <div className="flex flex-wrap items-center gap-1.5 border-b border-border px-3 py-2">
                      {planAnchors.map((h, i) => (
                        <button
                          key={`${i}-${h}`}
                          type="button"
                          onClick={() => {
                            const heads = planBodyRef.current?.querySelectorAll("h2");
                            heads?.[i]?.scrollIntoView({ behavior: "smooth", block: "start" });
                          }}
                          className="max-w-[180px] truncate rounded-full border border-border bg-card px-2.5 py-1 text-[11.5px] text-muted-foreground transition-colors hover:border-primary/40 hover:text-foreground"
                        >
                          {h}
                        </button>
                      ))}
                      {uncovered.map((s) => (
                        <Badge key={s.id} tone="warning">
                          {s.name} · {t("reqChat.planNotCovered")}
                        </Badge>
                      ))}
                      {noChangeSystems.map((s) => (
                        <Badge key={s.id} tone="neutral">
                          {s.name} · {t("reqChat.planNoChange")}
                        </Badge>
                      ))}
                      {canChat && sendMode === "plan" && !previewPlan.is_final && (
                        <span className="ml-auto text-[11.5px] text-muted-foreground">
                          {taskSystemCount > 0
                            ? t("reqChat.tasksToCreate", { n: taskSystemCount })
                            : t("reqChat.planAllNoChange")}
                        </span>
                      )}
                    </div>
                  )}
                  <div className="rc-plan-review">
                    <div className="rc-plan-review-head">
                      <span className="rc-plan-review-title">
                        <ClipboardCheck size={13} aria-hidden />
                        {t("reqChat.planReviewCard")}
                      </span>
                      {previewReview ? (
                        <>
                          <Badge tone={REVIEW_ST[previewReview.status]?.tone ?? "neutral"}>
                            {REVIEW_ST[previewReview.status]
                              ? t(REVIEW_ST[previewReview.status].text)
                              : previewReview.status}
                          </Badge>
                          {!!previewReview.blockers && (
                            <Badge tone="danger">
                              {t("reqChat.blockersTag", { n: previewReview.blockers })}
                            </Badge>
                          )}
                          <Badge tone={reviewModeOf(previewReview) === "egm" ? "violet" : "neutral"}>
                            {t(reviewModeKey(previewReview))}
                          </Badge>
                          {previewReview.created_at && (
                            <span className="rc-plan-review-meta">
                              {fmtQaTime(previewReview.created_at)}
                            </span>
                          )}
                          {previewReview.status === "running" && (
                            <span className="rc-plan-review-meta">
                              {t(reviewPhaseKey(previewReview))}
                              {reviewElapsedSec(previewReview) != null
                                ? ` · ${t("reqChat.reviewElapsedDur", {
                                    dur: fmtDuration(reviewElapsedSec(previewReview)),
                                  })}`
                                : ""}
                              {previewReview.progress?.last_activity_at
                                ? ` · ${t("reqChat.reviewLastActivity", {
                                    time: fmtQaTime(previewReview.progress.last_activity_at),
                                  })}`
                                : ""}
                            </span>
                          )}
                        </>
                      ) : (
                        <span className="rc-plan-review-meta">{t("reqChat.planReviewNone")}</span>
                      )}
                      <button
                        type="button"
                        className="rc-plan-review-link"
                        onClick={() => setReviewOpen(true)}
                      >
                        {t("reqChat.planReviewViewReport")}
                      </button>
                    </div>
                    {previewReview?.status === "running" && (
                      <div className="rc-plan-review-body muted">
                        {previewReview.progress?.stalled
                          ? `${t("reqChat.reviewStalledHint", {
                              dur: fmtDuration(previewReview.progress.stalled_for_seconds),
                            })} · ${t("reqChat.reviewStalledActions")}`
                          : t("reqChat.planReviewRunningHint")}
                        {previewReview.progress?.last_event && (
                          <span className="rc-plan-review-last-event">
                            {" "}
                            · {t("reqChat.reviewLastEvent")}：
                            {reviewEventLabel(previewReview.progress.last_event)}
                            {previewReview.progress.last_event.text
                              ? ` ${String(previewReview.progress.last_event.text).slice(0, 80)}`
                              : ""}
                          </span>
                        )}
                      </div>
                    )}
                    {previewReview?.status === "done" && reviewHasBlockers(previewReview) && (
                      <div className="rc-plan-review-body">
                        <span className="rc-plan-review-blockers-title">
                          {t("reqChat.planReviewBlockerTitles")}
                        </span>
                        {previewBlockerTitles.length > 0 ? (
                          <>
                            <ul>
                              {previewBlockerTitles.map((title, i) => (
                                <li key={i}>{title}</li>
                              ))}
                            </ul>
                            {(previewReview.blockers || 0) > previewBlockerTitles.length && (
                              <span className="muted">
                                {t("reqChat.planReviewMore", {
                                  n:
                                    (previewReview.blockers || 0) -
                                    previewBlockerTitles.length,
                                })}
                              </span>
                            )}
                          </>
                        ) : (
                          <span className="muted">{t("reqChat.planReviewReportHint")}</span>
                        )}
                      </div>
                    )}
                    {previewReview?.status === "done" && !reviewHasBlockers(previewReview) && (
                      <div className="rc-plan-review-body muted">
                        {t("reqChat.planReviewPassedHint")}
                      </div>
                    )}
                    {previewReview &&
                      !["done", "running"].includes(previewReview.status) && (
                        <div className="rc-plan-review-body muted">
                          {t("reqChat.planReviewIncompleteHint")}
                        </div>
                      )}
                    {previewFinalizeHint && (
                      <div className="rc-plan-review-blocked">{previewFinalizeHint}</div>
                    )}
                  </div>
                  <div className="rc-preview-body" ref={planBodyRef} onScroll={() => setAnnoOpen(null)}>
                    {planAnno && (
                      <div className="rc-anno-bar">
                        <span style={{ fontWeight: 600 }}>
                          <EgmMark /> {t("reqChat.goldfish")}
                        </span>
                        {(["Blocker", "Major", "Nit"] as const).map((sev) => {
                          const n = (annoReview.findings as Finding[]).filter(
                            (f) => (f.severity || "Nit") === sev,
                          ).length;
                          return n ? (
                            <Badge key={sev} tone={SEV_ST[sev].tone}>
                              {SEV_ST[sev].icon} {sev} {n}
                            </Badge>
                          ) : null;
                        })}
                        {planAnno.docLevel.length > 0 && (
                          <Popover
                            trigger="click"
                            open={annoOpen === "doc"}
                            onOpenChange={(v) => setAnnoOpen(v ? "doc" : null)}
                            side="bottom"
                            align="start"
                          >
                            <PopoverTrigger>
                              <button type="button" className="text-primary">
                                {t("reqChat.docLevel", { n: planAnno.docLevel.length })}
                              </button>
                            </PopoverTrigger>
                            <PopoverContent className="w-[440px] max-w-[88vw]">
                              <div className="mb-2 text-xs font-semibold">
                                {t("reqChat.docLevelTitle", { n: planAnno.docLevel.length })}
                              </div>
                              {planAnno.docLevel.map((f, i) => (
                                <div
                                  key={i}
                                  style={{ marginBottom: i === planAnno.docLevel.length - 1 ? 0 : 12 }}
                                >
                                  <FindingCard f={f} />
                                </div>
                              ))}
                            </PopoverContent>
                          </Popover>
                        )}
                      </div>
                    )}
                    <PreviewMarkdown content={previewPlan.content} components={annoComponents} />
                  </div>
                </>
              ) : req.status === "pool" ? (
                <div className="rc-preview-empty">
                  <h5 className="rc-empty-title">{req.title}</h5>
                  <div className="muted">{req.description || t("reqChat.noDesc")}</div>
                  {req.can_claim ? (
                    <Button
                      className="rounded-lg"
                      onClick={async () => {
                        try {
                          await api(`/api/requirements/${reqId}/claim`, { method: "POST" });
                          reload();
                        } catch (e: any) {
                          toast.error(e.message);
                        }
                      }}
                    >
                      {t("reqChat.claimReq")}
                    </Button>
                  ) : (
                    <div className="muted">{claimHint}</div>
                  )}
                </div>
              ) : (
                <div className="rc-preview-empty">
                  <div className="muted">
                    {chatMode === "requirement" ? (
                      <>
                        {t("reqChat.noDocYet")}
                        <br />
                        {t("reqChat.noDocYetHint")}
                      </>
                    ) : (
                      <>
                        {t("reqChat.noPlanYet")}
                        <br />
                        {t("reqChat.noPlanYetHint")}
                      </>
                    )}
                  </div>
                </div>
              )}
            </div>
              {req.status === "online" && (
                <div className="panel rc-bug-card">
                  <div className="rc-bug-head">
                    <h4>
                      <Bug size={14} aria-hidden />
                      {t("reqChat.bugFeedback")}
                    </h4>
                    {canChat && (
                      <Button
                        size="sm"
                        variant="outline"
                        className="rounded-lg"
                        onClick={() => setBugOpen(true)}
                      >
                        {t("reqChat.bugFeedbackNew")}
                      </Button>
                    )}
                  </div>
                  {bugRounds.length > 0 ? (
                    <ul className="rc-bug-rounds">
                      {bugRounds.map((b) => {
                        const [tone, label] =
                          STATUS[b.status] ??
                          (["neutral", "requirements.status.claimed"] as [BadgeTone, MsgKey]);
                        return (
                          <li key={b.id}>
                            <Link
                              to={b.task_id ? `/tasks/${b.task_id}` : `/reqs/${b.id}`}
                              className="rc-bug-round"
                            >
                              <span className="rc-bug-round-top">
                                <span className="rc-bug-round-name">
                                  {t("reqChat.bugRoundN", { n: b.bug_round })} ·{" "}
                                  {b.plan_title || b.title}
                                </span>
                                <Badge tone={tone}>{t(label)}</Badge>
                              </span>
                              <span className="rc-bug-round-meta">
                                <span className="mono">{b.code}</span>
                                {b.created_at && <span>{fmtQaTime(b.created_at)}</span>}
                                {b.task_code && <span className="mono">{b.task_code}</span>}
                              </span>
                            </Link>
                          </li>
                        );
                      })}
                    </ul>
                  ) : (
                    <div className="muted" style={{ fontSize: 12 }}>
                      {t("reqChat.bugFeedbackEmpty")}
                    </div>
                  )}
                  <CenterMorphModal
                    open={bugOpen}
                    onOpenChange={(next) => {
                      if (!next) setBugOpen(false);
                    }}
                  >
                    <CenterMorphModalContent
                      ariaLabel={t("reqChat.bugFeedbackNew")}
                      className="max-w-[520px]"
                    >
                      <div className="p-6">
                        <h2 className="m-0 text-lg font-semibold tracking-[-0.01em] text-foreground">
                          {t("reqChat.bugFeedbackNew")}
                        </h2>
                        <div className="mt-2 text-xs text-muted-foreground">
                          {t("reqChat.bugFeedbackHint")}
                        </div>
                        <textarea
                          className="rc-bug-input mt-3"
                          rows={6}
                          value={bugText}
                          onChange={(e) => setBugText(e.target.value)}
                          placeholder={t("reqChat.bugFeedbackPlaceholder")}
                        />
                        <div className="mt-4 flex justify-end gap-2">
                          <Button
                            variant="outline"
                            size="sm"
                            className="rounded-lg"
                            onClick={() => setBugOpen(false)}
                          >
                            {t("common.cancel")}
                          </Button>
                          <Button
                            size="sm"
                            className="rounded-lg"
                            onClick={() => void submitBugFeedback()}
                            disabled={bugBusy || !bugText.trim()}
                          >
                            {t("reqChat.bugFeedbackSubmit")}
                          </Button>
                        </div>
                      </div>
                    </CenterMorphModalContent>
                  </CenterMorphModal>
                </div>
              )}
              <div className="panel rc-qa-card">
                <h4>{t("qa.req.cardTitle")}</h4>
                {qaRuns.length > 0 ? (
                  <ul className="rc-qa-runs">
                    {qaRuns.map((r) => {
                      // run 成功只代表跑完了；有用例失败时卡片上要显示失败
                      const [tone, label] =
                        r.status === "succeeded" && r.failed > 0
                          ? (["danger", "qa.status.failed"] as [BadgeTone, MsgKey])
                          : QA_RUN_ST[r.status] ?? (["neutral", "qa.status.draft"] as [BadgeTone, MsgKey]);
                      const failed = r.failed > 0 || r.status === "failed";
                      return (
                        <li key={r.run_id}>
                          <Link to={`/qa/executions/${r.batch_id}`} className="rc-qa-run">
                            <span className="rc-qa-run-top">
                              <span className="rc-qa-run-name">
                                {r.name || t("qa.req.cardTitle")}
                              </span>
                              <span className="flex items-center gap-1">
                                <TriggerBadge trigger={r.trigger || ""} />
                                <Badge tone={tone}>{t(label as MsgKey)}</Badge>
                              </span>
                            </span>
                            <span className="rc-qa-run-meta">
                              {r.total > 0 && (
                                <span className="mono">
                                  {r.passed}/{r.total}
                                </span>
                              )}
                              {r.environment_name && <span>{r.environment_name}</span>}
                              <span>{fmtQaTime(r.created_at)}</span>
                            </span>
                          </Link>
                          <div className="mt-1 flex flex-wrap items-center gap-3 pl-0.5 text-[11px]">
                            <Link to={`/qa/tasks/${r.task_id}`} className="text-primary hover:underline">
                              {t("qa.req.taskLink")}
                            </Link>
                            {failed && (
                              <>
                                <Link
                                  to={`/qa/runs/${r.run_id}/report`}
                                  className="text-primary hover:underline"
                                >
                                  {t("qa.req.report")}
                                </Link>
                                <button
                                  type="button"
                                  className="text-primary hover:underline disabled:opacity-50"
                                  disabled={qaBusy}
                                  onClick={() => void rerunQa(r.batch_id)}
                                >
                                  {t("qa.req.rerun")}
                                </button>
                              </>
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <div className="muted">{t("qa.req.none")}</div>
                )}
                {qaAi && qaAi.status === "done" && (qaAi.summary || qaAi.diagnoses.length > 0) && (
                  <div className="mt-2 rounded-lg border border-border bg-muted/40 p-2 text-[12px]">
                    <div className="mb-1 flex flex-wrap items-center gap-1.5 font-medium text-foreground">
                      {t("qa.req.aiTitle")}
                      {qaAi.verdict && (
                        <Badge
                          tone={
                            qaAi.verdict === "healthy"
                              ? "success"
                              : qaAi.verdict === "risky"
                                ? "warning"
                                : "danger"
                          }
                        >
                          {qaAi.verdict}
                        </Badge>
                      )}
                      <Link
                        to={`/qa/executions/${qaAi.batch_id}`}
                        className="ml-auto text-[11px] font-normal text-primary hover:underline"
                      >
                        {t("qa.req.detail")}
                      </Link>
                    </div>
                    {qaAi.summary && <div className="text-foreground">{qaAi.summary}</div>}
                    {qaAi.diagnoses.map((d, i) => (
                      <div key={i} className="mt-1 text-muted-foreground">
                        {d.case ? <span className="font-medium text-foreground">{d.case}：</span> : null}
                        {d.cause || d.action || ""}
                      </div>
                    ))}
                  </div>
                )}
                {qaAi && qaAi.status === "pending" && (
                  <div className="mt-2 text-[12px] text-muted-foreground">{t("qa.req.aiPending")}</div>
                )}
                <div className="rc-qa-actions">
                  <Button
                    size="sm"
                    className="rounded-lg"
                    onClick={openQa}
                    disabled={req.status !== "online" && !isAdmin()}
                  >
                    {t("qa.req.start")}
                  </Button>
                  <Link className="rc-qa-history" to={`/qa/tasks?requirement_id=${reqId}`}>
                    {t("qa.req.history")}
                  </Link>
                  <Link className="rc-qa-history" to={`/qa/executions?requirement_id=${reqId}`}>
                    {t("qa.req.executions")}
                  </Link>
                </div>
                {req.status !== "online" && (
                  <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                    {t("qa.req.notOnline")}
                  </div>
                )}
                <CenterMorphModal
                  open={qaOpen}
                  onOpenChange={(next) => {
                    if (!next) setQaOpen(false);
                  }}
                >
                  <CenterMorphModalContent ariaLabel={t("qa.req.startTitle")} className="max-w-[480px]">
                    <div className="p-6">
                      <h2 className="m-0 text-lg font-semibold tracking-[-0.01em] text-foreground">
                        {t("qa.req.startTitle")}
                      </h2>
                      <div className="mt-4">
                        <SearchSelect
                          value={qaEnv ?? null}
                          onChange={(v) => setQaEnv(v == null ? undefined : String(v))}
                          clearable
                          placeholder={t("qa.env.default")}
                          options={qaEnvs.map((e) => ({
                            value: e.name,
                            label: e.base_url ? `${e.name} · ${e.base_url}` : e.name,
                          }))}
                        />
                      </div>
                      <div className="mt-2 text-xs text-muted-foreground">{t("qa.req.startHint")}</div>
                      <div className="mt-6 flex justify-end gap-2">
                        <Button variant="outline" size="sm" className="rounded-lg" onClick={() => setQaOpen(false)}>
                          {t("common.cancel")}
                        </Button>
                        <Button size="sm" className="rounded-lg" onClick={startQa} disabled={qaBusy}>
                          {t("qa.req.start")}
                        </Button>
                      </div>
                    </div>
                  </CenterMorphModalContent>
                </CenterMorphModal>
              </div>

      </aside>
        </>
      )}
      <Drawer
        open={reviewOpen}
        onOpenChange={(open) => {
          if (!open) setReviewOpen(false);
        }}
        ariaLabel={t("reqChat.reviewDrawer")}
        className="w-[min(720px,96vw)] max-w-[96vw] p-0"
      >
        <div className="flex h-full flex-col">
          <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-3">
            <h3 className="m-0 truncate text-base font-semibold text-foreground">
              {t("reqChat.reviewDrawer")}
            </h3>
            <button
              type="button"
              aria-label={t("common.close")}
              onClick={() => setReviewOpen(false)}
              className="grid size-7 place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
            >
              <X size={16} />
            </button>
          </div>
          <div className="flex-1 overflow-y-auto px-5 py-4">
            {reviews.length === 0 ? (
              <div className="py-10 text-center text-sm text-muted-foreground">{t("reqChat.noReviews")}</div>
            ) : (
              reviews.map((r) => {
                const rst = REVIEW_ST[r.status];
                const p = r.progress || {};
                const running = r.status === "running";
                const collapsed = !!reviewCollapsed[r.id];
                const elapsed = reviewElapsedSec(r);
                const events = reviewEvents[r.id] ?? [];
                const eventsOpen = reviewEventsOpen[r.id] ?? running;
                const findingsOpen = !!reviewFindingsOpen[r.id];
                const reportOpen = reviewReportOpen[r.id] ?? true;
                const hasFindings = Array.isArray(r.findings) && r.findings.length > 0;
                const versionRunning = reviews.some(
                  (x) => x.status === "running" && x.plan_version_id === r.plan_version_id,
                );
                const toggle = (
                  setter: React.Dispatch<React.SetStateAction<Record<number, boolean>>>,
                  current: boolean,
                ) => setter((m) => ({ ...m, [r.id]: !current }));
                return (
                  <div key={r.id} className="rc-review" data-review-id={r.id}>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        className="rc-review-toggle"
                        aria-expanded={!collapsed}
                        aria-label={t(collapsed ? "reqChat.reviewExpand" : "reqChat.reviewCollapse")}
                        title={t(collapsed ? "reqChat.reviewExpand" : "reqChat.reviewCollapse")}
                        onClick={() => toggle(setReviewCollapsed, collapsed)}
                      >
                        {collapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
                      </button>
                      <Badge tone={reviewModeOf(r) === "egm" ? "violet" : "neutral"}>
                        {t(reviewModeKey(r))}
                      </Badge>
                      <Badge tone={rst?.tone ?? "neutral"}>{rst ? t(rst.text) : r.status}</Badge>
                      {!!r.blockers && (
                        <Badge tone="danger">{t("reqChat.blockersTag", { n: r.blockers })}</Badge>
                      )}
                      <span style={{ fontSize: 12, opacity: 0.6 }}>{r.created_at}</span>
                      {running && elapsed != null ? (
                        <span style={{ fontSize: 12, opacity: 0.6 }}>
                          {t("reqChat.reviewElapsedDur", { dur: fmtDuration(elapsed) })}
                        </span>
                      ) : null}
                      {running && canChat && (
                        <Button
                          size="sm"
                          variant="outline"
                          className="rounded-lg"
                          disabled={reviewStopping !== null}
                          onClick={() => stopReview(r)}
                        >
                          <CircleStop size={14} />
                          {reviewStopping === r.id ? t("reqChat.reviewStopping") : t("reqChat.reviewStop")}
                        </Button>
                      )}
                      {REVIEW_RETRYABLE.has(r.status) && canChat && (
                        <Button
                          size="sm"
                          variant="outline"
                          className="rounded-lg"
                          disabled={reviewBusy || reviewStopping !== null || versionRunning}
                          title={versionRunning ? t("reqChat.reviewRetryRunningHint") : undefined}
                          onClick={() => retryReview(r)}
                        >
                          <RotateCcw size={13} />
                          {t("reqChat.reviewRetry")}
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="outline"
                        className="rounded-lg"
                        disabled={r.status !== "done" || busy}
                        onClick={() => {
                          setReviewOpen(false);
                          send(t("reqChat.revisePrompt"), "resolve", r.id);
                        }}
                      >
                        {t("reqChat.reviseByThis")}
                      </Button>
                      {!running && canChat && (
                        <Button
                          size="sm"
                          variant="outline"
                          className="rounded-lg text-destructive"
                          disabled={reviewDeleting === r.id || reviewStopping !== null}
                          title={t("reqChat.reviewDelete")}
                          onClick={() => void deleteReview(r)}
                        >
                          <Trash2 size={13} />
                          {t("reqChat.reviewDelete")}
                        </Button>
                      )}
                    </div>
                    {!collapsed && (
                      <>
                        {running && (
                          <div className="rc-review-progress">
                            <div className="rc-review-progress-row">
                              <span className="rc-review-phase">{t(reviewPhaseKey(r))}</span>
                              {elapsed != null && (
                                <span>
                                  {t("reqChat.reviewElapsedDur", { dur: fmtDuration(elapsed) })}
                                </span>
                              )}
                              {p.last_activity_at && (
                                <span>
                                  {t("reqChat.reviewLastActivity", {
                                    time: fmtQaTime(p.last_activity_at),
                                  })}
                                </span>
                              )}
                              <span>
                                {t("reqChat.reviewEventsCount", {
                                  n: p.events_count ?? 0,
                                  tools: p.tool_calls ?? 0,
                                })}
                              </span>
                            </div>
                            {p.stalled && (
                              <div className="rc-review-stalled">
                                {t("reqChat.reviewStalledHint", {
                                  dur: fmtDuration(p.stalled_for_seconds),
                                })}
                                {p.runner_online === false
                                  ? ` · ${t("reqChat.reviewRunnerOffline")}`
                                  : ""}
                                {` · ${t("reqChat.reviewStalledActions")}`}
                              </div>
                            )}
                            {p.last_event && (
                              <div className="rc-review-last-event">
                                {t("reqChat.reviewLastEvent")}：
                                {reviewEventLabel(p.last_event)}
                                {p.last_event.text
                                  ? ` ${String(p.last_event.text).slice(0, 160)}`
                                  : ""}
                              </div>
                            )}
                            <button
                              type="button"
                              className="rc-review-section-toggle"
                              aria-expanded={eventsOpen}
                              onClick={() => toggle(setReviewEventsOpen, eventsOpen)}
                            >
                              {eventsOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                              {t("reqChat.reviewEvents")} ({events.length})
                            </button>
                            {eventsOpen &&
                              (events.length === 0 ? (
                                <span className="muted text-xs">{t("reqChat.reviewEventsEmpty")}</span>
                              ) : (
                                <ul className="rc-review-events">
                                  {events.map((e: any) => (
                                    <li
                                      key={e.seq}
                                      className={e.is_error ? "is-error" : undefined}
                                    >
                                      <span className="rc-review-event-time">
                                        {fmtQaTime(e.at)}
                                      </span>
                                      <span className="rc-review-event-kind">
                                        {reviewEventLabel(e)}
                                      </span>
                                      {e.text && (
                                        <span className="rc-review-event-text">
                                          {String(e.text).slice(0, 300)}
                                        </span>
                                      )}
                                    </li>
                                  ))}
                                </ul>
                              ))}
                          </div>
                        )}
                        {hasFindings && (
                          <div className="rc-review-section">
                            <button
                              type="button"
                              className="rc-review-section-toggle"
                              aria-expanded={findingsOpen}
                              onClick={() => toggle(setReviewFindingsOpen, findingsOpen)}
                            >
                              {findingsOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                              {t("reqChat.reviewFindings")} ({r.findings.length})
                            </button>
                            {findingsOpen && (
                              <ul className="rc-review-findings">
                                {r.findings.map((f: Finding, i: number) => (
                                  <li key={i}>
                                    <span>{sevOf(f).icon}</span>
                                    <b>
                                      {f.title || f.description || f.severity}
                                    </b>
                                    {f.description && f.title && (
                                      <span className="muted"> {f.description}</span>
                                    )}
                                  </li>
                                ))}
                              </ul>
                            )}
                          </div>
                        )}
                        {r.report_md ? (
                          <div className="rc-review-section">
                            <button
                              type="button"
                              className="rc-review-section-toggle"
                              aria-expanded={reportOpen}
                              onClick={() => toggle(setReviewReportOpen, reportOpen)}
                            >
                              {reportOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                              {t("reqChat.reviewReport")}
                            </button>
                            {reportOpen && (
                              <div className="md-body" style={{ marginTop: 8 }}>
                                <Markdown remarkPlugins={[remarkGfm]}>{r.report_md}</Markdown>
                              </div>
                            )}
                          </div>
                        ) : (
                          <span className="muted text-xs">
                            {running
                              ? t("reqChat.reviewInProgress")
                              : r.status === "cancelled"
                                ? t("reqChat.reviewCancelled")
                                : t("reqChat.noReport")}
                          </span>
                        )}
                      </>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>
      </Drawer>
      </div>
    </div>
  );
}
