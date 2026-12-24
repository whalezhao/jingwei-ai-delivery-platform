import { lazy, Suspense, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import {
  createBrowserRouter,
  createHashRouter,
  RouterProvider,
  Link,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useParams,
} from "react-router-dom";
import {
  BarChart3,
  Boxes,
  Brain,
  Bug,
  ChevronDown,
  CirclePlay,
  Code2,
  FileText,
  FlaskConical,
  FolderKanban,
  Gauge,
  History,
  LayoutDashboard,
  Laptop,
  Loader2,
  ListChecks,
  LogOut,
  Network,
  PanelLeft,
  PlugZap,
  Settings,
  SlidersHorizontal,
  Users,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { motion, useReducedMotion } from "motion/react";
import type { MsgKey } from "./i18n";
import { SPRING_LAYOUT } from "./lib/ease";
import Logo, { LogoMark } from "./components/Logo";
import LangSwitch from "./components/LangSwitch";
import ProfileModal, { Me } from "./components/ProfileModal";
import { avatarSrc } from "./components/PersonAvatar";
import { GroupProvider, useGroup } from "./group";
import { useAmEnabled } from "./am";
import { AUTH_EVENT, api, goLogin, isAdmin, pingAuth, token } from "./api";
import ErrorBoundary from "./ui/ErrorBoundary";
import Page from "./ui/Page";
import ErrorState from "./ui/ErrorState";

// 页面全部按路由懒加载：首屏只带壳层与当前页，构建产物按页拆 chunk。
const Login = lazy(() => import("./pages/Login"));
const People = lazy(() => import("./pages/People"));
const Groups = lazy(() => import("./pages/Groups"));
const Projects = lazy(() => import("./pages/Projects"));
const Systems = lazy(() => import("./pages/Systems"));
const SystemDetail = lazy(() => import("./pages/SystemDetail"));
const Requirements = lazy(() => import("./pages/Requirements"));
const RequirementChat = lazy(() => import("./pages/RequirementChat"));
const Tasks = lazy(() => import("./pages/Tasks"));
const TaskDetail = lazy(() => import("./pages/TaskDetail"));
const Workbench = lazy(() => import("./pages/Workbench"));
const Nodes = lazy(() => import("./pages/Nodes"));
const Integrations = lazy(() => import("./pages/Integrations"));
const QaSystem = lazy(() => import("./pages/QaSystem"));
const QaFeature = lazy(() => import("./pages/QaFeature"));
const QaExecution = lazy(() => import("./pages/QaExecution"));
const QaReport = lazy(() => import("./pages/QaReport"));
const QaTasks = lazy(() => import("./pages/QaTasks"));
const QaWorkers = lazy(() => import("./pages/QaWorkers"));
const QaFlows = lazy(() => import("./pages/QaFlows"));
const QaFlowEditor = lazy(() => import("./pages/QaFlowEditor"));
const QaPlayground = lazy(() => import("./pages/QaPlayground"));
const QaProjectSettings = lazy(() => import("./pages/QaProjectSettings"));
const QaHome = lazy(() => import("./pages/qa/QaHome"));
const QaFeatures = lazy(() => import("./pages/qa/QaFeatures"));
const QaCaseRedirect = lazy(() => import("./pages/qa/QaCaseRedirect"));
const QaCaseEditor = lazy(() => import("./pages/qa/QaCaseEditor"));
const QaCaseDraft = lazy(() => import("./pages/qa/QaCaseDraft"));
const QaTaskDetail = lazy(() => import("./pages/qa/QaTaskDetail"));
const QaExecutions = lazy(() => import("./pages/qa/QaExecutions"));
const QaRunDetail = lazy(() => import("./pages/qa/QaRunDetail"));
const QaStats = lazy(() => import("./pages/qa/QaStats"));
const QaBatchReport = lazy(() => import("./pages/qa/QaBatchReport"));
import {
  AnimatedSidebar,
  AnimatedSidebarContent,
  AnimatedSidebarFooter,
  AnimatedSidebarGroup,
  AnimatedSidebarGroupContent,
  AnimatedSidebarGroupLabel,
  AnimatedSidebarHeader,
  AnimatedSidebarInset,
  AnimatedSidebarMenu,
  AnimatedSidebarMenuButton,
  AnimatedSidebarMenuItem,
  AnimatedSidebarProvider,
  AnimatedSidebarRail,
  AnimatedSidebarTrigger,
  useAnimatedSidebar,
} from "./components/motion/animated-sidebar";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "./components/motion/popover";
import FilterSelect from "./ui/FilterSelect";
import { Drawer } from "./components/motion/drawer";
import { Toaster } from "./ui/toast";
import { ConfirmHost } from "./ui/confirm";
import StatusBar from "./components/StatusBar";
import GrokBall from "./components/GrokBall";
import { useAiBallEnabled } from "./aiball";
import { setBallBase } from "./ball";

type MenuItem = {
  path: string;
  key: MsgKey;
  icon: LucideIcon;
  group: "navGroup.delivery" | "navGroup.qa" | "navGroup.org";
  match: string[];
  exact?: boolean;
  /** 仅管理员可见/可访问（对应后端 require_admin 的页面） */
  adminOnly?: boolean;
};

/** 菜单分三组：交付 → 测试 → 组织；组内序按本数组顺序过滤。 */
const MENU: MenuItem[] = [
  {
    path: "/workbench",
    key: "nav.workbench",
    icon: LayoutDashboard,
    group: "navGroup.delivery",
    match: ["/workbench"],
  },
  {
    path: "/reqs",
    key: "nav.requirements",
    icon: FileText,
    group: "navGroup.delivery",
    match: ["/reqs"],
  },
  {
    path: "/tasks",
    key: "nav.tasks",
    icon: Code2,
    group: "navGroup.delivery",
    match: ["/tasks"],
  },
  {
    path: "/nodes",
    key: "nav.nodes",
    icon: Laptop,
    group: "navGroup.delivery",
    match: ["/nodes"],
    adminOnly: true,
  },
  {
    path: "/integrations",
    key: "nav.integrations",
    icon: PlugZap,
    group: "navGroup.delivery",
    match: ["/integrations"],
    adminOnly: true,
  },
  {
    path: "/projects",
    key: "nav.projects",
    icon: FolderKanban,
    group: "navGroup.org",
    match: ["/projects"],
  },
  {
    path: "/groups",
    key: "nav.groups",
    icon: Network,
    group: "navGroup.org",
    match: ["/groups"],
  },
  {
    path: "/systems",
    key: "nav.systems",
    icon: Boxes,
    group: "navGroup.org",
    match: ["/systems"],
  },
  {
    path: "/people",
    key: "nav.people",
    icon: Users,
    group: "navGroup.org",
    match: ["/people"],
  },
  {
    path: "/qa",
    key: "qa.nav.home",
    icon: Gauge,
    group: "navGroup.qa",
    match: ["/qa"],
    exact: true,
  },
  {
    path: "/qa/features",
    key: "qa.nav.features",
    icon: ListChecks,
    group: "navGroup.qa",
    match: ["/qa/features", "/qa/cases"],
  },
  {
    path: "/qa/tasks",
    key: "qa.nav.tasks",
    icon: CirclePlay,
    group: "navGroup.qa",
    match: ["/qa/tasks"],
  },
  {
    path: "/qa/executions",
    key: "qa.nav.executions",
    icon: History,
    group: "navGroup.qa",
    match: ["/qa/executions", "/qa/batches", "/qa/runs"],
  },
  {
    path: "/qa/flows",
    key: "qa.nav.flows",
    icon: Workflow,
    group: "navGroup.qa",
    match: ["/qa/flows"],
  },
  {
    path: "/qa/debuggers",
    key: "qa.nav.debuggers",
    icon: Bug,
    group: "navGroup.qa",
    match: ["/qa/debuggers", "/qa/playground"],
  },
  {
    path: "/qa/workers",
    key: "qa.nav.workers",
    icon: FlaskConical,
    group: "navGroup.qa",
    match: ["/qa/workers"],
  },
  {
    path: "/qa/stats",
    key: "qa.nav.stats",
    icon: BarChart3,
    group: "navGroup.qa",
    match: ["/qa/stats"],
  },
];

const GROUPS = ["navGroup.delivery", "navGroup.qa", "navGroup.org"] as const;

function SidebarBrand() {
  const { state } = useAnimatedSidebar();
  return (
    <div className="flex h-9 items-center px-1">
      {state === "collapsed" ? <LogoMark size={28} /> : <Logo size={26} />}
    </div>
  );
}

function AgentMemoryLink() {
  const { t } = useTranslation();
  const open = async () => {
    // 先同步开标签页，避免 await 之后再 window.open 被浏览器当弹窗拦掉
    const tab = window.open("about:blank", "_blank");
    if (tab) tab.opener = null;
    // 面板的登录态在 localStorage（tdai-panel.session）。/am/ 反代到面板，同源下
    // 才能用本人绑定的 user_key 免登；未绑定时照常进面板登录页。
    try {
      const s = await api<{ bound: boolean; instance_id: string; user_key?: string; user?: unknown }>(
        "/api/am/panel-session",
      );
      if (s.bound && s.user_key) {
        localStorage.setItem(
          "tdai-panel.session",
          JSON.stringify({
            authMethod: "user_key",
            instanceId: s.instance_id,
            instanceName: s.instance_id,
            userKey: s.user_key,
            user: s.user,
          }),
        );
      }
    } catch {
      /* 后端不可达时照常打开面板，由面板自己要求登录 */
    }
    if (tab) tab.location.replace("/am/");
    else location.assign("/am/");
  };
  return (
    <button
      type="button"
      onClick={open}
      title={t("app.agentMemory")}
      className="inline-flex h-9 items-center gap-1.5 rounded-full border border-border bg-card px-2.5 text-sm text-muted-foreground transition-colors hover:border-(--color-border-strong) hover:text-foreground"
    >
      <Brain className="size-4" />
      <span className="max-sm:hidden">{t("app.agentMemory")}</span>
    </button>
  );
}

function AvatarMenu({
  avatar,
  onProfile,
}: {
  avatar: string | null;
  onProfile: () => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const user = localStorage.getItem("vega_user") || t("app.account");
  const src = avatarSrc(avatar);

  const logout = () => {
    setOpen(false);
    token.clear();
    localStorage.removeItem("vega_admin");
    localStorage.removeItem("vega_user");
    // 清掉点击顶栏时写给同源 /am/ 面板的会话，避免下一个人沿用上一个人的身份
    localStorage.removeItem("tdai-panel.session");
    pingAuth();
    goLogin();
  };

  return (
    <Popover open={open} onOpenChange={setOpen} align="end" sideOffset={10}>
      <PopoverTrigger>
        <button
          type="button"
          className="flex h-9 items-center gap-2 rounded-full border border-border bg-card pl-1 pr-2.5 text-sm transition-colors hover:border-(--color-border-strong)"
        >
          {src ? (
            <img
              src={src}
              alt=""
              className="size-7 rounded-full object-cover"
            />
          ) : (
            <span className="grid size-7 place-items-center rounded-full bg-muted text-xs font-medium text-foreground">
              {user.slice(0, 1)}
            </span>
          )}
          <span className="hidden max-w-24 truncate text-[0.8125rem] sm:block">
            {user}
          </span>
          <ChevronDown className="size-3.5 text-muted-foreground" />
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-56 p-1.5">
        <div className="border-b border-border px-2.5 pb-2 pt-1.5">
          <div className="truncate text-sm font-medium text-foreground">
            {user}
          </div>
          <div className="text-[0.6875rem] text-muted-foreground">
            {t("app.brand")}
          </div>
        </div>
        <div className="pt-1">
          <button
            type="button"
            onClick={() => {
              setOpen(false);
              onProfile();
            }}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-sm text-foreground transition-colors hover:bg-muted"
          >
            <Settings className="size-4 text-muted-foreground" />
            {t("app.profile")}
          </button>
          <button
            type="button"
            onClick={logout}
            className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-sm text-destructive transition-colors hover:bg-destructive/5"
          >
            <LogOut className="size-4" />
            {t("app.logout")}
          </button>
        </div>
      </PopoverContent>
    </Popover>
  );
}

const SIDEBAR_STORAGE_KEY = "vega_sidebar_open";

function readSidebarOpen(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_STORAGE_KEY) !== "0";
  } catch {
    return true;
  }
}

function Shell() {
  const loc = useLocation();
  const nav = useNavigate();
  const { t } = useTranslation();
  const amOn = useAmEnabled();
  const ballOn = useAiBallEnabled();
  const { projects, projectId, setProjectId, groups, groupId, setGroupId } =
    useGroup();
  const admin = isAdmin();
  const reduce = useReducedMotion();
  const [hoveredNav, setHoveredNav] = useState<string | null>(null);
  const [myAvatar, setMyAvatar] = useState<string | null>(null);
  const [meRecord, setMeRecord] = useState<Me | null>(null);
  const [profileOpen, setProfileOpen] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(readSidebarOpen);
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);
  const mainRef = useRef<HTMLElement>(null);
  const headerRef = useRef<HTMLElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const prevPathRef = useRef(loc.pathname);

  // 壳层高度由实际布局量出写入 CSS 变量（顶栏换行/缩放变化时不依赖 56px 估算）
  useEffect(() => {
    const root = document.documentElement;
    const sync = () => {
      if (headerRef.current) {
        root.style.setProperty(
          "--app-header-h",
          `${Math.round(headerRef.current.getBoundingClientRect().height)}px`,
        );
      }
      if (scrollRef.current) {
        root.style.setProperty(
          "--app-content-h",
          `${Math.round(scrollRef.current.clientHeight)}px`,
        );
      }
    };
    sync();
    const ro = new ResizeObserver(sync);
    if (headerRef.current) ro.observe(headerRef.current);
    if (scrollRef.current) ro.observe(scrollRef.current);
    window.addEventListener("resize", sync);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", sync);
    };
  }, []);

  const changeSidebarOpen = (next: boolean) => {
    setSidebarOpen(next);
    try {
      window.localStorage.setItem(SIDEBAR_STORAGE_KEY, next ? "1" : "0");
    } catch {
      // 存储不可用不影响当前会话
    }
  };

  // 路由切换后回到顶部并把焦点交给主内容区，读屏会从新页面开始播报
  useEffect(() => {
    if (prevPathRef.current === loc.pathname) return;
    prevPathRef.current = loc.pathname;
    window.scrollTo(0, 0);
    scrollRef.current?.scrollTo({ top: 0 });
    mainRef.current?.focus({ preventScroll: true });
  }, [loc.pathname]);

  // 顶栏头像跟随「我的」人员记录：只在挂载/登录与 vega-me-updated 时刷新，不再每次导航拉全量人员
  useEffect(() => {
    const refreshMe = () => {
      if (!token.get()) return;
      api<any[]>("/api/people")
        .then((ps) => {
          const me = ps.find(
            (p) => String(p.id) === localStorage.getItem("vega_me"),
          );
          setMyAvatar(me?.avatar || null);
          setMeRecord((me as Me) || null);
        })
        .catch(() => {});
    };
    refreshMe();
    window.addEventListener("vega-me-updated", refreshMe);
    window.addEventListener(AUTH_EVENT, refreshMe);
    return () => {
      window.removeEventListener("vega-me-updated", refreshMe);
      window.removeEventListener(AUTH_EVENT, refreshMe);
    };
  }, []);

  // 非 AI 页面回到待机；需求对话 / 任务详情各自按工作状态接管
  useEffect(() => {
    if (loc.pathname.startsWith("/reqs/") || loc.pathname.startsWith("/tasks/")) return;
    setBallBase("02");
  }, [loc.pathname]);

  const activePath = (item: MenuItem) =>
    item.exact
      ? loc.pathname === item.path
      : item.match.some(
          (path) => loc.pathname === path || loc.pathname.startsWith(`${path}/`),
        );

  return (
    <AnimatedSidebarProvider
      open={sidebarOpen}
      onOpenChange={changeSidebarOpen}
      style={
        {
          "--sidebar-width": "236px",
          "--sidebar-width-icon": "68px",
        } as CSSProperties
      }
    >
      <a
        href="#main-content"
        className="skip-link"
        onClick={(event) => {
          event.preventDefault();
          mainRef.current?.scrollIntoView();
          mainRef.current?.focus({ preventScroll: true });
        }}
      >
        {t("app.skipToContent")}
      </a>
      <AnimatedSidebar
        collapsible="icon"
        ariaLabel={t("app.brand")}
        panelClassName="bg-[var(--brand-warm)]"
      >
        <AnimatedSidebarHeader className="px-3 pb-1 pt-3">
          <SidebarBrand />
        </AnimatedSidebarHeader>
        <AnimatedSidebarContent className="py-1">
          {/* 织纹：一根经线串起所有菜单，每条菜单一根纬线，激活项金纬（对齐登录页） */}
          <div
            className="nav-weave"
            onMouseLeave={() => setHoveredNav(null)}
          >
          {GROUPS.map((groupKey) => (
            <AnimatedSidebarGroup key={groupKey} className="py-1">
              <AnimatedSidebarGroupLabel className="mb-0.5 h-5">
                {t(groupKey)}
              </AnimatedSidebarGroupLabel>
              <AnimatedSidebarGroupContent>
                <AnimatedSidebarMenu className="gap-0.5">
                  {MENU.filter(
                    (item) => item.group === groupKey && (!item.adminOnly || admin),
                  ).map((item) => {
                    const Icon = item.icon;
                    const active = activePath(item);
                    return (
                      <AnimatedSidebarMenuItem
                        key={item.path}
                        onMouseEnter={() => setHoveredNav(item.path)}
                      >
                        {active && (
                          <motion.span
                            layoutId="nav-weave-tick"
                            transition={
                              reduce ? { duration: 0 } : SPRING_LAYOUT
                            }
                            className="nav-weave-tick"
                          />
                        )}
                        {!active && hoveredNav === item.path && (
                          <motion.span
                            layoutId="nav-weave-hover"
                            transition={
                              reduce ? { duration: 0 } : SPRING_LAYOUT
                            }
                            className="nav-hover-line"
                          />
                        )}
                        <AnimatedSidebarMenuButton
                          className="min-h-8"
                          icon={
                            <Icon
                              className={
                                active
                                  ? "size-[18px] text-primary"
                                  : "size-[18px]"
                              }
                              strokeWidth={1.8}
                            />
                          }
                          isActive={active}
                          onSelect={() => nav(item.path)}
                        >
                          {t(item.key)}
                        </AnimatedSidebarMenuButton>
                      </AnimatedSidebarMenuItem>
                    );
                  })}
                </AnimatedSidebarMenu>
              </AnimatedSidebarGroupContent>
            </AnimatedSidebarGroup>
          ))}
          </div>
        </AnimatedSidebarContent>
        {ballOn && !reduce && (
          <div className="shrink-0 px-4 pb-1">
            <GrokBall />
          </div>
        )}
        <AnimatedSidebarFooter className="px-3 py-2 sm:px-4 sm:py-3">
          <SidebarTagline />
        </AnimatedSidebarFooter>
        <AnimatedSidebarRail />
      </AnimatedSidebar>

      <AnimatedSidebarInset
        ref={mainRef}
        id="main-content"
        tabIndex={-1}
        className="h-svh overflow-hidden outline-none"
      >
        <header
          ref={headerRef}
          data-app-header=""
          className="sticky top-0 z-[var(--z-header)] flex flex-wrap items-center gap-2 border-b border-border bg-background/85 px-3 py-2 backdrop-blur-xl sm:px-4 lg:h-14 lg:flex-nowrap lg:py-0"
        >
          <AnimatedSidebarTrigger
            aria-label={t("app.toggleMenu")}
            className="text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground"
          >
            <PanelLeft className="size-[18px]" />
          </AnimatedSidebarTrigger>

          <div className="md:hidden">
            <Logo size={24} showCategory={false} />
          </div>

          <div className="ml-auto flex items-center gap-2 max-lg:order-last max-lg:w-full">
            <FilterSelect
              value={projectId}
              onChange={setProjectId}
              options={projects.map((p) => ({
                value: p.id,
                label: p.code ? `${p.name}（${p.code}）` : p.name,
              }))}
              placeholder={t("app.allProjects")}
              allLabel={t("app.allProjects")}
              className="flex-1 lg:w-[190px] lg:flex-none"
            />
            <FilterSelect
              value={groupId}
              onChange={setGroupId}
              options={groups
                .filter((g) => !projectId || g.project_id === projectId)
                .map((g) => ({ value: g.id, label: g.name }))}
              placeholder={t("app.allGroups")}
              allLabel={t("app.allGroups")}
              className="w-[170px] max-sm:hidden"
            />
            <button
              type="button"
              onClick={() => setMobileFiltersOpen(true)}
              aria-label={t("app.filters")}
              className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border border-border bg-card px-2.5 text-xs text-muted-foreground transition-colors hover:text-foreground sm:hidden"
            >
              <SlidersHorizontal className="size-4" aria-hidden="true" />
              {t("app.filters")}
              {projectId || groupId ? (
                <span className="grid size-4 place-items-center rounded-full bg-primary text-[0.625rem] text-primary-foreground">
                  {(projectId ? 1 : 0) + (groupId ? 1 : 0)}
                </span>
              ) : null}
            </button>
          </div>

          <div className="ml-auto flex items-center gap-2 lg:ml-0">
            {amOn && (
              <div className="hidden sm:flex">
                <AgentMemoryLink />
              </div>
            )}
            <a
              href="https://github.com/whalezhao/jingwei-ai-delivery-platform"
              target="_blank"
              rel="noreferrer"
              title="GitHub"
              className="hidden size-9 items-center justify-center rounded-full border border-border bg-card text-muted-foreground transition-colors hover:border-(--color-border-strong) hover:text-foreground sm:inline-flex"
            >
              {/* GitHub 官方 mark（lucide 已移除品牌图标） */}
              <svg viewBox="0 0 16 16" aria-hidden className="size-4" fill="currentColor">
                <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.012 8.012 0 0 0 16 8c0-4.42-3.58-8-8-8z" />
              </svg>
            </a>
            <LangSwitch />
            <AvatarMenu
              avatar={myAvatar}
              onProfile={() => setProfileOpen(true)}
            />
          </div>
        </header>

        <div
          ref={scrollRef}
          data-app-scroll=""
          className="flex min-h-0 flex-1 flex-col overflow-y-auto [scrollbar-gutter:stable]"
        >
          <ErrorBoundary key={loc.pathname}>
            <Suspense fallback={<RouteFallback />}>
              <Routes>
                <Route path="/" element={<Navigate to="/workbench" replace />} />
                <Route path="*" element={<NotFound />} />
            <Route path="/workbench" element={<Workbench />} />
            <Route path="/reqs" element={<Requirements />} />
            <Route path="/reqs/:id" element={<RequirementChat />} />
            <Route path="/tasks" element={<Tasks />} />
            <Route path="/tasks/:id" element={<TaskDetail />} />
            <Route path="/qa" element={<QaHome />} />
            <Route path="/qa/projects" element={<Navigate to="/systems" replace />} />
            <Route path="/qa/projects/:pid" element={<LegacyQaProjectRedirect />} />
            <Route path="/qa/projects/:pid/settings" element={<QaProjectSettings />} />
            <Route path="/qa/features" element={<QaFeatures />} />
            <Route path="/qa/features/:fid" element={<QaFeature />} />
            <Route path="/qa/features/:fid/cases/new" element={<QaCaseEditor />} />
            <Route path="/qa/cases/new/:fid" element={<QaCaseDraft />} />
            <Route path="/qa/cases/:cid/ai" element={<QaCaseDraft />} />
            <Route path="/qa/cases/:cid/edit" element={<QaCaseEditor />} />
            <Route path="/qa/cases/:cid" element={<QaCaseRedirect />} />
            <Route path="/qa/tasks" element={<QaTasks />} />
            <Route path="/qa/tasks/:tid" element={<QaTaskDetail />} />
            <Route path="/qa/executions" element={<QaExecutions />} />
            <Route path="/qa/executions/:bid" element={<QaExecution />} />
            <Route path="/qa/executions/:bid/report" element={<QaBatchReport />} />
            <Route path="/qa/runs/:rid" element={<QaRunDetail />} />
            <Route path="/qa/runs/:rid/report" element={<QaReport />} />
            <Route path="/qa/stats" element={<QaStats />} />
            <Route path="/qa/debuggers" element={<QaPlayground />} />
            <Route path="/qa/flows" element={<QaFlows />} />
            <Route path="/qa/flows/:fid" element={<QaFlowEditor />} />
            <Route path="/qa/playground" element={<QaPlayground />} />
            <Route path="/people" element={<People />} />
            <Route path="/groups" element={<Groups />} />
            <Route path="/projects" element={<Projects />} />
            <Route path="/systems" element={<Systems />} />
          <Route path="/systems/:id" element={<SystemDetail />} />
            <Route path="/systems/:id/qa" element={<QaSystem />} />
            <Route
              path="/systems/:id/qa/features/:fid"
              element={<QaFeature />}
            />
            <Route path="/qa/batches/:bid" element={<QaExecution />} />
            <Route path="/qa/workers" element={<QaWorkers />} />
            <Route path="/nodes" element={<RequireAdmin><Nodes /></RequireAdmin>} />
            <Route path="/integrations" element={<RequireAdmin><Integrations /></RequireAdmin>} />
              </Routes>
            </Suspense>
          </ErrorBoundary>
        </div>
        <StatusBar />
      </AnimatedSidebarInset>

      <Drawer
        open={mobileFiltersOpen}
        onOpenChange={setMobileFiltersOpen}
        side="right"
        ariaLabel={t("app.filtersTitle")}
      >
        <div className="flex h-full flex-col gap-4 p-4">
          <div className="flex items-center justify-between">
            <h2 className="m-0 text-base font-semibold text-foreground">
              {t("app.filtersTitle")}
            </h2>
            <button
              type="button"
              onClick={() => setMobileFiltersOpen(false)}
              className="rounded-lg px-2 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              {t("common.close")}
            </button>
          </div>
          <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
            {t("nav.projects")}
            <FilterSelect
              value={projectId}
              onChange={setProjectId}
              options={projects.map((p) => ({
                value: p.id,
                label: p.code ? `${p.name}（${p.code}）` : p.name,
              }))}
              placeholder={t("app.allProjects")}
              allLabel={t("app.allProjects")}
              className="w-full"
            />
          </label>
          <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
            {t("nav.groups")}
            <FilterSelect
              value={groupId}
              onChange={setGroupId}
              options={groups
                .filter((g) => !projectId || g.project_id === projectId)
                .map((g) => ({ value: g.id, label: g.name }))}
              placeholder={t("app.allGroups")}
              allLabel={t("app.allGroups")}
              className="w-full"
            />
          </label>
        </div>
      </Drawer>
      <ProfileModal
        open={profileOpen}
        me={meRecord}
        onClose={() => setProfileOpen(false)}
      />
      <Toaster />
      <ConfirmHost />
    </AnimatedSidebarProvider>
  );
}

