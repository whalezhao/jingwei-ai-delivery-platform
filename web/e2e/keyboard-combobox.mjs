// 键盘冒烟 1：纯键盘 Tab 到顶栏筛选与表单下拉，ArrowDown/Enter 打开，
// 方向键选择，Enter 选中，Esc 只关下拉。
//
// 运行：
//   VEGA_WEB_URL=http://127.0.0.1:5173 node web/e2e/keyboard-combobox.mjs
// Playwright 不在 package.json 时用 PLAYWRIGHT_MODULE 指向本机安装：
//   PLAYWRIGHT_MODULE=/path/to/playwright node web/e2e/keyboard-combobox.mjs
// 可选 E2E_OUT=/path/result.json 写出断言结果；登录凭据从环境变量
// VEGA_E2E_USERNAME / VEGA_E2E_PASSWORD 或仓库根 .env 读取，不打印。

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
const SYSTEMS = [
  { id: 100, group_id: 10, name: "sys-A1", path: "a1", code_prefix: "A1" },
  { id: 101, group_id: 11, name: "sys-B1", path: "b1", code_prefix: "B1" },
  { id: 102, group_id: 20, name: "sys-C1", path: "c1", code_prefix: "C1" },
];
const PEOPLE = [
  {
    id: login.person_id,
    name: "管理员",
    username: username,
    is_admin: true,
    roles: ["admin"],
    avatar: "",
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
  await page.route(/\/api\/requests(?:\?|$)/, (r) => r.fulfill({ json: [] }));
  await page.route(/\/api\/requirements(?:\?|$)/, (r) => r.fulfill({ json: [] }));
  await page.route(/\/api\/setup(?:\?|$)/, (r) => r.fulfill({ json: {} }));
  await page.route(/\/api\/workbench(?:\?|$)/, (r) =>
    r.fulfill({ json: { groups: [], unassigned: [], tasks: [], recent: [] } }),
  );
  await page.route(/\/api\/am\/status(?:\?|$)/, (r) => r.fulfill({ json: { enabled: false } }));

  const activeInfo = () =>
    page.evaluate(() => {
      const el = document.activeElement;
      if (!(el instanceof HTMLElement)) return null;
      return {
        tag: el.tagName,
        role: el.getAttribute("role"),
        id: el.id,
        value:
          el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement
            ? el.value
            : undefined,
        inHeader: Boolean(el.closest("header")),
        inDialog: Boolean(el.closest('[role="dialog"]')),
        placeholder: el.getAttribute("placeholder"),
        expanded: el.getAttribute("aria-expanded"),
      };
    });
  const expandedOf = (id) =>
    page.evaluate(
      (inputId) => document.getElementById(inputId)?.getAttribute("aria-expanded") ?? null,
      id,
    );
  const activeOptionText = () =>
    page.evaluate(() => {
      const el = document.querySelector(
        '[data-combobox-content][aria-hidden="false"] [role="option"][data-active="true"]',
      );
      return el?.textContent?.trim() ?? null;
    });

  await page.goto(`${WEB}/workbench`);
  await page.waitForTimeout(1200);

  // ---- 顶栏筛选：完全靠 Tab 到达 ----
  let projectId = null;
  let tabs = 0;
  for (; tabs < 90; tabs++) {
    await page.keyboard.press("Tab");
    const a = await activeInfo();
    if (a?.role === "combobox" && a.inHeader) {
      projectId = a.id;
      break;
    }
  }
  check(
    "Tab 可到达顶栏项目筛选（关闭态 input[role=combobox]）",
    Boolean(projectId),
    `tabs=${tabs + 1} id=${projectId ?? "-"}`,
  );
  if (!projectId) throw new Error("未到达顶栏项目筛选");

  // Tab 聚焦即开面板；Esc 只关下拉，焦点留在输入框
  check("顶栏筛选聚焦即展开", (await expandedOf(projectId)) === "true");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(120);
  check(
    "Esc 只关顶栏下拉且焦点保留",
    (await expandedOf(projectId)) === "false" && (await activeInfo())?.id === projectId,
  );

  // 关闭态 ArrowDown 打开，再方向键移动，Enter 选中
  await page.keyboard.press("ArrowDown");
  await page.waitForTimeout(150);
  check("关闭态 ArrowDown 打开项目下拉", (await expandedOf(projectId)) === "true");
  await page.keyboard.press("ArrowDown");
  await page.waitForTimeout(80);
  const activeProject1 = await activeOptionText();
  check(
    "方向键移动高亮到下一项",
    Boolean(activeProject1 && activeProject1.includes("项目甲")),
    String(activeProject1),
  );
  await page.keyboard.press("Enter");
  await page.waitForTimeout(200);
  const afterProject = await activeInfo();
  check(
    "Enter 选中项目并关闭下拉，输入框显示选中值",
    afterProject?.id === projectId &&
      afterProject?.value === "项目甲（PA）" &&
      (await expandedOf(projectId)) === "false" &&
      (await page.evaluate(() => localStorage.getItem("vega_project"))) === "1",
    JSON.stringify(afterProject),
  );

  // Tab 到达顶栏研发组筛选（项目筛选后选项联动为 项目甲 的组）
  let groupId = null;
  for (let i = 0; i < 10; i++) {
    await page.keyboard.press("Tab");
    const a = await activeInfo();
    if (a?.role === "combobox" && a.inHeader && a.id !== projectId) {
      groupId = a.id;
      break;
    }
  }
  check("Tab 可到达顶栏研发组筛选", Boolean(groupId), `id=${groupId ?? "-"}`);
  if (!groupId) throw new Error("未到达顶栏研发组筛选");

  await page.keyboard.press("Escape");
  await page.waitForTimeout(100);
  await page.keyboard.press("Enter"); // 关闭态 Enter 打开
  await page.waitForTimeout(150);
  check("关闭态 Enter 打开研发组下拉", (await expandedOf(groupId)) === "true");
  await page.keyboard.press("ArrowDown");
  await page.waitForTimeout(80);
  const activeGroup = await activeOptionText();
  check(
    "项目筛选后研发组选项联动且方向键高亮",
    Boolean(activeGroup && activeGroup.includes("研发组A")),
    String(activeGroup),
  );
  await page.keyboard.press("Enter");
  await page.waitForTimeout(200);
  const afterGroup = await activeInfo();
  check(
    "Enter 选中研发组并关闭下拉",
    afterGroup?.id === groupId &&
      afterGroup?.value === "研发组A" &&
      (await expandedOf(groupId)) === "false" &&
      (await page.evaluate(() => localStorage.getItem("vega_group"))) === "10",
    JSON.stringify(afterGroup),
  );
  // 再打开后 Esc 仅关下拉，选中值不变
  await page.keyboard.press("ArrowDown");
  await page.waitForTimeout(150);
  await page.keyboard.press("Escape");
  await page.waitForTimeout(150);
  check(
    "Esc 关闭研发组下拉且保留选中值与焦点",
    (await expandedOf(groupId)) === "false" && (await activeInfo())?.value === "研发组A",
  );

  // ---- 表单下拉（/reqs 新建需求弹窗）：纯键盘 Tab 到并操作 ----
  await page.goto(`${WEB}/reqs`);
  await page.waitForTimeout(900);
  let newBtnReached = false;
  for (let i = 0; i < 120; i++) {
    await page.keyboard.press("Tab");
    const a = await activeInfo();
    if (
      a?.tag === "BUTTON" &&
      a.id === "" &&
      (await page.evaluate(() => document.activeElement?.textContent?.trim() === "新建需求"))
    ) {
      newBtnReached = true;
      break;
    }
  }
  check("Tab 可到达「新建需求」按钮", newBtnReached);
  if (newBtnReached) {
    await page.keyboard.press("Enter");
    await page.waitForTimeout(700);
  }
  const modalOpen = await page.evaluate(() =>
    Array.from(document.querySelectorAll('[role="dialog"]')).some(
      (d) => !d.closest("[inert]") && d.textContent?.includes("新建需求"),
    ),
  );
  check("键盘 Enter 打开新建需求弹窗", modalOpen);
  if (!modalOpen) throw new Error("新建需求弹窗未打开");

  // 弹窗内 Tab 可达表单下拉（主系统、类型）
  const { combos, typeId } = await page.evaluate(() => {
    const dialog = Array.from(document.querySelectorAll('[role="dialog"]')).find(
      (d) => !d.closest("[inert]") && d.textContent?.includes("新建需求"),
    );
    const inputs = Array.from(dialog?.querySelectorAll('input[role="combobox"]') ?? []);
    const type = inputs.find((i) => {
      const label = document.querySelector(`label[for="${i.id}"]`);
      return label?.textContent?.includes("类型");
    });
    return { combos: inputs.map((i) => i.id), typeId: type?.id ?? null };
  });
  // 弹窗打开时焦点陷阱把焦点放到第一个可聚焦控件（主系统下拉）
  await page.waitForTimeout(200);
  const firstFocus = await activeInfo();
  check(
    "弹窗初始焦点落在主系统下拉输入框（非 inert）",
    firstFocus?.role === "combobox" && firstFocus?.inDialog,
    JSON.stringify(firstFocus),
  );
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  check(
    "弹窗内下拉 Esc 只关下拉，弹窗保留",
    (await page.evaluate(() =>
      Array.from(document.querySelectorAll('[role="dialog"]')).some(
        (d) => !d.closest("[inert]") && d.textContent?.includes("新建需求"),
      ),
    )) && (await activeInfo())?.inDialog,
  );

  // Tab 到「类型」SearchSelect
  let reachedType = false;
  for (let i = 0; i < 30; i++) {
    await page.keyboard.press("Tab");
    const a = await activeInfo();
    if (a?.role === "combobox" && a.inDialog) {
      const label = await page.evaluate((id) => {
        const l = document.querySelector(`label[for="${id}"]`);
        return l?.textContent?.trim() ?? "";
      }, a.id);
      if (label === "类型") {
        reachedType = true;
        break;
      }
    }
  }
  check("Tab 可到达表单「类型」下拉", reachedType && Boolean(typeId));
  if (reachedType) {
    const a = await activeInfo();
    const typeInputId = a.id;
    check("表单「类型」下拉由标签关联", typeInputId === typeId);
    // 聚焦即开；Esc 关闭
    await page.keyboard.press("Escape");
    await page.waitForTimeout(120);
    check("表单下拉 Esc 关闭", (await expandedOf(typeInputId)) === "false");
    await page.keyboard.press("ArrowDown");
    await page.waitForTimeout(150);
    check("表单下拉 ArrowDown 打开", (await expandedOf(typeInputId)) === "true");
    await page.keyboard.press("ArrowDown");
    await page.waitForTimeout(80);
    const activeType = await activeOptionText();
    check("表单下拉方向键高亮下一项", activeType === "Bug", String(activeType));
    await page.keyboard.press("Enter");
    await page.waitForTimeout(200);
    const afterType = await activeInfo();
    check(
      "表单下拉 Enter 选中 Bug 并关闭",
      afterType?.id === typeInputId &&
        afterType?.value === "Bug" &&
        (await expandedOf(typeInputId)) === "false",
      JSON.stringify(afterType),
    );
    await page.keyboard.press("Enter");
    await page.waitForTimeout(150);
    check("表单下拉关闭态 Enter 打开", (await expandedOf(typeInputId)) === "true");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(120);
    check(
      "表单下拉 Esc 关闭且焦点保留",
      (await expandedOf(typeInputId)) === "false" && (await activeInfo())?.id === typeInputId,
    );
  }
  void combos;
} catch (e) {
  errors.push(`fatal: ${e?.stack || e}`);
  console.error(e);
} finally {
  if (browser) await browser.close();
}

const out = {
  script: "keyboard-combobox",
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
