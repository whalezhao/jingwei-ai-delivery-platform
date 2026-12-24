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
/** 壳层各资源的加载状态：失败态按资源区分，成功后各自清除 */
export type ShellLoadStatus = "loading" | "ok" | "error";
export interface ShellLoadState {
  projects: ShellLoadStatus;
  groups: ShellLoadStatus;
  systems: ShellLoadStatus;
}

interface GroupCtx {
  projects: Project[];
  projectId: number | null;
  setProjectId: (id: number | null) => void;
  groups: Group[];
  groupId: number | null;
  setGroupId: (id: number | null) => void;
  systems: ScopeSystem[];
  /** 壳层项目/研发组/系统各自的加载状态 */
  loadStatus: ShellLoadState;
  refreshSystems: () => Promise<void>;
  /** 重试当前处于失败态的壳层资源（全局失败提示与页面重试共用） */
  retryFailed: () => Promise<void>;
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
  loadStatus: { projects: "ok", groups: "ok", systems: "ok" },
  refreshSystems: async () => {},
  retryFailed: async () => {},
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
  const [loadStatus, setLoadStatus] = useState<ShellLoadState>({
    projects: "loading",
    groups: "loading",
    systems: "loading",
  });

  const refreshProjects = useCallback(async (signal?: AbortSignal) => {
    setLoadStatus((s) => ({ ...s, projects: s.projects === "ok" ? s.projects : "loading" }));
    try {
      const ps = await api<Project[]>("/api/projects", { signal });
      if (signal?.aborted) return;
      setProjects(ps);
      setProjectsLoaded(true);
      setLoadStatus((s) => ({ ...s, projects: "ok" }));
    } catch {
      if (signal?.aborted) return;
      setLoadStatus((s) => ({ ...s, projects: "error" }));
    }
  }, []);

  const refreshGroups = useCallback(async (signal?: AbortSignal) => {
    setLoadStatus((s) => ({ ...s, groups: s.groups === "ok" ? s.groups : "loading" }));
    try {
      const gs = await api<Group[]>("/api/groups", { signal });
      if (signal?.aborted) return;
      setGroups(gs);
      setGroupsLoaded(true);
      setLoadStatus((s) => ({ ...s, groups: "ok" }));
    } catch {
      if (signal?.aborted) return;
      setLoadStatus((s) => ({ ...s, groups: "error" }));
    }
  }, []);

  const refreshSystems = useCallback(async (signal?: AbortSignal) => {
    setLoadStatus((s) => ({ ...s, systems: s.systems === "ok" ? s.systems : "loading" }));
    try {
      const xs = await api<ScopeSystem[]>("/api/systems", { signal });
      if (signal?.aborted) return;
      setSystems(xs);
      setLoadStatus((s) => ({ ...s, systems: "ok" }));
    } catch {
      if (signal?.aborted) return;
      setLoadStatus((s) => ({ ...s, systems: "error" }));
    }
  }, []);

  const loadAll = useCallback(
    async (signal?: AbortSignal) => {
      await Promise.all([refreshProjects(signal), refreshGroups(signal), refreshSystems(signal)]);
    },
    [refreshProjects, refreshGroups, refreshSystems]
  );

  // 只重试失败资源；已成功的资源不重复请求
  const retryFailed = useCallback(async () => {
    const jobs: Promise<void>[] = [];
    if (loadStatus.projects === "error") jobs.push(refreshProjects());
    if (loadStatus.groups === "error") jobs.push(refreshGroups());
    if (loadStatus.systems === "error") jobs.push(refreshSystems());
    await Promise.all(jobs);
  }, [loadStatus, refreshProjects, refreshGroups, refreshSystems]);

  useEffect(() => {
    const ac = new AbortController();
    void loadAll(ac.signal);
    return () => ac.abort();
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
      loadStatus,
      refreshSystems,
      retryFailed,
    }),
    [projects, projectId, groups, groupId, systems, loadStatus, refreshSystems, retryFailed]
  );

  return (
    <Ctx.Provider value={value}>
      {children}
      {Object.values(loadStatus).includes("error") ? (
        <div
          role="alert"
          style={{ top: "calc(var(--app-header-h) + 0.75rem)" }}
          className="fixed right-3 z-[var(--z-popover)] flex items-center gap-2 rounded-lg border border-danger/30 bg-card px-3 py-2 text-xs text-danger shadow-lg"
        >
          <span>{t("common.loadFailed")}</span>
          <button
            type="button"
            onClick={() => void retryFailed()}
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