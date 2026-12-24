import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ArrowLeft, Play, Trash2 } from "lucide-react";
import Page from "../../ui/Page";
import { mergeSearchParams } from "../../lib/searchParams";
import DataTable, { type DataTableColumn } from "../../ui/DataTable";
import Badge from "../../ui/Badge";
import SearchSelect from "../../ui/SearchSelect";
import { Field } from "../../ui/form";
import { Button } from "../../components/motion/button/index";
import { Input } from "../../components/motion/input";
import Textarea from "../../ui/Textarea";
import { Switch } from "../../components/motion/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../../components/motion/tabs";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../../components/motion/center-morph-modal";
import { toast } from "../../ui/toast";
import { confirm } from "../../ui/confirm";
import InlineError from "../../ui/InlineError";
import EmptyState from "../../ui/EmptyState";
import { dur, qa, type QaBatch, type QaTask } from "../../qa";
import { QA_DEFAULT_ENV, intersectEnvNames } from "../../lib/qaEnvs";
import {
  BatchStatus,
  Card,
  Empty,
  ErrorHint,
  Hint,
  Progress,
  QaNav,
  RefreshButton,
  ReqLink,
  StageBadge,
  Toolbar,
  fmtWhen,
  useQaData,
} from "./kit";

type TaskCase = {
  id: string;
  name: string;
  priority: string | null;
  defect_ids: string[] | null;
  is_active: boolean;
  effective_stage: string;
  feature_id: string;
  feature_name: string;
  feature_requirement_id: number | null;
  system_id: number;
};

type TaskFeature = {
  id: string;
  name: string;
  stage: string;
  system_id: number;
  requirement_id: number | null;
};

type Tag = {
  id: string;
  system_id: number;
  name: string;
  color?: string | null;
  description?: string | null;
};

type Schedule = {
  id: string;
  task_id: string;
  cron: string;
  timezone: string;
  enabled: boolean;
  next_run_at: string | null;
  last_run_at: string | null;
  last_batch_id: string | null;
  last_status: string | null;
  last_error: string | null;
  overlap_skipped: boolean;
};

type Signoff = {
  signed: boolean;
  stale: boolean;
  current_case_count: number;
  signoff: {
    id: string;
    case_hash: string;
    case_count: number;
    note: string | null;
    signed_at: string;
    signed_by_name: string | null;
  } | null;
};

type FlowSummary = {
  id: string;
  system_id: number;
  name: string;
  description: string | null;
  node_count: number;
  edge_count: number;
  current_version_no: number;
  updated_at: string;
};

type Dependency = { case_id: string; depends_on_case_id: string };
type BatchList = { items: QaBatch[]; total: number };

