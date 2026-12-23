// 需求 30 多仓场景：后端行在代码评审、前端行已合并，CI/自动合并列后端行应为空槽
// 运行：node e2e-evidence/workbench-stage-cards-2026-12-23/capture-req30.mjs <baseUrl>
import { createRequire } from "node:module";
import { writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require("/Users/han/.npm/_npx/9833c18b2d85bc59/node_modules/playwright");

const here = dirname(fileURLToPath(import.meta.url));
const base = process.argv[2] || "http://127.0.0.1:5188";
const shaC = "c".repeat(40);

const backendSys = {
  id: 301,
  name: "backend-service",
  path: "demo/backend-service",
  code_prefix: "BE",
  group_id: 1,
  am_team_id: "team-backend",
};
const frontendSys = {
  id: 302,
  name: "frontend-web",
  path: "demo/frontend-web",
  code_prefix: "FE",
  group_id: 1,
  am_team_id: "team-frontend",
};

const systemsOut = [
  {
    id: 301,
    name: "backend-service",
    path: "demo/backend-service",
    role: "primary",
    scope: "change",
    review_on: true,
    merge_on: true,
    deploy_on: true,
    owners: ["王五"],
    deploy: null,
  },
  {
    id: 302,
    name: "frontend-web",
    path: "demo/frontend-web",
    role: "related",
    scope: "change",
    review_on: true,
    merge_on: true,
    deploy_on: true,
    owners: ["赵六"],
    deploy: null,
  },
];

const tasks = [
  {
    id: 3001,
    code: "TASK-3001",
    title: "后端订单接口开发",
    status: "reviewing",
    system_id: 301,
    system_name: "backend-service",
    rework_round: 0,
    can_open: true,
    branch: "feat/order-api",
    runner_name: "runner-01",
    expert_name: "李四",
    mr_iid: 69,
    mr_url: "https://gitlab.example/demo/-/merge_requests/69",
    error: null,
    outcome: null,
    merge_blocker: "review_modify",
    agents: { sub: 1, events: 20 },
    notify: null,
    created_at: "2026-12-22T05:00:00Z",
    started_at: "2026-12-22T05:02:00Z",
    finished_at: "2026-12-22T05:30:00Z",
    updated_at: "2026-12-23T09:10:00Z",
    merged_at: null,
    mr: {
      verdict: "modify",
      gate: "ci:running",
      pipeline_url: "https://gitlab.example/demo/-/pipelines/69",
      flow_state: "opened",
      target_branch: "main",
      title: "后端订单接口",
      summary: "需要补充边界条件处理",
      issues: 2,
      blockers: 1,
      suggestions: 1,
      merge_commit_sha: null,
      error: null,
      created_at: "2026-12-22T06:00:00Z",
      updated_at: "2026-12-23T09:10:00Z",
    },
    ci: {
      status: "running",
      pipeline_id: 69,
      name: "verify",
      url: "https://gitlab.example/demo/-/pipelines/69",
      duration: null,
      updated_at: "2026-12-23T09:10:00Z",
      failed_jobs: [],
    },
  },
  {
    id: 3002,
    code: "TASK-3002",
    title: "前端订单页面适配",
    status: "done",
    system_id: 302,
    system_name: "frontend-web",
    rework_round: 0,
    can_open: true,
    branch: "feat/order-web",
    runner_name: "runner-02",
    expert_name: "王五",
    mr_iid: 70,
    mr_url: "https://gitlab.example/demo/-/merge_requests/70",
    error: null,
    outcome: "merged",
    merge_blocker: null,
    agents: { sub: 0, events: 12 },
    notify: {
      at: "2026-12-22T09:30:00Z",
      ok: true,
      reason: "mr_merged",
      channel: "octo",
    },
    created_at: "2026-12-22T07:00:00Z",
    started_at: "2026-12-22T07:02:00Z",
    finished_at: "2026-12-22T09:18:00Z",
    updated_at: "2026-12-22T09:30:00Z",
    merged_at: "2026-12-22T09:30:00Z",
    mr: {
      verdict: "approve",
      gate: "",
      pipeline_url: "https://gitlab.example/demo/-/pipelines/88",
      flow_state: "merged",
      target_branch: "main",
      title: "前端订单页面",
      summary: "已自动放行合并",
      issues: 0,
      blockers: 0,
      suggestions: 0,
      merge_commit_sha: shaC,
      error: null,
      created_at: "2026-12-22T08:00:00Z",
      updated_at: "2026-12-22T09:30:00Z",
    },
    ci: {
      status: "success",
      pipeline_id: 88,
      name: "verify",
      url: "https://gitlab.example/demo/-/pipelines/88",
      duration: 145.0,
      updated_at: "2026-12-22T09:25:00Z",
      failed_jobs: [],
    },
  },
];

const req30 = {
  id: 30,
  code: "REQ-30",
  title: "需求 30：多仓任务进度分叉",
  req_type: "requirement",
  status: "confirmed",
  parent_requirement_id: null,
  bug_round: 0,
  bug_summary: null,
  iteration_branches: {},
  can_open: true,
  claimant_name: "张三",
  created_at: "2026-12-22T02:00:00Z",
  system_id: 301,
  system_name: "backend-service",
  systems: systemsOut,
  group_id: 1,
  doc_final: true,
  plan_final: true,
  doc: {
    version: 1,
    filename: "订单改造方案-v1.md",
    time: "2026-12-22T03:00:00Z",
  },
  plan: { version: 1, time: "2026-12-22T04:00:00Z", chars: 1280 },
  plan_egm: false,
  plan_reviews: [
    {
      id: 1,
      plan_version_id: 1,
      version: 1,
      status: "done",
      blockers: 0,
      mode: "light",
      created_at: "2026-12-22T04:10:00Z",
      updated_at: "2026-12-22T04:16:00Z",
    },
  ],
  review_on: true,
  merge_on: true,
  owners: ["王五", "赵六"],
  doc_agent: null,
  plan_agent: null,
  deploy_on: true,
  rework: null,
  deploy: null,
  test: null,
  notify: null,
  tasks,
};

const payload = { requirements: [req30], default_group_id: 1 };
writeFileSync(join(here, "req30-payload.json"), JSON.stringify(payload, null, 2));

const browser = await chromium.launch({
  headless: true,
  executablePath:
    "/Users/han/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
});
const context = await browser.newContext({
  viewport: { width: 2800, height: 1400 },
  deviceScaleFactor: 1,
});
await context.addInitScript(() => {
  localStorage.setItem("vega_token", "e2e-mock-token");
  localStorage.setItem("vega_group", "1");
});
const page = await context.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("console", (m) => {
  if (m.type() === "error") errors.push(m.text());
});

await page.route("**/api/**", async (route) => {
  const url = new URL(route.request().url());
  const path = url.pathname;
  let body = {};
  if (path === "/api/workbench") body = payload;
  else if (path === "/api/systems") body = [backendSys, frontendSys];
  else if (path === "/api/projects")
    body = [
      { id: 301, name: "backend-service", code: "BE", group_id: 1 },
      { id: 302, name: "frontend-web", code: "FE", group_id: 1 },
    ];
  else if (path === "/api/groups")
    body = [{ id: 1, name: "订单研发组", project_id: 301, am_team_id: "team-backend" }];
  else if (path === "/api/am/agents") body = [];
  else if (path === "/api/requirement-test-summaries") body = [];
  else if (path === "/api/status")
    body = { runners: { online: 1, total: 1 }, queue: { running: 1, queued: 0 }, am: false };
  else if (path === "/api/am/status") body = { enabled: false };
  else if (path === "/api/integrations/ai-ball") body = { enabled: false };
  else if (path === "/api/llm/options") body = { options: [] };
  else if (path === "/api/people") body = [{ id: 1, name: "张三" }];
  else body = {};
  await route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
});

await page.goto(`${base}/workbench`, { waitUntil: "networkidle" });
await page.waitForSelector(".wb-node.multi", { timeout: 20000 });
await page.waitForTimeout(1800);

const nodes = await page.locator(".wb-node.multi:visible").evaluateAll((els) =>
  els.map((el) => {
    const lanes = [...el.querySelectorAll("[data-lane-id]")].map((lane) => ({
      id: lane.getAttribute("data-lane-id"),
      spacer: lane.classList.contains("wb-lane-spacer"),
      text: (lane.innerText || "").replace(/\s+/g, " ").trim(),
      cards: [...lane.querySelectorAll(".wb-stage")].map((c) =>
        (c.innerText || "").replace(/\s+/g, " ").trim(),
      ),
    }));
    const stages = [...el.querySelectorAll(".wb-stage")].map((c) => ({
      cls: c.className,
      text: (c.innerText || "").replace(/\s+/g, " ").trim(),
    }));
    return {
      text: (el.innerText || "").replace(/\s+/g, " ").trim(),
      lanes,
      stages,
    };
  }),
);

const byStage = (stage) =>
  nodes.find((n) => n.stages.some((s) => String(s.cls).includes(`st-${stage}`))) || null;
const review = byStage("review");
const ci = byStage("ci");
const merge = byStage("merge");

const backendInCi = ci?.lanes.find((l) => l.id === "301") || null;
const frontendInCi = ci?.lanes.find((l) => l.id === "302") || null;
const backendInMerge = merge?.lanes.find((l) => l.id === "301") || null;
const frontendInMerge = merge?.lanes.find((l) => l.id === "302") || null;

const checks = {
  reviewBackendShowsMr69: !!review?.text.includes("MR !69") && !!review?.text.includes("需修改"),
  ciBackendIsEmptySpacer:
    !!backendInCi &&
    backendInCi.spacer &&
    backendInCi.text === "" &&
    backendInCi.cards.length === 0,
  ciFrontendHasCard:
    !!frontendInCi && !frontendInCi.spacer && frontendInCi.cards.length > 0,
  mergeBackendIsEmptySpacer:
    !!backendInMerge &&
    backendInMerge.spacer &&
    backendInMerge.text === "" &&
    backendInMerge.cards.length === 0,
  mergeFrontendHasCard:
    !!frontendInMerge &&
    !frontendInMerge.spacer &&
    frontendInMerge.cards.length > 0 &&
    frontendInMerge.text.includes("已合并"),
  ciColumnDoesNotShowBackendTask:
    !!ci && !ci.text.includes("TASK-3001") && !ci.text.includes("MR !69") && !ci.text.includes("CI running"),
  mergeColumnDoesNotShowBackendTask:
    !!merge && !merge.text.includes("TASK-3001") && !merge.text.includes("MR !69"),
};

await page.screenshot({ path: join(here, "req30-multi-repo.png"), fullPage: true });
const results = {
  generatedAt: new Date().toISOString(),
  base,
  errors,
  checks,
  review,
  ci,
  merge,
};
writeFileSync(join(here, "req30-results.json"), JSON.stringify(results, null, 2));
console.log(JSON.stringify({ errors, checks }, null, 2));
await browser.close();
if (errors.length || Object.values(checks).some((v) => !v)) process.exit(1);
