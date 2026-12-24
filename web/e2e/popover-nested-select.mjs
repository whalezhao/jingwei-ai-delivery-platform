// 回归：hover Popover 内嵌 AmSelect（Combobox portal 到 body）时，点选/键盘选择
// 团队与专家仍生效；父 Popover 不应把嵌套下拉里的 pointerdown 当成点击外部。
//
// 运行：
//   VEGA_WEB_URL=http://127.0.0.1:5173 node web/e2e/popover-nested-select.mjs
// 可选 PLAYWRIGHT_MODULE 指向本机 Playwright；E2E_OUT 写出断言 JSON；
// VEGA_E2E_MOCK=1（或没有凭据）时走本地 mock 登录，不请求真实后端。

import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
function loadPlaywright() {
  const candidates = [
    process.env.PLAYWRIGHT_MODULE,
    "playwright",
    "@playwright/test",
    path.join(
      path.dirname(process.execPath),
      "..",
      "lib",
      "node_modules",
      "@playwright",
      "cli",
      "node_modules",
      "playwright",
    ),
  ].filter(Boolean);
  for (const candidate of candidates) {
    try {
      return require(candidate);
    } catch {
      // try next
    }
  }
  throw new Error("未找到 playwright：请安装 playwright，或用 PLAYWRIGHT_MODULE 指向其模块入口");
}

