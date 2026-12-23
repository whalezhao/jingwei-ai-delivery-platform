// 系统「是否支持自动部署」开关 → MR 合并后工作台出现虚拟部署卡（item 316）。
// 本地真实前端（vite dev）+ 与 api/vega/routers/{systems,workbench}.py 输出同构的快照；
// 保存弹窗会校验真实 PUT /api/systems/:id 请求体携带 auto_deploy:false。
// 运行：E2E_BASE=http://127.0.0.1:5180 node verify.cjs
const { chromium } = require(
  process.env.PLAYWRIGHT_PATH ||
    "/Users/han/.npm/_npx/9833c18b2d85bc59/node_modules/playwright",
);
const fs = require("fs");
const path = require("path");

const BASE = process.env.E2E_BASE || "http://127.0.0.1:5180";
const OUT = __dirname;
const EXE =
  process.env.CHROME_PATH ||
  "/Users/han/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing";

const nowIso = "2026-12-23T18:10:00+08:00";
const shaFe = "e".repeat(40);
const shaApp = "a".repeat(40);

const appSystem = {
  id: 63,
  group_id: 1,
  gitlab_project_id: 101,
  path: "team/app",
  name: "app",
  code_prefix: "APP",
  default_branch: "master",
  dev_base_branch: null,
  mr_target_branch: "nightly",
  tech_lead_person_ids: [],
  owner_person_ids: [],
  qa_owner_person_ids: [],
  audit_prefixes: [],
  auto_approve_prefixes: [],
  deploy_env_map: [{ gitlab: "nightly", qa: "测试环境" }],
  deploy_refs: ["nightly"],
  auto_deploy: true,
  am_team_id: null,
  am_agent_id: null,
  can_edit: true,
};

const feSystem = {
  ...appSystem,
  id: 59,
  gitlab_project_id: 102,
  path: "team/fe",
  name: "fe",
  code_prefix: "FE",
  deploy_env_map: null,
  deploy_refs: null,
  auto_deploy: false,
};

const mr = (iid, sha) => ({
  verdict: "approve",
  gate: "",
  pipeline_url: "https://gitlab.example/pipelines/1",
  flow_state: "merged",
  target_branch: "main",
  title: "MR",
  summary: null,
  issues: 0,
  blockers: 0,
  suggestions: 0,
  merge_commit_sha: sha,
  error: null,
  created_at: "2026-12-23T06:00:00+08:00",
  updated_at: "2026-12-23T07:00:00+08:00",
  iid,
});

const task = (id, systemId, systemName, mrIid, sha, mergedAt) => ({
  id,
  code: `TASK-${id}`,
  title: `任务 ${id}`,
  status: "done",
  system_id: systemId,
  system_name: systemName,
  rework_round: 0,
  can_open: true,
  branch: null,
  runner_name: "runner-1",
  expert_name: null,
  mr_iid: mrIid,
  mr_url: `https://gitlab.example/mr/${mrIid}`,
  error: null,
  outcome: "merged",
  merge_blocker: null,
  agents: null,
  notify: null,
  created_at: "2026-12-23T05:00:00+08:00",
  started_at: "2026-12-23T05:05:00+08:00",
  finished_at: mergedAt,
  updated_at: mergedAt,
  merged_at: mergedAt,
  mr: mr(mrIid, sha),
  ci: {
    status: "success",
    pipeline_id: 1,
    name: "verify",
    url: "https://gitlab.example/pipelines/1",
    duration: 120,
    updated_at: mergedAt,
    failed_jobs: [],
  },
});

const appDeploy = {
  environment: "nightly",
  ref: "nightly",
  sha: shaApp,
  status: "success",
  at: "2026-12-23T17:30:00+08:00",
  mapped: true,
  virtual: false,
};
const feDeploy = {
  environment: "virtual",
  ref: "nightly",
  sha: shaFe,
  status: "success",
  at: "2026-12-23T17:45:00+08:00",
  mapped: true,
  virtual: true,
};

