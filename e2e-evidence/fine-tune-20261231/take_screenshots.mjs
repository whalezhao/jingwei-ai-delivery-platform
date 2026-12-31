// 微调页签截图（大屏 + 窄屏）：先跑 run_local_e2e.py --hold，再启动 web dev（代理到该 API）。
// 用法（在 web/ 下）：node ../e2e-evidence/fine-tune-20261231/take_screenshots.mjs
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const here = path.dirname(fileURLToPath(import.meta.url));
const webDir = path.resolve(here, "../../web");
const require = createRequire(path.join(webDir, "package.json"));
const { chromium } = require("playwright");
const runtime = JSON.parse(fs.readFileSync("/tmp/vega-ft-e2e-runtime.json", "utf8"));
const BASE = process.env.VEGA_WEB_BASE || "http://127.0.0.1:5173";
const outDir = path.join(here, "screenshots");
fs.mkdirSync(outDir, { recursive: true });

const candidates = [
  process.env.PLAYWRIGHT_CHROMIUM_PATH,
  `${process.env.HOME}/.cache/ms-playwright/chromium-1148/chrome-linux/chrome`,
].filter(Boolean);
const executablePath = candidates.find((p) => fs.existsSync(p));

const browser = await chromium.launch({
  headless: true,
  executablePath,
  args: ["--no-sandbox"],
});

const log = [];
async function shot(name, viewport) {
  const ctx = await browser.newContext({ viewport, deviceScaleFactor: 1 });
  await ctx.addInitScript(
    ({ token, personId }) => {
      localStorage.setItem("vega_token", token);
      localStorage.setItem("vega_me", String(personId));
      localStorage.setItem("vega_admin", "0");
      localStorage.setItem("vega_lang", "zh");
    },
    { token: runtime.token, personId: runtime.person_id },
  );
  const page = await ctx.newPage();
  page.on("pageerror", (e) => log.push(`[${name}] pageerror: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error") log.push(`[${name}] console.error: ${m.text()}`);
  });
  await page.goto(`${BASE}/reqs/${runtime.req_id}`, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.getByRole("tab", { name: "微调" }).waitFor({ timeout: 15000 });
  await page.getByRole("tab", { name: "微调" }).click();
  await page.locator('[data-testid="fine-tune-page"]').waitFor({ timeout: 15000 });
  await page.locator('[data-testid="fine-tune-messages"]').waitFor({ timeout: 15000 });
  await page.waitForTimeout(800);
  const openBtn = page.locator('[data-testid="open-preview"]');
  if (await openBtn.count()) {
    await openBtn.first().click();
    log.push(`[${name}] clicked open-preview`);
  }
  const iframe = page.locator('[data-testid="fine-tune-preview-iframe"]');
  try {
    await iframe.waitFor({ timeout: 15000 });
    const frame = page.frameLocator('[data-testid="fine-tune-preview-iframe"]');
    await frame.locator("body").waitFor({ timeout: 15000 });
    await page.waitForTimeout(1200);
    const bodyText = await frame.locator("body").innerText();
    log.push(`[${name}] preview body: ${bodyText.replace(/\s+/g, " ").slice(0, 120)}`);
    // 验证 annotate.js 注入（shadow DOM 内的工具栏）
    const hasToolbar = await page.evaluate(() => {
      const f = document.querySelector('[data-testid="fine-tune-preview-iframe"]');
      // 跨域无法直接读 iframe DOM；用 frameLocator 已校验页面内容
      return !!f;
    });
    log.push(`[${name}] iframe present=${hasToolbar}`);
  } catch (e) {
    log.push(`[${name}] preview iframe wait failed: ${String(e).slice(0, 200)}`);
  }
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(200);
  const file = path.join(outDir, name);
  await page.screenshot({ path: file, fullPage: true });
  log.push(`[${name}] saved ${file}`);
  // 再截一张视口图（一屏观感）
  const viewFile = path.join(outDir, name.replace(".png", "-viewport.png"));
  await page.screenshot({ path: viewFile, fullPage: false });
  log.push(`[${name}] saved ${viewFile}`);
  await ctx.close();
}

try {
  await shot("fine-tune-desktop.png", { width: 1440, height: 1000 });
  await shot("fine-tune-narrow.png", { width: 430, height: 932 });
} finally {
  await browser.close();
  fs.writeFileSync(path.join(here, "logs", "screenshots.log"), log.join("\n") + "\n", "utf8");
  console.log(log.join("\n"));
}
