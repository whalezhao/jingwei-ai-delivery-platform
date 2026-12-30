import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { RefreshCw } from "lucide-react";
import type { MsgKey } from "../../i18n";
import Badge, { type BadgeTone } from "../../ui/Badge";
import { Button } from "../../components/motion/button/index";
import { cn } from "@/lib/utils";
import { fmtDur as fmtDurLib, fmtTime as fmtTimeLib } from "../../lib/time";
import { QA_DEFAULT_ENV } from "../../lib/qaEnvs";

/* ------------------------------------------------------------------ 子站导航 */

/** QA 子站导航：与 aster-qa 的侧栏分组对应，经纬里收成一条横向 pill 导航。 */
const QA_NAV: { to: string; key: MsgKey; match: string[] }[] = [
  { to: "/qa", key: "qa.nav.home", match: ["/qa"] },
  { to: "/qa/features", key: "qa.nav.features", match: ["/qa/features", "/qa/cases"] },
  { to: "/qa/tasks", key: "qa.nav.tasks", match: ["/qa/tasks"] },
  {
    to: "/qa/executions",
    key: "qa.nav.executions",
    match: ["/qa/executions", "/qa/batches", "/qa/runs"],
  },
  { to: "/qa/stats", key: "qa.nav.stats", match: ["/qa/stats"] },
  { to: "/qa/flows", key: "qa.nav.flows", match: ["/qa/flows"] },
  {
    to: "/qa/debuggers",
    key: "qa.nav.debuggers",
    match: ["/qa/debuggers", "/qa/playground"],
  },
  { to: "/qa/workers", key: "qa.nav.workers", match: ["/qa/workers"] },
];

export function QaNav({ className }: { className?: string }) {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  // 最长前缀优先：/qa/executions/1 属于「执行记录」，不会命中「总览 /qa」
  const active = QA_NAV.filter((item) =>
    item.match.some((m) => pathname === m || pathname.startsWith(`${m}/`)),
  ).sort((a, b) => {
    const al = Math.max(...a.match.map((m) => (pathname.startsWith(m) ? m.length : 0)));
    const bl = Math.max(...b.match.map((m) => (pathname.startsWith(m) ? m.length : 0)));
    return bl - al;
  })[0];

  return (
    <nav
      aria-label={t("qa.nav.aria")}
      className={cn(
        "mb-4 flex items-center gap-1 overflow-x-auto rounded-xl border border-border bg-card p-1",
        className,
      )}
    >
      {QA_NAV.map((item) => {
        const on = active?.to === item.to;
        return (
          <Link
            key={item.to}
            to={item.to}
            className={cn(
              "whitespace-nowrap rounded-lg px-3 py-1.5 text-[0.8125rem] transition-colors",
              on
                ? "bg-primary/10 font-medium text-primary"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {t(item.key)}
          </Link>
        );
      })}
    </nav>
  );
}

/* ------------------------------------------------------------------ 数据加载 */

/**
 * 异步加载：deps 变化重新拉取；pollMs>0 时后台静默轮询（页面不可见暂停、不重入）。
 * - loading：首屏/切换查询条件时为 true，轮询刷新不会置位（空列表不再每几秒闪「加载中」）
 * - refreshing：仅手动 reload() 时为 true（刷新按钮只在自己被点时转圈）
 */
export function useQaData<T>(
  fetcher: () => Promise<T>,
  deps: unknown[],
  opts: { initial: T; pollMs?: number; pollWhen?: (data: T) => boolean },
) {
  const [data, setData] = useState<T>(opts.initial);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const seqRef = useRef(0);
  const inFlightRef = useRef(false);
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      seqRef.current += 1;
      inFlightRef.current = false;
    };
  }, []);

  const run = useCallback((mode: "initial" | "manual" | "poll") => {
    // 轮询遇到上一次请求未返回就跳过，避免并发叠加
    if (mode === "poll" && inFlightRef.current) return Promise.resolve();
    const seq = ++seqRef.current;
    inFlightRef.current = true;
    if (mode === "initial") setLoading(true);
    else if (mode === "manual") setRefreshing(true);
    return fetcherRef
      .current()
      .then((next) => {
        if (!aliveRef.current || seq !== seqRef.current) return;
        setData(next);
        setError(null);
        setErrorStatus(null);
      })
      .catch((e: any) => {
        if (!aliveRef.current || seq !== seqRef.current) return;
        setError(e?.message || String(e));
        setErrorStatus(typeof e?.status === "number" ? e.status : null);
      })
      .finally(() => {
        if (!aliveRef.current || seq !== seqRef.current) return;
        inFlightRef.current = false;
        setLoading(false);
        setRefreshing(false);
      });
  }, []);

  const depsKey = JSON.stringify(deps);
  useEffect(() => {
    void run("initial");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [depsKey]);

  const pollEnabled = !!opts.pollMs && (opts.pollWhen ? opts.pollWhen(data) : true);
  useHiddenPolling(() => run("poll"), opts.pollMs ?? 0, pollEnabled);

  const reload = useCallback(() => {
    void run("manual");
  }, [run]);
  return { data, setData, loading, refreshing, error, errorStatus, reload };
}

