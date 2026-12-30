import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { PlaygroundStatusBadge, QaNav, useHiddenPolling } from "./qa/kit";
import { ExternalLink, MonitorPlay, Play, RefreshCw, Square, Trash2, Unplug } from "lucide-react";
import Page from "../Page";
import { useGroup } from "../group";
import { mergeSearchParams } from "../lib/searchParams";
import {
  closeQaPlaygroundSession,
  completeQaPlaygroundSession,
  createQaPlaygroundSession,
  getQaPlaygroundPool,
  getQaPlaygroundSession,
  keepaliveQaPlaygroundSession,
  listQaEnvironments,
  qaBase,
  releaseQaPlaygroundSlot,
  releaseMyQaPlaygroundSessions,
  type QaEnv,
  type QaPlaygroundDebugger,
  type QaPlaygroundHistory,
  type QaPlaygroundPool,
  type QaPlaygroundPrompt,
  type QaPlaygroundSessionRef,
  type QaPlaygroundSessionStatus,
} from "../qa";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/motion/tabs";
import { Card } from "./qa/kit";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge from "../ui/Badge";
import SearchSelect from "../ui/SearchSelect";
import { Input } from "../components/motion/input";
import { Button } from "../components/motion/button/index";
import { toast } from "../ui/toast";
import { confirm } from "../ui/confirm";
import { fmtTime, timeTitle } from "../lib/time";

