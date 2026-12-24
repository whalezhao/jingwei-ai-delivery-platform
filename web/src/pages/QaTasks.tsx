import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Plus, RefreshCw, Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import Page from "../Page";
import { BATCH_STATUS, BatchStatus, ErrorHint, QaNav, ReqLink, envLabel } from "./qa/kit";
import { useGroup } from "../group";
import { qa, type QaBatch, type QaFeature, type QaTask, type QaTaskList } from "../qa";
import type { MsgKey } from "../i18n";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge from "../ui/Badge";
import SearchSelect from "../ui/SearchSelect";
import MiniTable from "../ui/MiniTable";
import { Field, useForm } from "../ui/form";
import { toast } from "../ui/toast";
import InlineError from "../ui/InlineError";
import EmptyState from "../ui/EmptyState";
import { confirm } from "../ui/confirm";
import { Drawer } from "../components/motion/drawer";
import type { TableColumn } from "../components/motion/table";
import { Button } from "../components/motion/button/index";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
import { Input } from "../components/motion/input";
import {
  MultiSelect,
  MultiSelectContent,
  MultiSelectEmpty,
  MultiSelectGroup,
  MultiSelectInput,
  MultiSelectItem,
  MultiSelectLabel,
  MultiSelectList,
  MultiSelectTrigger,
  MultiSelectValue,
} from "../components/motion/multi-select";
import { Switch } from "../components/motion/switch";
import { fmtTime, timeTitle } from "../lib/time";
import { intersectEnvNames } from "../lib/qaEnvs";

const TYPES = ["case_run", "feature_regression", "requirement_test", "adhoc"] as const;
const CREATE_TYPES = ["case_run", "feature_regression", "adhoc"] as const;

type FeatureOption = QaFeature & { system_name: string; can_manage: boolean };

const PAGE_SIZE = 20;
const ACTIVE = new Set(["queued", "running"]);

const TASK_STATUS_OPTIONS = [
  "draft",
  "queued",
  "running",
  "completed",
  "completed_with_failures",
  "failed",
  "cancelled",
] as const;

// 与后端 qa.app.environments.DEFAULT_ENVIRONMENT 一致；空环境名也会落到它
const DEFAULT_ENV = "默认";

const emptyForm = {
  name: "",
  type: "case_run",
  feature_ids: [] as string[],
  environment_name: DEFAULT_ENV,
  run_now: false,
};