function SidebarTagline() {
  const { state } = useAnimatedSidebar();
  // 折叠态保留同样高度（不可见），与主区底部 StatusBar 的 border-t 对齐
  const collapsed = state === "collapsed";
  return (
    <div
      aria-hidden={collapsed || undefined}
      className={`flex items-center gap-2 text-[0.6875rem] text-muted-foreground${collapsed ? " invisible" : ""}`}
    >
      <span className="size-1.5 shrink-0 rounded-full bg-[var(--gold)]" />
      <span className="truncate">
        © {new Date().getFullYear()} Pansoft · MIT License
      </span>
    </div>
  );
}

/** 管理页路由门禁：非管理员直接访问菜单隐藏页时给页面级说明，而不是白屏或一屏 403。 */
function RequireAdmin({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  if (!isAdmin()) {
    return (
      <Page title={t("common.adminOnly")}>
        <ErrorState message={t("common.adminOnlyHint")} />
      </Page>
    );
  }
  return <>{children}</>;
}

/** 旧 QA 系统详情链接（/qa/projects/:pid）落到经纬系统测试页。 */
function LegacyQaProjectRedirect() {
  const { pid } = useParams();
  const { search } = useLocation();
  return <Navigate to={`/systems/${pid}/qa${search}`} replace />;
}

/** 懒加载页面的轻量占位。 */
function RouteFallback() {
  const { t } = useTranslation();
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex items-center justify-center gap-2 px-6 py-24 text-sm text-muted-foreground"
    >
      <Loader2 className="size-4 animate-spin" aria-hidden="true" />
      {t("common.loading")}
    </div>
  );
}