/** 后台轮询：document.hidden 时跳过，上一次未完不重入，重新可见立即补跑。 */
export function useHiddenPolling(
  fn: () => void | Promise<void>,
  ms: number,
  enabled: boolean,
  /** hiddenPause=false：标签页隐藏时也照常发（如会话 keepalive 心跳），仍防重入 */
  opts?: { hiddenPause?: boolean },
) {
  const hiddenPause = opts?.hiddenPause !== false;
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const runningRef = useRef(false);
  const seqRef = useRef(0);
  useEffect(() => {
    if (!enabled || !(ms > 0)) return;
    let cancelled = false;
    let timer: number | undefined;
    const tick = () => {
      if (cancelled || (hiddenPause && document.hidden) || runningRef.current) return;
      const seq = ++seqRef.current;
      const guardMs = Math.max(30_000, ms + 5_000);
      runningRef.current = true;
      const guard = window.setTimeout(() => {
        if (seq === seqRef.current) runningRef.current = false;
      }, guardMs);
      const release = () => {
        window.clearTimeout(guard);
        if (seq === seqRef.current) runningRef.current = false;
      };
      Promise.resolve()
        .then(() => fnRef.current())
        .catch(() => {})
        .finally(release);
    };
    const schedule = () => {
      timer = window.setTimeout(() => {
        if (!hiddenPause || !document.hidden) tick();
        schedule();
      }, ms);
    };
    const onVisibility = () => {
      if (!hiddenPause || cancelled || document.hidden) return;
      tick();
      if (timer !== undefined) clearTimeout(timer);
      schedule();
    };
    schedule();
    if (hiddenPause) document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      runningRef.current = false;
      seqRef.current += 1;
      if (timer !== undefined) clearTimeout(timer);
      if (hiddenPause) document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [enabled, ms, hiddenPause]);
}

/** 轮询开关：有进行中的执行时才开（页面不可见时暂停）。 */
export function usePolling(active: boolean, intervalMs = 4000): number {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!active) return;
    let timer: number | undefined;
    const schedule = () => {
      timer = window.setTimeout(() => {
        if (!document.hidden) setTick((n) => n + 1);
        schedule();
      }, intervalMs);
    };
    const onVisibility = () => {
      if (document.hidden) return;
      setTick((n) => n + 1);
      if (timer !== undefined) clearTimeout(timer);
      schedule();
    };
    schedule();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      if (timer !== undefined) clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [active, intervalMs]);
  return tick;
}

/* ------------------------------------------------------------------ 展示原件 */

export function Card({
  title,
  extra,
  children,
  className,
  bodyClassName,
  headerClassName,
}: {
  title?: ReactNode;
  extra?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
  headerClassName?: string;
}) {
  return (
    <section className={cn("rounded-xl border border-border bg-card", className)}>
      {(title || extra) && (
        <header
          className={cn(
            "flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3",
            headerClassName,
          )}
        >
          <div className="text-[0.8125rem] font-medium text-foreground">{title}</div>
          {extra}
        </header>
      )}
      <div className={cn("p-4", bodyClassName)}>{children}</div>
    </section>
  );
}

