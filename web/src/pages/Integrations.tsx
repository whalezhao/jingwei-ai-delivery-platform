import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, isAdmin } from "../api";
import { flashBall } from "../ball";
import { refreshAiBallEnabled, useAiBallEnabled } from "../aiball";
import type { MsgKey } from "../i18n";
import Page from "../Page";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge, { type BadgeTone } from "../ui/Badge";
import CopyText from "../ui/CopyText";
import { toast } from "../ui/toast";
import { confirm } from "../ui/confirm";
import InlineError from "../ui/InlineError";
import EmptyState from "../ui/EmptyState";
import ErrorState from "../ui/ErrorState";
import { Button } from "../components/motion/button/index";
import { fmtTime, timeTitle } from "../lib/time";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
import { Input } from "../components/motion/input";
import { Switch } from "../components/motion/switch";
import { refreshAmEnabled } from "../am";
import { useGroup } from "../group";
import { Drawer } from "../components/motion/drawer";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "../components/motion/tabs";

interface Paged<T> {
  items: T[];
  total: number;
}

const PAGE_SIZE = 20;

const VERDICT: Record<string, [BadgeTone, MsgKey]> = {
  pending: ["info", "integrations.verdict.pending"],
  approve: ["success", "integrations.verdict.approve"],
  modify: ["warning", "integrations.verdict.modify"],
  failed: ["danger", "integrations.verdict.failed"],
};

const FLOW: Record<string, [BadgeTone, MsgKey]> = {
  merged: ["success", "integrations.flow.merged"],
  conflict_notified: ["danger", "integrations.flow.conflict_notified"],
  hold_not_mergeable: ["warning", "integrations.flow.hold_not_mergeable"],
};

/** 分页表格的公共拉取：三个日志 Tab 结构一致，抽一个 hook 少写三遍。
 *  过滤（q / 研发组）变化时页状态回到第 1 页并只发一次请求；alive + 序号守卫丢弃过期响应。 */
