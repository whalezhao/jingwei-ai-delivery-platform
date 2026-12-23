import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { LoaderCircle } from "lucide-react";
import { api } from "../api";
import { qa, type QaSummary } from "../qa";
import { useGroup } from "../group";
import Page from "../Page";
import SearchSelect from "../ui/SearchSelect";
import ErrorState from "../ui/ErrorState";
import { usePolling } from "../hooks/usePolling";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "../components/motion/tabs";
import CodeStats from "./CodeStats";
import { normalizeReq, type Req } from "./workbenchFlowModel";

// 流程图连同 G6 只在有进行中需求时才加载渲染
const WorkbenchFlow = lazy(() => import("./WorkbenchFlow"));

/**
 * 工作台：需求 → 任务 → MR → CI → 合入 的实时流程图。
 * 流程图由 WorkbenchFlow 用 G6 渲染：每个需求一行，任务卡并进当前阶段节点，
 * 连线随状态流动；本页只负责数据轮询、项目筛选、统计与标签页。
 * 只显示实时工作的需求：所有任务到终态（合并 / 失败 / MR 关闭）即退场；
 * 全部合入的需求状态会被置为「已上线」，去需求池里看。 */

/** 与 WorkbenchFlow.flowCls 的 "live" 判定一致（仅用于「执行中」统计，避免静态引入流程图模块） */
function isLiveTask(task: Req["tasks"][number]) {
  if (!task) return false;
  if (
    task.status === "failed" ||
    task.mr?.verdict === "failed" ||
    ["ci:failed", "ci:canceled"].includes(typeof task.mr?.gate === "string" ? task.mr.gate : "") ||
    task.mr?.flow_state === "conflict_notified"
  )
    return false;
  if (task.mr?.flow_state === "merged" || task.status === "done") return false;
  return ["queued", "running", "pushed", "reviewing", "cicd", "mr_created"].includes(task.status);
}