export function Kpi({
  label,
  value,
  hint,
  tone = "neutral",
  compact = false,
}: {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  tone?: "neutral" | "success" | "danger" | "warning" | "info";
  /** 紧凑模式：一屏仪表盘里压低卡片高度，hint 单行截断 */
  compact?: boolean;
}) {
  const toneCls: Record<string, string> = {
    neutral: "text-foreground",
    success: "text-success",
    danger: "text-danger",
    warning: "text-warning",
    info: "text-primary",
  };
  return (
    <div className={cn("rounded-xl border border-border bg-card", compact ? "px-3 py-2" : "px-4 py-3")}>
      <div className="truncate text-[0.75rem] text-muted-foreground" title={typeof label === "string" ? label : undefined}>
        {label}
      </div>
      <div className={cn("font-semibold tabular-nums", compact ? "mt-0.5 text-lg leading-7" : "mt-1 text-[1.375rem]", toneCls[tone])}>
        {value}
      </div>
      {hint != null && (
        <div
          className={cn("text-[0.75rem] text-muted-foreground", compact ? "mt-0.5 truncate" : "mt-1")}
          title={typeof hint === "string" ? hint : undefined}
        >
          {hint}
        </div>
      )}
    </div>
  );
}

export const BATCH_STATUS: Record<string, [BadgeTone, MsgKey]> = {
  draft: ["neutral", "qa.status.draft"],
  empty: ["neutral", "qa.status.draft"],
  queued: ["neutral", "qa.status.queued"],
  running: ["info", "qa.status.running"],
  completed: ["success", "qa.status.completed"],
  completed_with_failures: ["warning", "qa.status.completed_with_failures"],
  partial: ["warning", "qa.status.completed_with_failures"],
  excluded: ["neutral", "qa.status.cancelled"],
  succeeded: ["success", "qa.status.completed"],
  failed: ["danger", "qa.status.failed"],
  cancelled: ["neutral", "qa.status.cancelled"],
  cancelled_by_user: ["neutral", "qa.status.cancelled"],
  timeout: ["danger", "qa.status.failed"],
  timed_out: ["danger", "qa.status.failed"],
  parse_failed: ["danger", "qa.status.failed"],
  pending: ["neutral", "qa.status.queued"],
  preparing: ["info", "qa.status.running"],
  parsing: ["info", "qa.status.running"],
  blocked: ["warning", "qa.status.blocked"],
  skipped: ["neutral", "qa.status.skipped"],
};

export function BatchStatus({ status }: { status: string }) {
  const { t } = useTranslation();
  const pair = BATCH_STATUS[status];
  return <Badge tone={pair?.[0] ?? "neutral"}>{pair ? t(pair[1]) : status}</Badge>;
}

/** 执行（run）状态：与批次状态区分 succeeded/timed_out 的文案；其余复用 BATCH_STATUS。 */
export const RUN_STATUS: Record<string, [BadgeTone, MsgKey]> = {
  ...BATCH_STATUS,
  preparing: ["info", "qa.runStatus.preparing"],
  parsing: ["info", "qa.runStatus.parsing"],
  succeeded: ["success", "qa.runStatus.succeeded"],
  timed_out: ["danger", "qa.runStatus.timed_out"],
};

export function RunStatusBadge({ status }: { status: string }) {
  const { t } = useTranslation();
  const pair = RUN_STATUS[status];
  return <Badge tone={pair?.[0] ?? "neutral"}>{pair ? t(pair[1]) : status || "—"}</Badge>;
}

/** AI 评估结论 / 逐条诊断归属 / 功能分期 / 报告状态 / 调试台状态：全部收口在此，页面不再各留一份 map。 */
export const VERDICT_META: Record<string, [BadgeTone, MsgKey]> = {
  healthy: ["success", "qa.exec.vHealthy"],
  risky: ["warning", "qa.exec.vRisky"],
  needs_attention: ["danger", "qa.exec.vAttention"],
};

export function VerdictBadge({ verdict }: { verdict?: string | null }) {
  const { t } = useTranslation();
  if (!verdict) return null;
  const pair = VERDICT_META[verdict];
  return <Badge tone={pair?.[0] ?? "neutral"}>{pair ? t(pair[1]) : verdict}</Badge>;
}

