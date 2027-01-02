import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { useTranslation } from "react-i18next";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ArrowLeft,
  CheckCircle2,
  CircleStop,
  Code2,
  FileText,
  Flag,
  GripVertical,
  Image as ImageIcon,
  LoaderCircle,
  Maximize2,
  Minimize2,
  Monitor,
  Paperclip,
  Play,
  Plus,
  RefreshCw,
  Send,
  Square,
  X,
  XCircle,
} from "lucide-react";
import { api, token } from "../api";
import Badge, { type BadgeTone } from "../ui/Badge";
import { Button } from "../components/motion/button/index";
import { confirm } from "../ui/confirm";
import { toast } from "../ui/toast";
import { fmtTime } from "../lib/time";
import { lockBodyScroll } from "../lib/scrollLock";
import {
  annotationChipLabel,
  annotationRoute,
  clampSplitPct,
  computePreviewScale,
  defaultPresetForGroup,
  formatTestSummary,
  groupAnnotationsByRoute,
  normalizeRouteInput,
  parseStoredSplit,
  PREVIEW_PRESET_GROUPS,
  presetsInGroup,
  resolveActiveSystem,
  resolvePreviewPreset,
  shouldShowPreviewFrame,
  SPLIT_DEFAULT_PCT,
  SPLIT_MAX_PCT,
  SPLIT_MIN_PCT,
  type FineTuneAnnotation,
  type PreviewPresetGroup,
} from "./fineTuneModel";

const SPLIT_STORAGE_KEY = "vf_split_pct";
const PRESET_STORAGE_KEY = "vf_preview_preset";

const PRESET_GROUP_LABEL: Record<PreviewPresetGroup, string> = {
  responsive: "fineTune.presetResponsive",
  desktop: "fineTune.presetDesktop",
  tablet: "fineTune.presetTablet",
  mobile: "fineTune.presetMobile",
};

interface BranchInfo {
  id: number;
  system_id: number;
  system_name?: string;
  branch: string;
  base_branch: string;
  base_sha?: string | null;
  mr_iid?: number | null;
  mr_url?: string | null;
  mr_state: string;
  last_sha?: string | null;
  strategy: string;
  previewable?: boolean;
  preview_unavailable_reason?: string | null;
}

interface PreviewInfo {
  id: number;
  thread_id: number;
  system_id: number;
  system_name?: string | null;
  kind: "frontend" | "backend";
  public_port: number;
  internal_port?: number | null;
  status: string;
  command?: string | null;
  error?: string | null;
  log_tail?: string | null;
  last_active_at?: string | null;
}

interface JobInfo {
  id: number;
  turn_id: number;
  system_id: number;
  system_name?: string | null;
  status: string;
  branch?: string | null;
  commit_sha?: string | null;
  mr_iid?: number | null;
  mr_url?: string | null;
  changed_files?: string[];
  test_summary?: any;
  result_text?: string | null;
  error?: string | null;
}

interface TurnInfo {
  id: number;
  seq: number;
  role: "user" | "assistant";
  content: string;
  annotations?: FineTuneAnnotation[];
  target_systems?: number[];
  status: string;
  error?: string | null;
  author_id?: number | null;
  created_at?: string | null;
  jobs?: JobInfo[];
  events?: any[];
  attachments?: { id: number; filename: string; mime?: string; size?: number }[];
}

interface ThreadDetail {
  id: number;
  requirement_id: number;
  title: string;
  status: string;
  can_write?: boolean;
  turns: TurnInfo[];
  branches: BranchInfo[];
  branches_detail?: BranchInfo[];
  previews: PreviewInfo[];
  attachments?: { id: number; filename: string; mime: string; size: number; turn_id?: number | null }[];
}

interface AttMeta {
  id: number;
  filename: string;
  mime?: string;
  size?: number;
}

const JOB_TONE: Record<string, [BadgeTone, string]> = {
  queued: ["neutral", "fineTune.jobQueued"],
  running: ["info", "fineTune.jobRunning"],
  done: ["success", "fineTune.jobDone"],
  failed: ["danger", "fineTune.jobFailed"],
  cancelled: ["warning", "fineTune.jobCancelled"],
};

const PREVIEW_TONE: Record<string, BadgeTone> = {
  running: "success",
  starting: "info",
  failed: "danger",
  stopped: "neutral",
};

function originOf(url: string): string {
  try {
    return new URL(url).origin;
  } catch {
    return "";
  }
}

function dataUrlToFile(dataUrl: string, name: string): File | null {
  try {
    const [meta, b64] = dataUrl.split(",");
    const mime = /data:([^;]+)/.exec(meta)?.[1] || "image/png";
    const bin = atob(b64 || "");
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new File([bytes], name, { type: mime });
  } catch {
    return null;
  }
}

