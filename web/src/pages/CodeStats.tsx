import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, isAdmin } from "../api";
import MiniTable from "../ui/MiniTable";
import SearchSelect from "../ui/SearchSelect";
import { toast } from "../ui/toast";
import InlineError from "../ui/InlineError";
import EmptyState from "../ui/EmptyState";
import { Button } from "../components/motion/button/index";
import { Tooltip } from "../components/motion/tooltip";
import { Tabs, TabsList, TabsTrigger } from "../components/motion/tabs";
import type { TableColumn } from "../components/motion/table";
import { fillDays, normalizeStats, range, type Day, type Row, type Stats } from "./codeStatsModel";

/**
 * 工作台 · 代码统计：读每日落库的 DailyStat / FileStat，按区间聚合。
 * 与日报/周报/月报同一份数据源，所以页面数字和群里推送的一致。
 * 默认今天；「拉取数据」按当前区间现采（看当天、补历史都靠它）。
 */

/** 趋势线：一条序列一个色，10% 面积衬底 + 2px 线；悬停出十字线和数值。 */
function TrendChart({ days }: { days: Day[] }) {
  const { t } = useTranslation();
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(880);
  const [hover, setHover] = useState<number | null>(null);
  const list = (Array.isArray(days) ? days : []).map((d) => ({
    date: typeof d?.date === "string" ? d.date : "",
    commits: Number.isFinite(d?.commits) ? Number(d.commits) : 0,
    additions: Number.isFinite(d?.additions) ? Number(d.additions) : 0,
    deletions: Number.isFinite(d?.deletions) ? Number(d.deletions) : 0,
  }));

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    // 页签刚激活时容器可能还量不到宽（0），补一帧 + 定时再量，否则会停在默认 880 只占半边
    const sync = () => el.clientWidth > 0 && setW(el.clientWidth);
    sync();
    const ro = new ResizeObserver(sync);
    ro.observe(el);
    const raf = requestAnimationFrame(sync);
    const timer = setTimeout(sync, 300);
    return () => {
      ro.disconnect();
      cancelAnimationFrame(raf);
      clearTimeout(timer);
    };
  }, []);

  const H = 200;
  const L = 38;
  const R = 20;
  const T = 14;
  const B = 26;
  const iw = Math.max(60, w - L - R);
  const ih = H - T - B;
  const max = Math.max(1, ...list.map((d) => d.commits));
  const stepX = list.length > 1 ? iw / (list.length - 1) : 0;
  const x = (i: number) => L + (list.length > 1 ? i * stepX : iw / 2);
  const y = (v: number) => T + ih - (v / max) * ih;
  const path = list.map((d, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(d.commits).toFixed(1)}`).join(" ");
  const last = list[list.length - 1] ?? { date: "", commits: 0, additions: 0, deletions: 0 };
  const ticks = [...new Set([max, Math.round(max / 2), 0])]; // max=1 时 1 和 round(.5) 重复，key 撞了会残留节点
  const labelEvery = Math.max(1, Math.ceil((list.length - 1) / 4));
  const hd = hover != null ? list[hover] : null;

  return (
    // 容器必须常驻：数据没到时若整块换成 Empty，ref 挂不上，测量用的 effect 再也不会跑
    <div className="cs-trend" ref={ref}>
      {!list.length ? (
        <div className="py-10 text-center text-sm text-muted-foreground">
          {t("codeStats.emptyRange")}
        </div>
      ) : (
        <>
      <svg
        width={w}
        height={H}
        onMouseMove={(e) => {
          const box = e.currentTarget.getBoundingClientRect();
          const i = Math.round((e.clientX - box.left - L) / (stepX || 1));
          setHover(Math.max(0, Math.min(list.length - 1, i)));
        }}
        onMouseLeave={() => setHover(null)}
      >
        {ticks.map((v, i) => (
          <g key={i}>
            <line className="cs-grid-line" x1={L} x2={L + iw} y1={y(v)} y2={y(v)} />
            <text className="cs-axis" x={L - 8} y={y(v) + 4} textAnchor="end">
              {v}
            </text>
          </g>
        ))}
        {list.map((d, i) =>
          i % labelEvery === 0 || i === list.length - 1 ? (
            <text key={d.date} className="cs-axis" x={x(i)} y={H - 8} textAnchor="middle">
              {d.date.slice(5)}
            </text>
          ) : null
        )}
        <path className="cs-area" d={`${path} L${x(list.length - 1)},${y(0)} L${x(0)},${y(0)} Z`} />
        <path className="cs-line" d={path} />
        {hd && hover != null && (
          <line className="cs-cross" x1={x(hover)} x2={x(hover)} y1={T} y2={T + ih} />
        )}
        <circle className="cs-dot" cx={x(list.length - 1)} cy={y(last.commits)} r={4} />
        <text
          className="cs-axis"
          x={x(list.length - 1) - 8}
          y={y(last.commits) - 10}
          textAnchor="end"
          style={{ fill: "var(--ink-2)", fontWeight: 600 }}
        >
          {last.commits}
        </text>
        {hd && hover != null && <circle className="cs-dot" cx={x(hover)} cy={y(hd.commits)} r={4} />}
      </svg>
      {hd && hover != null && (
        <div
          className="cs-tip"
          style={{
            left: Math.min(Math.max(x(hover), 64), w - 64),
            top: y(hd.commits) + (y(hd.commits) > 76 ? -12 : 18),
            transform: y(hd.commits) > 76 ? undefined : "translate(-50%, 0)",
          }}
        >
          <b>{t("codeStats.commitsCount", { n: hd.commits, count: hd.commits })}</b>
          <span>
            {hd.date} · +{hd.additions}/-{hd.deletions}
          </span>
        </div>
      )}
        </>
      )}
    </div>
  );
}

const MEDAL = ["🥇", "🥈", "🥉"];

/** 横向排行：长度就是数值，值写在末端，不再另画图例。名字会被截断，悬停给全文。 */
function RankBars({
  items,
  emptyText,
  unit,
  fmt,
  wide,
  medal,
}: {
  items: { label: string; value: number }[];
  emptyText: string;
  unit?: string;
  fmt?: (n: number) => string;
  wide?: boolean;
  medal?: boolean;
}) {
  const { t } = useTranslation();
  const rows = (Array.isArray(items) ? items : [])
    .filter(Boolean)
    .map((it) => ({
      label: typeof it.label === "string" ? it.label : String(it.label ?? ""),
      value: Number.isFinite(it.value) ? Number(it.value) : 0,
    }));
  if (!rows.length) {
    return <div className="flex flex-1 items-center justify-center py-4 text-sm text-muted-foreground">{emptyText}</div>;
  }
  const max = Math.max(1, ...rows.map((i) => i.value));
  return (
    <div className={(wide ? "cs-bars cs-bars-wide" : "cs-bars") + " min-h-0 flex-1 overflow-y-auto pr-1"}>
      {rows.map((it, i) => {
        const unitText = unit ?? t("codeStats.unitCommits", { count: it.value });
        return (
        <div className="cs-bar-row" key={`${it.label}:${i}`}>
          <span className="cs-bar-name">
            <Tooltip content={it.label}>
              <span>
                {medal && i < 3 && <b className="cs-medal">{MEDAL[i]}</b>}
                {it.label}
              </span>
            </Tooltip>
          </span>
          <span
            className="cs-bar-track"
            title={t("codeStats.barTip", { label: it.label, value: it.value, unit: unitText })}
          >
            <i className="cs-bar-fill" style={{ width: `${(it.value / max) * 100}%` }} />
          </span>
          <span
            className="cs-bar-val"
            title={t("codeStats.barTip", { label: it.label, value: it.value, unit: unitText })}
          >
            {fmt ? fmt(it.value) : it.value}
          </span>
        </div>
        );
      })}
    </div>
  );
}

function Section({
  title,
  hint,
  children,
  className,
}: {
  title: string;
  hint?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`flex min-h-0 flex-col overflow-hidden rounded-xl border border-border bg-card ${className || ""}`}>
      <div className="cs-sec-head shrink-0 px-4 pt-2.5 pb-2 mb-0">
        <h4>{title}</h4>
        {hint && <span>{hint}</span>}
      </div>
      <div className="flex min-h-0 flex-1 flex-col px-4 pb-3">{children}</div>
    </section>
  );
}

export default function CodeStats({ groupId, projectId }: { groupId?: number; projectId?: number }) {
  const { t, i18n } = useTranslation();
  const loc = i18n.resolvedLanguage?.startsWith("zh") ? "zh-CN" : "en-US";
  const num = (header: string, key: keyof Row): TableColumn<any> => ({
    key: String(key),
    header,
    align: "right" as const,
    width: "96px",
    cell: (r: any) => {
      const v = Number(r[key]);
      return (Number.isFinite(v) ? v : 0).toLocaleString(loc);
    },
  });
  const [kind, setKind] = useState("today");
  const [personId, setPersonId] = useState<number | undefined>();
  const [people, setPeople] = useState<any[]>([]);
  const [data, setData] = useState<Stats | null>(null);
  const [loading, setLoading] = useState(false);
  const [pulling, setPulling] = useState(false);
  const [tick, setTick] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [peopleError, setPeopleError] = useState<string | null>(null);
  const [peopleTick, setPeopleTick] = useState(0);

  useEffect(() => {
    let alive = true;
    setPeopleError(null);
    api<any[]>("/api/people")
      .then((list) => {
        if (!alive) return;
        setPeople(
          Array.isArray(list)
            ? list.filter((p) => p && typeof p === "object" && p.id != null)
            : [],
        );
      })
      .catch((e: any) => {
        if (alive) setPeopleError(e?.message || t("common.loadFailed"));
      });
    return () => {
      alive = false;
    };
  }, [peopleTick, t]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    const [start, end] = range(kind);
    const p = new URLSearchParams({ start, end });
    if (groupId) p.set("group_id", String(groupId));
    if (projectId) p.set("system_id", String(projectId));
    if (personId) p.set("person_id", String(personId));
    api<Stats>(`/api/code-stats?${p}`)
      .then((d) => alive && setData(normalizeStats(d)))
      .catch((e: any) => {
        if (!alive) return;
        setData(null);
        setError(e?.message || t("common.loadFailed"));
      })
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [kind, groupId, projectId, personId, tick, t]);

  const pull = async () => {
    if (!groupId) {
      toast.warning(t("codeStats.chooseGroupFirst"));
      return;
    }
    const [start, end] = range(kind);
    const p = new URLSearchParams({ group_id: String(groupId), start, end });
    if (projectId) p.set("system_id", String(projectId));
    setPulling(true);
    try {
      const d = await api<any>(`/api/code-stats/collect?${p}`, { method: "POST" });
      toast.success(
        t("codeStats.collected", {
          days: d?.days ?? 0,
          rows: d?.rows ?? 0,
          files: d?.files ?? 0,
          count: d?.days ?? 0,
        }),
      );
      setTick((t) => t + 1);
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setPulling(false);
    }
  };

  const totals = data?.totals;
  const days = useMemo(
    () => (data ? fillDays(data.start, data.end, data.daily) : []),
    [data]
  );
  const peak = useMemo(() => Math.max(0, ...days.map((d) => d.commits)), [days]);
  const hotMax = useMemo(
    () => Math.max(1, ...(Array.isArray(data?.hot_files) ? data!.hot_files : []).map((f) => f.commits)),
    [data]
  );

  const cards: [string, string, string][] = personId
    ? [
        [t("codeStats.kpiCommits"), totals ? totals.commits.toLocaleString(loc) : "-", "live"],
        [t("codeStats.kpiAdditions"), totals ? `+${totals.additions.toLocaleString(loc)}` : "-", "ok"],
        [t("codeStats.kpiDeletions"), totals ? `-${totals.deletions.toLocaleString(loc)}` : "-", "bad"],
        [t("codeStats.kpiProjects"), totals ? String(totals.systems) : "-", ""],
      ]
    : [
        [t("codeStats.kpiCommits"), totals ? totals.commits.toLocaleString(loc) : "-", "live"],
        [t("codeStats.kpiAdditions"), totals ? `+${totals.additions.toLocaleString(loc)}` : "-", "ok"],
        [t("codeStats.kpiDeletions"), totals ? `-${totals.deletions.toLocaleString(loc)}` : "-", "bad"],
        [t("codeStats.kpiPeople"), totals ? String(totals.people) : "-", ""],
        [t("codeStats.kpiProjectCount"), totals ? String(totals.systems) : "-", ""],
      ];

  return (
    <div className="flex min-h-0 flex-1 flex-col max-xl:[flex:none]">
      <div className="wb-bar shrink-0 mb-2.5">
        <Tabs value={kind} onValueChange={setKind} variant="segment">
          <TabsList>
            <TabsTrigger value="today">{t("codeStats.rangeToday")}</TabsTrigger>
            <TabsTrigger value="yesterday">{t("codeStats.rangeYesterday")}</TabsTrigger>
            <TabsTrigger value="week">{t("codeStats.rangeWeek")}</TabsTrigger>
            <TabsTrigger value="month">{t("codeStats.rangeMonth")}</TabsTrigger>
          </TabsList>
        </Tabs>
        <SearchSelect
          value={personId ?? null}
          onChange={(v) => setPersonId(v == null ? undefined : Number(v))}
          clearable
          placeholder={t("codeStats.personPlaceholder")}
          options={people.map((p) => ({ value: p.id, label: String(p.name ?? "") }))}
          className="w-[180px]"
        />
        {isAdmin() && (
          <Button variant="outline" size="sm" className="rounded-lg" onClick={pull} disabled={pulling}>
            {t("codeStats.pull")}
          </Button>
        )}
        {data && (
          <span className="truncate text-[0.75rem] text-muted-foreground">
            {data.start} ~ {data.end}
            {(data.totals?.commits ?? 0) === 0 && t("codeStats.noDataHint")}
          </span>
        )}
      </div>

      {peopleError ? (
        <InlineError
          className="mb-3 shrink-0"
          message={peopleError}
          onRetry={() => setPeopleTick((n) => n + 1)}
        />
      ) : null}
      {error ? (
        <InlineError
          className="mb-3 shrink-0"
          message={error}
          onRetry={() => setTick((n) => n + 1)}
        />
      ) : null}

      <div className="wb-stats shrink-0 mb-2.5" style={{ gridTemplateColumns: `repeat(${cards.length}, 1fr)` }}>
        {cards.map(([label, value, tone]) => (
          <div className={`wb-stat cs-stat-compact ${tone}`} key={label}>
            <b>{value}</b>
            <span>{label}</span>
          </div>
        ))}
      </div>

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 xl:grid-cols-12 max-xl:[flex:none]">
        <Section
          title={t("codeStats.trend")}
          hint={t("codeStats.trendHint", { start: data?.start || "", end: data?.end || "", peak })}
          className="xl:col-span-5"
        >
          <TrendChart days={days} />
        </Section>

        {personId ? (
          <Section
            title={t("codeStats.personProjects")}
            hint={t("codeStats.projectCountHint", { n: data?.systems?.length || 0 })}
            className="xl:col-span-7"
          >
            <RankBars
              wide
              emptyText={t("codeStats.noCommits")}
              items={(Array.isArray(data?.systems) ? data!.systems : []).map((p) => ({ label: String(p.path ?? ""), value: p.commits }))}
            />
          </Section>
        ) : (
          <>
            <Section title={t("codeStats.rank")} hint={t("codeStats.rankHint")} className="xl:col-span-3">
              <RankBars
                medal
                emptyText={t("codeStats.noCommits")}
                items={(Array.isArray(data?.people) ? data!.people : [])
                  .map((p) => ({
                    label: p.matched ? String(p.name ?? "") : t("codeStats.unmatched", { name: String(p.name ?? "") }),
                    value: p.commits,
                  }))}
              />
            </Section>
            <Section title={t("codeStats.addedRank")} hint={t("codeStats.addedRankHint")} className="xl:col-span-4">
              <RankBars
                medal
                emptyText={t("codeStats.noCommits")}
                unit={t("codeStats.unitLines")}
                fmt={(v) => `+${v.toLocaleString(loc)}`}
                items={(Array.isArray(data?.people) ? data!.people : [])
                  .slice()
                  .sort((a, b) => b.additions - a.additions)
                  .map((p) => ({
                    label: p.matched ? String(p.name ?? "") : t("codeStats.unmatched", { name: String(p.name ?? "") }),
                    value: p.additions,
                  }))}
              />
            </Section>
          </>
        )}

        <Section
          title={t("codeStats.hotFiles")}
          hint={t("codeStats.hotFilesHint")}
          className="xl:col-span-5"
        >
          <MiniTable
            maxRows={5}
            rowKey={(r: any) => `${r.system_id}:${r.path}`}
            loading={loading}
            data={Array.isArray(data?.hot_files) ? data.hot_files : []}
            emptyText={<EmptyState title={t("common.noData")} description={t("codeStats.noCommits")} />}
            columns={[
              {
                key: "path",
                header: t("codeStats.colFile"),
                cell: (r: any) => <span className="block truncate">{r.path}</span>,
              },
              {
                key: "commits",
                header: t("codeStats.colChanges"),
                width: "110px",
                cell: (r: any) => (
                  <span className="cs-inline">
                    <span className="cs-bar-track">
                      <i className="cs-bar-fill" style={{ width: `${(r.commits / hotMax) * 100}%` }} />
                    </span>
                    {r.commits}
                  </span>
                ),
              },
              num(t("codeStats.colAdditions"), "additions"),
              num(t("codeStats.colDeletions"), "deletions"),
            ]}
          />
        </Section>

        <Section title={t("codeStats.dailyDetail")} hint={t("codeStats.dailyHint")} className="xl:col-span-4">
          <MiniTable<Day>
            maxRows={5}
            rowKey="date"
            loading={loading}
            data={Array.isArray(data?.daily) ? data.daily : []}
            emptyText={<EmptyState title={t("common.noData")} description={t("codeStats.emptyRange")} />}
            columns={[
              { key: "date", header: t("codeStats.colDate"), cell: (r: Day) => r.date },
              num(t("codeStats.colCommits"), "commits"),
              num(t("codeStats.colAdditions"), "additions"),
              num(t("codeStats.colDeletions"), "deletions"),
            ]}
          />
        </Section>

        <Section
          title={t("codeStats.distribution")}
          hint={t("codeStats.distributionHint", { n: data?.systems?.length || 0 })}
          className="xl:col-span-3"
        >
          <RankBars
            wide
            medal
            emptyText={t("codeStats.noCommits")}
            items={(Array.isArray(data?.systems) ? data!.systems : []).map((p) => ({ label: String(p.path ?? ""), value: p.commits }))}
          />
        </Section>
      </div>
    </div>
  );
}
