import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  Activity,
  BarChart3,
  CirclePlay,
  FileText,
  ListChecks,
  Sparkles,
} from "lucide-react";
import Page from "../../ui/Page";
import { useGroup } from "../../group";
import { qa, type QaBatch, type QaTaskList, type QaWorkerStatus } from "../../qa";
import { isActiveTaskStatus } from "../../lib/qaStatus";
import {
  BatchStatus,
  Card,
  Empty,
  QueryState,
  Kpi,
  Progress,
  QaNav,
  RefreshButton,
  ReqLink,
  TriggerBadge,
  envLabel,
  fmtWhen,
  useQaData,
} from "./kit";

type BatchList = { items: QaBatch[]; total: number };

export default function QaHome() {
  const { t } = useTranslation();
  const { projectId, groupId, projects } = useGroup();

  const [activeHint, setActiveHint] = useState(false);
  const batches = useQaData<BatchList>(
    () => {
      const p = new URLSearchParams();
      if (projectId) p.set("project_id", String(projectId));
      if (groupId) p.set("group_id", String(groupId));
      const qs = p.toString();
      return qa<BatchList>(`/api/batches${qs ? `?${qs}` : ""}`);
    },
    [projectId, groupId],
    { initial: { items: [], total: 0 }, pollMs: activeHint ? 5000 : undefined },
  );
  const workers = useQaData<QaWorkerStatus | null>(
    () => qa<QaWorkerStatus>("/api/workers/status"),
    [],
    { initial: null },
  );
  const tasks = useQaData<QaTaskList>(
    () => {
      const p = new URLSearchParams();
      if (projectId) p.set("project_id", String(projectId));
      if (groupId) p.set("group_id", String(groupId));
      const qs = p.toString();
      return qa<QaTaskList>(`/api/tasks${qs ? `?${qs}` : ""}`);
    },
    [projectId, groupId],
    { initial: { items: [], total: 0 } },
  );

  const items = batches.data.items;
  const active = useMemo(
    () => items.some((b) => b.status === "running" || b.status === "queued" || b.status === "pending"),
    [items],
  );
  useEffect(() => {
    setActiveHint(active);
  }, [active]);

  const running = items.filter((b) => b.status === "running" || b.status === "queued").length;
  const attention = items.filter(
    (b) =>
      b.status === "completed_with_failures" ||
      b.status === "failed" ||
      b.status === "partial" ||
      b.ai_verdict === "risky" ||
      b.ai_verdict === "needs_attention",
  ).length;
  const reqBatches = items.filter((b) => b.task_type === "requirement_test");
  const recent = items;
  const w = workers.data;
  const onlineWorkers = w ? w.workers.filter((x) => x.age_seconds <= w.worker_stale_seconds).length : 0;
  const totalWorkers = w ? w.workers.length : 0;
  const activeTaskCount = tasks.data.items.filter((x) =>
    isActiveTaskStatus(x.status),
  ).length;
  const projectName = projects.find((p) => p.id === projectId)?.name;

  return (
    <Page
      title={t("qa.home.title")}
      desc={t("qa.home.desc")}
      actions={
        <RefreshButton
          loading={
            batches.loading ||
            batches.refreshing ||
            workers.loading ||
            workers.refreshing ||
            tasks.loading ||
            tasks.refreshing
          }
          onClick={() => {
            batches.reload();
            workers.reload();
            tasks.reload();
          }}
        />
      }
    >
      <QaNav />

      {batches.error ? (
        <div className="mb-4">
          <QueryState
            error={batches.error}
            errorStatus={batches.errorStatus}
            onRetry={() => batches.reload()}
            empty={false}
          >
            <span className="hidden" />
          </QueryState>
        </div>
      ) : null}
      {workers.error ? (
        <div className="mb-4">
          <QueryState
            error={workers.error}
            errorStatus={workers.errorStatus}
            onRetry={() => workers.reload()}
            empty={false}
          >
            <span className="hidden" />
          </QueryState>
        </div>
      ) : null}
      {tasks.error ? (
        <div className="mb-4">
          <QueryState
            error={tasks.error}
            errorStatus={tasks.errorStatus}
            onRetry={() => tasks.reload()}
            empty={false}
          >
            <span className="hidden" />
          </QueryState>
        </div>
      ) : null}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Kpi
          label={t("qa.home.kpiActive")}
          value={running}
          tone={running > 0 ? "info" : "neutral"}
          hint={t("qa.home.kpiActiveHint", { n: tasks.data.total })}
        />
        <Kpi
          label={t("qa.home.kpiAttention")}
          value={attention}
          tone={attention > 0 ? "danger" : "success"}
          hint={t("qa.home.kpiAttentionHint")}
        />
        <Kpi
          label={t("qa.home.kpiReqTests")}
          value={reqBatches.length}
          tone="neutral"
          hint={t("qa.home.kpiReqTestsHint")}
        />
        <Kpi
          label={t("qa.home.kpiWorkers")}
          value={`${onlineWorkers}/${totalWorkers}`}
          tone={totalWorkers > 0 && onlineWorkers === 0 ? "danger" : "success"}
          hint={t("qa.home.kpiWorkersHint", {
            active: w?.active_runs ?? 0,
            queued: w?.queued_runs ?? 0,
          })}
        />
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-[1.5fr_1fr]">
        <Card
          title={t("qa.home.recentRuns")}
          extra={
            <Link to="/qa/executions" className="text-[0.75rem] text-primary hover:underline">
              {t("qa.home.viewAll")}
            </Link>
          }
          bodyClassName="p-0"
        >
          {recent.length === 0 ? (
            <Empty>{batches.loading ? t("qa.common.loading") : t("qa.exec.empty")}</Empty>
          ) : (
            <ul className="divide-y divide-border">
              {recent.map((b) => (
                <li key={b.id}>
                  <Link
                    to={`/qa/executions/${b.id}`}
                    className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5 transition-colors hover:bg-muted/40"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[0.8125rem] font-medium text-foreground">
                        {b.name || b.task_name || b.id.slice(0, 8)}
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[0.75rem] text-muted-foreground">
                        <TriggerBadge trigger={b.trigger} />
                        {b.requirement_code && (
                          <span className="font-mono text-[0.6875rem]" title={b.requirement_title || undefined}>
                            {b.requirement_code}
                          </span>
                        )}
                        {b.environment_name && <span>{envLabel(t, b.environment_name)}</span>}
                        <span>{fmtWhen(b.created_at)}</span>
                      </div>
                    </div>
                    <Progress passed={b.passed} failed={b.failed} total={b.total} />
                    <BatchStatus status={b.status} />
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <div className="flex flex-col gap-4">
          <Card title={t("qa.home.reqTests")} bodyClassName="p-0">
            {reqBatches.length === 0 ? (
              <Empty>{t("qa.home.noReqTests")}</Empty>
            ) : (
              <ul className="divide-y divide-border">
                {reqBatches.map((b) => (
                  <li key={b.id} className="px-4 py-2.5">
                    <div className="flex min-w-0 items-center justify-between gap-2">
                      <span className="min-w-0 flex-1">
                        <ReqLink
                          id={b.requirement_id}
                          code={b.requirement_code}
                          title={b.requirement_title}
                        />
                      </span>
                      <BatchStatus status={b.status} />
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 text-[0.75rem] text-muted-foreground">
                      <TriggerBadge trigger={b.trigger} />
                      {b.environment_name && <span>{envLabel(t, b.environment_name)}</span>}
                      <span>
                        {b.passed}/{b.total}
                      </span>
                      <Link
                        to={`/qa/executions/${b.id}`}
                        className="ml-auto text-primary hover:underline"
                      >
                        {t("qa.home.openReport")}
                      </Link>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <Card title={t("qa.home.quick")} bodyClassName="grid grid-cols-2 gap-2 p-3">
            <QuickLink to="/qa/features" icon={Sparkles} label={t("qa.home.qAiCase")} />
            <QuickLink to="/qa/tasks" icon={CirclePlay} label={t("qa.home.qRegression")} />
            <QuickLink to="/qa/executions" icon={ListChecks} label={t("qa.home.qExecutions")} />
            <QuickLink to="/qa/stats" icon={BarChart3} label={t("qa.home.qStats")} />
            <QuickLink to="/reqs" icon={FileText} label={t("qa.home.qReqs")} />
            <QuickLink to="/qa/workers" icon={Activity} label={t("qa.home.qWorkers")} />
          </Card>
        </div>
      </div>

      {projectName && (
        <div className="mt-3 text-[0.75rem] text-muted-foreground">
          {t("qa.home.scope", { name: projectName, n: activeTaskCount })}
        </div>
      )}
    </Page>
  );
}

function QuickLink({
  to,
  icon: Icon,
  label,
}: {
  to: string;
  icon: typeof Sparkles;
  label: string;
}) {
  return (
    <Link
      to={to}
      className="flex items-center gap-2 rounded-lg border border-border px-3 py-2.5 text-[0.8125rem] text-foreground transition-colors hover:border-(--color-border-strong) hover:bg-muted/40"
    >
      <Icon className="size-4 text-primary" />
      <span className="truncate">{label}</span>
    </Link>
  );
}
