import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  Database,
  Download,
  FileUp,
  KeyRound,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
  Upload,
  Wand2,
} from "lucide-react";
import Page from "../Page";
import { useGroup } from "../group";
import {
  QaError,
  createQaEnvironment,
  createQaEnvironmentDataSource,
  deleteQaEnvironment,
  deleteQaEnvironmentDataSource,
  deleteQaEnvironmentFile,
  downloadQaEnvironmentFile,
  getQaProjectModelConfig,
  importQaOpenApi,
  listQaEnvironmentDataSources,
  listQaEnvironmentFiles,
  listQaEnvironments,
  previewQaOpenApi,
  probeQaEnvironment,
  saveQaProjectModelConfig,
  setQaEnvironmentVariables,
  testQaEnvironmentDataSource,
  testQaProjectModelConfig,
  updateQaEnvironment,
  updateQaEnvironmentDataSource,
  uploadQaEnvironmentFile,
  type QaDataSourceDialect,
  type QaDataSourceInput,
  type QaDataSourceTestResult,
  type QaEnv,
  type QaEnvironmentDataSource,
  type QaModelConfig,
  type QaOpenApiPreview,
  type QaProjectFile,
} from "../qa";
import {
  ENV_VAR_KEY_ERROR_KEYS,
  buildEnvVarPayload,
  emptyEnvVarRow,
  envVarsToRows,
  validateEnvVarKeys,
  type EnvVarKeyError,
  type EnvVarRow,
} from "../lib/envVars";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/motion/tabs";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge from "../ui/Badge";
import { fmtTime, timeTitle } from "../lib/time";
import { mergeSearchParams } from "../lib/searchParams";
import SearchSelect from "../ui/SearchSelect";
import { Field, URL_PATTERN } from "../ui/form";
import Textarea from "../ui/Textarea";
import { Input } from "../components/motion/input";
import { Switch } from "../components/motion/switch";
import { Checkbox } from "../components/motion/checkbox";
import { Button } from "../components/motion/button/index";
import { Drawer } from "../components/motion/drawer";
import {
  CenterMorphModal,
  CenterMorphModalClose,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
import { toast } from "../ui/toast";
import InlineError from "../ui/InlineError";
import EmptyState from "../ui/EmptyState";
import { ErrorHint } from "./qa/kit";
import { confirm } from "../ui/confirm";
import { confirmDiscard, isDeepEqual } from "../lib/dirty";

const selectCls =
  "h-9 rounded-lg border border-border bg-card px-2.5 text-[0.8125rem] outline-none focus-visible:border-primary";

const text = (value: unknown) => (value == null ? "" : String(value));


const is404 = (error: unknown) => error instanceof QaError && error.status === 404;

function Unsupported({ hint }: { hint: string }) {
  return (
    <div className="rounded-xl border border-dashed border-border bg-card px-6 py-10 text-center text-sm text-muted-foreground">
      {hint}
    </div>
  );
}

export default function QaProjectSettings() {
  const { t } = useTranslation();
  const { projects, projectId, setProjectId } = useGroup();
  const [search, setSearch] = useSearchParams();
  const tabParam = search.get("tab");
  const tab =
    tabParam === "env" || tabParam === "ds" || tabParam === "file" || tabParam === "openapi"
      ? tabParam
      : "model";
  const setTab = (next: string) => {
    setSearch((prev) => mergeSearchParams(prev, { tab: next === "model" ? null : next }));
  };

  return (
    <Page title={t("qa.settings.title")} desc={t("qa.settings.desc")}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="text-[0.75rem] text-muted-foreground">{t("qa.flows.project")}</span>
        <SearchSelect
          value={projectId}
          onChange={(value) => setProjectId(value == null ? null : Number(value))}
          options={projects.map((project) => ({
            value: project.id,
            label: project.code ? `${project.name}（${project.code}）` : project.name,
          }))}
          placeholder={t("qa.flows.pickProject")}
          className="w-[260px]"
        />
      </div>

      {projectId == null ? (
        <Unsupported hint={t("qa.flows.pickProjectHint")} />
      ) : (
        <Tabs value={tab} onValueChange={setTab} variant="segment">
          <TabsList className="mb-3">
            <TabsTrigger value="model">{t("qa.settings.tabModel")}</TabsTrigger>
            <TabsTrigger value="env">{t("qa.settings.tabEnv")}</TabsTrigger>
            <TabsTrigger value="ds">{t("qa.settings.tabDataSource")}</TabsTrigger>
            <TabsTrigger value="file">{t("qa.settings.tabFile")}</TabsTrigger>
            <TabsTrigger value="openapi">{t("qa.settings.tabOpenApi")}</TabsTrigger>
          </TabsList>
          <TabsContent value="model">
            <ModelTab projectId={projectId} />
          </TabsContent>
          <TabsContent value="env">
            <EnvTab projectId={projectId} />
          </TabsContent>
          <TabsContent value="ds">
            <DataSourceTab projectId={projectId} />
          </TabsContent>
          <TabsContent value="file">
            <FileTab projectId={projectId} />
          </TabsContent>
          <TabsContent value="openapi">
            <OpenApiTab projectId={projectId} />
          </TabsContent>
        </Tabs>
      )}
    </Page>
  );
}

/* ------------------------------------------------------------------ 模型 */

function ModelTab({ projectId }: { projectId: number }) {
  const { t } = useTranslation();
  const [config, setConfig] = useState<QaModelConfig | null>(null);
  const [unsupported, setUnsupported] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadErrorStatus, setLoadErrorStatus] = useState<number | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [testError, setTestError] = useState<string | null>(null);
  const [form, setForm] = useState({
    model_name: "",
    model_family: "",
    base_url: "",
    init_config_json: "",
    api_key: "",
    token_quota: "",
  });
  const [reasoning, setReasoning] = useState<"" | "true" | "false">("");

  const load = async () => {
    setLoading(true);
    setLoadError(null);
    setLoadErrorStatus(null);
    try {
      const next = await getQaProjectModelConfig(projectId);
      setConfig(next);
      setUnsupported(false);
      setForm({
        model_name: text(next.model_name),
        model_family: text(next.model_family),
        base_url: text(next.base_url),
        init_config_json: text(next.init_config_json),
        api_key: "",
        token_quota: text(next.token_quota),
      });
      setReasoning(
        next.reasoning_enabled == null ? "" : next.reasoning_enabled ? "true" : "false",
      );
    } catch (error: any) {
      if (is404(error)) setUnsupported(true);
      else {
        setLoadError(error?.message || String(error));
        setLoadErrorStatus(error instanceof QaError ? error.status : null);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const save = async (extra: Record<string, unknown> = {}) => {
    setSaving(true);
    setSaveError(null);
    try {
      const next = await saveQaProjectModelConfig(projectId, {
        model_name: form.model_name || null,
        model_family: form.model_family || null,
        base_url: form.base_url || null,
        init_config_json: form.init_config_json || null,
        ...(reasoning === ""
          ? { clear_reasoning: true }
          : { reasoning_enabled: reasoning === "true" }),
        token_quota: form.token_quota ? Number(form.token_quota) : null,
        ...(form.api_key ? { api_key: form.api_key } : {}),
        ...extra,
      } as any);
      setConfig(next);
      setForm((prev) => ({ ...prev, api_key: "" }));
      toast.success(t("qa.common.saved"));
    } catch (error: any) {
      setSaveError(error?.message || String(error));
    } finally {
      setSaving(false);
    }
  };

  const test = async () => {
    setTesting(true);
    setTestError(null);
    try {
      const result = await testQaProjectModelConfig(projectId, {
        model_name: form.model_name || null,
        base_url: form.base_url || null,
        ...(form.api_key ? { api_key: form.api_key } : {}),
      });
      if (result.ok) {
        toast.success(`${result.message} · ${result.latency_ms}ms`);
      } else {
        setTestError(result.message);
      }
    } catch (error: any) {
      setTestError(error?.message || String(error));
    } finally {
      setTesting(false);
    }
  };

  if (loading) {
    return <p className="py-8 text-center text-sm text-muted-foreground">{t("common.loading")}</p>;
  }
  if (unsupported) {
    return <Unsupported hint={t("qa.settings.modelUnsupported")} />;
  }
  if (loadError) {
    return (
      <ErrorHint error={loadError} errorStatus={loadErrorStatus} onRetry={() => void load()} />
    );
  }

  return (
    <div className="grid gap-4 lg:grid-cols-[1fr_300px]">
      <div className="rounded-xl border border-border bg-card p-4">
        <div className="grid gap-3 md:grid-cols-2">
          <Input
            label={t("qa.settings.modelName")}
            value={form.model_name}
            onChange={(value) => setForm((prev) => ({ ...prev, model_name: value }))}
            placeholder="claude-sonnet-5-5"
          />
          <Input
            label={t("qa.settings.modelFamily")}
            value={form.model_family}
            onChange={(value) => setForm((prev) => ({ ...prev, model_family: value }))}
            placeholder="claude"
          />
          <Input
            label={t("qa.settings.baseUrl")}
            value={form.base_url}
            onChange={(value) => setForm((prev) => ({ ...prev, base_url: value }))}
            placeholder="https://..."
          />
          <Input
            label={t("qa.settings.apiKey")}
            value={form.api_key}
            onChange={(value) => setForm((prev) => ({ ...prev, api_key: value }))}
            placeholder={
              config?.api_key_set ? t("qa.settings.secretSet") : t("qa.settings.apiKeyPlaceholder")
            }
            type="password"
          />
          <Input
            label={t("qa.settings.tokenQuota")}
            value={form.token_quota}
            onChange={(value) => setForm((prev) => ({ ...prev, token_quota: value }))}
            placeholder="1000000"
            type="number"
            min={0}
          />
          <Field label={t("qa.settings.reasoning")}>
            <SearchSelect
              value={reasoning}
              onChange={(v) => setReasoning(v == null ? "" : (String(v) as "" | "true" | "false"))}
              options={[
                { value: "", label: t("qa.model.reasoningFollow") },
                { value: "true", label: t("qa.common.on") },
                { value: "false", label: t("qa.common.off") },
              ]}
            />
          </Field>
        </div>
        <div className="mt-3">
          <Textarea
            label={t("qa.settings.initConfig")}
            value={form.init_config_json}
            onChange={(value) => setForm((prev) => ({ ...prev, init_config_json: value }))}
            rows={4}
            placeholder='{"temperature": 0}'
          />
        </div>
        {saveError || testError ? (
          <div className="mt-4">
            <InlineError message={saveError || testError || ""} />
          </div>
        ) : null}
        <div className="mt-4 flex flex-wrap justify-end gap-2">
          {config?.api_key_set ? (
            <Button
              size="sm"
              variant="outline"
              className="text-destructive"
              onClick={async () => {
                const ok = await confirm({
                  title: t("qa.settings.clearKeyConfirm"),
                  description: t("qa.settings.clearKeyDesc"),
                  confirmText: t("qa.settings.clearKey"),
                  danger: true,
                });
                if (ok) void save({ clear_api_key: true });
              }}
            >
              <KeyRound className="size-3.5" />
              {t("qa.settings.clearKey")}
            </Button>
          ) : null}
          <Button size="sm" variant="outline" disabled={testing} onClick={() => void test()}>
            <Wand2 className="size-3.5" />
            {t("qa.settings.testModel")}
          </Button>
          <Button size="sm" disabled={saving} onClick={() => void save()}>
            {t("qa.common.save")}
          </Button>
        </div>
      </div>

      <div className="rounded-xl border border-border bg-card p-4">
        <h3 className="m-0 text-sm font-semibold text-foreground">
          {t("qa.settings.modelStatus")}
        </h3>
        <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-2 text-[0.75rem]">
          <dt className="text-muted-foreground">{t("qa.common.status")}</dt>
          <dd className="m-0">
            <Badge tone={config?.configured ? "success" : "warning"}>
              {config?.configured ? t("qa.settings.configured") : t("qa.settings.notConfigured")}
            </Badge>
          </dd>
          <dt className="text-muted-foreground">{t("qa.settings.health")}</dt>
          <dd className="m-0">
            {config?.model_health?.status ? (
              <Badge tone={config.model_health.status === "ok" ? "success" : "warning"}>
                {config.model_health.status}
              </Badge>
            ) : (
              "—"
            )}
            {config?.model_health?.message ? (
              <div className="mt-1 text-[0.6875rem] text-muted-foreground">
                {config.model_health.message}
              </div>
            ) : null}
          </dd>
          <dt className="text-muted-foreground">{t("qa.settings.monthTokens")}</dt>
          <dd className="m-0 font-mono">
            {config?.month_tokens_used ?? 0}
            {config?.token_quota ? ` / ${config.token_quota}` : ""}
          </dd>
          {config?.missing?.length ? (
            <>
              <dt className="text-muted-foreground">{t("qa.settings.missing")}</dt>
              <dd className="m-0 text-destructive">{config.missing.join("、")}</dd>
            </>
          ) : null}
        </dl>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 环境 */

function EnvTab({ projectId }: { projectId: number }) {
  const { t } = useTranslation();
  const [envs, setEnvs] = useState<QaEnv[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadErrorStatus, setLoadErrorStatus] = useState<number | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [varsSaveError, setVarsSaveError] = useState<string | null>(null);
  const [editing, setEditing] = useState<QaEnv | "new" | null>(null);
  const [form, setForm] = useState({ name: "", base_url: "" });
  const [formBaseline, setFormBaseline] = useState({ name: "", base_url: "" });
  const [saving, setSaving] = useState(false);
  const [probe, setProbe] = useState<Record<string, string>>({});
  const [varsEnv, setVarsEnv] = useState<QaEnv | null>(null);
  const [rows, setRows] = useState<EnvVarRow[]>([]);
  const [rowsBaseline, setRowsBaseline] = useState<{ rows: EnvVarRow[]; cleared: string[] }>({
    rows: [],
    cleared: [],
  });
  const [varErrors, setVarErrors] = useState<Record<string, EnvVarKeyError>>({});
  const [cleared, setCleared] = useState<string[]>([]);

  const load = async () => {
    setLoading(true);
    setLoadError(null);
    setLoadErrorStatus(null);
    try {
      setEnvs(await listQaEnvironments(projectId));
    } catch (error: any) {
      setLoadError(error?.message || String(error));
      setLoadErrorStatus(error instanceof QaError ? error.status : null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const openEditor = (env: QaEnv | "new") => {
    const next =
      env === "new"
        ? { name: "", base_url: "" }
        : { name: env.name, base_url: env.base_url ?? "" };
    setEditing(env);
    setForm(next);
    setFormBaseline(next);
    setSaveError(null);
  };
  const envDirty = editing !== null && !isDeepEqual(form, formBaseline);

  const save = async () => {
    if (!form.name.trim()) {
      setSaveError(t("qa.settings.nameRequired"));
      return;
    }
    if (form.base_url.trim() && !URL_PATTERN.test(form.base_url.trim())) {
      setSaveError(t("profileModal.urlInvalid"));
      return;
    }
    setSaving(true);
    setSaveError(null);
    try {
      if (editing === "new") {
        await createQaEnvironment(projectId, {
          name: form.name.trim(),
          base_url: form.base_url.trim() || null,
        });
      } else if (editing) {
        await updateQaEnvironment(editing.id, {
          name: form.name.trim(),
          base_url: form.base_url.trim() || null,
        });
      }
      toast.success(t("qa.common.saved"));
      setEditing(null);
      void load();
    } catch (error: any) {
      setSaveError(error?.message || String(error));
    } finally {
      setSaving(false);
    }
  };

  const remove = async (env: QaEnv) => {
    const ok = await confirm({
      title: t("qa.settings.deleteEnvTitle", { name: env.name }),
      description: t("qa.settings.deleteEnvDesc", { name: env.name }),
      confirmText: t("qa.common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await deleteQaEnvironment(env.id);
      toast.success(t("qa.common.saved"));
      void load();
    } catch (error: any) {
      setLoadError(error?.message || String(error));
    }
  };

  const runProbe = async (env: QaEnv) => {
    setProbe((prev) => ({ ...prev, [env.id]: t("qa.settings.probing") }));
    try {
      const result = await probeQaEnvironment(env.id);
      setProbe((prev) => ({
        ...prev,
        [env.id]: `${result.ok ? "✓" : "✗"} ${result.message}${
          result.http_status ? ` (${result.http_status})` : ""
        }`,
      }));
    } catch (error: any) {
      setProbe((prev) => ({ ...prev, [env.id]: error.message }));
    }
  };

  const openVars = (env: QaEnv) => {
    const nextRows = envVarsToRows(env.variables);
    setVarsEnv(env);
    setRows(nextRows);
    setRowsBaseline({ rows: nextRows, cleared: [] });
    setVarErrors({});
    setCleared([]);
    setVarsSaveError(null);
  };
  const varsDirty =
    varsEnv !== null &&
    (!isDeepEqual(rows, rowsBaseline.rows) || !isDeepEqual(cleared, rowsBaseline.cleared));
  const closeVars = async () => {
    if (varsDirty && !(await confirmDiscard())) return;
    setVarsEnv(null);
  };

  const patchVar = (uid: string, patch: Partial<EnvVarRow>) =>
    setRows((prev) => prev.map((item) => (item.uid === uid ? { ...item, ...patch } : item)));

  const clearVarError = (uid: string) =>
    setVarErrors((prev) => {
      if (!(uid in prev)) return prev;
      const next = { ...prev };
      delete next[uid];
      return next;
    });

  const saveVars = async () => {
    if (!varsEnv) return;
    const errors = validateEnvVarKeys(rows);
    setVarErrors(errors);
    if (Object.keys(errors).length > 0) return;
    setVarsSaveError(null);
    try {
      const next = await setQaEnvironmentVariables(
        varsEnv.id,
        buildEnvVarPayload(rows, cleared),
      );
      toast.success(t("qa.common.saved"));
      setVarsEnv(null);
      setEnvs((prev) => prev.map((env) => (env.id === next.id ? next : env)));
    } catch (error: any) {
      setVarsSaveError(error?.message || String(error));
    }
  };

  const columns: DataTableColumn<QaEnv>[] = [
    {
      title: t("qa.common.name"),
      dataIndex: "name",
      render: (value, row) => (
        <span className="flex items-center gap-2">
          <span className="truncate font-medium">{value}</span>
          {row.is_default ? <Badge tone="info">{t("qa.settings.default")}</Badge> : null}
          {row.code && row.code !== row.name ? (
            <span className="font-mono text-[0.6875rem] text-muted-foreground">{row.code}</span>
          ) : null}
        </span>
      ),
    },
    {
      title: t("qa.settings.baseUrl"),
      dataIndex: "base_url",
      render: (value) => (
        <span className="truncate font-mono text-[0.6875rem] text-muted-foreground">
          {value || "—"}
        </span>
      ),
    },
    {
      title: t("qa.settings.variables"),
      width: 100,
      render: (_, row) => <span className="font-mono">{row.variables.length}</span>,
    },
    {
      title: t("qa.settings.probe"),
      width: 220,
      render: (_, row) => (
        <span className="truncate text-[0.6875rem] text-muted-foreground">
          {probe[row.id] ||
            (row.health_message
              ? `${row.health_ok ? "✓" : "✗"} ${row.health_message}`
              : "—")}
        </span>
      ),
    },
    {
      title: t("qa.common.actions"),
      width: 220,
      render: (_, row) => (
        <div className="flex items-center gap-1">
          <Button size="sm" variant="ghost" onClick={() => openVars(row)}>
            {t("qa.settings.variables")}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => void runProbe(row)}>
            {t("qa.settings.probe")}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => openEditor(row)}>
            <Pencil className="size-3.5" />
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="text-destructive"
            onClick={() => void remove(row)}
          >
            <Trash2 className="size-3.5" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <>
      <div className="mb-3 flex justify-end gap-2">
        <Button size="sm" variant="outline" onClick={() => void load()}>
          <RefreshCw className="size-3.5" />
          {t("qa.common.refresh")}
        </Button>
        <Button size="sm" onClick={() => openEditor("new")}>
          <Plus className="size-3.5" />
          {t("qa.settings.newEnv")}
        </Button>
      </div>
      {loadError ? (
        <div className="mb-3">
          <ErrorHint error={loadError} errorStatus={loadErrorStatus} onRetry={() => void load()} />
        </div>
      ) : null}
      <DataTable<QaEnv>
        rowKey="id"
        dataSource={envs}
        columns={columns}
        loading={loading}
        emptyText={
          <EmptyState
            title={t("qa.env.emptyTitle")}
            description={t("qa.env.emptyDesc")}
            action={
              <Button size="sm" className="rounded-lg" onClick={() => openEditor("new")}>
                <Plus className="size-3.5" />
                {t("qa.settings.newEnv")}
              </Button>
            }
          />
        }
      />

      <CenterMorphModal
        open={editing !== null}
        dirty={envDirty}
        onOpenChange={(open) => {
          if (!open) setEditing(null);
        }}
      >
        <CenterMorphModalContent ariaLabel={t("qa.settings.newEnv")} className="max-w-[520px]">
          <form
            className="p-6"
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            <h2 className="m-0 text-lg font-semibold text-foreground">
              {editing === "new" ? t("qa.settings.newEnv") : t("qa.settings.editEnv")}
            </h2>
            <div className="mt-5 flex flex-col gap-4">
              <Input
                label={t("qa.common.name")}
                value={form.name}
                onChange={(value) => setForm((prev) => ({ ...prev, name: value }))}
                placeholder="staging"
                autoFocus
              />
              <Input
                type="url"
                label={t("qa.settings.baseUrl")}
                value={form.base_url}
                onChange={(value) => setForm((prev) => ({ ...prev, base_url: value }))}
                onBlur={() => {
                  if (form.base_url.trim() && !URL_PATTERN.test(form.base_url.trim())) {
                    setSaveError(t("profileModal.urlInvalid"));
                  } else if (saveError === t("profileModal.urlInvalid")) {
                    setSaveError(null);
                  }
                }}
                placeholder="https://staging.example.com"
              />
              <p className="text-[0.6875rem] text-muted-foreground">
                {t("qa.settings.envCompatHint")}
              </p>
            </div>
            {saveError ? <InlineError className="mt-4" message={saveError} /> : null}
            <div className="mt-6 flex justify-end gap-2">
              <CenterMorphModalClose>
                <Button type="button" size="sm" variant="outline">
                  {t("common.cancel")}
                </Button>
              </CenterMorphModalClose>
              <Button type="submit" size="sm" disabled={saving}>
                {t("qa.common.save")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <Drawer
        open={varsEnv !== null}
        dirty={varsDirty}
        onOpenChange={(open) => {
          if (!open) setVarsEnv(null);
        }}
        ariaLabel={t("qa.settings.variables")}
        className="w-[min(720px,95vw)] max-w-[95vw] p-0"
      >
        <div className="flex h-full flex-col">
          <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-3">
            <h3 className="m-0 truncate text-base font-semibold text-foreground">
              {t("qa.settings.variables")} · {varsEnv?.name}
            </h3>
            <Button size="sm" variant="ghost" onClick={() => void closeVars()}>
              {t("qa.common.close")}
            </Button>
          </div>
          <div className="flex-1 overflow-y-auto px-5 py-4">
            <p className="mb-3 text-[0.75rem] text-muted-foreground">
              {t("qa.settings.varsHint")}
            </p>
            <div className="flex flex-col gap-2">
              {rows.map((row) => (
                <div
                  key={row.uid}
                  className="grid gap-2 rounded-lg border border-border bg-card p-3 md:grid-cols-[1fr_1fr_auto_auto]"
                >
                  <div className="min-w-0">
                    <Input
                      value={row.key}
                      disabled={!!row.id}
                      onChange={(value) => {
                        patchVar(row.uid, { key: value });
                        clearVarError(row.uid);
                      }}
                      placeholder={t("qa.settings.varKey")}
                    />
                    {varErrors[row.uid] ? (
                      <div role="alert" className="mt-1 text-[0.6875rem] leading-4 text-destructive">
                        {t(ENV_VAR_KEY_ERROR_KEYS[varErrors[row.uid]])}
                      </div>
                    ) : null}
                  </div>
                  <Input
                    value={row.value}
                    onChange={(value) => patchVar(row.uid, { value, valueDirty: true })}
                    placeholder={
                      row.isSecret && row.valueSet
                        ? t("qa.settings.secretSet")
                        : t("qa.settings.varValue")
                    }
                    type={row.isSecret ? "password" : "text"}
                  />
                  <div className="flex items-center">
                    <Switch
                      checked={row.isSecret}
                      onCheckedChange={(checked) =>
                        patchVar(row.uid, {
                          isSecret: checked,
                          valueDirty: row.valueDirty || (checked && row.value !== ""),
                        })
                      }
                      label={t("qa.settings.secret")}
                    />
                  </div>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-9 w-9 rounded-lg p-0 text-destructive"
                    onClick={() => {
                      const originalKey = row.originalKey;
                      if (row.id && originalKey)
                        setCleared((cs) =>
                          cs.includes(originalKey) ? cs : [...cs, originalKey],
                        );
                      setRows((prev) => prev.filter((item) => item.uid !== row.uid));
                      clearVarError(row.uid);
                    }}
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                  <div className="md:col-span-4">
                    <Input
                      value={row.description}
                      onChange={(value) => patchVar(row.uid, { description: value })}
                      placeholder={t("qa.common.description")}
                    />
                  </div>
                </div>
              ))}
            </div>
            <Button
              size="sm"
              variant="outline"
              className="mt-3"
              onClick={() => setRows((prev) => [...prev, emptyEnvVarRow()])}
            >
              <Plus className="size-3.5" />
              {t("qa.settings.addVar")}
            </Button>
          </div>
          {varsSaveError ? (
            <div className="px-5 pt-3">
              <InlineError message={varsSaveError} />
            </div>
          ) : null}
          <div className="flex justify-end gap-2 border-t border-border px-5 py-3">
            <Button size="sm" variant="outline" onClick={() => void closeVars()}>
              {t("common.cancel")}
            </Button>
            <Button size="sm" onClick={() => void saveVars()}>
              {t("qa.common.save")}
            </Button>
          </div>
        </div>
      </Drawer>
    </>
  );
}

/* ------------------------------------------------------------------ 数据源 */

type DsForm = {
  name: string;
  dialect: QaDataSourceDialect;
  host: string;
  port: string;
  database: string;
  username: string;
  password: string;
  ssl: boolean;
  charset: string;
  connect_timeout_ms: string;
  statement_timeout_ms: string;
  max_rows: string;
};

const emptyDs: DsForm = {
  name: "",
  dialect: "mysql",
  host: "",
  port: "3306",
  database: "",
  username: "",
  password: "",
  ssl: false,
  charset: "utf8mb4",
  connect_timeout_ms: "5000",
  statement_timeout_ms: "30000",
  max_rows: "1000",
};

function DataSourceTab({ projectId }: { projectId: number }) {
  const { t } = useTranslation();
  const [envs, setEnvs] = useState<QaEnv[]>([]);
  const [envId, setEnvId] = useState<string | null>(null);
  const [items, setItems] = useState<QaEnvironmentDataSource[]>([]);
  const [loading, setLoading] = useState(false);
  const [unsupported, setUnsupported] = useState(false);
  const [editing, setEditing] = useState<QaEnvironmentDataSource | "new" | null>(null);
  const [form, setForm] = useState<DsForm>(emptyDs);
  const [formBaseline, setFormBaseline] = useState<DsForm>(emptyDs);
  const [saving, setSaving] = useState(false);
  const [testResult, setTestResult] = useState<QaDataSourceTestResult | null>(null);
  const [envsError, setEnvsError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadErrorStatus, setLoadErrorStatus] = useState<number | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    setEnvsError(null);
    listQaEnvironments(projectId)
      .then((list) => {
        setEnvs(list);
        setEnvId((list.find((item) => item.is_default) ?? list[0])?.id ?? null);
      })
      .catch((error: any) => setEnvsError(error?.message || String(error)));
  }, [projectId]);

  const load = async () => {
    if (!envId) {
      setItems([]);
      return;
    }
    setLoading(true);
    setLoadError(null);
    setLoadErrorStatus(null);
    try {
      setItems(await listQaEnvironmentDataSources(envId));
      setUnsupported(false);
    } catch (error: any) {
      if (is404(error)) {
        setUnsupported(true);
        setItems([]);
      } else {
        setLoadError(error?.message || String(error));
        setLoadErrorStatus(error instanceof QaError ? error.status : null);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [envId]);

  const openEditor = (item: QaEnvironmentDataSource | "new") => {
    const next =
      item === "new"
        ? emptyDs
        : {
            name: item.name,
            dialect: item.dialect,
            host: item.host,
            port: String(item.port),
            database: item.database,
            username: item.username,
            password: "",
            ssl: item.ssl,
            charset: item.charset,
            connect_timeout_ms: String(item.connect_timeout_ms),
            statement_timeout_ms: String(item.statement_timeout_ms),
            max_rows: String(item.max_rows),
          };
    setTestResult(null);
    setSaveError(null);
    setEditing(item);
    setForm(next);
    setFormBaseline(next);
  };
  const dsDirty = editing !== null && !isDeepEqual(form, formBaseline);

  const input = (): QaDataSourceInput => ({
    name: form.name.trim(),
    dialect: form.dialect,
    host: form.host.trim(),
    port: Number(form.port) || 3306,
    database: form.database.trim(),
    username: form.username.trim(),
    ...(form.password ? { password: form.password } : {}),
    ssl: form.ssl,
    charset: form.charset.trim(),
    connect_timeout_ms: Number(form.connect_timeout_ms) || 5000,
    statement_timeout_ms: Number(form.statement_timeout_ms) || 30000,
    max_rows: Number(form.max_rows) || 1000,
  });

  const save = async () => {
    if (!envId) return;
    if (!form.name.trim() || !form.host.trim() || !form.database.trim()) {
      setSaveError(t("qa.settings.dsRequired"));
      return;
    }
    setSaving(true);
    setSaveError(null);
    try {
      if (editing === "new") {
        await createQaEnvironmentDataSource(envId, input());
      } else if (editing) {
        await updateQaEnvironmentDataSource(envId, editing.id, input());
      }
      toast.success(t("qa.common.saved"));
      setEditing(null);
      void load();
    } catch (error: any) {
      setSaveError(error?.message || String(error));
    } finally {
      setSaving(false);
    }
  };

  const test = async () => {
    if (!envId) return;
    try {
      const result = await testQaEnvironmentDataSource(envId, {
        ...input(),
        ...(editing && editing !== "new" ? { id: editing.id } : {}),
      } as any);
      setTestResult(result);
      setSaveError(null);
    } catch (error: any) {
      setSaveError(error?.message || String(error));
    }
  };

  const remove = async (item: QaEnvironmentDataSource) => {
    if (!envId) return;
    const ok = await confirm({
      title: t("qa.settings.deleteDsTitle", { name: item.name }),
      description: t("qa.settings.deleteDsDesc", { name: item.name }),
      confirmText: t("qa.common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await deleteQaEnvironmentDataSource(envId, item.id);
      toast.success(t("qa.common.saved"));
      void load();
    } catch (error: any) {
      setLoadError(error?.message || String(error));
    }
  };

  const columns: DataTableColumn<QaEnvironmentDataSource>[] = [
    {
      title: t("qa.common.name"),
      dataIndex: "name",
      render: (value, row) => (
        <span className="flex items-center gap-2">
          <Database className="size-3.5 text-muted-foreground" />
          <span className="truncate font-medium">{value}</span>
          <Badge tone="neutral">{row.dialect}</Badge>
        </span>
      ),
    },
    {
      title: t("qa.settings.dsHost"),
      dataIndex: "host",
      render: (value, row) => (
        <span className="font-mono text-[0.6875rem] text-muted-foreground">
          {value}:{row.port}/{row.database}
        </span>
      ),
    },
    {
      title: t("qa.settings.dsUser"),
      dataIndex: "username",
      width: 140,
      render: (value, row) => (
        <span className="flex items-center gap-1 text-[0.75rem]">
          {value}
          {row.password_set ? <KeyRound className="size-3 text-success" /> : null}
        </span>
      ),
    },
    {
      title: t("qa.common.actions"),
      width: 130,
      render: (_, row) => (
        <div className="flex items-center gap-1">
          <Button size="sm" variant="ghost" onClick={() => openEditor(row)}>
            <Pencil className="size-3.5" />
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="text-destructive"
            onClick={() => void remove(row)}
          >
            <Trash2 className="size-3.5" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="text-[0.75rem] text-muted-foreground">
          {t("qa.playground.environment")}
        </span>
        <SearchSelect
          value={envId}
          onChange={(value) => setEnvId(value == null ? null : String(value))}
          options={envs.map((env) => ({ value: env.id, label: env.name }))}
          placeholder={t("qa.playground.noEnv")}
          className="w-[220px]"
        />
        <div className="ml-auto flex gap-2">
          <Button size="sm" variant="outline" onClick={() => void load()}>
            <RefreshCw className="size-3.5" />
            {t("qa.common.refresh")}
          </Button>
          <Button size="sm" disabled={!envId} onClick={() => openEditor("new")}>
            <Plus className="size-3.5" />
            {t("qa.settings.newDataSource")}
          </Button>
        </div>
      </div>
      {envsError ? (
        <div className="mb-3">
          <InlineError message={envsError} />
        </div>
      ) : null}
      {loadError ? (
        <div className="mb-3">
          <ErrorHint error={loadError} errorStatus={loadErrorStatus} onRetry={() => void load()} />
        </div>
      ) : null}
      {unsupported ? (
        <Unsupported hint={t("qa.settings.dsUnsupported")} />
      ) : (
        <DataTable<QaEnvironmentDataSource>
          rowKey="id"
          dataSource={items}
          columns={columns}
          loading={loading}
          emptyText={<EmptyState title={t("qa.settings.dsEmpty")} />}
        />
      )}

      <CenterMorphModal
        open={editing !== null}
        dirty={dsDirty}
        onOpenChange={(open) => {
          if (!open) setEditing(null);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={t("qa.settings.newDataSource")}
          className="max-w-[640px]"
        >
          <form
            className="p-6"
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            <h2 className="m-0 text-lg font-semibold text-foreground">
              {editing === "new" ? t("qa.settings.newDataSource") : t("qa.settings.editDataSource")}
            </h2>
            <div className="mt-5 grid gap-3 md:grid-cols-2">
              <Input
                label={t("qa.common.name")}
                value={form.name}
                onChange={(value) => setForm((prev) => ({ ...prev, name: value }))}
                autoFocus
              />
              <div className="flex flex-col gap-1.5">
                <label
                  htmlFor="qa-ds-dialect"
                  className="px-1 text-sm font-medium text-foreground"
                >
                  {t("qa.settings.dsDialect")}
                </label>
                <SearchSelect
                  id="qa-ds-dialect"
                  value={form.dialect}
                  onChange={(v) => {
                    const dialect = (v == null || v === "" ? "mysql" : String(v)) as QaDataSourceDialect;
                    setForm((prev) => ({
                      ...prev,
                      dialect,
                      port: dialect === "postgres" ? "5432" : "3306",
                      charset: dialect === "postgres" ? "utf8" : "utf8mb4",
                    }));
                  }}
                  options={[
                    { value: "mysql", label: "MySQL" },
                    { value: "oceanbase", label: "OceanBase" },
                    { value: "postgres", label: "PostgreSQL" },
                  ]}
                  placeholder={t("qa.settings.dsDialect")}
                  searchPlaceholder={t("common.search")}
                  className={selectCls}
                />
              </div>
              <Input
                label={t("qa.settings.dsHost")}
                value={form.host}
                onChange={(value) => setForm((prev) => ({ ...prev, host: value }))}
              />
              <Input
                label={t("qa.settings.dsPort")}
                value={form.port}
                onChange={(value) => setForm((prev) => ({ ...prev, port: value }))}
                type="number"
              />
              <Input
                label={t("qa.settings.dsDatabase")}
                value={form.database}
                onChange={(value) => setForm((prev) => ({ ...prev, database: value }))}
              />
              <Input
                label={t("qa.settings.dsUser")}
                value={form.username}
                onChange={(value) => setForm((prev) => ({ ...prev, username: value }))}
              />
              <Input
                label={t("qa.settings.dsPassword")}
                value={form.password}
                onChange={(value) => setForm((prev) => ({ ...prev, password: value }))}
                placeholder={
                  editing && editing !== "new" && editing.password_set
                    ? t("qa.settings.secretSet")
                    : ""
                }
                type="password"
              />
              <Input
                label={t("qa.settings.dsCharset")}
                value={form.charset}
                onChange={(value) => setForm((prev) => ({ ...prev, charset: value }))}
              />
              <Input
                label={t("qa.settings.dsConnectTimeout")}
                value={form.connect_timeout_ms}
                onChange={(value) => setForm((prev) => ({ ...prev, connect_timeout_ms: value }))}
                type="number"
              />
              <Input
                label={t("qa.settings.dsStatementTimeout")}
                value={form.statement_timeout_ms}
                onChange={(value) =>
                  setForm((prev) => ({ ...prev, statement_timeout_ms: value }))
                }
                type="number"
              />
              <Input
                label={t("qa.settings.dsMaxRows")}
                value={form.max_rows}
                onChange={(value) => setForm((prev) => ({ ...prev, max_rows: value }))}
                type="number"
              />
              <div className="flex items-end pb-1">
                <Switch
                  checked={form.ssl}
                  onCheckedChange={(checked) => setForm((prev) => ({ ...prev, ssl: checked }))}
                  label="SSL"
                />
              </div>
            </div>
            {testResult ? (
              <div className="mt-3 flex items-center gap-2 rounded-lg border border-border bg-muted/30 px-3 py-2 text-[0.75rem]">
                <Badge tone={testResult.ok ? "success" : "danger"}>
                  {testResult.ok ? "OK" : "FAIL"}
                </Badge>
                <span className="min-w-0 flex-1 truncate">
                  {testResult.message || testResult.server_version || "—"}
                </span>
                {testResult.latency_ms != null ? (
                  <span className="font-mono text-muted-foreground">
                    {testResult.latency_ms}ms
                  </span>
                ) : null}
              </div>
            ) : null}
            {saveError ? <InlineError className="mt-4" message={saveError} /> : null}
            <div className="mt-6 flex justify-end gap-2">
              <CenterMorphModalClose>
                <Button type="button" size="sm" variant="outline">
                  {t("common.cancel")}
                </Button>
              </CenterMorphModalClose>
              <Button type="button" size="sm" variant="outline" onClick={() => void test()}>
                <Wand2 className="size-3.5" />
                {t("qa.settings.testConnection")}
              </Button>
              <Button type="submit" size="sm" disabled={saving}>
                {t("qa.common.save")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>
    </>
  );
}

/* ------------------------------------------------------------------ 文件 */

const fileSize = (size: number) => {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
};

function FileTab({ projectId }: { projectId: number }) {
  const { t } = useTranslation();
  const [envs, setEnvs] = useState<QaEnv[]>([]);
  const [envId, setEnvId] = useState<string | null>(null);
  const [items, setItems] = useState<QaProjectFile[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(false);
  const [unsupported, setUnsupported] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadKey, setUploadKey] = useState("");
  const [uploadDesc, setUploadDesc] = useState("");
  const [uploadReplace, setUploadReplace] = useState(false);
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [envsError, setEnvsError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadErrorStatus, setLoadErrorStatus] = useState<number | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const pageSize = 20;

  useEffect(() => {
    setEnvsError(null);
    listQaEnvironments(projectId)
      .then((list) => {
        setEnvs(list);
        setEnvId((list.find((item) => item.is_default) ?? list[0])?.id ?? null);
      })
      .catch((error: any) => setEnvsError(error?.message || String(error)));
  }, [projectId]);

  const load = async () => {
    if (!envId) {
      setItems([]);
      setTotal(0);
      return;
    }
    setLoading(true);
    setLoadError(null);
    setLoadErrorStatus(null);
    try {
      const result = await listQaEnvironmentFiles(envId, {
        limit: pageSize,
        offset: (page - 1) * pageSize,
      });
      setItems(result.items);
      setTotal(result.total);
      setUnsupported(false);
    } catch (error: any) {
      if (is404(error)) {
        setUnsupported(true);
        setItems([]);
        setTotal(0);
      } else {
        setLoadError(error?.message || String(error));
        setLoadErrorStatus(error instanceof QaError ? error.status : null);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [envId, page]);

  const openUpload = () => {
    setUploadKey("");
    setUploadDesc("");
    setUploadReplace(false);
    setUploadFile(null);
    setUploadError(null);
    setUploadOpen(true);
  };

  const doUpload = async () => {
    if (!envId || !uploadFile || !uploadKey.trim()) {
      setUploadError(t("qa.settings.fileRequired"));
      return;
    }
    setUploading(true);
    setUploadError(null);
    try {
      await uploadQaEnvironmentFile(envId, {
        key: uploadKey.trim(),
        file: uploadFile,
        description: uploadDesc.trim() || undefined,
        replace: uploadReplace,
      });
      toast.success(t("qa.common.saved"));
      setUploadOpen(false);
      setPage(1);
      void load();
    } catch (error: any) {
      setUploadError(error?.message || String(error));
    } finally {
      setUploading(false);
    }
  };

  const remove = async (file: QaProjectFile) => {
    if (!envId) return;
    const ok = await confirm({
      title: t("qa.settings.deleteFileTitle", { name: file.original_name }),
      description: t("qa.settings.deleteFileDesc", { name: file.original_name }),
      confirmText: t("qa.common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await deleteQaEnvironmentFile(envId, file.id);
      toast.success(t("qa.common.saved"));
      void load();
    } catch (error: any) {
      setLoadError(error?.message || String(error));
    }
  };

  const columns: DataTableColumn<QaProjectFile>[] = [
    {
      title: t("qa.settings.fileName"),
      dataIndex: "original_name",
      render: (value, row) => (
        <span className="flex min-w-0 items-center gap-2">
          <FileUp className="size-3.5 shrink-0 text-muted-foreground" />
          <span className="truncate font-medium">{value}</span>
          <span className="shrink-0 font-mono text-[0.6875rem] text-muted-foreground">
            {row.key}
          </span>
        </span>
      ),
    },
    {
      title: t("qa.settings.fileSize"),
      dataIndex: "size",
      width: 100,
      render: (value) => <span className="font-mono text-[0.6875rem]">{fileSize(value)}</span>,
    },
    {
      title: t("qa.common.description"),
      dataIndex: "description",
      render: (value) => (
        <span className="truncate text-[0.75rem] text-muted-foreground">{value || "—"}</span>
      ),
    },
    {
      title: t("qa.settings.uploadedBy"),
      width: 180,
      render: (_, row) => (
        <span className="text-[0.6875rem] text-muted-foreground">
          {row.created_by_name || "—"} · <span title={timeTitle(row.created_at)}>{fmtTime(row.created_at)}</span>
        </span>
      ),
    },
    {
      title: t("qa.common.actions"),
      width: 110,
      render: (_, row) => (
        <div className="flex items-center gap-1">
          <Button
            size="sm"
            variant="ghost"
            onClick={() => envId && void downloadQaEnvironmentFile(envId, row)}
          >
            <Download className="size-3.5" />
          </Button>
          {row.can_delete ? (
            <Button
              size="sm"
              variant="ghost"
              className="text-destructive"
              onClick={() => void remove(row)}
            >
              <Trash2 className="size-3.5" />
            </Button>
          ) : null}
        </div>
      ),
    },
  ];

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="text-[0.75rem] text-muted-foreground">
          {t("qa.playground.environment")}
        </span>
        <SearchSelect
          value={envId}
          onChange={(value) => {
            setPage(1);
            setEnvId(value == null ? null : String(value));
          }}
          options={envs.map((env) => ({ value: env.id, label: env.name }))}
          placeholder={t("qa.playground.noEnv")}
          className="w-[220px]"
        />
        <div className="ml-auto flex gap-2">
          <Button size="sm" variant="outline" onClick={() => void load()}>
            <RefreshCw className="size-3.5" />
            {t("qa.common.refresh")}
          </Button>
          <Button size="sm" disabled={!envId} onClick={openUpload}>
            <Upload className="size-3.5" />
            {t("qa.settings.upload")}
          </Button>
        </div>
      </div>
      {envsError ? (
        <div className="mb-3">
          <InlineError message={envsError} />
        </div>
      ) : null}
      {loadError ? (
        <div className="mb-3">
          <ErrorHint error={loadError} errorStatus={loadErrorStatus} onRetry={() => void load()} />
        </div>
      ) : null}
      {unsupported ? (
        <Unsupported hint={t("qa.settings.fileUnsupported")} />
      ) : (
        <DataTable<QaProjectFile>
          rowKey="id"
          dataSource={items}
          columns={columns}
          loading={loading}
          emptyText={<EmptyState title={t("qa.settings.fileEmpty")} />}
          serverPagination={{
            page,
            total,
            pageSize,
            onPageChange: setPage,
          }}
        />
      )}

      <CenterMorphModal
        open={uploadOpen}
        dirty={uploadKey !== "" || uploadDesc !== "" || uploadReplace || uploadFile !== null}
        onOpenChange={setUploadOpen}
      >
        <CenterMorphModalContent ariaLabel={t("qa.settings.upload")} className="max-w-[520px]">
          <form
            className="p-6"
            onSubmit={(e) => {
              e.preventDefault();
              void doUpload();
            }}
          >
            <h2 className="m-0 text-lg font-semibold text-foreground">
              {t("qa.settings.upload")}
            </h2>
            <div className="mt-5 flex flex-col gap-4">
              <div className="flex flex-col gap-1.5">
                <span className="px-1 text-sm font-medium text-foreground">
                  {t("qa.settings.file")}
                </span>
                <input
                  ref={fileRef}
                  type="file"
                  onChange={(event) => {
                    const file = event.target.files?.[0] ?? null;
                    setUploadFile(file);
                    if (file && !uploadKey) {
                      setUploadKey(
                        file.name.replace(/\.[^.]+$/, "").replace(/[^\w.-]+/g, "-"),
                      );
                    }
                  }}
                  className="text-sm text-muted-foreground file:mr-3 file:rounded-lg file:border file:border-border file:bg-card file:px-3 file:py-1.5 file:text-sm file:text-foreground"
                />
              </div>
              <Input
                label={t("qa.settings.fileKey")}
                value={uploadKey}
                onChange={setUploadKey}
                placeholder="fixtures/logo.png"
              />
              <Input
                label={t("qa.common.description")}
                value={uploadDesc}
                onChange={setUploadDesc}
              />
              <Switch
                checked={uploadReplace}
                onCheckedChange={setUploadReplace}
                label={t("qa.settings.replace")}
              />
            </div>
            {uploadError ? <InlineError className="mt-4" message={uploadError} /> : null}
            <div className="mt-6 flex justify-end gap-2">
              <CenterMorphModalClose>
                <Button type="button" size="sm" variant="outline">
                  {t("common.cancel")}
                </Button>
              </CenterMorphModalClose>
              <Button type="submit" size="sm" disabled={uploading}>
                {t("qa.settings.upload")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>
    </>
  );
}

/* ------------------------------------------------------------------ OpenAPI */

function OpenApiTab({ projectId }: { projectId: number }) {
  const { t } = useTranslation();
  const [spec, setSpec] = useState("");
  const [preview, setPreview] = useState<QaOpenApiPreview | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [featureId, setFeatureId] = useState("");
  const [negative, setNegative] = useState(false);
  const [loading, setLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  const [changes, setChanges] = useState<string[]>([]);
  const [actionError, setActionError] = useState<string | null>(null);

  const doPreview = async () => {
    if (!spec.trim()) return;
    setLoading(true);
    setResult(null);
    setActionError(null);
    try {
      const next = await previewQaOpenApi(projectId, spec);
      setPreview(next);
      setSelected(
        next.operations.filter((item) => !item.existing).map((item) => item.id),
      );
    } catch (error: any) {
      setActionError(
        is404(error) ? t("qa.settings.openApiUnsupported") : error?.message || String(error),
      );
    } finally {
      setLoading(false);
    }
  };

  const doImport = async () => {
    if (!preview || selected.length === 0) return;
    const existingOps = preview.operations.filter(
      (op) => selected.includes(op.id) && op.existing,
    );
    if (existingOps.length > 0) {
      const ok = await confirm({
        title: t("qa.settings.openApiOverwriteTitle", { n: existingOps.length, count: existingOps.length }),
        description: t("qa.settings.openApiOverwriteDesc", {
          paths: existingOps.map((op) => `${op.method} ${op.path}`).join("、"),
        }),
        confirmText: t("qa.settings.import"),
        danger: true,
      });
      if (!ok) return;
    }
    setImporting(true);
    setActionError(null);
    try {
      const r = await importQaOpenApi(
        projectId,
        spec,
        selected,
        featureId.trim() || null,
        negative,
      );
      setResult(
        t("qa.settings.importDone", {
          created: r.cases_created,
          updated: r.cases_updated,
          skipped: r.cases_skipped,
        }),
      );
      setChanges(
        r.changes?.length
          ? r.changes
          : preview.operations
              .filter((op) => selected.includes(op.id))
              .flatMap((op) =>
                (op.changes || []).map((c) => `${op.method} ${op.path}: ${c}`),
              ),
      );
      toast.success(t("qa.settings.importDoneShort"));
    } catch (error: any) {
      setActionError(error?.message || String(error));
    } finally {
      setImporting(false);
    }
  };

  const columns: DataTableColumn<QaOpenApiPreview["operations"][number]>[] = useMemo(
    () => [
      {
        title: "",
        width: 44,
        render: (_, row) => (
          <Checkbox
            checked={selected.includes(row.id)}
            onCheckedChange={(checked) =>
              setSelected((prev) =>
                checked ? [...prev, row.id] : prev.filter((id) => id !== row.id),
              )
            }
          />
        ),
      },
      {
        title: t("qa.settings.apiMethod"),
        dataIndex: "method",
        width: 90,
        render: (value) => (
          <Badge tone={value === "GET" ? "info" : value === "DELETE" ? "danger" : "success"}>
            {value}
          </Badge>
        ),
      },
      {
        title: t("qa.settings.apiPath"),
        dataIndex: "path",
        render: (value) => <span className="font-mono text-[0.75rem]">{value}</span>,
      },
      {
        title: t("qa.common.description"),
        dataIndex: "summary",
        render: (value) => (
          <span className="truncate text-[0.75rem] text-muted-foreground">{value || "—"}</span>
        ),
      },
      {
        title: t("qa.settings.apiFeature"),
        dataIndex: "feature",
        width: 160,
        render: (value) => <span className="truncate text-[0.75rem]">{value}</span>,
      },
      {
        title: t("qa.common.status"),
        width: 90,
        render: (_, row) =>
          row.existing ? (
            <Badge tone="warning">{t("qa.settings.apiExisting")}</Badge>
          ) : (
            <Badge tone="success">{t("qa.settings.apiNew")}</Badge>
          ),
      },
    ],
    [selected, t],
  );

  return (
    <>
      <div className="rounded-xl border border-border bg-card p-4">
        <Textarea
          label={t("qa.settings.openApiSpec")}
          value={spec}
          onChange={setSpec}
          rows={10}
          placeholder={t("qa.settings.openApiPlaceholder")}
        />
        {actionError ? <InlineError className="mt-3" message={actionError} /> : null}
        <div className="mt-3 flex justify-end">
          <Button size="sm" variant="outline" disabled={loading || !spec.trim()} onClick={() => void doPreview()}>
            <Wand2 className="size-3.5" />
            {t("qa.settings.preview")}
          </Button>
        </div>
      </div>

      {preview ? (
        <div className="mt-4">
          <div className="mb-2 flex flex-wrap items-center gap-3 text-[0.75rem] text-muted-foreground">
            <span className="font-medium text-foreground">
              {preview.title} {preview.version ? `v${preview.version}` : ""}
            </span>
            <span>{t("qa.settings.apiTotal", { n: preview.total })}</span>
            <span>{t("qa.settings.apiExistingCount", { n: preview.existing })}</span>
            <span>{t("qa.settings.apiSelected", { n: selected.length })}</span>
          </div>
          <DataTable
            rowKey="id"
            dataSource={preview.operations}
            columns={columns}
            emptyText={<EmptyState title={t("qa.settings.apiEmpty")} />}
          />
          <div className="mt-3 flex flex-wrap items-end gap-3 rounded-xl border border-border bg-card p-3">
            <Input
              label={t("qa.settings.apiFeatureId")}
              value={featureId}
              onChange={setFeatureId}
              placeholder={t("qa.settings.apiFeatureIdPlaceholder")}
              className="w-[260px]"
            />
            <div className="pb-1">
              <Switch
                checked={negative}
                onCheckedChange={setNegative}
                label={t("qa.settings.apiNegative")}
              />
            </div>
            <div className="ml-auto">
              <Button size="sm" disabled={importing || selected.length === 0} onClick={() => void doImport()}>
                {t("qa.settings.import")}
              </Button>
            </div>
          </div>
          {result ? (
            <p className="mt-2 text-[0.75rem] text-success">{result}</p>
          ) : null}
          {result && changes.length > 0 ? (
            <div className="mt-2 rounded-lg border border-border bg-muted/30 px-3 py-2 text-[0.75rem]">
              <div className="mb-1 font-medium text-foreground">
                {t("qa.settings.importChanges")}
              </div>
              <ul className="m-0 list-disc space-y-0.5 pl-5 text-muted-foreground">
                {changes.map((c, i) => (
                  <li key={i} className="break-words font-mono">
                    {c}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
    </>
  );
}
