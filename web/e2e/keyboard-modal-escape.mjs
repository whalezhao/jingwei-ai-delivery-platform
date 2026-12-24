// 键盘冒烟 2：模态内打开下拉按 Esc，只关下拉——模态仍在、已填内容保留；
// 下拉关闭后再按 Esc，仍走专项 B 的 dirty 守卫（弹出放弃修改确认）。
//
// 运行：VEGA_WEB_URL=http://127.0.0.1:5173 node web/e2e/keyboard-modal-escape.mjs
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
  await page.route(/\/api\/projects(?:\?|$)/, (r) => r.fulfill({ json: PROJECTS }));
  await page.route(/\/api\/groups(?:\?|$)/, (r) => r.fulfill({ json: GROUPS }));
  await page.route(/\/api\/systems(?:\?|$)/, (r) => r.fulfill({ json: [] }));
  await page.route(/\/api\/people(?:\?|$)/, (r) => r.fulfill({ json: PEOPLE }));
  await page.route(/\/api\/am\/status(?:\?|$)/, (r) => r.fulfill({ json: { enabled: false } }));
  await page.route(/\/api\/llm\/options(?:\?|$)/, (r) =>
    r.fulfill({
      json: { default_model: "mock-model", default_context_window: 200000, context_windows: {} },
    }),
  );

  await page.goto(`${WEB}/systems`);
  await page.waitForTimeout(1000);
  const newBtn = page.getByRole("button", { name: "新建系统" }).first();
  await newBtn.focus();
  await page.keyboard.press("Enter");
  await page.waitForTimeout(700);

  const modal = page.locator('[role="dialog"]').filter({ hasText: "新建系统" }).last();
  check("模态已打开", await modal.isVisible());

  // 在模态里填入内容（触发 dirty）
  const nameInput = modal.getByLabel("系统名");
  await nameInput.fill("键盘冒烟系统");
  await page.waitForTimeout(150);
  check("已填入系统名", (await nameInput.inputValue()) === "键盘冒烟系统");

  // 打开模态内的 SearchSelect 下拉
  const groupCombo = modal.locator('input[role="combobox"]').first();
  const groupId = await groupCombo.getAttribute("id");
  await groupCombo.click();
  await page.waitForTimeout(250);
  check("模态内下拉打开", (await groupCombo.getAttribute("aria-expanded")) === "true");
  const openList = page.locator('[data-combobox-content][aria-hidden="false"]');
  check("下拉面板可见且有选项", (await openList.locator('[role="option"]').count()) >= 1);

  // Esc：只关下拉
  await page.keyboard.press("Escape");
  await page.waitForTimeout(250);
  check(
    "Esc 关闭下拉（aria-expanded=false）",
    (await groupCombo.getAttribute("aria-expanded")) === "false",
  );
  check(
    "Esc 后模态仍在且可见",
    (await modal.isVisible()) &&
      (await modal.evaluate(
        (el) => Boolean(el.closest('[role="dialog"]')) && !el.closest("[inert]"),
      )),
  );
  check("Esc 后已填系统名保留", (await nameInput.inputValue()) === "键盘冒烟系统");
  check(
    "Esc 后焦点留在下拉输入框",
    (await page.evaluate(() => document.activeElement?.getAttribute("role"))) === "combobox" &&
      (await page.evaluate(() => document.activeElement?.id)) === groupId,
  );
  check(
    "Esc 关下拉未触发放弃修改确认",
    (await page.locator('[role="dialog"]').filter({ hasText: "放弃未保存的修改？" }).count()) === 0,
  );

  // 下拉关闭后再次 Esc：应进入 dirty 守卫（专项 B 行为保持）
  await page.keyboard.press("Escape");
  await page.waitForTimeout(450);
  const discardDialog = page
    .locator('[role="dialog"]')
    .filter({ hasText: "放弃未保存的修改？" })
    .last();
  check("下拉关闭后再按 Esc 触发 dirty 放弃确认", await discardDialog.isVisible());
  check("确认弹出时原模态仍在且内容保留", (await nameInput.inputValue()) === "键盘冒烟系统");
  if (await discardDialog.isVisible()) {
    await discardDialog.getByRole("button", { name: "取消" }).click();
    await page.waitForTimeout(350);
    check(
      "取消放弃后仍停留在原模态且内容保留",
      (await modal.isVisible()) && (await nameInput.inputValue()) === "键盘冒烟系统",
    );
  }
} catch (e) {
  errors.push(`fatal: ${e?.stack || e}`);
  console.error(e);
} finally {
  if (browser) await browser.close();
}

const out = {
  script: "keyboard-modal-escape",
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