export default function QaTaskDetail() {
  const { tid } = useParams();
  const taskId = tid || "";
  const { t } = useTranslation();
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") || "cases";
  const [running, setRunning] = useState(false);
  const [editing, setEditing] = useState(false);

  const task = useQaData<QaTask | null>(
    () => qa<QaTask>(`/api/tasks/${taskId}`),
    [taskId],
    {
      initial: null,
      pollMs: 4000,
      // 运行/排队中自动推进状态；终态停止，首屏失败也可恢复
      pollWhen: (data) =>
        !data || data.status === "queued" || data.status === "running",
    },
  );

  const runNow = async () => {
    if (!taskId) return;
    setRunning(true);
    try {
      const r = await qa<{ batch_id: string; batches: { batch_id: string }[] }>(
        `/api/tasks/${taskId}/run`,
        { method: "POST", body: JSON.stringify({}) },
      );
      toast.success(t("qa.tasks.runStarted", { n: r.batches.length, count: r.batches.length }));
      const bid = r.batches?.[0]?.batch_id || r.batch_id;
      if (bid) nav(`/qa/executions/${bid}`);
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setRunning(false);
    }
  };

  const removeTask = async () => {
    const ok = await confirm({
      title: t("qa.tasks.deleteTitle", { name: task.data?.name || "" }),
      description: t("qa.tasks.deleteDesc"),
      danger: true,
      confirmText: t("qa.common.delete"),
    });
    if (!ok) return;
    try {
      await qa(`/api/tasks/${taskId}`, { method: "DELETE" });
      toast.success(t("qa.tasks.deleted"));
      nav("/qa/tasks");
    } catch (e: any) {
      toast.error(e?.message || String(e));
    }
  };

  const tk = task.data;

  if (task.error) {
    return (
      <Page title={t("qa.taskDetail.title")}>
        <QaNav />
        <ErrorHint
          error={task.error}
          errorStatus={task.errorStatus}
          onRetry={() => task.reload()}
        />
        <div className="mt-3">
          <Link to="/qa/tasks" className="text-[0.8125rem] text-primary hover:underline">
            {t("qa.taskDetail.back")}
          </Link>
        </div>
      </Page>
    );
  }

  return (
    <Page
      title={tk?.name || t("qa.taskDetail.title")}
      desc={
        tk ? (
          <span className="flex flex-wrap items-center gap-2">
            <Badge tone="neutral">{t(`qa.taskType.${tk.type}` as any)}</Badge>
            <BatchStatus status={tk.status} />
            {tk.system_name && (
              <Link to={`/systems/${tk.system_id}/qa`} className="text-primary hover:underline">
                {tk.system_name}
              </Link>
            )}
            {tk.requirement_id != null && (
              <ReqLink
                id={tk.requirement_id}
                code={tk.requirement_code}
                title={tk.requirement_title}
              />
            )}
            {tk.environment_name && <span>{tk.environment_name}</span>}
            <span>{t("qa.taskDetail.featureCaseCount", { f: tk.feature_count, c: tk.case_count })}</span>
            {tk.last_run_at && (
              <span>{t("qa.tasks.colLastRun")} {fmtWhen(tk.last_run_at)}</span>
            )}
          </span>
        ) : null
      }
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" className="rounded-lg" onClick={runNow} disabled={running}>
            <Play className="size-3.5" />
            {t("qa.tasks.run")}
          </Button>
          <Button variant="outline" size="sm" className="rounded-lg" onClick={() => setEditing(true)}>
            {t("qa.common.edit")}
          </Button>
          <Button variant="outline" size="sm" className="rounded-lg" onClick={removeTask}>
            <Trash2 className="size-3.5" />
            {t("qa.common.delete")}
          </Button>
          <RefreshButton loading={task.loading} onClick={task.reload} />
          <Link to="/qa/tasks" className="inline-flex items-center gap-1 text-[0.8125rem] text-primary hover:underline">
            <ArrowLeft className="size-3.5" />
            {t("qa.taskDetail.back")}
          </Link>
        </div>
      }
    >
      <QaNav />
      {tk?.description && (
        <div className="mb-3 text-[0.8125rem] text-muted-foreground">{tk.description}</div>
      )}
      {tk?.last_batch_id && (
        <div className="mb-3 text-[0.75rem] text-muted-foreground">
          {t("qa.taskDetail.lastBatch")}：
          <Link to={`/qa/executions/${tk.last_batch_id}`} className="text-primary hover:underline">
            {tk.last_batch_id.slice(0, 8)}
          </Link>
        </div>
      )}

      <Tabs
        value={tab}
        onValueChange={(k) =>
          setSp((prev) => mergeSearchParams(prev, { tab: k === "cases" ? null : k }))
        }
        variant="segment"
      >
        <TabsList className="mb-3">
          <TabsTrigger value="cases">{t("qa.taskDetail.tabCases")}</TabsTrigger>
          <TabsTrigger value="features">{t("qa.taskDetail.tabFeatures")}</TabsTrigger>
          <TabsTrigger value="batches">{t("qa.taskDetail.tabBatches")}</TabsTrigger>
          <TabsTrigger value="flow">{t("qa.taskDetail.tabFlow")}</TabsTrigger>
          <TabsTrigger value="tags">{t("qa.taskDetail.tabTags")}</TabsTrigger>
          <TabsTrigger value="schedule">{t("qa.taskDetail.tabSchedule")}</TabsTrigger>
          <TabsTrigger value="signoff">{t("qa.taskDetail.tabSignoff")}</TabsTrigger>
        </TabsList>
        <TabsContent value="cases">
          <CasesTab taskId={taskId} />
        </TabsContent>
        <TabsContent value="features">
          <TaskFeaturesTab taskId={taskId} />
        </TabsContent>
        <TabsContent value="batches">
          {tk && <TaskBatchesTab task={tk} />}
        </TabsContent>
        <TabsContent value="flow">
          {tk && <TaskFlowTab task={tk} />}
        </TabsContent>
        <TabsContent value="tags">
          {tk && <TaskTagsTab task={tk} />}
        </TabsContent>
        <TabsContent value="schedule">
          <TaskScheduleTab taskId={taskId} />
        </TabsContent>
        <TabsContent value="signoff">
          <TaskSignoffTab taskId={taskId} />
        </TabsContent>
      </Tabs>

      {tk && (
        <EditTaskModal
          open={editing}
          onOpenChange={setEditing}
          task={tk}
          onSaved={() => {
            setEditing(false);
            task.reload();
          }}
        />
      )}
    </Page>
  );
}

