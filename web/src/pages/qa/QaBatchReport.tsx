import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ArrowLeft, CheckCircle2, Printer, RefreshCw, ShieldCheck } from "lucide-react";
import Page from "../../ui/Page";
import Badge from "../../ui/Badge";
import DataTable, { type DataTableColumn } from "../../ui/DataTable";
import MiniTable from "../../ui/MiniTable";
import { Input } from "../../components/motion/input";
import { Button } from "../../components/motion/button/index";
import { toast } from "../../ui/toast";
import { confirm } from "../../ui/confirm";
import InlineError from "../../ui/InlineError";
import EmptyState from "../../ui/EmptyState";
import { dur, pct, qa, qaBase, type QaBatchDetail, type QaRunItem } from "../../qa";
import { QaReportView } from "../QaReport";
import { loadBatchReport, type ReportSource } from "./reportSource";
import {
  BatchStatus,
  Card,
  ErrorHint,
  Hint,
  Kpi,
  Progress,
  QaNav,
  ReqLink,
  FailureKindBadge,
  OwnerBadge,
  RunStatusBadge,
  StageBadge,
  TriggerBadge,
  fmtWhen,
  useQaData,
} from "./kit";

type Signoff = {
  signed: boolean;
  stale: boolean;
  report_available: boolean;
  report_hash: string | null;
  can_sign: boolean;
  signoff: {
    id: string;
    report_hash: string;
    case_count: number;
    passed: number;
    failed: number;
    note: string | null;
    signed_at: string;
    signed_by_name: string;
  } | null;
};

type AiCheck = {
  status: string;
  verdict: string | null;
  summary: string | null;
  reasons: string[];
  advice: string[];
  diagnoses: { case?: string; owner?: string; cause?: string; action?: string }[];
  model_name: string | null;
  created_at: string | null;
};

