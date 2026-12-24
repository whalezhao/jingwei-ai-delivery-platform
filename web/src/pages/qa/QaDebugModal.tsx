/** 步骤调试弹窗：在 AI 用例草稿页里打开独立调试浏览器，自动重放到目标步骤后交给用户继续操作。 */
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import {
  Bug,
  CheckCircle2,
  ExternalLink,
  Loader2,
  MinusCircle,
  RotateCw,
  Square,
  X,
  XCircle,
} from "lucide-react";
import { Button } from "../../components/motion/button/index";
import { toast } from "../../ui/toast";
import { useFocusTrap } from "../../lib/hooks/use-focus-trap";
import {
  closeQaPlaygroundSession,
  completeQaPlaygroundSession,
  createQaPlaygroundSession,
  getQaPlaygroundSession,
  keepaliveQaPlaygroundSession,
  qaBase,
  releaseMyQaPlaygroundSessions,
  type QaPlaygroundPrefix,
  type QaPlaygroundPrompt,
  type QaPlaygroundSessionRef,
  type QaPlaygroundSessionStatus,
} from "../../qa";
import { lockBodyScroll } from "@/lib/scrollLock";

export interface DebugTarget {
  projectId: number | string;
  environmentId?: string | null;
  /** 调试起始页（已经按 gotoUrl + 环境 Base URL 解析好） */
  pageUrl: string;
  /** 到目标步骤为止的重放内容 */
  prefix: QaPlaygroundPrefix | null;
  prompt: string;
  stepNo: string;
  caseTitle: string;
  caseName: string;
  featureName: string;
  /** 用例/草稿标识：同一个用例重复点调试时复用未结束的会话 */
  contextKey: string;
}

interface Props extends DebugTarget {
  open: boolean;
  /** 只隐藏弹窗：会话和 iframe 都保留，下次点调试继续用 */
  onHide: () => void;
  /** 结束调试：释放会话后由父组件卸载弹窗 */
  onTerminate: () => void;
}

type ProgressStatus = "start" | "ok" | "fail" | "skip" | "stopped";
interface PromptProgress {
  status: ProgressStatus;
  error?: string;
}

