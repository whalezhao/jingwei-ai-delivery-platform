// 鼠标路径回归：SearchSelect / FilterSelect / AmSelect / EffortSelect /
// MultiSelect 点击选择与清除、顶栏项目/研发组联动与回退、Popover 打开聚焦
// 首个可聚焦元素与 Esc 关闭、dirty 模态点击路径。
//
// 运行：VEGA_WEB_URL=http://127.0.0.1:5173 node web/e2e/mouse-regression.mjs
// Playwright 不在 package.json 时用 PLAYWRIGHT_MODULE 指向本机安装；
// 凭据从 VEGA_E2E_USERNAME / VEGA_E2E_PASSWORD 或仓库根 .env 读取，不打印。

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
const password = process.env.VEGA_E2E_PASSWORD || dotenv.VEGA_ADMIN_PASSWORD;
// CI 无后端/凭据：显式 VEGA_E2E_MOCK=1 或未配置凭据时走本地 mock 登录态（不请求后端）。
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

const PROJECTS = [
  { id: 1, code: "PA", name: "项目甲" },
  { id: 2, code: "PB", name: "项目乙" },
];
const GROUPS = [
  { id: 10, project_id: 1, name: "研发组A" },
  { id: 11, project_id: 1, name: "研发组B" },
  { id: 20, project_id: 2, name: "研发组C" },
];
const sys = (id, group_id, name, path, code_prefix) => ({
  id,
  group_id,
  gitlab_project_id: id,
  name,
  path,
  code_prefix,
  default_branch: "master",
  dev_base_branch: null,
  mr_target_branch: "master",
  tech_lead_person_ids: [],
  owner_person_ids: [],
  qa_owner_person_ids: [],
  audit_prefixes: null,
  auto_approve_prefixes: null,
  deploy_env_map: null,
  deploy_refs: null,
  am_team_id: null,
  am_agent_id: null,
  can_edit: true,
});
const SYSTEMS = [
  sys(100, 10, "sys-A1", "a1", "A1"),
  sys(101, 11, "sys-B1", "b1", "B1"),
  sys(102, 20, "sys-C1", "c1", "C1"),
];
const PEOPLE = [
  { id: login.person_id, name: "管理员", username, is_admin: true, roles: ["admin"], avatar: "" },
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
  if (mockAuth) {
    // Mock 模式兜底：未单测 mock 的壳层接口也返回安全形状，避免无后端时 401 踢回登录页。
    await page.route(/\/api\//, (r) => {
      const pathname = new URL(r.request().url()).pathname;
      if (pathname === "/api/status")
        return r.fulfill({
          json: { runners: { online: 1, total: 1 }, queue: { running: 0, queued: 0 }, am: false },
        });
      if (pathname === "/api/llm/options")
        return r.fulfill({
          json: {
            default_model: "mock-model",
            default_context_window: 200000,
            context_windows: {},
          },
        });
      if (pathname === "/api/am/status" || pathname === "/api/integrations/ai-ball")
        return r.fulfill({ json: { enabled: false } });
      return r.fulfill({ json: {} });
    });
  }
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  await page.route(/\/api\/projects(?:\?|$)/, (r) => r.fulfill({ json: PROJECTS }));
  await page.route(/\/api\/groups(?:\?|$)/, (r) => r.fulfill({ json: GROUPS }));
  await page.route(/\/api\/systems(?:\?|$)/, (r) => r.fulfill({ json: SYSTEMS }));
  await page.route(/\/api\/people(?:\?|$)/, (r) => r.fulfill({ json: PEOPLE }));
  await page.route(/\/api\/requirements(?:\?|$)/, (r) => r.fulfill({ json: [] }));
  await page.route(/\/api\/setup(?:\?|$)/, (r) => r.fulfill({ json: {} }));
  await page.route(/\/api\/workbench(?:\?|$)/, (r) =>
    r.fulfill({ json: { groups: [], unassigned: [], tasks: [], recent: [] } }),
  );
  await page.route(/\/api\/am\/status(?:\?|$)/, (r) => r.fulfill({ json: { enabled: true } }));
  await page.route(/\/api\/am\/teams(?:\?|$)/, (r) =>
    r.fulfill({
      json: [
        { id: "team-1", name: "团队一", description: "需求分析团队" },
        { id: "team-2", name: "团队二", description: "测试团队" },
      ],
    }),
  );
  await page.route(/\/api\/am\/agents(?:\?|$)/, (r) =>
    r.fulfill({
      json: [
        { id: "agent-1", name: "专家A", description: "负责需求分析" },
        { id: "agent-2", name: "专家B", description: "负责代码评审" },
      ],
    }),
  );
  await page.route(/\/api\/llm\/options(?:\?|$)/, (r) =>
    r.fulfill({
      json: { default_model: "mock-model", default_context_window: 200000, context_windows: {} },
    }),
  );

  const visibleContent = () =>
    page.locator(
      '[data-combobox-content][aria-hidden="false"], [data-multi-select-content][aria-hidden="false"]',
    );
  const clickOption = async (text) => {
    const options = visibleContent().locator('[role="option"]');
    const target = options.filter({ hasText: text }).first();
    await target.click();
    await page.waitForTimeout(180);
  };
  const openCombo = async (locator) => {
    await locator.click();
    await page.waitForTimeout(200);
  };

  // ---------- /workbench：顶栏 FilterSelect 点击、联动、回退 ----------
  await page.goto(`${WEB}/workbench`);
  await page.waitForTimeout(1000);
  const headerCombos = page.locator('header input[role="combobox"]');
  check("顶栏两个 FilterSelect 在关闭态也可定位", (await headerCombos.count()) === 2);
  const projectInput = headerCombos.nth(0);
  const groupInput = headerCombos.nth(1);

  await openCombo(projectInput);
  check("点击顶栏项目筛选打开下拉", (await projectInput.getAttribute("aria-expanded")) === "true");
  await clickOption("项目甲（PA）");
  check(
    "点击选择项目甲",
    (await projectInput.inputValue()) === "项目甲（PA）" &&
      (await projectInput.getAttribute("aria-expanded")) === "false" &&
      (await page.evaluate(() => localStorage.getItem("vega_project"))) === "1",
  );
  await openCombo(groupInput);
  const groupOptions = await visibleContent().locator('[role="option"]').allTextContents();
  check(
    "项目筛选联动研发组选项（项目甲 → 仅 A/B）",
    groupOptions.includes("研发组A") &&
      groupOptions.includes("研发组B") &&
      !groupOptions.includes("研发组C"),
    JSON.stringify(groupOptions),
  );
  await clickOption("研发组A");
  check(
    "点击选择研发组A",
    (await groupInput.inputValue()) === "研发组A" &&
      (await page.evaluate(() => localStorage.getItem("vega_group"))) === "10",
  );

  // 切项目乙：不兼容的研发组自动回退为全部
  await openCombo(projectInput);
  await clickOption("项目乙（PB）");
  await page.waitForTimeout(250);
  check(
    "切换项目乙后项目值更新",
    (await projectInput.inputValue()) === "项目乙（PB）" &&
      (await page.evaluate(() => localStorage.getItem("vega_project"))) === "2",
  );
  check(
    "切换项目后不兼容研发组自动回退全部（vega_group 清空）",
    (await groupInput.inputValue()) === "全部研发组" &&
      (await page.evaluate(() => localStorage.getItem("vega_group"))) === null,
  );
  await openCombo(groupInput);
  const groupOptionsAfter = await visibleContent().locator('[role="option"]').allTextContents();
  check(
    "项目乙下研发组选项仅含 C",
    groupOptionsAfter.includes("研发组C") && !groupOptionsAfter.includes("研发组A"),
    JSON.stringify(groupOptionsAfter),
  );
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);

  // Workbench 页内 SearchSelect 点击选择 + 清除
  const pageSystemCombo = page.getByPlaceholder("系统", { exact: true });
  await openCombo(pageSystemCombo);
  const workbenchSystemOptions = await visibleContent()
    .locator('[role="option"]')
    .allTextContents();
  check(
    "Workbench 页面系统下拉列出壳层系统",
    workbenchSystemOptions.some((t) => t.includes("sys-C1")) &&
      workbenchSystemOptions.some((t) => t.includes("sys-A1")),
    JSON.stringify(workbenchSystemOptions),
  );
  await clickOption("sys-C1");
  check(
    "Workbench 页面 SearchSelect 点击选中（显示 c1（sys-C1））",
    (await pageSystemCombo.inputValue()) === "c1（sys-C1）",
  );
  await openCombo(pageSystemCombo);
  await clickOption("清除");
  check(
    "SearchSelect 点击清除后回到占位符",
    (await pageSystemCombo.inputValue()) === "" &&
      (await pageSystemCombo.getAttribute("placeholder")) === "系统",
  );

  // 顶栏头像 Popover：打开时聚焦面板首个可聚焦元素；Esc 关闭并归还焦点
  const avatarTrigger = page.locator('header button[aria-haspopup="dialog"]').last();
  await avatarTrigger.click();
  await page.waitForTimeout(450);
  const popoverFocus = await page.evaluate(() => {
    const portal = document.querySelector("[data-popover-portal]");
    const active = document.activeElement;
    return {
      triggerExpanded: document
        .querySelector('header button[aria-haspopup="dialog"]')
        ?.getAttribute("aria-expanded"),
      inPortal: Boolean(portal && active && portal.contains(active)),
      text: active?.textContent?.trim() ?? "",
      tag: active?.tagName,
    };
  });
  check(
    "Popover 打开后焦点进入面板首个可聚焦元素",
    popoverFocus.inPortal &&
      popoverFocus.tag === "BUTTON" &&
      popoverFocus.text.includes("个人设置"),
    JSON.stringify(popoverFocus),
  );
  await page.keyboard.press("Escape");
  await page.waitForTimeout(300);
  const popoverAfterEsc = await page.evaluate(() => ({
    expanded: document
      .querySelector('header button[aria-haspopup="dialog"]')
      ?.getAttribute("aria-expanded"),
    activeIsTrigger:
      document.activeElement === document.querySelector('header button[aria-haspopup="dialog"]'),
  }));
  check(
    "Popover Esc 只关气泡并把焦点还给触发器",
    popoverAfterEsc.expanded === "false" && popoverAfterEsc.activeIsTrigger,
    JSON.stringify(popoverAfterEsc),
  );

  // ---------- /requirements 过滤 SearchSelect 清除 ----------
  await page.evaluate(() => {
    localStorage.removeItem("vega_project");
    localStorage.removeItem("vega_group");
  });
  await page.goto(`${WEB}/reqs`);
  await page.waitForTimeout(900);
  const sysFilter = page.getByPlaceholder("按系统筛选（系统下才有需求池）");
  await openCombo(sysFilter);
  await clickOption("a1（A1）");
  check("需求页系统筛选点击选中 a1（A1）", (await sysFilter.inputValue()) === "a1（A1）");
  await openCombo(sysFilter);
  await clickOption("清除");
  check(
    "需求页 SearchSelect 清除后值为空",
    (await sysFilter.inputValue()) === "" &&
      (await sysFilter.getAttribute("aria-expanded")) === "false",
  );

  // ---------- /people：EffortSelect + MultiSelect 点击路径 ----------
  await page.goto(`${WEB}/people`);
  await page.waitForTimeout(900);
  await page.getByRole("button", { name: "新建人员" }).click();
  await page.waitForTimeout(600);
  let modal = page.locator('[role="dialog"]').filter({ hasText: "新建人员" }).last();
  check("新建人员弹窗打开（鼠标点击）", await modal.isVisible());

  const effortFor = await modal
    .locator("label")
    .filter({ hasText: /^思考等级$/ })
    .first()
    .getAttribute("for");
  const effortInput = modal.locator(`input[id="${effortFor}"]`);
  await openCombo(effortInput);
  await clickOption("高（high · claude 默认）");
  check(
    "EffortSelect 点击选择「高」",
    (await effortInput.inputValue()) === "高（high · claude 默认）",
  );
  await openCombo(effortInput);
  await clickOption("未设置（继承研发组，最终跟随模型默认）");
  check(
    "EffortSelect 点击选择「未设置」",
    (await effortInput.inputValue()) === "未设置（继承研发组，最终跟随模型默认）",
  );

  const rolesFor = await modal
    .locator("label")
    .filter({ hasText: /^角色$/ })
    .first()
    .getAttribute("for");
  const rolesInput = modal.locator(`input[id="${rolesFor}"]`);
  await openCombo(rolesInput);
  await clickOption("开发");
  check(
    "MultiSelect 点击选中「开发」出现 chip",
    (await modal.locator("[data-multi-select-remove]").count()) === 1 &&
      (await modal.locator("[data-multi-select-remove]").first().getAttribute("aria-label")) ===
        "Remove 开发",
  );
  await clickOption("测试");
  check(
    "MultiSelect 继续点击多选「测试」",
    (await modal.locator("[data-multi-select-remove]").count()) === 2,
  );
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  await modal.locator('[data-multi-select-remove][aria-label="Remove 开发"]').click();
  await page.waitForTimeout(200);
  check(
    "MultiSelect 点击 chip 移除按钮删除「开发」",
    (await modal.locator("[data-multi-select-remove]").count()) === 1 &&
      (await modal.locator("[data-multi-select-remove]").first().getAttribute("aria-label")) ===
        "Remove 测试",
  );
  check("移除后弹窗仍在且未触发 dirty 确认", await modal.isVisible());

  // ---------- /systems：AmSelect 点击选择团队与专家 ----------
  await page.goto(`${WEB}/systems`);
  await page.waitForTimeout(1000);
  await page.getByRole("button", { name: "新建系统" }).click();
  await page.waitForTimeout(650);
  modal = page.locator('[role="dialog"]').filter({ hasText: "新建系统" }).last();
  // 首焦点落在已 autoFocus 的 GitLab 项目输入框时没有展开下拉，盲按 Esc 会直接关掉模态；
  // 仅在焦点控件确实展开下拉时才 Esc 收起（专项 C 后下拉内嵌 trigger，aria-expanded 在焦点 input 上）。
  if (
    (await page.evaluate(() => document.activeElement?.getAttribute("aria-expanded"))) === "true"
  ) {
    await page.keyboard.press("Escape");
    await page.waitForTimeout(150);
  }

  const teamFor = await modal
    .locator("label")
    .filter({ hasText: /agent-memory 团队/ })
    .first()
    .getAttribute("for");
  const teamInput = modal.locator(`input[id="${teamFor}"]`);
  await openCombo(teamInput);
  await page.waitForTimeout(250);
  const teamOptions = await visibleContent().locator('[role="option"]').allTextContents();
  check(
    "AmSelect 展开拉取团队列表并展示",
    teamOptions.some((t) => t.includes("团队一")),
    JSON.stringify(teamOptions),
  );
  await clickOption("团队一");
  check("AmSelect 点击选择团队一", (await teamInput.inputValue()).includes("团队一"));

  const agentFor = await modal
    .locator("label")
    .filter({ hasText: /agent-memory 专家/ })
    .first()
    .getAttribute("for");
  const agentInput = modal.locator(`input[id="${agentFor}"]`);
  await openCombo(agentInput);
  await page.waitForTimeout(300);
  const agentOptions = await visibleContent().locator('[role="option"]').allTextContents();
  check(
    "AmSelect 专家展开按团队拉取并展示",
    agentOptions.some((t) => t.includes("专家A")),
    JSON.stringify(agentOptions),
  );
  await clickOption("专家A");
  check("AmSelect 点击选择专家A", (await agentInput.inputValue()).includes("专家A"));
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  check("Esc 关闭 AmSelect 下拉后模态仍在", await modal.isVisible());
} catch (e) {
  errors.push(`fatal: ${e?.stack || e}`);
  console.error(e);
} finally {
  if (browser) await browser.close();
}

const out = {
  script: "mouse-regression",
  ok: errors.length === 0,
  checks,
  errors,
  at: new Date().toISOString(),
};
if (process.env.E2E_OUT) fs.writeFileSync(process.env.E2E_OUT, JSON.stringify(out, null, 2));
console.log(
  `\n${out.ok ? "OK" : "FAILED"}: ${checks.filter((c) => c.ok).length}/${checks.length} checks`,
);
if (!out.ok) process.exitCode = 1;