export default function Workbench() {
  const { t } = useTranslation();
  const nav = useNavigate();
  const { groupId } = useGroup();
  const [projects, setProjects] = useState<any[]>([]);
  const [projectId, setProjectId] = useState<number | undefined>();
  const [reqs, setReqs] = useState<Req[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadErr, setLoadErr] = useState("");
  const [agentNames, setAgentNames] = useState<Record<string, string>>({});

  const active = reqs;

  const load = useCallback(async () => {
    const p = new URLSearchParams();
    if (groupId) p.set("group_id", String(groupId));
    if (projectId) p.set("system_id", String(projectId));
    try {
      const d = await api<{ requirements: Req[] }>(`/api/workbench?${p}`);
      // 接口字段缺失/null/类型不符时统一归一化，避免坏数据把整页渲染打崩
      const requirements = (Array.isArray(d?.requirements) ? d.requirements : []).map(normalizeReq);
      // 测试泳道数据来自 QA（与需求池同一接口）；没有已上线需求就不多打这一枪
      const online = requirements.filter((r) => r.status === "online");
      if (!online.length) {
        setReqs(requirements);
      } else {
        const ids = online.map((r) => r.id).join(",");
        try {
          const list = await qa<QaSummary[]>(`/api/requirement-test-summaries?ids=${ids}`);
          const arr = Array.isArray(list) ? list : [];
          const byId = Object.fromEntries(
            arr
              .filter((s) => s && typeof s === "object" && s.requirement_id != null)
              .map((s) => [
                s.requirement_id,
                {
                  status: typeof s.status === "string" ? s.status : "",
                  pass_rate:
                    typeof s.pass_rate === "number" && Number.isFinite(s.pass_rate)
                      ? s.pass_rate
                      : null,
                },
              ]),
          );
          // 后端 workbench 已带完整 test 汇总；仅在后端缺省时用 QA 摘要兜底
          setReqs(requirements.map((r) => ({ ...r, test: r.test ?? byId[r.id] ?? null })));
        } catch {
          setReqs(requirements);
        }
      }
      setLoadErr("");
    } catch (e: any) {
      setLoadErr(e?.message || t("common.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [groupId, projectId, t]);
  useEffect(() => {
    load();
  }, [load]);
  usePolling(load, 5000);
  useEffect(() => {
    api<any[]>("/api/systems")
      .then((list) =>
        setProjects(
          Array.isArray(list)
            ? list.filter((p) => p && typeof p === "object")
            : [],
        ),
      )
      .catch(() => {});
  }, []);
  useEffect(() => {
    setProjectId(undefined); // 切组后旧项目筛选可能不属于该组
  }, [groupId]);

  // 专家卡片显示 agent-memory 里的专家名：按项目团队拉一次；拉不到就回落到 id
  useEffect(() => {
    const list = Array.isArray(projects) ? projects : [];
    const teams = [...new Set(list.map((p) => p?.am_team_id).filter(Boolean))] as string[];
    teams.forEach((teamId) => {
      api<any[]>(`/api/am/agents?team_id=${encodeURIComponent(teamId)}`)
        .then((agents) => {
          if (!Array.isArray(agents)) return;
          const entries = agents
            .filter((a: any) => a && typeof a === "object" && a.id != null)
            .map((a: any) => [String(a.id), typeof a.name === "string" ? a.name : String(a.id)]);
          setAgentNames((prev) => ({ ...prev, ...Object.fromEntries(entries) }));
        })
        .catch(() => {});
    });
  }, [projects]);

  const projOptions = (Array.isArray(projects) ? projects : [])
    .filter((p) => p && (!groupId || p.group_id === groupId))
    .map((p) => ({ value: p.id, label: `${p.path ?? ""}（${p.name ?? ""}）` }));

  const liveTasks = active.reduce((n, r) => n + r.tasks.filter(isLiveTask).length, 0);
  const reviewMrs = active.reduce(
    (n, r) =>
      n +
      r.tasks.filter(
        (task) => task.mr_iid && !task.outcome && ["mr_created", "reviewing", "cicd"].includes(task.status),
      ).length,
    0
  );
  const stats: [string, number, string][] = [
    [t("workbench.statActive"), active.length, ""],
    [t("workbench.statRunning"), liveTasks, "live"],
    [t("workbench.statReview"), reviewMrs, "wait"],
  ];

  return (
    <Page title={t("nav.workbench")} desc={t("workbench.desc")}>
      <div className="wb-bar">
        <SearchSelect
          value={projectId ?? null}
          onChange={(v) => setProjectId(v == null ? undefined : Number(v))}
          clearable
          placeholder={t("workbench.projectPlaceholder")}
          options={projOptions}
          className="w-[280px]"
        />
      </div>
      <Tabs defaultValue="flow" variant="segment">
        <TabsList className="mb-3">
          <TabsTrigger value="flow">{t("workbench.tabFlow")}</TabsTrigger>
          <TabsTrigger value="stats">{t("workbench.tabStats")}</TabsTrigger>
        </TabsList>
        <TabsContent value="flow">
        <div className="wb-bar">
        <div className="wb-legend">
          <span><i className="wb-dot live" /> {t("workbench.legendLive")}</span>
          <span><i className="wb-dot ok" /> {t("workbench.legendOk")}</span>
          <span><i className="wb-dot bad" /> {t("workbench.legendBad")}</span>
          <span><i className="wb-dot idle" /> {t("workbench.legendIdle")}</span>
        </div>
      </div>

      <div className="wb-stats">
        {stats.map(([label, n, tone]) => (
          <div className={`wb-stat ${tone}`} key={label}>
            <b>{n}</b>
            <span>{label}</span>
          </div>
        ))}
      </div>

      <div className="page-card wb-flow">
        {loadErr ? (
          <ErrorState message={loadErr} onRetry={() => { setLoadErr(""); setLoading(true); load(); }} />
        ) : loading ? (
          <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
            <LoaderCircle size={16} className="animate-spin" aria-hidden="true" />
            {t("common.loading")}
          </div>
        ) : (
          <>
            <span className="wb-live-chip">
              <i /> {t("workbench.live")}
            </span>
            {active.length === 0 ? (
              <div className="py-12 text-center text-sm text-muted-foreground">
                {t("workbench.empty")}
              </div>
            ) : (
              <Suspense
                fallback={
                  <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
                    <LoaderCircle size={16} className="animate-spin" aria-hidden="true" />
                    {t("common.loading")}
                  </div>
                }
              >
                <WorkbenchFlow
                  reqs={active}
                  projects={projects}
                  agentNames={agentNames}
                  onOpenReq={(r) => nav(`/reqs/${r.id}`)}
                  onOpenTask={(task) => nav(`/tasks/${task.id}`)}
                  onOpenReqById={(id) => nav(`/reqs/${id}`)}
                  onOpenQa={(r) =>
                    nav(
                      r.test?.batch_id
                        ? `/qa/executions/${r.test.batch_id}`
                        : `/qa/executions?requirement_id=${r.id}`,
                    )
                  }
                  onOpenDeploy={(sys) => nav(`/systems/${sys.id}`)}
                />
              </Suspense>
            )}
          </>
        )}
      </div>

              </TabsContent>
        <TabsContent value="stats">
          <CodeStats groupId={groupId ?? undefined} projectId={projectId} />
        </TabsContent>
      </Tabs>
    </Page>
  );
}
