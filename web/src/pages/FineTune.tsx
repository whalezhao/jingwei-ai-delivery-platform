import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  CheckCircle2,
  CircleStop,
  Code2,
  FileText,
  Flag,
  Image as ImageIcon,
  LoaderCircle,
  Monitor,
  Paperclip,
  Play,
  Plus,
  RefreshCw,
  Send,
  Server,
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
import {
  annotationChipLabel,
  apiAnnotationSummary,
  formatTestSummary,
  openApiEndpoints,
  parseHeaderLines,
  parseQueryInput,
  truncateText,
  validateAnnotation,
  validateApiPath,
  type FineTuneAnnotation,
} from "./fineTuneModel";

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

  // api debug
  const [apiMethod, setApiMethod] = useState("GET");
  const [apiPath, setApiPath] = useState("/");
  const [apiQuery, setApiQuery] = useState("");
  const [apiHeaders, setApiHeaders] = useState("");
  const [apiBody, setApiBody] = useState("");
  const [apiBusy, setApiBusy] = useState(false);
  const [apiResp, setApiResp] = useState<any>(null);
  const [apiErr, setApiErr] = useState("");
  const [apiExpected, setApiExpected] = useState("");
  const [apiNote, setApiNote] = useState("");
  const [openApiList, setOpenApiList] = useState<{ method: string; path: string }[]>([]);
  const [openApiBusy, setOpenApiBusy] = useState(false);

  const canEdit = canWrite;
  const running = !!detail?.turns?.some((x) => x.role === "user" && x.status === "running");
  const branches = detail?.branches || [];
  const activePreview = useMemo(() => {
    const sys = activeSystemId ?? branches[0]?.system_id;
    return detail?.previews?.find((p) => p.system_id === sys && p.kind === "frontend") || null;
  }, [detail, activeSystemId, branches]);
  const backendPreview = useMemo(() => {
    const sys = activeSystemId ?? branches[0]?.system_id;
    return detail?.previews?.find((p) => p.system_id === sys && p.kind === "backend") || null;
  }, [detail, activeSystemId, branches]);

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
        setSelectedSystems((cur) => {
          if (!cur.length) return ids;
          const kept = cur.filter((x) => ids.includes(x));
          return kept.length ? kept : ids;
        });
        setActiveSystemId((cur) => (cur && ids.includes(cur) ? cur : (ids[0] ?? null)));
        return d;
      } catch (e: any) {
        setLoadErr(e?.message || t("common.loadFailed"));
        return null;
      }
    },
    [reqId, t],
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
  useEffect(() => {
    if (activePreviewStatus === "running" && previewUrls[frontKey]) {
      setIframeNonce((n) => n + 1);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activePreviewStatus]);

  // postMessage：接收预览 annotate.js 发来的批注（校验 iframe source 与预览 origin）
  useEffect(() => {
    const onMessage = async (ev: MessageEvent) => {
      const data = ev.data;
      if (!data || data.source !== "vega-fine-tune" || data.type !== "annotations") return;
      if (!threadId) return;
      const frame = iframeRef.current;
      // 校验来源：必须是当前预览 iframe 的窗口且 origin 匹配已知预览 URL
      const allowedOrigins = Object.values(previewOriginsRef.current);
      if (frame && ev.source !== frame.contentWindow) return;
      if (!allowedOrigins.length || !allowedOrigins.includes(ev.origin)) return;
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
      setSelectedSystems(d.branches.map((b) => b.system_id));
      setActiveSystemId(d.branches[0]?.system_id ?? null);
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

  const send = async (override?: { content?: string; annotations?: FineTuneAnnotation[] }) => {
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
          system_ids: selectedSystems.length ? selectedSystems : branches.map((b) => b.system_id),
        }),
      });
      if (!override) {
        setInput("");
        setAnnotations([]);
        setFiles([]);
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

  const startPreview = async (kind: "frontend" | "backend") => {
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

  const stopPreview = async (kind: "frontend" | "backend") => {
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
      await loadDetail(detail.id);
    } catch (e: any) {
      toast.error(e?.message || t("fineTune.previewStopFailed"));
    } finally {
      setPreviewBusy(null);
    }
  };

  const callApi = async (opts?: { silent?: boolean }): Promise<any> => {
    if (!detail) return null;
    const pathErr = validateApiPath(apiPath);
    if (pathErr) {
      setApiErr(t(`fineTune.${pathErr}` as any));
      return null;
    }
    const { headers, error: hErr } = parseHeaderLines(apiHeaders);
    if (hErr) {
      setApiErr(t("fineTune.invalidHeaderLine"));
      return null;
    }
    const { value: query, error: qErr } = parseQueryInput(apiQuery);
    if (qErr) {
      setApiErr(t(`fineTune.${qErr}` as any));
      return null;
    }
    let body: any = null;
    if (apiBody.trim()) {
      try {
        body = JSON.parse(apiBody);
      } catch {
        body = apiBody;
      }
    }
    setApiBusy(true);
    setApiErr("");
    try {
      const res = await api<any>(
        `/api/requirements/${reqId}/fine-tune/threads/${detail.id}/preview/api-call`,
        {
          method: "POST",
          body: JSON.stringify({
            system_id: activeSystemId ?? branches[0]?.system_id,
            method: apiMethod,
            path: apiPath,
            query,
            headers,
            body,
          }),
          timeoutMs: 60_000,
        },
      );
      setApiResp(res);
      return res;
    } catch (e: any) {
      if (!opts?.silent) setApiErr(e?.message || t("fineTune.apiCallFailed"));
      setApiResp(null);
      return null;
    } finally {
      setApiBusy(false);
    }
  };

  const pullOpenApi = async () => {
    if (openApiBusy) return;
    const prevPath = apiPath;
    const prevMethod = apiMethod;
    setApiPath("/openapi.json");
    setApiMethod("GET");
    setOpenApiBusy(true);
    // 直接请求（不走 callApi 状态，避免覆盖路径输入）
    try {
      const r = await api<any>(
        `/api/requirements/${reqId}/fine-tune/threads/${detail!.id}/preview/api-call`,
        {
          method: "POST",
          body: JSON.stringify({
            system_id: activeSystemId ?? branches[0]?.system_id,
            method: "GET",
            path: "/openapi.json",
            headers: {},
            body: null,
          }),
          timeoutMs: 30_000,
        },
      );
      if (r?.status >= 200 && r?.status < 300) {
        const doc = JSON.parse(r.body || "{}");
        const list = openApiEndpoints(doc);
        setOpenApiList(list);
        toast.success(t("fineTune.openApiLoaded", { n: list.length }));
      } else {
        toast.warning(t("fineTune.openApiNotFound"));
      }
    } catch (e: any) {
      toast.warning(e?.message || t("fineTune.openApiNotFound"));
    } finally {
      setApiPath(prevPath);
      setApiMethod(prevMethod);
      setOpenApiBusy(false);
    }
  };

  const addApiAnnotation = () => {
    const pathErr = validateApiPath(apiPath);
    if (pathErr) {
      toast.error(t(`fineTune.${pathErr}` as any));
      return;
    }
    let requestBody: any = null;
    if (apiBody.trim()) {
      try {
        requestBody = JSON.parse(apiBody);
      } catch {
        requestBody = apiBody;
      }
    }
    const expected = apiExpected.trim();
    const actual = apiResp ? truncateText(String(apiResp.body || ""), 500).text : "";
    const note = (apiNote || expected).trim();
    const ann: FineTuneAnnotation = {
      kind: "api",
      method: apiMethod,
      path: apiPath,
      request_body: requestBody,
      expected: expected || undefined,
      actual: actual || undefined,
      status: apiResp?.status ?? null,
      note: note || undefined,
    };
    const err = validateAnnotation(ann);
    if (err) {
      toast.error(t(`fineTune.${err}` as any));
      return;
    }
    setAnnotations((cur) => [...cur, ann]);
    setApiNote("");
    toast.success(t("fineTune.apiAnnotationAdded"));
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
  const activeSystemName =
    branches.find((b) => b.system_id === sysId)?.system_name ||
    detail?.previews?.find((p) => p.system_id === sysId)?.system_name ||
    "";
  const previewConfigHint = t("fineTune.configHint");

  return (
    <div className="rc-main-body" data-testid="fine-tune-page">
      <div className="flex min-h-[72vh] w-full min-w-0 flex-1 flex-col gap-3 lg:flex-row">
        {/* 左侧：微调对话 */}
        <div className="flex min-h-[560px] min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-border bg-card">
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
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
            </div>
          </div>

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
                {branches.map((b) => (
                  <span
                    key={b.system_id}
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
                      b.system_id === sysId
                        ? "border-primary/50 bg-primary/10 text-primary"
                        : "border-border bg-card"
                    }`}
                  >
                    <button type="button" onClick={() => setActiveSystemId(b.system_id)}>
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
                    {t("fineTune.baseBranch")}：<span className="mono">{branches.find((b) => b.system_id === sysId)?.base_branch}</span>
                  </span>
                )}
              </div>

              <div className="flex-1 space-y-4 overflow-y-auto px-4 py-4" data-testid="fine-tune-messages">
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
                          {turn.annotations.map((a, i) => (
                            <span
                              key={i}
                              title={a.note || ""}
                              className="inline-flex max-w-full items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-[0.6875rem]"
                            >
                              {a.kind === "api" ? <Code2 size={11} /> : <Monitor size={11} />}
                              <span className="truncate">{annotationChipLabel(a)}</span>
                            </span>
                          ))}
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
                {annotations.length > 0 && (
                  <div className="mb-2 flex flex-wrap gap-1.5" data-testid="annotation-chips">
                    {annotations.map((a, i) => (
                      <span
                        key={i}
                        className="inline-flex max-w-full items-center gap-1 rounded-full border border-primary/40 bg-primary/5 px-2 py-0.5 text-[0.6875rem] text-primary"
                      >
                        {a.kind === "api" ? <Code2 size={11} /> : <Monitor size={11} />}
                        <span className="truncate" title={a.note || ""}>
                          {annotationChipLabel(a)}
                        </span>
                        <button
                          type="button"
                          aria-label={t("common.delete")}
                          onClick={() => setAnnotations((cur) => cur.filter((_, j) => j !== i))}
                        >
                          <X size={11} />
                        </button>
                      </span>
                    ))}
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
        </div>

        {/* 右侧：预览 + 接口调试 */}
        <div className="flex w-full shrink-0 flex-col gap-3 lg:w-[380px] xl:w-[440px]">
          <div className="overflow-hidden rounded-xl border border-border bg-card">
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
                {previewUrls[frontKey] && (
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
                  activePreview && activePreview.status === "running" ? (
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
                        disabled={previewBusy === "frontend"}
                        onClick={() => void stopPreview("frontend")}
                      >
                        <Square size={13} />
                        {t("fineTune.stopPreview")}
                      </Button>
                    </>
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
                      {t("fineTune.startPreview")}
                    </Button>
                  )
                )}
              </div>
            </div>
            <div className="relative bg-muted/20" style={{ minHeight: 320 }}>
              {frontUrl ? (
                <iframe
                  key={`${frontKey}-${iframeNonce}`}
                  ref={iframeRef}
                  src={frontUrl}
                  title={t("fineTune.previewTitle")}
                  data-testid="fine-tune-preview-iframe"
                  className="h-[420px] w-full border-0 bg-white"
                  sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-modals"
                />
              ) : activePreview?.status === "failed" ? (
                <div className="p-4 text-xs text-danger" data-testid="preview-failed">
                  <div className="mb-1 flex items-center gap-1.5 font-medium">
                    <XCircle size={14} />
                    {t("fineTune.previewFailed")}
                  </div>
                  <div className="whitespace-pre-wrap">{activePreview.error || t("fineTune.previewFailedHint")}</div>
                  {activePreview.log_tail && (
                    <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap rounded bg-muted p-2 text-[0.6875rem]">
                      {activePreview.log_tail}
                    </pre>
                  )}
                  <div className="mt-2 text-muted-foreground">{previewConfigHint}</div>
                </div>
              ) : activePreview?.status === "starting" ? (
                <div className="flex h-[320px] flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
                  <LoaderCircle size={18} className="animate-spin" />
                  {t("fineTune.previewStarting")}
                </div>
              ) : (
                <div className="flex h-[320px] flex-col items-center justify-center gap-2 p-6 text-center text-xs text-muted-foreground">
                  <Monitor size={24} />
                  <div>{t("fineTune.previewNotStarted")}</div>
                  <div>{previewConfigHint}</div>
                </div>
              )}
            </div>
            {frontUrl && (
              <div className="border-t border-border px-3 py-2 text-[0.6875rem] text-muted-foreground">
                {t("fineTune.previewBlankHint")}
              </div>
            )}
            {canEdit && detail?.status === "active" && (
              <div className="flex flex-wrap items-center gap-2 border-t border-border px-3 py-2 text-xs">
                <Server size={13} className="text-muted-foreground" />
                <span className="font-medium">{t("fineTune.backendPreview")}</span>
                {backendPreview && (
                  <Badge tone={PREVIEW_TONE[backendPreview.status] || "neutral"}>{backendPreview.status}</Badge>
                )}
                {backendPreview?.status === "running" ? (
                  <Button size="sm" variant="outline" className="rounded-lg" onClick={() => void stopPreview("backend")}>
                    <Square size={12} />
                    {t("fineTune.stopPreview")}
                  </Button>
                ) : (
                  <Button
                    size="sm"
                    variant="outline"
                    className="rounded-lg"
                    data-testid="start-backend-preview"
                    disabled={previewBusy === "backend" || !sysId}
                    onClick={() => void startPreview("backend")}
                  >
                    {previewBusy === "backend" ? (
                      <LoaderCircle size={12} className="animate-spin" />
                    ) : (
                      <Play size={12} />
                    )}
                    {t("fineTune.startBackend")}
                  </Button>
                )}
                {backendPreview?.status === "failed" && (
                  <span className="text-danger" data-testid="backend-preview-failed">
                    {backendPreview.error || t("fineTune.previewFailed")}
                  </span>
                )}
                {backendPreview?.log_tail && backendPreview.status === "failed" && (
                  <pre className="mt-1 max-h-24 w-full overflow-auto whitespace-pre-wrap rounded bg-muted p-2 text-[0.6875rem]">
                    {backendPreview.log_tail}
                  </pre>
                )}
              </div>
            )}
          </div>

          {/* 接口调试 */}
          <div className="rounded-xl border border-border bg-card p-3" data-testid="fine-tune-api-debug">
            <div className="mb-2 flex items-center gap-2">
              <span className="flex items-center gap-1.5 text-sm font-semibold">
                <Code2 size={15} className="text-primary" />
                {t("fineTune.apiDebug")}
              </span>
              <span className="text-[0.6875rem] text-muted-foreground">
                {t("fineTune.apiDebugHint")}
              </span>
              <Button
                size="sm"
                variant="outline"
                className="ml-auto rounded-lg"
                disabled={!canEdit || openApiBusy || backendPreview?.status !== "running"}
                onClick={() => void pullOpenApi()}
              >
                {openApiBusy ? <LoaderCircle size={12} className="animate-spin" /> : <RefreshCw size={12} />}
                {t("fineTune.pullOpenApi")}
              </Button>
            </div>
            {openApiList.length > 0 && (
              <div className="mb-2">
                <select
                  aria-label={t("fineTune.selectEndpoint")}
                  className="w-full rounded-lg border border-border bg-card px-2 py-1 text-xs"
                  value={`${apiMethod} ${apiPath}`}
                  onChange={(e) => {
                    const [m, ...rest] = e.target.value.split(" ");
                    setApiMethod(m);
                    setApiPath(rest.join(" "));
                  }}
                >
                  <option value={`${apiMethod} ${apiPath}`}>{t("fineTune.selectEndpoint")}</option>
                  {openApiList.map((ep) => (
                    <option key={`${ep.method} ${ep.path}`} value={`${ep.method} ${ep.path}`}>
                      {ep.method} {ep.path}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <div className="flex gap-1.5">
              <select
                aria-label={t("fineTune.method")}
                className="rounded-lg border border-border bg-card px-2 py-1 text-xs"
                value={apiMethod}
                onChange={(e) => setApiMethod(e.target.value)}
              >
                {["GET", "POST", "PUT", "PATCH", "DELETE"].map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
              <input
                aria-label={t("fineTune.path")}
                className="min-w-0 flex-1 rounded-lg border border-border bg-card px-2 py-1 text-xs"
                value={apiPath}
                placeholder="/api/report/summary"
                onChange={(e) => setApiPath(e.target.value)}
              />
              <Button
                size="sm"
                className="rounded-lg"
                data-testid="fine-tune-api-send"
                disabled={!canEdit || apiBusy}
                onClick={() => void callApi()}
              >
                {apiBusy ? <LoaderCircle size={12} className="animate-spin" /> : <Play size={12} />}
                {t("fineTune.sendRequest")}
              </Button>
            </div>
            <div className="mt-2 grid grid-cols-1 gap-2">
              <input
                aria-label={t("fineTune.query")}
                className="rounded-lg border border-border bg-card px-2 py-1 text-xs"
                value={apiQuery}
                placeholder="month=2026-12 或 JSON"
                onChange={(e) => setApiQuery(e.target.value)}
              />
              <textarea
                aria-label={t("fineTune.headers")}
                className="rounded-lg border border-border bg-card px-2 py-1 font-mono text-xs"
                rows={2}
                value={apiHeaders}
                placeholder={"X-Request-Id: 1\nContent-Type: application/json"}
                onChange={(e) => setApiHeaders(e.target.value)}
              />
              <textarea
                aria-label={t("fineTune.body")}
                className="rounded-lg border border-border bg-card px-2 py-1 font-mono text-xs"
                rows={2}
                value={apiBody}
                placeholder='{"a": 1}'
                onChange={(e) => setApiBody(e.target.value)}
              />
            </div>
            {apiErr && (
              <div className="mt-2 rounded-lg bg-danger/10 px-2 py-1 text-xs text-danger" role="alert">
                {apiErr}
              </div>
            )}
            {apiResp && (
              <div className="mt-2 rounded-lg border border-border bg-muted/30 p-2 text-xs">
                <div className="mb-1 flex items-center gap-2">
                  <Badge tone={apiResp.status < 400 ? "success" : "danger"}>HTTP {apiResp.status}</Badge>
                  <span className="text-muted-foreground">{apiResp.elapsed_ms}ms</span>
                  {apiResp.truncated && <Badge tone="warning">{t("fineTune.responseTruncated")}</Badge>}
                </div>
                <pre className="max-h-44 overflow-auto whitespace-pre-wrap break-all rounded bg-card p-2 text-[0.6875rem]">
                  {apiResp.body}
                </pre>
                {canEdit && (
                  <div className="mt-2 grid grid-cols-1 gap-1.5">
                    <input
                      aria-label={t("fineTune.expected")}
                      className="rounded-lg border border-border bg-card px-2 py-1 text-xs"
                      value={apiExpected}
                      placeholder={t("fineTune.expectedPlaceholder")}
                      onChange={(e) => setApiExpected(e.target.value)}
                    />
                    <input
                      aria-label={t("fineTune.note")}
                      className="rounded-lg border border-border bg-card px-2 py-1 text-xs"
                      value={apiNote}
                      placeholder={t("fineTune.apiNotePlaceholder")}
                      onChange={(e) => setApiNote(e.target.value)}
                    />
                    <div className="flex items-center gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        className="rounded-lg"
                        data-testid="add-api-annotation"
                        onClick={addApiAnnotation}
                      >
                        <Plus size={12} />
                        {t("fineTune.addApiAnnotation")}
                      </Button>
                      {apiResp?.body && (
                        <span className="truncate text-muted-foreground">
                          {apiAnnotationSummary({
                            status: apiResp.status,
                            expected: apiExpected,
                            actual: String(apiResp.body).slice(0, 80),
                          })}
                        </span>
                      )}
                    </div>
                  </div>
                )}
              </div>
            )}
            {!canEdit && <div className="mt-2 text-[0.6875rem] text-muted-foreground">{t("fineTune.readOnly")}</div>}
          </div>
        </div>
      </div>
    </div>
  );
}
