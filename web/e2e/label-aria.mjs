// 键盘冒烟 3：点 label 聚焦对应控件；读屏可通过 label/aria-describedby/
// aria-invalid 读出字段名与错误。覆盖 Input、Textarea、SearchSelect、
// MultiSelect、Switch、EffortSelect。
//
// 运行：VEGA_WEB_URL=http://127.0.0.1:5173 node web/e2e/label-aria.mjs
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

const PROJECTS = [{ id: 1, code: "PA", name: "项目甲" }];
const GROUPS = [{ id: 10, project_id: 1, name: "研发组A" }];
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
  let requirementPosts = 0;
  await page.route(/\/api\/projects(?:\?|$)/, (r) => r.fulfill({ json: PROJECTS }));
  await page.route(/\/api\/groups(?:\?|$)/, (r) => r.fulfill({ json: GROUPS }));
  await page.route(/\/api\/systems(?:\?|$)/, (r) => r.fulfill({ json: [] }));
  await page.route(/\/api\/people(?:\?|$)/, (r) => {
    if (r.request().method() === "POST") return r.fulfill({ json: { id: 2 } });
    return r.fulfill({ json: PEOPLE });
  });
  await page.route(/\/api\/requirements(\?|$|\/.*)/, (r) => {
    if (r.request().method() === "POST") {
      requirementPosts += 1;
      return r.fulfill({ json: { id: 99, code: "REQ-99" } });
    }
    return r.fulfill({ json: [] });
  });
  await page.route(/\/api\/setup(?:\?|$)/, (r) => r.fulfill({ json: {} }));
  await page.route(/\/api\/am\/status(?:\?|$)/, (r) => r.fulfill({ json: { enabled: false } }));
  await page.route(/\/api\/llm\/options(?:\?|$)/, (r) =>
    r.fulfill({
      json: { default_model: "mock-model", default_context_window: 200000, context_windows: {} },
    }),
  );

  const active = () =>
    page.evaluate(() => {
      const el = document.activeElement;
      if (!(el instanceof HTMLElement)) return null;
      return {
        tag: el.tagName,
        role: el.getAttribute("role"),
        id: el.id,
        ariaLabel: el.getAttribute("aria-label"),
        describedBy: el.getAttribute("aria-describedby"),
        invalid: el.getAttribute("aria-invalid"),
        value:
          el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement
            ? el.value
            : undefined,
      };
    });
  const clickLabel = async (modal, text) => {
    const label = modal.locator("label").filter({ hasText: text }).first();
    const htmlFor = await label.getAttribute("for");
    // 弹窗内容可滚动且入场有动效：用 DOM click 触发浏览器原生 label 激活（等价于点击 label），
    // 避免 Playwright 指针点击在滚动重排瞬间落到滚动容器空白处。
    await label.evaluate((el) => el.click());
    await page.waitForTimeout(220);
    return { htmlFor, active: await active() };
  };
  const textById = (id) =>
    page.evaluate((ref) => document.getElementById(ref)?.textContent?.trim() ?? null, id);

  // ---------- /reqs：Field + SearchSelect 错误关联、Textarea、Input ----------
  await page.goto(`${WEB}/reqs`);
  await page.waitForTimeout(1000);
  await page.getByRole("button", { name: "新建需求" }).click();
  await page.waitForTimeout(650);
  let modal = page.locator('[role="dialog"]').filter({ hasText: "新建需求" }).last();
  check("新建需求弹窗打开", await modal.isVisible());
  // 初始焦点主系统下拉会自动展开；先 Esc 收起，便于验证点击 label 聚焦
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);

  // 点 label「主系统」→ SearchSelect 内部 combobox 输入框
  const mainLabel = await clickLabel(modal, /^主系统/);
  check(
    "点击 Field「主系统」label 聚焦内部 SearchSelect 输入框",
    mainLabel.active?.role === "combobox" && mainLabel.active?.id === mainLabel.htmlFor,
    JSON.stringify(mainLabel),
  );
  check(
    "点击 label 聚焦即展开下拉",
    (await page.evaluate(
      (id) => document.getElementById(id)?.getAttribute("aria-expanded"),
      mainLabel.htmlFor,
    )) === "true",
  );
  check(
    "SearchSelect 读屏名称为「主系统」（无硬编码搜索覆盖）",
    (await modal.getByRole("combobox", { name: "主系统" }).count()) === 1,
  );
  await page.keyboard.press("Escape");
  await page.waitForTimeout(120);

  // 点 label「类型」→ SearchSelect
  const typeLabel = await clickLabel(modal, /^类型$/);
  check(
    "点击 Field「类型」label 聚焦内部 SearchSelect 输入框",
    typeLabel.active?.role === "combobox" && typeLabel.active?.id === typeLabel.htmlFor,
    JSON.stringify(typeLabel),
  );
  await page.keyboard.press("Escape");
  await page.waitForTimeout(120);

  // 点 label「标题」→ Input
  const titleLabel = await clickLabel(modal, /^标题$/);
  check(
    "点击「标题」label 聚焦 Input",
    titleLabel.active?.tag === "INPUT" && titleLabel.active?.id === titleLabel.htmlFor,
    JSON.stringify(titleLabel),
  );

  // 点 label「描述」→ Textarea（htmlFor/id 关联 + 可输入）
  const descLabel = await clickLabel(modal, /^描述$/);
  check(
    "点击「描述」label 聚焦 Textarea",
    descLabel.active?.tag === "TEXTAREA" && descLabel.active?.id === descLabel.htmlFor,
    JSON.stringify(descLabel),
  );
  check(
    "Textarea 读屏名称/描述可用（getByRole textbox name=描述）",
    (await modal.getByRole("textbox", { name: "描述" }).count()) === 1,
  );
  await page.keyboard.type("键盘测试描述");
  check("Textarea 聚焦后可直接输入", (await active())?.value === "键盘测试描述");

  // 标题保持为空、主系统为空 → 保存触发两处错误
  await modal.getByRole("button", { name: "保存" }).click();
  await page.waitForTimeout(350);
  check("校验未通过时不发 POST /api/requirements", requirementPosts === 0);
  const titleInfo = await modal
    .locator('input[role="textbox"], input:not([role])')
    .evaluateAll((els) => {
      return els.map((el) => ({
        id: el.id,
        invalid: el.getAttribute("aria-invalid"),
        describedBy: el.getAttribute("aria-describedby"),
        tag: el.tagName,
      }));
    });
  // motion Input 的标题输入框：用 label for 找到
  const titleFor = await modal
    .locator("label")
    .filter({ hasText: /^标题$/ })
    .first()
    .getAttribute("for");
  const titleEl = await page.evaluate((id) => {
    const el = document.getElementById(id);
    return el
      ? {
          invalid: el.getAttribute("aria-invalid"),
          describedBy: el.getAttribute("aria-describedby"),
        }
      : null;
  }, titleFor);
  check("标题错误态 aria-invalid=true", titleEl?.invalid === "true", JSON.stringify(titleEl));
  const titleErr = titleEl?.describedBy ? await textById(titleEl.describedBy) : null;
  check("标题 aria-describedby 指向错误文案「必填」", titleErr === "必填", String(titleErr));

  const mainInput = await page.evaluate((id) => {
    const el = document.getElementById(id);
    return el
      ? {
          invalid: el.getAttribute("aria-invalid"),
          describedBy: el.getAttribute("aria-describedby"),
        }
      : null;
  }, mainLabel.htmlFor);
  check(
    "Field SearchSelect 错误态 aria-invalid=true",
    mainInput?.invalid === "true",
    JSON.stringify(mainInput),
  );
  const mainErr = mainInput?.describedBy ? await textById(mainInput.describedBy) : null;
  check(
    "Field SearchSelect aria-describedby 指向错误文案「请选择系统」",
    mainErr === "请选择系统",
    String(mainErr),
  );
  check(
    "主系统错误仍可通过角色+名称定位（label 关联未被 aria-describedby 破坏）",
    (await modal.getByRole("combobox", { name: "主系统" }).count()) === 1,
  );
  check(
    "错误文案以 role=alert 暴露",
    (await modal.locator('[role="alert"]').allTextContents()).includes("请选择系统") &&
      (await modal.locator('[role="alert"]').allTextContents()).includes("必填"),
  );
  void titleInfo;

  // ---------- /people：Field + Switch / MultiSelect / EffortSelect ----------
  await page.goto(`${WEB}/people`);
  await page.waitForTimeout(900);
  await page.getByRole("button", { name: "新建人员" }).click();
  await page.waitForTimeout(650);
  modal = page.locator('[role="dialog"]').filter({ hasText: "新建人员" }).last();
  check("新建人员弹窗打开", await modal.isVisible());

  // 点 label「管理员」→ Switch button
  const adminLabel = await clickLabel(modal, /^管理员$/);
  check(
    "点击 Field「管理员」label 聚焦内部 Switch",
    adminLabel.active?.role === "switch" && adminLabel.active?.id === adminLabel.htmlFor,
    JSON.stringify(adminLabel),
  );
  check(
    "Switch 读屏名称为「管理员」",
    (await modal.getByRole("switch", { name: "管理员" }).count()) === 1,
  );

  // 点 label「角色」→ MultiSelect 内部 combobox 输入框，并关联 hint 描述
  const rolesLabel = await clickLabel(modal, /^角色$/);
  check(
    "点击 Field「角色」label 聚焦内部 MultiSelect 输入框",
    rolesLabel.active?.role === "combobox" && rolesLabel.active?.id === rolesLabel.htmlFor,
    JSON.stringify(rolesLabel),
  );
  const rolesDesc = rolesLabel.active?.describedBy
    ? await textById(rolesLabel.active.describedBy)
    : null;
  check(
    "MultiSelect aria-describedby 指向 Field hint",
    Boolean(rolesDesc && rolesDesc.includes("可多选")),
    String(rolesDesc),
  );
  check(
    "MultiSelect 读屏名称为「角色」",
    (await modal.getByRole("combobox", { name: "角色" }).count()) === 1,
  );
  await page.keyboard.press("Escape");
  await page.waitForTimeout(100);

  // 点 label「思考等级」→ EffortSelect 内部 SearchSelect 输入框
  const effortLabel = await clickLabel(modal, /^思考等级$/);
  check(
    "点击 Field「思考等级」label 聚焦 EffortSelect 内部输入框",
    effortLabel.active?.role === "combobox" && effortLabel.active?.id === effortLabel.htmlFor,
    JSON.stringify(effortLabel),
  );
  check(
    "EffortSelect 读屏名称为「思考等级」",
    (await modal.getByRole("combobox", { name: "思考等级" }).count()) === 1,
  );
  await page.keyboard.press("Escape");
  await page.waitForTimeout(100);

  // 点 label「头像」不应产生悬空 htmlFor（AvatarPicker 不在控件白名单）
  const avatarFor = await modal
    .locator("label")
    .filter({ hasText: /^头像$/ })
    .first()
    .getAttribute("for");
  check("AvatarPicker 的 Field label 不注入悬空 htmlFor", avatarFor === null, String(avatarFor));
} catch (e) {
  errors.push(`fatal: ${e?.stack || e}`);
  console.error(e);
} finally {
  if (browser) await browser.close();
}

const out = {
  script: "label-aria",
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