export const OWNER_META: Record<string, [BadgeTone, MsgKey]> = {
  case: ["info", "qa.exec.ownerCase"],
  product: ["danger", "qa.exec.ownerProduct"],
  env: ["neutral", "qa.exec.ownerEnv"],
};

export function OwnerBadge({ owner }: { owner?: string | null }) {
  const { t } = useTranslation();
  if (!owner) return null;
  const pair = OWNER_META[owner];
  return <Badge tone={pair?.[0] ?? "neutral"}>{pair ? t(pair[1]) : owner}</Badge>;
}

export const STAGE_META: Record<string, [BadgeTone, MsgKey]> = {
  in_iteration: ["info", "qa.feature.stageIteration"],
  released: ["success", "qa.feature.stageReleased"],
};

export function StageBadge({ stage }: { stage?: string | null }) {
  const { t } = useTranslation();
  if (!stage) return <>—</>;
  const pair = STAGE_META[stage];
  return <Badge tone={pair?.[0] ?? "neutral"}>{pair ? t(pair[1]) : stage}</Badge>;
}

export const REPORT_STATUS: Record<string, [BadgeTone, MsgKey]> = {
  passed: ["success", "qa.report.stPassed"],
  success: ["success", "qa.report.stPassed"],
  failed: ["danger", "qa.report.stFailed"],
  warning: ["warning", "qa.report.stWarning"],
  "not-run": ["neutral", "qa.report.stNotRun"],
  skipped: ["neutral", "qa.report.stNotRun"],
};

export function ReportStatusBadge({ status }: { status?: string | null }) {
  const { t } = useTranslation();
  if (!status) return <Badge tone="neutral">—</Badge>;
  const pair = REPORT_STATUS[status];
  if (pair) return <Badge tone={pair[0]}>{t(pair[1])}</Badge>;
  if (RUN_STATUS[status]) return <RunStatusBadge status={status} />;
  return <Badge tone="neutral">{status}</Badge>;
}

export const PLAYGROUND_STATUS: Record<string, [BadgeTone, MsgKey]> = {
  idle: ["neutral", "qa.playground.statusIdle"],
  starting: ["info", "qa.playground.statusStarting"],
  ready: ["success", "qa.playground.statusReady"],
  busy: ["info", "qa.playground.busy"],
  failed: ["danger", "qa.playground.statusFailed"],
  offline: ["danger", "qa.playground.offline"],
};

export function PlaygroundStatusBadge({ status }: { status?: string | null }) {
  const { t } = useTranslation();
  const value = status || "starting";
  const pair = PLAYGROUND_STATUS[value];
  return <Badge tone={pair?.[0] ?? "neutral"}>{pair ? t(pair[1]) : value}</Badge>;
}

export function FailureKindBadge({ kind }: { kind?: string | null }) {
  const { t } = useTranslation();
  if (!kind) return <>—</>;
  return <Badge tone="warning">{failureKindLabel(t, kind)}</Badge>;
}

export const CHANGE_SOURCE_KEYS: Record<string, MsgKey> = {
  manual: "qa.case.sourceManual",
  ai: "qa.case.sourceAi",
  ai_fix: "qa.case.sourceAiFix",
  rollback: "qa.case.sourceRollback",
  seed: "qa.case.sourceSeed",
};

export function ChangeSourceBadge({ source }: { source?: string | null }) {
  const { t } = useTranslation();
  if (!source) return <Badge tone="neutral">—</Badge>;
  const key = CHANGE_SOURCE_KEYS[source];
  return <Badge tone="neutral">{key ? t(key) : source}</Badge>;
}

/** 统计页状态分布 / 需求覆盖状态：收口在此供 QaStats 使用。 */
export const STATUS_BREAKDOWN_KEYS: Record<string, MsgKey> = {
  all_passed: "qa.stats.statusBreakdown.all_passed",
  with_failures: "qa.stats.statusBreakdown.with_failures",
  exec_failed: "qa.stats.statusBreakdown.exec_failed",
  excluded: "qa.stats.statusBreakdown.excluded",
  interrupted: "qa.stats.statusBreakdown.interrupted",
};

