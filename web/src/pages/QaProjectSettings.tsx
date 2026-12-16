import { useEffect, useMemo, useRef, useState } from "react";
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
  type QaVarInput,
} from "../qa";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/motion/tabs";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge from "../ui/Badge";
import SearchSelect from "../ui/SearchSelect";
import Textarea from "../ui/Textarea";
import { Input } from "../components/motion/input";
import { Switch } from "../components/motion/switch";
import { Checkbox } from "../components/motion/checkbox";
import { Button } from "../components/motion/button/index";
import { Drawer } from "../components/motion/drawer";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
import { toast } from "../ui/toast";
import { confirm } from "../ui/confirm";

const selectCls =
  "h-9 rounded-lg border border-border bg-card px-2 text-sm outline-none focus-visible:border-primary";

const text = (value: unknown) => (value == null ? "" : String(value));
const when = (v: string | null | undefined) =>
  v ? v.slice(0, 19).replace("T", " ") : "—";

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
  const [tab, setTab] = useState("model");

  return (
    <Page title={t("qa.settings.title")} desc={t("qa.settings.desc")}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="text-[12px] text-muted-foreground">{t("qa.flows.project")}</span>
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
  const [form, setForm] = useState({
    model_name: "",
    model_family: "",
    base_url: "",
    init_config_json: "",
    api_key: "",
    token_quota: "",
  });
  const [reasoning, setReasoning] = useState(false);

  const load = async () => {
    setLoading(true);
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
      setReasoning(next.reasoning_enabled === true);
    } catch (error: any) {
      if (is404(error)) setUnsupported(true);
      else toast.error(error.message);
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
    try {
      const next = await saveQaProjectModelConfig(projectId, {
        model_name: form.model_name || null,
        model_family: form.model_family || null,
        base_url: form.base_url || null,
        init_config_json: form.init_config_json || null,
        reasoning_enabled: reasoning,
        token_quota: form.token_quota ? Number(form.token_quota) : null,
        ...(form.api_key ? { api_key: form.api_key } : {}),
        ...extra,
      } as any);
      setConfig(next);
      setForm((prev) => ({ ...prev, api_key: "" }));
      toast.success(t("qa.common.saved"));
    } catch (error: any) {
      toast.error(error.message);
    } finally {
      setSaving(false);
    }
  };

  const test = async () => {
    setTesting(true);
    try {
      const result = await testQaProjectModelConfig(projectId, {
        model_name: form.model_name || null,
        base_url: form.base_url || null,
        ...(form.api_key ? { api_key: form.api_key } : {}),
      });
      if (result.ok) {
        toast.success(`${result.message} · ${result.latency_ms}ms`);
      } else {
        toast.error(result.message);
      }
    } catch (error: any) {
      toast.error(error.message);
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
          <div className="flex items-end pb-1">
            <Switch
              checked={reasoning}
              onCheckedChange={setReasoning}
              label={t("qa.settings.reasoning")}
            />
          </div>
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
        <div className="mt-4 flex flex-wrap justify-end gap-2">
          {config?.api_key_set ? (
            <Button
              size="sm"
              variant="outline"
              className="text-destructive"
              onClick={() => void save({ clear_api_key: true })}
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
        <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-2 text-[12px]">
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
              <div className="mt-1 text-[11px] text-muted-foreground">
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

type VarRow = {
  key: string;
  value: string;
  is_secret: boolean;
  description: string;
  value_set: boolean;
};

function EnvTab({ projectId }: { projectId: number }) {
  const { t } = useTranslation();
  const [envs, setEnvs] = useState<QaEnv[]>([]);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<QaEnv | "new" | null>(null);
  const [form, setForm] = useState({ name: "", base_url: "" });
  const [saving, setSaving] = useState(false);
  const [probe, setProbe] = useState<Record<string, string>>({});
  const [varsEnv, setVarsEnv] = useState<QaEnv | null>(null);
  const [rows, setRows] = useState<VarRow[]>([]);

  const load = async () => {
    setLoading(true);
    try {
      setEnvs(await listQaEnvironments(projectId));
    } catch (error: any) {
      toast.error(error.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const openEditor = (env: QaEnv | "new") => {
    setEditing(env);
    setForm(
      env === "new"
        ? { name: "", base_url: "" }
        : { name: env.name, base_url: env.base_url ?? "" },
    );
  };

  const save = async () => {
    if (!form.name.trim()) {
      toast.error(t("qa.settings.nameRequired"));
      return;
    }
    setSaving(true);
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
      toast.error(error.message);
    } finally {
      setSaving(false);
    }
  };

  const remove = async (env: QaEnv) => {
    const ok = await confirm({
      title: t("qa.settings.deleteEnvTitle"),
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
      toast.error(error.message);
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
    setVarsEnv(env);
    setRows(
      env.variables.map((item) => ({
        key: item.key,
        value: "",
        is_secret: item.is_secret,
        description: item.description ?? "",
        value_set: item.value_set,
      })),
    );
  };

  const saveVars = async () => {
    if (!varsEnv) return;
    const payload: QaVarInput[] = rows
      .filter((row) => row.key.trim())
      .map((row) => ({
        key: row.key.trim(),
        ...(row.value ? { value: row.value } : {}),
        is_secret: row.is_secret,
        description: row.description.trim() || null,
      }));
    try {
      const next = await setQaEnvironmentVariables(varsEnv.id, payload);
      toast.success(t("qa.common.saved"));
      setVarsEnv(null);
      setEnvs((prev) => prev.map((env) => (env.id === next.id ? next : env)));
    } catch (error: any) {
      toast.error(error.message);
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
            <span className="font-mono text-[11px] text-muted-foreground">{row.code}</span>
          ) : null}
        </span>
      ),
    },
    {
      title: t("qa.settings.baseUrl"),
      dataIndex: "base_url",
      render: (value) => (
        <span className="truncate font-mono text-[11px] text-muted-foreground">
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
        <span className="truncate text-[11px] text-muted-foreground">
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
      <DataTable<QaEnv>
        rowKey="id"
        dataSource={envs}
        columns={columns}
        loading={loading}
        emptyText={t("common.noData")}
      />

      <CenterMorphModal
        open={editing !== null}
        onOpenChange={(open) => {
          if (!open) setEditing(null);
        }}
      >
        <CenterMorphModalContent ariaLabel={t("qa.settings.newEnv")} className="max-w-[520px]">
          <div className="p-6">
            <h2 className="m-0 text-lg font-semibold text-foreground">
              {editing === "new" ? t("qa.settings.newEnv") : t("qa.settings.editEnv")}
            </h2>
            <div className="mt-5 flex flex-col gap-4">
              <Input
                label={t("qa.common.name")}
                value={form.name}
                onChange={(value) => setForm((prev) => ({ ...prev, name: value }))}
                placeholder="staging"
              />
              <Input
                label={t("qa.settings.baseUrl")}
                value={form.base_url}
                onChange={(value) => setForm((prev) => ({ ...prev, base_url: value }))}
                placeholder="https://staging.example.com"
              />
              <p className="text-[11px] text-muted-foreground">
                {t("qa.settings.envCompatHint")}
              </p>
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <Button size="sm" variant="outline" onClick={() => setEditing(null)}>
                {t("common.cancel")}
              </Button>
              <Button size="sm" disabled={saving} onClick={() => void save()}>
                {t("qa.common.save")}
              </Button>
            </div>
          </div>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <Drawer
        open={varsEnv !== null}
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
            <Button size="sm" variant="ghost" onClick={() => setVarsEnv(null)}>
              {t("qa.common.close")}
            </Button>
          </div>
          <div className="flex-1 overflow-y-auto px-5 py-4">
            <p className="mb-3 text-[12px] text-muted-foreground">
              {t("qa.settings.varsHint")}
            </p>
            <div className="flex flex-col gap-2">
              {rows.map((row, index) => (
                <div
                  key={index}
                  className="grid gap-2 rounded-lg border border-border bg-card p-3 md:grid-cols-[1fr_1fr_auto_auto]"
                >
                  <Input
                    value={row.key}
                    onChange={(value) =>
                      setRows((prev) =>
                        prev.map((item, i) => (i === index ? { ...item, key: value } : item)),
                      )
                    }
                    placeholder={t("qa.settings.varKey")}
                  />
                  <Input
                    value={row.value}
                    onChange={(value) =>
                      setRows((prev) =>
                        prev.map((item, i) => (i === index ? { ...item, value } : item)),
                      )
                    }
                    placeholder={
                      row.value_set ? t("qa.settings.secretSet") : t("qa.settings.varValue")
                    }
                    type={row.is_secret ? "password" : "text"}
                  />
                  <div className="flex items-center">
                    <Switch
                      checked={row.is_secret}
                      onCheckedChange={(checked) =>
                        setRows((prev) =>
                          prev.map((item, i) =>
                            i === index ? { ...item, is_secret: checked } : item,
                          ),
                        )
                      }
                      label={t("qa.settings.secret")}
                    />
                  </div>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="text-destructive"
                    onClick={() => setRows((prev) => prev.filter((_, i) => i !== index))}
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                  <div className="md:col-span-4">
                    <Input
                      value={row.description}
                      onChange={(value) =>
                        setRows((prev) =>
                          prev.map((item, i) =>
                            i === index ? { ...item, description: value } : item,
                          ),
                        )
                      }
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
              onClick={() =>
                setRows((prev) => [
                  ...prev,
                  { key: "", value: "", is_secret: false, description: "", value_set: false },
                ])
              }
            >
              <Plus className="size-3.5" />
              {t("qa.settings.addVar")}
            </Button>
          </div>
          <div className="flex justify-end gap-2 border-t border-border px-5 py-3">
            <Button size="sm" variant="outline" onClick={() => setVarsEnv(null)}>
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
  const [saving, setSaving] = useState(false);
  const [testResult, setTestResult] = useState<QaDataSourceTestResult | null>(null);

  useEffect(() => {
    listQaEnvironments(projectId)
      .then((list) => {
        setEnvs(list);
        setEnvId((list.find((item) => item.is_default) ?? list[0])?.id ?? null);
      })
      .catch((error: any) => toast.error(error.message));
  }, [projectId]);

  const load = async () => {
    if (!envId) {
      setItems([]);
      return;
    }
    setLoading(true);
    try {
      setItems(await listQaEnvironmentDataSources(envId));
      setUnsupported(false);
    } catch (error: any) {
      if (is404(error)) {
        setUnsupported(true);
        setItems([]);
      } else {
        toast.error(error.message);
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
    setTestResult(null);
    setEditing(item);
    setForm(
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
          },
    );
  };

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
      toast.error(t("qa.settings.dsRequired"));
      return;
    }
    setSaving(true);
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
      toast.error(error.message);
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
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const remove = async (item: QaEnvironmentDataSource) => {
    if (!envId) return;
    const ok = await confirm({
      title: t("qa.settings.deleteDsTitle"),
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
      toast.error(error.message);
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
        <span className="font-mono text-[11px] text-muted-foreground">
          {value}:{row.port}/{row.database}
        </span>
      ),
    },
    {
      title: t("qa.settings.dsUser"),
      dataIndex: "username",
      width: 140,
      render: (value, row) => (
        <span className="flex items-center gap-1 text-[12px]">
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
        <span className="text-[12px] text-muted-foreground">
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
      {unsupported ? (
        <Unsupported hint={t("qa.settings.dsUnsupported")} />
      ) : (
        <DataTable<QaEnvironmentDataSource>
          rowKey="id"
          dataSource={items}
          columns={columns}
          loading={loading}
          emptyText={t("common.noData")}
        />
      )}

      <CenterMorphModal
        open={editing !== null}
        onOpenChange={(open) => {
          if (!open) setEditing(null);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={t("qa.settings.newDataSource")}
          className="max-w-[640px]"
        >
          <div className="p-6">
            <h2 className="m-0 text-lg font-semibold text-foreground">
              {editing === "new" ? t("qa.settings.newDataSource") : t("qa.settings.editDataSource")}
            </h2>
            <div className="mt-5 grid gap-3 md:grid-cols-2">
              <Input
                label={t("qa.common.name")}
                value={form.name}
                onChange={(value) => setForm((prev) => ({ ...prev, name: value }))}
              />
              <label className="flex flex-col gap-1.5">
                <span className="px-1 text-sm font-medium text-foreground">
                  {t("qa.settings.dsDialect")}
                </span>
                <select
                  value={form.dialect}
                  onChange={(event) =>
                    setForm((prev) => ({
                      ...prev,
                      dialect: event.target.value as QaDataSourceDialect,
                      port: event.target.value === "postgres" ? "5432" : "3306",
                      charset: event.target.value === "postgres" ? "utf8" : "utf8mb4",
                    }))
                  }
                  className={selectCls}
                >
                  <option value="mysql">MySQL</option>
                  <option value="oceanbase">OceanBase</option>
                  <option value="postgres">PostgreSQL</option>
                </select>
              </label>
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
              <div className="mt-3 flex items-center gap-2 rounded-lg border border-border bg-muted/30 px-3 py-2 text-[12px]">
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
            <div className="mt-6 flex justify-end gap-2">
              <Button size="sm" variant="outline" onClick={() => setEditing(null)}>
                {t("common.cancel")}
              </Button>
              <Button size="sm" variant="outline" onClick={() => void test()}>
                <Wand2 className="size-3.5" />
                {t("qa.settings.testConnection")}
              </Button>
              <Button size="sm" disabled={saving} onClick={() => void save()}>
                {t("qa.common.save")}
              </Button>
            </div>
          </div>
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
  const fileRef = useRef<HTMLInputElement>(null);
  const pageSize = 20;

  useEffect(() => {
    listQaEnvironments(projectId)
      .then((list) => {
        setEnvs(list);
        setEnvId((list.find((item) => item.is_default) ?? list[0])?.id ?? null);
      })
      .catch((error: any) => toast.error(error.message));
  }, [projectId]);

  const load = async () => {
    if (!envId) {
      setItems([]);
      setTotal(0);
      return;
    }
    setLoading(true);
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
        toast.error(error.message);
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
    setUploadOpen(true);
  };

  const doUpload = async () => {
    if (!envId || !uploadFile || !uploadKey.trim()) {
      toast.error(t("qa.settings.fileRequired"));
      return;
    }
    setUploading(true);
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
      toast.error(error.message);
    } finally {
      setUploading(false);
    }
  };

  const remove = async (file: QaProjectFile) => {
    if (!envId) return;
    const ok = await confirm({
      title: t("qa.settings.deleteFileTitle"),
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
      toast.error(error.message);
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
          <span className="shrink-0 font-mono text-[11px] text-muted-foreground">
            {row.key}
          </span>
        </span>
      ),
    },
    {
      title: t("qa.settings.fileSize"),
      dataIndex: "size",
      width: 100,
      render: (value) => <span className="font-mono text-[11px]">{fileSize(value)}</span>,
    },
    {
      title: t("qa.common.description"),
      dataIndex: "description",
      render: (value) => (
        <span className="truncate text-[12px] text-muted-foreground">{value || "—"}</span>
      ),
    },
    {
      title: t("qa.settings.uploadedBy"),
      width: 180,
      render: (_, row) => (
        <span className="text-[11px] text-muted-foreground">
          {row.created_by_name || "—"} · {when(row.created_at)}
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
        <span className="text-[12px] text-muted-foreground">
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
      {unsupported ? (
        <Unsupported hint={t("qa.settings.fileUnsupported")} />
      ) : (
        <DataTable<QaProjectFile>
          rowKey="id"
          dataSource={items}
          columns={columns}
          loading={loading}
          emptyText={t("common.noData")}
          serverPagination={{
            page,
            total,
            pageSize,
            onPageChange: setPage,
          }}
        />
      )}

      <CenterMorphModal open={uploadOpen} onOpenChange={setUploadOpen}>
        <CenterMorphModalContent ariaLabel={t("qa.settings.upload")} className="max-w-[520px]">
          <div className="p-6">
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
            <div className="mt-6 flex justify-end gap-2">
              <Button size="sm" variant="outline" onClick={() => setUploadOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button size="sm" disabled={uploading} onClick={() => void doUpload()}>
                {t("qa.settings.upload")}
              </Button>
            </div>
          </div>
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

  const doPreview = async () => {
    if (!spec.trim()) return;
    setLoading(true);
    setResult(null);
    try {
      const next = await previewQaOpenApi(projectId, spec);
      setPreview(next);
      setSelected(
        next.operations.filter((item) => !item.existing).map((item) => item.id),
      );
    } catch (error: any) {
      if (is404(error)) toast.error(t("qa.settings.openApiUnsupported"));
      else toast.error(error.message);
    } finally {
      setLoading(false);
    }
  };

  const doImport = async () => {
    if (!preview || selected.length === 0) return;
    setImporting(true);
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
      toast.success(t("qa.settings.importDoneShort"));
    } catch (error: any) {
      toast.error(error.message);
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
        render: (value) => <span className="font-mono text-[12px]">{value}</span>,
      },
      {
        title: t("qa.common.description"),
        dataIndex: "summary",
        render: (value) => (
          <span className="truncate text-[12px] text-muted-foreground">{value || "—"}</span>
        ),
      },
      {
        title: t("qa.settings.apiFeature"),
        dataIndex: "feature",
        width: 160,
        render: (value) => <span className="truncate text-[12px]">{value}</span>,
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
        <div className="mt-3 flex justify-end">
          <Button size="sm" variant="outline" disabled={loading || !spec.trim()} onClick={() => void doPreview()}>
            <Wand2 className="size-3.5" />
            {t("qa.settings.preview")}
          </Button>
        </div>
      </div>

      {preview ? (
        <div className="mt-4">
          <div className="mb-2 flex flex-wrap items-center gap-3 text-[12px] text-muted-foreground">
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
            emptyText={t("common.noData")}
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
            <p className="mt-2 text-[12px] text-success">{result}</p>
          ) : null}
        </div>
      ) : null}
    </>
  );
}
