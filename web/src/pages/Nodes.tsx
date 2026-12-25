import { useCallback, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { api, apiBaseUrl, isAdmin } from "../api";
import { usePolling } from "../hooks/usePolling";
import ErrorState from "../ui/ErrorState";
import InlineError from "../ui/InlineError";
import EmptyState from "../ui/EmptyState";
import Page from "../Page";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import Badge from "../ui/Badge";
import CopyText from "../ui/CopyText";
import { confirm } from "../ui/confirm";
import { useForm } from "../ui/form";
import { toast } from "../ui/toast";
import { Button } from "../components/motion/button/index";
import {
  CenterMorphModal,
  CenterMorphModalContent,
} from "../components/motion/center-morph-modal";
import { Input } from "../components/motion/input";
import { Tooltip } from "../components/motion/tooltip";
import { fmtTime, timeTitle } from "../lib/time";
import { groupProcesses, summarizeServers } from "./nodesModel";

interface Node {
  id: number;
  name: string;
  status: string;
  last_heartbeat: string | null;
  running_tasks: number;
  running_by_type?: Record<string, number> | null;
}

const PROCESS_LABEL_KEYS = {
  plan: "nodes.processPlan",
  dev: "nodes.processDev",
  review: "nodes.processReview",
  other: "nodes.processOther",
} as const;

export default function Nodes() {
  const { t } = useTranslation();
  const [rows, setRows] = useState<Node[]>([]);
  const [open, setOpen] = useState(false);
  const [created, setCreated] = useState<{ token: string; name: string } | null>(
    null,
  );
  const [tokenCopied, setTokenCopied] = useState(false);
  const form = useForm({ name: "" });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const data = await api<Node[]>("/api/runner-nodes");
      setRows(data);
      setError(null);
      setLastUpdated(Date.now());
    } catch (e: any) {
      setError(e?.message || t("common.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);
  usePolling(load, 10000, { immediate: true });

  const save = async () => {
    if (busy) return;
    setSaveError(null);
    if (
      !form.validate({
        name: { required: true, message: t("common.required") },
      })
    )
      return;
    setBusy(true);
    try {
      const d = await api<any>("/api/runner-nodes", {
        method: "POST",
        body: JSON.stringify(form.values),
      });
      setOpen(false);
      load();
      setTokenCopied(false);
      setCreated(d);
    } catch (e: any) {
      setSaveError(e?.message || t("common.saveFailed"));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (row: Node) => {
    const ok = await confirm({
      title: t("nodes.deleteConfirm", { name: row.name }),
      description: t("nodes.deleteDesc"),
      confirmText: t("common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await api(`/api/runner-nodes/${row.id}`, { method: "DELETE" });
      toast.success(t("common.deleted"));
      load();
    } catch (e: any) {
      toast.error(e.message);
    }
  };

  const columns: DataTableColumn<Node>[] = [
    {
      title: t("nodes.colName"),
      dataIndex: "name",
      sortable: true,
      render: (v) => <span className="font-mono text-[0.75rem]">{v}</span>,
    },
    {
      title: t("common.status"),
      dataIndex: "status",
      width: 110,
      sortable: true,
      render: (v) => (
        <Tooltip content={v === "online" ? t("nodes.onlineTip") : t("nodes.offlineTip")}>
          <span className="inline-flex">
            {v === "online" ? (
              <Badge tone="success">{t("nodes.online")}</Badge>
            ) : (
              <Badge>{t("nodes.offline")}</Badge>
            )}
          </span>
        </Tooltip>
      ),
    },
    {
      title: t("nodes.colProcesses"),
      dataIndex: "running_tasks",
      width: 320,
      sortable: true,
      render: (v, r) =>
        v ? (
          <div className="flex flex-wrap items-center gap-1.5">
            <Tooltip content={t("nodes.runningTip", { n: v, count: v })}>
              <span className="inline-flex">
                <Badge tone="info">{t("nodes.runningTag", { n: v })}</Badge>
              </span>
            </Tooltip>
            {groupProcesses(r.running_by_type).map((p) => (
              <Badge key={p.category}>
                {t(PROCESS_LABEL_KEYS[p.category], { n: p.n })}
              </Badge>
            ))}
          </div>
        ) : (
          "—"
        ),
    },
    {
      title: t("nodes.colHeartbeat"),
      dataIndex: "last_heartbeat",
      width: 150,
      sortable: true,
      render: (v) =>
        v ? (
          <span className="font-mono text-[0.75rem]" title={timeTitle(v)}>
            {fmtTime(v)}
          </span>
        ) : (
          "—"
        ),
    },
    {
      title: t("common.actions"),
      width: 100,
      render: (_, r) =>
        isAdmin() ? (
          <button
            type="button"
            onClick={() => remove(r)}
            aria-label={t("common.delete")}
            className="grid size-7 place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive"
          >
            <Trash2 className="size-3.5" />
          </button>
        ) : null,
    },
  ];

  const closeCreated = async () => {
    if (!created) return;
    if (!tokenCopied) {
      const ok = await confirm({
        title: t("nodes.closeUncopiedTitle"),
        description: t("nodes.closeUncopiedDesc"),
        confirmText: t("nodes.closeAnyway"),
        danger: true,
      });
      if (!ok) return;
    }
    setCreated(null);
  };

  const summary = summarizeServers(rows);
  const overview: [string, string | number][] = [
    [t("nodes.overviewOnline"), `${summary.online} / ${summary.total}`],
    [t("nodes.overviewProcesses"), summary.runningProcesses],
    [t("nodes.overviewIdle"), summary.idle],
  ];

  return (
    <Page
      title={t("nav.nodes")}
      desc={t("nodes.desc")}
      actions={
        isAdmin() ? (
          <Button
            size="sm"
            className="rounded-lg"
            onClick={() => {
              setSaveError(null);
              form.reset({ name: "" });
              setOpen(true);
            }}
          >
            <Plus className="size-4" />
            {t("nodes.new")}
          </Button>
        ) : null
      }
    >
      {error && rows.length === 0 ? (
        <ErrorState message={error} onRetry={load} />
      ) : (
        <>
          {error && rows.length > 0 ? (
            <InlineError
              className="mb-3"
              message={t("nodes.staleData", {
                time: lastUpdated
                  ? `${String(new Date(lastUpdated).getHours()).padStart(2, "0")}:${String(
                      new Date(lastUpdated).getMinutes(),
                    ).padStart(2, "0")}`
                  : "—",
              })}
              onRetry={load}
            />
          ) : null}
          <div className="mb-4 grid grid-cols-1 gap-4 rounded-xl border border-border bg-card p-4 sm:grid-cols-3">
            {overview.map(([label, value]) => (
              <div key={label} className="min-w-0">
                <div className="truncate text-xs text-muted-foreground">{label}</div>
                <div className="mt-0.5 text-[1.375rem] font-semibold tabular-nums leading-tight text-foreground">
                  {value}
                </div>
              </div>
            ))}
          </div>
          <DataTable<Node>
            rowKey="id"
            dataSource={rows}
            columns={columns}
            loading={loading}
            emptyText={
              <EmptyState
                title={t("emptyStates.nodes.title")}
                description={t("emptyStates.nodes.description")}
                action={
                  isAdmin() ? (
                    <Button
                      size="sm"
                      className="rounded-lg"
                      onClick={() => {
                        setSaveError(null);
                        form.reset({ name: "" });
                        setOpen(true);
                      }}
                    >
                      <Plus className="size-3.5" />
                      {t("nodes.new")}
                    </Button>
                  ) : undefined
                }
              />
            }
          />
        </>
      )}

      <CenterMorphModal
        open={open}
        onOpenChange={(next) => {
          if (!next) setOpen(false);
        }}
      >
        <CenterMorphModalContent
          ariaLabel={t("nodes.createTitle")}
          className="max-w-[420px]"
        >
          <form
            className="p-6"
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            <h2 className="m-0 text-lg font-semibold tracking-[-0.01em] text-foreground">
              {t("nodes.createTitle")}
            </h2>
            <div className="mt-5">
              <Input
                label={t("nodes.nameLabel")}
                value={form.values.name}
                onChange={(v) => form.set("name", v)}
                placeholder={t("nodes.namePlaceholder")}
                error={form.errors.name}
                autoFocus
                classNames={{ field: "rounded-lg" }}
              />
              {saveError ? <InlineError className="mt-3" message={saveError} /> : null}
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="rounded-lg"
                onClick={() => setOpen(false)}
              >
                {t("common.cancel")}
              </Button>
              <Button
                type="submit"
                size="sm"
                className="rounded-lg"
                disabled={busy}
              >
                {busy ? t("common.saving") : t("common.save")}
              </Button>
            </div>
          </form>
        </CenterMorphModalContent>
      </CenterMorphModal>

      <CenterMorphModal
        open={!!created}
        onOpenChange={(next) => {
          if (!next) void closeCreated();
        }}
      >
        <CenterMorphModalContent
          ariaLabel={t("nodes.createdTitle")}
          className="max-w-[560px]"
        >
          <div className="p-6">
            <h2 className="m-0 text-lg font-semibold tracking-[-0.01em] text-foreground">
              {t("nodes.createdTitle")}
            </h2>
            {created ? (
              <div className="mt-4 flex flex-col gap-2">
                <span className="text-[0.8125rem] text-muted-foreground">
                  {t("nodes.startCommand")}
                </span>
                <CopyText
                  value={t("nodes.startCommandValue", {
                    apiUrl: apiBaseUrl(),
                    token: created.token,
                    name: created.name,
                  })}
                  onCopy={() => setTokenCopied(true)}
                />
              </div>
            ) : null}
            <div className="mt-6 flex justify-end">
              <Button
                size="sm"
                className="rounded-lg"
                onClick={() => void closeCreated()}
              >
                {t("common.close")}
              </Button>
            </div>
          </div>
        </CenterMorphModalContent>
      </CenterMorphModal>
    </Page>
  );
}