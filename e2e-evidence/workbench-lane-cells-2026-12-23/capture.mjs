import { chromium } from "playwright";
import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
const here = dirname(fileURLToPath(import.meta.url));

const base = process.argv[2];
const outDir = process.argv[3] || here;
const prefix = process.argv[4] || "shot";
mkdirSync(outDir, { recursive: true });
const token = existsSync("/tmp/wb_token") ? readFileSync("/tmp/wb_token", "utf8").trim() : "capture-token";

const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({ viewport: { width: 3200, height: 1700 }, deviceScaleFactor: 1 });
await context.addInitScript((tok) => {
  localStorage.setItem("vega_token", tok);
  localStorage.setItem("vega_group", "1");
}, token);
const page = await context.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
const snapshot = JSON.parse(readFileSync(join(here, "workbench-246-snapshot.json"), "utf8"));
await page.route("**/api/**", async (route) => {
  const url = new URL(route.request().url());
  const path = url.pathname;
  let body = {};
  if (path === "/api/workbench") body = snapshot;
  else if (path === "/api/projects") body = [{ id: 1, name: "五矿平台项目", path: "demo/vega", group_id: 1 }];
  else if (path === "/api/groups") body = [{ id: 1, name: "研发组", project_id: 1 }];
  else if (path === "/api/systems" || path === "/api/people" || path === "/api/am/agents") body = [];
  await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
});

await page.goto(`${base}/workbench`, { waitUntil: "networkidle" });
await page.waitForSelector(".wb-req-card", { state: "visible", timeout: 30000 });
await page.waitForTimeout(3000);

const stats = await page.evaluate(() => {
  const rect = (el) => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height, cx: r.x + r.width/2, cy: r.y + r.height/2 }; };
  const live = (el) => !el.closest('[aria-hidden="true"]') && rect(el).x > -1000;
  const heads = [...document.querySelectorAll(".wb-lane-head")].filter(live).map((el) => ({ text: el.textContent?.trim(), ...rect(el) }));
  const cards = [...document.querySelectorAll(".wb-card")].filter(live).map((el) => ({
    cls: el.className,
    text: (el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 120),
    placeholder: el.classList.contains("wb-placeholder"),
    ...rect(el),
  }));
  const placeholders = [...document.querySelectorAll(".wb-placeholder")].filter(live).map((el) => (el.textContent || "").replace(/\s+/g, " ").trim());
  return { heads, cards, placeholders, headCount: heads.length, cardCount: cards.length };
});

await page.screenshot({ path: join(outDir, `${prefix}-full.png`), fullPage: true });
const host = await page.locator(".wb-zoom").first().boundingBox();
// 截取流程图容器区域（避开侧栏与顶部）
const pageH = await page.evaluate(() => document.documentElement.scrollHeight);
writeFileSync(join(outDir, `${prefix}-stats.json`), JSON.stringify({ base, errors, ...stats }, null, 2));
console.log(JSON.stringify({ base, errors, heads: stats.heads.map(h => h.text), cardCount: stats.cardCount, placeholderCount: stats.placeholders.length, samplePlaceholders: [...new Set(stats.placeholders)].slice(0, 20), pageH }, null, 2));
await browser.close();
