import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Plus } from "lucide-react";
import Page from "../../ui/Page";
import DataTable, { type DataTableColumn } from "../../ui/DataTable";
import SearchSelect from "../../ui/SearchSelect";
import { Field } from "../../ui/form";
import { Button } from "../../components/motion/button/index";
import { Input } from "../../components/motion/input";
import Textarea from "../../ui/Textarea";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../../components/motion/center-morph-modal";
import { toast } from "../../ui/toast";
import InlineError from "../../ui/InlineError";
import EmptyState from "../../ui/EmptyState";
import { qa, type QaFeature, type QaSystem } from "../../qa";
import {
  QueryState,
  QaNav,
  RefreshButton,
  ReqLink,
  StageBadge,
  Toolbar,
  useQaData,
} from "./kit";

type FeatureRow = QaFeature & {
  system_name?: string | null;
  can_manage?: boolean;
  requirement_ids?: number[] | null;
};

export default function QaFeatures() {
  const { t } = useTranslation();
  const [systemId, setSystemId] = useState<number | null>(null);
  const [stage, setStage] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [counts, setCounts] = useState<Record<string, number> | null>(null);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ system_id: null as number | null, name: "", description: "" });
  const [saving, setSaving] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  const systems = useQaData<QaSystem[]>(() => qa<QaSystem[]>("/api/systems"), [], {
    initial: [] as QaSystem[],
  });
  const features = useQaData<FeatureRow[]>(
    () => {
      const p = new URLSearchParams();
      if (systemId) p.set("system_id", String(systemId));
      return qa<FeatureRow[]>(`/api/features?${p}`);
    },
    [systemId],
    { initial: [] as FeatureRow[] },
  );

  // 全量用例计数一次批量取回；端点不可用时计数显示 —，不阻塞列表
  useEffect(() => {
    let alive = true;
    qa<Record<string, number>>("/api/features/case-counts")
      .then((m) => alive && setCounts(m || {}))
      .catch(() => alive && setCounts(null));
    return () => {
      alive = false;
    };
  }, [features.data]);

  const sysName = useMemo(() => {
    const m = new Map<number, string>();
    for (const s of systems.data) m.set(s.id, s.name);
    return m;
  }, [systems.data]);

  const filtered = !!(systemId || stage || q.trim());
  const emptyState = (
    <EmptyState
      title={t(filtered ? "common.noResults" : "qa.features.empty")}
      action={
        !filtered ? (
          <Button size="sm" className="rounded-lg" onClick={() => openCreate()}>
            <Plus className="size-3.5" />
            {t("qa.feature.new")}
          </Button>
        ) : undefined
      }
    />
  );

  const rows = useMemo(() => {
    const kw = q.trim().toLowerCase();
    return features.data.filter((f) => {
      if (stage && f.stage !== stage) return false;
      if (kw) {
        const hay = `${f.name} ${f.description || ""} ${f.system_name || ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [features.data, stage, q]);

  const openCreate = () => {
    setForm({ system_id: systemId ?? systems.data[0]?.id ?? null, name: "", description: "" });
    setCreateError(null);
    setCreating(true);
  };

  const submitCreate = async () => {
    if (!form.system_id) {
      toast.error(t("qa.features.pickSystem"));
      return;
    }
    if (!form.name.trim()) {
      toast.error(t("qa.tasks.nameRequired"));
      return;
    }
    setSaving(true);
    try {
      await qa(`/api/systems/${form.system_id}/features`, {
        method: "POST",
        body: JSON.stringify({ name: form.name.trim(), description: form.description.trim() || null }),
      });
      toast.success(t("qa.common.saved"));
      setCreating(false);
      features.reload();
    } catch (e: any) {
      setCreateError(e?.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  const columns: DataTableColumn<FeatureRow>[] = [
    {
      title: t("qa.stats.feature"),
      dataIndex: "name",
      sortable: true,
      render: (_v, r) => (
        <div className="min-w-0">
          <Link
            to={`/qa/features/${r.id}`}
            className="font-medium text-foreground hover:text-primary hover:underline"
          >
            {r.name}
          </Link>
          {r.description && (
            <div className="max-w-[420px] truncate text-[0.75rem] text-muted-foreground">
              {r.description}
            </div>
          )}
        </div>
      ),
    },
    {
      title: t("qa.projects.colSystem"),
      width: 180,
      render: (_v, r) => (
        <Link
          to={`/systems/${r.system_id}/qa`}
          className="text-primary hover:underline"
        >
          {r.system_name || sysName.get(r.system_id) || `#${r.system_id}`}
        </Link>
      ),
    },
    {
      title: t("qa.features.colStage"),
      width: 100,
      sortable: true,
      sortValue: (r) => r.stage,
      render: (_v, r) => <StageBadge stage={r.stage} />,
    },
    {
      title: t("qa.feature.requirement"),
      width: 200,
      render: (_v, r) =>
        r.requirement_id ? (
          <ReqLink id={r.requirement_id} />
        ) : (
          <span className="text-muted-foreground">{t("qa.feature.reqNone")}</span>
        ),
    },
    {
      title: t("qa.features.colCases"),
      width: 90,
      align: "right",
      render: (_v, r) => <span className="tabular-nums">{counts ? (counts[r.id] ?? 0) : "—"}</span>,
    },
    {
      title: t("qa.common.actions"),
      width: 140,
      render: (_v, r) => (
        <Link to={`/qa/features/${r.id}`}>
          <Button size="sm" variant="outline" className="rounded-lg">
            {t("qa.features.open")}
          </Button>
        </Link>
      ),
    },
  ];

  return (
    <Page
      title={t("qa.features.title")}
      desc={t("qa.features.desc")}
      actions={
        <div className="flex items-center gap-2">
          <Button size="sm" className="rounded-lg" onClick={() => openCreate()}>
            <Plus className="size-3.5" />
            {t("qa.feature.new")}
          </Button>
          <RefreshButton
            loading={features.loading}
            onClick={() => {
              systems.reload();
              features.reload();
            }}
          />
        </div>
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
          onChange={(v) => setSystemId(v == null ? null : Number(v))}
          options={systems.data.map((s) => ({ value: s.id, label: s.name }))}
          placeholder={t("qa.projects.colSystem")}
          clearable
          className="w-[200px]"
        />
        <SearchSelect
          value={stage}
          onChange={(v) => setStage(v == null ? null : String(v))}
          options={[
            { value: "in_iteration", label: t("qa.features.stageIteration") },
            { value: "released", label: t("qa.features.stageReleased") },
          ]}
          placeholder={t("qa.features.colStage")}
          clearable
          className="w-[150px]"
        />
        <Input
          value={q}
          onChange={setQ}
          compact
          placeholder={t("qa.features.search")}
          className="w-[220px]"
        />
        <span className="ml-auto text-[0.75rem] text-muted-foreground">
          {t("qa.projects.count", { n: rows.length })}
        </span>
      </Toolbar>
      <QueryState
        error={features.error}
        errorStatus={features.errorStatus}
        loading={features.loading}
        empty={features.data.length === 0}
        emptyText={emptyState}
        onRetry={() => features.reload()}
        keepDataOnError
      >
        <DataTable
          rowKey="id"
          dataSource={rows}
          columns={columns}
          loading={features.loading}
          resetPageKey={`${systemId ?? ""}|${stage ?? ""}|${q}`}
          emptyText={emptyState}
        />
      </QueryState>

      <CenterMorphModal open={creating} onOpenChange={setCreating}>
        <CenterMorphModalContent ariaLabel={t("qa.feature.new")} className="max-w-[520px]">
          <form
            className="space-y-4 p-6"
            onSubmit={(e) => {
              e.preventDefault();
              void submitCreate();
            }}
          >
            <h2 className="m-0 text-lg font-semibold text-foreground">{t("qa.feature.new")}</h2>
            <Field label={t("qa.projects.colSystem")}>
              <SearchSelect
                value={form.system_id}
                onChange={(v) => setForm({ ...form, system_id: v == null ? null : Number(v) })}
                options={systems.data.map((s) => ({ value: s.id, label: s.name }))}
                placeholder={t("qa.projects.colSystem")}
              />
            </Field>
            <Input
              label={t("qa.common.name")}
              value={form.name}
              onChange={(v) => setForm({ ...form, name: v })}
              autoFocus
            />
            <Textarea
              label={t("qa.common.description")}
              rows={3}
              value={form.description}
              onChange={(v) => setForm({ ...form, description: v })}
            />
            {createError ? <InlineError message={createError} /> : null}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" size="sm" className="rounded-lg" onClick={() => setCreating(false)}>
                {t("qa.common.close")}
              </Button>
              <Button type="submit" size="sm" className="rounded-lg" disabled={saving}>
                {t("qa.common.save")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>
    </Page>
  );
}
