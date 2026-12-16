import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  ChevronRight,
  History,
  Pencil,
  Plus,
  RefreshCw,
  Sparkles,
  Trash2,
  Zap,
} from "lucide-react";
import Page from "../ui/Page";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge from "../ui/Badge";
import { Switch } from "../components/motion/switch";
import { Button } from "../components/motion/button/index";
import { confirm } from "../ui/confirm";
import { toast } from "../ui/toast";
import { qa, type QaCase, type QaFeature, type QaSystem } from "../qa";
import { Hint, QaNav, ReqLink } from "./qa/kit";

/**
 * 功能详情页：对齐 aster-qa 的功能详情信息架构。
 * 面包屑 + 功能信息卡 + 子功能 + 测试用例列表；用例的新建/编辑都走独立页面。
 */
export default function QaFeaturePage() {
  const { t } = useTranslation();
  const nav = useNavigate();
  const { fid } = useParams();
  const [feature, setFeature] = useState<QaFeature | null>(null);
  const [cases, setCases] = useState<QaCase[]>([]);
  const [system, setSystem] = useState<QaSystem | null>(null);
  const [siblings, setSiblings] = useState<QaFeature[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);

  const load = () => {
    if (!fid) return;
    setLoading(true);
    setError("");
    Promise.all([
      qa<QaFeature>(`/api/features/${fid}`),
      qa<QaCase[]>(`/api/features/${fid}/cases`),
    ])
      .then(async ([f, cs]) => {
        setFeature(f);
        setCases(cs);
        try {
          const [s, all] = await Promise.all([
            qa<QaSystem>(`/api/systems/${f.system_id}`),
            qa<QaFeature[]>(`/api/systems/${f.system_id}/features`),
          ]);
          setSystem(s);
          setSiblings(all);
        } catch {
          // 系统信息只是面包屑展示，拉不到不影响详情
        }
      })
      .catch((e: any) => setError(e?.message || String(e)))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fid]);

  const childFeatures = useMemo(
    () => (feature ? siblings.filter((f) => f.parent_id === feature.id) : []),
    [siblings, feature],
  );

  /** 面包屑路径：根功能 → 当前功能 */
  const trail = useMemo(() => {
    if (!feature) return [];
    const byId = new Map(siblings.map((f) => [f.id, f]));
    const path: QaFeature[] = [];
    let cur: QaFeature | undefined = feature;
    const seen = new Set<string>();
    while (cur && !seen.has(cur.id)) {
      seen.add(cur.id);
      path.unshift(cur);
      cur = cur.parent_id ? byId.get(cur.parent_id) : undefined;
    }
    return path;
  }, [feature, siblings]);

  const toggleActive = async (c: QaCase, active: boolean) => {
    setCases((prev) => prev.map((x) => (x.id === c.id ? { ...x, is_active: active } : x)));
    try {
      await qa(`/api/cases/${c.id}`, {
        method: "PATCH",
        body: JSON.stringify({ is_active: active }),
      });
    } catch (e: any) {
      toast.error(e?.message || String(e));
      setCases((prev) => prev.map((x) => (x.id === c.id ? { ...x, is_active: !active } : x)));
    }
  };

  const remove = async (c: QaCase) => {
    const ok = await confirm({
      title: t("qa.case.deleteConfirm"),
      confirmText: t("qa.common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await qa(`/api/cases/${c.id}`, { method: "DELETE" });
      toast.success(t("qa.common.deleted"));
      setCases((prev) => prev.filter((x) => x.id !== c.id));
    } catch (e: any) {
      toast.error(e?.message || String(e));
    }
  };

  const runFeature = async () => {
    if (!feature) return;
    const ok = await confirm({
      title: t("qa.feature.runConfirm"),
      confirmText: t("qa.feature.run"),
    });
    if (!ok) return;
    setRunning(true);
    try {
      await qa(`/api/systems/${feature.system_id}/tasks`, {
        method: "POST",
        body: JSON.stringify({
          name: feature.name,
          type: "feature_regression",
          feature_ids: [feature.id],
          run_now: true,
        }),
      });
      toast.success(t("qa.feature.started"));
      nav("/qa/executions");
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setRunning(false);
    }
  };

  const stageLabel = (stage: string) =>
    stage === "released" ? t("qa.feature.stageReleased") : t("qa.feature.stageIteration");

  const columns: DataTableColumn<QaCase>[] = [
    {
      title: t("qa.common.name"),
      dataIndex: "name",
      render: (_v, r) => (
        <Link
          to={`/qa/cases/${r.id}/edit`}
          className="block truncate font-medium text-foreground hover:text-primary hover:underline"
        >
          {r.name}
        </Link>
      ),
    },
    {
      title: t("qa.case.priority"),
      dataIndex: "priority",
      width: 82,
      render: (v) => (v ? <Badge tone={v === "P0" ? "danger" : "info"}>{v}</Badge> : "—"),
    },
    {
      title: t("qa.feature.defectIds"),
      dataIndex: "defect_ids",
      width: 130,
      render: (v) =>
        v ? <span className="block truncate font-mono text-[12px]">{v}</span> : "—",
    },
    {
      title: t("qa.feature.stage"),
      width: 100,
      render: (_v, r) => (
        <Badge tone={r.effective_stage === "released" ? "success" : "info"}>
          {stageLabel(r.effective_stage)}
        </Badge>
      ),
    },
    {
      title: t("qa.common.description"),
      dataIndex: "description",
      render: (v) => (
        <span className="block max-w-[260px] truncate text-[12px] text-muted-foreground">
          {v || "—"}
        </span>
      ),
    },
    {
      title: t("qa.case.version"),
      dataIndex: "version_no",
      width: 64,
      render: (v) => (v ? `v${v}` : "—"),
    },
    {
      title: t("qa.case.active"),
      dataIndex: "is_active",
      width: 72,
      render: (_v, r) => (
        <Switch
          checked={r.is_active}
          ariaLabel={t("qa.case.active")}
          onCheckedChange={(v) => toggleActive(r, v)}
        />
      ),
    },
    {
      title: t("qa.common.actions"),
      width: 260,
      render: (_v, r) => (
        <div className="flex items-center gap-3 text-[12px]">
          <Link
            to={`/qa/cases/${r.id}/ai`}
            className="inline-flex items-center gap-1 text-primary hover:underline"
          >
            <Sparkles className="size-3" />
            {t("qa.case.aiModify")}
          </Link>
          <Link
            to={`/qa/cases/${r.id}/edit`}
            className="inline-flex items-center gap-1 text-primary hover:underline"
          >
            <Pencil className="size-3" />
            {t("qa.common.edit")}
          </Link>
          <Link
            to={`/qa/cases/${r.id}/edit?tab=versions`}
            className="inline-flex items-center gap-1 text-primary hover:underline"
          >
            <History className="size-3" />
            {t("qa.case.versions")}
          </Link>
          <button
            type="button"
            onClick={() => remove(r)}
            className="inline-flex items-center gap-1 text-destructive hover:underline"
          >
            <Trash2 className="size-3" />
            {t("qa.common.delete")}
          </button>
        </div>
      ),
    },
  ];

  if (!feature && loading) {
    return (
      <Page title={t("qa.common.loading")}>
        <Hint>{t("qa.common.loading")}</Hint>
      </Page>
    );
  }

  if (error && !feature) {
    return (
      <Page title={t("qa.nav.features")}>
        <Hint tone="danger">{error}</Hint>
      </Page>
    );
  }

  if (!feature) return null;

  return (
    <Page
      title={
        <span className="flex flex-wrap items-center gap-1.5 text-[15px] font-medium text-muted-foreground">
          <Link to="/qa/projects" className="hover:text-primary hover:underline">
            {t("qa.nav.projects")}
          </Link>
          <ChevronRight className="size-3.5" />
          <Link
            to={`/qa/projects/${feature.system_id}`}
            className="hover:text-primary hover:underline"
          >
            {system?.name || `#${feature.system_id}`}
          </Link>
          {trail.map((node) => (
            <span key={node.id} className="inline-flex items-center gap-1.5">
              <ChevronRight className="size-3.5" />
              {node.id === feature.id ? (
                <span className="max-w-[280px] truncate text-foreground">{node.name}</span>
              ) : (
                <Link
                  to={`/qa/features/${node.id}`}
                  className="max-w-[200px] truncate hover:text-primary hover:underline"
                >
                  {node.name}
                </Link>
              )}
            </span>
          ))}
        </span>
      }
      actions={
        <div className="flex items-center gap-2">
          <Link
            to={`/qa/projects/${feature.system_id}`}
            className="text-[13px] text-primary hover:underline"
          >
            {t("qa.feature.backToSystem")}
          </Link>
          <Button
            variant="outline"
            size="sm"
            className="rounded-lg"
            onClick={load}
          >
            <RefreshCw className="size-3.5" />
            {t("qa.common.refresh")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="rounded-lg"
            onClick={runFeature}
            disabled={running}
          >
            <Zap className="size-3.5" />
            {t("qa.feature.run")}
          </Button>
        </div>
      }
    >
      <QaNav />

      {/* 功能信息卡 */}
      <div className="mb-4 rounded-xl border border-border bg-card p-5 shadow-sm">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="m-0 text-[20px] font-semibold leading-tight tracking-[-0.02em] text-foreground">
                {feature.name}
              </h2>
              <Badge tone={feature.stage === "released" ? "success" : "info"}>
                {stageLabel(feature.stage)}
              </Badge>
            </div>
            <p className="mt-2 max-w-[820px] whitespace-pre-wrap text-[13px] leading-relaxed text-muted-foreground">
              {feature.description || t("qa.common.noData")}
            </p>
            {feature.requirement_id ? (
              <div className="mt-2 text-[12px] text-muted-foreground">
                {t("qa.feature.requirement")}：<ReqLink id={feature.requirement_id} />
              </div>
            ) : null}
          </div>
          <Link
            to={`/qa/projects/${feature.system_id}`}
            className="shrink-0 rounded-lg border border-border px-3 py-1.5 text-[12px] text-muted-foreground transition-colors hover:border-(--color-border-strong) hover:text-foreground"
          >
            {t("qa.feature.backToSystem")}
          </Link>
        </div>
      </div>

      {/* 子功能 */}
      <div className="mb-4 rounded-xl border border-border bg-card p-5 shadow-sm">
        <div className="mb-3 flex items-center gap-2">
          <h3 className="m-0 text-[15px] font-semibold text-foreground">
            {t("qa.feature.childFeatures")}
          </h3>
          <span className="text-[12px] text-muted-foreground">{childFeatures.length}</span>
        </div>
        {childFeatures.length ? (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {childFeatures.map((child) => (
              <Link
                key={child.id}
                to={`/qa/features/${child.id}`}
                className="group rounded-xl border border-border bg-background/60 p-4 transition-colors hover:border-primary/40 hover:bg-primary/[0.03]"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-[14px] font-medium text-foreground group-hover:text-primary">
                    {child.name}
                  </span>
                  <Badge tone={child.stage === "released" ? "success" : "info"}>
                    {stageLabel(child.stage)}
                  </Badge>
                </div>
                {child.description ? (
                  <p className="mt-1.5 line-clamp-2 text-[12px] leading-relaxed text-muted-foreground">
                    {child.description}
                  </p>
                ) : null}
              </Link>
            ))}
          </div>
        ) : (
          <p className="m-0 text-[13px] text-muted-foreground">{t("qa.feature.noChildFeatures")}</p>
        )}
      </div>

      {/* 测试用例 */}
      <div className="rounded-xl border border-border bg-card p-5 shadow-sm">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h3 className="m-0 text-[15px] font-semibold text-foreground">
              {t("qa.feature.casesTitle")}
            </h3>
            <span className="rounded-md bg-muted px-1.5 py-0.5 text-[11px] tabular-nums text-muted-foreground">
              {cases.length}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <Link to={`/qa/cases/new/${feature.id}`}>
              <Button variant="outline" size="sm" className="rounded-lg">
                <Sparkles className="size-3.5" />
                {t("qa.case.aiGen")}
              </Button>
            </Link>
            <Link to={`/qa/features/${feature.id}/cases/new`}>
              <Button size="sm" className="rounded-lg">
                <Plus className="size-3.5" />
                {t("qa.case.new")}
              </Button>
            </Link>
          </div>
        </div>
        {error ? <Hint tone="danger">{error}</Hint> : null}
        <DataTable<QaCase>
          rowKey="id"
          dataSource={cases}
          columns={columns}
          loading={loading}
          emptyText={t("qa.feature.noCases")}
        />
      </div>
    </Page>
  );
}