function absolute(url: string) {
  if (/^https?:\/\//.test(url)) return url;
  return `${qaBase}${url.startsWith("/") ? "" : "/"}${url}`;
}

export default function QaDebugModal({
  projectId,
  environmentId,
  pageUrl,
  prefix,
  prompt,
  stepNo,
  caseTitle,
  caseName,
  featureName,
  contextKey,
  open,
  onHide,
  onTerminate,
}: Props) {
  const { t } = useTranslation();
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [session, setSession] = useState<QaPlaygroundSessionRef | null>(null);
  const sessionRef = useRef<QaPlaygroundSessionRef | null>(null);
  sessionRef.current = session;
  const [status, setStatus] = useState<QaPlaygroundSessionStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [prompts, setPrompts] = useState<QaPlaygroundPrompt[]>([]);
  const promptsRef = useRef<QaPlaygroundPrompt[]>([]);
  promptsRef.current = prompts;
  const [promptProgress, setPromptProgress] = useState<Record<number, PromptProgress>>({});
  const [prefixError, setPrefixError] = useState<string | null>(null);
  const [prefixStopped, setPrefixStopped] = useState(false);
  const [resumeFrom, setResumeFrom] = useState<number | null>(null);
  const [stopping, setStopping] = useState(false);
  const [frameKey, setFrameKey] = useState(0);
  const [closing, setClosing] = useState(false);
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const promptsSent = useRef(false);
  const completionSent = useRef(false);
  const generationRef = useRef(0);
  const mountedRef = useRef(false);
  const replayRunning = Object.values(promptProgress).some((item) => item.status === "start");

  const createSession = useCallback(
    async (replay: QaPlaygroundPrefix | null) => {
      const generation = ++generationRef.current;
      const previous = sessionRef.current;
      if (previous) {
        await closeQaPlaygroundSession(previous.id).catch(() => {});
      }
      setError(null);
      setCreating(true);
      try {
        const result = await createQaPlaygroundSession({
          projectId,
          environmentId,
          pageUrl,
          prefix: replay,
          contextKey,
        });
        const info = result.session ?? null;
        if (generation !== generationRef.current || !mountedRef.current) {
          if (info) void closeQaPlaygroundSession(info.id).catch(() => {});
          return;
        }
        if (!info) {
          setError(t("qa.case.debugNoSlot"));
          setSession(null);
          return;
        }
        if (result.existing) {
          toast.warning(`${t("qa.case.debugExisting")}：${t("qa.case.debugExistingDesc")}`);
        }
        promptsSent.current = false;
        completionSent.current = false;
        setPrompts(result.replay?.prompts ?? []);
        setPromptProgress({});
        setPrefixError(null);
        setPrefixStopped(false);
        setResumeFrom(null);
        setStopping(false);
        setStatus(null);
        setStatusError(null);
        setSession(info);
        setFrameKey((key) => key + 1);
      } catch (e: any) {
        if (generation === generationRef.current && mountedRef.current) {
          setError(e?.message || String(e));
        }
      } finally {
        if (generation === generationRef.current && mountedRef.current) setCreating(false);
      }
    },
    [projectId, environmentId, pageUrl, contextKey, t],
  );

  /* 弹窗挂载即创建会话；StrictMode 的 mount→cleanup→mount 用延迟一拍规避重复占位。 */
  useEffect(() => {
    mountedRef.current = true;
    const timer = window.setTimeout(() => {
      void createSession(prefix);
    }, 0);
    return () => {
      window.clearTimeout(timer);
      mountedRef.current = false;
      generationRef.current += 1;
      const current = sessionRef.current;
      if (current) void closeQaPlaygroundSession(current.id).catch(() => {});
    };
    // 只在挂载时创建一次；重新调试由父组件卸载后重新挂载
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /* 轮询会话状态，直到 ready / failed */
  useEffect(() => {
    if (!session) return;
    let cancelled = false;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const next = await getQaPlaygroundSession(session.id);
        if (cancelled) return;
        setStatus(next);
        setStatusError(null);
        if (next.status !== "ready" && next.status !== "failed" && next.status !== "idle") {
          timer = window.setTimeout(() => void poll(), 1000);
        }
      } catch (e: any) {
        if (cancelled) return;
        setStatusError(e?.message || String(e));
        // 网络抖动/临时错误不能让会话状态轮询永久停摆；下一拍自动重试
        timer = window.setTimeout(() => void poll(), 1000);
      }
    };
    void poll();
    return () => {
      cancelled = true;
      if (timer != null) window.clearTimeout(timer);
    };
  }, [session]);

  /* 弹窗开着时定时续命；直接关标签页时用 keepalive 释放会话 */
  useEffect(() => {
    if (!session) return;
    const timer = window.setInterval(() => {
      void keepaliveQaPlaygroundSession(session.id).catch(() => {});
    }, 30000);
    const onPageHide = () => {
      const token = localStorage.getItem("vega_token");
      void fetch(`${qaBase}/api/playground/sessions/${encodeURIComponent(session.id)}`, {
        method: "DELETE",
        keepalive: true,
        headers: token ? { Authorization: `Bearer ${token}` } : undefined,
      }).catch(() => {});
    };
    window.addEventListener("pagehide", onPageHide);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("pagehide", onPageHide);
    };
  }, [session]);

  const targetOrigin = useCallback(() => {
    const url = sessionRef.current?.url;
    if (!url) return window.location.origin;
    try {
      return new URL(absolute(url), window.location.href).origin;
    } catch {
      return window.location.origin;
    }
  }, []);

  const sendPrompts = useCallback(() => {
    if (promptsSent.current || promptsRef.current.length === 0) return;
    const frame = iframeRef.current?.contentWindow;
    if (!frame) return;
    promptsSent.current = true;
    frame.postMessage({ type: "qa-prefix", prompts: promptsRef.current }, targetOrigin());
  }, [targetOrigin]);

  useEffect(() => {
    function onMessage(event: MessageEvent) {
      if (!iframeRef.current?.contentWindow || event.source !== iframeRef.current.contentWindow) return;
      if (event.origin !== targetOrigin()) return;
      const data = event.data as
        | {
            type?: string;
            index?: number;
            status?: string;
            error?: string;
            stopped?: boolean;
            resumeFrom?: number;
          }
        | undefined;
      if (!data || typeof data !== "object") return;
      if (data.type === "qa-playground-ready") {
        sendPrompts();
        return;
      }
      if (data.type === "qa-prefix-progress" && typeof data.index === "number") {
        if (data.status === "start") {
          setPrefixStopped(false);
          setStopping(false);
        }
        if (data.status === "stopped") setStopping(false);
        setPromptProgress((prev) => ({
          ...prev,
          [data.index as number]: {
            status: (data.status as ProgressStatus) ?? "start",
            error: data.error,
          },
        }));
        return;
      }
      if (data.type === "qa-prefix-done") {
        setStopping(false);
        if (data.stopped) {
          setPrefixStopped(true);
          setResumeFrom(typeof data.resumeFrom === "number" ? data.resumeFrom : 0);
          setPrefixError(null);
          return;
        }
        setResumeFrom(null);
        if (data.error) setPrefixError(data.error);
        const current = sessionRef.current;
        if (current && !completionSent.current) {
          completionSent.current = true;
          void completeQaPlaygroundSession(current.id).catch(() => {});
        }
      }
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [sendPrompts, targetOrigin]);

  // 弹层焦点圈定、Esc 关闭与焦点归还；与 body 滚动锁一起只在打开时生效
  useFocusTrap(open, panelRef, { onEscape: onHide });
  useEffect(() => {
    if (!open) return;
    return lockBodyScroll();
  }, [open]);

  const stopReplay = () => {
    iframeRef.current?.contentWindow?.postMessage({ type: "qa-stop" }, targetOrigin());
    setStopping(true);
  };

  const resumeReplay = () => {
    if (resumeFrom === null || replayRunning) return;
    iframeRef.current?.contentWindow?.postMessage(
      { type: "qa-resume", from: resumeFrom },
      targetOrigin(),
    );
    setResumeFrom(null);
    setPrefixStopped(false);
  };

  const retryStep = (index: number) => {
    const item = prompts[index];
    if (!item) return;
    setPromptProgress((prev) => ({
      ...prev,
      [index]: { status: "start" },
    }));
    iframeRef.current?.contentWindow?.postMessage(
      { type: "qa-exec", item, index },
      targetOrigin(),
    );
  };

  const handleTerminate = async () => {
    const current = sessionRef.current;
    if (!current) {
      onTerminate();
      return;
    }
    setClosing(true);
    try {
      await closeQaPlaygroundSession(current.id).catch(() => {});
    } finally {
      // 已经手动释放，避免卸载清理再发一次 DELETE
      sessionRef.current = null;
      setSession(null);
      setClosing(false);
      onTerminate();
    }
  };

  const releaseMine = async () => {
    try {
      const released = await releaseMyQaPlaygroundSessions();
      toast.success(t("qa.playground.released", { n: released.released }));
      setError(null);
      await createSession(prefix);
    } catch (e: any) {
      setError(e?.message || String(e));
    }
  };

  const released = Boolean(session) && status?.status === "idle";
  const ready = status?.status === "ready";
  const preparing =
    Boolean(session) && !statusError && !ready && status?.status !== "failed" && !released;
  const failed = status?.status === "failed" || released;
  const frameSrc = session
    ? `${absolute(session.url)}${session.url.includes("?") ? "&" : "?"}qa_prompt=${encodeURIComponent(prompt)}`
    : undefined;
  const statusText: Record<ProgressStatus, string> = {
    start: t("qa.case.debugProgressStart"),
    ok: t("qa.case.debugProgressOk"),
    fail: t("qa.case.debugProgressFail"),
    skip: t("qa.case.debugProgressSkip"),
    stopped: t("qa.case.debugProgressStopped"),
  };

  if (typeof document === "undefined") return null;

  return createPortal(
    <div
      className={
        open
          ? "fixed inset-0 z-[var(--z-modal)] flex items-center justify-center bg-black/50 p-3 sm:p-6"
          : "hidden"
      }
      data-testid="qa-debug-overlay"
    >
      <div
        ref={panelRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={t("qa.case.debugTitle")}
        data-testid="qa-debug-modal"
        className="flex h-[min(88vh,900px)] min-h-[420px] w-full max-w-[1280px] flex-col overflow-hidden rounded-xl border border-border bg-card shadow-2xl"
      >
        <header className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-2">
          <Bug className="size-4 text-primary" />
          <h2 className="m-0 text-[0.875rem] font-semibold text-foreground">
            {t("qa.case.debugTitle")}
          </h2>
          <button
            type="button"
            onClick={onHide}
            title={t("qa.common.close")}
            aria-label={t("qa.common.close")}
            className="ml-auto grid size-7 place-items-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <X className="size-4" />
          </button>
        </header>

        {/* 元信息压成一行，给下方调试浏览器留足高度 */}
        <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-0.5 border-b border-border px-4 py-1.5 text-[0.6875rem] text-muted-foreground">
          <span className="max-w-[240px] truncate" title={featureName}>
            {t("qa.case.debugFeature")}：
            <span className="text-foreground">{featureName || "—"}</span>
          </span>
          <span className="max-w-[240px] truncate" title={caseTitle}>
            {t("qa.case.aiNameLabel")}：
            <span className="text-foreground">{caseTitle || "—"}</span>
          </span>
          <span className="max-w-[220px] truncate" title={caseName}>
            {t("qa.case.debugCase")}：
            <span className="text-foreground">{caseName || "—"}</span>
          </span>
          <span>{t("qa.case.debugStepNo", { n: stepNo })}</span>
          <span className="min-w-0 truncate" title={pageUrl}>
            {t("qa.case.debugPage")}：
            <span className="font-mono text-foreground">{pageUrl || "—"}</span>
          </span>
        </div>

        <div className="thin-scroll flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto px-4 py-2.5 md:flex-row md:overflow-hidden">
          <aside className="flex min-h-0 min-w-0 flex-col gap-2 md:w-[300px] md:shrink-0">
            {error && (
              <div
                role="alert"
                className="flex shrink-0 items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 px-3 py-2 text-[0.75rem] text-danger"
              >
                <XCircle className="mt-0.5 size-4 shrink-0" />
                <div className="min-w-0 flex-1">
                  <div className="font-medium">{t("qa.case.debugFailedTitle")}</div>
                  <div className="mt-0.5 break-words">{error}</div>
                </div>
                <button
                  type="button"
                  onClick={() => void releaseMine()}
                  className="shrink-0 rounded-md border border-danger/40 bg-card px-2 py-1 text-[0.6875rem] text-danger hover:bg-danger/10"
                >
                  {t("qa.case.debugReleaseMine")}
                </button>
              </div>
            )}
            {statusError && (
              <div
                role="alert"
                className="flex shrink-0 items-center gap-2 rounded-lg border border-danger/30 bg-danger/5 px-3 py-2 text-[0.75rem] text-danger"
              >
                <XCircle className="size-4 shrink-0" />
                <span className="min-w-0 flex-1 break-words">
                  {t("qa.case.debugFailedTitle")}：{statusError}
                </span>
              </div>
            )}
            {creating && !session && (
              <div className="flex shrink-0 items-center gap-2 rounded-lg bg-muted/50 px-3 py-2 text-[0.75rem] text-muted-foreground">
                <Loader2 className="size-4 shrink-0 animate-spin" />
                {t("qa.case.debugPreparing")}
              </div>
            )}
            {preparing && !error && (
              <div className="flex shrink-0 items-center gap-2 rounded-lg bg-muted/50 px-3 py-2 text-[0.75rem] text-muted-foreground">
                <Loader2 className="size-4 shrink-0 animate-spin" />
                {t("qa.case.debugPreparing")}
              </div>
            )}
            {failed && !error && (
              <div className="flex shrink-0 flex-wrap items-center gap-2 rounded-lg border border-danger/30 bg-danger/5 px-3 py-2 text-[0.75rem] text-danger">
                <XCircle className="size-4 shrink-0" />
                <span className="min-w-0 flex-1">
                  {status?.error || t("qa.case.debugSessionGone")}
                </span>
                <button
                  type="button"
                  onClick={() => void createSession(prefix)}
                  className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-1 text-[0.6875rem] text-foreground hover:border-primary/40"
                >
                  <RotateCw className="size-3" />
                  {t("qa.case.debugRetry")}
                </button>
              </div>
            )}
            {prefixError && (
              <div
                role="alert"
                className="flex shrink-0 items-center gap-2 rounded-lg border border-danger/30 bg-danger/5 px-3 py-2 text-[0.75rem] text-danger"
              >
                <XCircle className="size-4 shrink-0" />
                <span className="min-w-0 flex-1 break-words">{prefixError}</span>
              </div>
            )}

            <div className="shrink-0 rounded-lg border border-border bg-background/40 px-3 py-2">
              <div
                data-testid="qa-debug-prompt"
                className="thin-scroll max-h-[110px] overflow-y-auto break-words text-[0.75rem] leading-snug text-foreground"
              >
                {prompt}
              </div>
            </div>

            {prompts.length > 0 && (
              <section className="flex min-h-0 flex-col overflow-hidden rounded-lg border border-border bg-background/40 md:flex-1">
                <header className="flex shrink-0 items-center gap-2 border-b border-border px-3 py-1.5 text-[0.6875rem] text-muted-foreground">
                  <span>{t("qa.case.debugReplay", { n: prompts.length })}</span>
                  {replayRunning && (
                    <button
                      type="button"
                      onClick={stopReplay}
                      disabled={stopping}
                      className="ml-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[0.6875rem] text-danger hover:bg-danger/10 disabled:opacity-50"
                    >
                      <Square className="size-3" />
                      {t("qa.case.debugStopReplay")}
                    </button>
                  )}
                  {prefixStopped && resumeFrom !== null && !replayRunning && (
                    <button
                      type="button"
                      onClick={resumeReplay}
                      className="ml-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[0.6875rem] text-primary hover:bg-primary/10"
                    >
                      <RotateCw className="size-3" />
                      {t("qa.case.debugResumeReplay")}
                    </button>
                  )}
                </header>
                <ul className="thin-scroll m-0 max-h-[200px] list-none space-y-0.5 overflow-y-auto p-2 md:max-h-none md:min-h-0 md:flex-1">
                  {prompts.map((item, index) => {
                    const progress = promptProgress[index];
                    const st = progress?.status;
                    return (
                      <li
                        key={index}
                        data-testid="qa-debug-prompt-item"
                        className="flex items-start gap-2 rounded px-1.5 py-1 text-[0.75rem]"
                      >
                        <span className="mt-0.5 w-5 shrink-0 text-right font-mono text-[0.6875rem] text-muted-foreground">
                          {index + 1}
                        </span>
                        {st === "start" ? (
                          <Loader2 className="mt-0.5 size-3.5 shrink-0 animate-spin text-primary" />
                        ) : st === "ok" ? (
                          <CheckCircle2 className="mt-0.5 size-3.5 shrink-0 text-success" />
                        ) : st === "fail" ? (
                          <XCircle className="mt-0.5 size-3.5 shrink-0 text-danger" />
                        ) : st === "skip" || st === "stopped" ? (
                          <MinusCircle className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
                        ) : (
                          <span className="mt-1.5 size-1.5 shrink-0 rounded-full bg-muted-foreground/40" />
                        )}
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="rounded bg-muted/70 px-1.5 py-0.5 font-mono text-[0.625rem] text-muted-foreground">
                              {item.node || item.type}
                            </span>
                            <span className="break-words text-foreground">
                              {item.prompt || item.reason || item.type}
                            </span>
                          </div>
                          {st && (
                            <div
                              className={`mt-0.5 text-[0.6875rem] ${
                                st === "fail"
                                  ? "text-danger"
                                  : st === "ok"
                                    ? "text-success"
                                    : "text-muted-foreground"
                              }`}
                            >
                              {statusText[st]}
                              {progress?.error ? ` — ${progress.error}` : ""}
                            </div>
                          )}
                        </div>
                        {st === "fail" && (
                          <button
                            type="button"
                            onClick={() => retryStep(index)}
                            title={t("qa.case.debugRetryStep")}
                            className="shrink-0 rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                          >
                            <RotateCw className="size-3" />
                          </button>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </section>
            )}
          </aside>

          {/* 右侧调试浏览器铺满剩余高度；只有回放列表内部滚动 */}
          <main className="flex min-h-0 min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-background md:flex-1">
            <div className="flex shrink-0 items-center gap-2 border-b border-border px-3 py-1.5 text-[0.6875rem] text-muted-foreground">
              <span>{t("qa.case.debugPane")}</span>
              {ready && session && frameSrc && (
                <a
                  href={frameSrc}
                  target="_blank"
                  rel="noreferrer"
                  className="ml-auto inline-flex items-center gap-1 text-primary hover:underline"
                >
                  <ExternalLink className="size-3" />
                  {t("qa.playground.openWindow")}
                </a>
              )}
            </div>
            {ready && session && frameSrc ? (
              <iframe
                key={frameKey}
                ref={iframeRef}
                title={t("qa.case.debugTitle")}
                src={frameSrc}
                data-testid="qa-debug-iframe"
                className="block min-h-[320px] w-full flex-1 border-0 bg-white"
              />
            ) : (
              <div className="flex min-h-[320px] flex-1 flex-col items-center justify-center gap-2 p-4 text-center text-[0.75rem] text-muted-foreground">
                {failed ? (
                  <>
                    <XCircle className="size-5 text-danger" />
                    <span>{status?.error || t("qa.case.debugSessionGone")}</span>
                  </>
                ) : error ? (
                  <>
                    <XCircle className="size-5 text-danger" />
                    <span>{t("qa.case.debugFailedTitle")}</span>
                  </>
                ) : (
                  <>
                    <Loader2 className="size-5 animate-spin" />
                    <span>{t("qa.case.debugPreparing")}</span>
                  </>
                )}
              </div>
            )}
          </main>
        </div>

        <footer className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-border px-4 py-2">
          <span className="mr-auto text-[0.6875rem] text-muted-foreground">
            {t("qa.case.debugHideNote")}
          </span>
          <Button size="sm" variant="outline" className="rounded-lg" onClick={onHide}>
            {t("qa.common.close")}
          </Button>
          <Button
            size="sm"
            className="rounded-lg"
            onClick={() => void handleTerminate()}
            disabled={closing}
          >
            {closing ? <Loader2 className="size-3.5 animate-spin" /> : null}
            {t("qa.case.debugTerminate")}
          </Button>
        </footer>
      </div>
    </div>,
    document.body,
  );
}
