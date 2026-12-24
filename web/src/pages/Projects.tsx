import { useCallback, useEffect, useState } from "react";
import { Pencil, Plus, Search, Settings2, Trash2, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { api, isAdmin } from "../api";
import ErrorState from "../ui/ErrorState";
import InlineError from "../ui/InlineError";
import EmptyState from "../ui/EmptyState";
import { qa, type QaEnv } from "../qa";
import Page from "../Page";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import MiniTable from "../ui/MiniTable";
import { toast } from "../ui/toast";
import { confirm } from "../ui/confirm";
import { Field, URL_PATTERN, useForm } from "../ui/form";
import { Input } from "../components/motion/input";
import { Button } from "../components/motion/button/index";
import {
  CenterMorphModal,
  CenterMorphModalClose,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
import { Drawer } from "../components/motion/drawer";
import { Switch } from "../components/motion/switch";
import {
  ENV_VAR_KEY_ERROR_KEYS,
  buildEnvVarPayload,
  emptyEnvVarRow,
  envVarsToRows,
  validateEnvVarKeys,
  type EnvVarKeyError,
  type EnvVarRow,
} from "../lib/envVars";
import type { TableColumn } from "../components/motion/table";
import { confirmDiscard, isDeepEqual } from "../lib/dirty";
import {
  MultiSelect,
  MultiSelectContent,
  MultiSelectEmpty,
  MultiSelectInput,
  MultiSelectItem,
  MultiSelectList,
  MultiSelectTrigger,
  MultiSelectValue,
} from "../components/motion/multi-select";

interface Project {
  id: number;
  name: string;
  code: string | null;
  octo_group_no: string | null;
  leader_person_ids: number[];
  group_ids: number[];
}

const empty = {
  name: "",
  code: "",
  octo_group_no: "",
  leader_person_ids: [] as number[],
};

/** 项目（顶层）：公司按项目分割团队，项目下挂多个研发组；项目群只放研发组负责人。 */
export default function Projects() {
  const { t } = useTranslation();
  const [rows, setRows] = useState<Project[]>([]);
  const [groups, setGroups] = useState<any[]>([]);
  const [people, setPeople] = useState<any[]>([]);
  const [editing, setEditing] = useState<Project | null>(null);
  const [keyword, setKeyword] = useState("");
  const form = useForm(empty);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [envSaving, setEnvSaving] = useState(false);
  const [envSaveError, setEnvSaveError] = useState<string | null>(null);
  const [varSaving, setVarSaving] = useState(false);
  const [varsSaveError, setVarsSaveError] = useState<string | null>(null);
  const [envsLoading, setEnvsLoading] = useState(false);
  const [envsError, setEnvsError] = useState<string | null>(null);

  // 项目环境：项目下所有系统共用一套环境（一份被测地址 + 一组变量）
  const [envProject, setEnvProject] = useState<Project | null>(null);
  const [envs, setEnvs] = useState<QaEnv[]>([]);
  const [envEditing, setEnvEditing] = useState<Partial<QaEnv> | null>(null);
  const envForm = useForm({ name: "", base_url: "" });
  const [varEnv, setVarEnv] = useState<QaEnv | null>(null);
  const [varRows, setVarRows] = useState<EnvVarRow[]>([]);
  const [varBaseline, setVarBaseline] = useState<{ rows: EnvVarRow[]; cleared: string[] }>({
    rows: [],
    cleared: [],
  });
  const [varErrors, setVarErrors] = useState<Record<string, EnvVarKeyError>>({});
  const [cleared, setCleared] = useState<string[]>([]);

  const load = useCallback(async () => {
    try {
      const [projects, groupList, peopleList] = await Promise.all([
        api<Project[]>("/api/projects"),
        api<any[]>("/api/groups"),
        api<any[]>("/api/people"),
      ]);
      setRows(projects);
      setGroups(groupList);
      setPeople(peopleList);
      setError(null);
    } catch (e: any) {
      setError(e?.message || t("common.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);
  useEffect(() => {
    load();
  }, [load]);

  const save = async () => {
    if (saving) return;
    setSaveError(null);
    if (!form.validate({ name: { required: true, message: t("common.required") } }))
      return;
    setSaving(true);
    try {
      if (editing?.id)
        await api(`/api/projects/${editing.id}`, {
          method: "PUT",
          body: JSON.stringify(form.values),
        });
      else
        await api("/api/projects", {
          method: "POST",
          body: JSON.stringify(form.values),
        });
      toast.success(t("common.saved"));
      setEditing(null);
      load();
    } catch (e: any) {
      setSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const remove = async (row: Project) => {
    const ok = await confirm({
      title: t("projects.deleteConfirm", { name: row.name }),
      description: t("projects.deleteDesc"),
      confirmText: t("common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await api(`/api/projects/${row.id}`, { method: "DELETE" });
      toast.success(t("common.deleted"));
      load();
    } catch (e: any) {
      toast.error(t("common.deleteFailed"), e.message);
    }
  };

  const loadEnvs = async (projectId: number) => {
    setEnvsLoading(true);
    setEnvsError(null);
    try {
      setEnvs(await qa<QaEnv[]>(`/api/projects/${projectId}/environments`));
    } catch (e: any) {
      setEnvsError(e?.message || t("common.loadFailed"));
    } finally {
      setEnvsLoading(false);
    }
  };

  const openEnvs = (project: Project) => {
    setEnvProject(project);
    setEnvs([]);
    setEnvsError(null);
    void loadEnvs(project.id);
  };

  const openEnv = (env?: QaEnv) => {
    if (!envProject) return;
    setEnvSaveError(null);
    setEnvEditing(env ?? { project_id: envProject.id });
    envForm.reset({ name: env?.name ?? "", base_url: env?.base_url ?? "" });
  };

  const saveEnv = async () => {
    if (!envProject || envSaving) return;
    if (
      !envForm.validate({
        name: { required: true, message: t("common.required") },
        base_url: { pattern: URL_PATTERN, message: t("profileModal.urlInvalid") },
      })
    )
      return;
    const body = { name: envForm.values.name, base_url: envForm.values.base_url || null };
    setEnvSaving(true);
    setEnvSaveError(null);
    try {
      if (envEditing?.id) {
        await qa(`/api/environments/${envEditing.id}`, {
          method: "PATCH",
          body: JSON.stringify(body),
        });
      } else {
        await qa(`/api/projects/${envProject.id}/environments`, {
          method: "POST",
          body: JSON.stringify(body),
        });
      }
      toast.success(t("common.saved"));
      setEnvEditing(null);
      void loadEnvs(envProject.id);
    } catch (e: any) {
      setEnvSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setEnvSaving(false);
    }
  };

  const removeEnv = async (env: QaEnv) => {
    const ok = await confirm({
      title: t("qa.env.deleteConfirm", { name: env.name }),
      confirmText: t("common.delete"),
      danger: true,
    });
    if (!ok || !envProject) return;
    try {
      await qa(`/api/environments/${env.id}`, { method: "DELETE" });
      toast.success(t("common.deleted"));
      void loadEnvs(envProject.id);
    } catch (e: any) {
      setEnvsError(e?.message || t("common.deleteFailed"));
    }
  };

  const openVars = (env: QaEnv) => {
    const rows = envVarsToRows(env.variables);
    setVarEnv(env);
    setVarRows(rows);
    setVarBaseline({ rows, cleared: [] });
    setVarErrors({});
    setCleared([]);
    setVarsSaveError(null);
  };

  const varDirty =
    !!varEnv &&
    (!isDeepEqual(varRows, varBaseline.rows) ||
      !isDeepEqual(cleared, varBaseline.cleared));

  const closeVars = async () => {
    if (varDirty && !(await confirmDiscard())) return;
    setVarEnv(null);
  };

  const saveVars = async () => {
    if (!varEnv || !envProject || varSaving) return;
    const errors = validateEnvVarKeys(varRows);
    setVarErrors(errors);
    if (Object.keys(errors).length > 0) return;
    setVarSaving(true);
    setVarsSaveError(null);
    try {
      await qa(`/api/environments/${varEnv.id}/variables`, {
        method: "PUT",
        body: JSON.stringify({ variables: buildEnvVarPayload(varRows, cleared) }),
      });
      toast.success(t("common.saved"));
      setVarEnv(null);
      void loadEnvs(envProject.id);
    } catch (e: any) {
      setVarsSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setVarSaving(false);
    }
  };

  const patchVar = (uid: string, patch: Partial<EnvVarRow>) =>
    setVarRows((rs) => rs.map((x) => (x.uid === uid ? { ...x, ...patch } : x)));

  const clearVarError = (uid: string) =>
    setVarErrors((prev) => {
      if (!(uid in prev)) return prev;
      const next = { ...prev };
      delete next[uid];
      return next;
    });

  const pname = (pid: number) => people.find((p) => p.id === pid)?.name || pid;
  const gnames = (ids: number[]) =>
    ids.length
      ? ids
          .map((id) => groups.find((g) => g.id === id)?.name || id)
          .join(t("projects.listSep"))
      : "—";
  const term = keyword.trim().toLowerCase();
  const shown = term
    ? rows.filter((r) =>
        [
          r.name,
          r.code,
          r.octo_group_no,
          ...r.leader_person_ids.map(pname),
          ...r.group_ids.map((id) => groups.find((g) => g.id === id)?.name),
        ].some((s) => String(s ?? "").toLowerCase().includes(term)),
      )
    : rows;

  const columns: DataTableColumn<Project>[] = [
    {
      title: t("projects.colName"),
      dataIndex: "name",
      sortable: true,
      render: (v) => <span className="font-medium text-foreground">{v}</span>,
    },
    {
      title: t("projects.colCode"),
      dataIndex: "code",
      width: 130,
      sortable: true,
      render: (v) =>
        v ? (
          <span className="inline-flex rounded-md bg-secondary px-1.5 py-0.5 font-mono text-[0.6875rem] text-foreground">
            {v}
          </span>
        ) : (
          <span className="text-muted-foreground">—</span>
        ),
    },
    {
      title: t("projects.colOcto"),
      dataIndex: "octo_group_no",
      width: 150,
      sortable: true,
      render: (v) =>
        v ? (
          <span className="font-mono text-[0.75rem]">{v}</span>
        ) : (
          <span className="text-muted-foreground">—</span>
        ),
    },
    {
      title: t("projects.colLeaders"),
      width: 200,
      render: (_, r) =>
        r.leader_person_ids.length
          ? r.leader_person_ids.map(pname).join(t("projects.listSep"))
          : "—",
    },
    {
      title: t("projects.colGroups"),
      render: (_, r) => gnames(r.group_ids),
    },
    {
      title: t("common.actions"),
      key: "actions",
      width: 160,
      render: (_, r) => (
        <div className="flex items-center gap-2 text-[0.75rem]">
          <button
            type="button"
            onClick={() => openEnvs(r)}
            className="inline-flex items-center gap-1 whitespace-nowrap text-primary hover:underline"
          >
            <Settings2 className="size-3.5" />
            {t("qa.env.title")}
          </button>
          {isAdmin() && (
            <>
              <button
                type="button"
                onClick={() => {
                  setSaveError(null);
                  form.reset({
                    name: r.name,
                    code: r.code ?? "",
                    octo_group_no: r.octo_group_no ?? "",
                    leader_person_ids: [...r.leader_person_ids],
                  });
                  setEditing(r);
                }}
                className="grid size-7 place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                aria-label={t("common.edit")}
              >
                <Pencil className="size-3.5" />
              </button>
              <button
                type="button"
                onClick={() => remove(r)}
                className="grid size-7 place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive"
                aria-label={t("common.delete")}
              >
                <Trash2 className="size-3.5" />
              </button>
            </>
          )}
        </div>
      ),
    },
  ];

  const envColumns: TableColumn<QaEnv>[] = [
    {
      key: "name",
      header: t("qa.common.name"),
      cell: (r) => (
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="truncate">{r.name}</span>
          {r.is_default && (
            <span className="shrink-0 rounded bg-secondary px-1.5 py-0.5 text-[0.6875rem] text-muted-foreground">
              {t("qa.env.default")}
            </span>
          )}
        </span>
      ),
    },
    {
      key: "base_url",
      header: t("qa.env.baseUrl"),
      cell: (r) => (
        <span className="truncate font-mono text-[0.75rem]">{r.base_url || "—"}</span>
      ),
    },
    {
      key: "vars",
      header: t("qa.env.vars"),
      width: "80px",
      cell: (r) => r.variables.length,
    },
    {
      key: "actions",
      header: t("common.actions"),
      width: "180px",
      cell: (r) => (
        <div className="flex items-center gap-2 text-[0.75rem]">
          <button
            type="button"
            onClick={() => openVars(r)}
            className="whitespace-nowrap text-primary hover:underline"
          >
            {t("qa.env.vars")}
          </button>
          <button
            type="button"
            onClick={() => openEnv(r)}
            className="whitespace-nowrap text-primary hover:underline"
          >
            {t("common.edit")}
          </button>
          {!r.is_default && (
            <button
              type="button"
              onClick={() => removeEnv(r)}
              className="whitespace-nowrap text-destructive hover:underline"
            >
              {t("common.delete")}
            </button>
          )}
        </div>
      ),
    },
  ];

  return (
    <Page
      title={t("nav.projects")}
      desc={t("projects.desc")}
      actions={
        isAdmin() ? (
          <Button
            size="sm"
            className="rounded-lg"
            onClick={() => {
              setSaveError(null);
              form.reset(empty);
              setEditing({ id: 0 } as Project);
            }}
          >
            <Plus className="size-4" />
            {t("projects.new")}
          </Button>
        ) : null
      }
    >
      <Input
        value={keyword}
        onChange={setKeyword}
        placeholder={t("projects.searchPlaceholder")}
        leftIcon={<Search />}
        compact
        className="mb-3 max-w-sm"
      />

      {error ? (
        <ErrorState message={error} onRetry={load} />
      ) : (
        <DataTable<Project>
          rowKey="id"
          dataSource={shown}
          columns={columns}
          loading={loading}
          resetPageKey={keyword}
          emptyText={
            term ? (
              <EmptyState title={t("common.noResults")} />
            ) : (
              <EmptyState
                title={t("emptyStates.projects.title")}
                description={t("emptyStates.projects.description")}
                action={
                  isAdmin() ? (
                    <Button
                      size="sm"
                      className="rounded-lg"
                      onClick={() => {
                        setSaveError(null);
                        form.reset(empty);
                        setEditing({ id: 0 } as Project);
                      }}
                    >
                      <Plus className="size-3.5" />
                      {t("projects.new")}
                    </Button>
                  ) : undefined
                }
              />
            )
          }
        />
      )}

      <CenterMorphModal
        open={!!editing}
        dirty={form.dirty}
        onOpenChange={(open) => {
          if (!open) setEditing(null);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={
            editing?.id ? t("projects.editTitle") : t("projects.createTitle")
          }
          className="max-w-[520px]"
        >
          <form
            className="p-6"
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            <h2 className="m-0 text-lg font-semibold tracking-[-0.01em] text-foreground">
              {editing?.id ? t("projects.editTitle") : t("projects.createTitle")}
            </h2>
            <div className="mt-5 flex flex-col gap-4">
              <Input
                label={t("projects.name")}
                value={form.values.name}
                onChange={(v) => form.set("name", v)}
                onBlur={() =>
                  form.validateField("name", {
                    required: true,
                    message: t("common.required"),
                  })
                }
                error={form.errors.name}
                autoFocus
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                label={t("projects.code")}
                value={form.values.code}
                onChange={(v) => form.set("code", v)}
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                label={t("projects.octoGroup")}
                value={form.values.octo_group_no}
                onChange={(v) => form.set("octo_group_no", v)}
                placeholder={t("projects.octoGroupPlaceholder")}
                classNames={{ field: "rounded-lg" }}
              />
              <Field label={t("projects.leaders")}>
                <MultiSelect
                  value={form.values.leader_person_ids.map(String)}
                  onValueChange={(values) =>
                    form.set("leader_person_ids", values.map(Number))
                  }
                >
                  <MultiSelectTrigger className="rounded-lg">
                    <MultiSelectValue placeholder={t("projects.leaders")} />
                    <MultiSelectInput
                      aria-label={t("common.search")}
                      placeholder={t("common.search")}
                      className="h-7 min-w-24 text-sm outline-none placeholder:text-muted-foreground"
                    />
                  </MultiSelectTrigger>
                  <MultiSelectContent>
                    <MultiSelectList>
                      {people.map((p) => (
                        <MultiSelectItem
                          key={p.id}
                          value={String(p.id)}
                          textValue={p.name}
                        >
                          {p.name}
                        </MultiSelectItem>
                      ))}
                      <MultiSelectEmpty>{t("common.noData")}</MultiSelectEmpty>
                    </MultiSelectList>
                  </MultiSelectContent>
                </MultiSelect>
              </Field>
              {saveError ? <InlineError message={saveError} /> : null}
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <CenterMorphModalClose>
                <Button type="button" variant="outline" size="sm" className="rounded-lg">
                  {t("common.cancel")}
                </Button>
              </CenterMorphModalClose>
              <Button
                type="submit"
                size="sm"
                className="rounded-lg"
                disabled={saving}
              >
                {saving ? t("common.saving") : t("common.save")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <Drawer
        open={!!envProject}
        onOpenChange={(open) => {
          if (!open) setEnvProject(null);
        }}
        ariaLabel={`${t("qa.env.title")} · ${envProject?.name || ""}`}
        className="w-[min(860px,95vw)] max-w-[95vw] p-0"
      >
        <div className="flex h-full flex-col">
          <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-3">
            <div className="min-w-0">
              <h3 className="m-0 truncate text-base font-semibold text-foreground">
                {t("qa.env.title")} · {envProject?.name || ""}
              </h3>
              <p className="m-0 mt-0.5 text-xs text-muted-foreground">
                {t("qa.env.projectHint")}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Button size="sm" className="rounded-lg" onClick={() => openEnv()}>
                <Plus className="size-4" />
                {t("qa.env.new")}
              </Button>
              <button
                type="button"
                aria-label={t("common.close")}
                onClick={() => setEnvProject(null)}
                className="grid size-7 place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
              >
                <X className="size-4" />
              </button>
            </div>
          </div>
          <div className="flex-1 overflow-y-auto px-5 py-4">
            {envsError ? (
              <InlineError
                className="mb-3"
                message={envsError}
                onRetry={() => envProject && void loadEnvs(envProject.id)}
              />
            ) : null}
            <MiniTable<QaEnv>
              data={envs}
              columns={envColumns}
              rowKey="id"
              rowHeight={40}
              loading={envsLoading}
              emptyText={
                <EmptyState
                  title={t("qa.env.emptyTitle")}
                  description={t("qa.env.emptyDesc")}
                  action={
                    <Button size="sm" className="rounded-lg" onClick={() => openEnv()}>
                      <Plus className="size-3.5" />
                      {t("qa.env.new")}
                    </Button>
                  }
                />
              }
            />
          </div>
        </div>
      </Drawer>

      <CenterMorphModal
        open={!!envEditing}
        dirty={envForm.dirty}
        onOpenChange={(next) => {
          if (!next) setEnvEditing(null);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={envEditing?.id ? t("qa.env.editTitle") : t("qa.env.new")}
          className="max-w-[480px]"
        >
          <form
            className="p-6"
            onSubmit={(e) => {
              e.preventDefault();
              void saveEnv();
            }}
          >
            <h2 className="m-0 text-lg font-semibold tracking-[-0.01em] text-foreground">
              {envEditing?.id ? t("qa.env.editTitle") : t("qa.env.new")}
            </h2>
            <div className="mt-5 flex flex-col gap-4">
              <Input
                label={t("qa.common.name")}
                value={envForm.values.name}
                onChange={(v) => envForm.set("name", v)}
                onBlur={() =>
                  envForm.validateField("name", {
                    required: true,
                    message: t("common.required"),
                  })
                }
                disabled={!!envEditing?.is_default}
                maxLength={64}
                error={envForm.errors.name}
                autoFocus={!envEditing?.is_default}
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                type="url"
                label={t("qa.env.baseUrl")}
                value={envForm.values.base_url}
                onChange={(v) => envForm.set("base_url", v)}
                onBlur={() =>
                  envForm.validateField("base_url", {
                    pattern: URL_PATTERN,
                    message: t("profileModal.urlInvalid"),
                  })
                }
                error={envForm.errors.base_url}
                placeholder="https://test.example.com"
                classNames={{ field: "rounded-lg" }}
              />
              {envSaveError ? <InlineError message={envSaveError} /> : null}
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <CenterMorphModalClose>
                <Button type="button" variant="outline" size="sm" className="rounded-lg">
                  {t("common.cancel")}
                </Button>
              </CenterMorphModalClose>
              <Button
                type="submit"
                size="sm"
                className="rounded-lg"
                disabled={envSaving}
              >
                {envSaving ? t("common.saving") : t("common.save")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <Drawer
        open={!!varEnv}
        dirty={varDirty}
        onOpenChange={(next) => {
          if (!next) setVarEnv(null);
        }}
        ariaLabel={`${t("qa.env.vars")} · ${varEnv?.name || ""}`}
        className="w-[min(760px,95vw)] max-w-[95vw] p-0"
      >
        <div className="flex h-full flex-col">
          <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-3">
            <h3 className="m-0 truncate text-base font-semibold text-foreground">
              {t("qa.env.vars")} · {varEnv?.name || ""}
            </h3>
            <div className="flex shrink-0 items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                className="rounded-lg"
                onClick={() => setVarRows((rs) => [...rs, emptyEnvVarRow()])}
              >
                {t("qa.env.addVar")}
              </Button>
              <Button
                size="sm"
                className="rounded-lg"
                onClick={saveVars}
                disabled={varSaving}
              >
                {varSaving ? t("common.saving") : t("common.save")}
              </Button>
              <button
                type="button"
                aria-label={t("common.close")}
                onClick={() => void closeVars()}
                className="grid size-7 place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
              >
                <X className="size-4" />
              </button>
            </div>
          </div>
          <div className="flex-1 overflow-y-auto px-5 py-4">
            {varsSaveError ? (
              <InlineError className="mb-3" message={varsSaveError} />
            ) : null}
            <div className="mb-1 grid grid-cols-[170px_1fr_64px_48px] items-center gap-2 text-xs text-muted-foreground">
              <span>{t("qa.env.varKey")}</span>
              <span>{t("qa.env.varValue")}</span>
              <span>{t("qa.env.varSecret")}</span>
              <span />
            </div>
            {varRows.map((r) => (
              <div key={r.uid} className="mb-2 grid grid-cols-[170px_1fr_64px_48px] items-center gap-2">
                <div className="min-w-0">
                  <Input
                    value={r.key}
                    onChange={(v) => {
                      patchVar(r.uid, { key: v });
                      clearVarError(r.uid);
                    }}
                    disabled={!!r.id}
                    classNames={{ field: "rounded-lg font-mono text-[0.75rem]" }}
                  />
                  {varErrors[r.uid] ? (
                    <div role="alert" className="mt-1 text-[0.6875rem] leading-4 text-destructive">
                      {t(ENV_VAR_KEY_ERROR_KEYS[varErrors[r.uid]])}
                    </div>
                  ) : null}
                </div>
                <Input
                  type={r.isSecret ? "password" : "text"}
                  value={r.value}
                  onChange={(v) => patchVar(r.uid, { value: v, valueDirty: true })}
                  placeholder={r.isSecret && r.valueSet ? t("qa.env.varSet") : ""}
                  classNames={{ field: "rounded-lg" }}
                />
                <span className="flex justify-center">
                  <Switch
                    checked={r.isSecret}
                    onCheckedChange={(v) =>
                      patchVar(r.uid, {
                        isSecret: v,
                        valueDirty: r.valueDirty || (v && r.value !== ""),
                      })
                    }
                  />
                </span>
                <button
                  type="button"
                  onClick={() => {
                    const originalKey = r.originalKey;
                    if (r.id && originalKey)
                      setCleared((cs) => (cs.includes(originalKey) ? cs : [...cs, originalKey]));
                    setVarRows((rs) => rs.filter((x) => x.uid !== r.uid));
                    clearVarError(r.uid);
                  }}
                  className="text-[0.75rem] text-destructive hover:underline"
                >
                  {t("common.delete")}
                </button>
              </div>
            ))}
            <div className="mt-2 text-xs text-muted-foreground">{t("qa.env.secretHint")}</div>
          </div>
        </div>
      </Drawer>
    </Page>
  );
}