/** 未知路径的 404 页：不再静默跳回工作台。 */
function NotFound() {
  const { t } = useTranslation();
  return (
    <div className="flex flex-col items-center justify-center gap-3 px-4 py-20 text-center">
      <div className="text-4xl font-semibold tracking-tight text-muted-foreground">
        404
      </div>
      <p className="m-0 text-sm text-muted-foreground">
        {t("common.pageNotFound")}
      </p>
      <Link
        to="/workbench"
        className="inline-flex h-9 items-center rounded-lg border border-border bg-card px-3 text-sm text-foreground transition-colors hover:border-(--color-border-strong)"
      >
        {t("common.backHome")}
      </Link>
    </div>
  );
}

/** 登录态守卫：token 变化时靠 AUTH_EVENT 触发重渲染（否则元素会停留在登录前的取值）。 */
function Guard() {
  const loc = useLocation();
  const [authed, setAuthed] = useState(() => !!token.get());
  useEffect(() => {
    const h = () => setAuthed(!!token.get());
    window.addEventListener(AUTH_EVENT, h);
    return () => window.removeEventListener(AUTH_EVENT, h);
  }, []);
  return authed ? (
    <GroupProvider>
      <Shell />
    </GroupProvider>
  ) : (
    <Navigate to="/login" replace state={{ from: loc.pathname + loc.search }} />
  );
}

export default function App() {
  // 数据路由器：编辑页的 useBlocker 离开守卫依赖 data router 上下文。
  const router = useMemo(() => {
    const routes = [
      {
        path: "/login",
        element: (
          <Suspense fallback={<RouteFallback />}>
            <Login />
          </Suspense>
        ),
      },
      { path: "/*", element: <Guard /> },
    ];
    return window.VEGA_HASH_ROUTER
      ? createHashRouter(routes)
      : createBrowserRouter(routes);
  }, []);
  return <RouterProvider router={router} />;
}