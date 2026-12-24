import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Plus, RefreshCw, Settings2, Trash2, Workflow } from "lucide-react";
import Page from "../Page";
import { QaNav } from "./qa/kit";
import { useGroup } from "../group";
import {
  deleteQaFlow,
  listQaFlows,
  type QaFlowSummary,
} from "../qa";
import DataTable, { type DataTableColumn } from "../ui/DataTable";
import SearchSelect from "../ui/SearchSelect";
import Badge from "../ui/Badge";
import { toast } from "../ui/toast";
import { confirm } from "../ui/confirm";
import { Button } from "../components/motion/button/index";
import { fmtTime, timeTitle } from "../lib/time";


export default function QaFlows() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { projects, projectId, setProjectId } = useGroup();
  const [flows, setFlows] = useState<QaFlowSummary[]>([]);
  const [loading, setLoading] = useState(false);

  const load = async () => {
    if (projectId == null) {
      setFlows([]);
      return;
    }
    setLoading(true);
    try {
      setFlows(await listQaFlows(projectId));
    } catch (error: any) {
      toast.error(error.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const remove = async (flow: QaFlowSummary) => {
    const ok = await confirm({
      title: t("qa.flows.deleteTitle"),
      description: t("qa.flows.deleteDesc", { name: flow.name }),
      confirmText: t("qa.common.delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await deleteQaFlow(flow.id);
      toast.success(t("qa.common.saved"));
      void load();
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const columns: DataTableColumn<QaFlowSummary>[] = [
    {
      title: t("qa.common.name"),
      dataIndex: "name",
      sortable: true,
      render: (value, row) => (
        <div className="min-w-0">
          <div className="truncate font-medium text-foreground">{value}</div>
          {row.description ? (
            <div className="truncate text-[0.75rem] text-muted-foreground">
              {row.description}
            </div>
          ) : null}
        </div>
      ),
    },
    {
      title: t("qa.flows.colNodes"),
      width: 130,
      render: (_, row) => (
        <span className="font-mono text-[0.75rem]">
          {row.node_count} / {row.edge_count}
        </span>
      ),
    },
    {
      title: t("qa.flows.colVersion"),
      dataIndex: "current_version_no",
      width: 100,
      sortable: true,
      render: (value) => <Badge tone="info">v{value}</Badge>,
    },
    {
      title: t("qa.flows.colUpdated"),
      dataIndex: "updated_at",
      width: 180,
      sortable: true,
      render: (value) => (
        <span className="font-mono text-[0.75rem] text-muted-foreground">
          <span title={timeTitle(value)}>{fmtTime(value)}</span>
        </span>
      ),
    },
    {
      title: t("qa.common.actions"),
      width: 120,
      render: (_, row) => (
        // eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions -- 仅阻断行点击冒泡，内部按钮自身可键盘操作
        <div className="flex items-center gap-1" onClick={(event) => event.stopPropagation()}>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => navigate(`/qa/flows/${row.id}`)}
          >
            {t("qa.common.edit")}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="text-destructive"
            onClick={() => void remove(row)}
          >
            <Trash2 className="size-3.5" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <Page
      title={t("qa.flows.title")}
      desc={t("qa.flows.desc")}
      actions={
        <>
          {projectId != null ? (
            <Button
              size="sm"
              variant="outline"
              onClick={() => navigate(`/qa/projects/${projectId}/settings`)}
            >
              <Settings2 className="size-3.5" />
              {t("qa.settings.title")}
            </Button>
          ) : null}
          <Button size="sm" variant="outline" onClick={() => void load()}>
            <RefreshCw className="size-3.5" />
            {t("qa.common.refresh")}
          </Button>
          <Button
            size="sm"
            disabled={projectId == null}
            onClick={() => navigate("/qa/flows/new")}
          >
            <Plus className="size-3.5" />
            {t("qa.flows.new")}
          </Button>
        </>
      }
    >
      <QaNav />
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="text-[0.75rem] text-muted-foreground">{t("qa.flows.project")}</span>
        <SearchSelect
          value={projectId}
          onChange={(value) => setProjectId(value == null ? null : Number(value))}
          options={projects.map((project) => ({
            value: project.id,
            label: project.code ? `${project.name}（${project.code}）` : project.name,
          }))}
          placeholder={t("qa.flows.pickProject")}
          className="w-[260px]"
        />
      </div>

      {projectId == null ? (
        <div className="rounded-xl border border-dashed border-border bg-card px-6 py-12 text-center">
          <Workflow className="mx-auto size-8 text-muted-foreground" />
          <p className="mt-3 text-sm text-muted-foreground">{t("qa.flows.pickProjectHint")}</p>
        </div>
      ) : (
        <DataTable<QaFlowSummary>
          rowKey="id"
          dataSource={flows}
          columns={columns}
          loading={loading}
          onRowClick={(row) => navigate(`/qa/flows/${row.id}`)}
          emptyText={t("qa.flows.empty")}
        />
      )}
    </Page>
  );
}
