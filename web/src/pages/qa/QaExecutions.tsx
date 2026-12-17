import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { FileBarChart, RotateCcw, Trash2 } from "lucide-react";
import Page from "../../ui/Page";
import DataTable, { type DataTableColumn } from "../../ui/DataTable";
import Badge, { type BadgeTone } from "../../ui/Badge";
import SearchSelect from "../../ui/SearchSelect";
import { Button } from "../../components/motion/button/index";
import { toast } from "../../ui/toast";
import { confirm } from "../../ui/confirm";
import { useGroup } from "../../group";
import { dur, qa, type QaBatch, type QaSystem } from "../../qa";
import {
  BatchStatus,
  Hint,
  Progress,
  QaNav,
  ErrorHint,
  RefreshButton,
  ReqLink,
  Toolbar,
  TriggerBadge,
  fmtWhen,
  useQaData,
} from "./kit";

type BatchList = { items: QaBatch[]; total: number };
const PAGE = 20;

const VERDICT: Record<string, [BadgeTone, string]> = {
  healthy: ["success", "qa.exec.vHealthy"],
  risky: ["warning", "qa.exec.vRisky"],
  needs_attention: ["danger", "qa.exec.vAttention"],
};

export default function QaExecutions() {
  const { t } = useTranslation();
  const nav = useNavigate();
  const { projectId, groupId } = useGroup();
  const [sp, setSp] = useSearchParams();
  const [page, setPage] = useState(1);
  const [systemId, setSystemId] = useState<number | null>(null);
  const [trigger, setTrigger] = useState<string | null>(null);
  const [nameInput, setNameInput] = useState("");
  const [name, setName] = useState("");
  const [aiFilter, setAiFilter] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const requirementId = sp.get("requirement_id");
  const taskId = sp.get("task_id");

  const systems = useQaData<QaSystem[]>(() => qa<QaSystem[]>("/api/systems"), [], {
    initial: [] as QaSystem[],
  });
  const batches = useQaData<BatchList>(
    () => {
      const p = new URLSearchParams({ limit: String(PAGE), offset: String((page - 1) * PAGE) });
      if (systemId) p.set("system_id", String(systemId));
      if (!systemId && projectId) p.set("project_id", String(projectId));
      if (!systemId && groupId) p.set("group_id", String(groupId));
      if (trigger) p.set("trigger", trigger);
      if (name.trim()) p.set("name", name.trim());
      if (taskId) p.set("task_id", taskId);
      if (requirementId) p.set("requirement_id", requirementId);
      return qa<BatchList>(`/api/batches?${p}`);
    },
    [page, systemId, trigger, name, taskId, requirementId, projectId, groupId, busy],
    { initial: { items: [], total: 0 } },
  );

  const sysName = useMemo(() => {
    const m = new Map<number, string>();
    for (const s of systems.data) m.set(s.id, s.name);
    return m;
  }, [systems.data]);

  const rows = useMemo(() => {
    if (!aiFilter) return batches.data.items;
    return batches.data.items.filter((b) => {
      if (aiFilter === "none") return !b.ai_verdict;
      return b.ai_verdict === aiFilter;
    });
  }, [batches.data.items, aiFilter]);

  const clearScope = () => {
    const next = new URLSearchParams(sp);
    next.delete("requirement_id");
    next.delete("task_id");
    setSp(next, { replace: true });
    setPage(1);
  };

  const rerun = async (b: QaBatch, ev: React.MouseEvent) => {
    ev.stopPropagation();
    try {
      const r = await qa<{ batch_id: string; case_count: number }>(
        `/api/batches/${b.id}/rerun-failed`,
        { method: "POST", body: JSON.stringify({}) },
      );
      toast.success(t("qa.exec.rerunStarted"));
      batches.reload();
      if (r?.batch_id) nav(`/qa/executions/${r.batch_id}`);
    } catch (e: any) {
      toast.error(e?.message || String(e));
    }
  };

  const remove = async (b: QaBatch, ev: React.MouseEvent) => {
    ev.stopPropagation();
    const ok = await confirm({
      title: t("qa.batch.deleteConfirm"),
      description: t("qa.batch.deleteDesc"),
      danger: true,
      confirmText: t("qa.common.delete"),
    });
    if (!ok) return;
    try {
      await qa(`/api/batches/${b.id}`, { method: "DELETE" });
      toast.success(t("qa.batch.deleted"));
      batches.reload();
    } catch (e: any) {
      toast.error(e?.message || String(e));
    }
  };

  const columns: DataTableColumn<QaBatch>[] = [
    {
      title: t("qa.batch.colName"),
      dataIndex: "name",
      width: 140,
      render: (_v, b) => (
        <div className="min-w-0">
          <Link
            to={`/qa/executions/${b.id}`}
            onClick={(e) => e.stopPropagation()}
            className="block truncate font-medium text-foreground hover:text-primary hover:underline"
          >
            {b.name || b.task_name || b.id.slice(0, 8)}
          </Link>
          <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
            <span className="font-mono">{b.id.slice(0, 8)}</span>
            {b.pinned && <Badge tone="info">{t("qa.tasks.pinnedTag")}</Badge>}
            <span>{fmtWhen(b.created_at)}</span>
          </div>
        </div>
      ),
    },
    {
      title: t("qa.batch.trigger"),
      width: 76,
      render: (_v, b) => <TriggerBadge trigger={b.trigger} />,
    },
    {
      title: t("qa.exec.colRequirement"),
      width: 88,
      render: (_v, b) => (
        <ReqLink id={b.requirement_id} code={b.requirement_code} title={b.requirement_title} />
      ),
    },
    {
      title: t("qa.batch.task"),
      width: 88,
      render: (_v, b) =>
        b.task_id ? (
          <Link
            to={`/qa/tasks/${b.task_id}`}
            onClick={(e) => e.stopPropagation()}
            className="block truncate text-primary hover:underline"
            title={b.task_name || ""}
          >
            {b.task_name || b.task_id.slice(0, 8)}
          </Link>
        ) : (
          <span className="text-muted-foreground">—</span>
        ),
    },
    {
      title: t("qa.batch.environment"),
      width: 72,
      render: (_v, b) => (
        <span className="text-[12px]">{b.environment_name || "—"}</span>
      ),
    },
    {
      title: t("qa.common.status"),
      width: 104,
      render: (_v, b) => <BatchStatus status={b.status} />,
    },
    {
      title: t("qa.exec.colResult"),
      width: 140,
      render: (_v, b) => <Progress passed={b.passed} failed={b.failed} total={b.total} />,
    },
    {
      title: t("qa.exec.colAi"),
      width: 100,
      render: (_v, b) => {
        const v = b.ai_verdict ? VERDICT[b.ai_verdict] : null;
        if (v) return <Badge tone={v[0]}>{t(v[1] as any)}</Badge>;
        if (b.status === "completed" && b.failed === 0)
          return <span className="text-[12px] text-muted-foreground">{t("qa.exec.aiNotNeeded")}</span>;
        if (b.ai_status === "pending" || b.ai_status === "running")
          return <Badge tone="info">{t("qa.exec.aiRunning")}</Badge>;
        return <span className="text-[12px] text-muted-foreground">{t("qa.exec.aiUndecided")}</span>;
      },
    },
    {
      title: t("qa.exec.colFeatures"),
      width: 96,
      render: (_v, b) =>
        b.features?.length ? (
          <div className="flex flex-wrap gap-1">
            {b.features.slice(0, 3).map((f) => (
              <span
                key={f.feature_id}
                title={`${f.name}: ${f.passed}/${f.total}`}
                className={
                  "rounded px-1.5 py-0.5 text-[11px] " +
                  (f.failed > 0
                    ? "bg-danger/10 text-danger"
                    : "bg-success/10 text-success")
                }
              >
                {f.name} {f.passed}/{f.total}
              </span>
            ))}
            {b.features.length > 3 && (
              <span className="text-[11px] text-muted-foreground">+{b.features.length - 3}</span>
            )}
          </div>
        ) : (
          <span className="text-muted-foreground">—</span>
        ),
    },
    {
      title: t("qa.tasks.colSystem"),
      width: 76,
      render: (_v, b) => (
        <Link
          to={`/systems/${b.system_id}/qa`}
          onClick={(e) => e.stopPropagation()}
          className="text-[12px] text-primary hover:underline"
        >
          {sysName.get(b.system_id) || `#${b.system_id}`}
        </Link>
      ),
    },
    {
      title: t("qa.batch.duration"),
      width: 62,
      render: (_v, b) => <span className="tabular-nums text-[12px]">{dur(b.duration_ms)}</span>,
    },
    {
      title: t("qa.common.actions"),
      width: 112,
      render: (_v, b) => (
        <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          {b.failed > 0 && (
            <Button
              size="sm"
              variant="ghost"
              className="rounded-lg px-1.5"
              title={t("qa.exec.rerunFailed")}
              onClick={(e) => rerun(b, e)}
            >
              <RotateCcw className="size-3.5" />
            </Button>
          )}
          <Link to={`/qa/executions/${b.id}/report`} onClick={(e) => e.stopPropagation()}>
            <Button
              size="sm"
              variant="ghost"
              className="rounded-lg px-1.5"
              title={t("qa.exec.report")}
            >
              <FileBarChart className="size-3.5" />
            </Button>
          </Link>
          <Button
            size="sm"
            variant="ghost"
            className="rounded-lg px-1.5"
            title={t("qa.common.delete")}
            onClick={(e) => remove(b, e)}
          >
            <Trash2 className="size-3.5" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <Page
      title={t("qa.exec.listTitle")}
      desc={t("qa.exec.listDesc")}
      actions={
        <RefreshButton
          loading={batches.loading || batches.refreshing}
          onClick={() => {
            batches.reload();
            systems.reload();
          }}
        />
      }
    >
      <QaNav />
      <Toolbar>
        <SearchSelect
          value={systemId}
          onChange={(v) => {
            setSystemId(v == null ? null : Number(v));
            setPage(1);
          }}
          options={systems.data.map((s) => ({ value: s.id, label: s.name }))}
          placeholder={t("qa.tasks.colSystem")}
          clearable
          className="w-[190px]"
        />
        <SearchSelect
          value={trigger}
          onChange={(v) => {
            setTrigger(v == null ? null : String(v));
            setPage(1);
          }}
          options={[
            { value: "manual", label: t("qa.trigger.manual") },
            { value: "regression", label: t("qa.trigger.regression") },
            { value: "rerun", label: t("qa.trigger.rerun") },
            { value: "requirement", label: t("qa.trigger.requirement") },
            { value: "deployment", label: t("qa.trigger.deployment") },
          ]}
          placeholder={t("qa.batch.trigger")}
          clearable
          className="w-[140px]"
        />
        <SearchSelect
          value={aiFilter}
          onChange={(v) => setAiFilter(v == null ? null : String(v))}
          options={[
            { value: "risky", label: t("qa.exec.vRisky") },
            { value: "healthy", label: t("qa.exec.vHealthy") },
            { value: "none", label: t("qa.exec.aiUndecided") },
          ]}
          placeholder={t("qa.exec.colAi")}
          clearable
          className="w-[140px]"
        />
        <form
          className="flex items-center gap-1"
          onSubmit={(e) => {
            e.preventDefault();
            setName(nameInput);
            setPage(1);
          }}
        >
          <input
            value={nameInput}
            onChange={(e) => setNameInput(e.target.value)}
            placeholder={t("qa.exec.searchTask")}
            className="h-9 w-[200px] rounded-lg border border-border bg-card px-3 text-[13px] text-foreground outline-none placeholder:text-muted-foreground focus:border-(--color-border-strong)"
          />
          <Button size="sm" variant="outline" className="rounded-lg" type="submit">
            {t("qa.exec.search")}
          </Button>
        </form>
        {(requirementId || taskId) && (
          <span className="inline-flex items-center gap-1.5 rounded-full border border-primary/30 bg-primary/10 px-2.5 py-1 text-[12px] text-primary">
            {requirementId ? t("qa.exec.filterReq", { id: requirementId }) : t("qa.exec.filterTask")}
            <button type="button" onClick={clearScope} className="underline">
              {t("qa.exec.clearFilter")}
            </button>
          </span>
        )}
      </Toolbar>
      {batches.error && (
        <div className="mb-3">
          <ErrorHint error={batches.error} onRetry={() => batches.reload()} />
        </div>
      )}
      <DataTable
        rowKey="id"
        dataSource={rows}
        columns={columns}
        loading={batches.loading}
        emptyText={t("qa.exec.listEmpty")}
        onRowClick={(b) => nav(`/qa/executions/${b.id}`)}
        serverPagination={{
          page,
          total: batches.data.total,
          pageSize: PAGE,
          onPageChange: setPage,
        }}
      />
    </Page>
  );
}
