import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  ArrowLeft,
  CheckCircle2,
  ChevronLeft,
  Clock,
  History,
  RotateCcw,
  Save,
  Sparkles,
  XCircle,
} from "lucide-react";
import Page from "../../ui/Page";
import DataTable, { type DataTableColumn } from "../../ui/DataTable";
import Badge from "../../ui/Badge";
import SearchSelect from "../../ui/SearchSelect";
import { Button } from "../../components/motion/button/index";
import { confirm } from "../../ui/confirm";
import { toast } from "../../ui/toast";
import { qa, type QaCase, type QaCaseVersion } from "../../qa";
import { ChangeSourceBadge, Hint, QaNav, ReportStatusBadge, fmtDur, fmtWhen } from "./kit";
import { yamlErrorLine } from "./stepYaml";
import { isDeepEqual } from "../../lib/dirty";
import { useUnsavedGuard } from "../../hooks/useUnsavedGuard";
import { mergeSearchParams } from "../../lib/searchParams";

type TabKey = "edit" | "history" | "versions";

interface HistoryRow {
  run_id: string;
  batch_id: string | null;
  batch_name: string | null;
  system_name: string | null;
  status: string;
  attempt_count: number;
  passed_after_retry: boolean;
  run_status: string;
  failure_kind: string | null;
  model_name: string | null;
  duration_ms: number | null;
  report_available: boolean;
  started_at: string | null;
}

interface ValidateResult {
  ok: boolean;
  errors: string[];
  case_count: number;
}

const PRIORITIES = ["P0", "P1", "P2", "P3"];

const fieldCls =
  "w-full rounded-lg border border-border-strong bg-background px-3 py-2 text-[0.8125rem] text-foreground outline-none transition-colors placeholder:text-muted-foreground/70 focus:border-primary focus:ring-2 focus:ring-primary focus:ring-inset";

const labelCls = "mb-1.5 block text-[0.75rem] font-medium text-muted-foreground";

/**
 * 用例编辑页：独立路由（不再是功能详情里的抽屉/弹窗）。
 * 编辑 / 历史执行结果 / 版本历史三个标签，对齐 aster-qa 的 CaseEditor 信息架构。
 */
