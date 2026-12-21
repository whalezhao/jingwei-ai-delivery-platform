import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import { api } from "./api";

/** 顶栏全局检索：项目 + 研发组。null = 全部，持久化在 localStorage。 */
interface Project {
  id: number;
  name: string;
  code: string | null;
}
export interface Group {
  id: number;
  name: string;
  project_id: number | null;
  /** agent-memory 团队：系统没单独配时按所属研发组兜底 */
  am_team_id?: string | null;
}
export interface ScopeSystem {
  id: number;
  group_id: number;
  name: string;
  path: string;
  code_prefix: string;
  /** agent-memory 团队：多仓需求按「同组 + 同 am_team」筛关联系统用 */
  am_team_id?: string | null;
}
/** 有效 AM 团队：系统自身配置优先，否则回落到所属研发组（与后端 _resolve_systems 同口径）。 */
export function effectiveTeam(
  system: ScopeSystem | undefined,
  groups: Group[]
): string | null {
  if (!system) return null;
  return (
    system.am_team_id ||
    groups.find((g) => g.id === system.group_id)?.am_team_id ||
    null
  );
}
interface GroupCtx {
  projects: Project[];
  projectId: number | null;
  setProjectId: (id: number | null) => void;
  groups: Group[];
  groupId: number | null;
  setGroupId: (id: number | null) => void;
  systems: ScopeSystem[];
  refreshSystems: () => Promise<void>;
  /** 页面自身刷新成功后清除右下角加载失败提示 */
  clearLoadFailed: () => void;
}

const KEY_PROJECT = "vega_project";
const KEY = "vega_group";

const readId = (key: string) => {
  const n = Number(localStorage.getItem(key));
  return Number.isFinite(n) && n > 0 ? n : null;
};

const Ctx = createContext<GroupCtx>({
  projects: [],
  projectId: null,
  setProjectId: () => {},
  groups: [],
  groupId: null,
  setGroupId: () => {},
  systems: [],
  refreshSystems: async () => {},
  clearLoadFailed: () => {},
});

export function GroupProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectsLoaded, setProjectsLoaded] = useState(false);
  const [projectId, setProjectIdState] = useState<number | null>(() => readId(KEY_PROJECT));
  const [groups, setGroups] = useState<Group[]>([]);
  const [groupsLoaded, setGroupsLoaded] = useState(false);
  const [groupId, setGroupIdState] = useState<number | null>(() => readId(KEY));
  // Requirements 新建弹窗要按研发组选系统，列表页不再用系统维度筛选
  const [systems, setSystems] = useState<ScopeSystem[]>([]);
  const [loadFailed, setLoadFailed] = useState(false);

  const refreshSystems = useCallback(
    () =>
      api<ScopeSystem[]>("/api/systems").then(
        (xs) => {
          setSystems(xs);
          setLoadFailed(false);
        },
        () => setLoadFailed(true),
      ),
    []
  );

  const clearLoadFailed = useCallback(() => setLoadFailed(false), []);

  const loadAll = useCallback(async () => {
    setLoadFailed(false);
    const results = await Promise.allSettled([
      api<Project[]>("/api/projects").then((ps) => {
        setProjects(ps);
        setProjectsLoaded(true);
      }),
      api<Group[]>("/api/groups").then((gs) => {
        setGroups(gs);
        setGroupsLoaded(true);
      }),
      refreshSystems(),
    ]);
    if (results.some((r) => r.status === "rejected")) setLoadFailed(true);
  }, [refreshSystems]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // 存过的项目被删了 → 回到全部
  useEffect(() => {
    if (!projectsLoaded) return;
    setProjectIdState((cur) => {
      if (cur && !projects.some((p) => p.id === cur)) {
        localStorage.removeItem(KEY_PROJECT);
        return null;
      }
      return cur;
    });
  }, [projects, projectsLoaded]);

  // 存过的组被删了，或已不属于当前项目 → 回到全部
  useEffect(() => {
    if (!groupsLoaded) return;
    const project = projects.find((p) => p.id === projectId);
    setGroupIdState((cur) => {
      const group = cur ? groups.find((g) => g.id === cur) : undefined;
      if (cur && (!group || (project && group.project_id !== project.id))) {
        localStorage.removeItem(KEY);
        return null;
      }
      return cur;
    });
  }, [groups, groupsLoaded, projects, projectId]);

  const value = useMemo<GroupCtx>(
    () => ({
      projects,
      projectId,
      setProjectId: (id) => {
        setProjectIdState(id);
        if (id) localStorage.setItem(KEY_PROJECT, String(id));
        else localStorage.removeItem(KEY_PROJECT);
      },
      groups,
      groupId,
      setGroupId: (id) => {
        setGroupIdState(id);
        if (id) localStorage.setItem(KEY, String(id));
        else localStorage.removeItem(KEY);
      },
      systems,
      refreshSystems,
      clearLoadFailed,
    }),
    [projects, projectId, groups, groupId, systems, refreshSystems, clearLoadFailed]
  );

  return (
    <Ctx.Provider value={value}>
      {children}
      {loadFailed ? (
        <div
          role="alert"
          className="fixed bottom-14 right-3 z-[80] flex items-center gap-2 rounded-lg border border-danger/30 bg-card px-3 py-2 text-xs text-danger shadow-lg"
        >
          <span>{t("common.loadFailed")}</span>
          <button
            type="button"
            onClick={() => void loadAll()}
            className="rounded-md border border-danger/30 px-2 py-0.5 text-danger transition-colors hover:bg-danger/10"
          >
            {t("common.retry")}
          </button>
        </div>
      ) : null}
    </Ctx.Provider>
  );
}

export const useGroup = () => useContext(Ctx);