async function downloadAttachment(reqId: number, attId: number, filename: string) {
  try {
    const r = await fetch(`/api/requirements/${reqId}/fine-tune/attachments/${attId}`, {
      headers: { Authorization: `Bearer ${token.get()}` },
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename || `attachment-${attId}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  } catch (e: any) {
    toast.error(e?.message || String(e));
  }
}

export default function FineTune({
  reqId,
  req,
  canWrite,
}: {
  reqId: number;
  req: any;
  canWrite: boolean;
}) {
  const { t } = useTranslation();
  const [overview, setOverview] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [loadErr, setLoadErr] = useState("");
  const [threadId, setThreadId] = useState<number | null>(null);
  const [detail, setDetail] = useState<ThreadDetail | null>(null);
  const [creating, setCreating] = useState(false);

  // composer
  const [input, setInput] = useState("");
  const [annotations, setAnnotations] = useState<FineTuneAnnotation[]>([]);
  const [files, setFiles] = useState<File[]>([]);
  const [uploadingFiles, setUploadingFiles] = useState(false);
  const [selectedSystems, setSelectedSystems] = useState<number[]>([]);
  const [sending, setSending] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [finishing, setFinishing] = useState(false);
  const fileRef = useRef<HTMLInputElement | null>(null);

  // stream live state
  const [liveText, setLiveText] = useState("");
  const [liveEvents, setLiveEvents] = useState<any[]>([]);

  // preview
  const [activeSystemId, setActiveSystemId] = useState<number | null>(null);
  const [previewUrls, setPreviewUrls] = useState<Record<string, string>>({});
  const [previewBusy, setPreviewBusy] = useState<string | null>(null);
  const [iframeNonce, setIframeNonce] = useState(0);
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const previewOriginsRef = useRef<Record<string, string>>({});
  const [currentRoute, setCurrentRoute] = useState("");
  const [currentPageUrl, setCurrentPageUrl] = useState("");
  const [routeInput, setRouteInput] = useState("");
  const pendingNavRef = useRef<string | null>(null);
  const [annThreadId, setAnnThreadId] = useState<number | null>(null);

  // 全屏弹框（默认最大化）与左预览/右对话分栏
  const [modalOpen, setModalOpen] = useState(true);
  const [splitPct, setSplitPct] = useState(() => {
    try {
      return parseStoredSplit(window.localStorage.getItem(SPLIT_STORAGE_KEY));
    } catch {
      return SPLIT_DEFAULT_PCT;
    }
  });
  const [previewPresetId, setPreviewPresetId] = useState(() => {
    try {
      return resolvePreviewPreset(window.localStorage.getItem(PRESET_STORAGE_KEY)).id;
    } catch {
      return "responsive";
    }
  });
  const splitRef = useRef<HTMLDivElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [stageSize, setStageSize] = useState({ w: 0, h: 0 });

  const canEdit = canWrite;
  const running = !!detail?.turns?.some((x) => x.role === "user" && x.status === "running");
  const branches = detail?.branches || [];
  const systemStorageKey = `vega-ft-active-system-${reqId}`;
  const activePreview = useMemo(() => {
    const sys = activeSystemId ?? branches[0]?.system_id;
    return detail?.previews?.find((p) => p.system_id === sys && p.kind === "frontend") || null;
  }, [detail, activeSystemId, branches]);

  // 弹框打开时锁背景滚动、ESC 还原为普通视图
  useEffect(() => {
    if (!modalOpen) return;
    const release = lockBodyScroll();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) setModalOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      release();
    };
  }, [modalOpen]);

  useEffect(() => {
    try {
      window.localStorage.setItem(SPLIT_STORAGE_KEY, String(Math.round(splitPct)));
    } catch {
      // localStorage 不可用时仅保留本次会话内的比例
    }
  }, [splitPct]);

  useEffect(() => {
    try {
      window.localStorage.setItem(PRESET_STORAGE_KEY, previewPresetId);
    } catch {
      // localStorage 不可用时仅保留本次会话内的分辨率
    }
  }, [previewPresetId]);

  // 预览舞台尺寸变化时重算固定分辨率缩放比例
  useEffect(() => {
    const el = stageRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const apply = () => setStageSize({ w: el.clientWidth, h: el.clientHeight });
    apply();
    const ro = new ResizeObserver(apply);
    ro.observe(el);
    return () => ro.disconnect();
  }, [loading, loadErr, detail?.id]);

  const reloadOverview = useCallback(async () => {
    try {
      const ov = await api<any>(`/api/requirements/${reqId}/fine-tune`);
      setOverview(ov);
      setLoadErr("");
      return ov;
    } catch (e: any) {
      setLoadErr(e?.message || t("common.loadFailed"));
      return null;
    }
  }, [reqId, t]);

  const loadDetail = useCallback(
    async (tid: number) => {
      try {
        const d = await api<ThreadDetail>(`/api/requirements/${reqId}/fine-tune/threads/${tid}`);
        setDetail(d);
        const ids = d.branches.map((b) => b.system_id);
        const stored = typeof window !== "undefined" ? window.localStorage.getItem(systemStorageKey) : null;
        const nextActive = resolveActiveSystem(ids, stored);
        setActiveSystemId((cur) => (cur && ids.includes(cur) ? cur : nextActive));
        // 默认只调整当前所选系统，避免多系统需求误改其他系统；需要时仍可在输入区勾选更多系统
        setSelectedSystems((cur) => {
          if (!cur.length) return nextActive ? [nextActive] : ids;
          const kept = cur.filter((x) => ids.includes(x));
          return kept.length ? kept : ids;
        });
        return d;
      } catch (e: any) {
        setLoadErr(e?.message || t("common.loadFailed"));
        return null;
      }
    },
    [reqId, t, systemStorageKey],
  );

  useEffect(() => {
    let alive = true;
    (async () => {
      setLoading(true);
      const ov = await reloadOverview();
      if (!alive) return;
      if (ov) {
        const active = ov.active_thread_id ?? ov.threads?.[0]?.id ?? null;
        if (active) {
          setThreadId(active);
          await loadDetail(active);
        } else {
          setThreadId(null);
          setDetail(null);
        }
      }
      setLoading(false);
    })();
    return () => {
      alive = false;
    };
  }, [reqId, reloadOverview, loadDetail]);

  // SSE：回放 + 直播
  useEffect(() => {
    if (!threadId) return;
    const ac = new AbortController();
    let failures = 0;
    const run = async () => {
      while (!ac.signal.aborted) {
        try {
          const r = await fetch(
            `/api/requirements/${reqId}/fine-tune/threads/${threadId}/stream`,
            { headers: { Authorization: `Bearer ${token.get()}` }, signal: ac.signal },
          );
          if (!r.ok || !r.body) throw new Error(`stream ${r.status}`);
          const reader = r.body.getReader();
          const dec = new TextDecoder();
          let buf = "";
          while (!ac.signal.aborted) {
            const { done, value } = await reader.read();
            if (done) break;
            failures = 0;
            buf += dec.decode(value, { stream: true });
            let idx: number;
            while ((idx = buf.indexOf("\n\n")) >= 0) {
              const block = buf.slice(0, idx);
              buf = buf.slice(idx + 2);
              for (const line of block.split("\n")) {
                if (!line.startsWith("data: ")) continue;
                let evt: any;
                try {
                  evt = JSON.parse(line.slice(6));
                } catch {
                  continue;
                }
                if (evt.type === "ready") {
                  if (evt.thread) setDetail(evt.thread as ThreadDetail);
                  setLiveEvents(Array.isArray(evt.pending_events) ? evt.pending_events : []);
                  if (!evt.pending_events?.length) setLiveText("");
                  failures = 0;
                } else if (evt.type === "ft_text") {
                  setLiveText((cur) => cur + (evt.text || ""));
                } else if (evt.type === "ft_raw") {
                  const e = evt.event || {};
                  setLiveEvents((list) => [...list.slice(-200), e.kind ? e : { ...e, kind: "raw" }]);
                } else if (evt.type === "ft_job") {
                  const job = evt.job as JobInfo;
                  setDetail((cur) => {
                    if (!cur) return cur;
                    const turns = cur.turns.map((tn) =>
                      tn.id === job.turn_id
                        ? {
                            ...tn,
                            jobs: (tn.jobs || []).map((j) => (j.id === job.id ? job : j)),
                          }
                        : tn,
                    );
                    return { ...cur, turns };
                  });
                } else if (evt.type === "ft_preview") {
                  const pv = evt.preview as PreviewInfo;
                  if (pv.status === "stopped" || pv.status === "failed") {
                    const key = `${pv.system_id}:${pv.kind}`;
                    setPreviewUrls((cur) => {
                      if (!(key in cur)) return cur;
                      const next = { ...cur };
                      delete next[key];
                      return next;
                    });
                    delete previewOriginsRef.current[key];
                  }
                  setDetail((cur) => {
                    if (!cur) return cur;
                    const exists = cur.previews.some((p) => p.id === pv.id);
                    return {
                      ...cur,
                      previews: exists
                        ? cur.previews.map((p) => (p.id === pv.id ? pv : p))
                        : [...cur.previews, pv],
                    };
                  });
                } else if (evt.type === "ft_turn_done") {
                  setLiveText("");
                  setLiveEvents([]);
                  void loadDetail(threadId);
                  if (evt.error) toast.warning(evt.error);
                } else if (evt.type === "ft_thread_finished") {
                  void loadDetail(threadId);
                  void reloadOverview();
                }
              }
            }
          }
        } catch {
          if (ac.signal.aborted) return;
        }
        if (ac.signal.aborted) return;
        failures++;
        if (failures > 1) void loadDetail(threadId);
        await new Promise((res) => setTimeout(res, 2000));
      }
    };
    void run();
    return () => ac.abort();
  }, [reqId, threadId, loadDetail, reloadOverview]);

  // 预览从 starting → running 后刷新 iframe，避免先加载到 403 停在原地
  const activePreviewStatus = activePreview?.status;
  const previewUrl = activePreview ? previewUrls[`${activePreview.system_id}:${activePreview.kind}`] || "" : "";
  const [previewReadyKey, setPreviewReadyKey] = useState("");
  const frameKey = `${activePreview?.system_id ?? ""}:${activePreview?.kind ?? "frontend"}|${previewUrl}`;
  useEffect(() => {
    if (activePreviewStatus === "running" && previewUrl) {
      setIframeNonce((n) => n + 1);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activePreviewStatus]);

  // 状态 running 后先探测网关端口已监听再渲染 iframe，避免 Gateway 轮询开端口前加载到连接拒绝错误页
  useEffect(() => {
    if (activePreviewStatus !== "running" || !previewUrl) {
      setPreviewReadyKey("");
      return;
    }
    let cancelled = false;
    const ac = new AbortController();
    const key = frameKey;
    (async () => {
      for (let i = 0; i < 40 && !cancelled; i++) {
        try {
          await fetch(previewUrl, {
            mode: "no-cors",
            credentials: "include",
            cache: "no-store",
            signal: ac.signal,
          });
          if (!cancelled) setPreviewReadyKey(key);
          return;
        } catch {
          if (cancelled) return;
          await new Promise((r) => setTimeout(r, 250));
        }
      }
      if (!cancelled) setPreviewReadyKey(key);
    })();
    return () => {
      cancelled = true;
      ac.abort();
    };
  }, [activePreviewStatus, previewUrl, frameKey]);

  // 所选系统持久化：刷新/切换线程后仍停留在同一个系统
  useEffect(() => {
    if (activeSystemId && typeof window !== "undefined") {
      window.localStorage.setItem(systemStorageKey, String(activeSystemId));
    }
  }, [activeSystemId, systemStorageKey]);

  // starting 阶段计时，避免用户对着无反馈的页面干等
  const previewStarting = activePreview?.status === "starting";
  const [startingElapsed, setStartingElapsed] = useState(0);
  useEffect(() => {
    if (!previewStarting) {
      setStartingElapsed(0);
      return;
    }
    const startMs = activePreview?.last_active_at ? new Date(activePreview.last_active_at).getTime() : Date.now();
    const tick = () => setStartingElapsed(Math.max(0, Math.floor((Date.now() - startMs) / 1000)));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [previewStarting, activePreview?.last_active_at]);

  const selectSystem = (sid: number) => {
    setActiveSystemId(sid);
    setSelectedSystems([sid]);
  };

  // 待发送批注草稿按会话持久化：父页面刷新/切页不丢已加入的批注
  useEffect(() => {
    if (!threadId) {
      setAnnThreadId(null);
      return;
    }
    let restored: FineTuneAnnotation[] = [];
    try {
      const raw = window.sessionStorage.getItem(`vega-ft-draft-annotations-${threadId}`);
      const parsed = raw ? JSON.parse(raw) : [];
      if (Array.isArray(parsed)) restored = parsed;
    } catch {
      restored = [];
    }
    setAnnotations(restored);
    setAnnThreadId(threadId);
  }, [threadId]);

  useEffect(() => {
    if (!threadId || annThreadId !== threadId) return;
    try {
      const key = `vega-ft-draft-annotations-${threadId}`;
      if (annotations.length) window.sessionStorage.setItem(key, JSON.stringify(annotations));
      else window.sessionStorage.removeItem(key);
    } catch {
      // sessionStorage 不可用时草稿仅保留在内存
    }
  }, [threadId, annThreadId, annotations]);

  // 切换会话/系统时清掉旧预览页路由状态
  useEffect(() => {
    setCurrentRoute("");
    setCurrentPageUrl("");
    setRouteInput("");
    pendingNavRef.current = null;
  }, [threadId, activeSystemId]);

  // postMessage：接收预览 annotate.js 发来的批注（校验 iframe source 与预览 origin）
  useEffect(() => {
    const onMessage = async (ev: MessageEvent) => {
      const data = ev.data;
      if (!data || data.source !== "vega-fine-tune") return;
      if (!threadId) return;
      const frame = iframeRef.current;
      // 校验来源：必须是当前预览 iframe 的窗口且 origin 匹配已知预览 URL
      const allowedOrigins = Object.values(previewOriginsRef.current);
      if (frame && ev.source !== frame.contentWindow) return;
      if (!allowedOrigins.length || !allowedOrigins.includes(ev.origin)) return;
      if (data.thread_id != null && Number(data.thread_id) !== threadId) return;
      if (data.type === "route") {
        if (typeof data.route === "string" && data.route) {
          setCurrentRoute(data.route);
          setRouteInput(data.route);
        }
        if (typeof data.url === "string") setCurrentPageUrl(data.url);
        return;
      }
      if (data.type !== "annotations") return;
      if (typeof data.route === "string" && data.route) {
        setCurrentRoute(data.route);
        setRouteInput(data.route);
      }
      if (typeof data.url === "string") setCurrentPageUrl(data.url);
      const list: FineTuneAnnotation[] = Array.isArray(data.annotations) ? data.annotations : [];
      if (!list.length) return;
      const added: FineTuneAnnotation[] = [];
      for (const raw of list) {
        const ann: FineTuneAnnotation = { ...raw, kind: raw.kind || "element" };
        if (ann.screenshot_data) {
          const file = dataUrlToFile(ann.screenshot_data, `annotation-${Date.now()}.png`);
          if (file) {
            try {
              const fd = new FormData();
              fd.append("file", file);
              const up = await api<AttMeta>(
                `/api/requirements/${reqId}/fine-tune/threads/${threadId}/attachments`,
                { method: "POST", body: fd },
              );
              ann.screenshot = `attachment:${up.id}`;
            } catch (e: any) {
              toast.warning(e?.message || t("fineTune.screenshotUploadFailed"));
            }
            delete ann.screenshot_data;
          }
        }
        added.push(ann);
      }
      if (added.length) {
        setAnnotations((cur) => [...cur, ...added]);
        toast.success(t("fineTune.annotationsAdded", { n: added.length }));
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [reqId, threadId, t]);

  const createThread = async () => {
    if (!canEdit || creating) return;
    setCreating(true);
    try {
      const d = await api<ThreadDetail>(`/api/requirements/${reqId}/fine-tune/threads`, {
        method: "POST",
        body: JSON.stringify({ system_ids: (overview?.systems || []).filter((s: any) => s.usable).map((s: any) => s.system_id) }),
      });
      setThreadId(d.id);
      setDetail(d);
      setActiveSystemId(d.branches[0]?.system_id ?? null);
      setSelectedSystems(d.branches[0] ? [d.branches[0].system_id] : []);
      await reloadOverview();
      toast.success(t("fineTune.threadCreated"));
    } catch (e: any) {
      toast.error(e?.message || t("fineTune.createFailed"));
    } finally {
      setCreating(false);
    }
  };

  const uploadLocalFiles = async (tid: number): Promise<number[]> => {
    if (!files.length) return [];
    setUploadingFiles(true);
    try {
      const ids: number[] = [];
      for (const f of files) {
        const fd = new FormData();
        fd.append("file", f);
        const up = await api<AttMeta>(`/api/requirements/${reqId}/fine-tune/threads/${tid}/attachments`, {
          method: "POST",
          body: fd,
        });
        ids.push(up.id);
      }
      return ids;
    } finally {
      setUploadingFiles(false);
    }
  };

  const send = async (override?: {
    content?: string;
    annotations?: FineTuneAnnotation[];
    clearAnnotations?: boolean;
  }) => {
    if (!detail || !canEdit || running || sending) return;
    const content = (override?.content ?? input).trim();
    const anns = override?.annotations ?? annotations;
    if (!content && !anns.length && !files.length && !override) return;
    setSending(true);
    try {
      const attachmentIds = override ? [] : await uploadLocalFiles(detail.id);
      await api(`/api/requirements/${reqId}/fine-tune/threads/${detail.id}/messages`, {
        method: "POST",
        body: JSON.stringify({
          content: content || t("fineTune.annotationOnlyContent"),
          annotations: anns.map((a) => {
            const rest: FineTuneAnnotation = { ...a };
            delete rest.screenshot_data;
            return rest;
          }),
          attachment_ids: attachmentIds,
          system_ids: selectedSystems.length
            ? selectedSystems
            : sysId
              ? [sysId]
              : branches.map((b) => b.system_id),
        }),
      });
      if (!override) {
        setInput("");
        setAnnotations([]);
        setFiles([]);
      } else if (override.clearAnnotations) {
        setAnnotations([]);
      }
      await loadDetail(detail.id);
    } catch (e: any) {
      toast.error(e?.message || t("fineTune.sendFailed"));
    } finally {
      setSending(false);
    }
  };

  const cancelTurn = async () => {
    if (!detail || cancelling) return;
    setCancelling(true);
    try {
      await api(`/api/requirements/${reqId}/fine-tune/threads/${detail.id}/cancel`, { method: "POST" });
      toast.info(t("fineTune.cancelled"));
      await loadDetail(detail.id);
    } catch (e: any) {
      toast.error(e?.message || t("fineTune.cancelFailed"));
    } finally {
      setCancelling(false);
    }
  };

  const finishThread = async () => {
    if (!detail || !canEdit || finishing) return;
    const ok = await confirm({
      title: t("fineTune.finishConfirm"),
      description: t("fineTune.finishDesc"),
      confirmText: t("fineTune.finish"),
      cancelText: t("common.cancel"),
    });
    if (!ok) return;
    setFinishing(true);
    try {
      await api(`/api/requirements/${reqId}/fine-tune/threads/${detail.id}/finish`, { method: "POST" });
      toast.success(t("fineTune.finishDone"));
      await loadDetail(detail.id);
      await reloadOverview();
    } catch (e: any) {
      toast.error(e?.message || t("fineTune.finishFailed"));
    } finally {
      setFinishing(false);
    }
  };

  const startPreview = async (kind: "frontend") => {
    if (!detail || !canEdit) return;
    const sys = activeSystemId ?? branches[0]?.system_id;
    if (!sys) return;
    setPreviewBusy(kind);
    try {
      const pv = await api<PreviewInfo & { url?: string }>(
        `/api/requirements/${reqId}/fine-tune/threads/${detail.id}/preview/start`,
        { method: "POST", body: JSON.stringify({ kind, system_id: sys }) },
      );
      if (pv.url) {
        const key = `${sys}:${kind}`;
        previewOriginsRef.current[key] = originOf(pv.url);
        setPreviewUrls((cur) => ({ ...cur, [key]: pv.url as string }));
        setIframeNonce((n) => n + 1);
      }
      await loadDetail(detail.id);
    } catch (e: any) {
      toast.error(e?.message || t("fineTune.previewStartFailed"));
    } finally {
      setPreviewBusy(null);
    }
  };

  const stopPreview = async (kind: "frontend") => {
    if (!detail || !canEdit) return;
    const sys = activeSystemId ?? branches[0]?.system_id;
    if (!sys) return;
    setPreviewBusy(kind);
    try {
      await api(`/api/requirements/${reqId}/fine-tune/threads/${detail.id}/preview/stop`, {
        method: "POST",
        body: JSON.stringify({ kind, system_id: sys }),
      });
      setPreviewUrls((cur) => {
        const next = { ...cur };
        delete next[`${sys}:${kind}`];
        return next;
      });
      delete previewOriginsRef.current[`${sys}:${kind}`];
      setCurrentRoute("");
      setCurrentPageUrl("");
      setRouteInput("");
      pendingNavRef.current = null;
      await loadDetail(detail.id);
    } catch (e: any) {
      toast.error(e?.message || t("fineTune.previewStopFailed"));
    } finally {
      setPreviewBusy(null);
    }
  };

  const retryTurn = (turn: TurnInfo) => {
    void send({ content: turn.content, annotations: turn.annotations || [] });
  };

  if (loading) {
    return (
      <div className="flex justify-center py-16">
        <LoaderCircle size={22} className="animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (loadErr) {
    return (
      <div className="rounded-xl border border-danger/30 bg-danger/5 p-4 text-sm text-danger">
        {loadErr}
        <Button size="sm" variant="outline" className="ml-3" onClick={() => void reloadOverview()}>
          {t("common.retry")}
        </Button>
      </div>
    );
  }

  const threads: any[] = overview?.threads || [];
  const threadFinished = detail?.status && detail.status !== "active";
  const sysId = activeSystemId ?? branches[0]?.system_id ?? null;
  const frontKey = sysId ? `${sysId}:frontend` : "";
  const frontUrl = frontKey ? previewUrls[frontKey] : "";
  const activeBranch = branches.find((b) => b.system_id === sysId) || null;
  const activeSystemName =
    activeBranch?.system_name ||
    detail?.previews?.find((p) => p.system_id === sysId)?.system_name ||
    "";
  const previewable = activeBranch?.previewable !== false;
  const previewUnavailableReason =
    activeBranch?.preview_unavailable_reason || t("fineTune.previewNotAvailable");
  const previewFrameReady = previewReadyKey === `${sysId ?? ""}:frontend|${frontUrl}`;
  const showPreviewFrame = shouldShowPreviewFrame(activePreview?.status, frontUrl) && previewFrameReady;
  const previewOpening = activePreview?.status === "running" && !!frontUrl && !previewFrameReady;
  const previewConfigHint = t("fineTune.configHint");
  const previewPreset = resolvePreviewPreset(previewPresetId);
  const fixedPreset = previewPreset.group !== "responsive";
  const previewScale = fixedPreset
    ? computePreviewScale(stageSize.w, stageSize.h, previewPreset.width, previewPreset.height)
    : 1;
  const scaledW = Math.round(previewPreset.width * previewScale);
  const scaledH = Math.round(previewPreset.height * previewScale);
  const annotationGroups = groupAnnotationsByRoute(annotations);

  const postToPreview = (payload: Record<string, unknown>): boolean => {
    const frame = iframeRef.current;
    if (!frame?.contentWindow || !frontUrl) return false;
    frame.contentWindow.postMessage(
      { source: "vega-fine-tune", thread_id: threadId, ...payload },
      originOf(frontUrl),
    );
    return true;
  };

  const navigatePreview = (rawRoute: string) => {
    const route = normalizeRouteInput(rawRoute);
    if (!route) {
      toast.warning(t("fineTune.routeInvalid"));
      return;
    }
    if (postToPreview({ type: "navigate", route })) {
      setCurrentRoute(route);
      setRouteInput(route);
    } else {
      pendingNavRef.current = route;
    }
  };

  const goBackPreview = () => {
    postToPreview({ type: "back" });
  };

  const addCurrentPageReference = () => {
    if (!currentRoute) return;
    setAnnotations((cur) =>
      cur.some((a) => a.kind === "page" && annotationRoute(a) === currentRoute)
        ? cur
        : [...cur, { kind: "page", route: currentRoute, url: currentPageUrl, note: "" }],
    );
  };

  const sendAllAnnotations = () => {
    if (!annotations.length) return;
    void send({ content: t("fineTune.annotationOnlyContent"), annotations, clearAnnotations: true });
  };

  const selectPresetGroup = (group: PreviewPresetGroup) => {
    if (group === "responsive") {
      setPreviewPresetId("responsive");
      return;
    }
    const cur = resolvePreviewPreset(previewPresetId);
    setPreviewPresetId(cur.group === group ? cur.id : defaultPresetForGroup(group).id);
  };

  const startSplitDrag = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const rect = splitRef.current?.getBoundingClientRect();
    if (!rect || !rect.width) return;
    const moveTo = (clientX: number) => {
      const pct = ((clientX - rect.left) / rect.width) * 100;
      setSplitPct(clampSplitPct(pct));
    };
    moveTo(e.clientX);
    const onMove = (ev: PointerEvent) => moveTo(ev.clientX);
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  };

  const onSplitKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      setSplitPct((v) => clampSplitPct(v - 2));
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      setSplitPct((v) => clampSplitPct(v + 2));
    }
  };

  return (
    <div className="rc-main-body" data-testid="fine-tune-page">
      <div
        className={
          modalOpen
            ? "fixed inset-0 z-[80] flex flex-col bg-background/90 p-2 backdrop-blur-sm sm:p-3"
            : "relative flex w-full min-w-0 flex-1 flex-col"
        }
        data-testid={modalOpen ? "fine-tune-modal" : "fine-tune-inline"}
      >
        <div
          role={modalOpen ? "dialog" : undefined}
          aria-modal={modalOpen ? true : undefined}
          aria-label={t("fineTune.title")}
          className={
            modalOpen
              ? "flex h-full min-h-0 w-full flex-col overflow-hidden rounded-xl border border-border bg-card shadow-2xl"
              : "flex h-[72vh] min-h-[560px] w-full min-w-0 flex-col overflow-hidden rounded-xl border border-border bg-card"
          }
        >
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2.5">
            <div className="flex items-center gap-2 text-sm font-semibold text-foreground">
              <Flag size={15} className="text-primary" />
              {t("fineTune.title")}
              {req?.code && <span className="mono text-xs text-muted-foreground">{req.code}</span>}
              {running && <i className="sess-live" />}
            </div>
            {threads.length > 0 && (
              <select
                aria-label={t("fineTune.threadList")}
                className="rounded-lg border border-border bg-card px-2 py-1 text-xs text-foreground"
                value={threadId ?? ""}
                onChange={(e) => {
                  const id = Number(e.target.value);
                  if (!id) return;
                  setThreadId(id);
                  setLiveText("");
                  setLiveEvents([]);
                  setPreviewUrls({});
                  void loadDetail(id);
                }}
              >
                {threads.map((th) => (
                  <option key={th.id} value={th.id}>
                    #{th.id} {th.title || ""} · {th.status === "active" ? t("fineTune.active") : t("fineTune.finished")}
                  </option>
                ))}
              </select>
            )}
            {detail && (
              <Badge tone={detail.status === "active" ? "success" : "neutral"}>
                {detail.status === "active" ? t("fineTune.active") : t("fineTune.finished")}
              </Badge>
            )}
            {activeSystemName && <Badge tone="neutral">{activeSystemName}</Badge>}
            <div className="ml-auto flex items-center gap-2">
              {canEdit && overview?.can_start && (
                <Button
                  size="sm"
                  variant="outline"
                  className="rounded-lg"
                  disabled={creating || running}
                  onClick={() => void createThread()}
                >
                  <Plus size={14} />
                  {creating ? t("common.saving") : t("fineTune.newThread")}
                </Button>
              )}
              {canEdit && detail && detail.status === "active" && (
                <Button
                  size="sm"
                  variant="outline"
                  className="rounded-lg"
                  disabled={finishing || running}
                  onClick={() => void finishThread()}
                >
                  <CheckCircle2 size={14} />
                  {t("fineTune.finish")}
                </Button>
              )}
              {modalOpen ? (
                <>
                  <Button
                    size="sm"
                    variant="outline"
                    className="rounded-lg"
                    data-testid="fine-tune-restore"
                    title={t("fineTune.restoreNormal")}
                    onClick={() => setModalOpen(false)}
                  >
                    <Minimize2 size={14} />
                    <span className="hidden sm:inline">{t("fineTune.restoreNormal")}</span>
                  </Button>
                  <button
                    type="button"
                    data-testid="fine-tune-modal-close"
                    aria-label={t("fineTune.closeModal")}
                    title={t("fineTune.closeModal")}
                    className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-border text-muted-foreground hover:border-primary/50 hover:text-foreground"
                    onClick={() => setModalOpen(false)}
                  >
                    <X size={15} />
                  </button>
                </>
              ) : (
                <Button
                  size="sm"
                  variant="outline"
                  className="rounded-lg"
                  data-testid="fine-tune-modal-open"
                  onClick={() => setModalOpen(true)}
                >
                  <Maximize2 size={14} />
                  {t("fineTune.openModal")}
                </Button>
              )}
            </div>
          </div>

          <div
            ref={splitRef}
            style={{ "--split": `${splitPct}%` } as CSSProperties}
            className="flex min-h-0 flex-1 flex-col overflow-y-auto lg:flex-row-reverse lg:overflow-hidden"
            data-testid="fine-tune-split"
          >
            {/* 右侧（DOM 第一个，lg 下 flex-row-reverse 排到右边）：微调对话 */}
            <section
              className="flex min-h-[360px] min-w-0 flex-1 flex-col lg:min-h-0"
              data-testid="fine-tune-chat-pane"
            >

          {!canEdit && (
            <div className="border-b border-border bg-muted/40 px-4 py-2 text-xs text-muted-foreground">
              {t("fineTune.readOnly")}
            </div>
          )}

          {!overview?.can_start && !threads.length ? (
            <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center text-sm text-muted-foreground">
              <Monitor size={26} />
              <div>{t("fineTune.noDevResult")}</div>
              <div className="text-xs">{overview?.reason}</div>
            </div>
          ) : !detail ? (
            <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center text-sm text-muted-foreground">
              <div>{t("fineTune.noThreads")}</div>
              {canEdit && overview?.can_start && (
                <Button className="rounded-lg" disabled={creating} onClick={() => void createThread()}>
                  <Plus size={14} />
                  {t("fineTune.startThread")}
                </Button>
              )}
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2 border-b border-border/60 px-4 py-2 text-xs text-muted-foreground">
                {branches.length > 0 && (
                  <label className="inline-flex items-center gap-1.5" data-testid="thread-system-picker">
                    <span>{t("fineTune.currentSystem")}</span>
                    <select
                      aria-label={t("fineTune.systemSelector")}
                      data-testid="system-selector"
                      className="rounded-lg border border-border bg-card px-2 py-0.5 text-xs text-foreground"
                      value={sysId ?? ""}
                      onChange={(e) => selectSystem(Number(e.target.value))}
                    >
                      {branches.map((b) => (
                        <option key={b.system_id} value={b.system_id}>
                          {(b.system_name || `#${b.system_id}`) +
                            (b.previewable === false ? ` · ${t("fineTune.previewNotAvailable")}` : "")}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {branches.map((b) => (
                  <span
                    key={b.system_id}
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
                      b.system_id === sysId
                        ? "border-primary/50 bg-primary/10 text-primary"
                        : "border-border bg-card"
                    }`}
                  >
                    <button type="button" onClick={() => selectSystem(b.system_id)}>
                      {b.system_name || `#${b.system_id}`}
                    </button>
                    <span className="mono">{b.strategy === "reuse_open" ? b.branch.split("/").slice(-1)[0] || b.branch : b.branch.split("/").slice(-1)[0]}</span>
                    {b.mr_url && (
                      <a href={b.mr_url} target="_blank" rel="noreferrer" className="text-primary hover:underline">
                        !{b.mr_iid}
                      </a>
                    )}
                  </span>
                ))}
                {detail.branches[0] && (
                  <span className="ml-auto">
                    {t("fineTune.baseBranch")}：<span className="mono">{activeBranch?.base_branch}</span>
                  </span>
                )}
              </div>

              <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-4" data-testid="fine-tune-messages">
                {detail.turns.length === 0 && (
                  <div className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
                    {t("fineTune.emptyConversation")}
                  </div>
                )}
                {detail.turns.map((turn) => (
                  <div key={turn.id} className={`flex ${turn.role === "user" ? "justify-end" : "justify-start"}`}>
                    <div
                      className={`max-w-[92%] rounded-xl border px-3 py-2 text-sm ${
                        turn.role === "user"
                          ? "border-primary/30 bg-primary/5"
                          : "border-border bg-muted/30"
                      }`}
                    >
                      <div className="mb-1 flex items-center gap-2 text-[0.6875rem] text-muted-foreground">
                        <span>{turn.role === "user" ? t("fineTune.you") : t("fineTune.ai")}</span>
                        <span>{fmtTime(turn.created_at)}</span>
                        {turn.role === "user" && turn.status === "running" && (
                          <Badge tone="info">{t("fineTune.jobRunning")}</Badge>
                        )}
                        {turn.role === "user" && turn.status === "failed" && (
                          <Badge tone="danger">{t("fineTune.turnFailed")}</Badge>
                        )}
                      </div>
                      {turn.role === "assistant" ? (
                        <div className="prose prose-sm max-w-none text-foreground [&_pre]:overflow-x-auto [&_pre]:rounded-lg [&_pre]:bg-muted [&_pre]:p-2 [&_code]:text-xs">
                          <Markdown remarkPlugins={[remarkGfm]}>{turn.content || ""}</Markdown>
                        </div>
                      ) : (
                        <div className="whitespace-pre-wrap break-words">{turn.content}</div>
                      )}
                      {!!turn.annotations?.length && (
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {turn.annotations.map((a, i) => {
                            const route = annotationRoute(a);
                            const label = (
                              <>
                                {a.kind === "api" ? <Code2 size={11} /> : <Monitor size={11} />}
                                <span className="truncate">{annotationChipLabel(a)}</span>
                              </>
                            );
                            return route ? (
                              <button
                                key={i}
                                type="button"
                                data-testid="turn-annotation-chip"
                                title={a.note || route}
                                className="inline-flex max-w-full items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-[0.6875rem] hover:border-primary/50"
                                onClick={() => navigatePreview(route)}
                              >
                                {label}
                              </button>
                            ) : (
                              <span
                                key={i}
                                title={a.note || ""}
                                className="inline-flex max-w-full items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-[0.6875rem]"
                              >
                                {label}
                              </span>
                            );
                          })}
                        </div>
                      )}
                      {!!turn.attachments?.length && (
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {turn.attachments.map((a) => (
                            <button
                              key={a.id}
                              type="button"
                              className="inline-flex max-w-full items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-[0.6875rem] hover:border-primary/50"
                              onClick={() => void downloadAttachment(reqId, a.id, a.filename)}
                            >
                              {(a.mime || "").startsWith("image/") ? <ImageIcon size={11} /> : <FileText size={11} />}
                              <span className="max-w-[160px] truncate">{a.filename}</span>
                            </button>
                          ))}
                        </div>
                      )}
                      {!!turn.jobs?.length && (
                        <div className="mt-2 space-y-2">
                          {turn.jobs.map((j) => {
                            const [tone, key] = JOB_TONE[j.status] || ["neutral", "fineTune.jobQueued"];
                            return (
                              <div key={j.id} className="rounded-lg border border-border bg-card p-2 text-xs">
                                <div className="flex flex-wrap items-center gap-2">
                                  <span className="font-medium">{j.system_name || `#${j.system_id}`}</span>
                                  <Badge tone={tone}>{t(key as any)}</Badge>
                                  {j.branch && <span className="mono text-muted-foreground">{j.branch}</span>}
                                  {j.mr_url && (
                                    <a href={j.mr_url} target="_blank" rel="noreferrer" className="text-primary hover:underline">
                                      MR !{j.mr_iid}
                                    </a>
                                  )}
                                  {j.commit_sha && (
                                    <span className="mono text-muted-foreground">{j.commit_sha.slice(0, 8)}</span>
                                  )}
                                </div>
                                {!!j.changed_files?.length && (
                                  <div className="mt-1 text-muted-foreground">
                                    {t("fineTune.changedFiles")}：{j.changed_files.slice(0, 12).join(", ")}
                                    {j.changed_files.length > 12 ? "…" : ""}
                                  </div>
                                )}
                                {j.test_summary && (
                                  <div className={`mt-1 ${j.test_summary.ok === false ? "text-danger" : "text-success"}`}>
                                    {t("fineTune.testSummary")}：{formatTestSummary(j.test_summary)}
                                    {j.test_summary.summary && (
                                      <details className="mt-1 text-muted-foreground">
                                        <summary className="cursor-pointer">{t("fineTune.testDetail")}</summary>
                                        <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap rounded bg-muted p-2 text-[0.6875rem]">
                                          {j.test_summary.output_tail || j.test_summary.summary}
                                        </pre>
                                      </details>
                                    )}
                                  </div>
                                )}
                                {j.error && <div className="mt-1 whitespace-pre-wrap text-danger">{j.error}</div>}
                              </div>
                            );
                          })}
                        </div>
                      )}
                      {turn.role === "user" && turn.status === "failed" && canEdit && detail.status === "active" && !running && (
                        <div className="mt-2">
                          <Button size="sm" variant="outline" className="rounded-lg" onClick={() => retryTurn(turn)}>
                            <RefreshCw size={13} />
                            {t("fineTune.retry")}
                          </Button>
                        </div>
                      )}
                    </div>
                  </div>
                ))}
                {running && (
                  <div className="flex justify-start">
                    <div className="max-w-[92%] rounded-xl border border-border bg-muted/30 px-3 py-2 text-sm">
                      <div className="mb-1 flex items-center gap-2 text-[0.6875rem] text-muted-foreground">
                        <LoaderCircle size={12} className="animate-spin" />
                        {t("fineTune.aiWorking")}
                      </div>
                      {liveEvents.length > 0 && (
                        <div className="mb-1 space-y-0.5 text-[0.6875rem] text-muted-foreground">
                          {liveEvents.slice(-5).map((e, i) => (
                            <div key={i} className="truncate">
                              {e.kind === "tool_use"
                                ? `⚙ ${e.name || "tool"}`
                                : e.kind === "thinking"
                                  ? (e.text || "").slice(0, 120)
                                  : e.kind === "tool_result"
                                    ? (String(e.content || "") || "").slice(0, 120)
                                    : (e.text || e.subtype || e.kind || "").toString().slice(0, 120)}
                            </div>
                          ))}
                        </div>
                      )}
                      {liveText && <div className="whitespace-pre-wrap">{liveText}</div>}
                    </div>
                  </div>
                )}
              </div>

              {/* 输入区 */}
              <div className="border-t border-border px-4 py-3">
                {showPreviewFrame && currentRoute && (
                  <div
                    className="mb-2 flex flex-wrap items-center gap-2 text-[0.6875rem] text-muted-foreground"
                    data-testid="composer-current-page"
                  >
                    <Monitor size={11} />
                    <span>{t("fineTune.currentPage")}</span>
                    <span
                      className="mono max-w-[220px] truncate"
                      data-testid="composer-current-route"
                      title={currentPageUrl || currentRoute}
                    >
                      {currentRoute}
                    </span>
                    <button
                      type="button"
                      data-testid="reference-current-page"
                      className="rounded-full border border-border px-2 py-0.5 hover:border-primary/50 disabled:opacity-50"
                      disabled={running || sending}
                      onClick={addCurrentPageReference}
                    >
                      {t("fineTune.referenceCurrentPage")}
                    </button>
                  </div>
                )}
                {annotations.length > 0 && (
                  <div
                    className="mb-2 rounded-lg border border-primary/25 bg-primary/[0.04] p-2"
                    data-testid="annotation-chips"
                  >
                    <div className="mb-1.5 flex flex-wrap items-center gap-2 text-[0.6875rem] text-muted-foreground">
                      <span data-testid="pending-annotations-count">
                        {t("fineTune.pendingAnnotations", { n: annotations.length })}
                      </span>
                      <button
                        type="button"
                        data-testid="clear-annotations"
                        className="rounded-full border border-border px-2 py-0.5 hover:border-primary/50 disabled:opacity-50"
                        disabled={running || sending}
                        onClick={() => setAnnotations([])}
                      >
                        {t("fineTune.clearAll")}
                      </button>
                      <button
                        type="button"
                        data-testid="send-all-annotations"
                        className="ml-auto rounded-full border border-primary/50 bg-primary/10 px-2 py-0.5 text-primary hover:bg-primary/15 disabled:opacity-50"
                        disabled={running || sending || !canEdit || detail.status !== "active"}
                        onClick={sendAllAnnotations}
                      >
                        {t("fineTune.sendAllAnnotations")}
                      </button>
                    </div>
                    <div className="space-y-1.5">
                      {annotationGroups.map((g) => (
                        <div
                          key={g.route || "__none__"}
                          data-testid="annotation-route-group"
                          data-route={g.route}
                        >
                          <div className="mb-1 flex items-center gap-1 text-[0.6875rem] text-primary">
                            <Monitor size={11} />
                            {g.route ? (
                              <button
                                type="button"
                                className="mono truncate hover:underline"
                                title={g.route}
                                onClick={() => navigatePreview(g.route)}
                              >
                                {g.route}
                              </button>
                            ) : (
                              <span className="text-muted-foreground">{t("fineTune.unknownPage")}</span>
                            )}
                            <span className="text-muted-foreground">
                              {t("fineTune.pageAnnotationCount", { n: g.items.length })}
                            </span>
                          </div>
                          <div className="flex flex-wrap gap-1.5">
                            {g.items.map(({ annotation: a, index: i }) => {
                              const route = annotationRoute(a);
                              return (
                                <span
                                  key={i}
                                  className="inline-flex max-w-full items-center gap-1 rounded-full border border-primary/40 bg-primary/5 px-2 py-0.5 text-[0.6875rem] text-primary"
                                >
                                  {a.kind === "api" ? <Code2 size={11} /> : <Monitor size={11} />}
                                  {route ? (
                                    <button
                                      type="button"
                                      data-testid="draft-annotation-chip"
                                      className="truncate hover:underline"
                                      title={a.note || route}
                                      onClick={() => navigatePreview(route)}
                                    >
                                      {annotationChipLabel(a)}
                                    </button>
                                  ) : (
                                    <span className="truncate" title={a.note || ""}>
                                      {annotationChipLabel(a)}
                                    </span>
                                  )}
                                  <button
                                    type="button"
                                    data-testid="draft-annotation-remove"
                                    aria-label={t("fineTune.removeAnnotation")}
                                    onClick={() => setAnnotations((cur) => cur.filter((_, j) => j !== i))}
                                  >
                                    <X size={11} />
                                  </button>
                                </span>
                              );
                            })}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
                {files.length > 0 && (
                  <div className="mb-2 flex flex-wrap gap-1.5">
                    {files.map((f, i) => (
                      <span key={i} className="inline-flex items-center gap-1 rounded-full border border-border bg-muted px-2 py-0.5 text-[0.6875rem]">
                        <Paperclip size={11} />
                        <span className="max-w-[180px] truncate">{f.name}</span>
                        <button
                          type="button"
                          aria-label={t("common.delete")}
                          onClick={() => setFiles((cur) => cur.filter((_, j) => j !== i))}
                        >
                          <X size={11} />
                        </button>
                      </span>
                    ))}
                  </div>
                )}
                {canEdit && detail.status === "active" ? (
                  <>
                    <div className="mb-2 flex flex-wrap items-center gap-2 text-[0.6875rem] text-muted-foreground">
                      <span>{t("fineTune.targetSystems")}</span>
                      {branches.map((b) => {
                        const on = selectedSystems.includes(b.system_id);
                        return (
                          <button
                            key={b.system_id}
                            type="button"
                            onClick={() =>
                              setSelectedSystems((cur) =>
                                cur.includes(b.system_id)
                                  ? cur.filter((x) => x !== b.system_id)
                                  : [...cur, b.system_id],
                              )
                            }
                            className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 transition-colors ${
                              on
                                ? "border-primary bg-primary/10 text-primary"
                                : "border-border bg-card hover:border-primary/50"
                            }`}
                          >
                            {b.system_name || `#${b.system_id}`}
                            {on && <CheckCircle2 size={11} />}
                          </button>
                        );
                      })}
                    </div>
                    <textarea
                      className="w-full resize-y rounded-lg border border-border-strong bg-card px-3 py-2 text-sm outline-none placeholder:text-muted-foreground focus-visible:border-primary focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset"
                      rows={3}
                      value={input}
                      disabled={running || sending}
                      placeholder={t("fineTune.inputPlaceholder")}
                      onChange={(e) => setInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                          e.preventDefault();
                          void send();
                        }
                      }}
                    />
                    <div className="mt-2 flex items-center gap-2">
                      <input
                        ref={fileRef}
                        type="file"
                        hidden
                        multiple
                        accept="image/*,.md,.txt,.json,.log,.pdf,.zip"
                        onChange={(e) => {
                          if (e.target.files) setFiles((cur) => [...cur, ...Array.from(e.target.files!)].slice(0, 10));
                          e.target.value = "";
                        }}
                      />
                      <button
                        type="button"
                        className="inline-flex items-center gap-1 rounded-lg border border-border px-2 py-1 text-xs text-muted-foreground hover:border-primary/50"
                        disabled={running}
                        onClick={() => fileRef.current?.click()}
                      >
                        <Paperclip size={13} />
                        {t("fineTune.attach")}
                      </button>
                      <span className="text-[0.6875rem] text-muted-foreground">
                        {running ? t("fineTune.runningHint") : t("fineTune.sendHint")}
                      </span>
                      <div className="ml-auto flex items-center gap-2">
                        {running ? (
                          <Button
                            size="sm"
                            variant="outline"
                            className="rounded-lg"
                            disabled={cancelling}
                            onClick={() => void cancelTurn()}
                          >
                            <CircleStop size={14} />
                            {t("fineTune.stop")}
                          </Button>
                        ) : (
                          <Button
                            size="sm"
                            className="rounded-lg"
                            data-testid="fine-tune-send"
                            disabled={sending || uploadingFiles || (!input.trim() && !annotations.length && !files.length)}
                            onClick={() => void send()}
                          >
                            {sending || uploadingFiles ? <LoaderCircle size={14} className="animate-spin" /> : <Send size={14} />}
                            {sending ? t("fineTune.sending") : t("fineTune.send")}
                          </Button>
                        )}
                      </div>
                    </div>
                  </>
                ) : (
                  <div className="text-xs text-muted-foreground">
                    {threadFinished ? t("fineTune.finishedHint") : t("fineTune.readOnly")}
                  </div>
                )}
              </div>
            </>
          )}
            </section>

            {/* 分栏拖动手柄（百分比宽度持久化）；可交互 window splitter 是 ARIA separator 的标准用法 */}
            {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label={t("fineTune.splitHandle")}
              aria-valuemin={SPLIT_MIN_PCT}
              aria-valuemax={SPLIT_MAX_PCT}
              aria-valuenow={Math.round(splitPct)}
              tabIndex={0}
              data-testid="split-handle"
              title={t("fineTune.splitHandle")}
              onPointerDown={startSplitDrag}
              onKeyDown={onSplitKeyDown}
              className="hidden w-2 shrink-0 cursor-col-resize items-center justify-center border-x border-border/60 bg-muted/40 hover:bg-primary/20 focus-visible:bg-primary/20 focus-visible:outline-none lg:flex"
            >
              <GripVertical size={12} className="text-muted-foreground" />
            </div>

            {/* 左侧（DOM 第二个，lg 下 flex-row-reverse 排到左边）：前端预览 */}
            <section
              className="flex min-h-[360px] min-w-0 flex-1 flex-col lg:min-h-0 lg:flex-none lg:basis-[var(--split)]"
              data-testid="fine-tune-preview-pane"
            >
            <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2">
              <span className="flex items-center gap-1.5 text-sm font-semibold">
                <Monitor size={15} className="text-primary" />
                {t("fineTune.previewTitle")}
              </span>
              {activeSystemName && <Badge tone="neutral">{activeSystemName}</Badge>}
              {activePreview && (
                <Badge tone={PREVIEW_TONE[activePreview.status] || "neutral"}>{activePreview.status}</Badge>
              )}
              <div className="ml-auto flex items-center gap-1.5">
                {showPreviewFrame && (
                  <Button
                    size="sm"
                    variant="outline"
                    className="rounded-lg"
                    onClick={() => setIframeNonce((n) => n + 1)}
                  >
                    <RefreshCw size={13} />
                    {t("fineTune.reloadPreview")}
                  </Button>
                )}
                {canEdit && detail?.status === "active" && (
                  !previewable ? (
                    <span
                      className="text-[0.6875rem] text-muted-foreground"
                      data-testid="preview-unavailable"
                    >
                      {previewUnavailableReason}
                    </span>
                  ) : activePreview && activePreview.status === "running" ? (
                    <>
                      {!previewUrls[frontKey] && (
                        <Button
                          size="sm"
                          className="rounded-lg"
                          data-testid="open-preview"
                          disabled={previewBusy === "frontend"}
                          onClick={() => void startPreview("frontend")}
                        >
                          <Play size={13} />
                          {t("fineTune.openPreview")}
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="outline"
                        className="rounded-lg"
                        data-testid="stop-preview"
                        disabled={previewBusy === "frontend"}
                        onClick={() => void stopPreview("frontend")}
                      >
                        <Square size={13} />
                        {t("fineTune.stopPreview")}
                      </Button>
                    </>
                  ) : activePreview && activePreview.status === "starting" ? (
                    <Button
                      size="sm"
                      variant="outline"
                      className="rounded-lg"
                      data-testid="cancel-preview"
                      disabled={previewBusy === "frontend"}
                      onClick={() => void stopPreview("frontend")}
                    >
                      {previewBusy === "frontend" ? (
                        <LoaderCircle size={13} className="animate-spin" />
                      ) : (
                        <Square size={13} />
                      )}
                      {t("fineTune.cancelStarting")}
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      className="rounded-lg"
                      data-testid="start-preview"
                      disabled={previewBusy === "frontend" || !sysId}
                      onClick={() => void startPreview("frontend")}
                    >
                      {previewBusy === "frontend" ? (
                        <LoaderCircle size={13} className="animate-spin" />
                      ) : (
                        <Play size={13} />
                      )}
                      {activePreview?.status === "failed"
                        ? t("fineTune.retryPreview")
                        : t("fineTune.startPreview")}
                    </Button>
                  )
                )}
              </div>
            </div>
            <div
              className="flex flex-wrap items-center gap-1.5 border-b border-border px-3 py-1.5 text-[0.6875rem] text-muted-foreground"
              data-testid="preview-resolution-bar"
            >
              <span>{t("fineTune.resolution")}</span>
              <div className="flex flex-wrap items-center gap-1">
                {PREVIEW_PRESET_GROUPS.map((group) => {
                  const on = previewPreset.group === group;
                  return (
                    <button
                      key={group}
                      type="button"
                      data-testid={`preview-preset-${group}`}
                      aria-pressed={on}
                      className={`rounded-md border px-1.5 py-0.5 text-[0.6875rem] transition-colors ${
                        on
                          ? "border-primary bg-primary/10 text-primary"
                          : "border-border bg-card text-muted-foreground hover:border-primary/50"
                      }`}
                      onClick={() => selectPresetGroup(group)}
                    >
                      {t(PRESET_GROUP_LABEL[group] as any)}
                    </button>
                  );
                })}
              </div>
              {fixedPreset ? (
                <>
                  <select
                    aria-label={t("fineTune.resolution")}
                    data-testid="preview-preset-size"
                    className="rounded-md border border-border bg-card px-1.5 py-0.5 text-[0.6875rem] text-foreground"
                    value={previewPreset.id}
                    onChange={(e) => setPreviewPresetId(e.target.value)}
                  >
                    {presetsInGroup(previewPreset.group).map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.width}×{p.height}
                      </option>
                    ))}
                  </select>
                  <span className="mono" data-testid="preview-viewport-label">
                    {previewPreset.width}×{previewPreset.height}
                    {previewScale < 1
                      ? ` · ${t("fineTune.fitScale", { p: Math.round(previewScale * 100) })}`
                      : ""}
                  </span>
                </>
              ) : (
                <span data-testid="preview-viewport-label">{t("fineTune.responsiveFill")}</span>
              )}
            </div>
            {showPreviewFrame && (
              <div
                className="flex flex-wrap items-center gap-1.5 border-b border-border px-3 py-1.5"
                data-testid="preview-page-bar"
              >
                <span className="text-[0.6875rem] text-muted-foreground">
                  {t("fineTune.currentPage")}
                </span>
                <span
                  className="mono min-w-0 flex-1 truncate text-xs text-foreground"
                  data-testid="current-preview-route"
                  title={currentPageUrl || currentRoute}
                >
                  {currentRoute || "…"}
                </span>
                <button
                  type="button"
                  data-testid="preview-back"
                  className="inline-flex items-center rounded-md border border-border px-1.5 py-0.5 text-xs text-muted-foreground hover:border-primary/50"
                  title={t("fineTune.previewBack")}
                  onClick={goBackPreview}
                >
                  <ArrowLeft size={12} />
                </button>
                <input
                  data-testid="preview-route-input"
                  className="mono w-40 rounded-md border border-border bg-card px-2 py-0.5 text-xs outline-none focus-visible:border-primary"
                  value={routeInput}
                  placeholder={t("fineTune.routeInputPlaceholder")}
                  onChange={(e) => setRouteInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      navigatePreview(routeInput);
                    }
                  }}
                />
                <button
                  type="button"
                  data-testid="preview-go"
                  className="rounded-md border border-border px-2 py-0.5 text-xs hover:border-primary/50"
                  onClick={() => navigatePreview(routeInput)}
                >
                  {t("fineTune.go")}
                </button>
              </div>
            )}
            <div
              ref={stageRef}
              className="relative flex min-h-[320px] flex-1 items-center justify-center overflow-hidden bg-muted/20 p-2"
              data-testid="preview-stage"
            >
              {showPreviewFrame ? (
                <div
                  data-testid="preview-canvas"
                  data-preset={previewPreset.id}
                  className="relative shrink-0 overflow-hidden rounded-lg border border-border bg-white shadow-sm"
                  style={
                    fixedPreset
                      ? { width: scaledW, height: scaledH }
                      : { width: "100%", height: "100%" }
                  }
                >
                  <iframe
                    key={`${frontKey}-${iframeNonce}`}
                    ref={iframeRef}
                    src={frontUrl}
                    title={t("fineTune.previewTitle")}
                    data-testid="fine-tune-preview-iframe"
                    className="absolute left-0 top-0 border-0 bg-white"
                    style={
                      fixedPreset
                        ? {
                            width: previewPreset.width,
                            height: previewPreset.height,
                            transform: `scale(${previewScale})`,
                            transformOrigin: "top left",
                          }
                        : { width: "100%", height: "100%" }
                    }
                    sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-modals"
                    onLoad={() => {
                      postToPreview({ type: "route-request" });
                      const pending = pendingNavRef.current;
                      if (pending) {
                        pendingNavRef.current = null;
                        postToPreview({ type: "navigate", route: pending });
                        setCurrentRoute(pending);
                        setRouteInput(pending);
                      }
                    }}
                  />
                </div>
              ) : previewOpening ? (
                <div
                  className="flex h-full w-full flex-col items-center justify-center gap-2 text-xs text-muted-foreground"
                  data-testid="preview-opening"
                >
                  <LoaderCircle size={18} className="animate-spin" />
                  <div>{t("fineTune.previewOpening")}</div>
                </div>
              ) : activePreview?.status === "failed" ? (
                <div className="h-full w-full overflow-auto p-4 text-xs text-danger" data-testid="preview-failed">
                  <div className="mb-1 flex items-center gap-1.5 font-medium">
                    <XCircle size={14} />
                    {t("fineTune.previewFailed")}
                  </div>
                  <div className="whitespace-pre-wrap" data-testid="preview-error">
                    {activePreview.error || t("fineTune.previewFailedHint")}
                  </div>
                  {activePreview.command && (
                    <div className="mt-1 break-all text-muted-foreground" data-testid="preview-failed-command">
                      {t("fineTune.currentStep")}：<span className="mono">{activePreview.command}</span>
                    </div>
                  )}
                  {activePreview.log_tail && (
                    <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap rounded bg-muted p-2 text-[0.6875rem]">
                      {activePreview.log_tail}
                    </pre>
                  )}
                  <div className="mt-2 text-muted-foreground">{previewConfigHint}</div>
                </div>
              ) : activePreview?.status === "starting" ? (
                <div
                  className="flex h-full w-full flex-col items-center justify-center gap-2 p-4 text-xs text-muted-foreground"
                  data-testid="preview-starting"
                >
                  <LoaderCircle size={18} className="animate-spin" />
                  <div>{t("fineTune.previewStarting")}</div>
                  {activePreview.command && (
                    <div
                      className="max-w-full break-all text-center"
                      data-testid="preview-starting-step"
                    >
                      {t("fineTune.currentStep")}：<span className="mono">{activePreview.command}</span>
                    </div>
                  )}
                  <div data-testid="preview-starting-elapsed">
                    {t("fineTune.previewStartingElapsed", { s: startingElapsed })}
                  </div>
                  {activePreview.log_tail && (
                    <pre
                      className="max-h-32 w-full overflow-auto whitespace-pre-wrap rounded bg-muted p-2 text-[0.6875rem]"
                      data-testid="preview-starting-log"
                    >
                      {activePreview.log_tail}
                    </pre>
                  )}
                  {canEdit && detail?.status === "active" && (
                    <Button
                      size="sm"
                      variant="outline"
                      className="mt-1 rounded-lg"
                      disabled={previewBusy === "frontend"}
                      onClick={() => void stopPreview("frontend")}
                    >
                      <Square size={12} />
                      {t("fineTune.cancelStarting")}
                    </Button>
                  )}
                </div>
              ) : (
                <div className="flex h-full w-full flex-col items-center justify-center gap-2 p-6 text-center text-xs text-muted-foreground">
                  <Monitor size={24} />
                  {previewable ? (
                    <>
                      <div>{t("fineTune.previewNotStarted")}</div>
                      <div>{previewConfigHint}</div>
                    </>
                  ) : (
                    <div data-testid="preview-unavailable-hint">{previewUnavailableReason}</div>
                  )}
                </div>
              )}
            </div>
            {showPreviewFrame && (
              <div className="border-t border-border px-3 py-2 text-[0.6875rem] text-muted-foreground">
                {t("fineTune.previewBlankHint")}
              </div>
            )}
            </section>
          </div>
        </div>
      </div>
    </div>
  );
}
