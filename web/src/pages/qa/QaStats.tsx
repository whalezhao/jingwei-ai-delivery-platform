import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import Page from "../../ui/Page";
import DataTable, { type DataTableColumn } from "../../ui/DataTable";
import Badge from "../../ui/Badge";
import { Button } from "../../components/motion/button/index";
import MiniTable from "../../ui/MiniTable";
import EmptyState from "../../ui/EmptyState";
import type { TableColumn } from "../../components/motion/table";
import SearchSelect from "../../ui/SearchSelect";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../../components/motion/tabs";
import { dur, pct, qa, type QaSystem } from "../../qa";
import { mergeSearchParams } from "../../lib/searchParams";
import {
  CoverageStatusBadge,
  Card,
  Empty,
  ErrorHint,
  Hint,
  Kpi,
  QaNav,
  QueryState,
  RefreshButton,
  ReqLink,
  STATUS_BREAKDOWN_KEYS,
  Toolbar,
  failureKindLabel,
  fmtWhen,
  useQaData,
} from "./kit";

type Overview = {
  runs: number;
  sample_size: number;
  total: number;
  passed: number;
  failed: number;
  passed_after_retry: number;
  final_pass_rate: number | null;
  first_pass_rate: number | null;
  retry_recovery_rate: number | null;
  pass_rate_lower_bound: number | null;
  sample_sufficient: boolean;
  avg_duration_ms: number | null;
  median_duration_ms: number | null;
  ai_calls: number;
  ai_total_tokens: number;
  ai_cost_ms: number | null;
  excluded_infra_runs: number;
};

type Breakdown = {
  status_breakdown: {
    key: string;
    label?: string | null;
    runs: number;
    cases: number;
    failed_cases: number;
  }[];
  failure_kinds: { kind: string; label?: string | null; runs: number }[];
  top_failing_features: {
    feature_id: string;
    feature_name: string;
    system_name?: string | null;
    failures: number;
  }[];
  duration_buckets: { bucket: string; label?: string | null; runs: number }[];
};

type TrendRow = { bucket: string; runs: number; total: number; passed: number; failed: number; pass_rate: number | null };
type FailureRow = { test_case_id: string; case_name: string; feature_name?: string | null; failures: number };
type FlakyRow = { test_case_id: string; case_name: string; runs: number; failed: number; flakiness: number };
type Cost = {
  by_day: { day: string; total_tokens: number; cost_ms: number | null; ai_calls: number }[];
  by_model: { model: string; runs: number; total_tokens: number; cost_ms: number | null }[];
};

type StatsBundle = {
  overview: Overview | null;
  breakdown: Breakdown | null;
  trend: TrendRow[];
  failures: FailureRow[];
  flaky: FlakyRow[];
  cost: Cost | null;
};

type Coverage = {
  summary: {
    total: number;
    covered: number;
    partial: number;
    not_run: number;
    infra: number;
    failed: number;
    gap: number;
    unmapped_features: number;
  };
  requirements: {
    requirement_id: number;
    requirement_title: string;
    features: string[];
    feature_ids: string[];
    systems: string[];
    case_count: number;
    executed: number;
    passed: number;
    failed: number;
    infra: number;
    not_run: number;
    coverage_rate: number | null;
    pass_rate: number | null;
    status: string;
    last_run_at: string | null;
  }[];
};

const DAY_OPTIONS = [7, 14, 30] as const;