/* ------------------------------------------------------------------ 用例 */

function CasesTab({ taskId }: { taskId: string }) {
  const { t } = useTranslation();
  const cases = useQaData<TaskCase[]>(() => qa<TaskCase[]>(`/api/tasks/${taskId}/cases`), [taskId], {
    initial: [] as TaskCase[],
  });
  const columns: DataTableColumn<TaskCase>[] = [
    {
      title: t("qa.stats.caseName"),
      dataIndex: "name",
      sortable: true,
      render: (_v, c) => (
        <Link
          to={`/qa/cases/${c.id}`}
          className="font-medium text-foreground hover:text-primary hover:underline"
        >
          {c.name}
        </Link>
      ),
    },
    {
      title: t("qa.stats.feature"),
      width: 180,
      render: (_v, c) => (
        <Link to={`/qa/features/${c.feature_id}`} className="text-primary hover:underline">
          {c.feature_name}
        </Link>
      ),
    },
    {
      title: t("qa.case.priority"),
      width: 80,
      render: (_v, c) => <Badge tone="neutral">{c.priority || "—"}</Badge>,
    },
    {
      title: t("qa.taskDetail.colStage"),
      width: 90,
      render: (_v, c) => (
        <span className="text-[0.75rem]">
          <StageBadge stage={c.effective_stage} />
        </span>
      ),
    },
    {
      title: t("qa.case.active"),
      width: 80,
      render: (_v, c) =>
        c.is_active ? (
          <Badge tone="success">{t("qa.common.on")}</Badge>
        ) : (
          <Badge tone="neutral">{t("qa.common.off")}</Badge>
        ),
    },
  ];
  return (
    <>
      <Toolbar>
        <span className="text-[0.75rem] text-muted-foreground">
          {t("qa.taskDetail.caseHint", { n: cases.data.length })}
        </span>
      </Toolbar>
      {cases.error ? (
        <div className="mb-3">
          <ErrorHint
            error={cases.error}
            errorStatus={cases.errorStatus}
            onRetry={() => cases.reload()}
          />
        </div>
      ) : null}
      <DataTable
        rowKey="id"
        dataSource={cases.data}
        columns={columns}
        loading={cases.loading}
        emptyText={<EmptyState title={t("qa.taskDetail.noCases")} />}
      />
    </>
  );
}

/* ------------------------------------------------------------------ 功能 */

function TaskFeaturesTab({ taskId }: { taskId: string }) {
  const { t } = useTranslation();
  const features = useQaData<TaskFeature[]>(
    () => qa<TaskFeature[]>(`/api/tasks/${taskId}/features`),
    [taskId],
    { initial: [] as TaskFeature[] },
  );
  const columns: DataTableColumn<TaskFeature>[] = [
    {
      title: t("qa.stats.feature"),
      dataIndex: "name",
      sortable: true,
      render: (_v, f) => (
        <Link
          to={`/qa/features/${f.id}`}
          className="font-medium text-foreground hover:text-primary hover:underline"
        >
          {f.name}
        </Link>
      ),
    },
    {
      title: t("qa.taskDetail.colStage"),
      width: 110,
      render: (_v, f) => (
        <StageBadge stage={f.stage} />
      ),
    },
    {
      title: t("qa.feature.requirement"),
      width: 200,
      render: (_v, f) =>
        f.requirement_id ? (
          <ReqLink id={f.requirement_id} />
        ) : (
          <span className="text-muted-foreground">—</span>
        ),
    },
  ];
  return (
    <>
      {features.error ? (
        <div className="mb-3">
          <ErrorHint
            error={features.error}
            errorStatus={features.errorStatus}
            onRetry={() => features.reload()}
          />
        </div>
      ) : null}
      <DataTable
        rowKey="id"
        dataSource={features.data}
        columns={columns}
        loading={features.loading}
        emptyText={<EmptyState title={t("qa.feature.caseCount")} />}
      />
    </>
  );
}

/* ------------------------------------------------------------------ 执行记录 */