export default function QaCaseEditor() {
  const { t } = useTranslation();
  const nav = useNavigate();
  const { fid, cid } = useParams();
  const [search, setSearch] = useSearchParams();
  const isNew = !cid;
  const tabParam = search.get("tab");
  const tab: TabKey = tabParam === "versions" || tabParam === "history" ? tabParam : "edit";
  const setTab = useCallback(
    (next: TabKey) => {
      setSearch((prev) => mergeSearchParams(prev, { tab: next === "edit" ? null : next }));
    },
    [setSearch],
  );

  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  const [caseData, setCaseData] = useState<QaCase | null>(null);
  const [featureId, setFeatureId] = useState(fid || "");
  const [featureName, setFeatureName] = useState("");

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [priority, setPriority] = useState("");
  const [defectIds, setDefectIds] = useState("");
  const [stageOverride, setStageOverride] = useState("");
  const [yamlContent, setYamlContent] = useState("");
  const [changeNote, setChangeNote] = useState("");
  const [baseline, setBaseline] = useState({
    name: "",
    description: "",
    priority: "",
    defectIds: "",
    stageOverride: "",
    yamlContent: "",
    changeNote: "",
  });
  const snapshot = {
    name,
    description,
    priority,
    defectIds,
    stageOverride,
    yamlContent,
    changeNote,
  };
  const dirty = !loading && !notFound && !isDeepEqual(snapshot, baseline);
  const { allowNext } = useUnsavedGuard(dirty, { allowSearchChange: true });

  const [validation, setValidation] = useState<ValidateResult | null>(null);
  const [validating, setValidating] = useState(false);

  const [history, setHistory] = useState<HistoryRow[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [versions, setVersions] = useState<QaCaseVersion[]>([]);
  const [versionsLoading, setVersionsLoading] = useState(false);

  /* ------------------------------------------------------------ 加载数据 */
  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError("");
    setNotFound(false);
    setValidation(null);

    (async () => {
      try {
        if (cid) {
          const c = await qa<QaCase>(`/api/cases/${cid}`);
          if (!alive) return;
          setCaseData(c);
          setFeatureId(c.feature_id);
          setName(c.name);
          setDescription(c.description || "");
          setPriority(c.priority || "");
          setDefectIds(c.defect_ids || "");
          setStageOverride(c.stage_override || "");
          setYamlContent(c.yaml_content || "");
          setBaseline({
            name: c.name,
            description: c.description || "",
            priority: c.priority || "",
            defectIds: c.defect_ids || "",
            stageOverride: c.stage_override || "",
            yamlContent: c.yaml_content || "",
            changeNote: "",
          });
          try {
            const f = await qa<{ name: string }>(`/api/features/${c.feature_id}`);
            if (alive) setFeatureName(f.name);
          } catch {
            /* 面包屑缺功能名不阻塞编辑 */
          }
        } else if (fid) {
          const f = await qa<{ id: string; name: string }>(`/api/features/${fid}`);
          if (!alive) return;
          setFeatureId(f.id);
          setFeatureName(f.name);
          const defaultYaml = t("qa.case.defaultYaml");
          setYamlContent(defaultYaml);
          setBaseline({
            name: "",
            description: "",
            priority: "",
            defectIds: "",
            stageOverride: "",
            yamlContent: defaultYaml,
            changeNote: "",
          });
        } else {
          setNotFound(true);
        }
      } catch (e: any) {
        if (!alive) return;
        const msg = e?.message || String(e);
        if (e?.status === 404 || /not found|不存在/i.test(msg)) setNotFound(true);
        else setError(msg);
      } finally {
        if (alive) setLoading(false);
      }
    })();

    return () => {
      alive = false;
    };
  }, [cid, fid]);

  /* ------------------------------------------------------------ YAML 自动校验 */
  useEffect(() => {
    if (loading || notFound) return;
    if (!yamlContent.trim()) {
      setValidation(null);
      setValidating(false);
      return;
    }
    setValidating(true);
    const timer = window.setTimeout(async () => {
      try {
        const r = await qa<ValidateResult>("/api/cases/validate", {
          method: "POST",
          body: JSON.stringify({ yaml_content: yamlContent }),
        });
        setValidation(r);
      } catch (e: any) {
        setValidation({ ok: false, errors: [e?.message || String(e)], case_count: 0 });
      } finally {
        setValidating(false);
      }
    }, 500);
    return () => window.clearTimeout(timer);
  }, [yamlContent, loading, notFound]);

  /* ------------------------------------------------------------ 历史执行 / 版本 */
  const loadHistory = useCallback(async () => {
    if (!cid) return;
    setHistoryLoading(true);
    try {
      setHistory(await qa<HistoryRow[]>(`/api/cases/${cid}/history`));
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setHistoryLoading(false);
    }
  }, [cid]);

  const loadVersions = useCallback(async () => {
    if (!cid) return;
    setVersionsLoading(true);
    try {
      setVersions(await qa<QaCaseVersion[]>(`/api/cases/${cid}/versions`));
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setVersionsLoading(false);
    }
  }, [cid]);

  useEffect(() => {
    if (tab === "history" && cid) loadHistory();
    if (tab === "versions" && cid) loadVersions();
  }, [tab, cid, loadHistory, loadVersions]);

  const locateEditorLine = (line: number) => {
    const el = document.getElementById("case-yaml") as HTMLTextAreaElement | null;
    if (!el) return;
    const lines = yamlContent.split("\n");
    const before = lines.slice(0, line - 1).join("\n").length + (line > 1 ? 1 : 0);
    const lineText = lines[line - 1] ?? "";
    el.focus();
    el.setSelectionRange(before, before + lineText.length);
    const lh = parseFloat(getComputedStyle(el).lineHeight) || 20;
    el.scrollTop = Math.max(0, (line - 3) * lh);
  };

  /* ------------------------------------------------------------ 保存 / 回滚 */
  const save = async () => {
    if (saving) return;
    if (!name.trim()) {
      toast.error(t("qa.caseEditor.needName"));
      setTab("edit");
      return;
    }
    if (!yamlContent.trim()) {
      toast.error(t("qa.caseEditor.needYaml"));
      setTab("edit");
      return;
    }
    const currentErrors = validation?.ok === false ? validation.errors : [];
    if (currentErrors.length > 0) {
      const ok = await confirm({
        title: t("qa.case.saveInvalidTitle"),
        description: t("qa.case.saveInvalidDesc", { n: currentErrors.length }),
        confirmText: t("qa.case.saveAnyway"),
        danger: true,
      });
      if (!ok) {
        setTab("edit");
        return;
      }
    }
    const body = {
      name: name.trim(),
      description: description.trim() || null,
      priority: priority || null,
      defect_ids: defectIds.trim() || null,
      stage_override: stageOverride || null,
      yaml_content: yamlContent,
    };
    setSaving(true);
    try {
      if (isNew) {
        const created = await qa<QaCase>(`/api/features/${featureId}/cases`, {
          method: "POST",
          body: JSON.stringify({ ...body, change_source: "manual" }),
        });
        toast.success(t("qa.caseEditor.created"));
        setBaseline({ ...snapshot });
        allowNext();
        nav(`/qa/cases/${created.id}/edit`, { replace: true });
      } else {
        const updated = await qa<QaCase>(`/api/cases/${cid}`, {
          method: "PATCH",
          body: JSON.stringify({
            ...body,
            change_source: "manual",
            change_note: changeNote.trim() || null,
          }),
        });
        setCaseData(updated);
        setChangeNote("");
        setBaseline({ ...snapshot, changeNote: "" });
        toast.success(t("qa.common.saved"));
        loadVersions();
        if (tab === "history") loadHistory();
      }
    } catch (e: any) {
      toast.error(e?.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  const rollback = async (v: QaCaseVersion) => {
    if (!cid) return;
    const ok = await confirm({
      title: t("qa.case.rollbackConfirm", { n: v.version_no }),
      confirmText: t("qa.case.rollback"),
    });
    if (!ok) return;
    try {
      await qa(`/api/cases/${cid}/versions/${v.id}/rollback`, { method: "POST" });
      toast.success(t("qa.case.rolledBack", { n: v.version_no }));
      const c = await qa<QaCase>(`/api/cases/${cid}`);
      setCaseData(c);
      setName(c.name);
      setDescription(c.description || "");
      setPriority(c.priority || "");
      setDefectIds(c.defect_ids || "");
      setStageOverride(c.stage_override || "");
      setYamlContent(c.yaml_content || "");
      setBaseline({
        name: c.name,
        description: c.description || "",
        priority: c.priority || "",
        defectIds: c.defect_ids || "",
        stageOverride: c.stage_override || "",
        yamlContent: c.yaml_content || "",
        changeNote,
      });
      loadVersions();
    } catch (e: any) {
      toast.error(e?.message || String(e));
    }
  };

  const historyColumns: DataTableColumn<HistoryRow>[] = useMemo(
    () => [
      {
        title: t("qa.caseEditor.colTime"),
        dataIndex: "started_at",
        width: 150,
        render: (v) => <span className="tabular-nums">{fmtWhen(v)}</span>,
      },
      {
        title: t("qa.caseEditor.colSystem"),
        dataIndex: "system_name",
        width: 140,
        render: (v) => v || "—",
      },
      {
        title: t("qa.caseEditor.colBatch"),
        dataIndex: "batch_name",
        render: (_v, r) =>
          r.batch_id ? (
            <Link
              to={`/qa/executions/${r.batch_id}`}
              className="text-primary hover:underline"
            >
              {r.batch_name || t("qa.caseEditor.colBatch")}
            </Link>
          ) : (
            "—"
          ),
      },
      {
        title: t("qa.caseEditor.colResult"),
        dataIndex: "status",
        width: 110,
        render: (v) => <ReportStatusBadge status={v} />,
      },
      {
        title: t("qa.caseEditor.colDuration"),
        dataIndex: "duration_ms",
        width: 90,
        render: (v) => <span className="tabular-nums">{fmtDur(v)}</span>,
      },
      {
        title: t("qa.caseEditor.colReport"),
        width: 100,
        render: (_v, r) =>
          r.report_available ? (
            <Link
              to={`/qa/runs/${r.run_id}/report`}
              className="text-primary hover:underline"
            >
              {t("qa.caseEditor.openReport")}
            </Link>
          ) : (
            "—"
          ),
      },
    ],
    [t],
  );

  const versionColumns: DataTableColumn<QaCaseVersion>[] = useMemo(
    () => [
      {
        title: t("qa.case.version"),
        dataIndex: "version_no",
        width: 80,
        render: (v) => <span className="font-mono tabular-nums">v{v}</span>,
      },
      {
        title: t("qa.common.name"),
        dataIndex: "name",
        render: (v) => <span className="font-medium">{v}</span>,
      },
      {
        title: t("qa.case.changeSource"),
        dataIndex: "change_source",
        width: 110,
        render: (v) => <ChangeSourceBadge source={v} />,
      },
      {
        title: t("qa.caseEditor.changeNote"),
        dataIndex: "change_note",
        render: (v) => (
          <span className="block max-w-[320px] truncate text-[0.75rem] text-muted-foreground">
            {v || "—"}
          </span>
        ),
      },
      {
        title: t("qa.caseEditor.colTime"),
        dataIndex: "created_at",
        width: 150,
        render: (v) => <span className="tabular-nums">{fmtWhen(v)}</span>,
      },
      {
        title: t("qa.common.actions"),
        width: 100,
        render: (_v, r) => (
          <button
            type="button"
            onClick={() => rollback(r)}
            className="inline-flex items-center gap-1 text-[0.75rem] text-primary hover:underline"
          >
            <RotateCcw className="size-3" />
            {t("qa.case.rollback")}
          </button>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t, cid],
  );

  /* ------------------------------------------------------------ 渲染 */
  if (notFound) {
    return (
      <Page title={t("qa.caseEditor.titleEdit", { name: "" })}>
        <Hint tone="danger">{t("qa.caseEditor.notFound")}</Hint>
      </Page>
    );
  }

  if (loading) {
    return (
      <Page title={isNew ? t("qa.caseEditor.titleNew") : t("qa.caseEditor.titleEdit", { name: "…" })}>
        <Hint>{t("qa.common.loading")}</Hint>
      </Page>
    );
  }

  const effectiveStage = caseData?.effective_stage === "released";
  const tabs: { key: TabKey; label: string; icon: React.ReactNode; count?: number }[] = [
    { key: "edit", label: t("qa.caseEditor.tabEdit"), icon: <Save className="size-3.5" /> },
    ...(!isNew
      ? [
          {
            key: "history" as TabKey,
            label: t("qa.caseEditor.tabHistory"),
            icon: <Clock className="size-3.5" />,
          },
          {
            key: "versions" as TabKey,
            label: t("qa.caseEditor.tabVersions"),
            icon: <History className="size-3.5" />,
          },
        ]
      : []),
  ];

  return (
    <Page
      title={
        <span className="flex items-center gap-2">
          <Link
            to={featureId ? `/qa/features/${featureId}` : "/qa/features"}
            className="inline-flex items-center gap-1 text-[0.8125rem] font-normal text-muted-foreground hover:text-primary"
          >
            <ChevronLeft className="size-4" />
            {featureName || t("qa.caseEditor.backToFeature")}
          </Link>
          <span className="text-muted-foreground">/</span>
          <span className="truncate">
            {isNew ? t("qa.caseEditor.titleNew") : t("qa.caseEditor.titleEdit", { name: name || "…" })}
          </span>
        </span>
      }
      actions={
        <div className="flex items-center gap-2">
          {!isNew && (
            <Link to={`/qa/cases/${cid}/ai`}>
              <Button variant="outline" size="sm" className="rounded-lg">
                <Sparkles className="size-3.5" />
                {t("qa.caseEditor.aiModify")}
              </Button>
            </Link>
          )}
          <Link to={featureId ? `/qa/features/${featureId}` : "/qa/features"}>
            <Button variant="outline" size="sm" className="rounded-lg">
              <ArrowLeft className="size-3.5" />
              {t("qa.caseEditor.backToFeature")}
            </Button>
          </Link>
          <Button size="sm" className="rounded-lg" onClick={save} disabled={saving}>
            <Save className="size-3.5" />
            {isNew ? t("qa.caseEditor.saveNew") : t("qa.caseEditor.saveEdit")}
          </Button>
        </div>
      }
    >
      <QaNav />
      {error ? (
        <div className="mb-3">
          <Hint tone="danger">{error}</Hint>
        </div>
      ) : null}

      {/* 标签栏 */}
      <div className="mb-4 flex items-center gap-1 rounded-xl border border-border bg-card p-1">
        {tabs.map((item) => (
          <button
            key={item.key}
            type="button"
            onClick={() => setTab(item.key)}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[0.8125rem] transition-colors ${
              tab === item.key
                ? "bg-primary/10 font-medium text-primary"
                : "text-muted-foreground hover:bg-muted hover:text-foreground"
            }`}
          >
            {item.icon}
            {item.label}
          </button>
        ))}
      </div>

      {tab === "edit" && (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_340px]">
          <div className="rounded-xl border border-border bg-card p-5 shadow-sm">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="sm:col-span-2">
                <label className={labelCls} htmlFor="case-name">
                  {t("qa.common.name")} <span className="text-danger">*</span>
                </label>
                <input
                  id="case-name"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={t("qa.caseEditor.namePlaceholder")}
                  className={fieldCls}
                />
              </div>
              <div>
                <label className={labelCls} htmlFor="case-priority">
                  {t("qa.case.priority")}
                </label>
                <SearchSelect
                  id="case-priority"
                  value={priority}
                  onChange={(v) => setPriority(v == null ? "" : String(v))}
                  options={[
                    { value: "", label: "—" },
                    ...PRIORITIES.map((p) => ({ value: p, label: p })),
                  ]}
                  placeholder={t("qa.case.priority")}
                  className={fieldCls}
                />
              </div>
              <div>
                <label className={labelCls} htmlFor="case-stage">
                  {t("qa.caseEditor.stageOverride")}
                </label>
                <SearchSelect
                  id="case-stage"
                  value={stageOverride}
                  onChange={(v) => setStageOverride(v == null ? "" : String(v))}
                  options={[
                    { value: "", label: t("qa.caseEditor.stageFollow") },
                    { value: "in_iteration", label: t("qa.caseEditor.stageIteration") },
                    { value: "released", label: t("qa.caseEditor.stageReleased") },
                  ]}
                  placeholder={t("qa.caseEditor.stageOverride")}
                  className={fieldCls}
                />
              </div>
              <div>
                <label className={labelCls} htmlFor="case-defects">
                  {t("qa.caseEditor.defectIds")}
                </label>
                <input
                  id="case-defects"
                  value={defectIds}
                  onChange={(e) => setDefectIds(e.target.value)}
                  placeholder={t("qa.caseEditor.defectIdsPlaceholder")}
                  className={fieldCls}
                />
              </div>
              {!isNew && (
                <div>
                  <span className={labelCls}>{t("qa.caseEditor.effectiveStage")}</span>
                  <div className="flex h-[38px] items-center">
                    <Badge tone={effectiveStage ? "success" : "info"}>
                      {effectiveStage
                        ? t("qa.caseEditor.stageReleased")
                        : t("qa.caseEditor.stageIteration")}
                    </Badge>
                  </div>
                </div>
              )}
              <div className="sm:col-span-2">
                <label className={labelCls} htmlFor="case-desc">
                  {t("qa.common.description")}
                </label>
                <textarea
                  id="case-desc"
                  rows={2}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  className={`${fieldCls} resize-y`}
                />
              </div>
              <div className="sm:col-span-2">
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <label className={`${labelCls} mb-0`} htmlFor="case-yaml">
                    {t("qa.caseEditor.yaml")} <span className="text-danger">*</span>
                  </label>
                  <span className="text-[0.6875rem] text-muted-foreground">
                    {t("qa.caseEditor.yamlHint")}
                  </span>
                </div>
                <textarea
                  id="case-yaml"
                  value={yamlContent}
                  onChange={(e) => setYamlContent(e.target.value)}
                  spellCheck={false}
                  rows={20}
                  className="w-full resize-y rounded-lg border border-border-strong bg-background px-3 py-2.5 font-mono text-[0.75rem] leading-relaxed text-foreground outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary focus:ring-inset"
                />
              </div>
              {!isNew && (
                <div className="sm:col-span-2">
                  <label className={labelCls} htmlFor="case-note">
                    {t("qa.caseEditor.changeNote")}
                  </label>
                  <input
                    id="case-note"
                    value={changeNote}
                    onChange={(e) => setChangeNote(e.target.value)}
                    placeholder={t("qa.caseEditor.changeNotePlaceholder")}
                    className={fieldCls}
                  />
                </div>
              )}
            </div>
          </div>

          {/* 校验结果侧栏 */}
          <aside className="h-fit rounded-xl border border-border bg-card p-4 shadow-sm lg:sticky lg:top-4">
            <div className="mb-3 flex items-center justify-between">
              <h3 className="m-0 text-[0.8125rem] font-semibold text-foreground">
                {t("qa.caseEditor.validationTitle")}
              </h3>
              {validating ? (
                <span className="text-[0.6875rem] text-muted-foreground">
                  {t("qa.caseEditor.validationPending")}
                </span>
              ) : null}
            </div>
            {!validation ? (
              <p className="m-0 text-[0.75rem] text-muted-foreground">
                {t("qa.caseEditor.validationIdle")}
              </p>
            ) : validation.ok ? (
              <div className="rounded-lg border border-success/30 bg-success/10 p-3 text-success">
                <div className="flex items-center gap-1.5 text-[0.8125rem] font-medium">
                  <CheckCircle2 className="size-4" />
                  {t("qa.case.validate")}
                </div>
                <p className="mt-1 text-[0.75rem]">
                  {t("qa.caseEditor.validationPassed", { n: validation.case_count, count: validation.case_count })}
                </p>
              </div>
            ) : (
              <div className="rounded-lg border border-danger/30 bg-danger/10 p-3 text-danger">
                <div className="flex items-center gap-1.5 text-[0.8125rem] font-medium">
                  <XCircle className="size-4" />
                  {t("qa.caseEditor.validationFailed")}
                </div>
                <ul className="mt-1.5 list-disc space-y-1 pl-4 text-[0.75rem]">
                  {validation.errors.map((err, i) => {
                    const line = yamlErrorLine(yamlContent, err);
                    return (
                      <li key={i}>
                        {line != null ? (
                          <button
                            type="button"
                            data-testid={`qa-editor-yaml-error-${i}`}
                            onClick={() => locateEditorLine(line)}
                            className="text-left hover:underline"
                            title={t("qa.case.errorLine", { n: line })}
                          >
                            <span className="mr-1 font-mono">L{line}</span>
                            {err}
                          </button>
                        ) : (
                          err
                        )}
                      </li>
                    );
                  })}
                </ul>
              </div>
            )}
            <div className="mt-4 flex flex-col gap-2">
              <Button size="sm" className="rounded-lg" onClick={save} disabled={saving}>
                <Save className="size-3.5" />
                {isNew ? t("qa.caseEditor.saveNew") : t("qa.caseEditor.saveEdit")}
              </Button>
              {!isNew && (
                <Link to={`/qa/cases/${cid}/ai`}>
                  <Button variant="outline" size="sm" className="w-full rounded-lg">
                    <Sparkles className="size-3.5" />
                    {t("qa.caseEditor.aiModify")}
                  </Button>
                </Link>
              )}
            </div>
          </aside>
        </div>
      )}

      {tab === "history" && (
        <div className="rounded-xl border border-border bg-card p-5 shadow-sm">
          <DataTable<HistoryRow>
            rowKey="run_id"
            dataSource={history}
            columns={historyColumns}
            loading={historyLoading}
            emptyText={t("qa.caseEditor.historyEmpty")}
          />
        </div>
      )}

      {tab === "versions" && (
        <div className="rounded-xl border border-border bg-card p-5 shadow-sm">
          <DataTable<QaCaseVersion>
            rowKey="id"
            dataSource={versions}
            columns={versionColumns}
            loading={versionsLoading}
            emptyText={t("qa.common.noData")}
          />
        </div>
      )}
    </Page>
  );
}
