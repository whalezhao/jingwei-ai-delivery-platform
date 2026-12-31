import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { AlertCircle, Clock, FileText, MoreHorizontal, Pencil, PlayCircle, Plus, Search, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { api, isAdmin } from "../api";
import ErrorState from "../ui/ErrorState";
import InlineError from "../ui/InlineError";
import EmptyState from "../ui/EmptyState";
import { qa } from "../qa";
import { useGroup } from "../group";
import AmSelect from "../components/AmSelect";
import { useAmEnabled } from "../am";
import Page from "../Page";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge from "../ui/Badge";
import SearchSelect from "../ui/SearchSelect";
import { confirm } from "../ui/confirm";
import { Field, useForm } from "../ui/form";
import { toast } from "../ui/toast";
import { Button } from "../components/motion/button/index";
import { Checkbox } from "../components/motion/checkbox";
import {
  CenterMorphModal,
  CenterMorphModalClose,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
import { Input } from "../components/motion/input";
import Textarea from "../ui/Textarea";
import { parsePreviewConfig } from "./fineTuneModel";
import EgmReportsDrawer from "../components/EgmReportsDrawer";
import { TableMenu, type TableMenuItem } from "../components/motion/table/table-menu";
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

interface System {
  id: number;
  group_id: number;
  gitlab_project_id: number;
  path: string;
  name: string;
  code_prefix: string;
  default_branch: string;
  dev_base_branch: string | null;
  mr_target_branch: string;
  tech_lead_person_ids: number[];
  owner_person_ids: number[];
  qa_owner_person_ids: number[];
  audit_prefixes: string[] | null;
  auto_approve_prefixes: string[] | null;
  deploy_env_map: { gitlab: string; qa: string }[] | null;
  deploy_refs: string[] | null;
  auto_deploy: boolean;
  am_team_id: string | null;
  am_agent_id: string | null;
  preview_config: Record<string, unknown> | null;
  can_edit: boolean;
}

/** 前缀规则在界面上是一个字符串：多个前缀用分号隔开，* = 匹配全部文件
 *  （库里存空前缀，后端 startswith("") 恒真）。空串不能留：它会被当成匹配全部。 */
const prefixToView = (xs: string[] | null | undefined) =>
  (xs || []).map((x) => (x === "" ? "*" : x)).join(";");
const prefixToDb = (s: string | null | undefined) =>
  (s || "")
    .split(/[;；,，\n]/)
    .map((x) => x.trim())
    .filter(Boolean)
    .map((x) => (x === "*" ? "" : x));

const empty = {
  group_id: null as number | null,
  gitlab_project_id: "",
  path: "",
  name: "",
  code_prefix: "",
  default_branch: "master",
  dev_base_branch: "",
  mr_target_branch: "nightly",
  tech_lead_person_ids: [] as number[],
  owner_person_ids: [] as number[],
  qa_owner_person_ids: [] as number[],
  audit_prefixes: "",
  auto_approve_prefixes: "",
  deploy_refs: "",
  deploy_env_map: [] as { uid: string; gitlab: string; qa: string }[],
  auto_deploy: true,
  am_team_id: "",
  am_agent_id: "",
  preview_config: "",
  run_egm_bootstrap: false,
};

let deployRowSeq = 0;
const newDeployRow = (gitlab = "", qa = "") => ({
  uid: `deploy-${Date.now()}-${deployRowSeq++}`,
  gitlab,
  qa,
});

/** 逗号/分号分隔的分支名列表；空串 = 未配置（回退 mr_target_branch） */
const listToDb = (s: string | null | undefined) =>
  (s || "")
    .split(/[;；,，\n]/)
    .map((x) => x.trim())
    .filter(Boolean);

export default function Systems() {
  const { t } = useTranslation();
  const nav = useNavigate();
  const amOn = useAmEnabled();
  // 系统与研发组复用 GroupProvider 的全局数据，本页只按当前筛选在本地过滤
  const {
    groupId,
    projectId,
    groups,
    systems,
    loadStatus,
    refreshSystems,
    retryFailed,
  } = useGroup();
  const [people, setPeople] = useState<any[]>([]);
  const [editing, setEditing] = useState<System | null>(null);
  const [keyword, setKeyword] = useState("");
  // 部署触发测试：可选环境（GitLab / QA 各一份，项目维度）
  const [glEnvs, setGlEnvs] = useState<string[]>([]);
  const [qaEnvs, setQaEnvs] = useState<string[]>([]);
  // EGM 项目级任务：bootstrap 生成 README 树，drift 出设计-代码漂移报告
  const [egmFor, setEgmFor] = useState<System | null>(null);
  // QA 侧只读统计：系统下的功能数与用例数
  const [qaCounts, setQaCounts] = useState<
    Record<string, { features: number; cases: number }>
  >({});
  const [qaCountsError, setQaCountsError] = useState<string | null>(null);
  const [countsTick, setCountsTick] = useState(0);
  const [envOptsError, setEnvOptsError] = useState<string | null>(null);
  const form = useForm(empty);
  const [peopleLoading, setPeopleLoading] = useState(true);
  const [peopleError, setPeopleError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // 保存失败时在弹窗内展示，避免只依赖全局 toast（z-index 低于模态框会被遮挡）
  const [saveError, setSaveError] = useState<string | null>(null);
  const [deleteBlocked, setDeleteBlocked] = useState<Record<number, number>>({});
  // 弹窗分支下拉：按研发组 + GitLab 项目 ID 拉分支与 tag（失败不阻塞手输）
  const [branchRefs, setBranchRefs] = useState<{
    branches: string[];
    tags: string[];
  }>({ branches: [], tags: [] });
  const [branchRefsError, setBranchRefsError] = useState<string | null>(null);

  const loadPeople = useCallback(async () => {
    setPeopleLoading(true);
    try {
      const peopleList = await api<any[]>("/api/people");
      setPeople(peopleList);
      setPeopleError(null);
    } catch (e: any) {
      setPeopleError(e?.message || t("common.loadFailed"));
    } finally {
      setPeopleLoading(false);
    }
  }, [t]);
  useEffect(() => {
    void loadPeople();
  }, [loadPeople]);

  // 与后端 GET /api/systems?group_id=&project_id= 的过滤口径一致
  const rows = useMemo<System[]>(() => {
    const list = systems as System[];
    return list.filter((r) => {
      if (groupId && r.group_id !== groupId) return false;
      if (projectId) {
        const group = groups.find((g) => g.id === r.group_id);
        if (!group || group.project_id !== projectId) return false;
      }
      return true;
    });
  }, [systems, groups, groupId, projectId]);

  // 壳层数据失败（systems/groups）或本页人员失败 → 页面级错误态；点重试同时重试失败的壳层资源
  const shellFailed =
    loadStatus.systems === "error" || loadStatus.groups === "error";
  const error = peopleError || (shellFailed ? t("common.loadFailed") : null);
  const loading =
    peopleLoading ||
    loadStatus.systems === "loading" ||
    loadStatus.groups === "loading";
  const retry = useCallback(() => {
    void retryFailed();
    void loadPeople();
  }, [retryFailed, loadPeople]);

  useEffect(() => {
    const gid = form.values.group_id;
    const pid = form.values.gitlab_project_id.trim();
    if (!editing || !gid || !pid) {
      setBranchRefs({ branches: [], tags: [] });
      setBranchRefsError(null);
      return;
    }
    let alive = true;
    const timer = window.setTimeout(() => {
      const p = new URLSearchParams({
        group_id: String(gid),
        gitlab_project_id: pid,
      });
      api<{ branches: string[]; tags: string[]; error: string | null }>(
        `/api/systems/gitlab-refs?${p}`,
      )
        .then((res) => {
          if (!alive) return;
          setBranchRefs({ branches: res.branches || [], tags: res.tags || [] });
          setBranchRefsError(res.error || null);
        })
        .catch((e: any) => {
          if (!alive) return;
          setBranchRefs({ branches: [], tags: [] });
          setBranchRefsError(e?.message || t("common.loadFailed"));
        });
    }, 300);
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [editing, form.values.group_id, form.values.gitlab_project_id, t]);

  // QA 侧统计一次批量取回；QA 不可达时显示降级提示+重试，不阻塞系统列表
  useEffect(() => {
    if (!rows.length) return;
    let alive = true;
    setQaCountsError(null);
    qa<Record<string, { features: number; cases: number }>>(
      "/api/systems/feature-case-counts",
    )
      .then((counts) => {
        if (alive) setQaCounts(counts || {});
      })
      .catch((e: any) => {
        if (!alive) return;
        setQaCounts({});
        setQaCountsError(e?.message || t("common.loadFailed"));
      });
    return () => {
      alive = false;
    };
  }, [rows, countsTick, t]);

  const loadEnvOptions = (p: System) => {
    if (!p.id) return;
    setEnvOptsError(null);
    api<string[]>(`/api/systems/${p.id}/gitlab-environments`)
      .then(setGlEnvs)
      .catch((e: any) => {
        setGlEnvs([]);
        setEnvOptsError(e?.message || t("common.loadFailed"));
      });
    qa<{ name: string }[]>(`/api/systems/${p.id}/environments`)
      .then((list) => setQaEnvs(list.map((e) => e.name)))
      .catch((e: any) => {
        setQaEnvs([]);
        setEnvOptsError(e?.message || t("common.loadFailed"));
      });
  };

  // 项目筛选下只允许在该项目的组里建系统
  const formGroups = projectId
    ? groups.filter((g) => g.project_id === projectId)
    : groups;

  const open = (p?: System) => {
    setSaveError(null);
    const values = p
      ? {
          group_id: p.group_id,
          gitlab_project_id: String(p.gitlab_project_id ?? ""),
          path: p.path,
          name: p.name,
          code_prefix: p.code_prefix,
          default_branch: p.default_branch,
          dev_base_branch: p.dev_base_branch ?? "",
          mr_target_branch: p.mr_target_branch,
          tech_lead_person_ids: p.tech_lead_person_ids ?? [],
          owner_person_ids: p.owner_person_ids ?? [],
          qa_owner_person_ids: p.qa_owner_person_ids ?? [],
          audit_prefixes: prefixToView(p.audit_prefixes),
          auto_approve_prefixes: prefixToView(p.auto_approve_prefixes),
          deploy_refs: (p.deploy_refs ?? []).join(";"),
          deploy_env_map: (p.deploy_env_map ?? []).map((m) =>
            newDeployRow(m.gitlab, m.qa),
          ),
          auto_deploy: p.auto_deploy ?? true,
          am_team_id: p.am_team_id ?? "",
          am_agent_id: p.am_agent_id ?? "",
          preview_config: p.preview_config ? JSON.stringify(p.preview_config, null, 2) : "",
          run_egm_bootstrap: false,
        }
      : {
          ...empty,
          group_id: groupId ?? formGroups[0]?.id ?? null,
        };
    setEditing(p ?? ({ id: 0 } as System));
    form.reset(values);
    // 部署映射的下拉选项：GitLab 环境（项目维度）+ QA 环境（项目维度）
    if (p?.id) {
      loadEnvOptions(p);
    } else {
      setGlEnvs([]);
      setQaEnvs([]);
      setEnvOptsError(null);
    }
  };

  // 专家列表随团队：项目团队 → 未选回退研发组团队
  const effTeam =
    form.values.am_team_id ||
    groups.find((g) => g.id === editing?.group_id)?.am_team_id ||
    undefined;

  const save = async () => {
    if (saving) return;
    setSaveError(null);
    if (
      !form.validate({
        group_id: { required: true, message: t("common.required") },
        gitlab_project_id: { required: true, message: t("common.required") },
        path: { required: true, message: t("common.required") },
        name: { required: true, message: t("common.required") },
        code_prefix: { required: true, message: t("common.required") },
      })
    )
      return;
    const incomplete = form.values.deploy_env_map.some(
      (m) => Boolean(m.gitlab) !== Boolean(m.qa),
    );
    if (incomplete) {
      setSaveError(t("systems.deployIncomplete"));
      return;
    }
    const previewParsed = parsePreviewConfig(form.values.preview_config);
    if (!previewParsed.ok) {
      setSaveError(t(`systems.${previewParsed.error}` as any));
      return;
    }
    const body = {
      ...form.values,
      preview_config: previewParsed.value,
      dev_base_branch: form.values.dev_base_branch.trim(),
      audit_prefixes: prefixToDb(form.values.audit_prefixes),
      auto_approve_prefixes: prefixToDb(form.values.auto_approve_prefixes),
      deploy_refs: listToDb(form.values.deploy_refs),
      deploy_env_map: form.values.deploy_env_map
        .filter((m) => m.gitlab && m.qa)
        .map((m) => ({ gitlab: m.gitlab, qa: m.qa })),
    };
    setSaving(true);
    try {
      if (editing?.id)
        await api(`/api/systems/${editing.id}`, {
          method: "PUT",
          body: JSON.stringify(body),
        });
      else
        await api("/api/systems", {
          method: "POST",
          body: JSON.stringify(body),
        });
      toast.success(
        !editing?.id && form.values.run_egm_bootstrap
          ? t("systems.savedEgm")
          : t("common.saved"),
      );
      setEditing(null);
      void refreshSystems();
    } catch (e: any) {
      setSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  
  const gname = (gid: number) => groups.find((g) => g.id === gid)?.name || gid;
  const pname = (pid: number) => people.find((p) => p.id === pid)?.name || pid;
  const branchOptions = branchRefs.branches.map((b) => ({
    value: b,
    label: b,
    group: t("systems.branchGroupBranches"),
  }));
  const devBaseOptions = [
    ...branchOptions,
    ...branchRefs.tags.map((tag) => ({
      value: tag,
      label: tag,
      group: t("systems.branchGroupTags"),
    })),
  ];
  const term = keyword.trim().toLowerCase();
  const shown = term
    ? rows.filter((r) =>
        [
          r.path,
          r.name,
          r.code_prefix,
          r.default_branch,
          r.dev_base_branch,
          r.mr_target_branch,
          gname(r.group_id),
        ].some((s) => String(s ?? "").toLowerCase().includes(term)),
      )
    : rows;

  const removeSystem = async (r: System) => {
    try {
      const reqs = await api<unknown[]>(`/api/requirements?system_id=${r.id}`);
      if (reqs.length > 0) {
        setDeleteBlocked((prev) => ({ ...prev, [r.id]: reqs.length }));
        toast.error(t("systems.deleteHasRequirements", { n: reqs.length, count: reqs.length }));
        return;
      }
    } catch (e: any) {
      toast.error(e.message);
      return;
    }
    const ok = await confirm({
      title: t("systems.deleteConfirm", { name: r.name }),
      description: t("systems.deleteDesc"),
      confirmText: t("common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await api(`/api/systems/${r.id}`, { method: "DELETE" });
      toast.success(t("common.deleted"));
      void refreshSystems();
    } catch (e: any) {
      toast.error(e.message);
    }
  };

  const columns: DataTableColumn<System>[] = [
    {
      title: t("systems.colSystem"),
      dataIndex: "path",
      width: 140,
      sortable: true,
      render: (v) => <span className="font-mono text-[0.75rem]">{v}</span>,
    },
    {
      title: t("systems.colGroup"),
      width: 80,
      sortable: true,
      sortValue: (r) => gname(r.group_id),
      render: (_, r) => gname(r.group_id),
    },
    {
      title: `${t("qa.projects.colFeatures")} / ${t("qa.projects.colCases")}`,
      width: 88,
      align: "right",
      render: (_, r) => {
        const c = qaCounts[r.id];
        return (
          <span className="tabular-nums">
            {c ? `${c.features} / ${c.cases ?? "—"}` : "—"}
          </span>
        );
      },
    },
    {
      title: "GitLab ID",
      dataIndex: "gitlab_project_id",
      width: 88,
      sortable: true,
      render: (v) => <span className="font-mono text-[0.75rem]">{v}</span>,
    },
    {
      title: t("systems.colPrefix"),
      dataIndex: "code_prefix",
      width: 84,
      sortable: true,
      render: (v) => <Badge tone="info">{v}</Badge>,
    },
    {
      title: `${t("systems.colDefaultBranch")} → ${t("systems.colMrTarget")}`,
      width: 120,
      render: (_, r) => (
        <span className="font-mono text-[0.75rem]">
          {r.default_branch} → {r.mr_target_branch}
        </span>
      ),
    },
    {
      title: t("systems.colTechLead"),
      width: 96,
      render: (_, r) =>
        r.tech_lead_person_ids.length
          ? r.tech_lead_person_ids.map(pname).join(t("systems.listSep"))
          : "—",
    },
    {
      title: t("systems.colOwner"),
      width: 96,
      render: (_, r) =>
        r.owner_person_ids.length
          ? r.owner_person_ids.map(pname).join(t("systems.listSep"))
          : "—",
    },
    {
      title: t("systems.colQaOwner"),
      width: 92,
      render: (_, r) =>
        r.qa_owner_person_ids.length
          ? r.qa_owner_person_ids.map(pname).join(t("systems.listSep"))
          : "—",
    },
    {
      title: t("systems.colPrefixes"),
      width: 96,
      render: (_, r) => (
        <span className="flex flex-wrap gap-1">
          {r.audit_prefixes?.length ? (
            <Badge tone="info">
              {r.audit_prefixes.includes("")
                ? t("systems.auditAll")
                : t("systems.auditCount", { n: r.audit_prefixes.length })}
            </Badge>
          ) : null}
          {r.auto_approve_prefixes?.length ? (
            <Badge tone="success">
              {r.auto_approve_prefixes.includes("")
                ? t("systems.releaseAll")
                : t("systems.releaseCount", {
                    n: r.auto_approve_prefixes.length,
                  })}
            </Badge>
          ) : null}
          {!r.audit_prefixes?.length && !r.auto_approve_prefixes?.length
            ? "—"
            : null}
        </span>
      ),
    },
    {
      title: t("common.actions"),
      width: 72,
      render: (_, r) => {
        const items: TableMenuItem[] = [
          {
            label: t("qa.entry"),
            icon: <PlayCircle />,
            onSelect: () => nav(`/systems/${r.id}/qa`),
          },
          {
            label: t("systemDetail.timeline"),
            icon: <Clock />,
            onSelect: () => nav(`/systems/${r.id}`),
          },
          ...(r.can_edit || isAdmin()
            ? [
                {
                  label: t("common.edit"),
                  icon: <Pencil />,
                  onSelect: () => open(r),
                },
              ]
            : []),
          {
            label: t("systems.egmReports"),
            icon: <FileText />,
            onSelect: () => setEgmFor(r),
          },
          ...(isAdmin()
            ? [
                {
                  label: deleteBlocked[r.id]
                    ? t("systems.deleteBlocked", { n: deleteBlocked[r.id], count: deleteBlocked[r.id] })
                    : t("common.delete"),
                  icon: <Trash2 />,
                  destructive: true,
                  disabled: !!deleteBlocked[r.id],
                  onSelect: () => void removeSystem(r),
                },
              ]
            : []),
        ];
        return (
          <TableMenu
            ariaLabel={t("common.more")}
            trigger={<MoreHorizontal className="size-4" />}
            triggerClassName="inline-flex size-7 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
            items={items}
          />
        );
      },
    },
  ];

  return (
    <Page
      title={t("nav.systems")}
      desc={t("systems.desc")}
      actions={
        isAdmin() ? (
          <Button size="sm" className="rounded-lg" onClick={() => open()}>
            <Plus className="size-4" />
            {t("systems.new")}
          </Button>
        ) : null
      }
    >
      <Input
        value={keyword}
        onChange={setKeyword}
        placeholder={t("systems.searchPlaceholder")}
        leftIcon={<Search />}
        compact
        className="mb-3 max-w-sm"
      />

      {qaCountsError ? (
        <InlineError
          className="mb-3"
          message={t("systems.qaCountsFailed", { error: qaCountsError })}
          onRetry={() => setCountsTick((n) => n + 1)}
        />
      ) : null}
      {error ? (
        <ErrorState message={error} onRetry={retry} />
      ) : (
        <DataTable<System>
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
                title={t("emptyStates.systems.title")}
                description={t("emptyStates.systems.description")}
                action={
                  isAdmin() ? (
                    <Button size="sm" className="rounded-lg" onClick={() => open()}>
                      <Plus className="size-3.5" />
                      {t("systems.new")}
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
        onOpenChange={(next) => {
          if (!next) setEditing(null);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={
            editing?.id ? t("systems.editTitle") : t("systems.createTitle")
          }
          className="max-w-[760px]"
        >
          <form
            className="flex max-h-[85vh] flex-col"
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            <h2 className="m-0 px-6 pb-1 pt-5 text-lg font-semibold tracking-[-0.01em] text-foreground">
              {editing?.id ? t("systems.editTitle") : t("systems.createTitle")}
            </h2>
            <div className="grid gap-4 overflow-y-auto px-6 py-4 sm:grid-cols-2">
              <Field label={t("systems.group")} error={form.errors.group_id}>
                <SearchSelect
                  value={form.values.group_id}
                  onChange={(v) =>
                    form.set("group_id", v == null ? null : Number(v))
                  }
                  disabled={!!editing?.id}
                  placeholder={t("systems.group")}
                  options={formGroups.map((g) => ({
                    value: g.id,
                    label: g.name,
                  }))}
                />
              </Field>
              <Input
                label={t("systems.gitlabId")}
                value={form.values.gitlab_project_id}
                onChange={(v) => form.set("gitlab_project_id", v)}
                disabled={!!editing?.id}
                autoFocus={!editing?.id}
                error={form.errors.gitlab_project_id}
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                label={t("systems.repoPath")}
                value={form.values.path}
                onChange={(v) => form.set("path", v)}
                error={form.errors.path}
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                label={t("systems.systemName")}
                value={form.values.name}
                onChange={(v) => form.set("name", v)}
                error={form.errors.name}
                classNames={{ field: "rounded-lg" }}
              />
              <Input
                label={t("systems.codePrefix")}
                value={form.values.code_prefix}
                onChange={(v) => form.set("code_prefix", v)}
                maxLength={12}
                placeholder={t("systems.codePrefixPlaceholder")}
                error={form.errors.code_prefix}
                classNames={{ field: "rounded-lg" }}
              />
              <Field label={t("systems.defaultBranch")}>
                <SearchSelect
                  value={form.values.default_branch}
                  onChange={(v) =>
                    form.set("default_branch", v == null ? "" : String(v))
                  }
                  options={branchOptions}
                  placeholder="master"
                  searchPlaceholder={t("systems.branchSearch")}
                  allowCustom
                />
              </Field>
              <Field
                label={t("systems.devBaseBranch")}
                hint={t("systems.devBaseBranchHint")}
              >
                <SearchSelect
                  value={form.values.dev_base_branch}
                  onChange={(v) =>
                    form.set("dev_base_branch", v == null ? "" : String(v))
                  }
                  options={devBaseOptions}
                  placeholder={form.values.default_branch || "master"}
                  searchPlaceholder={t("systems.branchTagSearch")}
                  clearable
                  allowCustom
                />
              </Field>
              <Field
                label={t("systems.mrTarget")}
                tip={t("systems.mrTargetTooltip")}
              >
                <SearchSelect
                  value={form.values.mr_target_branch}
                  onChange={(v) =>
                    form.set("mr_target_branch", v == null ? "" : String(v))
                  }
                  options={branchOptions}
                  placeholder="nightly"
                  searchPlaceholder={t("systems.branchSearch")}
                  allowCustom
                />
              </Field>
              <Field
                label={t("systems.autoDeploy")}
                tip={t("systems.autoDeployTooltip")}
              >
                <Checkbox
                  checked={form.values.auto_deploy !== false}
                  onCheckedChange={(v) => form.set("auto_deploy", v)}
                  label={t("systems.autoDeployLabel")}
                />
              </Field>
              {branchRefsError ? (
                <div className="sm:col-span-2">
                  <InlineError
                    message={t("systems.branchUnavailable", { msg: branchRefsError })}
                  />
                </div>
              ) : null}

              <div className="sm:col-span-2">
                <div className="text-[0.8125rem] font-medium text-foreground">
                  {t("systems.deployTitle")}
                </div>
                <p className="m-0 mt-1 text-[0.75rem] text-muted-foreground">
                  {t("systems.deployHint")}
                </p>
                <div className="mt-2">
                  <Input
                    label={t("systems.deployRefs")}
                    value={form.values.deploy_refs}
                    onChange={(v) => form.set("deploy_refs", v)}
                    placeholder={form.values.mr_target_branch || "nightly"}
                    classNames={{ field: "rounded-lg" }}
                  />
                </div>
                {editing?.id ? (
                  <div className="mt-3 flex flex-col gap-2">
                    {envOptsError ? (
                      <InlineError
                        message={t("systems.envOptsFailed", { error: envOptsError })}
                        onRetry={() => loadEnvOptions(editing)}
                      />
                    ) : null}
                    {form.values.deploy_env_map.map((m, i) => (
                      <div key={m.uid} className="flex items-center gap-2">
                        <div className="flex-1">
                          <SearchSelect
                            value={m.gitlab || null}
                            onChange={(v) => {
                              const next = [...form.values.deploy_env_map];
                              next[i] = { ...next[i], gitlab: String(v ?? "") };
                              form.set("deploy_env_map", next);
                            }}
                            options={glEnvs.map((n) => ({ value: n, label: n }))}
                            placeholder={t("systems.deployGitlabEnv")}
                          />
                        </div>
                        <span className="text-muted-foreground">→</span>
                        <div className="flex-1">
                          <SearchSelect
                            value={m.qa || null}
                            onChange={(v) => {
                              const next = [...form.values.deploy_env_map];
                              next[i] = { ...next[i], qa: String(v ?? "") };
                              form.set("deploy_env_map", next);
                            }}
                            options={qaEnvs.map((n) => ({ value: n, label: n }))}
                            placeholder={t("systems.deployQaEnv")}
                          />
                        </div>
                        <Button
                          variant="ghost"
                          size="sm"
                          className="h-9 rounded-lg px-3 text-[0.8125rem]"
                          onClick={() =>
                            form.set(
                              "deploy_env_map",
                              form.values.deploy_env_map.filter((_, j) => j !== i),
                            )
                          }
                        >
                          {t("common.delete")}
                        </Button>
                      </div>
                    ))}
                    <div>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() =>
                          form.set("deploy_env_map", [
                            ...form.values.deploy_env_map,
                            newDeployRow(),
                          ])
                        }
                      >
                        <Plus className="mr-1 size-3.5" />
                        {t("systems.deployAdd")}
                      </Button>
                    </div>
                  </div>
                ) : (
                  <p className="mt-2 text-[0.75rem] text-muted-foreground">
                    {t("systems.deploySaveFirst")}
                  </p>
                )}
              </div>
              <Field label={t("systems.techLead")}>
                <MultiSelect
                  value={form.values.tech_lead_person_ids.map(String)}
                  onValueChange={(values) =>
                    form.set("tech_lead_person_ids", values.map(Number))
                  }
                >
                  <MultiSelectTrigger className="rounded-lg">
                    <MultiSelectValue placeholder={t("common.search")} />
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
              <Field label={t("systems.owners")}>
                <MultiSelect
                  value={form.values.owner_person_ids.map(String)}
                  onValueChange={(values) =>
                    form.set("owner_person_ids", values.map(Number))
                  }
                >
                  <MultiSelectTrigger className="rounded-lg">
                    <MultiSelectValue placeholder={t("common.search")} />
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
              <Field
                label={t("systems.qaOwner")}
                tip={t("systems.qaOwnerTooltip")}
              >
                <MultiSelect
                  value={form.values.qa_owner_person_ids.map(String)}
                  onValueChange={(values) =>
                    form.set("qa_owner_person_ids", values.map(Number))
                  }
                >
                  <MultiSelectTrigger className="rounded-lg">
                    <MultiSelectValue placeholder={t("common.search")} />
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
              <Field
                label={t("systems.auditPrefixes")}
                tip={t("systems.auditPrefixesTooltip")}
              >
                <Input
                  value={form.values.audit_prefixes}
                  onChange={(v) => form.set("audit_prefixes", v)}
                  placeholder={t("systems.auditPlaceholder")}
                  classNames={{ field: "rounded-lg" }}
                />
              </Field>
              <Field
                label={t("systems.autoApprove")}
                tip={t("systems.autoApproveTooltip")}
              >
                <Input
                  value={form.values.auto_approve_prefixes}
                  onChange={(v) => form.set("auto_approve_prefixes", v)}
                  placeholder="docs/; src/"
                  classNames={{ field: "rounded-lg" }}
                />
              </Field>
              {amOn && (
                <Field
                  label={t("systems.amTeam")}
                  tip={t("systems.amTeamTooltip")}
                >
                  <AmSelect
                    kind="team"
                    value={form.values.am_team_id}
                    onChange={(v) => {
                      form.set("am_team_id", v ?? "");
                      form.set("am_agent_id", "");
                    }}
                    placeholder={t("systems.amTeamPlaceholder")}
                  />
                </Field>
              )}
              {amOn && (
                <Field
                  label={t("systems.amAgent")}
                  tip={t("systems.amAgentTooltip")}
                >
                  <AmSelect
                    kind="agent"
                    teamId={effTeam}
                    value={form.values.am_agent_id}
                    onChange={(v) => form.set("am_agent_id", v ?? "")}
                    placeholder={t("systems.amAgentPlaceholder")}
                  />
                </Field>
              )}
              <div className="sm:col-span-2">
                <Textarea
                  label={t("systems.previewConfig")}
                  rows={5}
                  value={form.values.preview_config}
                  onChange={(v) => form.set("preview_config", v)}
                  placeholder={'{\n  "frontend": {\n    "cmd": "pnpm dev",\n    "port": 5173,\n    "health_path": "/",\n    "headers": {"Authorization": "Bearer <token>", "X-Token": "<token>"},\n    "cookies": "SESSION=<value>; theme=dark"\n  },\n  "backend": {"cmd": "uvicorn app.main:app --host 0.0.0.0 --port 8000", "port": 8000, "health_path": "/"},\n  "test_cmd": "pnpm test"\n}'}
                />
                <p className="m-0 mt-1 text-[0.75rem] text-muted-foreground">
                  {t("systems.previewConfigHint")}
                </p>
              </div>
              {!editing?.id ? (
                <Field
                  label={t("systems.runBootstrap")}
                  tip={t("systems.runBootstrapTooltip")}
                >
                  <Checkbox
                    checked={!!form.values.run_egm_bootstrap}
                    onCheckedChange={(v) => form.set("run_egm_bootstrap", v)}
                    label={t("systems.bootstrapNow")}
                  />
                </Field>
              ) : null}
            </div>
            {saveError ? (
              <div
                role="alert"
                className="mx-6 mb-2 flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/5 px-3 py-2 text-[0.8125rem] text-danger"
              >
                <AlertCircle className="mt-0.5 size-4 shrink-0" />
                <span className="min-w-0 flex-1 break-words">{saveError}</span>
              </div>
            ) : null}
            <div className="flex justify-end gap-2 border-t border-border px-6 py-3">
              <CenterMorphModalClose>
                <Button type="button" variant="outline" size="sm" className="rounded-lg">
                  {t("common.cancel")}
                </Button>
              </CenterMorphModalClose>
              <Button
                type="submit"
                size="sm"
                className="rounded-lg"
                disabled={saving || !!branchRefsError}
              >
                {saving ? t("common.saving") : t("common.save")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <EgmReportsDrawer system={egmFor} onClose={() => setEgmFor(null)} />
    </Page>
  );
}