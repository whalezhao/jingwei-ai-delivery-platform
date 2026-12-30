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

type TrendRow = {
  bucket: string;
  runs: number;
  total: number;
  passed: number;
  failed: number;
  pass_rate: number | null;
};
type FailureRow = {
  test_case_id: string;
  case_name: string;
  feature_name?: string | null;
  failures: number;
};
type FlakyRow = {
  test_case_id: string;
  case_name: string;
  runs: number;
  failed: number;
  flakiness: number;
};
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
        qa<FailureRow[]>(`/api/stats/failures?${q}&days=${days}&limit=5`),
        qa<FlakyRow[]>(`/api/stats/flaky?${q}&limit=5`),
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
    () =>
      systemId
        ? qa<Coverage>(`/api/stats/requirement-coverage?system_id=${systemId}`)
        : Promise.resolve(null),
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
    void Promise.all(Array.from({ length: Math.min(CONCURRENCY, queue.length) }, () => worker()));
    return () => {
      cancelled = true;
    };
  }, [systemId, days, stats.loading, stats.error, stats.data.overview, systems.data]);

  // 非排序表头内边距左右各 12px：列宽需 >= 表头字数 × 14 + 28 才不会截断；数值列统一右对齐
  const trendCols: TableColumn<TrendRow>[] = [
    { key: "bucket", header: t("qa.stats.day"), width: "110px", cell: (r) => (r.bucket || "").slice(0, 10) },
    { key: "runs", header: t("qa.stats.runs"), width: "108px", align: "right" },
    { key: "total", header: t("qa.stats.cases"), width: "100px", align: "right" },
    { key: "passed", header: t("qa.stats.passed"), width: "80px", align: "right" },
    { key: "failed", header: t("qa.stats.failed"), width: "80px", align: "right" },
    { key: "pass_rate", header: t("qa.stats.passRate"), width: "96px", align: "right", cell: (r) => pct(r.pass_rate) },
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
    { key: "failures", header: t("qa.stats.failed"), width: "76px", align: "right" },
  ];
  const flakyCols: TableColumn<FlakyRow>[] = [
    {
      key: "case_name",
      header: t("qa.stats.caseName"),
      cell: (r) => <span className="block truncate">{r.case_name}</span>,
    },
    { key: "runs", header: t("qa.stats.runs"), width: "108px", align: "right" },
    { key: "failed", header: t("qa.stats.failed"), width: "76px", align: "right" },
    {
      key: "flakiness",
      header: t("qa.stats.flakiness"),
      width: "104px",
      align: "right",
      cell: (r) => pct(r.flakiness),
    },
  ];
  const modelCols: TableColumn<{
    model: string;
    runs: number;
    total_tokens: number;
    cost_ms: number | null;
  }>[] = [
    { key: "model", header: t("qa.stats.model"), cell: (r) => r.model || "—" },
    { key: "runs", header: t("qa.stats.runs"), width: "108px", align: "right" },
    { key: "total_tokens", header: t("qa.stats.tokens"), width: "96px", align: "right" },
    {
      key: "cost_ms",
      header: t("qa.stats.modelTime"),
      width: "108px",
      align: "right",
      cell: (r) => dur(r.cost_ms),
    },
  ];
  const featureCols: TableColumn<Breakdown["top_failing_features"][number]>[] = [
    {
      key: "feature_name",
      header: t("qa.stats.feature"),
      cell: (r) => (
        <Link to={`/qa/features/${r.feature_id}`} className="block truncate text-primary hover:underline" title={r.feature_name}>
          {r.feature_name}
        </Link>
      ),
    },
    { key: "failures", header: t("qa.stats.failed"), width: "76px", align: "right" },
  ];
  const kindCols: TableColumn<{ label: string; runs: number }>[] = [
    { key: "label", header: t("qa.exec.failureKind") },
    { key: "runs", header: t("qa.stats.runs"), width: "108px", align: "right" },
  ];
  const bucketCols: TableColumn<{ bucket: string; runs: number }>[] = [
    { key: "bucket", header: t("qa.stats.durationBucket") },
    { key: "runs", header: t("qa.stats.runs"), width: "108px", align: "right" },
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
      width: "132px",
      cell: (r) => <Badge tone="neutral">{statusLabel(r)}</Badge>,
    },
    { key: "runs", header: t("qa.stats.runs"), width: "108px", align: "right" },
    { key: "cases", header: t("qa.stats.cases"), width: "100px", align: "right" },
    { key: "failed_cases", header: t("qa.stats.failed"), width: "76px", align: "right" },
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
      fit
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
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <QaNav className="mb-0 min-w-0 flex-1" />
      </div>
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

      <Tabs
        value={tab}
        onValueChange={setTab}
        variant="segment"
        className="flex min-h-0 flex-1 flex-col"
      >
        {/* 页签与系统/时间筛选同一行：不再单占一行高度，也避免按钮掉到筛选栏下方 */}
        <Toolbar className="mb-3 flex-nowrap overflow-x-auto xl:flex-wrap xl:overflow-visible">
          <TabsList wrapperClassName="w-auto shrink-0">
            <TabsTrigger value="overview">{t("qa.stats.tabOverview")}</TabsTrigger>
            <TabsTrigger value="coverage">{t("qa.stats.tabCoverage")}</TabsTrigger>
          </TabsList>
          <SearchSelect
            value={systemId}
            onChange={(v) => {
              setSuggested(null);
              setSystemId(v == null ? null : Number(v));
            }}
            options={systems.data.map((s) => ({ value: s.id, label: s.name }))}
            placeholder={t("qa.projects.colSystem")}
            className="w-[200px] shrink-0"
          />
          {tab === "overview" ? (
            <div className="flex shrink-0 items-center gap-1 rounded-lg border border-border bg-card p-0.5">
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
          ) : null}
          <span className="ml-auto hidden text-[0.75rem] text-muted-foreground 2xl:inline">
            {tab === "overview" ? t("qa.stats.formula") : t("qa.stats.coverageHint")}
          </span>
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

        <TabsContent value="overview" className="mt-0 flex min-h-0 flex-1 flex-col">
          {!systemId ? (
            <Empty>{t("qa.stats.pickSystem")}</Empty>
          ) : (
            <div className="flex min-h-0 flex-1 flex-col gap-3">
              <div className="grid shrink-0 grid-cols-2 gap-3 md:grid-cols-4">
                <Kpi
                  compact
                  label={t("qa.stats.firstPassRate")}
                  value={pct(o?.first_pass_rate ?? null)}
                  hint={t("qa.stats.retryRecovery", { v: pct(o?.retry_recovery_rate ?? null) })}
                  tone="info"
                />
                <Kpi
                  compact
                  label={t("qa.stats.finalPassRate")}
                  value={pct(o?.final_pass_rate ?? null)}
                  hint={t("qa.stats.lowerBound", { v: pct(o?.pass_rate_lower_bound ?? null) })}
                  tone="success"
                />
                <Kpi
                  compact
                  label={t("qa.stats.runs")}
                  value={o?.runs ?? 0}
                  hint={t("qa.stats.excludedInfra", { n: o?.excluded_infra_runs ?? 0 })}
                />
                <Kpi compact label={t("qa.stats.cases")} value={o?.sample_size ?? 0} />
                <Kpi
                  compact
                  label={t("qa.stats.failed")}
                  value={o?.failed ?? 0}
                  tone={(o?.failed ?? 0) > 0 ? "danger" : "neutral"}
                  hint={t("qa.stats.retriedPassed", { n: o?.passed_after_retry ?? 0 })}
                />
                <Kpi
                  compact
                  label={t("qa.stats.avgDuration")}
                  value={dur(o?.avg_duration_ms)}
                  hint={t("qa.stats.medianDuration", { v: dur(o?.median_duration_ms) })}
                />
                <Kpi compact label={t("qa.stats.aiCalls")} value={o?.ai_calls ?? 0} />
                <Kpi
                  compact
                  label={t("qa.stats.tokens")}
                  value={o?.ai_total_tokens ?? 0}
                  hint={t("qa.stats.modelTime") + " " + dur(o?.ai_cost_ms)}
                />
              </div>

              {!stats.loading && o && o.runs === 0 && (
                <div className="flex shrink-0 flex-wrap items-center gap-2" data-testid="qa-stats-empty">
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

              {/* 卡片固定高度（grid-auto-rows），卡片内表格贴合行数不单独滚动；超出可视区域统一在这个网格容器内滚动 */}
              {/* 卡片固定高度（每行 264px），表格按行数自然高度展示、不单独滚动；超出一屏在网格容器内统一滚动 */}
              <div className="grid min-h-0 flex-1 grid-cols-1 auto-rows-[264px] content-start gap-3 overflow-y-auto pr-1 md:grid-cols-2 xl:grid-cols-2">
                <Card
                  title={t("qa.stats.trendTitle")}
                  className="flex h-full flex-col overflow-hidden md:col-span-2 xl:col-span-2 xl:row-span-2"
                  headerClassName="shrink-0 py-2"
                  bodyClassName="flex min-h-0 flex-1 flex-col p-2.5"
                >
                  <MiniTable
                    rowHeight={32}
                    data={[...stats.data.trend].slice(-14)}
                    columns={trendCols}
                    rowKey={(r) => r.bucket || ""}
                    maxRows={14}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card
                  title={t("qa.stats.statusDist")}
                  className="flex h-full flex-col overflow-hidden"
                  headerClassName="shrink-0 py-2"
                  bodyClassName="flex min-h-0 flex-1 flex-col p-2.5"
                >
                  <MiniTable
                    rowHeight={32}
                    data={(b?.status_breakdown || []).map((r) => ({
                      key: r.key,
                      label: r.label || r.key,
                      runs: r.runs,
                      cases: r.cases,
                      failed_cases: r.failed_cases,
                    }))}
                    columns={statusCols}
                    rowKey={(r) => r.key}
                    maxRows={5}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card
                  title={t("qa.stats.failureKinds")}
                  className="flex h-full flex-col overflow-hidden"
                  headerClassName="shrink-0 py-2"
                  bodyClassName="flex min-h-0 flex-1 flex-col p-2.5"
                >
                  <MiniTable
                    rowHeight={32}
                    data={(b?.failure_kinds || []).slice(0, 5).map((x) => ({
                      label: x.kind ? failureKindLabel(t, x.kind) : x.label || "—",
                      runs: x.runs,
                    }))}
                    columns={kindCols}
                    rowKey={(r) => r.label}
                    maxRows={5}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card
                  title={t("qa.stats.topFeatures")}
                  className="flex h-full flex-col overflow-hidden"
                  headerClassName="shrink-0 py-2"
                  bodyClassName="flex min-h-0 flex-1 flex-col p-2.5"
                >
                  <MiniTable
                    rowHeight={32}
                    data={(b?.top_failing_features || []).slice(0, 5)}
                    columns={featureCols}
                    rowKey={(r) => r.feature_id}
                    maxRows={5}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card
                  title={t("qa.stats.durationDist")}
                  className="flex h-full flex-col overflow-hidden"
                  headerClassName="shrink-0 py-2"
                  bodyClassName="flex min-h-0 flex-1 flex-col p-2.5"
                >
                  <MiniTable
                    rowHeight={32}
                    data={(b?.duration_buckets || []).slice(0, 5).map((x) => ({
                      bucket: x.label || x.bucket,
                      runs: x.runs,
                    }))}
                    columns={bucketCols}
                    rowKey={(r) => r.bucket}
                    maxRows={5}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card
                  title={t("qa.stats.cost")}
                  className="flex h-full flex-col overflow-hidden"
                  headerClassName="shrink-0 py-2"
                  bodyClassName="flex min-h-0 flex-1 flex-col p-2.5"
                >
                  <MiniTable
                    rowHeight={32}
                    data={(stats.data.cost?.by_model || []).slice(0, 5)}
                    columns={modelCols}
                    rowKey={(r) => r.model || "unknown"}
                    maxRows={5}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card
                  title={t("qa.stats.failures")}
                  className="flex h-full flex-col overflow-hidden"
                  headerClassName="shrink-0 py-2"
                  bodyClassName="flex min-h-0 flex-1 flex-col p-2.5"
                >
                  <MiniTable
                    rowHeight={32}
                    data={stats.data.failures.slice(0, 5)}
                    columns={failureCols}
                    rowKey="test_case_id"
                    maxRows={5}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
                <Card
                  title={t("qa.stats.flaky")}
                  className="flex h-full flex-col overflow-hidden"
                  headerClassName="shrink-0 py-2"
                  bodyClassName="flex min-h-0 flex-1 flex-col p-2.5"
                >
                  <MiniTable
                    rowHeight={32}
                    data={stats.data.flaky.slice(0, 5)}
                    columns={flakyCols}
                    rowKey="test_case_id"
                    maxRows={5}
                    loading={stats.loading}
                    emptyText={<EmptyState title={t("common.noData")} />}
                  />
                </Card>
              </div>
            </div>
          )}
        </TabsContent>

        <TabsContent value="coverage" className="mt-0 flex min-h-0 flex-1 flex-col">
          {!systemId ? (
            <Empty>{t("qa.stats.pickSystem")}</Empty>
          ) : (
            <div className="flex min-h-0 flex-1 flex-col">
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
                  <div className="flex min-h-0 flex-1 flex-col gap-3">
                    <div className="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-6">
                      <Kpi label={t("qa.stats.covTotal")} value={cov.summary.total} />
                      <Kpi
                        label={t("qa.stats.covCovered")}
                        value={cov.summary.covered}
                        tone="success"
                      />
                      <Kpi
                        label={t("qa.stats.covPartial")}
                        value={cov.summary.partial}
                        tone="warning"
                      />
                      <Kpi label={t("qa.stats.covNotRun")} value={cov.summary.not_run} />
                      <Kpi
                        label={t("qa.stats.covFailed")}
                        value={cov.summary.failed}
                        tone="danger"
                      />
                      <Kpi
                        label={t("qa.stats.covGap")}
                        value={cov.summary.gap}
                        tone={cov.summary.gap > 0 ? "danger" : "neutral"}
                        hint={t("qa.stats.unmappedFeatures", { n: cov.summary.unmapped_features })}
                      />
                    </div>
                    <Hint className="shrink-0 2xl:hidden">{t("qa.stats.coverageHint")}</Hint>
                    <DataTable
                      rowKey="requirement_id"
                      dataSource={cov.requirements}
                      columns={covCols}
                      loading={coverage.loading}
                        className="min-h-0 flex-1"
                      emptyText={<EmptyState title={t("qa.stats.noCoverage")} />}
                    />
                  </div>
                ) : null}
              </QueryState>
            </div>
          )}
        </TabsContent>
      </Tabs>
    </Page>
  );
}