const req = {
  id: 35,
  code: "REQ-APP-2612-020",
  title: "网关路由灰度发布",
  req_type: "requirement",
  status: "confirmed",
  can_open: true,
  claimant_name: "张三",
  created_at: "2026-12-23T04:00:00+08:00",
  system_id: 63,
  system_name: "app",
  systems: [
    {
      id: 63,
      name: "app",
      path: "team/app",
      role: "primary",
      scope: "change",
      review_on: true,
      merge_on: true,
      deploy_on: true,
      owners: ["张三"],
      deploy: appDeploy,
    },
    {
      id: 59,
      name: "fe",
      path: "team/fe",
      role: "related",
      scope: "change",
      review_on: true,
      merge_on: true,
      deploy_on: true,
      owners: ["张三"],
      deploy: feDeploy,
    },
  ],
  group_id: 1,
  doc_final: true,
  plan_final: true,
  doc: { version: 1, filename: "需求.md", time: "2026-12-23T04:10:00+08:00" },
  plan: { version: 1, time: "2026-12-23T04:30:00+08:00", chars: 1200 },
  plan_egm: false,
  plan_reviews: [],
  review_on: true,
  merge_on: true,
  owners: ["张三"],
  doc_agent: null,
  plan_agent: null,
  deploy_on: true,
  deploy: feDeploy,
  test: null,
  notify: null,
  rework: null,
  parent_requirement_id: null,
  bug_round: 0,
  bug_summary: null,
  source_deploy: null,
  iteration_branches: {},
  tasks: [
    task(41, 63, "app", 103, shaApp, "2026-12-23T07:00:00+08:00"),
    task(42, 59, "fe", 261, shaFe, "2026-12-23T17:45:00+08:00"),
  ],
};

const result = {
  base: BASE,
  startedAt: new Date().toISOString(),
  scenarios: {},
  checks: [],
};
function check(name, cond, detail) {
  result.checks.push({ name, ok: !!cond, detail });
  if (!cond) throw new Error(`check failed: ${name} ${JSON.stringify(detail)}`);
}

async function newPage(browser) {
  const ctx = await browser.newContext({
    viewport: { width: 1640, height: 1100 },
    locale: "zh-CN",
  });
  const page = await ctx.newPage();
  const consoleErrors = [];
  const failed = [];
  page.on("console", (m) => {
    if (m.type() === "error") consoleErrors.push(m.text().slice(0, 200));
  });
  page.on("pageerror", (e) => consoleErrors.push("PAGEERR " + String(e).slice(0, 200)));
  page.on("response", (r) => {
    if (r.status() >= 400) failed.push(r.status() + " " + r.url().replace(BASE, ""));
  });
  await page.addInitScript(() => {
    localStorage.setItem("vega_token", "e2e-token");
    localStorage.setItem("vega_me", "1");
    localStorage.setItem("vega_admin", "1");
    localStorage.setItem("vega_user", "admin");
  });
  return { ctx, page, consoleErrors, failed };
}

async function runSystems(browser) {
  const { ctx, page, consoleErrors, failed } = await newPage(browser);
  let savedBody = null;
  const systems = [{ ...appSystem }, { ...feSystem, auto_deploy: true }];
  await page.route("**/api/**", async (route) => {
    const reqUrl = new URL(route.request().url());
    const p = reqUrl.pathname;
    const method = route.request().method();
    const json = (body, status = 200) =>
      route.fulfill({
        status,
        contentType: "application/json",
        body: JSON.stringify(body),
      });
    if (p === "/api/systems" && method === "GET") return json(systems);
    if (p === "/api/systems/59" && method === "PUT") {
      savedBody = route.request().postDataJSON();
      Object.assign(systems[1], savedBody);
      return json(systems[1]);
    }
    if (p === "/api/groups") return json([{ id: 1, name: "网关组", project_id: 1 }]);
    if (p === "/api/projects") return json([{ id: 1, name: "默认项目" }]);
    if (p === "/api/people") return json([{ id: 1, name: "张三" }]);
    if (p === "/api/systems/gitlab-refs")
      return json({ branches: ["master", "nightly"], tags: [], error: null });
    if (p === "/api/systems/59/gitlab-environments") return json(["nightly"]);
    if (p === "/api/systems/59/environments") return json([{ name: "测试环境" }]);
    if (p === "/api/systems/feature-case-counts") return json({});
    if (p === "/api/status")
      return json({
        runners: { online: 1, total: 1 },
        queue: { running: 0, queued: 0 },
        am: false,
      });
    return json({});
  });

  await page.goto(`${BASE}/systems`, { waitUntil: "load" });
  try {
    await page.waitForSelector("tr:has-text('team/fe')", { timeout: 15000 });
  } catch (e) {
    console.error("DEBUG url", page.url());
    console.error("DEBUG body", (await page.locator("body").innerText()).slice(0, 800));
    console.error("DEBUG console", consoleErrors);
    throw e;
  }
  const row = page.locator("tr", { hasText: "team/fe" }).first();
  await row.getByRole("button", { name: "编辑" }).click();
  await page.waitForSelector("text=是否支持自动部署", { timeout: 10000 });
  await page.waitForTimeout(600);

  const box = page
    .locator("label", { hasText: "支持自动部署" })
    .locator('[role="checkbox"]')
    .first();
  const checkedDefault = await box.getAttribute("aria-checked");
  check("编辑弹窗默认勾选支持自动部署", checkedDefault === "true", checkedDefault);
  await page.screenshot({ path: path.join(OUT, "01-system-auto-deploy-modal.png"), fullPage: true });

  await box.click();
  check(
    "取消勾选后 checkbox unchecked",
    (await box.getAttribute("aria-checked")) === "false",
    await box.getAttribute("aria-checked"),
  );
  await page.screenshot({
    path: path.join(OUT, "01b-system-auto-deploy-unchecked.png"),
    fullPage: true,
  });
  await page.getByRole("button", { name: "保存" }).click();
  await page.waitForTimeout(1200);
  check(
    "PUT /api/systems/59 请求体携带 auto_deploy:false",
    savedBody && savedBody.auto_deploy === false,
    savedBody,
  );
  check("无控制台错误（系统配置）", consoleErrors.length === 0, consoleErrors);
  check("无失败请求（系统配置）", failed.length === 0, failed);
  await ctx.close();
  return { checkedDefault, savedAutoDeploy: savedBody && savedBody.auto_deploy, consoleErrors, failed };
}

