import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { RotateCcw, Search } from "lucide-react";
import { useTranslation } from "react-i18next";
import { api, isAdmin } from "../api";
import i18n, { type MsgKey } from "../i18n";
import { useGroup } from "../group";
import Page from "../Page";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge, { type BadgeTone } from "../ui/Badge";
import ErrorState from "../ui/ErrorState";
import SearchSelect from "../ui/SearchSelect";
import { usePolling } from "../hooks/usePolling";
import { toast } from "../ui/toast";
import { confirm } from "../ui/confirm";
import { Input } from "../components/motion/input";
import { fmtTime, timeTitle } from "../lib/time";

interface Task {
  id: number;
  requirement_id: number;
  // 多仓任务：所属仓；后端未上线时为空，列里显示 —
  system_id?: number;
  system_name?: string | null;
  code: string;
  title: string | null;
  scope: string | null;
  status: string;
  creator_id: number;
  branch: string | null;
  mr_iid: number | null;
  mr_url: string | null;
  runner_name: string | null;
  error: string | null;
  /** 派发失败的原因（未绑定 GitLab 等）；有值说明任务还停在 pending */
  dispatch_error?: string | null;
  /** 自动重试次数（仅可恢复失败）；耗尽后保持 failed，原因见 error */
  retry_count?: number;
  created_at: string | null;
  /** 详情页含需求文档/方案正文，非认领人后端 403 —— 入口直接灰掉 */
  can_open: boolean;
}

/** 过程事件（任务详情页 AI 工作进展渲染用；parent 为空 = 主 Agent，否则为子 Agent 泳道） */
export interface TaskEvent {
  seq: number;
  kind: string;
  text?: string;
  name?: string;
  input?: string;
  content?: string;
  is_error?: boolean;
  parent?: string;
  id?: string;
}

export const STATUS: Record<string, [BadgeTone, MsgKey]> = {
  pending: ["neutral", "tasks.status.pending"],
  queued: ["info", "tasks.status.queued"],
  running: ["info", "tasks.status.running"],
  pushed: ["info", "tasks.status.pushed"],
  mr_created: ["success", "tasks.status.mr_created"],
  reviewing: ["success", "tasks.status.reviewing"],
  cicd: ["info", "tasks.status.cicd"],
  done: ["success", "tasks.status.done"],
  failed: ["danger", "tasks.status.failed"],
};

/** 任务详情 / 需求详情都含需求文档与方案正文：can_open=false 时不给入口，点也不跳 */
function openOrTell(r: Task, to: string, label: string, className?: string) {
  return r.can_open ? (
    <Link to={to} className={className}>
      {label}
    </Link>
  ) : (
    <button
      type="button"
      className={className}
      onClick={() => toast.info(i18n.t("errors.denied"))}
    >
      {label}
    </button>
  );
}

