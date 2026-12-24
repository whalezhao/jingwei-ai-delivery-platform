import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ArrowLeft, FileBarChart, RotateCcw, Sparkles, Square } from "lucide-react";
import Page from "../../ui/Page";
import { mergeSearchParams } from "../../lib/searchParams";
import DataTable, { type DataTableColumn } from "../../ui/DataTable";
import Badge from "../../ui/Badge";
import { Button } from "../../components/motion/button/index";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../../components/motion/tabs";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../../components/motion/center-morph-modal";
import { toast } from "../../ui/toast";
import { confirm } from "../../ui/confirm";
import EmptyState from "../../ui/EmptyState";
import { dur, pct, qa, type QaRunCase, type QaRunDetail as RunDetail } from "../../qa";
import {
  BatchStatus,
  Card,
  ErrorHint,
  FailureKindBadge,
  Hint,
  Kpi,
  QaNav,
  QueryState,
  RefreshButton,
  Toolbar,
  failureKindLabel,
  fmtDur,
  fmtWhen,
  useQaData,
} from "./kit";

type AiFixResult = {
  run_id: string;
  proposed_yaml: string;
  explanation: string;
  diff: string;
  yaml_ok: boolean;
  yaml_errors: string[];
  model_name: string | null;
};

const FINAL = new Set(["succeeded", "failed", "cancelled", "timed_out", "blocked", "skipped"]);