export default function QaBatchReport() {
  const { t } = useTranslation();
  const { bid } = useParams();
  const nav = useNavigate();
  const [note, setNote] = useState("");
  const [signing, setSigning] = useState(false);
  const [signError, setSignError] = useState<string | null>(null);
  const [aiPending, setAiPending] = useState(false);

  const batch = useQaData<QaBatchDetail | null>(
    () => (bid ? qa<QaBatchDetail>(`/api/batches/${bid}`) : Promise.resolve(null)),
    [bid],
    {
      initial: null,
      pollMs: 4000,
      // 批次执行中轮询进度；终态停止，失败时继续以便网络恢复
      pollWhen: (data) => !data || data.status === "queued" || data.status === "running",
    },
  );
  const ai = useQaData<AiCheck | null>(
    () => (bid ? qa<AiCheck>(`/api/batches/${bid}/ai-check`) : Promise.resolve(null)),
    [bid],
    { initial: null, pollMs: aiPending ? 4000 : undefined },
  );
  const signoff = useQaData<Signoff | null>(
    () =>
      bid
        ? qa<Signoff>(`/api/batches/${bid}/report-signoff`)
        : Promise.resolve(null),
    [bid],
    { initial: null },
  );
  const b = batch.data;
  const batchActive = !!b && (b.status === "queued" || b.status === "running");
  const report = useQaData<ReportSource | null>(
    () => (bid ? loadBatchReport(bid, qa, qaBase) : Promise.resolve(null)),
    [bid],
    { initial: null, pollMs: batchActive ? 4000 : undefined },
  );

  useEffect(() => {
    setAiPending(ai.data?.status === "pending");
  }, [ai.data?.status]);

  const s = signoff.data;

  const runCols: DataTableColumn<QaRunItem>[] = useMemo(
    () => [
      {
        title: t("qa.exec.run"),
        width: 110,
        render: (_v, r) => (
          <Link to={`/qa/runs/${r.id}`} className="font-mono text-[0.75rem] text-primary hover:underline">
            {r.id.slice(0, 8)}
          </Link>
        ),
      },
      {
        title: t("qa.projects.colSystem"),
        dataIndex: "system_name",
        render: (v) => <span className="truncate">{v || "—"}</span>,
      },
      {
        title: t("qa.common.status"),
        dataIndex: "status",
        width: 110,
        render: (v) => <RunStatusBadge status={v} />,
      },
      {
        title: t("qa.report.cases"),
        width: 100,
        render: (_v, r) => (
          <span className="font-mono text-[0.75rem]">
            {r.passed ?? 0}/{r.total ?? 0}
          </span>
        ),
      },
      {
        title: t("qa.exec.failureKind"),
        dataIndex: "failure_kind",
        width: 110,
        render: (v) => <FailureKindBadge kind={v} />,
      },
      {
        title: t("qa.stats.model"),
        dataIndex: "model_name",
        width: 130,
        render: (v) => <span className="truncate">{v || "—"}</span>,
      },
      {
        title: t("qa.batch.duration"),
        dataIndex: "duration_ms",
        width: 90,
        render: (v) => dur(v),
      },
      {
        title: t("qa.common.actions"),
        width: 110,
        render: (_v, r) =>
          r.report_available ? (
            <Link to={`/qa/runs/${r.id}/report`} className="text-[0.75rem] text-primary hover:underline">
              {t("qa.exec.report")}
            </Link>
          ) : (
            <span className="text-[0.75rem] text-muted-foreground">—</span>
          ),
      },
    ],
    [t],
  );

  const doSign = async () => {
    if (!bid) return;
    setSigning(true);
    setSignError(null);
    try {
      await qa(`/api/batches/${bid}/report-signoff`, {
        method: "POST",
        body: JSON.stringify({ note: note.trim() || null }),
      });
      toast.success(t("qa.report.signedOk"));
      setNote("");
      signoff.reload();
    } catch (e: any) {
      setSignError(e?.message || String(e));
    } finally {
      setSigning(false);
    }
  };

  const doRevoke = async () => {
    if (!bid) return;
    const ok = await confirm({
      title: t("qa.report.revokeSign"),
      description: t("qa.report.revokeDesc"),
      confirmText: t("qa.report.revokeSign"),
      danger: true,
    });
    if (!ok) return;
    setSigning(true);
    setSignError(null);
    try {
      await qa(`/api/batches/${bid}/report-signoff/revoke`, { method: "POST" });
      toast.success(t("qa.report.revoked"));
      signoff.reload();
    } catch (e: any) {
      setSignError(e?.message || String(e));
    } finally {
      setSigning(false);
    }
  };

  if (batch.loading && !b) {
    return (
      <Page title={t("qa.report.title")}>
        <QaNav />
        <Hint>{t("qa.common.loading")}</Hint>
      </Page>
    );
  }
  if (!b) {
    return (
      <Page title={t("qa.report.title")}>
        <QaNav />
        <ErrorHint
          error={batch.error}
          errorStatus={batch.errorStatus}
          onRetry={() => batch.reload()}
        />
      </Page>
    );
  }

  const features = b.features || [];
  const passRate = b.total > 0 ? b.passed / b.total : null;

  return (
    <Page
      title={`${t("qa.report.title")} · ${b.name}`}
      desc={`ID ${b.id}`}
      actions={
        <>
          <button
            type="button"
            onClick={() => nav(`/qa/executions/${b.id}`)}
            className="inline-flex items-center gap-1 text-[0.8125rem] text-primary hover:underline"
          >
            <ArrowLeft className="size-3.5" />
            {t("qa.report.backDetail")}
          </button>
          <Button variant="outline" size="sm" className="rounded-lg" onClick={() => window.print()}>
            <Printer className="size-4" />
            {t("qa.report.print")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="rounded-lg"
            onClick={() => {
              batch.reload();
              ai.reload();
              signoff.reload();
              report.reload();
            }}
          >
            <RefreshCw className="size-4" />
            {t("qa.common.refresh")}
          </Button>
        </>
      }
    >
      <QaNav />

      <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Kpi label={t("qa.stats.cases")} value={`${b.passed}/${b.total}`} />
        <Kpi
          label={t("qa.batch.failed")}
          value={b.failed}
          tone={b.failed > 0 ? "danger" : "success"}
        />
        <Kpi label={t("qa.stats.passRate")} value={pct(passRate)} tone="info" />
        <Kpi label={t("qa.batch.duration")} value={dur(b.duration_ms)} />
      </div>

      <Card title={t("qa.report.secOverview")} className="mb-4">
        <div className="grid grid-cols-2 gap-x-6 gap-y-3 sm:grid-cols-4">
          <div>
            <div className="text-xs text-muted-foreground">{t("qa.common.status")}</div>
            <div className="mt-0.5">
              <BatchStatus status={b.status} />
            </div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("qa.batch.trigger")}</div>
            <div className="mt-0.5">
              <TriggerBadge trigger={b.trigger} />
            </div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("qa.batch.environment")}</div>
            <div className="mt-0.5 truncate text-[0.8125rem]">{b.environment_name || t("qa.env.default")}</div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("qa.batch.task")}</div>
            <div className="mt-0.5 truncate text-[0.8125rem]">
              {b.task_id ? (
                <Link to={`/qa/tasks/${b.task_id}`} className="text-primary hover:underline">
                  {b.task_name || b.task_id.slice(0, 8)}
                </Link>
              ) : (
                "—"
              )}
            </div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("qa.tasks.colRequirement")}</div>
            <div className="mt-0.5 truncate text-[0.8125rem]">
              {b.requirement_id ? (
                <ReqLink id={b.requirement_id} code={b.requirement_code} title={b.requirement_title} />
              ) : (
                "—"
              )}
            </div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("qa.batch.deployEvent")}</div>
            <div className="mt-0.5 truncate font-mono text-[0.75rem]">
              {b.deploy_event_id ? `#${b.deploy_event_id}` : "—"}
            </div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("qa.tasks.colCreator")}</div>
            <div className="mt-0.5 truncate text-[0.8125rem]">{b.created_by_name || "—"}</div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("qa.report.time")}</div>
            <div className="mt-0.5 truncate font-mono text-[0.75rem]">
              {fmtWhen(b.started_at || b.created_at)} → {fmtWhen(b.ended_at)}
            </div>
          </div>
        </div>
        <div className="mt-4">
          <Progress passed={b.passed} failed={b.failed} total={b.total} />
        </div>
      </Card>

      <Card title={t("qa.report.secScope")} className="mb-4">
        <MiniTable
          data={features}
          rowKey={(r) => r.feature_id}
          loading={batch.loading && features.length === 0}
          emptyText={<EmptyState title={t("qa.report.noScope")} />}
          columns={[
            {
              key: "name",
              header: t("qa.stats.feature"),
              cell: (r) => (
                <Link to={`/qa/features/${r.feature_id}`} className="text-primary hover:underline">
                  {r.name}
                </Link>
              ),
            },
            { key: "stage", header: t("qa.features.colStage"), width: "100px", cell: (r) => <StageBadge stage={r.stage} /> },
            { key: "passed", header: t("qa.stats.passed"), width: "70px", cell: (r) => r.passed },
            { key: "failed", header: t("qa.stats.failed"), width: "70px", cell: (r) => r.failed },
            { key: "total", header: t("qa.stats.cases"), width: "70px", cell: (r) => r.total },
          ]}
        />
      </Card>

      <Card title={t("qa.report.secRuns")} className="mb-4">
        <DataTable<QaRunItem>
          rowKey="id"
          dataSource={b.run_items || []}
          columns={runCols}
          loading={batch.loading && !(b.run_items || []).length}
          emptyText={<EmptyState title={t("qa.report.noRuns")} />}
        />
      </Card>

      {report.error ? (
        <Card title={t("qa.report.secPlayback")} className="mb-4">
          <ErrorHint
            error={report.error}
            errorStatus={report.errorStatus}
            onRetry={() => report.reload()}
          />
        </Card>
      ) : report.data ? (
        <Card title={t("qa.report.secPlayback")} className="mb-4">
          <QaReportView report={report.data.report} assetUrl={report.data.assetUrl} />
        </Card>
      ) : null}

      <Card title={t("qa.report.secFailures")} className="mb-4">
        {ai.error ? (
          <div className="mb-3">
            <ErrorHint
              error={ai.error}
              errorStatus={ai.errorStatus}
              onRetry={() => ai.reload()}
            />
          </div>
        ) : null}
        {ai.data?.status === "done" ? (
          <div className="space-y-3 text-[0.8125rem]">
            {ai.data.summary && <p className="m-0 text-[0.875rem]">{ai.data.summary}</p>}
            {ai.data.reasons?.length > 0 && (
              <ul className="m-0 list-disc pl-5 text-muted-foreground">
                {ai.data.reasons.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            )}
            {ai.data.diagnoses?.length > 0 && (
              <ul className="m-0 list-disc pl-5">
                {ai.data.diagnoses.map((d, i) => (
                  <li key={i} className="mb-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      {d.case && <span className="font-medium">{d.case}</span>}
                      {d.owner && <OwnerBadge owner={d.owner} />}
                    </div>
                    {d.cause && <div className="mt-0.5">{d.cause}</div>}
                    {d.action && (
                      <div className="mt-0.5 text-[0.75rem] text-muted-foreground">
                        {t("qa.exec.suggestion")}
                        {d.action}
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {ai.data.advice?.length > 0 && (
              <ul className="m-0 list-disc pl-5 text-muted-foreground">
                {ai.data.advice.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            )}
          </div>
        ) : b.failed === 0 ? (
          <div className="text-[0.8125rem] text-muted-foreground">{t("qa.exec.allPassedNoAi")}</div>
        ) : (
          <div className="flex flex-wrap items-center gap-2 text-[0.8125rem] text-muted-foreground">
            <span>{ai.data?.status === "pending" ? t("qa.exec.aiPending") : t("qa.exec.aiEmpty")}</span>
            <Link to={`/qa/executions/${b.id}`} className="text-primary hover:underline">
              {t("qa.report.goAi")}
            </Link>
          </div>
        )}
        {b.failed > 0 && (b.run_items || []).some((r) => r.report_available) && (
          <div className="mt-3 flex flex-wrap gap-2">
            {b.run_items
              .filter((r) => r.report_available)
              .map((r) => (
                <Link
                  key={r.id}
                  to={`/qa/runs/${r.id}/report`}
                  className="rounded-lg border border-border px-2.5 py-1 text-[0.75rem] text-primary hover:bg-muted"
                >
                  {t("qa.report.openRun")} · {r.id.slice(0, 8)}
                </Link>
              ))}
          </div>
        )}
      </Card>

      <Card title={t("qa.report.secSignoff")}>
        {signoff.error ? (
          <div className="mb-3">
            <ErrorHint
              error={signoff.error}
              errorStatus={signoff.errorStatus}
              onRetry={() => signoff.reload()}
            />
          </div>
        ) : null}
        {signError ? <InlineError className="mb-3" message={signError} /> : null}
        {s?.signed && s.signoff ? (
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2 text-[0.8125rem]">
              <ShieldCheck className="size-4 text-success" />
              <Badge tone={s.stale ? "warning" : "success"}>
                {s.stale ? t("qa.report.stale") : t("qa.report.signed")}
              </Badge>
              <span className="text-muted-foreground">
                {s.signoff.signed_by_name || "—"} · {fmtWhen(s.signoff.signed_at)}
              </span>
            </div>
            <div className="grid grid-cols-2 gap-3 text-[0.75rem] sm:grid-cols-4">
              <div>
                <div className="text-muted-foreground">{t("qa.report.fingerprint")}</div>
                <div className="truncate font-mono">{s.signoff.report_hash}</div>
              </div>
              <div>
                <div className="text-muted-foreground">{t("qa.stats.cases")}</div>
                <div className="font-mono">{s.signoff.case_count}</div>
              </div>
              <div>
                <div className="text-muted-foreground">{t("qa.stats.passed")}</div>
                <div className="font-mono">{s.signoff.passed}</div>
              </div>
              <div>
                <div className="text-muted-foreground">{t("qa.stats.failed")}</div>
                <div className="font-mono">{s.signoff.failed}</div>
              </div>
            </div>
            {s.signoff.note && (
              <div className="rounded-lg bg-muted px-3 py-2 text-[0.75rem]">
                <span className="text-muted-foreground">{t("qa.report.note")}：</span>
                {s.signoff.note}
              </div>
            )}
            <div>
              <Button variant="outline" size="sm" className="rounded-lg" disabled={signing} onClick={doRevoke}>
                {t("qa.report.revokeSign")}
              </Button>
            </div>
          </div>
        ) : s && !s.report_available ? (
          <Hint>{t("qa.report.noReport")}</Hint>
        ) : (
          <div className="flex flex-col gap-3">
            <p className="m-0 text-[0.8125rem] text-muted-foreground">{t("qa.report.signHint")}</p>
            <div className="flex flex-wrap items-end gap-2">
              <div className="w-[320px] max-w-full">
                <Input
                  label={t("qa.report.note")}
                  value={note}
                  onChange={setNote}
                  placeholder={t("qa.report.notePlaceholder")}
                  classNames={{ field: "rounded-lg" }}
                />
              </div>
              <Button
                size="sm"
                className="h-9 rounded-lg px-4 text-[0.8125rem]"
                disabled={signing || !(s?.can_sign ?? true)}
                onClick={doSign}
              >
                <CheckCircle2 className="size-4" />
                {t("qa.report.sign")}
              </Button>
            </div>
          </div>
        )}
      </Card>
    </Page>
  );
}