export default function QaTasks() {
  const { t } = useTranslation();
  const nav = useNavigate();
  const { groupId, projectId } = useGroup();
  const [sp] = useSearchParams();
  const requirementId = sp.get("requirement_id");
  const [rows, setRows] = useState<QaTask[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [type, setType] = useState<string | undefined>();
  const [status, setStatus] = useState<string | undefined>();
  const [keyword, setKeyword] = useState("");
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadErrorStatus, setLoadErrorStatus] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [editError, setEditError] = useState<string | null>(null);
  const [recordsError, setRecordsError] = useState<string | null>(null);
  const [recordsLoading, setRecordsLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [editing, setEditing] = useState<QaTask | null>(null);
  const [editName, setEditName] = useState("");
  const [editEnv, setEditEnv] = useState(DEFAULT_ENV);
  const [editEnvNames, setEditEnvNames] = useState<string[]>([]);
  const [editFeatureIds, setEditFeatureIds] = useState<string[]>([]);
  const [editInitialFeatures, setEditInitialFeatures] = useState<string[]>([]);
  const [recordsFor, setRecordsFor] = useState<QaTask | null>(null);
  const [batches, setBatches] = useState<QaBatch[]>([]);
  const [pinningId, setPinningId] = useState<string | null>(null);
  const [features, setFeatures] = useState<FeatureOption[]>([]);
  const [envNames, setEnvNames] = useState<string[]>([]);
  const form = useForm(emptyForm);

  const load = async () => {
    const p = new URLSearchParams();
    if (groupId) p.set("group_id", String(groupId));
    if (projectId) p.set("project_id", String(projectId));
    if (type) p.set("type", type);
    if (status) p.set("status", status);
    if (keyword.trim()) p.set("q", keyword.trim());
    if (requirementId) p.set("requirement_id", requirementId);
    p.set("limit", String(PAGE_SIZE));
    p.set("offset", String((page - 1) * PAGE_SIZE));
    setLoading(true);
    setLoadError(null);
    setLoadErrorStatus(null);
    try {
      const data = await qa<QaTaskList>(`/api/tasks?${p}`);
      setRows(data.items);
      setTotal(data.total);
    } catch (e: any) {
      setLoadError(e?.message || String(e));
      setLoadErrorStatus(typeof e?.status === "number" ? e.status : null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, [groupId, projectId, type, status, keyword, page]);

  // 全局筛选变了就回第一页，避免停在越界的页码上
  useEffect(() => {
    setPage(1);
  }, [groupId, projectId]);

  const openCreate = async () => {
    form.reset(emptyForm);
    setEnvNames([]);
    setCreateError(null);
    setCreating(true);
    try {
      setFeatures(await qa<FeatureOption[]>("/api/features"));
    } catch (e: any) {
      setCreateError(e?.message || String(e));
    }
  };

  // 环境名取所选功能所属系统的交集：后端要求每个系统都有同名环境，缺一个就整体拒绝
  useEffect(() => {
    if (!creating) return;
    const systemIds = [
      ...new Set(
        features
          .filter((f) => form.values.feature_ids.includes(f.id))
          .map((f) => f.system_id),
      ),
    ];
    if (systemIds.length === 0) {
      setEnvNames([]);
      return;
    }
    let alive = true;
    Promise.all(
      systemIds.map((sid) => qa<{ name: string }[]>(`/api/systems/${sid}/environments`)),
    )
      .then((lists) => {
        if (!alive) return;
        setEnvNames(intersectEnvNames(lists));
      })
      .catch(() => {
        if (alive) setEnvNames([]);
      });
    return () => {
      alive = false;
    };
  }, [creating, features, form.values.feature_ids]);

  // 换掉功能后，原来选的环境可能不再覆盖所有系统，回退到默认环境
  useEffect(() => {
    if (form.values.environment_name !== DEFAULT_ENV && !envNames.includes(form.values.environment_name)) {
      form.set("environment_name", DEFAULT_ENV);
    }
  }, [envNames]);

  // 编辑里换功能同样会换掉涉及的系统，环境名取交集；当前环境不在交集里就退回默认
  useEffect(() => {
    if (!editing) return;
    const systemIds = [
      ...new Set(
        features
          .filter((f) => editFeatureIds.includes(f.id))
          .map((f) => f.system_id),
      ),
    ];
    if (systemIds.length === 0) {
      setEditEnvNames([]);
      setEditEnv((cur) => (cur === DEFAULT_ENV ? cur : DEFAULT_ENV));
      return;
    }
    let alive = true;
    Promise.all(
      systemIds.map((sid) => qa<{ name: string }[]>(`/api/systems/${sid}/environments`)),
    )
      .then((lists) => {
        if (!alive) return;
        const names = intersectEnvNames(lists);
        setEditEnvNames(names);
        setEditEnv((cur) => (cur !== DEFAULT_ENV && !names.includes(cur) ? DEFAULT_ENV : cur));
      })
      .catch(() => {
        if (alive) setEditEnvNames([]);
      });
    return () => {
      alive = false;
    };
  }, [editing, features, editFeatureIds]);

  const create = async () => {
    if (
      !form.validate({
        name: { required: true, message: t("qa.tasks.nameRequired") },
        feature_ids: { required: true, message: t("qa.tasks.featureRequired") },
      })
    ) {
      return;
    }
    const name = form.values.name.trim();
    if (!name) {
      setCreateError(t("qa.tasks.nameRequired"));
      return;
    }
    setSaving(true);
    setCreateError(null);
    try {
      await qa("/api/tasks", {
        method: "POST",
        body: JSON.stringify({ ...form.values, name }),
      });
      toast.success(t("qa.tasks.created"));
      setCreating(false);
      if (page === 1) load();
      else setPage(1);
    } catch (e: any) {
      setCreateError(e?.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  const runTask = async (task: QaTask) => {
    setBusyId(task.id);
    try {
      const r = await qa<{ batch_id: string; batches: { batch_id: string }[] }>(
        `/api/tasks/${task.id}/run`,
        { method: "POST" },
      );
      toast.success(t("qa.tasks.runStarted", { n: r.batches.length, count: r.batches.length }));
      nav(`/qa/executions/${r.batch_id}`);
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setBusyId(null);
    }
  };

  const openRecords = async (task: QaTask) => {
    setRecordsFor(task);
    setBatches([]);
    setRecordsError(null);
    setRecordsLoading(true);
    try {
      const r = await qa<{ items: QaBatch[] }>(
        `/api/batches?system_id=${task.system_id}&task_id=${task.id}`,
      );
      setBatches(r.items);
    } catch (e: any) {
      setRecordsError(e?.message || String(e));
    } finally {
      setRecordsLoading(false);
    }
  };

  const togglePin = async (batch: QaBatch) => {
    setPinningId(batch.id);
    try {
      const r = await qa<{ pinned: boolean }>(`/api/batches/${batch.id}/pin`, {
        method: "POST",
        body: JSON.stringify({ pinned: !batch.pinned }),
      });
      setBatches((cur) =>
        cur.map((b) => (b.id === batch.id ? { ...b, pinned: r.pinned } : b)),
      );
      toast.success(r.pinned ? t("qa.tasks.pinned") : t("qa.tasks.unpinned"));
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setPinningId(null);
    }
  };

  const openEdit = async (task: QaTask) => {
    setEditing(task);
    setEditName(task.name);
    setEditEnv(task.environment_name || DEFAULT_ENV);
    setEditEnvNames([]);
    setEditFeatureIds([]);
    setEditInitialFeatures([]);
    setEditError(null);
    try {
      if (features.length === 0) setFeatures(await qa<FeatureOption[]>("/api/features"));
      const current = await qa<{ id: string }[]>(`/api/tasks/${task.id}/features`);
      const ids = current.map((f) => f.id);
      setEditFeatureIds(ids);
      setEditInitialFeatures(ids);
    } catch (e: any) {
      setEditError(e?.message || String(e));
    }
  };

  const saveEdit = async () => {
    if (!editing) return;
    const name = editName.trim();
    if (!name) {
      setEditError(t("qa.tasks.nameRequired"));
      return;
    }
    if (editFeatureIds.length === 0) {
      setEditError(t("qa.tasks.featureRequired"));
      return;
    }
    setSaving(true);
    setEditError(null);
    try {
      await qa(`/api/tasks/${editing.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name,
          environment_name: editEnv === DEFAULT_ENV ? null : editEnv,
        }),
      });
      // 功能没变就不重做快照，免得把功能后来新增的用例偷偷拉进这个任务
      const featuresChanged =
        editFeatureIds.length !== editInitialFeatures.length ||
        editFeatureIds.some((id) => !editInitialFeatures.includes(id));
      if (featuresChanged) {
        await qa(`/api/tasks/${editing.id}/features`, {
          method: "PUT",
          body: JSON.stringify({ feature_ids: editFeatureIds }),
        });
      }
      toast.success(t("common.saved"));
      setEditing(null);
      load();
    } catch (e: any) {
      setEditError(e?.message || String(e));
    } finally {
      setSaving(false);
    }
  };

  const remove = async (task: QaTask) => {
    const ok = await confirm({
      title: t("qa.tasks.deleteTitle", { name: task.name }),
      description: t("qa.tasks.deleteDesc"),
      confirmText: t("common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await qa(`/api/tasks/${task.id}`, { method: "DELETE" });
      toast.success(t("qa.tasks.deleted"));
      if (rows.length === 1 && page > 1) setPage(page - 1);
      else load();
    } catch (e: any) {
      toast.error(e.message);
    }
  };

  const bySystem = new Map<string, FeatureOption[]>();  for (const feature of features) {
    const list = bySystem.get(feature.system_name) ?? [];
    list.push(feature);
    bySystem.set(feature.system_name, list);
  }

  const columns: DataTableColumn<QaTask>[] = [
    {
      title: t("qa.common.name"),
      dataIndex: "name",
      width: 170,
      sortable: true,
      render: (v, r) => (
        // 名称先进执行记录列表，再从列表挑一条进详情，避免误以为是唯一一次执行
        <button
          type="button"
          onClick={() => nav(`/qa/tasks/${r.id}`)}
          className="w-full truncate text-left text-primary hover:underline"
        >
          {v}
        </button>
      ),
    },
    {
      title: t("qa.tasks.colSystem"),
      dataIndex: "system_name",
      width: 110,
      sortable: true,
      render: (v) => <span className="truncate">{v || "—"}</span>,
    },
    {
      title: t("qa.tasks.colType"),
      dataIndex: "type",
      width: 86,
      sortable: true,
      render: (v) => t(`qa.taskType.${v}` as MsgKey),
    },
    {
      title: t("qa.tasks.colRequirement"),
      dataIndex: "requirement_id",
      width: 120,
      render: (_, r) =>
        r.requirement_id == null ? (
          "—"
        ) : (
          <ReqLink id={r.requirement_id} code={r.requirement_code} title={r.requirement_title} />
        ),
    },
    {
      title: t("qa.tasks.colStatus"),
      dataIndex: "status",
      width: 80,
      sortable: true,
      render: (v) => <BatchStatus status={v} />,
    },
    {
      title: t("qa.tasks.colCases"),
      width: 60,
      render: (_, r) => `${r.feature_count} / ${r.case_count}`,
    },
    {
      title: t("qa.tasks.colLastRun"),
      width: 156,
      sortable: true,
      sortValue: (r) => r.last_run_at || "",
      render: (_, r) =>
        r.last_run_at ? (
          <span className="flex flex-wrap items-center gap-1.5">
            <span className="font-mono text-[0.75rem]" title={timeTitle(r.last_run_at)}>
              {fmtTime(r.last_run_at)}
            </span>
            {r.last_batch_status && <BatchStatus status={r.last_batch_status} />}
          </span>
        ) : (
          t("qa.tasks.noRun")
        ),
    },
    {
      title: t("qa.tasks.colCreator"),
      dataIndex: "created_by_name",
      width: 72,
      sortable: true,
      render: (v) => <span className="truncate">{v || "—"}</span>,
    },
    {
      title: t("qa.tasks.colCreated"),
      dataIndex: "created_at",
      width: 150,
      sortable: true,
      render: (v) => (
        <span className="font-mono text-[0.75rem]" title={timeTitle(v)}>
          {fmtTime(v)}
        </span>
      ),
    },
    {
      title: t("qa.common.actions"),
      width: 150,
      render: (_, r) => (
        <div className="flex flex-wrap items-center gap-2 text-[0.75rem]">
          <button
            type="button"
            onClick={() => runTask(r)}
            disabled={ACTIVE.has(r.status) || busyId === r.id}
            className="text-primary hover:underline disabled:text-muted-foreground disabled:no-underline"
          >
            {t("qa.tasks.run")}
          </button>
          <button
            type="button"
            onClick={() => openRecords(r)}
            className="text-primary hover:underline"
          >
            {t("qa.tasks.records")}
          </button>
          <button
            type="button"
            onClick={() => openEdit(r)}
            className="text-primary hover:underline"
          >
            {t("common.edit")}
          </button>
          <button
            type="button"
            onClick={() => remove(r)}
            className="text-danger hover:underline"
          >
            {t("common.delete")}
          </button>
        </div>
      ),
    },
  ];

  const recordCols: TableColumn<QaBatch>[] = [
    {
      key: "name",
      header: t("qa.tasks.records"),
      cell: (b) => (
        <span className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              setRecordsFor(null);
              nav(`/qa/executions/${b.id}`);
            }}
            className="min-w-0 truncate text-left text-primary hover:underline"
          >
            {b.name}
          </button>
          {b.pinned && <Badge tone="warning">{t("qa.tasks.pinnedTag")}</Badge>}
        </span>
      ),
    },
    {
      key: "pin",
      header: t("common.actions"),
      width: "76px",
      cell: (b) => (
        <button
          type="button"
          disabled={pinningId === b.id}
          onClick={() => togglePin(b)}
          className="text-primary hover:underline disabled:text-muted-foreground"
        >
          {b.pinned ? t("qa.tasks.unpin") : t("qa.tasks.pin")}
        </button>
      ),
    },
    {
      key: "status",
      header: t("qa.tasks.colStatus"),
      width: "96px",
      cell: (b) => <BatchStatus status={b.status} />,
    },
    {
      key: "environment_name",
      header: t("qa.batch.environment"),
      width: "100px",
      cell: (b) => <span className="truncate">{envLabel(t, b.environment_name)}</span>,
    },
    {
      key: "cases",
      header: t("qa.tasks.colCases"),
      width: "84px",
      cell: (b) => <span className="font-mono text-[0.75rem]">{b.passed}/{b.total}</span>,
    },
    {
      key: "created_at",
      header: t("qa.tasks.colCreated"),
      width: "150px",
      cell: (b) => (
        <span className="font-mono text-[0.75rem]" title={timeTitle(b.created_at)}>
          {fmtTime(b.created_at)}
        </span>
      ),
    },
  ];

  return (
    <Page
      title={t("nav.qaTasks")}
      desc={t("qa.tasks.desc")}
      actions={
        <>
          <Button size="sm" className="rounded-lg" onClick={openCreate}>
            <Plus className="size-4" />
            {t("qa.tasks.new")}
          </Button>
          <Button variant="outline" size="sm" className="rounded-lg" onClick={load} disabled={loading}>
            <RefreshCw className={`size-4 ${loading ? "animate-spin" : ""}`} />
            {t("qa.common.refresh")}
          </Button>
        </>
      }
    >
      <QaNav />
      {requirementId && (
        <div className="mb-3 flex items-center gap-2 text-[0.75rem]">
          <Badge tone="info">{t("qa.tasks.reqFilter", { id: requirementId })}</Badge>
          <Link to="/qa/tasks" className="text-primary hover:underline">
            {t("qa.tasks.clearFilter")}
          </Link>
        </div>
      )}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <SearchSelect
          value={type}
          onChange={(v) => {
            setType(v == null ? undefined : String(v));
            setPage(1);
          }}
          placeholder={t("qa.tasks.filterType")}
          clearable
          options={TYPES.map((v) => ({ value: v, label: t(`qa.taskType.${v}` as MsgKey) }))}
          className="w-[150px]"
        />
        <SearchSelect
          value={status}
          onChange={(v) => {
            setStatus(v == null ? undefined : String(v));
            setPage(1);
          }}
          placeholder={t("qa.tasks.filterStatus")}
          clearable
          options={TASK_STATUS_OPTIONS.map((v) => ({
            value: v,
            label: BATCH_STATUS[v] ? t(BATCH_STATUS[v][1]) : v,
          }))}
          className="w-[150px]"
        />
        <Input
          value={draft}
          onChange={setDraft}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              setKeyword(draft.trim());
              setPage(1);
            }
          }}
          placeholder={t("qa.tasks.keyword")}
          leftIcon={<Search />}
          compact
          className="w-[260px]"
        />
      </div>
      {loadError && (
        <div className="mb-3">
          <ErrorHint error={loadError} errorStatus={loadErrorStatus} onRetry={() => load()} />
        </div>
      )}
      <DataTable<QaTask>
        rowKey="id"
        dataSource={rows}
        columns={columns}
        loading={loading}
        resetPageKey={`${keyword}|${type ?? ""}|${status ?? ""}|${requirementId ?? ""}|${projectId ?? ""}|${groupId ?? ""}`}
        emptyText={
          <EmptyState
            title={t(
              keyword.trim() || type || status || requirementId
                ? "common.noResults"
                : "emptyStates.qaTasks.title",
            )}
            description={
              keyword.trim() || type || status || requirementId
                ? undefined
                : t("emptyStates.qaTasks.description")
            }
            action={
              !(keyword.trim() || type || status || requirementId) ? (
                <Button size="sm" className="rounded-lg" onClick={openCreate}>
                  <Plus className="size-3.5" />
                  {t("qa.tasks.new")}
                </Button>
              ) : undefined
            }
          />
        }
        serverPagination={{
          page,
          total,
          pageSize: PAGE_SIZE,
          onPageChange: setPage,
        }}
      />

      <CenterMorphModal
        open={creating}
        onOpenChange={(open) => {
          if (!open) setCreating(false);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={t("qa.tasks.createTitle")}
          className="max-w-[560px]"
        >
          <form
            className="p-6"
            onSubmit={(e) => {
              e.preventDefault();
              void create();
            }}
          >
            <h2 className="m-0 text-lg font-semibold tracking-[-0.01em] text-foreground">
              {t("qa.tasks.createTitle")}
            </h2>
            <div className="mt-5 flex flex-col gap-4">
              <Input
                label={t("qa.common.name")}
                value={form.values.name}
                onChange={(v) => form.set("name", v)}
                error={form.errors.name}
                placeholder={t("qa.tasks.namePlaceholder")}
                maxLength={128}
                autoFocus
                classNames={{ field: "rounded-lg" }}
              />
              <Field label={t("qa.tasks.filterType")}>
                <SearchSelect
                  value={form.values.type}
                  onChange={(v) => form.set("type", String(v ?? "case_run"))}
                  options={CREATE_TYPES.map((v) => ({
                    value: v,
                    label: t(`qa.taskType.${v}` as MsgKey),
                  }))}
                  className="w-full"
                />
              </Field>
              <Field
                label={t("qa.tasks.featuresLabel")}
                hint={t("qa.tasks.featuresHint")}
                error={form.errors.feature_ids}
              >
                <MultiSelect
                  value={form.values.feature_ids}
                  onValueChange={(v) => form.set("feature_ids", v)}
                >
                  <MultiSelectTrigger className="rounded-lg">
                    <MultiSelectValue placeholder={t("qa.tasks.featuresPlaceholder")} />
                    <MultiSelectInput
                      aria-label={t("common.search")}
                      placeholder={t("common.search")}
                      className="h-7 min-w-24 text-sm outline-none placeholder:text-muted-foreground"
                    />
                  </MultiSelectTrigger>
                  <MultiSelectContent>
                    <MultiSelectList>
                      {[...bySystem].map(([systemName, items]) => (
                        <MultiSelectGroup key={systemName}>
                          <MultiSelectLabel>{systemName}</MultiSelectLabel>
                          {items.map((feature) => (
                            <MultiSelectItem
                              key={feature.id}
                              value={feature.id}
                              textValue={feature.name}
                              keywords={[systemName]}
                              disabled={!feature.can_manage}
                            >
                              <span className="flex w-full items-center justify-between gap-2">
                                <span className="truncate">{feature.name}</span>
                                {!feature.can_manage && (
                                  <span className="shrink-0 text-[0.6875rem] text-muted-foreground">
                                    {t("qa.tasks.noPermission")}
                                  </span>
                                )}
                              </span>
                            </MultiSelectItem>
                          ))}
                        </MultiSelectGroup>
                      ))}
                      <MultiSelectEmpty>{t("common.noData")}</MultiSelectEmpty>
                    </MultiSelectList>
                  </MultiSelectContent>
                </MultiSelect>
              </Field>
              <Field label={t("qa.tasks.envLabel")} hint={t("qa.tasks.envHint")}>
                <SearchSelect
                  value={form.values.environment_name}
                  onChange={(v) => form.set("environment_name", String(v ?? DEFAULT_ENV))}
                  options={[
                    { value: DEFAULT_ENV, label: t("qa.env.default") },
                    ...envNames.map((n) => ({ value: n, label: n })),
                  ]}
                  className="w-full"
                />
              </Field>
              <Switch
                checked={form.values.run_now}
                onCheckedChange={(v) => form.set("run_now", v)}
                label={t("qa.tasks.runNow")}
              />
            </div>
            {createError ? <InlineError className="mt-4" message={createError} /> : null}
            <div className="mt-6 flex justify-end gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="rounded-lg"
                onClick={() => setCreating(false)}
              >
                {t("common.cancel")}
              </Button>
              <Button type="submit" size="sm" className="rounded-lg" disabled={saving}>
                {t("common.create")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <CenterMorphModal
        open={!!editing}
        onOpenChange={(open) => {
          if (!open) setEditing(null);
        }}
      >
        <CenterMorphModalContent ariaLabel={t("qa.tasks.editTitle")} className="max-w-[480px]">
          <form
            className="p-6"
            onSubmit={(e) => {
              e.preventDefault();
              void saveEdit();
            }}
          >
            <h2 className="m-0 text-lg font-semibold tracking-[-0.01em] text-foreground">
              {t("qa.tasks.editTitle")}
            </h2>
            <div className="mt-5 flex flex-col gap-4">
              <Input
                label={t("qa.common.name")}
                value={editName}
                onChange={setEditName}
                placeholder={t("qa.tasks.namePlaceholder")}
                maxLength={128}
                autoFocus
                classNames={{ field: "rounded-lg" }}
              />
              <Field
                label={t("qa.tasks.featuresLabel")}
                hint={t("qa.tasks.featuresEditHint")}
              >
                <MultiSelect value={editFeatureIds} onValueChange={setEditFeatureIds}>
                  <MultiSelectTrigger className="rounded-lg">
                    <MultiSelectValue placeholder={t("qa.tasks.featuresPlaceholder")} />
                    <MultiSelectInput
                      aria-label={t("common.search")}
                      placeholder={t("common.search")}
                      className="h-7 min-w-24 text-sm outline-none placeholder:text-muted-foreground"
                    />
                  </MultiSelectTrigger>
                  <MultiSelectContent>
                    <MultiSelectList>
                      {[...bySystem].map(([systemName, items]) => (
                        <MultiSelectGroup key={systemName}>
                          <MultiSelectLabel>{systemName}</MultiSelectLabel>
                          {items.map((feature) => (
                            <MultiSelectItem
                              key={feature.id}
                              value={feature.id}
                              textValue={feature.name}
                              keywords={[systemName]}
                              disabled={!feature.can_manage}
                            >
                              <span className="flex w-full items-center justify-between gap-2">
                                <span className="truncate">{feature.name}</span>
                                {!feature.can_manage && (
                                  <span className="shrink-0 text-[0.6875rem] text-muted-foreground">
                                    {t("qa.tasks.noPermission")}
                                  </span>
                                )}
                              </span>
                            </MultiSelectItem>
                          ))}
                        </MultiSelectGroup>
                      ))}
                      <MultiSelectEmpty>{t("common.noData")}</MultiSelectEmpty>
                    </MultiSelectList>
                  </MultiSelectContent>
                </MultiSelect>
              </Field>
              <Field label={t("qa.tasks.envLabel")} hint={t("qa.tasks.envHint")}>
                <SearchSelect
                  value={editEnv}
                  onChange={(v) => setEditEnv(String(v ?? DEFAULT_ENV))}
                  options={[
                    { value: DEFAULT_ENV, label: t("qa.env.default") },
                    ...editEnvNames.map((n) => ({ value: n, label: n })),
                  ]}
                  className="w-full"
                />
              </Field>
            </div>
            {editError ? <InlineError className="mt-4" message={editError} /> : null}
            <div className="mt-6 flex justify-end gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="rounded-lg"
                onClick={() => setEditing(null)}
              >
                {t("common.cancel")}
              </Button>
              <Button type="submit" size="sm" className="rounded-lg" disabled={saving}>
                {t("common.save")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <Drawer
        open={!!recordsFor}
        onOpenChange={(next) => {
          if (!next) setRecordsFor(null);
        }}
        ariaLabel={`${t("qa.tasks.records")} · ${recordsFor?.name || ""}`}
        className="w-[min(720px,95vw)] max-w-[95vw] p-0"
      >
        <div className="flex h-full flex-col">
          <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-3">
            <h3 className="m-0 truncate text-base font-semibold text-foreground">
              {t("qa.tasks.records")} · {recordsFor?.name}
            </h3>
            <button
              type="button"
              aria-label={t("common.close")}
              onClick={() => setRecordsFor(null)}
              className="grid size-7 place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
            >
              <X className="size-4" />
            </button>
          </div>
          <div className="flex-1 overflow-y-auto px-5 py-4">
            {recordsError ? (
              <div className="mb-3">
                <ErrorHint
                  error={recordsError}
                  onRetry={() => {
                    if (recordsFor) void openRecords(recordsFor);
                  }}
                />
              </div>
            ) : null}
            <MiniTable
              data={batches}
              columns={recordCols}
              rowKey="id"
              rowHeight={40}
              loading={recordsLoading}
              emptyText={<EmptyState title={t("qa.tasks.noRun")} />}
            />
          </div>
        </div>
      </Drawer>
    </Page>
  );
}