const WEB = process.env.VEGA_WEB_URL || "http://127.0.0.1:5173";
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const OUT = process.env.E2E_OUT || "";
const checks = [];
const errors = [];
function check(name, ok, detail = "") {
  checks.push({ name, ok: !!ok, detail });
  if (!ok) errors.push(`${name}${detail ? `: ${detail}` : ""}`);
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`);
}

function readDotEnv() {
  const file = path.join(ROOT, ".env");
  if (!fs.existsSync(file)) return {};
  return Object.fromEntries(
    fs
      .readFileSync(file, "utf8")
      .split(/\r?\n/)
      .map((line) => {
        const m = line.match(/^\s*([A-Za-z0-9_]+)=(.*)$/);
        return m ? [m[1], m[2].trim().replace(/^["']|["']$/g, "")] : null;
      })
      .filter(Boolean),
  );
}

const dotenv = readDotEnv();
let username = process.env.VEGA_E2E_USERNAME || dotenv.VEGA_ADMIN_USERNAME;
let password = process.env.VEGA_E2E_PASSWORD || dotenv.VEGA_ADMIN_PASSWORD;
const mockAuth = process.env.VEGA_E2E_MOCK === "1" || !username || !password;
let login;
if (mockAuth) {
  username = username || "e2e-admin";
  login = { token: "mock-token", person_id: 1, is_admin: true };
} else {
  const loginRes = await fetch(`${WEB}/api/auth/login`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  if (!loginRes.ok) throw new Error(`登录失败（HTTP ${loginRes.status}）`);
  login = await loginRes.json();
}

const TEAMS = [
  { id: "team-1", name: "团队甲", description: "甲团队说明" },
  { id: "team-2", name: "团队乙", description: "乙团队说明" },
];
const AGENTS = {
  "team-1": [
    { id: "agent-1", name: "专家甲", description: "甲专家说明" },
    { id: "agent-2", name: "专家乙", description: "乙专家说明" },
  ],
  "team-2": [{ id: "agent-3", name: "专家丙", description: "丙专家说明" }],
};
const REQ = {
  id: 38,
  code: "REQ-38",
  title: "弹层选择回归",
  description: "验证团队/专家选择",
  status: "claimed",
  req_type: "requirement",
  system_id: 100,
  system_name: "sys-A",
  group_id: 10,
  claimant_id: login.person_id,
  created_at: "2026-12-23 02:00:00",
  doc_final: false,
  plan_final: false,
  plan_egm: false,
  review_on: false,
  merge_on: false,
  deploy_on: false,
  owners: [],
  systems: [],
  tasks: [],
  test: null,
  rework: null,
  plan_reviews: [],
};
const PROJECTS = [{ id: 1, name: "演示项目", code: "P1" }];
const GROUPS = [{ id: 10, name: "研发组A", project_id: 1, am_team_id: null }];
const SYSTEMS = [
  {
    id: 100,
    group_id: 10,
    name: "sys-A",
    path: "a",
    code_prefix: "A",
    am_team_id: null,
    tech_lead_person_ids: [],
    owner_person_ids: [],
    qa_owner_person_ids: [],
    audit_prefixes: [],
  },
];
const PEOPLE = [
  {
    id: login.person_id,
    name: "管理员",
    username,
    is_admin: true,
    roles: ["admin"],
    avatar: "",
    gitlab_email: null,
    llm_base_url: null,
  },
];

const { chromium } = loadPlaywright();
let browser;
try {
  const channel = process.env.PLAYWRIGHT_CHANNEL ?? (process.env.CI ? undefined : "chrome");
  browser = await chromium.launch({ ...(channel ? { channel } : {}), headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  await context.addInitScript(
    ({ tok, me, admin }) => {
      localStorage.setItem("vega_token", tok);
      localStorage.setItem("vega_me", String(me));
      localStorage.setItem("vega_admin", admin ? "1" : "0");
    },
    { tok: login.token, me: login.person_id, admin: login.is_admin },
  );
  const page = await context.newPage();
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  const sentPayloads = [];
  const cors = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "*",
    "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
  };
  await page.route("**/api/**", async (route) => {
    const r = route.request();
    const u = new URL(r.url());
    const p = u.pathname;
    const method = r.method();
    if (method === "OPTIONS") return route.fulfill({ status: 204, headers: cors });
    const json = (v) => route.fulfill({ headers: cors, json: v });
    if (p === "/api/requirements/38" && method === "GET") return json(REQ);
    if (p === "/api/requirements/38/docs") return json([]);
    if (
      p === "/api/requirements/38/plan-versions" ||
      p === "/api/requirements/38/plan/reviews" ||
      p === "/api/requirements/38/bug-rounds" ||
      p === "/api/requirements/38/plan/messages"
    ) {
      if (method === "POST") {
        try {
          sentPayloads.push(r.postDataJSON());
        } catch {
          sentPayloads.push(null);
        }
        return json({});
      }
      return json([]);
    }
    if (p === "/api/requirements/38/plan/stream")
      return route.fulfill({
        status: 200,
        headers: { ...cors, "content-type": "text/event-stream" },
        body: 'data: {"type":"ready"}\n\n',
      });
    if (p === "/api/requirements/38/tests") return json([]);
    if (p === "/api/projects") return json(PROJECTS);
    if (p === "/api/groups") return json(GROUPS);
    if (p === "/api/systems") return json(SYSTEMS);
    if (p === "/api/people") return json(PEOPLE);
    if (p === "/api/setup") return json({});
    if (p === "/api/status")
      return json({ runners: { online: 1, total: 1 }, queue: { running: 0, queued: 0 }, am: true });
    if (p === "/api/llm/options")
      return json({
        default_model: "mock-model",
        default_context_window: 200000,
        context_windows: {},
      });
    if (p === "/api/am/status") return json({ enabled: true });
    if (p === "/api/integrations/ai-ball") return json({ enabled: false });
    if (p === "/api/am/panel-session") return json({ bound: false, instance_id: "mock" });
    if (p === "/api/am/teams") return json(TEAMS);
    if (p === "/api/am/agents") return json(AGENTS[u.searchParams.get("team_id")] || []);
    if (p === "/api/requirements" && method === "GET") return json([]);
    if (p === "/api/requests" || p === "/api/requirement-test-summaries") return json([]);
    return json({});
  });

  const openAssetsPopover = async () => {
    const btn = page.locator(".rc-composer-tools button.rc-tool-btn", { hasText: "团队" }).first();
    await btn.waitFor({ state: "visible", timeout: 15000 });
    await btn.hover();
    const panel = page.locator('[role="dialog"]', { has: page.locator(".rc-assets") }).first();
    await panel.waitFor({ state: "visible", timeout: 5000 });
    return { panel };
  };
  const openList = page.locator('[data-combobox-content][aria-hidden="false"]');
  const toolText = () => page.locator(".rc-composer-tools").innerText();
  const panelState = () =>
    page.evaluate(() => {
      const portal = Array.from(document.querySelectorAll("[data-popover-portal]")).find((p) =>
        p.querySelector(".rc-assets"),
      );
      if (!portal) return null;
      const clip = portal.querySelector('[role="dialog"]')?.parentElement;
      return {
        visible: getComputedStyle(portal).visibility === "visible",
        inert: clip?.hasAttribute("inert") ?? true,
      };
    });

  // ---------- 鼠标路径：团队 → 专家 → 发送 payload ----------
  await page.goto(`${WEB}/reqs/38`, { waitUntil: "domcontentloaded" });
  let { panel } = await openAssetsPopover();
  check("hover 打开团队/专家 Popover", await panel.isVisible());

  const inputs = panel.locator('input[role="combobox"]');
  await page.waitForTimeout(300);
  check(
    "hover 打开后团队/专家下拉保持折叠",
    (await openList.count()) === 0 &&
      (await inputs.nth(0).getAttribute("aria-expanded")) === "false" &&
      (await inputs.nth(1).getAttribute("aria-expanded")) === "false",
    JSON.stringify({
      openLists: await openList.count(),
      teamExpanded: await inputs.nth(0).getAttribute("aria-expanded"),
      agentExpanded: await inputs.nth(1).getAttribute("aria-expanded"),
    }),
  );
  check(
    "hover 打开后焦点未落入面板",
    await page.evaluate(() => !document.activeElement?.closest(".rc-assets")),
  );

  if (!(await openList.count())) await inputs.nth(0).click();
  await openList.first().waitFor({ state: "visible", timeout: 5000 });
  check(
    "点击团队下拉后展开列表",
    (await openList.count()) > 0 && (await inputs.nth(0).getAttribute("aria-expanded")) === "true",
  );
  await openList.locator('[role="option"]', { hasText: "团队甲" }).first().click();
  await page.waitForTimeout(450);
  check("鼠标选择团队后 Popover 保持打开", (await panelState())?.visible === true);
  check("鼠标选择团队值生效", (await toolText()).includes("团队甲"), await toolText());
  check("团队输入框回显团队甲", (await inputs.nth(0).inputValue()).includes("团队甲"));

  await inputs.nth(1).click();
  await openList.first().waitFor({ state: "visible", timeout: 5000 });
  await openList.locator('[role="option"]', { hasText: "专家甲" }).first().click();
  await page.waitForTimeout(450);
  check("鼠标选择专家后 Popover 保持打开", (await panelState())?.visible === true);
  check("鼠标选择专家值生效", (await toolText()).includes("专家甲"), await toolText());
  check("专家输入框回显专家甲", (await inputs.nth(1).inputValue()).includes("专家甲"));

  await page.locator(".rc-composer-input").fill("验证团队专家选择");
  await page.locator(".rc-composer-input").press("Enter");
  await page.waitForTimeout(600);
  const payload = sentPayloads[sentPayloads.length - 1];
  check(
    "发送消息携带 team_id/agent_id",
    payload?.team_id === "team-1" && payload?.agent_id === "agent-1",
    JSON.stringify({ team_id: payload?.team_id, agent_id: payload?.agent_id }),
  );

  // ---------- 键盘路径：Tab 聚焦触发按钮 → ArrowDown/Enter 选团队 → Tab 到专家 → Enter 选专家 ----------
  await page.goto(`${WEB}/reqs/38`, { waitUntil: "domcontentloaded" });
  const teamTrigger = page
    .locator(".rc-composer-tools button.rc-tool-btn", { hasText: "团队" })
    .first();
  await teamTrigger.waitFor({ state: "visible", timeout: 15000 });
  await page.waitForTimeout(400);
  await page.locator(".rc-composer-input").focus();
  let reachedTrigger = false;
  for (let i = 0; i < 12; i++) {
    await page.keyboard.press("Tab");
    reachedTrigger = await page.evaluate(() => {
      const a = document.activeElement;
      return (
        a instanceof HTMLElement && a.tagName === "BUTTON" && (a.textContent || "").includes("团队")
      );
    });
    if (reachedTrigger) break;
  }
  check("键盘 Tab 聚焦到团队/专家触发按钮", reachedTrigger);
  panel = page.locator('[role="dialog"]', { has: page.locator(".rc-assets") }).first();
  await panel.waitFor({ state: "visible", timeout: 5000 });
  await openList.first().waitFor({ state: "visible", timeout: 5000 });
  check(
    "键盘聚焦触发按钮后面板打开并聚焦首个下拉",
    await page.evaluate(() => document.activeElement?.getAttribute("role") === "combobox"),
  );
  await page.waitForTimeout(300);
  check(
    "焦点进入面板后 hover Popover 保持打开",
    (await panelState())?.visible === true &&
      (await panelState())?.inert === false &&
      (await openList.count()) > 0,
  );

  await page.keyboard.press("Escape");
  await page.waitForTimeout(350);
  check(
    "Escape 只关闭嵌套下拉，Popover 仍在",
    (await openList.count()) === 0 &&
      (await panelState())?.visible === true &&
      (await panelState())?.inert === false &&
      (await page.evaluate(() => document.activeElement?.getAttribute("role"))) === "combobox",
  );

  await page.keyboard.press("ArrowDown");
  await openList.first().waitFor({ state: "visible", timeout: 5000 });
  check("ArrowDown 重新展开团队下拉", (await openList.count()) > 0);
  await page.keyboard.press("Enter");
  await page.waitForTimeout(400);
  check("键盘 Enter 选择团队", (await toolText()).includes("团队甲"), await toolText());
  await page.keyboard.press("Tab");
  await page.waitForTimeout(500);
  check(
    "Tab 进入专家下拉并展开列表",
    (await openList.count()) > 0 &&
      (await openList.locator('[role="option"]').allInnerTexts()).some((t) => t.includes("专家甲")),
  );
  await page.keyboard.press("Enter");
  await page.waitForTimeout(400);
  check("键盘 Enter 选择专家", (await toolText()).includes("专家甲"), await toolText());

  // ---------- 简单 hover Popover 回归（思考等级） ----------
  await page.goto(`${WEB}/reqs/38`, { waitUntil: "domcontentloaded" });
  const effortBtn = page.locator('.rc-composer-tools button.rc-tool-btn[title="思考级别"]').first();
  await effortBtn.waitFor({ state: "visible", timeout: 15000 });
  await effortBtn.hover();
  const effortPanel = page
    .locator('[role="dialog"]', { hasText: "最快，适合闲聊与简单确认" })
    .first();
  await effortPanel.waitFor({ state: "visible", timeout: 5000 });
  await effortPanel.getByRole("button", { name: /^低/ }).click();
  await page.waitForTimeout(300);
  check(
    "普通 hover Popover 菜单仍可点击",
    (await effortBtn.innerText()).includes("低"),
    await effortBtn.innerText(),
  );

  check(
    "全程无 pageerror",
    errors.filter((e) => e.startsWith("pageerror:")).length === 0,
    errors.join("; "),
  );
} catch (e) {
  errors.push(`script: ${e?.stack || e}`);
  check("脚本未中断", false, String(e?.message || e));
} finally {
  await browser?.close();
}

const failed = checks.filter((c) => !c.ok).length;
console.log(`\nSUMMARY ${checks.length - failed} passed, ${failed} failed`);
if (OUT) {
  fs.mkdirSync(path.dirname(OUT), { recursive: true });
  fs.writeFileSync(
    OUT,
    JSON.stringify(
      {
        stage: "popover-nested-select regression",
        generatedAt: new Date().toISOString(),
        totals: { pass: checks.length - failed, fail: failed },
        checks,
        errors,
      },
      null,
      2,
    ),
  );
}
if (failed > 0) process.exitCode = 1;
