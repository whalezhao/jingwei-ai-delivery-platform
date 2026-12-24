import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import Page from "../Page";
import { ErrorHint, QaNav } from "./qa/kit";
import { fmtTime, timeTitle } from "../lib/time";
import { isAdmin } from "../api";
import { dur, qa, type QaWorkerStatus } from "../qa";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge from "../ui/Badge";
import { toast } from "../ui/toast";
import { Button } from "../components/motion/button/index";
import { Input } from "../components/motion/input";
import { usePolling } from "../hooks/usePolling";
import InlineError from "../ui/InlineError";
import EmptyState from "../ui/EmptyState";

type Worker = QaWorkerStatus["workers"][number];

export default function QaWorkersPage() {
  const { t } = useTranslation();
  const [status, setStatus] = useState<QaWorkerStatus | null>(null);
  const [limit, setLimit] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [lastUpdated, setLastUpdated] = useState<number | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  const load = async (opts: { silent?: boolean; syncLimit?: boolean } = {}) => {
    if (!opts.silent) setLoading(true);
    try {
      const s = await qa<QaWorkerStatus>("/api/workers/status");
      setStatus(s);
      setError(null);
      setErrorStatus(null);
      setLastUpdated(Date.now());
      if (opts.syncLimit !== false) setLimit(String(s.max_concurrent_runs));
    } catch (e: any) {
      setError(e?.message || t("common.loadFailed"));
      setErrorStatus(typeof e?.status === "number" ? e.status : null);
    } finally {
      if (!opts.silent) setLoading(false);
    }
  };
  useEffect(() => {
    void load({ syncLimit: true });
  }, []);
  // worker 心跳/队列状态自动刷新；轮询不覆盖管理员正在编辑的并发上限输入
  usePolling(() => load({ silent: true, syncLimit: false }), 5000);

  const saveLimit = async () => {
    const n = Number(limit);
    if (!Number.isFinite(n) || n < 1 || n > 32) return;
    setBusy(true);
    setSaveError(null);
    try {
      await qa("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ max_concurrent_runs: n }),
      });
      toast.success(t("qa.common.saved"));
      void load({ silent: true, syncLimit: true });
    } catch (e: any) {
      setSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setBusy(false);
    }
  };

  const online =
    status?.workers.filter((w) => w.age_seconds <= (status?.worker_stale_seconds ?? 90)).length ?? 0;
  const stats: [string, string | number][] = [
    [t("qa.workers.online"), online],
    [t("qa.workers.stale"), status?.stale_workers ?? 0],
    [t("qa.workers.queued"), status?.queued_runs ?? 0],
    [t("qa.workers.active"), status?.active_runs ?? 0],
    [t("qa.workers.avg"), dur(status?.avg_duration_ms)],
    [
      t("qa.workers.oldest"),
      status?.oldest_queue_seconds != null ? `${status.oldest_queue_seconds}s` : "—",
    ],
  ];

  const columns: DataTableColumn<Worker>[] = [
    {
      title: "ID",
      dataIndex: "id",
      width: 110,
      sortable: true,
      render: (v) => <span className="font-mono text-[0.75rem]">{v.slice(0, 8)}</span>,
    },
    { title: t("qa.workers.hostname"), dataIndex: "hostname", sortable: true, render: (v) => v || "—" },
    {
      title: "PID",
      dataIndex: "pid",
      width: 90,
      render: (v) => <span className="font-mono text-[0.75rem]">{v ?? "—"}</span>,
    },
    { title: t("qa.workers.slots"), dataIndex: "slots", width: 80 },
    { title: t("qa.workers.active"), dataIndex: "active_runs", width: 90 },
    {
      title: t("qa.workers.heartbeat"),
      dataIndex: "age_seconds",
      width: 120,
      sortable: true,
      render: (v) => (
        <Badge tone={v <= (status?.worker_stale_seconds ?? 90) ? "success" : "danger"}>
          {v}s {t("qa.workers.ago")}
        </Badge>
      ),
    },
    {
      title: t("qa.batch.created"),
      dataIndex: "started_at",
      width: 180,
      sortable: true,
      render: (v) => (
        <span className="font-mono text-[0.75rem]" title={timeTitle(v)}>
          {fmtTime(v)}
        </span>
      ),
    },
  ];

  return (
    <Page
      title={t("qa.workers.title")}
      desc={t("qa.workers.desc")}
      actions={
        <Button variant="outline" size="sm" className="rounded-lg" onClick={() => void load({ syncLimit: true })}>
          <RefreshCw className="size-4" />
          {t("qa.common.refresh")}
        </Button>
      }
    >
      <QaNav />
      {error ? (
        <div className="mb-3">
          {status ? (
            <InlineError
              message={t("qa.common.staleData", {
                time: lastUpdated
                  ? `${String(new Date(lastUpdated).getHours()).padStart(2, "0")}:${String(
                      new Date(lastUpdated).getMinutes(),
                    ).padStart(2, "0")}`
                  : "—",
              })}
              onRetry={() => void load({ syncLimit: false })}
            />
          ) : (
            <ErrorHint
              error={error}
              errorStatus={errorStatus}
              onRetry={() => void load({ syncLimit: false })}
            />
          )}
        </div>
      ) : null}
      <div className="mb-4 grid grid-cols-2 gap-4 rounded-xl border border-border bg-card p-4 sm:grid-cols-3 lg:grid-cols-6">
        {stats.map(([label, value]) => (
          <div key={label} className="min-w-0">
            <div className="truncate text-xs text-muted-foreground">{label}</div>
            <div className="mt-0.5 text-[1.375rem] font-semibold tabular-nums leading-tight text-foreground">
              {value}
            </div>
          </div>
        ))}
      </div>

      {isAdmin() && (
        <div className="mb-4 flex flex-wrap items-center gap-2 rounded-xl border border-border bg-card p-4">
          <span className="text-sm text-foreground">{t("qa.workers.limit")}</span>
          <Input
            type="number"
            value={limit}
            onChange={setLimit}
            compact
            className="w-24"
          />
          <Button
            size="sm"
            className="h-9 rounded-lg px-4 text-[0.8125rem]"
            onClick={saveLimit}
            disabled={busy}
          >
            {t("qa.common.save")}
          </Button>
          <span className="text-xs text-muted-foreground">{t("qa.workers.limitHint")}</span>
          {saveError ? <InlineError className="w-full" message={saveError} /> : null}
        </div>
      )}

      <DataTable<Worker>
        rowKey="id"
        dataSource={status?.workers || []}
        columns={columns}
        loading={loading}
        emptyText={
          <EmptyState
            title={t("emptyStates.qaWorkers.title")}
            description={t("emptyStates.qaWorkers.description")}
          />
        }
      />
    </Page>
  );
}