function TaskBatchesTab({ task }: { task: QaTask }) {
  const { t } = useTranslation();
  const nav = useNavigate();
  const batches = useQaData<BatchList>(
    () =>
      qa<BatchList>(
        `/api/batches?system_id=${task.system_id}&task_id=${task.id}`,
      ),
    [task.id, task.system_id],
    { initial: { items: [], total: 0 } },
  );
  const columns: DataTableColumn<QaBatch>[] = [
    {
      title: t("qa.taskDetail.colStarted"),
      width: 140,
      render: (_v, b) => <span className="text-[0.75rem]">{fmtWhen(b.created_at)}</span>,
    },
    {
      title: t("qa.batch.environment"),
      width: 110,
      render: (_v, b) => b.environment_name || "—",
    },
    {
      title: t("qa.common.status"),
      width: 120,
      render: (_v, b) => <BatchStatus status={b.status} />,
    },
    {
      title: t("qa.taskDetail.colResult"),
      width: 180,
      render: (_v, b) => <Progress passed={b.passed} failed={b.failed} total={b.total} />,
    },
    {
      title: t("qa.batch.duration"),
      width: 90,
      render: (_v, b) => <span className="tabular-nums text-[0.75rem]">{dur(b.duration_ms)}</span>,
    },
    {
      title: t("qa.common.actions"),
      width: 100,
      render: (_v, b) => (
        <Link
          to={`/qa/executions/${b.id}`}
          onClick={(e) => e.stopPropagation()}
          className="text-[0.75rem] text-primary hover:underline"
        >
          {t("qa.taskDetail.view")}
        </Link>
      ),
    },
  ];
  return (
    <>
      <Toolbar>
        <Link to={`/qa/executions?task_id=${task.id}`} className="text-[0.75rem] text-primary hover:underline">
          {t("qa.taskDetail.allBatches")}
        </Link>
      </Toolbar>
      {batches.error ? (
        <div className="mb-3">
          <ErrorHint
            error={batches.error}
            errorStatus={batches.errorStatus}
            onRetry={() => batches.reload()}
          />
        </div>
      ) : null}
      <DataTable
        rowKey="id"
        dataSource={batches.data.items}
        columns={columns}
        loading={batches.loading}
        emptyText={<EmptyState title={t("qa.tasks.noRun")} />}
        onRowClick={(b) => nav(`/qa/executions/${b.id}`)}
      />
    </>
  );
}

/* ------------------------------------------------------------------ 编排 */

