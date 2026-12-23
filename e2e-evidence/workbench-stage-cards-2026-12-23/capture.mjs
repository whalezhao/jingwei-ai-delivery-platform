// 本地 vite preview + Playwright 路由拦截（响应形状与 api/vega/routers/workbench.py 输出一致）
// 运行：node e2e-evidence/workbench-stage-cards-2026-12-23/capture.mjs <baseUrl>
import { createRequire } from "node:module";
import { writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require("/Users/han/.npm/_npx/9833c18b2d85bc59/node_modules/playwright");

const here = dirname(fileURLToPath(import.meta.url));
const base = process.argv[2] || "http://127.0.0.1:5188";
const shaA = "a".repeat(40);
const shaC = "c".repeat(40);
const sys = {
  id: 101,
  name: "stage-card-web",
  path: "demo/stage-card-web",
  code_prefix: "SCW",
  group_id: 1,
  am_team_id: "team-stage-card",
};

const systemsOut = [
  {
    id: 101,
    name: "stage-card-web",
    path: "demo/stage-card-web",
    role: "primary",
    scope: "change",
    review_on: true,
    merge_on: true,
    deploy_on: true,
    owners: ["王五", "赵六"],
    deploy: {
      environment: "测试环境",
      ref: "main",
      sha: shaA,
      status: "success",
      at: "2026-12-23T08:36:00Z",
    },
  },
];

const tasks = [
  {
    id: 2611,
    code: "TASK-261-1",
    title: "代码评审结论与问题数卡片",
    status: "reviewing",
    system_id: 101,
    system_name: "stage-card-web",
    rework_round: 0,
    can_open: true,
    branch: "feat/task-261-1",
    runner_name: "runner-01",
    expert_name: "李四",
    mr_iid: 41,
    mr_url: "https://gitlab.example/demo/-/merge_requests/41",
    error: null,
    outcome: null,
    merge_blocker: "review_modify",
    agents: { sub: 1, events: 18 },
    notify: null,
    created_at: "2026-12-22T05:00:00Z",
    started_at: "2026-12-22T05:02:00Z",
    finished_at: "2026-12-22T05:25:00Z",
    updated_at: "2026-12-22T06:05:00Z",
    merged_at: null,
    mr: {
      verdict: "modify",
      gate: "",
      pipeline_url: "https://gitlab.example/demo/-/pipelines/77",
      flow_state: "",
      target_branch: "main",
      title: "阶段卡片：评审列展示 MR、结论与问题数",
      summary: "需要补充失败态样式与通知兜底的单元测试",
      issues: 4,
      blockers: 1,
      suggestions: 3,
      merge_commit_sha: null,
      error: null,
      created_at: "2026-12-22T05:30:00Z",
      updated_at: "2026-12-22T06:05:00Z",
    },
    ci: {
      status: "success",
      pipeline_id: 77,
      name: "verify",
      url: "https://gitlab.example/demo/-/pipelines/77",
      duration: 186.2,
      updated_at: "2026-12-22T05:55:00Z",
      failed_jobs: [],
    },
  },
  {
    id: 2612,
    code: "TASK-261-2",
    title: "CI 流水线状态与失败 job 卡片",
    status: "cicd",
    system_id: 101,
    system_name: "stage-card-web",
    rework_round: 0,
    can_open: true,
    branch: "feat/task-261-2",
    runner_name: "runner-02",
    expert_name: "王五",
    mr_iid: 42,
    mr_url: "https://gitlab.example/demo/-/merge_requests/42",
    error: null,
    outcome: null,
    merge_blocker: "ci:failed",
    agents: { sub: 2, events: 42 },
    notify: null,
    created_at: "2026-12-22T05:10:00Z",
    started_at: "2026-12-22T05:12:00Z",
    finished_at: "2026-12-22T05:40:00Z",
    updated_at: "2026-12-22T07:12:00Z",
    merged_at: null,
    mr: {
      verdict: "approve",
      gate: "ci:failed",
      pipeline_url: "https://gitlab.example/demo/-/pipelines/78",
      flow_state: "",
      target_branch: "main",
      title: "阶段卡片：CI 列展示失败 job 与耗时",
      summary: "评审通过，等待流水线通过",
      issues: 0,
      blockers: 0,
      suggestions: 0,
      merge_commit_sha: null,
      error: null,
      created_at: "2026-12-22T06:10:00Z",
      updated_at: "2026-12-22T07:12:00Z",
    },
    ci: {
      status: "failed",
      pipeline_id: 78,
      name: "verify",
      url: "https://gitlab.example/demo/-/pipelines/78",
      duration: 312.4,
      updated_at: "2026-12-22T07:12:00Z",
      failed_jobs: [
        { name: "unit-test", stage: "test" },
        { name: "lint", stage: "checks" },
      ],
    },
  },
  {
    id: 2613,
    code: "TASK-261-3",
    title: "自动合并卡片与 commit 信息",
    status: "done",
    system_id: 101,
    system_name: "stage-card-web",
    rework_round: 0,
    can_open: true,
    branch: "feat/task-261-3",
    runner_name: "runner-01",
    expert_name: "李四",
    mr_iid: 43,
    mr_url: "https://gitlab.example/demo/-/merge_requests/43",
    error: null,
    outcome: "merged",
    merge_blocker: null,
    agents: { sub: 0, events: 12 },
    notify: {
      at: "2026-12-23T08:35:00Z",
      ok: true,
      reason: "mr_merged",
      channel: "octo",
    },
    created_at: "2026-12-22T08:00:00Z",
    started_at: "2026-12-22T08:02:00Z",
    finished_at: "2026-12-23T08:28:00Z",
    updated_at: "2026-12-23T08:31:40Z",
    merged_at: "2026-12-23T08:31:40Z",
    mr: {
      verdict: "approve",
      gate: "",
      pipeline_url: "https://gitlab.example/demo/-/pipelines/79",
      flow_state: "merged",
      target_branch: "main",
      title: "阶段卡片：自动合并列展示目标分支与卡点",
      summary: "已自动放行合并",
      issues: 1,
      blockers: 0,
      suggestions: 1,
      merge_commit_sha: shaC,
      error: null,
      created_at: "2026-12-22T10:00:00Z",
      updated_at: "2026-12-23T08:31:40Z",
    },
    ci: {
      status: "success",
      pipeline_id: 79,
      name: "verify",
      url: "https://gitlab.example/demo/-/pipelines/79",
      duration: 154.0,
      updated_at: "2026-12-23T08:29:00Z",
      failed_jobs: [],
    },
  },
  {
    id: 2614,
    code: "TASK-261-4",
    title: "自动合并冲突等待负责人处理",
    status: "reviewing",
    system_id: 101,
    system_name: "stage-card-web",
    rework_round: 0,
    can_open: true,
    branch: "feat/task-261-4",
    runner_name: "runner-02",
    expert_name: "王五",
    mr_iid: 44,
    mr_url: "https://gitlab.example/demo/-/merge_requests/44",
    error: null,
    outcome: null,
    merge_blocker: "conflict",
    agents: { sub: 0, events: 7 },
    notify: null,
    created_at: "2026-12-22T09:00:00Z",
    started_at: "2026-12-22T09:02:00Z",
    finished_at: "2026-12-22T09:30:00Z",
    updated_at: "2026-12-22T10:10:00Z",
    merged_at: null,
    mr: {
      verdict: "approve",
      gate: "",
      pipeline_url: "https://gitlab.example/demo/-/pipelines/80",
      flow_state: "conflict_notified",
      target_branch: "main",
      title: "阶段卡片：合并冲突卡点提示",
      summary: "合并存在冲突，已通知负责人处理",
      issues: 1,
      blockers: 0,
      suggestions: 1,
      merge_commit_sha: null,
      error: null,
      created_at: "2026-12-22T09:40:00Z",
      updated_at: "2026-12-22T10:10:00Z",
    },
    ci: {
      status: "success",
      pipeline_id: 80,
      name: "verify",
      url: "https://gitlab.example/demo/-/pipelines/80",
      duration: 140.0,
      updated_at: "2026-12-22T10:00:00Z",
      failed_jobs: [],
    },
  },
];

const mainReq = {
  id: 261,
  code: "REQ-261",
  title: "工作台各阶段卡片内容展示",
  req_type: "requirement",
  status: "online",
  parent_requirement_id: null,
  bug_round: 0,
  bug_summary: null,
  iteration_branches: {},
  can_open: true,
  claimant_name: "张三",
  created_at: "2026-12-22T02:00:00Z",
  system_id: 101,
  system_name: "stage-card-web",
  systems: systemsOut,
  group_id: 1,
  doc_final: true,
  plan_final: true,
  doc: {
    version: 2,
    filename: "工作台阶段卡片方案-v2.md",
    time: "2026-12-22T03:00:00Z",
  },
  plan: { version: 3, time: "2026-12-22T04:00:00Z", chars: 1860 },
  plan_egm: false,
  plan_reviews: [
    {
      id: 1,
      plan_version_id: 1,
      version: 3,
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
  doc_agent: { id: "agent-doc", name: "文档助手" },
  plan_agent: { id: "agent-plan", name: "方案专家" },
  deploy_on: true,
  rework: null,
  deploy: {
    environment: "测试环境",
    ref: "main",
    sha: shaA,
    status: "success",
    at: "2026-12-23T08:36:00Z",
  },
  test: {
    status: "completed_with_failures",
    task_id: "qa-task-1",
    batch_id: "qa-batch-1",
    total: 12,
    passed: 11,
    failed: 1,
    not_run: 0,
    running: 0,
    pass_rate: 0.9167,
    started_at: "2026-12-23T08:37:00Z",
    ended_at: "2026-12-23T08:42:00Z",
    updated_at: "2026-12-23T08:36:00Z",
    environment: "测试环境",
  },
  notify: {
    at: "2026-12-23T08:35:00Z",
    ok: true,
    reason: "mr_merged",
    channel: "octo",
  },
  tasks,
};

const bugReq = {
  id: 262,
  code: "BUG-261-1",
  title: "阶段卡片反馈",
  req_type: "bug",
  status: "claimed",
  parent_requirement_id: 261,
  parent_code: "REQ-261",
  parent_title: "工作台各阶段卡片内容展示",
  bug_round: 1,
  bug_summary: "自动合并列未显示合并 commit 短 sha",
  source_deploy: {
    environment: "测试环境",
    ref: "main",
    sha: shaA,
    status: "success",
    at: "2026-12-23T08:36:00Z",
  },
  iteration_branches: {},
  can_open: true,
  claimant_name: "赵六",
  created_at: "2026-12-23T09:00:00Z",
  system_id: 101,
  system_name: "stage-card-web",
  systems: systemsOut,
  group_id: 1,
  doc_final: true,
  plan_final: false,
  doc: null,
  plan: { version: 1, time: null, chars: 320 },
  plan_egm: false,
  plan_reviews: [],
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
  tasks: [],
};

const payload = { requirements: [mainReq, bugReq], default_group_id: 1 };
writeFileSync(join(here, "payload.json"), JSON.stringify(payload, null, 2));

const browser = await chromium.launch({
  headless: true,
  executablePath:
    "/Users/han/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
});
const context = await browser.newContext({
  viewport: { width: 3600, height: 1500 },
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
  else if (path === "/api/systems") body = [sys];
  else if (path === "/api/projects") body = [{ id: 101, name: "stage-card-web", code: "SCW", group_id: 1 }];
  else if (path === "/api/groups") body = [{ id: 1, name: "阶段卡研发组", project_id: 101, am_team_id: "team-stage-card" }];
  else if (path === "/api/am/agents") body = [{ id: "agent-doc", name: "文档助手" }];
  else if (path === "/api/requirement-test-summaries") body = [];
  else if (path === "/api/status") body = { runners: { online: 1, total: 1 }, queue: { running: 1, queued: 0 }, am: false };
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
await page.waitForSelector(".wb-stage", { timeout: 20000 });
await page.waitForTimeout(1800);

const texts = {};
for (const name of ["review", "ci", "merge"]) {
  const card = page.locator(`.wb-stage.st-${name}:visible`).first();
  texts[name] = (await card.innerText()).replace(/\s+/g, " ").trim();
}
const mergeCards = page.locator(".wb-stage.st-merge:visible");
const mergeBlocked = mergeCards.nth(1);
texts.mergeBlocked = (await mergeBlocked.innerText()).replace(/\s+/g, " ").trim();
const notifyCard = page.locator(".wb-stage.st-notify:visible").first();
texts.notify = (await notifyCard.innerText()).replace(/\s+/g, " ").trim();
const bugCard = page.locator(".wb-stage.st-bug:visible").first();
texts.bug = (await bugCard.innerText()).replace(/\s+/g, " ").trim();

await page.screenshot({ path: join(here, "workbench-stage-cards-full.png"), fullPage: true });
for (const name of ["review", "ci", "merge"]) {
  await page.locator(`.wb-stage.st-${name}:visible`).first().screenshot({
    path: join(here, `card-${name}.png`),
  });
}
await mergeBlocked.screenshot({ path: join(here, "card-merge-blocked.png") });
await notifyCard.screenshot({ path: join(here, "card-notify.png") });
await bugCard.screenshot({ path: join(here, "card-bug.png") });

// 主需求行区域截图（取第一行所有阶段卡 + 连线）
const stageBoxes = await page.locator(".wb-stage:visible").evaluateAll((els) =>
  els.map((el) => {
    const r = el.getBoundingClientRect();
    return { x: r.x, y: r.y, w: r.width, h: r.height, stage: el.className };
  }),
);
const results = {
  generatedAt: new Date().toISOString(),
  base,
  note: "本地 vite preview + Playwright 路由拦截 /api/**，响应形状与 api/vega/routers/workbench.py 一致；后端字段由 api/tests/test_workbench.py::test_workbench_stage_card_fields 覆盖",
  errors,
  texts,
  stageBoxes,
};
writeFileSync(join(here, "results.json"), JSON.stringify(results, null, 2));
console.log(JSON.stringify({ errors, texts, boxes: stageBoxes.length }, null, 2));
await browser.close();
