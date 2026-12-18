import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { ArrowLeft, ChevronRight, X } from "lucide-react";
import dayjs from "dayjs";
import { api, token } from "../api";
import Badge from "../ui/Badge";
import ErrorState from "../ui/ErrorState";
import Page from "../ui/Page";
import { Loader } from "../components/motion/loader";
import { Drawer } from "../components/motion/drawer";

interface TimelineEvent {
  id: string;
  kind: "requirement" | "plan";
  ref_id: number;
  name: string;
  version: number;
  time: string | null;
  requirement_id: number;
  requirement_code: string;
  requirement_title: string;
  filename: string | null;
}

interface TimelineData {
  system: { id: number; name: string; path: string; code_prefix: string | null };
  events: TimelineEvent[];
}

type DocView = { kind: "md" | "txt" | "html"; value: string };

/** 系统详情：把系统下已定稿的需求文档与方案按时间倒序排成时间线，点击只读打开。 */
export default function SystemDetail() {
  const { id } = useParams();
  const nav = useNavigate();
  const { t } = useTranslation();
  const [data, setData] = useState<TimelineData | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [selected, setSelected] = useState<TimelineEvent | null>(null);
  const [doc, setDoc] = useState<DocView | null>(null);
  const [docLoading, setDocLoading] = useState(false);
  const [docErr, setDocErr] = useState("");

  const load = () => {
    setLoading(true);
    setErr("");
    api<TimelineData>(`/api/systems/${id}/timeline`)
      .then(setData)
      .catch((e: any) => setErr(e.message || String(e)))
      .finally(() => setLoading(false));
  };

  useEffect(load, [id]);

  useEffect(() => {
    if (!selected) return;
    let alive = true;
    setDoc(null);
    setDocErr("");
    setDocLoading(true);
    (async () => {
      try {
        if (selected.kind === "plan") {
          const c = await api<{ content: string }>(
            `/api/systems/${id}/timeline/plan/${selected.ref_id}`,
          );
          if (alive)
            setDoc({ kind: "md", value: c.content || t("systemDetail.emptyFile") });
        } else {
          const filename = selected.filename || "";
          if (/\.(md|markdown)$/i.test(filename)) {
            const c = await api<{ content: string }>(
              `/api/systems/${id}/timeline/doc/${selected.ref_id}`,
            );
            if (alive)
              setDoc({ kind: "md", value: c.content || t("systemDetail.emptyFile") });
          } else if (/\.txt$/i.test(filename)) {
            const c = await api<{ content: string }>(
              `/api/systems/${id}/timeline/doc/${selected.ref_id}`,
            );
            if (alive)
              setDoc({ kind: "txt", value: c.content || t("systemDetail.emptyFile") });
          } else {
            // docx：取原始字节 → mammoth 转 html（与需求详情 DocPreview 同款）
            const r = await fetch(
              `/api/systems/${id}/timeline/doc/${selected.ref_id}/download`,
              { headers: { Authorization: `Bearer ${token.get()}` } },
            );
            if (!r.ok)
              throw new Error(
                t("systemDetail.downloadFailed", { status: r.status }),
              );
            const mammoth = await import("mammoth/mammoth.browser");
            const out = await mammoth.convertToHtml({
              arrayBuffer: await r.arrayBuffer(),
            });
            if (alive)
              setDoc({
                kind: "html",
                value: out.value || t("systemDetail.docxNoText"),
              });
          }
        }
      } catch (e: any) {
        if (alive) setDocErr(e.message || t("systemDetail.docFailed"));
      } finally {
        if (alive) setDocLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, [id, selected, t]);

  const fmtTime = (v: string | null) =>
    v && dayjs(v).isValid() ? dayjs(v).format("YYYY-MM-DD HH:mm") : "—";

  const events = data?.events ?? [];

  return (
    <Page
      title={data?.system.name || t("systemDetail.timeline")}
      desc={
        data ? (
          <span className="inline-flex flex-wrap items-center gap-2">
            <span>{data.system.path}</span>
            {data.system.code_prefix ? (
              <Badge>{data.system.code_prefix}</Badge>
            ) : null}
          </span>
        ) : undefined
      }
      actions={
        <button
          type="button"
          onClick={() => nav("/systems")}
          className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-[13px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
        >
          <ArrowLeft className="size-3.5" />
          {t("systemDetail.back")}
        </button>
      }
    >
      {loading && !data ? (
        <div className="flex justify-center py-16">
          <Loader size={24} />
        </div>
      ) : err ? (
        <ErrorState message={err} onRetry={load} />
      ) : events.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border px-4 py-12 text-center text-[13px] text-muted-foreground">
          {t("systemDetail.empty")}
        </div>
      ) : (
        <section>
          <div className="mb-4 flex items-center gap-2">
            <h2 className="m-0 text-[15px] font-semibold text-foreground">
              {t("systemDetail.timeline")}
            </h2>
            <Badge>{t("systemDetail.count", { n: events.length })}</Badge>
          </div>
          <ol className="relative m-0 list-none space-y-3 p-0 pl-6 before:absolute before:bottom-2 before:left-[7px] before:top-2 before:w-px before:bg-border">
            {events.map((ev) => (
              <li key={ev.id} className="relative">
                <span
                  aria-hidden="true"
                  className={
                    "absolute -left-6 top-4 size-[15px] rounded-full border-[3px] border-background " +
                    (ev.kind === "plan" ? "bg-violet" : "bg-primary")
                  }
                />
                <button
                  type="button"
                  onClick={() => setSelected(ev)}
                  className="group flex w-full flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card px-4 py-3 text-left transition-colors hover:border-primary/50 hover:bg-muted/40"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={ev.kind === "plan" ? "violet" : "info"}>
                        {ev.kind === "plan"
                          ? t("systemDetail.plan")
                          : t("systemDetail.requirement")}
                      </Badge>
                      <Badge>{t("systemDetail.version", { v: ev.version })}</Badge>
                      <span className="text-[11px] text-muted-foreground">
                        {ev.requirement_code}
                      </span>
                    </div>
                    <div className="mt-1.5 break-words text-[14px] font-medium text-foreground group-hover:text-primary">
                      {ev.name}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[12px] text-muted-foreground">
                      <span>{fmtTime(ev.time)}</span>
                      {ev.filename ? <span>{ev.filename}</span> : null}
                      <span className="inline-flex items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100">
                        {t("systemDetail.openHint")}
                      </span>
                    </div>
                  </div>
                  <ChevronRight className="size-4 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary" />
                </button>
              </li>
            ))}
          </ol>
        </section>
      )}

      <Drawer
        open={!!selected}
        onOpenChange={(next) => {
          if (!next) setSelected(null);
        }}
        ariaLabel={selected?.name}
        className="w-[min(920px,96vw)] max-w-[96vw] p-0"
      >
        {selected ? (
          <div className="flex h-full min-h-0 flex-col">
            <div className="flex items-start justify-between gap-3 border-b border-border px-5 py-3">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge tone={selected.kind === "plan" ? "violet" : "info"}>
                    {selected.kind === "plan"
                      ? t("systemDetail.plan")
                      : t("systemDetail.requirement")}
                  </Badge>
                  <Badge>{t("systemDetail.version", { v: selected.version })}</Badge>
                  <span className="text-[11px] text-muted-foreground">
                    {selected.requirement_code} · {fmtTime(selected.time)}
                  </span>
                </div>
                <h3 className="m-0 mt-1.5 break-words text-base font-semibold text-foreground">
                  {selected.name}
                </h3>
                {selected.kind === "requirement" ? (
                  <div className="mt-0.5 text-[12px] text-muted-foreground">
                    {t("systemDetail.reqDoc")}
                    {selected.filename ? ` · ${selected.filename}` : ""}
                  </div>
                ) : null}
              </div>
              <button
                type="button"
                aria-label={t("common.close")}
                onClick={() => setSelected(null)}
                className="grid size-7 shrink-0 place-items-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
              >
                <X className="size-4" />
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
              {docLoading ? (
                <div className="flex justify-center py-12">
                  <Loader size={24} />
                </div>
              ) : docErr ? (
                <ErrorState message={docErr} />
              ) : doc ? (
                doc.kind === "md" ? (
                  <div className="md-body">
                    <Markdown remarkPlugins={[remarkGfm]}>{doc.value}</Markdown>
                  </div>
                ) : doc.kind === "html" ? (
                  <div
                    className="md-body docx-body"
                    dangerouslySetInnerHTML={{ __html: doc.value }}
                  />
                ) : (
                  <pre className="txt-body">{doc.value}</pre>
                )
              ) : null}
            </div>
          </div>
        ) : null}
      </Drawer>
    </Page>
  );
}
