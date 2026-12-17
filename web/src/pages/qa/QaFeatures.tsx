import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Plus } from "lucide-react";
import Page from "../../ui/Page";
import DataTable, { type DataTableColumn } from "../../ui/DataTable";
import Badge from "../../ui/Badge";
import SearchSelect from "../../ui/SearchSelect";
import { Button } from "../../components/motion/button/index";
import { Input } from "../../components/motion/input";
import Textarea from "../../ui/Textarea";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../../components/motion/center-morph-modal";
import { toast } from "../../ui/toast";
import { qa, type QaFeature, type QaSystem } from "../../qa";
import {
  ErrorHint,
  Hint,
  QaNav,
  RefreshButton,
  ReqLink,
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
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ system_id: null as number | null, name: "", description: "" });
  const [saving, setSaving] = useState(false);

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

  useEffect(() => {
    const sid = systemId ?? null;
    const ids = sid ? [sid] : systems.data.map((s) => s.id);
    if (!ids.length) return;
    let alive = true;
    Promise.all(
      ids.map((id) =>
        qa<Record<string, number>>(`/api/systems/${id}/features/case-counts`).catch(
          () => ({}) as Record<string, number>,
        ),
      ),
    ).then((maps) => {
      if (!alive) return;
      setCounts(Object.assign({}, ...maps));
    });
    return () => {
      alive = false;
    };
  }, [systems.data, systemId, features.data]);

  const sysName = useMemo(() => {
    const m = new Map<number, string>();
    for (const s of systems.data) m.set(s.id, s.name);
    return m;
  }, [systems.data]);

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
      toast.error(e?.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  const columns: DataTableColumn<FeatureRow>[] = [
    {
      title: t("qa.stats.feature"),
      dataIndex: "name",
      render: (_v, r) => (
        <div className="min-w-0">
          <Link
            to={`/qa/features/${r.id}`}
            className="font-medium text-foreground hover:text-primary hover:underline"
          >
            {r.name}
          </Link>
          {r.description && (
            <div className="max-w-[420px] truncate text-[12px] text-muted-foreground">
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
      render: (_v, r) => (
        <Badge tone={r.stage === "released" ? "success" : "info"}>
          {r.stage === "released" ? t("qa.features.stageReleased") : t("qa.features.stageIteration")}
        </Badge>
      ),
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
      render: (_v, r) => <span className="tabular-nums">{counts[r.id] ?? 0}</span>,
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
          <Button size="sm" className="rounded-lg" onClick={openCreate}>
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
          placeholder={t("qa.features.search")}
          className="w-[220px]"
        />
        <span className="ml-auto text-[12px] text-muted-foreground">
          {t("qa.projects.count", { n: rows.length })}
        </span>
      </Toolbar>
      {features.error && <ErrorHint error={features.error} onRetry={() => features.reload()} />}
      <DataTable
        rowKey="id"
        dataSource={rows}
        columns={columns}
        loading={features.loading}
        emptyText={t("qa.features.empty")}
      />

      <CenterMorphModal open={creating} onOpenChange={setCreating}>
        <CenterMorphModalContent ariaLabel={t("qa.feature.new")} className="max-w-[520px]">
          <div className="space-y-4 p-6">
            <h2 className="m-0 text-lg font-semibold text-foreground">{t("qa.feature.new")}</h2>
            <div>
              <div className="mb-1 text-[12px] text-muted-foreground">
                {t("qa.projects.colSystem")}
              </div>
              <SearchSelect
                value={form.system_id}
                onChange={(v) => setForm({ ...form, system_id: v == null ? null : Number(v) })}
                options={systems.data.map((s) => ({ value: s.id, label: s.name }))}
                placeholder={t("qa.projects.colSystem")}
              />
            </div>
            <Input
              label={t("qa.common.name")}
              value={form.name}
              onChange={(v) => setForm({ ...form, name: v })}
            />
            <div>
              <div className="mb-1 text-[12px] text-muted-foreground">
                {t("qa.common.description")}
              </div>
              <Textarea
                rows={3}
                value={form.description}
                onChange={(v) => setForm({ ...form, description: v })}
              />
            </div>
            <div className="flex justify-end gap-2">
              <Button variant="outline" size="sm" className="rounded-lg" onClick={() => setCreating(false)}>
                {t("qa.common.close")}
              </Button>
              <Button size="sm" className="rounded-lg" disabled={saving} onClick={submitCreate}>
                {t("qa.common.save")}
              </Button>
            </div>
          </div>
        </CenterMorphModalContent>
      </CenterMorphModal>
    </Page>
  );
}
