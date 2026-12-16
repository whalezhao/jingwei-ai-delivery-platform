import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Settings2 } from "lucide-react";
import Page from "../../ui/Page";
import DataTable, { type DataTableColumn } from "../../ui/DataTable";
import Badge from "../../ui/Badge";
import { Button } from "../../components/motion/button/index";
import { useGroup } from "../../group";
import { qa, type QaFeature, type QaSystem } from "../../qa";
import { QaNav, RefreshButton, Toolbar, useQaData } from "./kit";

type ProjectRow = QaSystem & {
  featureCount: number;
  caseCount: number;
  projectName: string;
  groupName: string;
};

export default function QaProjects() {
  const { t } = useTranslation();
  const { projectId, groupId, groups, projects } = useGroup();
  const [counts, setCounts] = useState<Record<number, { features: number; cases: number }>>({});

  const systems = useQaData<QaSystem[]>(() => qa<QaSystem[]>("/api/systems"), [], {
    initial: [] as QaSystem[],
  });
  const features = useQaData<QaFeature[]>(
    () => qa<QaFeature[]>("/api/features"),
    [],
    { initial: [] as QaFeature[] },
  );

  useEffect(() => {
    const list = systems.data;
    if (!list.length) return;
    let alive = true;
    Promise.all(
      list.map(async (s) => {
        try {
          const caseCounts = await qa<Record<string, number>>(
            `/api/systems/${s.id}/features/case-counts`,
          );
          const cases = Object.values(caseCounts).reduce((a, b) => a + (Number(b) || 0), 0);
          const fc = features.data.filter((f) => String(f.system_id) === String(s.id)).length;
          return [s.id, { features: fc, cases }] as const;
        } catch {
          const fc = features.data.filter((f) => String(f.system_id) === String(s.id)).length;
          return [s.id, { features: fc, cases: 0 }] as const;
        }
      }),
    ).then((pairs) => {
      if (!alive) return;
      setCounts(Object.fromEntries(pairs));
    });
    return () => {
      alive = false;
    };
  }, [systems.data, features.data]);

  const groupName = useMemo(() => {
    const m = new Map<number, string>();
    for (const g of groups) m.set(g.id, g.name);
    return m;
  }, [groups]);
  const projectName = useMemo(() => {
    const m = new Map<number, string>();
    for (const p of projects) m.set(p.id, p.name);
    return m;
  }, [projects]);
  const groupProject = useMemo(() => {
    const m = new Map<number, number | null>();
    for (const g of groups) m.set(g.id, g.project_id);
    return m;
  }, [groups]);

  const rows: ProjectRow[] = useMemo(() => {
    const list = systems.data
      .filter((s) => {
        if (groupId && s.group_id !== groupId) return false;
        if (projectId && groupProject.get(s.group_id) !== projectId) return false;
        return true;
      })
      .map((s) => {
        const pj = groupProject.get(s.group_id);
        return {
          ...s,
          featureCount: counts[s.id]?.features ?? 0,
          caseCount: counts[s.id]?.cases ?? 0,
          projectName: pj != null ? projectName.get(pj) ?? "—" : "—",
          groupName: groupName.get(s.group_id) ?? "—",
        };
      });
    return list;
  }, [systems.data, counts, groupId, projectId, groupProject, projectName, groupName]);

  const columns: DataTableColumn<ProjectRow>[] = [
    {
      title: t("qa.projects.colSystem"),
      dataIndex: "name",
      render: (_v, r) => (
        <div className="min-w-0">
          <Link
            to={`/qa/projects/${r.id}`}
            className="font-medium text-foreground hover:text-primary hover:underline"
          >
            {r.name}
          </Link>
          {r.path && (
            <div className="truncate font-mono text-[11px] text-muted-foreground">{r.path}</div>
          )}
        </div>
      ),
    },
    {
      title: t("qa.projects.colGroup"),
      width: 160,
      render: (_v, r) => (
        <div className="text-[12px]">
          <div className="text-foreground">{r.groupName}</div>
          <div className="text-muted-foreground">{r.projectName}</div>
        </div>
      ),
    },
    {
      title: t("qa.projects.colFeatures"),
      width: 90,
      align: "right",
      render: (_v, r) => <span className="tabular-nums">{r.featureCount}</span>,
    },
    {
      title: t("qa.projects.colCases"),
      width: 90,
      align: "right",
      render: (_v, r) => <span className="tabular-nums">{r.caseCount}</span>,
    },
    {
      title: t("qa.model.title"),
      width: 150,
      render: (_v, r) => (
        <Badge
          tone={
            !r.has_model_config
              ? "neutral"
              : r.model_health?.status === "healthy"
                ? "success"
                : r.model_health?.status === "broken" || r.model_health?.status === "error"
                  ? "danger"
                  : "warning"
          }
        >
          {!r.has_model_config
            ? t("qa.projects.modelMissing")
            : r.model_health?.status === "healthy"
              ? t("qa.projects.healthHealthy")
              : r.model_health?.status === "broken" || r.model_health?.status === "error"
                ? t("qa.projects.healthBroken")
                : t("qa.projects.modelSet")}
        </Badge>
      ),
    },
    {
      title: t("qa.common.actions"),
      width: 180,
      render: (_v, r) => (
        <div className="flex items-center gap-1.5">
          <Link to={`/qa/projects/${r.id}`}>
            <Button size="sm" variant="outline" className="rounded-lg">
              {t("qa.projects.enter")}
            </Button>
          </Link>
          <Link to={`/qa/projects/${r.id}?tab=config`}>
            <Button size="sm" variant="ghost" className="rounded-lg">
              <Settings2 className="size-3.5" />
            </Button>
          </Link>
        </div>
      ),
    },
  ];

  return (
    <Page
      title={t("qa.projects.title")}
      desc={t("qa.projects.desc")}
      actions={
        <div className="flex items-center gap-2">
          <Link to="/systems">
            <Button size="sm" variant="outline" className="rounded-lg">
              {t("qa.projects.manageSystems")}
            </Button>
          </Link>
          <RefreshButton
            loading={systems.loading || features.loading}
            onClick={() => {
              systems.reload();
              features.reload();
            }}
          />
        </div>
      }
    >
      <QaNav />
      <Toolbar>
        <span className="text-[12px] text-muted-foreground">
          {t("qa.projects.count", { n: rows.length })}
        </span>
      </Toolbar>
      {systems.error && (
        <div className="mb-3 rounded-lg border border-danger/30 bg-danger/10 px-3 py-2 text-[12px] text-danger">
          {t("qa.unreachable")}：{systems.error}
        </div>
      )}
      <DataTable
        rowKey="id"
        dataSource={rows}
        columns={columns}
        loading={systems.loading}
        emptyText={t("qa.projects.empty")}
      />
    </Page>
  );
}