export default function Tasks() {
  const { t } = useTranslation();
  const { groupId, projectId, groups, systems } = useGroup();
  const [rows, setRows] = useState<Task[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadErr, setLoadErr] = useState("");
  const [systemFilter, setSystemFilter] = useState<number | undefined>();
  const [status, setStatus] = useState<string | undefined>();
  const [keyword, setKeyword] = useState("");
  const [draft, setDraft] = useState("");
  const [dispatching, setDispatching] = useState<number | null>(null);

  const load = useCallback(async () => {
    const p = new URLSearchParams();
    if (groupId) p.set("group_id", String(groupId));
    if (projectId) p.set("project_id", String(projectId));
    if (systemFilter) p.set("system_id", String(systemFilter));
    if (status) p.set("status", status);
    if (keyword.trim()) p.set("q", keyword.trim());
    try {
      const list = await api<Task[]>(`/api/dev-tasks?${p}`);
      setRows(list);
      setLoadErr("");
    } catch (e: any) {
      setLoadErr(e?.message || t("common.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [groupId, projectId, systemFilter, status, keyword, t]);
  useEffect(() => {
    load();
  }, [load]);
  usePolling(load, 5000); // 状态自动刷新（不可见暂停、不重叠）
  // 搜索统一 300ms debounce；回车仍可立即搜索
  useEffect(() => {
    const timer = window.setTimeout(() => setKeyword(draft.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [draft]);

  const meId = Number(localStorage.getItem("vega_me"));
  const canRedispatch = (r: Task) =>
    (r.status === "pending" || r.status === "failed") &&
    (r.creator_id === meId || isAdmin());

  const redispatch = async (r: Task) => {
    if (dispatching != null) return;
    const ok = await confirm({
      title: t("taskDetail.redispatchConfirmTitle"),
      description: t("taskDetail.redispatchConfirmDesc"),
      confirmText: t("taskDetail.redispatch"),
      danger: true,
    });
    if (!ok) return;
    setDispatching(r.id);
    try {
      await api(`/api/dev-tasks/${r.id}/dispatch`, { method: "POST" });
      toast.success(t("taskDetail.redispatchDone"));
      await load();
    } catch (e: any) {
      toast.error(t("common.actionFailed"), e?.message || String(e));
    } finally {
      setDispatching(null);
    }
  };
  // 全局条件变了，表格内的系统筛选可能已不在范围内
  useEffect(() => {
    setSystemFilter(undefined);
  }, [groupId, projectId]);

  const scopedSystems = systems.filter(
    (s) =>
      (!groupId || s.group_id === groupId) &&
      (!projectId || groups.find((g) => g.id === s.group_id)?.project_id === projectId)
  );

  const columns: DataTableColumn<Task>[] = [
    {
      title: t("tasks.colCode"),
      dataIndex: "code",
      width: 144,
      sortable: true,
      render: (v, r) => openOrTell(r, `/tasks/${r.id}`, v, "font-mono text-[0.75rem] text-primary"),
    },
    {
      title: t("tasks.colTitle"),
      dataIndex: "title",
      width: 252,
      sortable: true,
      sortValue: (r) => r.scope || r.title || "",
      render: (v, r) => <span className="truncate">{r.scope || v || "—"}</span>,
    },
    {
      title: t("tasks.colRequirement"),
      dataIndex: "requirement_id",
      width: 90,
      render: (v, r) => openOrTell(r, `/reqs/${v}`, t("tasks.viewRequirement"), "text-primary"),
    },
    {
      title: `${t("tasks.colSystem")} / ${t("tasks.colRunner")}`,
      dataIndex: "system_name",
      width: 140,
      sortable: true,
      render: (v, r) => (
        <span className="flex min-w-0 flex-col">
          <span className="truncate">{v || (r.system_id ? `#${r.system_id}` : "—")}</span>
          <span className="truncate text-[0.6875rem] text-muted-foreground">{r.runner_name || "—"}</span>
        </span>
      ),
    },
    {
      title: t("common.status"),
      dataIndex: "status",
      width: 112,
      sortable: true,
      render: (v, r) => {
        const pair = STATUS[v];
        const blocked = (v === "pending" || v === "failed") && !!r.dispatch_error;
        return (
          <span className="flex flex-col gap-0.5">
            <Badge tone={blocked ? "danger" : (pair?.[0] ?? "neutral")}>
              {pair ? t(pair[1]) : v}
            </Badge>
            {blocked ? (
              <span
                className="truncate text-[0.6875rem] text-destructive"
                title={r.dispatch_error ?? ""}
              >
                {r.dispatch_error}
              </span>
            ) : null}
          </span>
        );
      },
    },
    {
      title: `${t("tasks.colBranch")} / MR`,
      dataIndex: "branch",
      width: 140,
      sortable: true,
      render: (v, r) => (
        <span className="flex min-w-0 flex-col">
          <span className="truncate font-mono text-[0.75rem]" title={v ?? ""}>
            {v || "—"}
          </span>
          {r.mr_iid ? (
            r.mr_url ? (
              <a
                href={r.mr_url}
                target="_blank"
                rel="noreferrer"
                className="font-mono text-[0.75rem] text-primary"
              >
                !{r.mr_iid}
              </a>
            ) : (
              <span className="font-mono text-[0.75rem]">!{r.mr_iid}</span>
            )
          ) : null}
        </span>
      ),
    },
    {
      title: t("tasks.colError"),
      dataIndex: "error",
      width: 96,
      render: (v) =>
        v ? (
          <span className="truncate text-[0.75rem] text-destructive" title={v}>
            {v}
          </span>
        ) : (
          "—"
        ),
    },
    {
      title: t("tasks.colCreated"),
      dataIndex: "created_at",
      width: 112,
      sortable: true,
      render: (v) =>
        v ? (
          <span className="font-mono text-[0.6875rem]" title={timeTitle(v)}>
            {fmtTime(v)}
          </span>
        ) : (
          "—"
        ),
    },
    {
      title: t("common.actions"),
      width: 136,
      render: (_, r) => (
        <span className="flex items-center gap-2">
          {openOrTell(r, `/tasks/${r.id}`, t("tasks.detail"), "text-primary")}
          {canRedispatch(r) && (
            <button
              type="button"
              className="inline-flex items-center gap-1 text-[0.75rem] text-primary hover:underline disabled:opacity-50"
              disabled={dispatching === r.id}
              onClick={(e) => {
                e.stopPropagation();
                void redispatch(r);
              }}
            >
              <RotateCcw className="size-3" />
              {t("taskDetail.redispatch")}
            </button>
          )}
        </span>
      ),
    },
  ];

  return (
    <Page title={t("nav.tasks")} desc={t("tasks.desc")}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <SearchSelect
          value={systemFilter}
          onChange={(v) => setSystemFilter(v == null ? undefined : Number(v))}
          placeholder={t("tasks.filterSystem")}
          clearable
          options={scopedSystems.map((s) => ({ value: s.id, label: `${s.path}（${s.code_prefix}）` }))}
          className="w-[260px]"
        />
        <SearchSelect
          value={status}
          onChange={(v) => setStatus(v == null ? undefined : String(v))}
          placeholder={t("tasks.filterStatus")}
          clearable
          options={Object.entries(STATUS).map(([k, v]) => ({ value: k, label: t(v[1]) }))}
          className="w-[140px]"
        />
        <Input
          value={draft}
          onChange={setDraft}
          onKeyDown={(e) => {
            if (e.key === "Enter") setKeyword(draft.trim());
          }}
          placeholder={t("tasks.searchPlaceholder")}
          leftIcon={<Search />}
          compact
          className="w-[260px]"
        />
      </div>
      {loadErr ? (
        <ErrorState message={loadErr} onRetry={() => { setLoadErr(""); setLoading(true); load(); }} />
      ) : (
        <DataTable<Task>
          rowKey="id"
          loading={loading}
          dataSource={rows}
          columns={columns}
          emptyText={t("common.noData")}
          resetPageKey={`${groupId ?? ""}|${projectId ?? ""}|${systemFilter ?? ""}|${status ?? ""}|${keyword}`}
        />
      )}
    </Page>
  );
}