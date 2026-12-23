import { chromium } from "playwright-core";
import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
const here = dirname(fileURLToPath(import.meta.url));

const base = process.argv[2];
const outDir = process.argv[3] || here;
const prefix = process.argv[4] || "shot";
mkdirSync(outDir, { recursive: true });
const token = existsSync("/tmp/wb_token") ? readFileSync("/tmp/wb_token", "utf8").trim() : "capture-token";

const browser = await chromium.launch({ headless: true, executablePath: process.env.PW_CHROMIUM || undefined });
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
  else if (path === "/api/status") body = { runners: { online: 1, total: 1 }, queue: { running: 0, queued: 0 }, am: false };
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
  const spacers = [...document.querySelectorAll(".wb-lane-spacer")].filter(live).length;
  const forbidden = ["未开始", "到达后自动展示", "不适用", "未启用", "未上线", "旧轮次", "见返工卡", "通知负责人"];
  const forbiddenHits = cards.filter((c) => forbidden.some((f) => c.text.includes(f))).map((c) => c.text);
  // 按最近的泳道表头 x 统计卡片分布
  const perLane = {};
  for (const h of heads) perLane[h.text] = 0;
  for (const c of cards) {
    let best = null;
    for (const h of heads) if (!best || Math.abs(c.cx - h.cx) < Math.abs(c.cx - best.cx)) best = h;
    if (best) perLane[best.text] = (perLane[best.text] || 0) + 1;
  }
  heads.sort((a, b) => a.cx - b.cx);
  return { heads, cards, placeholders, spacers, forbiddenHits, perLane, headCount: heads.length, cardCount: cards.length };
});

await page.screenshot({ path: join(outDir, `${prefix}-full.png`), fullPage: true });
const pageH = await page.evaluate(() => document.documentElement.scrollHeight);
writeFileSync(join(outDir, `${prefix}-stats.json`), JSON.stringify({ base, errors, ...stats }, null, 2));
console.log(JSON.stringify({
  base,
  errors,
  heads: stats.heads.map(h => h.text),
  cardCount: stats.cardCount,
  placeholderCount: stats.placeholders.length,
  spacerCount: stats.spacers,
  forbiddenHits: [...new Set(stats.forbiddenHits)],
  perLane: stats.perLane,
  pageH,
}, null, 2));
await browser.close();