export const COVERAGE_META: Record<string, [BadgeTone, MsgKey]> = {
  covered: ["success", "qa.stats.covCovered"],
  partial: ["warning", "qa.stats.covPartial"],
  failed: ["danger", "qa.stats.covFailed"],
  infra: ["warning", "qa.stats.covInfra"],
  not_run: ["neutral", "qa.stats.covNotRun"],
  gap: ["danger", "qa.stats.covGap"],
};

export function CoverageStatusBadge({ status }: { status?: string | null }) {
  const { t } = useTranslation();
  if (!status) return <Badge tone="neutral">—</Badge>;
  const pair = COVERAGE_META[status];
  return <Badge tone={pair?.[0] ?? "neutral"}>{pair ? t(pair[1]) : status}</Badge>;
}

export const TRIGGER_TONE: Record<string, BadgeTone> = {
  manual: "neutral",
  regression: "info",
  rerun: "warning",
  requirement: "violet",
  deployment: "success",
  schedule: "info",
  ci: "info",
};

export const TRIGGER_KEY: Record<string, MsgKey> = {
  manual: "qa.trigger.manual",
  regression: "qa.trigger.regression",
  rerun: "qa.trigger.rerun",
  requirement: "qa.trigger.requirement",
  deployment: "qa.trigger.deployment",
  schedule: "qa.trigger.schedule",
  ci: "qa.trigger.ci",
};

export function TriggerBadge({ trigger }: { trigger: string }) {
  const { t } = useTranslation();
  const key = TRIGGER_KEY[trigger];
  return <Badge tone={TRIGGER_TONE[trigger] ?? "neutral"}>{key ? t(key) : trigger || "—"}</Badge>;
}

export function Progress({
  passed,
  failed = 0,
  total,
  className,
}: {
  passed: number;
  failed?: number;
  total: number;
  className?: string;
}) {
  const { t } = useTranslation();
  const ok = total > 0 ? Math.min(100, (passed / total) * 100) : 0;
  const bad = total > 0 ? Math.min(100 - ok, (failed / total) * 100) : 0;
  const label = `${passed}/${total}${failed > 0 ? t("qa.common.failedCount", { n: failed }) : ""}`;
  return (
    <div className={cn("flex min-w-0 items-center gap-1.5", className)} title={label}>
      <div className="h-1.5 w-8 shrink-0 overflow-hidden rounded-full bg-muted">
        <div className="flex h-full">
          <div className="h-full bg-success" style={{ width: `${ok}%` }} />
          <div className="h-full bg-danger" style={{ width: `${bad}%` }} />
        </div>
      </div>
      <span className="min-w-0 truncate whitespace-nowrap text-[0.75rem] tabular-nums text-muted-foreground">
        {passed}/{total}
        {failed > 0 && (
          <span className="ml-1 text-danger">{t("qa.common.failedCount", { n: failed })}</span>
        )}
      </span>
    </div>
  );
}

/** 需求关联：编号 + 标题，跳回需求详情。 */
export function ReqLink({
  id,
  code,
  title,
}: {
  id?: number | null;
  code?: string | null;
  title?: string | null;
}) {
  if (id == null) return <span className="text-muted-foreground">—</span>;
  const text = code ? `${code}${title ? ` ${title}` : ""}` : title || `#${id}`;
  return (
    <Link
      to={`/reqs/${id}`}
      title={text}
      className="inline-block max-w-full truncate text-primary hover:underline"
    >
      {text}
    </Link>
  );
}

export function Toolbar({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("mb-3 flex flex-wrap items-center gap-2", className)}>{children}</div>;
}

export function RefreshButton({ onClick, loading }: { onClick: () => void; loading?: boolean }) {
  const { t } = useTranslation();
  return (
    <Button variant="outline" size="sm" className="rounded-lg" onClick={onClick} disabled={loading}>
      <RefreshCw className={cn("size-3.5", loading && "animate-spin")} />
      {t("qa.common.refresh")}
    </Button>
  );
}

