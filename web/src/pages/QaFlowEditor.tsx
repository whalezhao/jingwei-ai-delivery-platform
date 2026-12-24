import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  ArrowLeft,
  History,
  ListTree,
  Play,
  Plus,
  Save,
  Settings2,
  Table2,
  Trash2,
  Workflow,
} from "lucide-react";
import Page from "../Page";
import { ChangeSourceBadge, QaNav, envLabel } from "./qa/kit";
import { useGroup } from "../group";
import {
  createQaFlow,
  getQaFlow,
  listQaFlowVersions,
  listQaProjectCases,
  listQaProjectFeatures,
  rollbackQaFlow,
  runQaFlow,
  updateQaFlow,
  type QaCaseOption,
  type QaFlowConditionOp,
  type QaFlowEdge,
  type QaFlowInput,
  type QaFlowRunResult,
  type QaFlowSummary,
  type QaFlowVersion,
} from "../qa";
import QaFlowGraph from "../components/QaFlowGraph";
import { dagLayers, type QaFlowNodeView } from "../lib/qaFlow";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge from "../ui/Badge";
import SearchSelect from "../ui/SearchSelect";
import { toast } from "../ui/toast";
import { confirm } from "../ui/confirm";
import { Button } from "../components/motion/button/index";
import { Input } from "../components/motion/input";
import { Checkbox } from "../components/motion/checkbox";
import { Drawer } from "../components/motion/drawer";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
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
import { cn } from "@/lib/utils";
import { isDeepEqual } from "../lib/dirty";
import { useUnsavedGuard } from "../hooks/useUnsavedGuard";
import { fmtTime, timeTitle } from "../lib/time";

const OPS: { value: QaFlowConditionOp; label: string }[] = [
  { value: "eq", label: "=" },
  { value: "ne", label: "≠" },
  { value: "contains", label: "contains" },
  { value: "gt", label: ">" },
  { value: "lt", label: "<" },
];