function absolute(url: string) {
  if (/^https?:\/\//.test(url)) return url;
  return `${qaBase}${url.startsWith("/") ? "" : "/"}${url}`;
}

export default function QaPlayground() {
  const { t } = useTranslation();
  const { projects, projectId, setProjectId } = useGroup();
  const [sp, setSp] = useSearchParams();
  const tab = sp.get("tab") === "pool" ? "pool" : "session";
  const setTab = (next: string) => {
    setSp((prev) => mergeSearchParams(prev, { tab: next === "session" ? null : next }));
  };

  const [environments, setEnvironments] = useState<QaEnv[]>([]);
  const [envId, setEnvId] = useState<string | null>(null);
  const [pageUrl, setPageUrl] = useState("");
  const [starting, setStarting] = useState(false);
  const [session, setSession] = useState<QaPlaygroundSessionRef | null>(null);
  const [status, setStatus] = useState<QaPlaygroundSessionStatus | null>(null);
  const [replay, setReplay] = useState<QaPlaygroundPrompt[]>([]);

  const [pool, setPool] = useState<QaPlaygroundPool | null>(null);
  const [poolLoading, setPoolLoading] = useState(false);

  useEffect(() => {
    setSession(null);
    setStatus(null);
    setReplay([]);
    setEnvId(null);
    setEnvironments([]);
    if (projectId == null) return;
    listQaEnvironments(projectId)
      .then((list) => {
        setEnvironments(list);
        const preferred = list.find((item) => item.is_default) ?? list[0];
        setEnvId(preferred?.id ?? null);
      })
      .catch((error: any) => toast.error(error.message));
  }, [projectId]);

  const sessionUrl = session ? absolute(session.url) : "";

  useEffect(() => {
    if (!session) return;
    let alive = true;
    getQaPlaygroundSession(session.id)
      .then((next) => alive && setStatus(next))
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [session]);

  // 会话状态轮询：页面不可见时暂停，上一次未返回不重入
  useHiddenPolling(
    () => {
      if (!session) return;
      return getQaPlaygroundSession(session.id)
        .then((next) => setStatus(next))
        .catch(() => {});
    },
    5000,
    !!session,
  );

  // keepalive 心跳不能因标签页隐藏而停发（远端会话会过期）
  useHiddenPolling(
    () => {
      if (!session) return;
      return keepaliveQaPlaygroundSession(session.id).catch(() => {});
    },
    60_000,
    !!session,
    { hiddenPause: false },
  );

  const loadPool = async () => {
    setPoolLoading(true);
    try {
      setPool(await getQaPlaygroundPool());
    } catch (error: any) {
      toast.error(error.message);
    } finally {
      setPoolLoading(false);
    }
  };

  useEffect(() => {
    if (tab === "pool") void loadPool();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab]);

  const start = async () => {
    if (projectId == null) {
      toast.error(t("qa.flows.pickProjectHint"));
      return;
    }
    setStarting(true);
    try {
      const result = await createQaPlaygroundSession({
        projectId,
        environmentId: envId,
        pageUrl: pageUrl.trim() || null,
      });
      setReplay(result.replay?.prompts ?? []);
      if (result.session) {
        setSession(result.session);
        setStatus({ status: "starting" });
        toast.success(result.existing ? t("qa.playground.reused") : t("qa.playground.created"));
      } else {
        toast.warning(t("qa.playground.noSlot"));
      }
    } catch (error: any) {
      toast.error(error.message);
    } finally {
      setStarting(false);
    }
  };

  const finish = async () => {
    if (!session) return;
    try {
      await completeQaPlaygroundSession(session.id);
      toast.success(t("qa.playground.completed"));
      setSession(null);
      setStatus(null);
      setReplay([]);
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const close = async () => {
    if (!session) return;
    const ok = await confirm({
      title: t("qa.playground.closeTitle"),
      description: t("qa.playground.closeDesc"),
      confirmText: t("qa.common.close"),
      danger: true,
    });
    if (!ok) return;
    try {
      await closeQaPlaygroundSession(session.id);
      setSession(null);
      setStatus(null);
      setReplay([]);
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const releaseAll = async () => {
    const ok = await confirm({
      title: t("qa.playground.releaseMineTitle"),
      description: t("qa.playground.releaseMineDesc"),
      confirmText: t("qa.playground.release"),
      danger: true,
    });
    if (!ok) return;
    try {
      const result = await releaseMyQaPlaygroundSessions();
      toast.success(t("qa.playground.released", { n: result.released }));
      void loadPool();
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const releaseSlot = async (row: QaPlaygroundDebugger) => {
    const ok = await confirm({
      title: t("qa.playground.releaseTitle"),
      description: t("qa.playground.releaseDesc", { c: row.container, s: row.slot }),
      confirmText: t("qa.playground.release"),
      danger: true,
    });
    if (!ok) return;
    try {
      await releaseQaPlaygroundSlot(row.container, row.slot);
      toast.success(t("qa.playground.releasedOne"));
      void loadPool();
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const debuggerCols: DataTableColumn<QaPlaygroundDebugger>[] = useMemo(
    () => [
      {
        title: t("qa.playground.slot"),
        width: 92,
        render: (_, row) => (
          <span className="font-mono text-[0.75rem]">
            #{row.container}-{row.slot}
          </span>
        ),
      },
      {
        title: t("qa.common.status"),
        dataIndex: "status",
        width: 92,
        render: (value) => <PlaygroundStatusBadge status={value} />,
      },
      {
        title: t("qa.playground.owner"),
        dataIndex: "owner",
        render: (value, row) => (
          <span className="truncate text-[0.75rem]">
            {value || "—"}
            {row.label ? <span className="text-muted-foreground"> · {row.label}</span> : null}
          </span>
        ),
      },
      {
        title: t("qa.playground.startedAt"),
        dataIndex: "started_at",
        width: 136,
        render: (value) => (
          <span className="font-mono text-[0.6875rem]" title={timeTitle(value)}>
            {fmtTime(value)}
          </span>
        ),
      },
      {
        title: t("qa.common.actions"),
        width: 72,
        render: (_, row) =>
          row.can_release ? (
            <Button size="sm" variant="outline" onClick={() => void releaseSlot(row)}>
              {t("qa.playground.release")}
            </Button>
          ) : (
            <span className="text-[0.75rem] text-muted-foreground">—</span>
          ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t],
  );

  const historyCols: DataTableColumn<QaPlaygroundHistory>[] = useMemo(
    () => [
      {
        title: t("qa.playground.slot"),
        width: 86,
        render: (_, row) => (
          <span className="font-mono text-[0.75rem]">
            #{row.container}-{row.slot}
          </span>
        ),
      },
      {
        title: t("qa.playground.owner"),
        render: (_, row) => <span className="truncate text-[0.75rem]">{row.label || "—"}</span>,
      },
      {
        title: t("qa.playground.reason"),
        dataIndex: "reason",
        width: 110,
        render: (value) => (
          <span className="truncate text-[0.75rem] text-muted-foreground">{value || "—"}</span>
        ),
      },
      {
        title: t("qa.playground.startedAt"),
        dataIndex: "startedAt",
        width: 140,
        render: (value) => (
          <span className="font-mono text-[0.6875rem]" title={timeTitle(value)}>
            {fmtTime(value)}
          </span>
        ),
      },
    ],
    [t],
  );

  return (
    <Page
      fit={tab === "pool"}
      title={t("qa.playground.title")}
      desc={t("qa.playground.desc")}
      actions={
        <Button size="sm" variant="outline" onClick={() => void loadPool()}>
          <RefreshCw className="size-3.5" />
          {t("qa.common.refresh")}
        </Button>
      }
    >
      <QaNav />
      <Tabs
        value={tab}
        onValueChange={setTab}
        variant="segment"
        className={tab === "pool" ? "flex min-h-0 flex-1 flex-col" : undefined}
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <TabsList wrapperClassName="min-w-0 flex-1 max-sm:basis-full">
            <TabsTrigger value="session">{t("qa.playground.tabSession")}</TabsTrigger>
            <TabsTrigger value="pool">{t("qa.playground.tabPool")}</TabsTrigger>
          </TabsList>
          <div className="flex min-w-0 items-center gap-2 max-sm:w-full">
            <span className="shrink-0 text-[0.75rem] text-muted-foreground">
              {t("qa.flows.project")}
            </span>
            <div className="min-w-0 w-[260px] max-sm:w-auto max-sm:flex-1">
              <SearchSelect
                value={projectId}
                onChange={(value) => setProjectId(value == null ? null : Number(value))}
                options={projects.map((project) => ({
                  value: project.id,
                  label: project.code ? `${project.name}（${project.code}）` : project.name,
                }))}
                placeholder={t("qa.flows.pickProject")}
                className="w-full"
              />
            </div>
          </div>
        </div>

        <TabsContent value="session" className="mt-0">
          <div className="mt-4 rounded-xl border border-border bg-card p-4">
            <div className="grid gap-3 md:grid-cols-[220px_1fr_auto] md:items-end">
              <div className="flex flex-col gap-1.5">
                <span className="px-1 text-sm font-medium text-foreground">
                  {t("qa.playground.environment")}
                </span>
                <SearchSelect
                  value={envId}
                  onChange={(value) => setEnvId(value == null ? null : String(value))}
                  options={environments.map((env) => ({
                    value: env.id,
                    label: env.name,
                  }))}
                  placeholder={t("qa.playground.noEnv")}
                  clearable
                  className="w-full"
                />
              </div>
              <Input
                label={t("qa.playground.pageUrl")}
                value={pageUrl}
                onChange={setPageUrl}
                placeholder={t("qa.playground.pageUrlPlaceholder")}
              />
              <Button
                size="sm"
                className="h-9 rounded-lg px-4 text-[0.8125rem]"
                disabled={starting || projectId == null}
                onClick={() => void start()}
              >
                <Play className="size-3.5" />
                {session ? t("qa.playground.restart") : t("qa.playground.start")}
              </Button>
            </div>
            <p className="mt-2 text-[0.6875rem] text-muted-foreground">{t("qa.playground.hint")}</p>
          </div>

          {!session ? (
            <div className="mt-3 rounded-xl border border-dashed border-border bg-card px-6 py-16 text-center">
              <MonitorPlay className="mx-auto size-9 text-muted-foreground" />
              <p className="mt-3 text-sm text-muted-foreground">{t("qa.playground.empty")}</p>
            </div>
          ) : (
            <div className="mt-3 overflow-hidden rounded-xl border border-border bg-card">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2">
                <div className="flex items-center gap-2 text-[0.75rem]">
                  <PlaygroundStatusBadge status={status?.status} />
                  <span className="font-mono text-muted-foreground">{session.id.slice(0, 8)}</span>
                  {status?.error ? <span className="text-destructive">{status.error}</span> : null}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => window.open(sessionUrl, "_blank", "noopener")}
                  >
                    <ExternalLink className="size-3.5" />
                    {t("qa.playground.openWindow")}
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => void finish()}>
                    <Square className="size-3.5" />
                    {t("qa.playground.complete")}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    className="text-destructive"
                    onClick={() => void close()}
                  >
                    <Trash2 className="size-3.5" />
                    {t("qa.common.close")}
                  </Button>
                </div>
              </div>
              <iframe
                key={session.id}
                title={t("qa.playground.title")}
                src={sessionUrl}
                className="h-[calc(100vh-360px)] min-h-[420px] w-full bg-background"
                allow="clipboard-read; clipboard-write"
              />
              {replay.length > 0 ? (
                <div className="border-t border-border px-4 py-3">
                  <div className="mb-2 flex items-center gap-2 text-[0.75rem] font-medium text-foreground">
                    <Unplug className="size-3.5" />
                    {t("qa.playground.replay", { n: replay.length })}
                  </div>
                  <ol className="m-0 max-h-40 list-none overflow-y-auto p-0">
                    {replay.map((item, index) => (
                      <li
                        key={`${item.node}-${index}`}
                        className="flex gap-2 border-b border-border/60 py-1 text-[0.6875rem] last:border-b-0"
                      >
                        <span className="w-6 shrink-0 font-mono text-muted-foreground">
                          {index + 1}
                        </span>
                        <span className="w-24 shrink-0 truncate font-mono text-primary">
                          {item.node}
                        </span>
                        <span className="min-w-0 flex-1 truncate text-muted-foreground">
                          {item.prompt || item.reason || item.type}
                          {item.ms ? ` · ${item.ms}ms` : ""}
                        </span>
                      </li>
                    ))}
                  </ol>
                </div>
              ) : null}
            </div>
          )}
        </TabsContent>

        <TabsContent value="pool" className="mt-0 flex min-h-0 flex-1 flex-col">
          <div className="mb-3 grid shrink-0 grid-cols-2 gap-2 md:grid-cols-5">
            {[
              [t("qa.playground.total"), pool?.total, "neutral"],
              [t("qa.playground.busy"), pool?.busy, "info"],
              [t("qa.playground.idle"), pool?.idle, "success"],
              [t("qa.playground.offline"), pool?.offline, "danger"],
            ].map(([label, value, tone]) => (
              <div
                key={String(label)}
                className="rounded-lg border border-border bg-card px-3 py-2"
              >
                <div className="text-[0.6875rem] text-muted-foreground">{label}</div>
                <div className="mt-0.5 flex items-center gap-2">
                  <span className="text-xl font-semibold">{value ?? "—"}</span>
                  <Badge tone={tone as any}>{label}</Badge>
                </div>
              </div>
            ))}
            <div className="flex items-center md:items-end">
              <Button size="sm" variant="outline" onClick={() => void releaseAll()}>
                {t("qa.playground.releaseMine")}
              </Button>
            </div>
          </div>
          <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 xl:grid-cols-[1.3fr_1fr] max-xl:[flex:none]">
            <Card
              title={t("qa.playground.tabPool")}
              className="flex min-h-0 flex-col overflow-hidden"
              headerClassName="shrink-0 py-2"
              bodyClassName="flex min-h-0 flex-1 flex-col p-0"
            >
              <DataTable<QaPlaygroundDebugger>
                rowKey={(row) => `${row.container}-${row.slot}`}
                dataSource={pool?.debuggers ?? []}
                columns={debuggerCols}
                loading={poolLoading}
                fill
                className="min-h-0 flex-1 rounded-none border-0"
                emptyText={t("common.noData")}
              />
            </Card>
            <Card
              title={t("qa.playground.recent")}
              className="flex min-h-0 flex-col overflow-hidden"
              headerClassName="shrink-0 py-2"
              bodyClassName="flex min-h-0 flex-1 flex-col p-0"
            >
              <DataTable<QaPlaygroundHistory>
                rowKey={(row) => row.id}
                dataSource={pool?.recent ?? []}
                columns={historyCols}
                fill
                className="min-h-0 flex-1 rounded-none border-0"
                emptyText={t("common.noData")}
              />
            </Card>
          </div>
        </TabsContent>
      </Tabs>
    </Page>
  );
}