function TaskFlowTab({ task }: { task: QaTask }) {
  const { t } = useTranslation();
  const [applying, setApplying] = useState<string | null>(null);
  const flows = useQaData<FlowSummary[]>(
    () => qa<FlowSummary[]>(`/api/systems/${task.system_id}/case-flows`),
    [task.system_id],
    { initial: [] as FlowSummary[] },
  );
  const deps = useQaData<{ dependencies: Dependency[] }>(
    () => qa<{ dependencies: Dependency[] }>(`/api/tasks/${task.id}/case-dependencies`),
    [task.id],
    { initial: { dependencies: [] } },
  );
  const cases = useQaData<TaskCase[]>(() => qa<TaskCase[]>(`/api/tasks/${task.id}/cases`), [task.id], {
    initial: [] as TaskCase[],
  });
  const caseName = useMemo(() => {
    const m = new Map<string, string>();
    for (const c of cases.data) m.set(c.id, c.name);
    return m;
  }, [cases.data]);

  const apply = async (flowId: string) => {
    setApplying(flowId);
    try {
      const r = await qa<{ added_cases: number; added_edges: number; dependency_count: number }>(
        `/api/tasks/${task.id}/apply-flow`,
        { method: "POST", body: JSON.stringify({ flow_id: flowId }) },
      );
      toast.success(
        t("qa.taskDetail.flowApplied", {
          c: r.added_cases,
          e: r.added_edges,
          d: r.dependency_count,
        }),
      );
      deps.reload();
      cases.reload();
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setApplying(null);
    }
  };

  const depCols: DataTableColumn<Dependency>[] = [
    {
      title: t("qa.taskDetail.depCase"),
      render: (_v, d) => (
        <Link to={`/qa/cases/${d.case_id}`} className="text-primary hover:underline">
          {caseName.get(d.case_id) || d.case_id.slice(0, 8)}
        </Link>
      ),
    },
    {
      title: t("qa.taskDetail.depOn"),
      render: (_v, d) => (
        <Link to={`/qa/cases/${d.depends_on_case_id}`} className="text-primary hover:underline">
          {caseName.get(d.depends_on_case_id) || d.depends_on_case_id.slice(0, 8)}
        </Link>
      ),
    },
  ];

  return (
    <div className="space-y-4">
      {flows.error ? (
        <ErrorHint
          error={flows.error}
          errorStatus={flows.errorStatus}
          onRetry={() => flows.reload()}
        />
      ) : null}
      {deps.error ? (
        <ErrorHint
          error={deps.error}
          errorStatus={deps.errorStatus}
          onRetry={() => deps.reload()}
        />
      ) : null}
      <Card
        title={t("qa.taskDetail.flowTitle")}
        extra={
          <Link to="/qa/flows" className="text-[0.75rem] text-primary hover:underline">
            {t("qa.flows.title")}
          </Link>
        }
        bodyClassName="p-0"
      >
        {flows.data.length === 0 ? (
          <Empty>{t("qa.flows.empty")}</Empty>
        ) : (
          <ul className="divide-y divide-border">
            {flows.data.map((f) => (
              <li key={f.id} className="flex flex-wrap items-center gap-2 px-4 py-2.5">
                <Link
                  to={`/qa/flows/${f.id}`}
                  className="text-[0.8125rem] font-medium text-foreground hover:text-primary hover:underline"
                >
                  {f.name}
                </Link>
                <span className="text-[0.75rem] text-muted-foreground">
                  {t("qa.taskDetail.flowNodes", { n: f.node_count, e: f.edge_count })}
                </span>
                <Button
                  size="sm"
                  variant="outline"
                  className="ml-auto rounded-lg"
                  disabled={applying === f.id}
                  onClick={() => apply(f.id)}
                >
                  {t("qa.taskDetail.applyFlow")}
                </Button>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card title={t("qa.taskDetail.depsTitle", { n: deps.data.dependencies.length })} bodyClassName="p-0">
        {deps.data.dependencies.length === 0 ? (
          <Empty>{t("qa.taskDetail.noDeps")}</Empty>
        ) : (
          <DataTable
            rowKey={(d) => `${d.case_id}-${d.depends_on_case_id}`}
            dataSource={deps.data.dependencies}
            columns={depCols}
            loading={deps.loading}
          />
        )}
      </Card>
    </div>
  );
}

/* ------------------------------------------------------------------ 标签 */

function TaskTagsTab({ task }: { task: QaTask }) {
  const { t } = useTranslation();
  const own = useQaData<Tag[]>(() => qa<Tag[]>(`/api/tasks/${task.id}/tags`), [task.id], {
    initial: [] as Tag[],
  });
  const all = useQaData<Tag[]>(() => qa<Tag[]>(`/api/systems/${task.system_id}/tags`), [task.system_id], {
    initial: [] as Tag[],
  });
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    setSelected(new Set(own.data.map((x) => x.id)));
  }, [own.data]);

  const toggle = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const save = async () => {
    setSaving(true);
    try {
      const r = await qa<Tag[]>(`/api/tasks/${task.id}/tags`, {
        method: "PUT",
        body: JSON.stringify({ tag_ids: Array.from(selected) }),
      });
      own.setData(r);
      toast.success(t("qa.common.saved"));
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card
      title={t("qa.taskDetail.tagsTitle")}
      extra={
        <Button size="sm" className="rounded-lg" disabled={saving} onClick={save}>
          {t("qa.common.save")}
        </Button>
      }
    >
      {own.error || all.error ? (
        <div className="mb-3">
          <ErrorHint
            error={own.error || all.error}
            errorStatus={own.error ? own.errorStatus : all.errorStatus}
            onRetry={() => {
              own.reload();
              all.reload();
            }}
          />
        </div>
      ) : null}
      {all.data.length === 0 ? (
        <Empty>{t("qa.taskDetail.noTags")}</Empty>
      ) : (
        <div className="flex flex-wrap gap-2">
          {all.data.map((tag) => {
            const on = selected.has(tag.id);
            return (
              <button
                key={tag.id}
                type="button"
                onClick={() => toggle(tag.id)}
                className={
                  "rounded-full border px-3 py-1 text-[0.75rem] transition-colors " +
                  (on
                    ? "border-primary bg-primary/10 text-primary"
                    : "border-border text-muted-foreground hover:border-(--color-border-strong) hover:text-foreground")
                }
              >
                {tag.name}
              </button>
            );
          })}
        </div>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ 定时 */

function TaskScheduleTab({ taskId }: { taskId: string }) {
  const { t } = useTranslation();
  const schedule = useQaData<Schedule | null>(
    () => qa<Schedule | null>(`/api/tasks/${taskId}/schedule`),
    [taskId],
    { initial: null },
  );
  const [cron, setCron] = useState("");
  const [timezone, setTimezone] = useState("Asia/Shanghai");
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    const s = schedule.data;
    if (s) {
      setCron(s.cron);
      setTimezone(s.timezone || "Asia/Shanghai");
      setEnabled(s.enabled);
    }
  }, [schedule.data]);

  const save = async () => {
    setSaveError(null);
    if (!cron.trim()) {
      toast.error(t("qa.taskDetail.cronRequired"));
      return;
    }
    setSaving(true);
    try {
      const r = await qa<Schedule>(`/api/tasks/${taskId}/schedule`, {
        method: "PUT",
        body: JSON.stringify({ cron: cron.trim(), timezone, enabled }),
      });
      schedule.setData(r);
      toast.success(t("qa.common.saved"));
    } catch (e: any) {
      setSaveError(e?.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  const clear = async () => {
    const ok = await confirm({ title: t("qa.taskDetail.scheduleDelete"), danger: true });
    if (!ok) return;
    try {
      await qa(`/api/tasks/${taskId}/schedule`, { method: "DELETE" });
      schedule.setData(null);
      setCron("");
      toast.success(t("qa.common.saved"));
    } catch (e: any) {
      setSaveError(e?.message || String(e));
    }
  };

  const s = schedule.data;
  return (
    <Card title={t("qa.taskDetail.scheduleTitle")}>
      <div className="grid max-w-xl gap-3">
        {schedule.error ? (
          <ErrorHint
            error={schedule.error}
            errorStatus={schedule.errorStatus}
            onRetry={() => schedule.reload()}
          />
        ) : null}
        {saveError ? <InlineError message={saveError} /> : null}
        <Input
          label={t("qa.taskDetail.cron")}
          value={cron}
          onChange={setCron}
          placeholder="0 9 * * 1-5"
          classNames={{ field: "rounded-lg" }}
        />
        <Input
          label={t("qa.taskDetail.timezone")}
          value={timezone}
          onChange={setTimezone}
          classNames={{ field: "rounded-lg" }}
        />
        <label className="flex items-center gap-2 text-[0.8125rem] text-foreground">
          <Switch checked={enabled} onCheckedChange={setEnabled} />
          {t("qa.taskDetail.scheduleEnabled")}
        </label>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" className="rounded-lg" disabled={saving} onClick={save}>
            {t("qa.common.save")}
          </Button>
          {s && (
            <Button variant="outline" size="sm" className="rounded-lg" onClick={clear}>
              {t("qa.common.delete")}
            </Button>
          )}
        </div>
        {s && (
          <div className="space-y-1 text-[0.75rem] text-muted-foreground">
            <div>
              {t("qa.taskDetail.nextRun")}：{fmtWhen(s.next_run_at)}
            </div>
            <div>
              {t("qa.taskDetail.lastRun")}：{fmtWhen(s.last_run_at)}
              {s.last_batch_id && (
                <>
                  {" · "}
                  <Link
                    to={`/qa/executions/${s.last_batch_id}`}
                    className="text-primary hover:underline"
                  >
                    {s.last_batch_id.slice(0, 8)}
                  </Link>
                </>
              )}
            </div>
            {s.last_error && <div className="text-danger">{s.last_error}</div>}
            {s.overlap_skipped && <div>{t("qa.taskDetail.skipped")}</div>}
          </div>
        )}
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------------ 签章 */

function TaskSignoffTab({ taskId }: { taskId: string }) {
  const { t } = useTranslation();
  const signoff = useQaData<Signoff>(
    () => qa<Signoff>(`/api/tasks/${taskId}/signoff`),
    [taskId],
    { initial: { signed: false, stale: false, current_case_count: 0, signoff: null } },
  );
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const sign = async () => {
    setBusy(true);
    setActionError(null);
    try {
      const r = await qa<Signoff>(`/api/tasks/${taskId}/signoff`, {
        method: "POST",
        body: JSON.stringify({ note: note.trim() || null }),
      });
      signoff.setData(r);
      setNote("");
      toast.success(t("qa.taskDetail.signed"));
    } catch (e: any) {
      setActionError(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  };

  const revoke = async () => {
    const ok = await confirm({ title: t("qa.taskDetail.revokeConfirm"), danger: true });
    if (!ok) return;
    setBusy(true);
    setActionError(null);
    try {
      const r = await qa<Signoff>(`/api/tasks/${taskId}/signoff/revoke`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      signoff.setData(r);
      toast.success(t("qa.taskDetail.revoked"));
    } catch (e: any) {
      setActionError(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  };

  const s = signoff.data;
  return (
    <Card title={t("qa.taskDetail.signoffTitle")}>
      <div className="max-w-xl space-y-3">
        {signoff.error ? (
          <ErrorHint
            error={signoff.error}
            errorStatus={signoff.errorStatus}
            onRetry={() => signoff.reload()}
          />
        ) : null}
        {actionError ? <InlineError message={actionError} /> : null}
        {s.signed && s.signoff ? (
          <div className="space-y-1 text-[0.8125rem]">
            <div className="flex items-center gap-2">
              <Badge tone={s.stale ? "warning" : "success"}>
                {s.stale ? t("qa.taskDetail.signedStale") : t("qa.taskDetail.signedOk")}
              </Badge>
              <span className="text-muted-foreground">
                {s.signoff.signed_by_name || "—"} · {fmtWhen(s.signoff.signed_at)}
              </span>
            </div>
            <div className="text-[0.75rem] text-muted-foreground">
              {t("qa.taskDetail.signedCases", { n: s.signoff.case_count })} ·{" "}
              <span className="font-mono">{s.signoff.case_hash.slice(0, 12)}</span>
            </div>
            {s.signoff.note && <div className="text-[0.75rem] text-foreground">{s.signoff.note}</div>}
            {s.stale && <Hint tone="warning">{t("qa.taskDetail.staleHint")}</Hint>}
          </div>
        ) : (
          <Hint>{t("qa.taskDetail.notSigned")}</Hint>
        )}
        <Textarea
          rows={2}
          value={note}
          onChange={setNote}
          placeholder={t("qa.taskDetail.signNote")}
        />
        <div className="flex items-center gap-2">
          <Button size="sm" className="rounded-lg" disabled={busy} onClick={sign}>
            {s.signed ? t("qa.taskDetail.resign") : t("qa.taskDetail.sign")}
          </Button>
          {s.signed && (
            <Button variant="outline" size="sm" className="rounded-lg" disabled={busy} onClick={revoke}>
              {t("qa.taskDetail.revoke")}
            </Button>
          )}
          <span className="text-[0.75rem] text-muted-foreground">
            {t("qa.taskDetail.caseCountNow", { n: s.current_case_count })}
          </span>
        </div>
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------------ 编辑 */

function EditTaskModal({
  open,
  onOpenChange,
  task,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  task: QaTask;
  onSaved: () => void;
}) {
  const { t } = useTranslation();
  const [form, setForm] = useState({
    name: "",
    description: "",
    environment_name: "",
    retry_count: "0",
    gate_enabled: false,
    gate_min_pass_rate: "",
    gate_fail_on_p0: false,
  });
  const [envNames, setEnvNames] = useState<string[]>([]);
  const [envsError, setEnvsError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setForm({
      name: task.name,
      description: task.description || "",
      environment_name: task.environment_name || "",
      retry_count: String(task.retry_count ?? 0),
      gate_enabled: !!task.gate_enabled,
      gate_min_pass_rate:
        task.gate_min_pass_rate != null ? String(task.gate_min_pass_rate) : "",
      gate_fail_on_p0: !!task.gate_fail_on_p0,
    });
    setEnvsError(null);
    setSaveError(null);
    setEnvNames([]);
    let alive = true;
    (async () => {
      try {
        const feats = await qa<{ id: string; system_id: number }[]>(
          `/api/tasks/${task.id}/features`,
        );
        const systemIds = [...new Set(feats.map((f) => f.system_id))];
        if (!systemIds.length) systemIds.push(task.system_id);
        const lists = await Promise.all(
          systemIds.map((sid) =>
            qa<{ name: string }[]>(`/api/systems/${sid}/environments`),
          ),
        );
        if (!alive) return;
        const names = intersectEnvNames(lists);
        setEnvNames(names);
        setForm((cur) =>
          cur.environment_name &&
          cur.environment_name !== QA_DEFAULT_ENV &&
          !names.includes(cur.environment_name)
            ? { ...cur, environment_name: "" }
            : cur,
        );
      } catch (e: any) {
        if (!alive) return;
        setEnvNames([]);
        setEnvsError(e?.message || t("common.loadFailed"));
      }
    })();
    return () => {
      alive = false;
    };
  }, [open, task, t]);

  const save = async () => {
    setSaveError(null);
    if (!form.name.trim()) {
      toast.error(t("qa.tasks.nameRequired"));
      return;
    }
    setSaving(true);
    try {
      await qa(`/api/tasks/${task.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: form.name.trim(),
          description: form.description.trim() || null,
          environment_name: form.environment_name || null,
          retry_count: Math.max(0, Math.min(5, Number(form.retry_count) || 0)),
          gate_enabled: form.gate_enabled,
          gate_min_pass_rate:
            form.gate_enabled && form.gate_min_pass_rate !== ""
              ? Number(form.gate_min_pass_rate)
              : null,
          gate_fail_on_p0: form.gate_fail_on_p0,
        }),
      });
      toast.success(t("qa.common.saved"));
      onSaved();
    } catch (e: any) {
      setSaveError(e?.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <CenterMorphModal open={open} onOpenChange={onOpenChange}>
      <CenterMorphModalContent ariaLabel={t("qa.tasks.editTitle")} className="max-w-[560px]">
        <form
          className="space-y-3 p-6"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <h2 className="m-0 text-lg font-semibold text-foreground">{t("qa.tasks.editTitle")}</h2>
          <Input
            label={t("qa.common.name")}
            value={form.name}
            onChange={(v) => setForm({ ...form, name: v })}
            autoFocus
            classNames={{ field: "rounded-lg" }}
          />
          <Textarea
            label={t("qa.common.description")}
            rows={2}
            value={form.description}
            onChange={(v) => setForm({ ...form, description: v })}
          />
          <div className="grid grid-cols-2 gap-3">
            <div>
              <Field label={t("qa.tasks.envLabel")}>
                <SearchSelect
                  value={form.environment_name || null}
                  onChange={(v) => setForm({ ...form, environment_name: v == null ? "" : String(v) })}
                  options={envNames.map((name) => ({ value: name, label: name }))}
                  placeholder={t("qa.env.default")}
                  clearable
                />
              </Field>
              {envsError ? (
                <InlineError className="mt-1" message={envsError} />
              ) : null}
            </div>
            <Input
              type="number"
              label={t("qa.taskDetail.retryCount")}
              value={form.retry_count}
              onChange={(v) => setForm({ ...form, retry_count: v })}
              classNames={{ field: "rounded-lg" }}
            />
          </div>
          <div className="space-y-2 rounded-lg border border-border p-3">
            <label className="flex items-center gap-2 text-[0.8125rem]">
              <Switch
                checked={form.gate_enabled}
                onCheckedChange={(v) => setForm({ ...form, gate_enabled: v })}
              />
              {t("qa.taskDetail.gateEnabled")}
            </label>
            {form.gate_enabled && (
              <div className="grid grid-cols-2 items-end gap-3">
                <Input
                  type="number"
                  step="0.01"
                  label={t("qa.taskDetail.gateMinPassRate")}
                  value={form.gate_min_pass_rate}
                  onChange={(v) => setForm({ ...form, gate_min_pass_rate: v })}
                  placeholder="0.9"
                  classNames={{ field: "rounded-lg" }}
                />
                <label className="flex h-9 items-center gap-2 text-[0.8125rem]">
                  <Switch
                    checked={form.gate_fail_on_p0}
                    onCheckedChange={(v) => setForm({ ...form, gate_fail_on_p0: v })}
                  />
                  {t("qa.taskDetail.gateFailOnP0")}
                </label>
              </div>
            )}
          </div>
          {saveError ? <InlineError message={saveError} /> : null}
          <div className="flex justify-end gap-2 pt-1">
            <Button type="button" variant="outline" size="sm" className="rounded-lg" onClick={() => onOpenChange(false)}>
              {t("qa.common.close")}
            </Button>
            <Button type="submit" size="sm" className="rounded-lg" disabled={saving}>
              {t("qa.common.save")}
            </Button>
          </div>
        </form>
      </CenterMorphModalContent>
    </CenterMorphModal>
  );
}