export default function QaFlowEditor() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { fid = "" } = useParams();
  const isNew = fid === "new";
  const { projectId, projects } = useGroup();

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [nodes, setNodes] = useState<QaFlowNodeView[]>([]);
  const [edges, setEdges] = useState<QaFlowEdge[]>([]);
  const [version, setVersion] = useState(1);
  const [flowProjectId, setFlowProjectId] = useState<number | null>(null);
  const [cases, setCases] = useState<QaCaseOption[]>([]);
  const [features, setFeatures] = useState<{ id: string; name: string }[]>([]);
  const [casesFailed, setCasesFailed] = useState(false);
  const [loading, setLoading] = useState(!isNew);
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);
  const runRef = useRef(false);
  const [runResult, setRunResult] = useState<QaFlowRunResult | null>(null);
  const [view, setView] = useState<"graph" | "table">("graph");

  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickQuery, setPickQuery] = useState("");
  const [picked, setPicked] = useState<string[]>([]);

  const [editing, setEditing] = useState<QaFlowNodeView | null>(null);
  const [variable, setVariable] = useState("");
  const [op, setOp] = useState<QaFlowConditionOp>("eq");
  const [value, setValue] = useState("");
  const [origValue, setOrigValue] = useState<string | number | boolean | null>(null);
  const [repeat, setRepeat] = useState("1");
  const [deps, setDeps] = useState<string[]>([]);

  const [versionsOpen, setVersionsOpen] = useState(false);
  const [versions, setVersions] = useState<QaFlowVersion[]>([]);
  const [versionsLoading, setVersionsLoading] = useState(false);
  const [baseline, setBaseline] = useState({
    name: "",
    description: "",
    nodes: [] as QaFlowNodeView[],
    edges: [] as QaFlowEdge[],
  });
  const snapshot = useMemo(
    () => ({ name, description, nodes, edges }),
    [name, description, nodes, edges],
  );
  const dirty = !loading && !isDeepEqual(snapshot, baseline);
  const { allowNext } = useUnsavedGuard(dirty);

  const activeProjectId = flowProjectId ?? projectId ?? null;
  const project = projects.find((item) => item.id === activeProjectId);

  useEffect(() => {
    if (isNew) return;
    let alive = true;
    setLoading(true);
    getQaFlow(fid)
      .then((detail) => {
        if (!alive) return;
        setName(detail.name);
        setDescription(detail.description ?? "");
        setVersion(detail.current_version_no);
        setFlowProjectId(Number(detail.project_id));
        const mappedNodes = detail.nodes.map((node) => ({
          case_id: node.case_id,
          name: node.name,
          feature_id: node.feature_id,
          feature_name: node.feature_name,
          priority: node.priority,
          x: node.x,
          y: node.y,
          condition: node.condition,
          repeat_count: node.repeat_count,
        }));
        setNodes(mappedNodes);
        setEdges(detail.edges);
        setBaseline({
          name: detail.name,
          description: detail.description ?? "",
          nodes: mappedNodes,
          edges: detail.edges,
        });
      })
      .catch((error: any) => toast.error(error.message))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [fid, isNew]);

  const loadCases = async (pid: number) => {
    try {
      const list = await listQaProjectCases(pid);
      setCases(list);
      setCasesFailed(false);
    } catch {
      setCases([]);
      setCasesFailed(true);
    }
    try {
      setFeatures(await listQaProjectFeatures(pid));
    } catch {
      setFeatures([]);
    }
  };

  useEffect(() => {
    if (activeProjectId == null) return;
    void loadCases(activeProjectId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeProjectId]);

  const featureName = useMemo(
    () => new Map(features.map((feature) => [feature.id, feature.name])),
    [features],
  );
  const nodeById = useMemo(
    () => new Map(nodes.map((node) => [node.case_id, node])),
    [nodes],
  );
  const layers = dagLayers(
    nodes.map((node) => node.case_id),
    edges,
  );
  const invalid = !name.trim() || nodes.length === 0 || layers === null;

  const buildInput = (): QaFlowInput => ({
    name: name.trim(),
    description: description.trim() || null,
    nodes: nodes.map((node) => ({
      case_id: node.case_id,
      x: node.x ?? null,
      y: node.y ?? null,
      condition: node.condition ?? null,
      repeat_count: node.repeat_count ?? 1,
    })),
    edges,
  });

  const save = async (): Promise<QaFlowSummary | null> => {
    if (invalid) return null;
    if (isNew && activeProjectId == null) {
      toast.error(t("qa.flows.pickProjectHint"));
      return null;
    }
    setSaving(true);
    try {
      const input = buildInput();
      const summary = isNew
        ? await createQaFlow(activeProjectId as number, input)
        : await updateQaFlow(fid, input);
      toast.success(t("qa.flows.saved"));
      setBaseline({
        name: input.name,
        description: input.description ?? "",
        nodes,
        edges,
      });
      if (isNew) {
        allowNext();
        navigate(`/qa/flows/${summary.id}`, { replace: true });
      } else {
        setVersion(summary.current_version_no);
        if (versionsOpen) void loadVersions();
      }
      return summary;
    } catch (error: any) {
      toast.error(error.message);
      return null;
    } finally {
      setSaving(false);
    }
  };

  const run = async () => {
    if (runRef.current) return;
    runRef.current = true;
    try {
      const ok = await confirm({
        title: t("qa.flows.runConfirmTitle"),
        description: t("qa.flows.runConfirmDesc", {
          name: name.trim(),
          envs: envLabel(t, null),
        }),
        confirmText: t("qa.flows.run"),
      });
      if (!ok) return;
      const summary = await save();
      if (!summary) return;
      setRunning(true);
      try {
        const result = await runQaFlow(summary.id);
        if (result.batches.length > 1) {
          toast.success(t("qa.flows.started"));
          setRunResult(result);
        } else {
          const batchId = result.batches[0]?.batch_id;
          if (batchId) {
            toast.success(t("qa.flows.started"));
            allowNext();
            navigate(`/qa/executions/${batchId}`);
          } else {
            toast.info(t("qa.flows.startedNoBatch"));
          }
        }
      } finally {
        setRunning(false);
      }
    } catch (error: any) {
      toast.error(error.message);
    } finally {
      runRef.current = false;
    }
  };

  const openRunBatch = (batchId: string) => {
    setRunResult(null);
    allowNext();
    navigate(`/qa/executions/${batchId}`);
  };

  const loadVersions = async () => {
    setVersionsLoading(true);
    try {
      setVersions(await listQaFlowVersions(fid));
    } catch (error: any) {
      toast.error(error.message);
    } finally {
      setVersionsLoading(false);
    }
  };

  const openVersions = () => {
    setVersionsOpen(true);
    void loadVersions();
  };

  const rollback = async (versionNo: number) => {
    const ok = await confirm({
      title: t("qa.flows.rollbackTitle"),
      description: t("qa.flows.rollbackDesc", { n: versionNo }),
      confirmText: t("qa.common.save"),
    });
    if (!ok) return;
    try {
      await rollbackQaFlow(fid, versionNo);
      toast.success(t("qa.flows.rolledBack", { n: versionNo }));
      setVersionsOpen(false);
      const detail = await getQaFlow(fid);
      const mappedNodes = detail.nodes.map((node) => ({
        case_id: node.case_id,
        name: node.name,
        feature_id: node.feature_id,
        feature_name: node.feature_name,
        priority: node.priority,
        x: node.x,
        y: node.y,
        condition: node.condition,
        repeat_count: node.repeat_count,
      }));
      setNodes(mappedNodes);
      setEdges(detail.edges);
      setVersion(detail.current_version_no);
      setBaseline({
        name: detail.name,
        description: detail.description ?? "",
        nodes: mappedNodes,
        edges: detail.edges,
      });
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const openPicker = () => {
    setPicked(nodes.map((node) => node.case_id));
    setPickQuery("");
    setPickerOpen(true);
  };

  const applyPick = () => {
    const selected = new Set(picked);
    const known = new Set(cases.map((item) => item.id));
    const next = nodes.filter(
      (node) => !known.has(node.case_id) || selected.has(node.case_id),
    );
    for (const id of picked) {
      if (next.some((node) => node.case_id === id)) continue;
      const item = cases.find((candidate) => candidate.id === id);
      if (!item) continue;
      next.push({
        case_id: item.id,
        name: item.name,
        feature_id: item.feature_id,
        feature_name: featureName.get(item.feature_id) ?? "",
        priority: item.priority,
        condition: null,
        repeat_count: 1,
      });
    }
    setNodes(next);
    setEdges(
      edges.filter(
        (edge) => selected.has(edge.case_id) && selected.has(edge.depends_on_case_id),
      ),
    );
    setPickerOpen(false);
  };

  const openSettings = (node: QaFlowNodeView) => {
    setEditing(node);
    setVariable(node.condition?.variable ?? "");
    setOp(node.condition?.op ?? "eq");
    setValue(node.condition ? String(node.condition.value) : "");
    setOrigValue(node.condition?.value ?? null);
    setRepeat(String(node.repeat_count ?? 1));
    setDeps(
      edges
        .filter((edge) => edge.case_id === node.case_id)
        .map((edge) => edge.depends_on_case_id),
    );
  };

  const saveSettings = () => {
    if (!editing) return;
    let nextValue: string | number | boolean = value;
    if (origValue != null && String(origValue) === value) {
      nextValue = origValue;
    } else if (op === "gt" || op === "lt") {
      const n = Number(value);
      if (value.trim() !== "" && Number.isFinite(n)) nextValue = n;
    } else if (typeof origValue === "number") {
      const n = Number(value);
      if (value.trim() !== "" && Number.isFinite(n)) nextValue = n;
    } else if (typeof origValue === "boolean") {
      if (value === "true" || value === "false") nextValue = value === "true";
    } else if (value === "true" || value === "false") {
      nextValue = value === "true";
    }
    const condition = variable.trim()
      ? { variable: variable.trim(), op, value: nextValue }
      : null;
    const count = Math.max(1, Number(repeat) || 1);
    setNodes(
      nodes.map((node) =>
        node.case_id === editing.case_id
          ? { ...node, condition, repeat_count: count }
          : node,
      ),
    );
    const allowed = new Set(nodes.map((node) => node.case_id));
    const next = edges.filter((edge) => edge.case_id !== editing.case_id);
    for (const dep of deps) {
      if (dep !== editing.case_id && allowed.has(dep)) {
        next.push({ case_id: editing.case_id, depends_on_case_id: dep });
      }
    }
    setEdges(next);
    setEditing(null);
  };

  const removeNode = (caseId: string) => {
    setNodes(nodes.filter((node) => node.case_id !== caseId));
    setEdges(
      edges.filter(
        (edge) => edge.case_id !== caseId && edge.depends_on_case_id !== caseId,
      ),
    );
  };

  const pickerGroups = useMemo(() => {
    const keyword = pickQuery.trim().toLowerCase();
    const list = keyword
      ? cases.filter(
          (item) =>
            item.name.toLowerCase().includes(keyword) ||
            (featureName.get(item.feature_id) ?? "").toLowerCase().includes(keyword),
        )
      : cases;
    const groups = new Map<string, QaCaseOption[]>();
    for (const item of list) {
      const key = featureName.get(item.feature_id) ?? t("qa.flows.ungrouped");
      const bucket = groups.get(key) ?? [];
      bucket.push(item);
      groups.set(key, bucket);
    }
    return [...groups.entries()];
  }, [cases, featureName, pickQuery, t]);

  const columns: DataTableColumn<QaFlowNodeView>[] = [
    {
      title: t("qa.flows.case"),
      dataIndex: "name",
      render: (value, row) => (
        <span className="flex items-center gap-2">
          <span className="truncate font-medium">{value}</span>
          {row.priority ? <Badge tone="neutral">{row.priority}</Badge> : null}
        </span>
      ),
    },
    {
      title: t("qa.flows.feature"),
      dataIndex: "feature_name",
      width: 180,
      render: (value) => <span className="truncate text-muted-foreground">{value || "—"}</span>,
    },
    {
      title: t("qa.flows.condition"),
      width: 220,
      render: (_, row) => (
        <span className="flex flex-wrap items-center gap-1">
          {row.condition ? (
            <Badge tone="info">
              {row.condition.variable} {OPS.find((item) => item.value === row.condition?.op)?.label}{" "}
              {String(row.condition.value)}
            </Badge>
          ) : (
            <span className="text-muted-foreground">—</span>
          )}
          {(row.repeat_count ?? 1) > 1 ? (
            <Badge tone="warning">×{row.repeat_count}</Badge>
          ) : null}
        </span>
      ),
    },
    {
      title: t("qa.flows.dependencies"),
      render: (_, row) => {
        const list = edges
          .filter((edge) => edge.case_id === row.case_id)
          .map((edge) => nodeById.get(edge.depends_on_case_id)?.name ?? edge.depends_on_case_id);
        if (list.length === 0) {
          return <span className="text-muted-foreground">—</span>;
        }
        return (
          <span className="flex flex-wrap gap-1">
            {list.map((label, index) => (
              <Badge key={`${label}-${index}`} tone="neutral">
                {label}
              </Badge>
            ))}
          </span>
        );
      },
    },
    {
      title: t("qa.common.actions"),
      width: 130,
      render: (_, row) => (
        <div className="flex items-center gap-1">
          <Button size="sm" variant="ghost" onClick={() => openSettings(row)}>
            <Settings2 className="size-3.5" />
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="text-destructive"
            onClick={() => removeNode(row.case_id)}
          >
            <Trash2 className="size-3.5" />
          </Button>
        </div>
      ),
    },
  ];

  if (!isNew && loading) {
    return (
      <Page title={t("qa.flows.editorTitle")}>
        <div className="rounded-xl border border-border bg-card px-6 py-12 text-center text-sm text-muted-foreground">
          {t("common.loading")}
        </div>
      </Page>
    );
  }

  if (isNew && activeProjectId == null) {
    return (
      <Page title={t("qa.flows.new")} desc={t("qa.flows.pickProjectHint")}>
        <Button variant="outline" size="sm" onClick={() => navigate("/qa/flows")}>
          <ArrowLeft className="size-3.5" />
          {t("qa.flows.back")}
        </Button>
      </Page>
    );
  }

  return (
    <Page
      title={
        <span className="flex items-center gap-2">
          <Workflow className="size-5 text-primary" />
          {isNew ? t("qa.flows.new") : name || t("qa.flows.editorTitle")}
          {!isNew ? <Badge tone="info">v{version}</Badge> : null}
          {layers === null ? <Badge tone="danger">{t("qa.flows.cycle")}</Badge> : null}
        </span>
      }
      desc={project ? `${t("qa.flows.project")}：${project.name}` : undefined}
      actions={
        <>
          <Button size="sm" variant="outline" onClick={() => navigate("/qa/flows")}>
            <ArrowLeft className="size-3.5" />
            {t("qa.flows.back")}
          </Button>
          {!isNew ? (
            <Button size="sm" variant="outline" onClick={openVersions}>
              <History className="size-3.5" />
              {t("qa.flows.versions")}
            </Button>
          ) : null}
          <Button size="sm" variant="outline" disabled={invalid || saving} onClick={() => void save()}>
            <Save className="size-3.5" />
            {t("qa.common.save")}
          </Button>
          <Button size="sm" disabled={invalid || running || saving} onClick={() => void run()}>
            <Play className="size-3.5" />
            {t("qa.flows.run")}
          </Button>
        </>
      }
    >
      <QaNav />
      <div className="mb-3 grid gap-3 rounded-xl border border-border bg-card p-4 md:grid-cols-2">
        <Input
          label={t("qa.common.name")}
          value={name}
          onChange={setName}
          maxLength={128}
          placeholder={t("qa.flows.namePlaceholder")}
        />
        <Input
          label={t("qa.common.description")}
          value={description}
          onChange={setDescription}
          maxLength={512}
          placeholder={t("qa.flows.descPlaceholder")}
        />
      </div>

      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1 rounded-lg border border-border bg-card p-0.5">
          <button
            type="button"
            className={cn(
              "flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-[0.75rem] transition-colors",
              view === "graph" ? "bg-primary/10 text-primary" : "text-muted-foreground",
            )}
            onClick={() => setView("graph")}
          >
            <Workflow className="size-3.5" />
            {t("qa.flows.graph")}
          </button>
          <button
            type="button"
            className={cn(
              "flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-[0.75rem] transition-colors",
              view === "table" ? "bg-primary/10 text-primary" : "text-muted-foreground",
            )}
            onClick={() => setView("table")}
          >
            <Table2 className="size-3.5" />
            {t("qa.flows.table")}
          </button>
        </div>
        <Button size="sm" variant="outline" onClick={openPicker}>
          <Plus className="size-3.5" />
          {t("qa.flows.pickCases")}
          <span className="ml-1 text-muted-foreground">{nodes.length}</span>
        </Button>
      </div>

      {nodes.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border bg-card px-6 py-12 text-center">
          <ListTree className="mx-auto size-8 text-muted-foreground" />
          <p className="mt-3 text-sm text-muted-foreground">{t("qa.flows.emptyNodes")}</p>
          <Button size="sm" className="mt-3" onClick={openPicker}>
            <Plus className="size-3.5" />
            {t("qa.flows.pickCases")}
          </Button>
        </div>
      ) : view === "graph" ? (
        <QaFlowGraph nodes={nodes} edges={edges} onChange={(n, e) => { setNodes(n); setEdges(e); }} />
      ) : (
        <DataTable<QaFlowNodeView>
          rowKey="case_id"
          dataSource={nodes}
          columns={columns}
          emptyText={t("qa.flows.emptyNodes")}
        />
      )}

      <CenterMorphModal open={pickerOpen} onOpenChange={setPickerOpen}>
        <CenterMorphModalContent ariaLabel={t("qa.flows.pickCases")} className="max-w-[720px]">
          <div className="flex max-h-[80vh] flex-col p-6">
            <h2 className="m-0 text-lg font-semibold text-foreground">{t("qa.flows.pickCases")}</h2>
            <p className="mt-1 text-[0.75rem] text-muted-foreground">{t("qa.flows.pickHint")}</p>
            <Input
              value={pickQuery}
              onChange={setPickQuery}
              placeholder={t("common.search")}
              className="mt-4"
            />
            <div className="mt-3 min-h-[240px] flex-1 overflow-y-auto rounded-lg border border-border">
              {casesFailed ? (
                <p className="p-6 text-center text-sm text-destructive">
                  {t("qa.flows.casesUnavailable")}
                </p>
              ) : pickerGroups.length === 0 ? (
                <p className="p-6 text-center text-sm text-muted-foreground">
                  {t("common.noData")}
                </p>
              ) : (
                pickerGroups.map(([group, items]) => (
                  <div key={group} className="border-b border-border last:border-b-0">
                    <div className="bg-muted/40 px-3 py-1.5 text-[0.6875rem] font-medium text-muted-foreground">
                      {group}
                    </div>
                    {items.map((item) => {
                      const checked = picked.includes(item.id);
                      return (
                        <label
                          key={item.id}
                          className="flex cursor-pointer items-center gap-2 px-3 py-2 text-sm hover:bg-muted/30"
                        >
                          <Checkbox
                            checked={checked}
                            onCheckedChange={(next) =>
                              setPicked(
                                next
                                  ? [...picked, item.id]
                                  : picked.filter((id) => id !== item.id),
                              )
                            }
                          />
                          <span className="min-w-0 flex-1 truncate">{item.name}</span>
                          {item.priority ? (
                            <span className="text-[0.6875rem] text-muted-foreground">{item.priority}</span>
                          ) : null}
                        </label>
                      );
                    })}
                  </div>
                ))
              )}
            </div>
            <div className="mt-4 flex items-center justify-between">
              <span className="text-[0.75rem] text-muted-foreground">
                {t("qa.flows.pickedCount", { n: picked.length })}
              </span>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" onClick={() => setPickerOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button size="sm" onClick={applyPick} disabled={casesFailed}>
                  {t("common.confirm")}
                </Button>
              </div>
            </div>
          </div>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <CenterMorphModal
        open={editing !== null}
        onOpenChange={(open) => {
          if (!open) setEditing(null);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={t("qa.flows.nodeSettings")}
          className="max-w-[520px]"
        >
          <div className="p-6">
            <h2 className="m-0 truncate text-lg font-semibold text-foreground">
              {t("qa.flows.nodeSettings")} · {editing?.name}
            </h2>
            <div className="mt-5 flex flex-col gap-4">
              <div className="grid grid-cols-2 gap-3">
                <Input
                  label={t("qa.flows.conditionVar")}
                  value={variable}
                  onChange={setVariable}
                  placeholder={t("qa.flows.conditionVarPlaceholder")}
                />
                <div className="flex flex-col gap-1.5">
                  <label
                    htmlFor="qa-flow-condition-op"
                    className="px-1 text-sm font-medium text-foreground"
                  >
                    {t("qa.flows.conditionOp")}
                  </label>
                  <SearchSelect
                    id="qa-flow-condition-op"
                    value={op}
                    onChange={(v) =>
                      setOp((v == null || v === "" ? "eq" : String(v)) as QaFlowConditionOp)
                    }
                    options={OPS.map((item) => ({ value: item.value, label: item.label }))}
                    placeholder={t("qa.flows.conditionOp")}
                    searchPlaceholder={t("common.search")}
                    className="h-9 rounded-lg border border-border bg-card px-2.5 text-[0.8125rem]"
                  />
                </div>
              </div>
              <Input
                label={t("qa.flows.conditionValue")}
                value={value}
                onChange={setValue}
                placeholder={t("qa.flows.conditionValuePlaceholder")}
              />
              <Input
                label={t("qa.flows.repeat")}
                value={repeat}
                onChange={setRepeat}
                type="number"
                min={1}
                max={99}
              />
              <div className="flex flex-col gap-1.5">
                <span className="px-1 text-sm font-medium text-foreground">
                  {t("qa.flows.dependencies")}
                </span>
                <MultiSelect value={deps} onValueChange={setDeps}>
                  <MultiSelectTrigger className="rounded-lg">
                    <MultiSelectValue placeholder={t("qa.flows.depsPlaceholder")} />
                    <MultiSelectInput
                      aria-label={t("common.search")}
                      placeholder={t("common.search")}
                      className="h-7 min-w-24 text-sm outline-none placeholder:text-muted-foreground"
                    />
                  </MultiSelectTrigger>
                  <MultiSelectContent>
                    <MultiSelectList>
                      {nodes
                        .filter((node) => node.case_id !== editing?.case_id)
                        .map((node) => (
                          <MultiSelectItem
                            key={node.case_id}
                            value={node.case_id}
                            textValue={node.name}
                          >
                            {node.name}
                          </MultiSelectItem>
                        ))}
                      <MultiSelectEmpty>{t("common.noData")}</MultiSelectEmpty>
                    </MultiSelectList>
                  </MultiSelectContent>
                </MultiSelect>
              </div>
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <Button size="sm" variant="outline" onClick={() => setEditing(null)}>
                {t("common.cancel")}
              </Button>
              <Button size="sm" onClick={saveSettings}>
                {t("qa.common.save")}
              </Button>
            </div>
          </div>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <CenterMorphModal
        open={runResult !== null}
        onOpenChange={(open) => {
          if (!open) setRunResult(null);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={t("qa.flows.multiBatchesTitle")}
          className="max-w-[560px]"
        >
          <div className="p-6" data-testid="qa-flow-multi-batches">
            <h2 className="m-0 text-lg font-semibold text-foreground">
              {t("qa.flows.multiBatchesTitle")}
            </h2>
            <p className="mt-1 text-[0.8125rem] text-muted-foreground">
              {t("qa.flows.multiBatchesDesc", { n: runResult?.batches.length ?? 0 })}
            </p>
            <ul className="m-0 mt-4 flex list-none flex-col gap-2 p-0">
              {runResult?.batches.map((batch) => (
                <li
                  key={batch.batch_id}
                  className="flex items-center justify-between gap-3 rounded-lg border border-border bg-card px-3 py-2"
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <span className="truncate text-[0.8125rem] font-medium">
                      {envLabel(t, batch.environment_name)}
                    </span>
                    <span className="font-mono text-[0.6875rem] text-muted-foreground">
                      {batch.batch_id.slice(0, 8)}
                    </span>
                  </span>
                  <Button size="sm" className="rounded-lg" onClick={() => openRunBatch(batch.batch_id)}>
                    {t("qa.flows.viewBatch")}
                  </Button>
                </li>
              ))}
            </ul>
            <div className="mt-5 flex justify-end">
              <Button variant="outline" size="sm" className="rounded-lg" onClick={() => setRunResult(null)}>
                {t("qa.common.close")}
              </Button>
            </div>
          </div>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <Drawer
        open={versionsOpen}
        onOpenChange={setVersionsOpen}
        ariaLabel={t("qa.flows.versions")}
        className="w-[min(560px,95vw)] max-w-[95vw] p-0"
      >
        <div className="flex h-full flex-col">
          <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-3">
            <h3 className="m-0 text-base font-semibold text-foreground">
              {t("qa.flows.versions")}
            </h3>
            <Button size="sm" variant="ghost" onClick={() => setVersionsOpen(false)}>
              {t("qa.common.close")}
            </Button>
          </div>
          <div className="flex-1 overflow-y-auto p-4">
            {versionsLoading ? (
              <p className="py-8 text-center text-sm text-muted-foreground">
                {t("common.loading")}
              </p>
            ) : versions.length === 0 ? (
              <p className="py-8 text-center text-sm text-muted-foreground">
                {t("common.noData")}
              </p>
            ) : (
              <ul className="m-0 flex list-none flex-col gap-2 p-0">
                {versions.map((item) => (
                  <li
                    key={item.version_no}
                    className="rounded-lg border border-border bg-card px-3 py-2"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="flex items-center gap-2">
                        <Badge tone={item.version_no === version ? "success" : "neutral"}>
                          v{item.version_no}
                        </Badge>
                        <span className="truncate text-sm font-medium">{item.name}</span>
                      </span>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={item.version_no === version}
                        onClick={() => void rollback(item.version_no)}
                      >
                        {t("qa.flows.rollback")}
                      </Button>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-2 text-[0.6875rem] text-muted-foreground">
                      <ChangeSourceBadge source={item.change_source} />
                      <span>
                        {item.node_count} {t("qa.flows.nodes")} / {item.edge_count}{" "}
                        {t("qa.flows.edges")}
                      </span>
                      <span className="font-mono" title={timeTitle(item.created_at)}>
                        {fmtTime(item.created_at)}
                      </span>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </Drawer>
    </Page>
  );
}