export function Hint({
  children,
  tone = "info",
  className,
}: {
  children: ReactNode;
  tone?: "info" | "warning" | "danger" | "success";
  className?: string;
}) {
  const cls: Record<string, string> = {
    info: "border-border bg-muted/40 text-muted-foreground",
    warning: "border-warning/30 bg-warning/10 text-warning",
    danger: "border-danger/30 bg-danger/10 text-danger",
    success: "border-success/30 bg-success/10 text-success",
  };
  return (
    <div className={cn("rounded-lg border px-3 py-2 text-[0.75rem]", cls[tone], className)}>
      {children}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="py-8 text-center text-[0.8125rem] text-muted-foreground">{children}</div>;
}

/** 内联加载失败提示 + 重试按钮（替代只弹 toast / 只显示一行错误）。 */
export function ErrorHint({
  error,
  errorStatus,
  onRetry,
  children,
}: {
  error?: string | null;
  errorStatus?: number | null;
  onRetry?: () => void;
  children?: ReactNode;
}) {
  const { t } = useTranslation();
  const forbidden = errorStatus === 403;
  if (forbidden) {
    return <Hint tone="warning">{t("qa.noPermissionHint")}</Hint>;
  }
  return (
    <Hint tone="danger">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0 break-words">
          {children ?? t("qa.unreachable")}
          {error ? `：${error}` : ""}
        </span>
        {onRetry && (
          <Button size="sm" variant="outline" className="rounded-lg" onClick={onRetry}>
            {t("common.retry")}
          </Button>
        )}
      </div>
    </Hint>
  );
}

/**
 * QA 页面标准数据态包装：错误 → ErrorHint（403 固定为无权限持久提示，不给重试）、
 * 首次加载 → 加载中、空 → Empty/自定义空态、有数据 → children。
 * 页面已有数据时（如轮询刷新失败）仍保留 children，同时把错误条放在上方。
 */
export function QueryState({
  error,
  errorStatus,
  loading = false,
  empty = false,
  emptyText,
  onRetry,
  children,
  keepDataOnError = false,
}: {
  error?: string | null;
  errorStatus?: number | null;
  loading?: boolean;
  empty?: boolean;
  emptyText?: ReactNode;
  onRetry?: () => void;
  children: ReactNode;
  keepDataOnError?: boolean;
}) {
  const { t } = useTranslation();
  if (error) {
    const hint = <ErrorHint error={error} errorStatus={errorStatus} onRetry={onRetry} />;
    if (!keepDataOnError || empty) return hint;
    return (
      <>
        <div className="mb-3">{hint}</div>
        {children}
      </>
    );
  }
  if (loading && empty) {
    return <Hint>{t("qa.common.loading")}</Hint>;
  }
  if (empty) {
    return <Empty>{emptyText ?? t("common.noData")}</Empty>;
  }
  return <>{children}</>;
}

/** 时间：统一走 lib/time（naive UTC 按 UTC 解析后转本地时区）。 */
export function fmtWhen(iso?: string | null): string {
  return fmtTimeLib(iso);
}

/** 毫秒 → 1.2s / 3m 05s / 1h 02m */
export function fmtDur(ms?: number | null): string {
  return fmtDurLib(ms);
}

/** 失败原因（非用例问题）的短标签：i18n key 映射，由 failureKindLabel 翻译 */
export const FAILURE_KIND_KEYS: Record<string, MsgKey> = {
  // 后端真实产出值：qa/app/runner/parsers.py（ai_quota / ai_config / ai_service / network）、qa/worker.py（worker_lost）
  ai_quota: "qa.failureKind.ai_quota",
  ai_config: "qa.failureKind.ai_config",
  ai_service: "qa.failureKind.ai_service",
  worker_lost: "qa.failureKind.worker_lost",
  network: "qa.failureKind.network",
  environment: "qa.failureKind.environment",
  // 旧值别名（兼容历史数据）
  model_quota: "qa.failureKind.ai_quota",
  model_config: "qa.failureKind.ai_config",
  model_error: "qa.failureKind.ai_service",
  infra: "qa.failureKind.infra",
  worker: "qa.failureKind.worker_lost",
};

export function failureKindLabel(t: (k: MsgKey) => string, kind: string): string {
  const key = FAILURE_KIND_KEYS[kind];
  return key ? t(key) : kind;
}

/** 后端默认环境名（qa.app.environments.DEFAULT_ENVIRONMENT）；展示时映射为 i18n 文案 */
export { QA_DEFAULT_ENV };

export function envLabel(t: (k: MsgKey) => string, name?: string | null): string {
  return !name || name === QA_DEFAULT_ENV ? t("qa.env.default") : name;
}