async function runWorkbench(browser) {
  const { ctx, page, consoleErrors, failed } = await newPage(browser);
  await page.route("**/api/**", async (route) => {
    const p = new URL(route.request().url()).pathname;
    const json = (body) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    if (p === "/api/workbench") return json({ requirements: [req] });
    if (p === "/api/status")
      return json({
        runners: { online: 1, total: 1 },
        queue: { running: 0, queued: 0 },
        am: false,
      });
    if (p === "/api/people") return json([]);
    if (p === "/api/projects") return json([]);
    if (p === "/api/groups") return json([]);
    if (p === "/api/systems") return json([appSystem, feSystem]);
    if (p === "/api/llm/options") return json([]);
    if (p === "/api/am/status") return json({ enabled: false });
    if (p === "/api/integrations/ai-ball") return json({ enabled: false });
    if (p === "/api/requirement-test-summaries") return json([]);
    return json({});
  });

  await page.goto(`${BASE}/workbench`, { waitUntil: "load" });
  await page.waitForSelector(".wb-lanes", { state: "attached", timeout: 20000 });
  await page.waitForSelector(".st-deploy", { state: "attached", timeout: 20000 });
  await page.waitForTimeout(4000);

  const lanes = await page.evaluate(() => {
    const out = {};
    document.querySelectorAll(".wb-lanes .wb-lane").forEach((laneEl) => {
      const repo = laneEl.querySelector(".wb-repo-head")?.textContent?.trim() || "";
      const cards = out[repo] || (out[repo] = {});
      laneEl.querySelectorAll(".wb-card").forEach((card) => {
        if (card.classList.contains("st-deploy")) {
          cards.deploy = card.textContent.replace(/\s+/g, " ").trim();
        }
        if (card.classList.contains("st-merge")) {
          cards.merge = card.textContent.replace(/\s+/g, " ").trim();
        }
      });
    });
    return out;
  });
  await page.screenshot({
    path: path.join(OUT, "02-workbench-virtual-deploy.png"),
    fullPage: true,
  });
  const appLane = lanes.app || {};
  const feLane = lanes.fe || {};
  check(
    "app 行显示真实部署 nightly",
    /nightly/.test(appLane.deploy || "") && /已部署/.test(appLane.deploy || ""),
    appLane,
  );
  check(
    "fe 行 MR 合并后显示虚拟部署卡",
    /虚拟部署/.test(feLane.deploy || "") &&
      /无需部署（虚拟部署）/.test(feLane.deploy || "") &&
      !/未部署|环境未映射/.test(feLane.deploy || ""),
    feLane,
  );
  check("MR !261 合入卡仍在 fe 行", /MR !261/.test(feLane.merge || ""), feLane);
  check("无控制台错误（工作台）", consoleErrors.length === 0, consoleErrors);
  check("无失败请求（工作台）", failed.length === 0, failed);
  await ctx.close();
  return { lanes, consoleErrors, failed };
}

(async () => {
  const browser = await chromium.launch({ executablePath: EXE, headless: true });
  try {
    result.scenarios.systems = await runSystems(browser);
    result.scenarios.workbench = await runWorkbench(browser);
    fs.writeFileSync(path.join(OUT, "results.json"), JSON.stringify(result, null, 2) + "\n");
    console.log(JSON.stringify(result, null, 2));
  } finally {
    await browser.close();
  }
})();
