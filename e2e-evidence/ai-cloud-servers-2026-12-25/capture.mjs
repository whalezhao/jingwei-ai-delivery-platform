// 真实后端 + 真实构建产物截图：登录管理员 → /nodes → 中文/英文截图 + DOM 断言。
// 用法（在 web/ 下，便于解析 playwright）：node ../e2e-evidence/ai-cloud-servers-2026-12-25/capture.mjs <webBase> <apiBase> <outDir>
import { createRequire } from "node:module";
import { writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";

const require = createRequire(join(process.cwd(), "package.json"));
const { chromium } = require("playwright");

const webBase = process.argv[2] || "http://127.0.0.1:4182";
const apiBase = process.argv[3] || "http://127.0.0.1:8199";
const outDir = process.argv[4] || ".";
mkdirSync(outDir, { recursive: true });

const username = process.env.VEGA_ADMIN_USERNAME || "admin";
const password = process.env.VEGA_ADMIN_PASSWORD;
const loginRes = await fetch(`${apiBase}/api/auth/login`, {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify({ username, password }),
});
if (!loginRes.ok) throw new Error(`login failed: ${loginRes.status} ${await loginRes.text()}`);
const loginJson = await loginRes.json();

const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.PW_CHROMIUM || undefined,
});
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
await context.addInitScript(
  ({ tok, me, user }) => {
    localStorage.setItem("vega_token", tok);
    localStorage.setItem("vega_admin", "1");
    localStorage.setItem("vega_me", String(me));
    localStorage.setItem("vega_user", user);
  },
  { tok: loginJson.token, me: loginJson.person_id, user: username },
);

const page = await context.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("console", (m) => {
  if (m.type() === "error") errors.push(m.text());
});

async function collect(label) {
  return page.evaluate((label) => {
    const text = (el) => (el?.textContent || "").replace(/\s+/g, " ").trim();
    const byText = (t) => [...document.querySelectorAll("div,span,p,td,th")].find((e) => text(e) === t);
    const overviewLabels =
      label === "zh"
        ? ["在线服务器", "运行中 Claude 进程", "空闲服务器"]
        : ["Online servers", "Running Claude processes", "Idle servers"];
    const overview = overviewLabels.map((t) => {
      const el = byText(t);
      return { label: t, value: el?.nextElementSibling ? text(el.nextElementSibling) : null };
    });
    const table = document.querySelector("table");
    const headers = [...(table?.querySelectorAll("thead th") || [])].map(text);
    const rows = [...(table?.querySelectorAll("tbody tr") || [])].map((tr) =>
      [...tr.querySelectorAll("td")].map(text),
    );
    return {
      title: text(document.querySelector("h1")),
      desc: text(byText(overviewLabels[0])?.closest(".space-y-6, main")?.querySelector("h1 + *, p")),
      overview,
      headers,
      rows,
    };
  }, label);
}

await page.goto(`${webBase}/`, { waitUntil: "domcontentloaded" });
await page.evaluate(() => localStorage.setItem("vega_lang", "zh"));
await page.goto(`${webBase}/nodes`, { waitUntil: "networkidle" });
await page.waitForSelector("table tbody tr", { timeout: 30000 });
await page.waitForTimeout(800);
const zh = await collect("zh");
await page.screenshot({ path: join(outDir, "zh-nodes.png"), fullPage: true });

// 新建云服务器弹窗
await page.getByRole("button", { name: "新建云服务器" }).first().click();
await page.waitForTimeout(600);
const modalTexts = await page.evaluate(() =>
  [...document.querySelectorAll('[role="dialog"] *')]
    .map((e) => (e.textContent || "").replace(/\s+/g, " ").trim())
    .filter((t) => t && t.length < 120)
    .slice(0, 20),
);
await page.screenshot({ path: join(outDir, "zh-create-modal.png") });
await page.keyboard.press("Escape");
await page.waitForTimeout(400);

// 英文界面
await page.evaluate(() => localStorage.setItem("vega_lang", "en"));
await page.reload({ waitUntil: "networkidle" });
await page.waitForSelector("table tbody tr", { timeout: 30000 });
await page.waitForFunction(
  () => document.querySelector("thead th")?.textContent?.includes("Server"),
  null,
  { timeout: 10000 },
);
await page.waitForTimeout(800);
const en = await collect("en");
await page.screenshot({ path: join(outDir, "en-nodes.png"), fullPage: true });

writeFileSync(
  join(outDir, "stats.json"),
  JSON.stringify({ webBase, apiBase, errors, zh, modalTexts, en }, null, 2),
);
console.log(JSON.stringify({ errors, zhOverview: zh.overview, zhRows: zh.rows, enOverview: en.overview, enHeaders: en.headers }, null, 2));
await browser.close();