export default function QaRunDetail() {
  const { rid } = useParams();
  const runId = rid || "";
  const { t } = useTranslation();
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") || "cases";
  const [busy, setBusy] = useState(false);

  const run = useQaData<RunDetail | null>(
    () => qa<RunDetail>(`/api/runs/${runId}`),
    [runId],
    {
      initial: null,
      pollMs: 3000,
      // 首屏失败也继续轮询以便自恢复；到终态即停
      pollWhen: (data) => !data || !FINAL.has(data.status),
    },
  );
  const r = run.data;
  const active = !!r && !FINAL.has(r.status);

  const cases = useQaData<QaRunCase[]>(
    () => qa<QaRunCase[]>(`/api/runs/${runId}/cases`),
    [runId],
    {
      initial: [] as QaRunCase[],
      pollMs: active ? 3000 : undefined,
    },
  );

  const cancel = async () => {
    const ok = await confirm({ title: t("qa.runDetail.cancelConfirm"), danger: true });
    if (!ok) return;
    setBusy(true);
    try {
      await qa(`/api/runs/${runId}/cancel`, { method: "POST", body: JSON.stringify({}) });
      toast.success(t("qa.exec.cancelling"));
      run.reload();
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  };

  const reparse = async () => {
    setBusy(true);
    try {
      await qa(`/api/runs/${runId}/reparse`, { method: "POST", body: JSON.stringify({}) });
      toast.success(t("qa.runDetail.reparsed"));
      run.reload();
      cases.reload();
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  };

  const rerunFailed = async () => {
    setBusy(true);
    try {
      const res = await qa<{ batch_id?: string; case_count?: number }>(
        `/api/runs/${runId}/rerun-failed`,
        { method: "POST", body: JSON.stringify({}) },
      );
      toast.success(t("qa.exec.rerunStarted", { n: res?.case_count ?? 0, count: res?.case_count ?? 0 }));
      if (res?.batch_id) nav(`/qa/executions/${res.batch_id}`);
      else run.reload();
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Page
      title={`${t("qa.runDetail.title")} · ${runId.slice(0, 8)}`}
      desc={
        r ? (
          <span className="flex flex-wrap items-center gap-2">
            <BatchStatus status={r.status} />
            {r.model_name && <Badge tone="neutral">{r.model_name}</Badge>}
            {r.environment_name && <span>{r.environment_name}</span>}
            {r.failure_kind && <FailureKindBadge kind={r.failure_kind} />}
            <Link to={`/qa/executions/${r.batch_id}`} className="text-primary hover:underline">
              {t("qa.runDetail.batch")} {(r.batch_id || "").slice(0, 8)}
            </Link>
          </span>
        ) : null
      }
      actions={
        <div className="flex flex-wrap items-center gap-2">
          {active && (
            <Button variant="outline" size="sm" className="rounded-lg" disabled={busy} onClick={cancel}>
              <Square className="size-3.5" />
              {t("qa.exec.cancel")}
            </Button>
          )}
          {r && (r.failed ?? 0) > 0 && (
            <Button variant="outline" size="sm" className="rounded-lg" disabled={busy} onClick={rerunFailed}>
              <RotateCcw className="size-3.5" />
              {t("qa.exec.rerunFailed")}
            </Button>
          )}
          <Button variant="outline" size="sm" className="rounded-lg" disabled={busy} onClick={reparse}>
            {t("qa.runDetail.reparse")}
          </Button>
          {r?.report_available && (
            <Link to={`/qa/runs/${runId}/report`}>
              <Button size="sm" className="rounded-lg">
                <FileBarChart className="size-3.5" />
                {t("qa.exec.report")}
              </Button>
            </Link>
          )}
          <RefreshButton loading={run.loading} onClick={() => { run.reload(); cases.reload(); }} />
          <Link
            to={r ? `/qa/executions/${r.batch_id}` : "/qa/executions"}
            className="inline-flex items-center gap-1 text-[0.8125rem] text-primary hover:underline"
          >
            <ArrowLeft className="size-3.5" />
            {t("qa.backBatches")}
          </Link>
        </div>
      }
    >
      <QaNav />
      {run.error ? (
        <div className="mb-3">
          <ErrorHint
            error={run.error}
            errorStatus={run.errorStatus}
            onRetry={() => {
              run.reload();
              cases.reload();
            }}
          />
        </div>
      ) : null}
      {r && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            <Kpi
              label={t("qa.runDetail.passedTotal")}
              value={`${r.passed}/${r.total}`}
              tone={(r.failed ?? 0) > 0 ? "warning" : "success"}
            />
            <Kpi label={t("qa.runDetail.failed")} value={r.failed ?? 0} tone={(r.failed ?? 0) > 0 ? "danger" : "neutral"} />
            <Kpi
              label={t("qa.runDetail.finalRate")}
              value={r.final_pass_rate != null ? pct(r.final_pass_rate) : pct(r.total ? (r.passed ?? 0) / r.total : null)}
            />
            <Kpi
              label={t("qa.runDetail.firstRate")}
              value={pct(r.first_pass_rate ?? null)}
              hint={r.passed_after_retry ? t("qa.runDetail.retried", { n: r.passed_after_retry }) : undefined}
            />
            <Kpi label={t("qa.report.duration")} value={dur(r.duration_ms)} />
            <Kpi
              label={t("qa.runDetail.aiUsage")}
              value={r.ai_calls ?? 0}
              hint={`${r.ai_total_tokens ?? 0} tokens · ${fmtDur(r.ai_cost_ms)}`}
            />
          </div>

          {r.progress && active && (
            <div className="mt-3 rounded-xl border border-border bg-card px-4 py-3">
              <div className="mb-1 flex items-center justify-between text-[0.75rem] text-muted-foreground">
                <span>{t("qa.runDetail.progress")}</span>
                <span className="tabular-nums">
                  {r.progress.done}/{r.progress.total} · {r.progress.percent}%
                </span>
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-muted">
                <div
                  className="h-full bg-primary transition-all"
                  style={{ width: `${Math.min(100, r.progress.percent)}%` }}
                />
              </div>
            </div>
          )}

          {r.error_message && (
            <div className="mt-3">
              <Hint tone="danger">{r.error_message}</Hint>
            </div>
          )}

          <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[0.75rem] text-muted-foreground">
            <span>{t("qa.runDetail.startedAt")}：{fmtWhen(r.started_at)}</span>
            <span>{t("qa.runDetail.endedAt")}：{fmtWhen(r.ended_at)}</span>
            {r.environment_base_url && <span>Base URL：{r.environment_base_url}</span>}
            {r.task_id && (
              <Link to={`/qa/tasks/${r.task_id}`} className="text-primary hover:underline">
                {t("qa.batch.task")}
              </Link>
            )}
          </div>
        </>
      )}

      <div className="mt-4">
        <Tabs
          value={tab}
          onValueChange={(k) =>
            setSp((prev) => mergeSearchParams(prev, { tab: k === "cases" ? null : k }))
          }
          variant="segment"
        >
          <TabsList className="mb-3">
            <TabsTrigger value="cases">{t("qa.runDetail.tabCases")}</TabsTrigger>
            <TabsTrigger value="info">{t("qa.runDetail.tabInfo")}</TabsTrigger>
          </TabsList>
          <TabsContent value="cases">
            <RunCases
              cases={cases.data}
              loading={cases.loading}
              error={cases.error}
              errorStatus={cases.errorStatus}
              onRetry={cases.reload}
              runId={runId}
              onFixed={cases.reload}
            />
          </TabsContent>
          <TabsContent value="info">
            <Card title={t("qa.runDetail.tabInfo")}>
              {r ? (
                <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-[0.75rem] sm:grid-cols-3">
                  <Info label="run_id" value={<span className="font-mono">{r.id}</span>} />
                  <Info label="batch_id" value={<span className="font-mono">{r.batch_id}</span>} />
                  <Info label="model" value={r.model_name || "—"} />
                  <Info label="environment" value={r.environment_name || "—"} />
                  <Info label="midscene_status" value={r.midscene_status || "—"} />
                  <Info label="exit_code" value={r.exit_code != null ? String(r.exit_code) : "—"} />
                  <Info label="not_run" value={String(r.not_run ?? "—")} />
                  <Info label="work_dir" value={<span className="break-all font-mono">{r.work_dir || "—"}</span>} />
                  <Info
                    label={t("qa.exec.failureKind")}
                    value={r.failure_kind ? failureKindLabel(t, r.failure_kind) : "—"}
                  />
                </dl>
              ) : (
                <div className="text-[0.8125rem] text-muted-foreground">{t("qa.common.loading")}</div>
              )}
            </Card>
          </TabsContent>
        </Tabs>
      </div>
    </Page>
  );
}

function Info({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="m-0 break-words text-foreground">{value}</dd>
    </div>
  );
}

function RunCases({
  cases,
  loading,
  error,
  errorStatus,
  onRetry,
  runId,
  onFixed,
}: {
  cases: QaRunCase[];
  loading: boolean;
  error?: string | null;
  errorStatus?: number | null;
  onRetry?: () => void;
  runId: string;
  onFixed: () => void;
}) {
  const { t } = useTranslation();
  const [fix, setFix] = useState<{
    open: boolean;
    caseId: string | null;
    name: string;
    loading: boolean;
    error: string | null;
    result: AiFixResult | null;
  }>({ open: false, caseId: null, name: "", loading: false, error: null, result: null });
  const [applying, setApplying] = useState(false);

  const askFix = async (c: QaRunCase) => {
    if (!c.test_case_id) {
      toast.error(t("qa.runDetail.noCaseForFix"));
      return;
    }
    setFix({ open: true, caseId: c.test_case_id, name: c.name || "", loading: true, error: null, result: null });
    try {
      const res = await qa<AiFixResult>(`/api/cases/${c.test_case_id}/ai-fix`, {
        method: "POST",
        body: JSON.stringify({ run_id: runId }),
      });
      setFix((f) => ({ ...f, loading: false, result: res }));
    } catch (e: any) {
      setFix((f) => ({ ...f, loading: false, error: e?.message || String(e) }));
    }
  };

  const applyFix = async () => {
    if (applying || !fix.caseId || !fix.result?.proposed_yaml || !fix.result.yaml_ok) return;
    const target = fix.name || fix.caseId.slice(0, 8);
    const ok = await confirm({
      title: t("qa.runDetail.applyFixTitle"),
      description: (
        <div className="space-y-2 text-left">
          <p className="m-0">{t("qa.runDetail.applyFixConfirmDesc", { name: target })}</p>
          <pre className="max-h-[220px] overflow-auto whitespace-pre-wrap rounded-lg border border-border bg-muted/40 p-2 font-mono text-[0.6875rem] leading-relaxed">
            {fix.result.diff || fix.result.proposed_yaml}
          </pre>
        </div>
      ),
      confirmText: t("qa.runDetail.applyFix"),
      danger: true,
    });
    if (!ok) return;
    setApplying(true);
    try {
      const c = await qa<{
        name: string;
        description?: string | null;
        priority?: string | null;
        defect_ids?: string | null;
        stage_override?: string | null;
      }>(`/api/cases/${fix.caseId}`);
      await qa(`/api/cases/${fix.caseId}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: c.name,
          description: c.description ?? null,
          priority: c.priority ?? null,
          defect_ids: c.defect_ids ?? null,
          stage_override: c.stage_override ?? null,
          yaml_content: fix.result.proposed_yaml,
          change_source: "ai_fix",
          change_note: t("qa.runDetail.applyFixNote"),
        }),
      });
      toast.success(t("qa.runDetail.applyFixDone"));
      setFix((f) => ({ ...f, open: false }));
      onFixed();
    } catch (e: any) {
      setFix((f) => ({ ...f, error: e?.message || String(e) }));
    } finally {
      setApplying(false);
    }
  };

  const columns: DataTableColumn<QaRunCase>[] = [
    {
      title: t("qa.stats.caseName"),
      render: (_v, c) => (
        <div className="min-w-0">
          <div className="truncate font-medium text-foreground">{c.name || `#${c.case_index}`}</div>
          {c.source_path && (
            <div className="truncate font-mono text-[0.6875rem] text-muted-foreground">
              {c.source_path}
            </div>
          )}
        </div>
      ),
    },
    {
      title: t("qa.runDetail.colAttempts"),
      width: 90,
      align: "right",
      render: (_v, c) => <span className="tabular-nums">{c.attempt_count}</span>,
    },
    {
      title: t("qa.runDetail.colRetried"),
      width: 100,
      render: (_v, c) =>
        c.passed_after_retry ? (
          <Badge tone="success">{t("qa.runDetail.retriedYes")}</Badge>
        ) : (
          <span className="text-muted-foreground">—</span>
        ),
    },
    {
      title: t("qa.common.status"),
      width: 110,
      render: (_v, c) => <BatchStatus status={c.status} />,
    },
    {
      title: t("qa.common.actions"),
      width: 170,
      render: (_v, c) => (
        <div className="flex items-center gap-1.5">
          {c.status !== "passed" && c.status !== "succeeded" && c.test_case_id && (
            <Button
              size="sm"
              variant="outline"
              className="rounded-lg"
              onClick={() => askFix(c)}
            >
              <Sparkles className="size-3.5" />
              {t("qa.runDetail.aiFix")}
            </Button>
          )}
          {c.test_case_id && (
            <Link
              to={`/qa/cases/${c.test_case_id}`}
              className="text-[0.75rem] text-primary hover:underline"
            >
              {t("qa.taskDetail.view")}
            </Link>
          )}
        </div>
      ),
    },
  ];

  return (
    <>
      <Toolbar>
        <span className="text-[0.75rem] text-muted-foreground">
          {t("qa.runDetail.caseCount", { n: cases.length })}
        </span>
      </Toolbar>
      <QueryState
        error={error}
        errorStatus={errorStatus}
        loading={loading}
        empty={cases.length === 0}
        emptyText={<EmptyState title={t("qa.runDetail.noCases")} />}
        onRetry={onRetry}
        keepDataOnError
      >
        <DataTable
          rowKey="id"
          dataSource={cases}
          columns={columns}
          loading={loading}
          emptyText={<EmptyState title={t("qa.runDetail.noCases")} />}
        />
      </QueryState>

      <CenterMorphModal open={fix.open} onOpenChange={(v) => setFix((f) => ({ ...f, open: v }))}>
        <CenterMorphModalContent ariaLabel={t("qa.runDetail.aiFix")} className="max-w-[760px]">
          <div className="max-h-[80vh] space-y-3 overflow-auto p-6">
            <h2 className="m-0 text-lg font-semibold text-foreground">
              {t("qa.runDetail.aiFix")}
              {fix.name ? ` · ${fix.name}` : ""}
            </h2>
            {fix.loading && (
              <div className="text-[0.8125rem] text-muted-foreground">{t("qa.runDetail.aiFixLoading")}</div>
            )}
            {fix.error && <Hint tone="danger">{fix.error}</Hint>}
            {fix.result && (
              <>
                {fix.result.explanation && (
                  <div className="text-[0.8125rem] text-foreground">{fix.result.explanation}</div>
                )}
                {!fix.result.yaml_ok && fix.result.yaml_errors?.length > 0 && (
                  <Hint tone="warning">{fix.result.yaml_errors.join("；")}</Hint>
                )}
                {fix.result.diff && (
                  <pre className="max-h-[300px] overflow-auto rounded-lg border border-border bg-muted/40 p-3 font-mono text-[0.75rem] leading-relaxed">
                    {fix.result.diff}
                  </pre>
                )}
                {fix.result.proposed_yaml && (
                  <pre className="max-h-[260px] overflow-auto rounded-lg border border-border bg-card p-3 font-mono text-[0.75rem] leading-relaxed">
                    {fix.result.proposed_yaml}
                  </pre>
                )}
                <div className="space-y-1">
                  <div className="text-[0.75rem] text-muted-foreground">
                    {t("qa.runDetail.aiFixHint")}
                  </div>
                  {fix.caseId && (
                    <Link
                      to={`/qa/cases/${fix.caseId}`}
                      onClick={() => setFix((f) => ({ ...f, open: false }))}
                      className="text-[0.75rem] text-primary hover:underline"
                    >
                      {t("qa.runDetail.openCase")}
                    </Link>
                  )}
                </div>
              </>
            )}
            <div className="flex justify-end gap-2">
              <Button
                variant="outline"
                size="sm"
                className="rounded-lg"
                onClick={() => {
                  setFix((f) => ({ ...f, open: false }));
                  onFixed();
                }}
              >
                {t("qa.common.close")}
              </Button>
              <Button
                size="sm"
                className="rounded-lg"
                disabled={
                  applying ||
                  fix.loading ||
                  !fix.result?.proposed_yaml ||
                  !fix.result?.yaml_ok
                }
                onClick={() => void applyFix()}
              >
                {applying ? t("common.saving") : t("qa.runDetail.applyFix")}
              </Button>
            </div>
          </div>
        </CenterMorphModalContent>
      </CenterMorphModal>
    </>
  );
}