export default function QaStats() {
  const { t } = useTranslation();
  const [search, setSearch] = useSearchParams();
  const [systemId, setSystemId] = useState<number | null>(null);
  const [days, setDays] = useState<number>(30);
  const tab = search.get("tab") === "coverage" ? "coverage" : "overview";
  const setTab = (next: string) => {
    setSearch((prev) => mergeSearchParams(prev, { tab: next === "overview" ? null : next }));
  };
  const [suggested, setSuggested] = useState<number | null>(null);
  const probedRef = useRef("");

  const systems = useQaData<QaSystem[]>(() => qa<QaSystem[]>("/api/systems"), [], {
    initial: [] as QaSystem[],
  });
  useEffect(() => {
    if (systemId == null && systems.data.length > 0) setSystemId(systems.data[0].id);
  }, [systems.data, systemId]);

  const stats = useQaData<StatsBundle>(
    async () => {
      if (!systemId) {
        return { overview: null, breakdown: null, trend: [], failures: [], flaky: [], cost: null };
      }
      const q = `system_id=${systemId}`;
      const [overview, breakdown, trend, failures, flaky, cost] = await Promise.all([
        qa<Overview>(`/api/stats/overview?${q}&days=${days}`),
        qa<Breakdown>(`/api/stats/breakdown?${q}&days=${days}`),
        qa<TrendRow[]>(`/api/stats/trend?${q}&days=${days}`),
        qa<FailureRow[]>(`/api/stats/failures?${q}&days=${days}`),
        qa<FlakyRow[]>(`/api/stats/flaky?${q}`),
        qa<Cost>(`/api/stats/cost?${q}&days=${days}`),
      ]);
      return { overview, breakdown, trend, failures, flaky, cost };
    },
    [systemId, days],
    {
      initial: { overview: null, breakdown: null, trend: [], failures: [], flaky: [], cost: null },
    },
  );

  const coverage = useQaData<Coverage | null>(
    () => (systemId ? qa<Coverage>(`/api/stats/requirement-coverage?system_id=${systemId}`) : Promise.resolve(null)),
    [systemId],
    { initial: null },
  );

  const o = stats.data.overview;
  const b = stats.data.breakdown;

  // 当前系统近 N 天没有执行记录时，后台探测一个有数据的系统作为建议，但保持用户所选不静默切换
  useEffect(() => {
    if (!systemId || stats.loading || stats.error) return;
    const cur = stats.data.overview;
    if (!cur || cur.runs > 0) {
      setSuggested(null);
      return;
    }
    const key = `${systemId}:${days}`;
    if (probedRef.current === key) return;
    probedRef.current = key;
    setSuggested(null);
    let cancelled = false;
    const queue = systems.data.filter((s) => s.id !== systemId);
    const CONCURRENCY = 4;
    const worker = async (): Promise<void> => {
      while (!cancelled) {
        const s = queue.shift();
        if (!s) return;
        try {
          const ov = await qa<Overview>(`/api/stats/overview?system_id=${s.id}&days=${days}`);
          if (cancelled) return;
          if ((ov.runs ?? 0) > 0) {
            cancelled = true;
            setSuggested(s.id);
            return;
          }
        } catch {
          // 单个系统探测失败不影响继续找下一个
        }
      }
    };
    void Promise.all(
      Array.from({ length: Math.min(CONCURRENCY, queue.length) }, () => worker()),
    );
    return () => {
      cancelled = true;
    };
  }, [systemId, days, stats.loading, stats.error, stats.data.overview, systems.data]);

  const trendCols: TableColumn<TrendRow>[] = [
    { key: "bucket", header: t("qa.stats.day"), cell: (r) => (r.bucket || "").slice(0, 10) },
    { key: "runs", header: t("qa.stats.runs") },
    { key: "total", header: t("qa.stats.cases") },
    { key: "passed", header: t("qa.stats.passed") },
    { key: "failed", header: t("qa.stats.failed") },
    { key: "pass_rate", header: t("qa.stats.passRate"), cell: (r) => pct(r.pass_rate) },
  ];
  const failureCols: TableColumn<FailureRow>[] = [
    {
      key: "case_name",
      header: t("qa.stats.caseName"),
      cell: (r) => <span className="block truncate">{r.case_name}</span>,
    },
    {
      key: "feature_name",
      header: t("qa.stats.feature"),
      width: "140px",
      cell: (r) => <span className="block truncate">{r.feature_name || "—"}</span>,
    },
    { key: "failures", header: t("qa.stats.failed"), width: "70px" },
  ];
  const flakyCols: TableColumn<FlakyRow>[] = [
    {
      key: "case_name",
      header: t("qa.stats.caseName"),
      cell: (r) => <span className="block truncate">{r.case_name}</span>,
    },
    { key: "runs", header: t("qa.stats.runs"), width: "70px" },
    { key: "failed", header: t("qa.stats.failed"), width: "70px" },
    {
      key: "flakiness",
      header: t("qa.stats.flakiness"),
      width: "90px",
      cell: (r) => pct(r.flakiness),
    },
  ];
  const modelCols: TableColumn<{ model: string; runs: number; total_tokens: number; cost_ms: number | null }>[] = [
    { key: "model", header: t("qa.stats.model"), cell: (r) => r.model || "—" },
    { key: "runs", header: t("qa.stats.runs"), width: "80px" },
    { key: "total_tokens", header: t("qa.stats.tokens"), width: "140px" },
    { key: "cost_ms", header: t("qa.stats.modelTime"), width: "100px", cell: (r) => dur(r.cost_ms) },
  ];
  const featureCols: TableColumn<Breakdown["top_failing_features"][number]>[] = [
    {
      key: "feature_name",
      header: t("qa.stats.feature"),
      cell: (r) => (
        <Link to={`/qa/features/${r.feature_id}`} className="text-primary hover:underline">
          {r.feature_name}
        </Link>
      ),
    },
    { key: "failures", header: t("qa.stats.failed"), width: "70px" },
  ];
  const kindCols: TableColumn<{ label: string; runs: number }>[] = [
    { key: "label", header: t("qa.exec.failureKind") },
    { key: "runs", header: t("qa.stats.runs"), width: "70px" },
  ];
  const bucketCols: TableColumn<{ bucket: string; runs: number }>[] = [
    { key: "bucket", header: t("qa.stats.durationBucket") },
    { key: "runs", header: t("qa.stats.runs"), width: "70px" },
  ];
  const statusLabel = (r: { key: string; label: string }) => {
    const k = STATUS_BREAKDOWN_KEYS[r.key];
    return k ? t(k as any) : r.label || r.key;
  };
  const statusCols: TableColumn<{
    key: string;
    label: string;
    runs: number;
    cases: number;
    failed_cases: number;
  }>[] = [
    {
      key: "label",
      header: t("qa.common.status"),
      cell: (r) => <Badge tone="neutral">{statusLabel(r)}</Badge>,
    },
    { key: "runs", header: t("qa.stats.runs"), width: "70px" },
    { key: "cases", header: t("qa.stats.cases"), width: "70px" },
    { key: "failed_cases", header: t("qa.stats.failed"), width: "70px" },
  ];

  const covCols: DataTableColumn<Coverage["requirements"][number]>[] = [
    {
      title: t("qa.stats.colRequirement"),
      render: (_v, r) => (
        <div className="min-w-0">
          <ReqLink id={r.requirement_id} title={r.requirement_title} />
        </div>
      ),
    },
    {
      title: t("qa.common.status"),
      width: 100,
      render: (_v, r) => <CoverageStatusBadge status={r.status} />,
    },
    {
      title: t("qa.stats.colFeatures"),
      width: 200,
      render: (_v, r) => (
        <span className="block truncate text-[0.75rem]" title={r.features.join("、")}>
          {r.features.length ? r.features.join("、") : "—"}
        </span>
      ),
    },
    {
      title: t("qa.stats.cases"),
      width: 80,
      align: "right",
      render: (_v, r) => <span className="tabular-nums">{r.case_count}</span>,
    },
    {
      title: t("qa.stats.colExecuted"),
      width: 80,
      align: "right",
      render: (_v, r) => <span className="tabular-nums">{r.executed}</span>,
    },
    {
      title: t("qa.stats.colPassedFailed"),
      width: 110,
      align: "right",
      render: (_v, r) => (
        <span className="tabular-nums">
          <span className="text-success">{r.passed}</span> /{" "}
          <span className={r.failed > 0 ? "text-danger" : ""}>{r.failed}</span>
        </span>
      ),
    },
    {
      title: t("qa.stats.colCoverage"),
      width: 90,
      align: "right",
      render: (_v, r) => <span className="tabular-nums">{pct(r.coverage_rate)}</span>,
    },
    {
      title: t("qa.stats.passRate"),
      width: 90,
      align: "right",
      render: (_v, r) => <span className="tabular-nums">{pct(r.pass_rate)}</span>,
    },
    {
      title: t("qa.stats.colLastRun"),
      width: 120,
      render: (_v, r) => <span className="text-[0.75rem]">{fmtWhen(r.last_run_at)}</span>,
    },
  ];

  const cov = coverage.data;

  return (
    <Page
      title={t("qa.stats.title")}
      desc={t("qa.stats.desc")}
      actions={
        <RefreshButton
          loading={stats.loading || stats.refreshing || coverage.loading || coverage.refreshing}
          onClick={() => {
            systems.reload();
            stats.reload();
            coverage.reload();
          }}
        />
      }
    >
      <QaNav />
      {systems.error ? (
        <div className="mb-3">
          <QueryState
            error={systems.error}
            errorStatus={systems.errorStatus}
            onRetry={() => systems.reload()}
            empty={false}
          >
            <span className="hidden" />
          </QueryState>
        </div>
      ) : null}
      <Toolbar>
        <SearchSelect
          value={systemId}
          onChange={(v) => {
            setSuggested(null);
            setSystemId(v == null ? null : Number(v));
          }}
          options={systems.data.map((s) => ({ value: s.id, label: s.name }))}
          placeholder={t("qa.projects.colSystem")}
          className="w-[220px]"
        />
        <div className="flex items-center gap-1 rounded-lg border border-border bg-card p-0.5">
          {DAY_OPTIONS.map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => setDays(d)}
              className={
                "rounded-md px-2.5 py-1 text-[0.75rem] transition-colors " +
                (days === d
                  ? "bg-primary/10 font-medium text-primary"
                  : "text-muted-foreground hover:text-foreground")
              }
            >
              {t("qa.stats.lastDays", { n: d })}
            </button>
          ))}
        </div>
        <span className="ml-auto text-[0.75rem] text-muted-foreground">{t("qa.stats.formula")}</span>
      </Toolbar>
      {stats.error && (
        <div className="mb-3">
          <ErrorHint
            error={stats.error}
            errorStatus={stats.errorStatus}
            onRetry={() => {
              stats.reload();
              coverage.reload();
            }}
          />
        </div>
      )}

      <Tabs value={tab} onValueChange={setTab} variant="segment">
        <TabsList className="mb-3">
          <TabsTrigger value="overview">{t("qa.stats.tabOverview")}</TabsTrigger>
          <TabsTrigger value="coverage">{t("qa.stats.tabCoverage")}</TabsTrigger>
        </TabsList>

        <TabsContent value="overview">
          {!systemId ? (
            <Empty>{t("qa.stats.pickSystem")}</Empty>
          ) : (
            <div className="flex flex-col gap-4">
              <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                <Kpi
                  label={t("qa.stats.firstPassRate")}
                  value={pct(o?.first_pass_rate ?? null)}
                  hint={t("qa.stats.retryRecovery", { v: pct(o?.retry_recovery_rate ?? null) })}
                  tone="info"
                />
                <Kpi
                  label={t("qa.stats.finalPassRate")}
                  value={pct(o?.final_pass_rate ?? null)}
                  hint={t("qa.stats.lowerBound", { v: pct(o?.pass_rate_lower_bound ?? null) })}
                  tone="success"
                />
                <Kpi
                  label={t("qa.stats.runs")}
                  value={o?.runs ?? 0}
                  hint={t("qa.stats.excludedInfra", { n: o?.excluded_infra_runs ?? 0 })}
                />
                <Kpi label={t("qa.stats.cases")} value={o?.sample_size ?? 0} />
                <Kpi
                  label={t("qa.stats.failed")}
                  value={o?.failed ?? 0}
                  tone={(o?.failed ?? 0) > 0 ? "danger" : "neutral"}
                  hint={t("qa.stats.retriedPassed", { n: o?.passed_after_retry ?? 0 })}
                />
                <Kpi
                  label={t("qa.stats.avgDuration")}
                  value={dur(o?.avg_duration_ms)}
                  hint={t("qa.stats.medianDuration", { v: dur(o?.median_duration_ms) })}
                />
                <Kpi label={t("qa.stats.aiCalls")} value={o?.ai_calls ?? 0} />
                <Kpi
                  label={t("qa.stats.tokens")}
                  value={o?.ai_total_tokens ?? 0}
                  hint={t("qa.stats.modelTime") + " " + dur(o?.ai_cost_ms)}
                />
              </div>

              {!stats.loading && o && o.runs === 0 && (
                <div className="flex flex-wrap items-center gap-2" data-testid="qa-stats-empty">
                  <div className="min-w-0 flex-1">
                    <Hint>{t("qa.stats.noDataForSystem", { n: days })}</Hint>
                  </div>
                  {suggested != null &&
                    (() => {
                      const target = systems.data.find((s) => s.id === suggested);
                      return target ? (
                        <Button
                          size="sm"
                          variant="outline"
                          className="rounded-lg"
                          onClick={() => {
                            setSuggested(null);
                            setSystemId(target.id);
                          }}
                        >
                          {t("qa.stats.viewSystem", { name: target.name })}
                        </Button>
                      ) : null;
                    })()}
                </div>
              )}

              <Card title={t("qa.stats.trendTitle")}>
                <MiniTable
                  data={stats.data.trend}
                  columns={trendCols}
                  rowKey={(r) => r.bucket || ""}
                  loading={stats.loading}
                  emptyText={<EmptyState title={t("common.noData")} />}
                />
              </Card>

              <div className="grid gap-4 lg:grid-cols-2">
                <Card title={t("qa.stats.statusDist")}>
                  <MiniTable
                    data={(b?.status_breakdown || []).map((r) => ({
                      key: r.key,
                      label: r.label || r.key,
                      runs: r.runs,
                      cases: r.cases,
                      failed_cases: r.failed_cases,
                    }))}
                    columns={statusCols}
                    rowKey={(r) => r.key}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card title={t("qa.stats.failureKinds")}>
                  <MiniTable
                    data={(b?.failure_kinds || []).map((x) => ({
                      label: x.kind ? failureKindLabel(t, x.kind) : x.label || "—",
                      runs: x.runs,
                    }))}
                    columns={kindCols}
                    rowKey={(r) => r.label}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card title={t("qa.stats.topFeatures")}>
                  <MiniTable
                    data={b?.top_failing_features || []}
                    columns={featureCols}
                    rowKey={(r) => r.feature_id}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card title={t("qa.stats.durationDist")}>
                  <MiniTable
                    data={(b?.duration_buckets || []).map((x) => ({
                      bucket: x.label || x.bucket,
                      runs: x.runs,
                    }))}
                    columns={bucketCols}
                    rowKey={(r) => r.bucket}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card title={t("qa.stats.failures")}>
                  <MiniTable
                    data={stats.data.failures}
                    columns={failureCols}
                    rowKey="test_case_id"
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card title={t("qa.stats.flaky")}>
                  <MiniTable
                    data={stats.data.flaky}
                    columns={flakyCols}
                    rowKey="test_case_id"
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
              </div>

              <Card title={t("qa.stats.cost")}>
                <MiniTable
                  data={stats.data.cost?.by_model || []}
                  columns={modelCols}
                  rowKey={(r) => r.model || "unknown"}
                  loading={stats.loading}
                  emptyText={<EmptyState title={t("common.noData")} />}
                />
              </Card>
            </div>
          )}
        </TabsContent>

        <TabsContent value="coverage">
          {!systemId ? (
            <Empty>{t("qa.stats.pickSystem")}</Empty>
          ) : (
            <QueryState
              error={coverage.error}
              errorStatus={coverage.errorStatus}
              loading={coverage.loading}
              empty={!cov}
              emptyText={t("common.noData")}
              onRetry={() => coverage.reload()}
              keepDataOnError
            >
              {cov ? (
                <div className="flex flex-col gap-4">
              <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
                <Kpi label={t("qa.stats.covTotal")} value={cov.summary.total} />
                <Kpi label={t("qa.stats.covCovered")} value={cov.summary.covered} tone="success" />
                <Kpi label={t("qa.stats.covPartial")} value={cov.summary.partial} tone="warning" />
                <Kpi label={t("qa.stats.covNotRun")} value={cov.summary.not_run} />
                <Kpi label={t("qa.stats.covFailed")} value={cov.summary.failed} tone="danger" />
                <Kpi
                  label={t("qa.stats.covGap")}
                  value={cov.summary.gap}
                  tone={cov.summary.gap > 0 ? "danger" : "neutral"}
                  hint={t("qa.stats.unmappedFeatures", { n: cov.summary.unmapped_features })}
                />
              </div>
              <Hint>{t("qa.stats.coverageHint")}</Hint>
                  <DataTable
                    rowKey="requirement_id"
                    dataSource={cov.requirements}
                    columns={covCols}
                    loading={coverage.loading}
                    emptyText={<EmptyState title={t("qa.stats.noCoverage")} />}
                  />
                </div>
              ) : null}
            </QueryState>
          )}
        </TabsContent>
      </Tabs>
    </Page>
  );
}
