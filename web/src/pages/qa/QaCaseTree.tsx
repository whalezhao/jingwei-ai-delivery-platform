import { useEffect, useId, useMemo, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  ChevronDown,
  ChevronRight,
  FileText,
  Folder,
  FolderOpen,
  Loader2,
  Plus,
  Search,
} from "lucide-react";
import Badge, { type BadgeTone } from "../../ui/Badge";
import { qa, type QaCase, type QaFeature } from "../../qa";
import { cn } from "@/lib/utils";

function prioTone(p: string): BadgeTone {
  if (p === "P0") return "danger";
  if (p === "P1") return "warning";
  if (p === "P2") return "info";
  return "neutral";
}

export default function QaCaseTree({
  systemId,
  featureId,
  caseId,
}: {
  systemId: number;
  featureId: string;
  caseId?: string;
}) {
  const { t } = useTranslation();
  const nav = useNavigate();
  const [features, setFeatures] = useState<QaFeature[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [selected, setSelected] = useState(featureId);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [cases, setCases] = useState<QaCase[]>([]);
  const [casesLoading, setCasesLoading] = useState(false);
  const [query, setQuery] = useState("");
  const searchScopeId = useId();
  const [err, setErr] = useState("");
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    let alive = true;
    setErr("");
    setFeatures([]);
    setLoaded(false);
    Promise.all([
      qa<QaFeature[]>(`/api/systems/${systemId}/features`),
      qa<Record<string, number>>(`/api/systems/${systemId}/features/case-counts`),
    ])
      .then(([fs, cs]) => {
        if (!alive) return;
        setFeatures(fs);
        setCounts(cs);
      })
      .catch((e: unknown) => {
        if (alive) setErr(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (alive) setLoaded(true);
      });
    return () => {
      alive = false;
    };
  }, [systemId]);

  useEffect(() => {
    setSelected(featureId);
    if (!features.length) return;
    const byId = new Map(features.map((f) => [f.id, f]));
    setOpen((prev) => {
      const next = new Set(prev);
      let cur = byId.get(featureId);
      while (cur) {
        next.add(cur.id);
        const pid: string | null | undefined = cur.parent_id;
        if (!pid) break;
        cur = byId.get(pid);
      }
      return next;
    });
  }, [featureId, features]);

  useEffect(() => {
    let alive = true;
    setCases([]);
    setCasesLoading(true);
    qa<QaCase[]>(`/api/features/${selected}/cases`)
      .then((list) => {
        if (alive) setCases(list);
      })
      .catch(() => {
        if (alive) setCases([]);
      })
      .finally(() => {
        if (alive) setCasesLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [selected]);

  const childMap = useMemo(() => {
    const ids = new Set(features.map((f) => f.id));
    const map = new Map<string | null, QaFeature[]>();
    for (const f of features) {
      const key = f.parent_id && ids.has(f.parent_id) ? f.parent_id : null;
      const arr = map.get(key) ?? [];
      arr.push(f);
      map.set(key, arr);
    }
    return map;
  }, [features]);

  const q = query.trim().toLowerCase();
  const visible = useMemo(() => {
    if (!q) return null;
    const byId = new Map(features.map((f) => [f.id, f]));
    const set = new Set<string>();
    const addPath = (id: string | null | undefined) => {
      let cur = id ? byId.get(id) : undefined;
      while (cur) {
        set.add(cur.id);
        cur = cur.parent_id ? byId.get(cur.parent_id) : undefined;
      }
    };
    for (const f of features) {
      if (f.name.toLowerCase().includes(q)) addPath(f.id);
    }
    if (cases.some((c) => c.name.toLowerCase().includes(q))) addPath(selected);
    return set;
  }, [features, q, selected, cases]);

  const toggle = (id: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const pick = (id: string) => {
    setSelected(id);
    setOpen((prev) => new Set(prev).add(id));
  };

  const selectedFeature = features.find((f) => f.id === selected);
  const shownCases =
    q && !(selectedFeature?.name.toLowerCase().includes(q) ?? false)
      ? cases.filter((c) => c.name.toLowerCase().includes(q))
      : cases;

  const renderNode = (f: QaFeature, depth: number): ReactNode => {
    const kids = childMap.get(f.id) ?? [];
    const hasKids = kids.length > 0;
    const isOpen = open.has(f.id);
    const isSel = selected === f.id;
    return (
      <div key={f.id}>
        <div className="flex items-center gap-0.5" style={{ paddingLeft: depth * 12 + 2 }}>
          {hasKids ? (
            <button
              type="button"
              onClick={() => toggle(f.id)}
              className="flex h-5 w-4 shrink-0 items-center justify-center rounded text-muted-foreground hover:bg-muted"
              aria-label={isOpen ? t("qa.case.treeCollapse") : t("qa.case.treeExpand")}
            >
              {isOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
            </button>
          ) : (
            <span className="h-5 w-4 shrink-0" />
          )}
          <button
            type="button"
            onClick={() => pick(f.id)}
            className={cn(
              "flex min-w-0 flex-1 items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-[0.75rem]",
              isSel
                ? "bg-primary/10 font-medium text-primary"
                : "text-foreground hover:bg-muted",
            )}
            title={f.name}
          >
            {hasKids && isOpen ? (
              <FolderOpen className="h-3.5 w-3.5 shrink-0" />
            ) : (
              <Folder className="h-3.5 w-3.5 shrink-0" />
            )}
            <span className="truncate">{f.name}</span>
            <span className="ml-auto shrink-0 text-[0.625rem] tabular-nums text-muted-foreground">
              {counts[f.id] ?? 0}
            </span>
          </button>
        </div>
        {isOpen && kids.filter((k) => !visible || visible.has(k.id)).map((k) => renderNode(k, depth + 1))}
        {isSel && (
          <div className="mb-1 ml-5 border-l border-border pl-1.5">
            {casesLoading ? (
              <div className="flex items-center gap-1.5 px-1.5 py-1.5 text-[0.6875rem] text-muted-foreground">
                <Loader2 className="h-3 w-3 animate-spin" />
                {t("qa.case.treeLoading")}
              </div>
            ) : shownCases.length === 0 ? (
              <div className="px-1.5 py-1.5 text-[0.6875rem] text-muted-foreground">
                {t("qa.case.treeNoCases")}
              </div>
            ) : (
              shownCases.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => nav(`/qa/cases/${c.id}/ai`)}
                  className={cn(
                    "flex w-full min-w-0 items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-[0.75rem]",
                    c.id === caseId
                      ? "bg-primary/10 font-medium text-primary"
                      : "text-foreground hover:bg-muted",
                  )}
                  title={c.name}
                >
                  <FileText className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                  <span className="truncate">{c.name}</span>
                  {c.priority && (
                    <Badge tone={prioTone(c.priority)} className="ml-auto shrink-0">
                      {c.priority}
                    </Badge>
                  )}
                </button>
              ))
            )}
            <button
              type="button"
              onClick={() => nav(`/qa/cases/new/${f.id}`)}
              className="flex w-full items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-[0.6875rem] text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              <Plus className="h-3 w-3 shrink-0" />
              {t("qa.case.treeNewCase")}
            </button>
          </div>
        )}
      </div>
    );
  };

  const roots = childMap.get(null) ?? [];
  return (
    <aside className="flex max-h-[320px] flex-col overflow-hidden rounded-xl border border-border bg-card lg:sticky lg:top-4 lg:h-[calc(100vh-240px)] lg:max-h-[820px]">
      <div className="flex items-center justify-between border-b border-border px-3 py-2">
        <span className="text-[0.75rem] font-semibold">{t("qa.case.treeTitle")}</span>
        <span className="text-[0.6875rem] tabular-nums text-muted-foreground">{features.length}</span>
      </div>
      <div className="border-b border-border p-2">
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={t("qa.case.treeSearch")}
            aria-describedby={searchScopeId}
            className="w-full rounded-md border border-border bg-background py-1 pr-2 pl-7 text-[0.75rem] outline-none focus:border-primary"
          />
        </div>
        <p id={searchScopeId} className="mt-1 mb-0 text-[0.625rem] text-muted-foreground">
          {t("qa.case.treeSearchScope")}
        </p>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-1.5">
        {err ? (
          <div className="px-2 py-3 text-[0.6875rem] text-danger">
            {t("qa.case.treeLoadError")}: {err}
          </div>
        ) : !loaded ? (
          <div className="flex items-center gap-1.5 px-2 py-3 text-[0.6875rem] text-muted-foreground">
            <Loader2 className="h-3 w-3 animate-spin" />
            {t("qa.case.treeLoading")}
          </div>
        ) : features.length === 0 ? (
          <div className="px-2 py-3 text-[0.6875rem] text-muted-foreground">
            <div>{t("qa.case.treeNoFeatures")}</div>
            <button
              type="button"
              onClick={() => nav(`/systems/${systemId}/qa`)}
              className="mt-1 text-primary hover:underline"
            >
              {t("qa.case.treeCreateFeature")}
            </button>
          </div>
        ) : visible && visible.size === 0 ? (
          <div className="px-2 py-3 text-[0.6875rem] text-muted-foreground">
            {t("qa.case.treeNoMatch")}
          </div>
        ) : (
          roots
            .filter((f) => !visible || visible.has(f.id))
            .map((f) => renderNode(f, 0))
        )}
      </div>
    </aside>
  );
}