function usePaged<T>(url: string, q: string, groupId?: number | null) {
  const { t } = useTranslation();
  const [data, setData] = useState<Paged<T>>({ items: [], total: 0 });
  const filterKey = `${url}\u0000${q}\u0000${groupId ?? ""}`;
  const [pageState, setPageState] = useState({ key: filterKey, page: 1 });
  const page = pageState.key === filterKey ? pageState.page : 1;
  const setPage = useCallback(
    (next: number) => setPageState({ key: filterKey, page: next }),
    [filterKey],
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const seqRef = useRef(0);
  useEffect(() => {
    let alive = true;
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    const qs = new URLSearchParams({
      page: String(page),
      page_size: String(PAGE_SIZE),
    });
    if (q) qs.set("q", q);
    if (groupId) qs.set("group_id", String(groupId));
    api<Paged<T>>(`${url}?${qs}`)
      .then((res) => {
        if (!alive || seq !== seqRef.current) return;
        setData(res);
      })
      .catch((e: any) => {
        if (!alive || seq !== seqRef.current) return;
        setError(e?.message || t("common.loadFailed"));
      })
      .finally(() => {
        if (alive && seq === seqRef.current) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [url, q, groupId, page, t, reloadTick]);
  const reload = useCallback(() => setReloadTick((n) => n + 1), []);
  return { data, page, setPage, loading, error, reload };
}

/** 日志检索框：300ms debounce 自动搜索（与 Tasks 统一），回车可立即生效，清空即查 */
function LogSearch({
  onChange,
  placeholder,
}: {
  onChange: (v: string) => void;
  placeholder: string;
}) {
  const [value, setValue] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => onChange(value.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [value, onChange]);
  return (
    <div className="mb-3 max-w-sm">
      <Input
        value={value}
        onChange={setValue}
        placeholder={placeholder}
        leftIcon={<Search />}
        compact
        onKeyDown={(e) => {
          if (e.key === "Enter") onChange(value.trim());
        }}
        rightIcon={
          value ? (
            <button
              type="button"
              aria-label="clear"
              onClick={() => {
                setValue("");
                onChange("");
              }}
            >
              <X />
            </button>
          ) : undefined
        }
      />
    </div>
  );
}

/** Webhook secret 默认掩码；显式点「显示」才呈现可复制的明文。 */
function SecretCell({ value }: { value: string }) {
  const { t } = useTranslation();
  const [shown, setShown] = useState(false);
  if (!shown) {
    return (
      <div className="flex items-center gap-2 py-1">
        <span aria-hidden className="font-mono text-xs tracking-widest text-muted-foreground">
          ••••••••
        </span>
        <button
          type="button"
          onClick={() => setShown(true)}
          aria-label={t("integrations.showSecret")}
          className="rounded-md border border-border px-2 py-0.5 text-xs text-primary transition-colors hover:bg-muted"
        >
          {t("integrations.showSecret")}
        </button>
      </div>
    );
  }
  return (
    <div className="flex items-center gap-2">
      <CopyText value={value} className="py-1" />
      <button
        type="button"
        onClick={() => setShown(false)}
        aria-label={t("integrations.hideSecret")}
        className="rounded-md border border-border px-2 py-0.5 text-xs text-muted-foreground transition-colors hover:bg-muted"
      >
        {t("integrations.hideSecret")}
      </button>
    </div>
  );
}

function Credentials() {
  const { t } = useTranslation();
  const [sum, setSum] = useState<any>(null);
  const [octo, setOcto] = useState<any>(null);
  const [tok, setTok] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [summary, octoState] = await Promise.all([
        api<any>("/api/integrations/summary"),
        api<any>("/api/integrations/octo"),
      ]);
      setSum(summary);
      setOcto(octoState);
    } catch (e: any) {
      setError(e?.message || t("common.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const clearOcto = async () => {
    const ok = await confirm({
      title: t("integrations.clearOctoConfirm"),
      description: t("integrations.clearOctoDesc"),
      confirmText: t("integrations.clearOcto"),
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    setSaveError(null);
    try {
      await api("/api/integrations/octo", {
        method: "PUT",
        body: JSON.stringify({ bot_token: "" }),
      });
      setTok("");
      setOcto(await api<any>("/api/integrations/octo"));
      toast.success(t("integrations.octoCleared"));
    } catch (e: any) {
      setSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setBusy(false);
    }
  };

  const saveOcto = async () => {
    setBusy(true);
    setSaveError(null);
    try {
      await api("/api/integrations/octo", {
        method: "PUT",
        body: JSON.stringify({ bot_token: tok }),
      });
      setTok("");
      const [octoState, g] = await Promise.all([
        api<any>("/api/integrations/octo"),
        api<{ items: any[]; error: string | null }>(
          "/api/integrations/octo-groups",
        ),
      ]);
      setOcto(octoState);
      if (g.error) setSaveError(g.error);
      else toast.success(t("integrations.octoConnected", { n: g.items.length, count: g.items.length }));
    } catch (e: any) {
      setSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setBusy(false);
    }
  };

  if (loading && !sum) {
    return (
      <div role="status" className="rounded-xl border border-border bg-card p-4 text-sm text-muted-foreground">
        {t("common.loading")}
      </div>
    );
  }
  if (!sum) {
    return (
      <InlineError
        message={error || t("common.loadFailed")}
        onRetry={() => void load()}
      />
    );
  }

  const columns: DataTableColumn<any>[] = [
    { title: t("integrations.colGroup"), dataIndex: "name" },
    {
      title: t("integrations.colSecret"),
      dataIndex: "webhook_secret",
      render: (v) => (v ? <SecretCell value={v} /> : "—"),
    },
    {
      title: t("integrations.colOctoBot"),
      dataIndex: "has_octo_bot_token",
      width: 130,
      render: (v) =>
        v ? (
          <Badge tone="success">{t("integrations.ownBot")}</Badge>
        ) : (
          <Badge>{t("integrations.globalBot")}</Badge>
        ),
    },
  ];

  return (
    <div className="rounded-xl border border-border bg-card p-4">
      {error ? (
        <InlineError className="mb-3" message={error} onRetry={() => void load()} />
      ) : null}
      <p className="m-0 flex flex-wrap items-center gap-2 text-sm text-foreground">
        {t("integrations.octoIntro")}
        {octo?.has_token ? (
          <Badge tone="success">
            {octo.source === "env"
              ? t("integrations.configuredEnv")
              : t("integrations.configured")}
          </Badge>
        ) : (
          <Badge tone="danger">{t("integrations.notConfigured")}</Badge>
        )}
        <span className="font-mono text-[0.6875rem] text-muted-foreground">
          API {octo?.api_url}
        </span>
      </p>
      <div className="my-4 flex max-w-[560px] flex-col gap-2 sm:flex-row sm:items-center">
        <Input
          type="password"
          value={tok}
          onChange={setTok}
          placeholder={
            octo?.has_token
              ? t("integrations.tokenPlaceholderSet")
              : t("integrations.tokenPlaceholderNew")
          }
          compact
          className="flex-1"
        />
        <Button
          size="sm"
          className="h-9 rounded-lg px-4 text-[0.8125rem]"
          onClick={saveOcto}
          disabled={busy}
        >
          {t("integrations.saveConnect")}
        </Button>
        {octo?.source === "db" ? (
          <Button
            size="sm"
            variant="outline"
            className="h-9 rounded-lg px-4 text-[0.8125rem] text-destructive"
            onClick={() => void clearOcto()}
            disabled={busy}
          >
            {t("integrations.clearOcto")}
          </Button>
        ) : null}
      </div>
      {saveError ? <InlineError className="mb-3" message={saveError} /> : null}
      <p className="m-0 text-sm text-foreground">
        {t("integrations.webhookIntro")}
      </p>
      <CopyText value={sum.webhook_url} className="my-2 max-w-[560px]" />
      <div className="mt-4">
        <DataTable
          rowKey="id"
          dataSource={sum.groups}
          columns={columns}
          rowHeight={56}
          emptyText={
            <EmptyState
              title={t("emptyStates.integrationsGroups.title")}
              description={t("emptyStates.integrationsGroups.description")}
            />
          }
        />
      </div>
    </div>
  );
}

function AgentMemoryConfig() {
  const { t } = useTranslation();
  const [cfg, setCfg] = useState<{
    url: string;
    source: "db" | "env";
    proxy_url: string;
    proxy_source: "db" | "env";
    enabled: boolean;
  } | null>(null);
  const [url, setUrl] = useState("");
  const [proxy, setProxy] = useState("");
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const c = await api<any>("/api/integrations/am");
      setCfg(c);
      setUrl(c.source === "db" ? c.url : "");
      setProxy(c.proxy_source === "db" ? c.proxy_url : "");
      setEnabled(c.enabled);
    } catch (e: any) {
      setError(e?.message || t("common.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);
  useEffect(() => {
    void load();
  }, [load]);

  const save = async () => {
    setBusy(true);
    setSaveError(null);
    try {
      const c = await api<any>("/api/integrations/am", {
        method: "PUT",
        body: JSON.stringify({ url, proxy_url: proxy, enabled }),
      });
      setCfg(c);
      setUrl(c.source === "db" ? c.url : "");
      setProxy(c.proxy_source === "db" ? c.proxy_url : "");
      setEnabled(c.enabled);
      refreshAmEnabled();
      toast.success(t("integrations.amSaved"));
    } catch (e: any) {
      setSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setBusy(false);
    }
  };

  if (loading && !cfg) {
    return (
      <div role="status" className="rounded-xl border border-border bg-card p-4 text-sm text-muted-foreground">
        {t("common.loading")}
      </div>
    );
  }
  if (!cfg) {
    return (
      <InlineError
        message={error || t("common.loadFailed")}
        onRetry={() => void load()}
      />
    );
  }
  return (
    <div className="rounded-xl border border-border bg-card p-4">
      {error ? (
        <InlineError className="mb-3" message={error} onRetry={() => void load()} />
      ) : null}
      <p className="m-0 flex flex-wrap items-center gap-2 text-sm text-foreground">
        {t("integrations.amIntro")}
        {cfg.enabled ? (
          <Badge tone={cfg.source === "db" ? "success" : "neutral"}>
            {cfg.source === "db"
              ? t("integrations.configured")
              : t("integrations.configuredEnv")}
          </Badge>
        ) : (
          <Badge>{t("integrations.amOff")}</Badge>
        )}
      </p>
      <div className="my-4 grid max-w-[560px] gap-3">
        <Input
          label={t("integrations.amHubLabel")}
          value={url}
          onChange={setUrl}
          placeholder={t("integrations.amPlaceholder")}
          compact
        />
        <Input
          label={t("integrations.amProxyLabel")}
          value={proxy}
          onChange={setProxy}
          placeholder={t("integrations.amPlaceholder")}
          compact
        />
        <div className="flex items-center gap-3">
          <Switch
            checked={enabled}
            onCheckedChange={(v) => {
              setEnabled(v);
              flashBall("13", 1800); // 惊讶
            }}
          />
          <span className="text-sm text-foreground">
            {t("integrations.amEnable")}
          </span>
        </div>
        {saveError ? <InlineError message={saveError} /> : null}
        <div>
          <Button
            size="sm"
            className="h-9 rounded-lg px-4 text-[0.8125rem]"
            onClick={save}
            disabled={busy}
          >
            {t("integrations.saveConnect")}
          </Button>
        </div>
      </div>
      <p className="m-0 text-xs text-muted-foreground">
        {t("integrations.amHint")}
      </p>
    </div>
  );
}

function AiMoodConfig() {
  const { t } = useTranslation();
  const on = useAiBallEnabled();
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  const toggle = async (v: boolean) => {
    setBusy(true);
    setSaveError(null);
    try {
      await api("/api/integrations/ai-ball", {
        method: "PUT",
        body: JSON.stringify({ enabled: v }),
      });
      refreshAiBallEnabled();
    } catch (e: any) {
      setSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="max-w-[560px]">
      <p className="mt-0 text-sm text-muted-foreground">
        {t("integrations.aiMoodIntro")}
      </p>
      <div className="mt-4 flex items-center gap-3">
        <Switch
          checked={!!on}
          disabled={on === null || busy || !isAdmin()}
          onCheckedChange={toggle}
        />
        <span className="text-sm text-foreground">
          {t("integrations.aiMoodEnable")}
        </span>
      </div>
      {saveError ? <InlineError className="mt-3" message={saveError} /> : null}
      <p className="mt-3 text-xs text-muted-foreground">
        {t("integrations.aiMoodHint")}
      </p>
    </div>
  );
}

function GitlabEvents() {
  const { t } = useTranslation();
  const { groupId, groups } = useGroup();
  const groupName = useMemo(
    () => new Map(groups.map((g) => [g.id, g.name])),
    [groups],
  );
  const [q, setQ] = useState("");
  const { data, page, setPage, loading, error, reload } = usePaged<any>(
    "/api/integrations/events",
    q,
    groupId,
  );
  const [payload, setPayload] = useState<any>(null);

  const columns: DataTableColumn<any>[] = [
    { title: "ID", dataIndex: "id", width: 70, sortable: true },
    {
      title: t("integrations.colEvent"),
      dataIndex: "event_type",
      width: 180,
      sortable: true,
      render: (v) => <Badge>{v}</Badge>,
    },
    {
      title: t("integrations.colGroupShort"),
      dataIndex: "group_id",
      width: 100,
      sortable: true,
      sortValue: (r) => groupName.get(r.group_id) || String(r.group_id ?? ""),
      render: (v) => groupName.get(v) || (v != null ? `#${v}` : "—"),
    },
    {
      title: t("integrations.colSummary"),
      render: (_, r) => {
        const a = r.payload?.object_attributes || {};
        return (
          a.title ||
          a.ref ||
          (r.payload?.project && r.payload.project.name) ||
          "—"
        );
      },
    },
    {
      title: t("integrations.colHandled"),
      dataIndex: "handled_at",
      width: 170,
      sortable: true,
      render: (v) =>
        v ? (
          <span className="font-mono text-[0.6875rem]" title={timeTitle(v)}>
            {fmtTime(v)}
          </span>
        ) : (
          t("integrations.unhandled")
        ),
    },
  ];

  return (
    <>
      <LogSearch onChange={setQ} placeholder={t("integrations.eventsPlaceholder")} />
      {error ? (
        <InlineError className="mb-3" message={error} onRetry={reload} />
      ) : null}
      <DataTable
        rowKey="id"
        dataSource={data.items}
        columns={columns}
        loading={loading}
        onRowClick={(r) => setPayload(r.payload)}
        serverPagination={{
          page,
          total: data.total,
          pageSize: PAGE_SIZE,
          onPageChange: setPage,
        }}
        emptyText={
          q.trim() ? (
            <EmptyState title={t("common.noResults")} />
          ) : (
            <EmptyState
              title={t("emptyStates.integrationsEvents.title")}
              description={t("emptyStates.integrationsEvents.description")}
            />
          )
        }
      />
      <CenterMorphModal
        open={payload != null}
        onOpenChange={(next) => {
          if (!next) setPayload(null);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={t("integrations.colSummary")}
          className="max-w-[720px]"
        >
          <div className="p-5">
            <pre className="m-0 max-h-[65vh] overflow-auto rounded-lg bg-muted/40 p-3 font-mono text-[0.6875rem] leading-5">
              {JSON.stringify(payload, null, 2)}
            </pre>
          </div>
        </CenterMorphModalContent>
      </CenterMorphModal>
    </>
  );
}

function NotifyLogs() {
  const { t } = useTranslation();
  const { groupId, groups } = useGroup();
  const groupName = useMemo(
    () => new Map(groups.map((g) => [g.id, g.name])),
    [groups],
  );
  const [q, setQ] = useState("");
  const { data, page, setPage, loading, error, reload } = usePaged<any>(
    "/api/integrations/notify-logs",
    q,
    groupId,
  );

  const columns: DataTableColumn<any>[] = [
    { title: "ID", dataIndex: "id", width: 70, sortable: true },
    {
      title: t("integrations.colGroupShort"),
      dataIndex: "group_id",
      width: 90,
      sortable: true,
      sortValue: (r) => groupName.get(r.group_id) || String(r.group_id ?? ""),
      render: (v) => groupName.get(v) || (v != null ? `#${v}` : "—"),
    },
    {
      title: t("integrations.colReason"),
      dataIndex: "reason",
      width: 160,
      sortable: true,
      render: (v) => <Badge>{v}</Badge>,
    },
    {
      title: t("integrations.colResult"),
      dataIndex: "ok",
      width: 100,
      sortable: true,
      render: (v) =>
        v ? (
          <Badge tone="success">{t("integrations.delivered")}</Badge>
        ) : (
          <Badge tone="danger">{t("integrations.verdict.failed")}</Badge>
        ),
    },
    {
      title: t("integrations.colContent"),
      dataIndex: "content",
      render: (v) => (
        <span className="truncate">
          {v}
        </span>
      ),
    },
    {
      title: "@",
      dataIndex: "mentioned_uids",
      width: 80,
      render: (v: any[]) => (v?.length ? v.length : "—"),
    },
    {
      title: t("integrations.colTime"),
      dataIndex: "created_at",
      width: 170,
      sortable: true,
      render: (v) => (
        <span className="font-mono text-[0.6875rem]" title={timeTitle(v)}>
          {fmtTime(v)}
        </span>
      ),
    },
  ];

  return (
    <>
      <LogSearch onChange={setQ} placeholder={t("integrations.notifyPlaceholder")} />
      {error ? (
        <InlineError className="mb-3" message={error} onRetry={reload} />
      ) : null}
      <DataTable
        rowKey="id"
        dataSource={data.items}
        columns={columns}
        loading={loading}
        serverPagination={{
          page,
          total: data.total,
          pageSize: PAGE_SIZE,
          onPageChange: setPage,
        }}
        emptyText={
          q.trim() ? (
            <EmptyState title={t("common.noResults")} />
          ) : (
            <EmptyState
              title={t("emptyStates.integrationsNotify.title")}
              description={t("emptyStates.integrationsNotify.description")}
            />
          )
        }
      />
    </>
  );
}

/** 列表里只展示一句话摘要：新版 summary 是完整 Markdown 报告，取结论行。 */
function briefSummary(s: string) {
  if (!s) return "";
  const line = s.split("\n").find((l) => l.includes("**评审结论**"));
  if (line)
    return line
      .replace(/^>\s*\*\*评审结论\*\*：/, "")
      .replace(/\*\*/g, "");
  return s.replace(/[#>*`_]/g, " ").replace(/\s+/g, " ").trim();
}

function MrReviews() {
  const { t } = useTranslation();
  const { groupId } = useGroup();
  const [q, setQ] = useState("");
  const [current, setCurrent] = useState<any>(null);
  const { data, page, setPage, loading, error, reload } = usePaged<any>(
    "/api/integrations/mr-reviews",
    q,
    groupId,
  );

  const columns: DataTableColumn<any>[] = [
    {
      title: "MR",
      width: 150,
      render: (_, r) => (
        <span className="font-mono text-[0.6875rem]">
          {r.project_path} !{r.mr_iid}
        </span>
      ),
    },
    {
      title: t("integrations.colTitle"),
      dataIndex: "title",
      sortable: true,
      render: (v) => (
        <span className="truncate">
          {v}
        </span>
      ),
    },
    {
      title: t("integrations.colVerdict"),
      dataIndex: "verdict",
      width: 120,
      sortable: true,
      render: (v, r) => {
        const pair = VERDICT[v];
        return (
          <Badge tone={pair?.[0] ?? "neutral"}>
            {pair ? t(pair[1]) : v}
            {r.gate ? `（CI ${r.gate.replace("ci:", "")}）` : ""}
          </Badge>
        );
      },
    },
    {
      title: t("integrations.colRelease"),
      dataIndex: "flow_state",
      width: 130,
      sortable: true,
      render: (v) => {
        if (!v) return <Badge>{t("integrations.pending")}</Badge>;
        const pair = FLOW[v];
        return (
          <Badge tone={pair?.[0] ?? "neutral"}>
            {pair ? t(pair[1]) : v}
          </Badge>
        );
      },
    },
    {
      title: t("integrations.colChanged"),
      dataIndex: "changed_files",
      width: 70,
      render: (v: any[]) => v?.length ?? 0,
    },
    {
      title: t("integrations.colSummary"),
      dataIndex: "summary",
      render: (v) => (
        <span className="truncate">{briefSummary(v)}</span>
      ),
    },
    {
      title: t("integrations.colCommit"),
      width: 100,
      render: (_, r) => (
        <span className="font-mono text-[0.6875rem]">{r.head_sha?.slice(0, 8)}</span>
      ),
    },
    {
      title: "",
      width: 90,
      render: (_, r) => (
        <Button
          size="sm"
          variant="ghost"
          className="rounded-lg"
          onClick={(e) => {
            e.stopPropagation();
            setCurrent(r);
          }}
        >
          {t("integrations.viewReport")}
        </Button>
      ),
    },
  ];

  return (
    <>
      <LogSearch onChange={setQ} placeholder={t("integrations.mrPlaceholder")} />
      {error ? (
        <InlineError className="mb-3" message={error} onRetry={reload} />
      ) : null}
      <DataTable
        rowKey="id"
        dataSource={data.items}
        columns={columns}
        loading={loading}
        onRowClick={(r) => setCurrent(r)}
        serverPagination={{
          page,
          total: data.total,
          pageSize: PAGE_SIZE,
          onPageChange: setPage,
        }}
        emptyText={
          q.trim() ? (
            <EmptyState title={t("common.noResults")} />
          ) : (
            <EmptyState
              title={t("emptyStates.integrationsMr.title")}
              description={t("emptyStates.integrationsMr.description")}
            />
          )
        }
      />
      <Drawer
        open={!!current}
        onOpenChange={(open) => {
          if (!open) setCurrent(null);
        }}
        ariaLabel={`${t("integrations.reportTitle")} · ${current?.project_path || ""} !${current?.mr_iid ?? ""}`}
        className="w-[min(1000px,96vw)] max-w-[96vw] p-0"
      >
        {current && (
          <div className="flex h-full min-h-0 flex-col">
            <div className="flex shrink-0 items-center justify-between gap-3 border-b border-border px-5 py-3">
              <div className="min-w-0">
                <h3 className="m-0 truncate text-base font-semibold text-foreground">
                  {t("integrations.reportTitle")} · {current.project_path} !{current.mr_iid}
                </h3>
                <p className="m-0 mt-0.5 truncate text-xs text-muted-foreground">
                  {current.title} · {current.head_sha?.slice(0, 8)}
                </p>
              </div>
              <button
                type="button"
                aria-label={t("common.close")}
                onClick={() => setCurrent(null)}
                className="grid size-7 shrink-0 place-items-center rounded-lg text-muted-foreground hover:bg-muted"
              >
                <X className="size-4" />
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
              <div className="md-body">
                <Markdown remarkPlugins={[remarkGfm]}>{current.summary || ""}</Markdown>
              </div>
            </div>
          </div>
        )}
      </Drawer>
    </>
  );
}

export default function Integrations() {
  const { t } = useTranslation();
  if (!isAdmin()) {
    return (
      <Page title={t("common.adminOnly")}>
        <ErrorState message={t("common.adminOnlyHint")} />
      </Page>
    );
  }
  return (
    <Page title={t("nav.integrations")} desc={t("integrations.desc")}>
      <Tabs defaultValue="cred" variant="segment">
        <TabsList className="mb-3">
          <TabsTrigger value="cred">{t("integrations.tabCred")}</TabsTrigger>
          <TabsTrigger value="events">{t("integrations.tabEvents")}</TabsTrigger>
          <TabsTrigger value="notify">{t("integrations.tabNotify")}</TabsTrigger>
          <TabsTrigger value="mr">{t("integrations.tabMr")}</TabsTrigger>
          <TabsTrigger value="am">Agent-Memory</TabsTrigger>
          <TabsTrigger value="mood">{t("integrations.tabAiMood")}</TabsTrigger>
        </TabsList>
        <TabsContent value="cred">
          <Credentials />
        </TabsContent>
        <TabsContent value="events">
          <GitlabEvents />
        </TabsContent>
        <TabsContent value="notify">
          <NotifyLogs />
        </TabsContent>
        <TabsContent value="mr">
          <MrReviews />
        </TabsContent>
        <TabsContent value="am">
          <AgentMemoryConfig />
        </TabsContent>
        <TabsContent value="mood">
          <AiMoodConfig />
        </TabsContent>
      </Tabs>
    </Page>
  );
}