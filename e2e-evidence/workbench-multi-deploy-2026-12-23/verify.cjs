// 工作台多仓部署错配验证：本地真实页面（vite dev）+ 与需求 34 同构的 /api/workbench 快照。
// 场景 1：系统 63 已部署 nightly 5e290d1，系统 59 未部署；顶层 req.deploy 是系统 63 的部署。
// 场景 2：系统 59 后来也部署了，验证 MR !261 → 部署连线出现。
// 运行：E2E_BASE=http://127.0.0.1:5180 node verify.cjs
const { chromium } = require(
  process.env.PLAYWRIGHT_PATH ||
    "/home/ai/orca/workspaces/qa-manage/jellyfish/backend/runner/node_modules/playwright",
);
const fs = require("fs");
const path = require("path");

const BASE = process.env.E2E_BASE || "http://127.0.0.1:5180";
const OUT = __dirname;
const EXE = process.env.CHROME_PATH || "/home/ai/.cache/ms-playwright/chromium-1148/chrome-linux/chrome";

const FE_DEPLOY = {
  environment: "nightly",
  ref: "release/fe",
  sha: "9f8e7d60000000000000000000000000000000001",
  status: "success",
  at: "2026-12-23T18:30:00+08:00",
  mapped: true,
};

function makeReq(feDeployed) {
  const dep63 = {
    environment: "nightly",
    ref: "5e290d1",
    sha: "5e290d1" + "a".repeat(33),
    status: "success",
    at: "2026-12-23T17:15:00+08:00",
    mapped: true,
  };
  const mr = (over = {}) => ({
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
    merge_commit_sha: "a".repeat(40),
    error: null,
    created_at: "2026-12-23T06:00:00+08:00",
    updated_at: "2026-12-23T07:00:00+08:00",
    ...over,
  });
  const task = (id, systemId, systemName, mrIid, mergedAt) => ({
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
    mr: mr(),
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
  const feDep = feDeployed ? FE_DEPLOY : null;
  return {
    id: 34,
    code: "REQ-APP_CISDIGIT-2612-010",
    title: "文件中心文件元数据慢查询优化",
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
        deploy: dep63,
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
        deploy: feDep,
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
    deploy: feDep || dep63,
    test: null,
    notify: null,
    rework: null,
    parent_requirement_id: null,
    bug_round: 0,
    bug_summary: null,
    source_deploy: null,
    iteration_branches: {},
    tasks: [
      task(35, 63, "app", 103, "2026-12-23T06:37:00+08:00"),
      task(36, 59, "fe", 261, "2026-12-23T07:14:00+08:00"),
    ],
  };
}

const result = { base: BASE, startedAt: new Date().toISOString(), scenarios: {}, checks: [] };
function check(name, cond, detail) {
  result.checks.push({ name, ok: !!cond, detail });
  if (!cond) throw new Error(`check failed: ${name} ${JSON.stringify(detail)}`);
}

async function runScenario(browser, tag, req) {
  const ctx = await browser.newContext({ viewport: { width: 1640, height: 1100 }, locale: "zh-CN" });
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
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    const json = (body) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    if (p === "/api/workbench") return json({ requirements: [req] });
    if (p === "/api/status")
      return json({
        runners: { online: 1, total: 1 },
        queue: { running: 0, queued: 0 },
        am: false,
      });
    if (p === "/api/llm/options") return json([]);
    if (p === "/api/people") return json([]);
    if (p === "/api/projects") return json([]);
    if (p === "/api/groups") return json([]);
    if (p === "/api/systems") return json([]);
    if (p === "/api/am/status") return json({ enabled: false });
    if (p === "/api/integrations/ai-ball") return json({ enabled: false });
    if (p === "/api/requirement-test-summaries") return json([]);
    return json({});
  });

  await page.goto(`${BASE}/workbench`, { waitUntil: "load" });
  await page.waitForSelector(".wb-lanes", { state: "attached", timeout: 20000 });
  await page.waitForSelector(".st-deploy", { state: "attached", timeout: 20000 });
  await page.waitForTimeout(5000);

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
  const shotName = `${tag}.png`;
  await page.screenshot({ path: path.join(OUT, shotName), fullPage: true });
  await ctx.close();
  return { tag, lanes, screenshot: shotName, failed, consoleErrors };
}

(async () => {
  const browser = await chromium.launch({ executablePath: EXE, args: ["--no-sandbox"] });
  try {
    const before = await runScenario(browser, "01-fe-not-deployed", makeReq(false));
    const appLane = before.lanes.app || {};
    const feLane = before.lanes.fe || {};
    check("app 行部署卡显示后端 nightly 5e290d1", /nightly/.test(appLane.deploy) && /5e290d1/.test(appLane.deploy), appLane);
    check("fe 行部署卡显示未部署（不借用 app 部署）", /未部署/.test(feLane.deploy) && !/5e290d1/.test(feLane.deploy), feLane);
    check("MR !261 合入卡仍在 fe 行", /MR !261/.test(feLane.merge || ""), feLane);
    check("无控制台错误", before.consoleErrors.length === 0, before.consoleErrors);
    result.scenarios[before.tag] = before;

    const after = await runScenario(browser, "02-fe-deployed", makeReq(true));
    const feDeployed = after.lanes.fe || {};
    check("fe 行部署卡切到自己的部署 9f8e7d6", /nightly/.test(feDeployed.deploy) && /9f8e7d6/.test(feDeployed.deploy), feDeployed);
    check("fe 行不再显示后端 sha 5e290d1", !/5e290d1/.test(feDeployed.deploy), feDeployed);
    check("无控制台错误（已部署）", after.consoleErrors.length === 0, after.consoleErrors);
    result.scenarios[after.tag] = after;

    fs.writeFileSync(path.join(OUT, "results.json"), JSON.stringify(result, null, 2) + "\n");
    console.log(JSON.stringify(result, null, 2));
  } finally {
    await browser.close();
  }
})();
