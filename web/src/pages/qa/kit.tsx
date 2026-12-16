import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Link, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { RefreshCw } from "lucide-react";
import type { MsgKey } from "../../i18n";
import Badge, { type BadgeTone } from "../../ui/Badge";
import { Button } from "../../components/motion/button/index";
import { cn } from "@/lib/utils";

/* ------------------------------------------------------------------ 子站导航 */

/** QA 子站导航：与 aster-qa 的侧栏分组对应，经纬里收成一条横向 pill 导航。 */
const QA_NAV: { to: string; key: MsgKey; match: string[] }[] = [
  { to: "/qa", key: "qa.nav.home", match: ["/qa"] },
  { to: "/qa/projects", key: "qa.nav.projects", match: ["/qa/projects"] },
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

export function QaNav() {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  // 最长前缀优先：/qa/projects/1 属于「系统」，不会命中「总览 /qa」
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
      className="mb-4 flex items-center gap-1 overflow-x-auto rounded-xl border border-border bg-card p-1"
    >
      {QA_NAV.map((item) => {
        const on = active?.to === item.to;
        return (
          <Link
            key={item.to}
            to={item.to}
            className={cn(
              "whitespace-nowrap rounded-lg px-3 py-1.5 text-[13px] transition-colors",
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

/** 简单的异步加载：deps 变化重新拉取，可指定轮询间隔。 */
export function useQaData<T>(
  fetcher: () => Promise<T>,
  deps: unknown[],
  opts: { initial: T; pollMs?: number },
) {
  const [data, setData] = useState<T>(opts.initial);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  useEffect(() => {
    let alive = true;
    setLoading(true);
    fetcherRef
      .current()
      .then((next) => {
        if (!alive) return;
        setData(next);
        setError(null);
      })
      .catch((e: any) => {
        if (alive) setError(e?.message || String(e));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);

  useEffect(() => {
    if (!opts.pollMs) return;
    const id = window.setInterval(() => setTick((n) => n + 1), opts.pollMs);
    return () => window.clearInterval(id);
  }, [opts.pollMs]);

  const reload = useCallback(() => setTick((n) => n + 1), []);
  return { data, setData, loading, error, reload };
}

/** 轮询开关：有进行中的执行时才开。 */
export function usePolling(active: boolean, intervalMs = 4000): number {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!active) return;
    const id = window.setInterval(() => setTick((n) => n + 1), intervalMs);
    return () => window.clearInterval(id);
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
}: {
  title?: ReactNode;
  extra?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section className={cn("rounded-xl border border-border bg-card", className)}>
      {(title || extra) && (
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
          <div className="text-[13px] font-medium text-foreground">{title}</div>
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
}: {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  tone?: "neutral" | "success" | "danger" | "warning" | "info";
}) {
  const toneCls: Record<string, string> = {
    neutral: "text-foreground",
    success: "text-success",
    danger: "text-danger",
    warning: "text-warning",
    info: "text-primary",
  };
  return (
    <div className="rounded-xl border border-border bg-card px-4 py-3">
      <div className="text-[12px] text-muted-foreground">{label}</div>
      <div className={cn("mt-1 text-[22px] font-semibold tabular-nums", toneCls[tone])}>
        {value}
      </div>
      {hint != null && <div className="mt-1 text-[12px] text-muted-foreground">{hint}</div>}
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
  return (
    <Badge tone={TRIGGER_TONE[trigger] ?? "neutral"}>
      {key ? t(key) : trigger || "—"}
    </Badge>
  );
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
  const ok = total > 0 ? Math.min(100, (passed / total) * 100) : 0;
  const bad = total > 0 ? Math.min(100 - ok, (failed / total) * 100) : 0;
  return (
    <div className={cn("flex items-center gap-2", className)}>
      <div className="h-1.5 w-[90px] overflow-hidden rounded-full bg-muted">
        <div className="flex h-full">
          <div className="h-full bg-success" style={{ width: `${ok}%` }} />
          <div className="h-full bg-danger" style={{ width: `${bad}%` }} />
        </div>
      </div>
      <span className="whitespace-nowrap text-[12px] tabular-nums text-muted-foreground">
        {passed}/{total}
        {failed > 0 && <span className="ml-1 text-danger">· {failed}失败</span>}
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
  return (
    <div className={cn("mb-3 flex flex-wrap items-center gap-2", className)}>{children}</div>
  );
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

export function Hint({ children, tone = "info" }: { children: ReactNode; tone?: "info" | "warning" | "danger" | "success" }) {
  const cls: Record<string, string> = {
    info: "border-border bg-muted/40 text-muted-foreground",
    warning: "border-warning/30 bg-warning/10 text-warning",
    danger: "border-danger/30 bg-danger/10 text-danger",
    success: "border-success/30 bg-success/10 text-success",
  };
  return (
    <div className={cn("rounded-lg border px-3 py-2 text-[12px]", cls[tone])}>{children}</div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="py-8 text-center text-[13px] text-muted-foreground">{children}</div>
  );
}

/** 时间：MM-DD HH:mm，跨年带年份。 */
export function fmtWhen(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const pad = (n: number) => String(n).padStart(2, "0");
  const sameYear = d.getFullYear() === new Date().getFullYear();
  const date = `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return sameYear ? date : `${d.getFullYear()}-${date}`;
}

/** 毫秒 → 1.2s / 3m 05s / 1h 02m */
export function fmtDur(ms?: number | null): string {
  if (ms == null || ms < 0) return "—";
  if (ms < 1000) return `${ms}ms`;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rs = s % 60;
  if (m < 60) return `${m}m ${String(rs).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${String(m % 60).padStart(2, "0")}m`;
}

/** 失败原因（非用例问题）的短标签 */
export const FAILURE_KIND_LABEL: Record<string, string> = {
  model_quota: "模型额度",
  model_config: "模型配置",
  model_error: "模型错误",
  network: "网络",
  infra: "基础设施",
  environment: "环境",
  worker: "执行器",
};
