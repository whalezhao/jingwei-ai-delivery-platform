// 工作台历史失败折叠证据：本地构建 + 静态服务 + Playwright 拦截 /api/**
// 运行：node e2e-evidence/workbench-failed-history-2026-12-25/capture.mjs <baseUrl>
import { createRequire } from "node:module";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require("/Users/han/.npm/_npx/9833c18b2d85bc59/node_modules/playwright");

const here = dirname(fileURLToPath(import.meta.url));
const base = process.argv[2] || "http://127.0.0.1:4190";
const payload = JSON.parse(readFileSync(join(here, "payload.json"), "utf8"));
const snapshot = JSON.parse(
  readFileSync(join(here, "..", "workbench-lane-fix-2026-12-23", "workbench-246-snapshot.json"), "utf8"),
);

const browser = await chromium.launch({
  headless: true,
  executablePath:
    process.env.PW_CHROMIUM ||
    "/Users/han/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
});

async function openWorkbench(workbenchBody, viewportHeight) {
  const context = await browser.newContext({
    viewport: { width: 3600, height: viewportHeight },
    deviceScaleFactor: 1,
  });
  await context.addInitScript(() => {
    localStorage.setItem("vega_token", "e2e-mock-token");
    localStorage.setItem("vega_group", "1");
  });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text());
  });
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body = {};
    if (path === "/api/workbench") body = workbenchBody;
    else if (path === "/api/status")
      body = { runners: { online: 1, total: 1 }, queue: { running: 0, queued: 0 }, am: false };
    else if (path === "/api/projects") body = [{ id: 101, name: "stage-card-web", group_id: 1 }];
    else if (path === "/api/groups") body = [{ id: 1, name: "阶段卡研发组", project_id: 101 }];
    else if (path === "/api/people" || path === "/api/systems" || path === "/api/am/agents") body = [];
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  });
  await page.goto(`${base}/workbench`, { waitUntil: "networkidle" });
  await page.waitForSelector(".wb-req-card", { state: "visible", timeout: 30000 });
  await page.waitForTimeout(2000);
  return { context, page, errors };
}

const stats = () =>
  ({
    folds: [...document.querySelectorAll(".wb-fold")]
      .filter((el) => !el.closest('[aria-hidden="true"]') && el.getBoundingClientRect().width > 0)
      .map((el) => ({
        title: el.querySelector(".wb-fold-title")?.textContent?.trim(),
        sub: el.querySelector(".wb-fold-sub")?.textContent?.trim(),
        action: el.querySelector(".wb-fold-action")?.textContent?.trim(),
        expanded: el.querySelector(".wb-fold-toggle")?.getAttribute("aria-expanded"),
        visibleCards: el.querySelectorAll(".wb-card").length,
        visibleFailedCards: el.querySelectorAll(".wb-card.s-bad").length,
      })),
    cards: [...document.querySelectorAll(".wb-card")]
      .filter((el) => !el.closest('[aria-hidden="true"]') && el.getBoundingClientRect().width > 0)
      .map((el) => ({
        bad: el.classList.contains("s-bad"),
        text: (el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 110),
      })),
  });

// 1) 折叠态：需求 12 的 4 张历史失败收成一行，当前轮唯一失败（需求 30）仍可见
const folded = await openWorkbench(payload, 2200);
await folded.page.screenshot({ path: join(here, "01-folded-full.png"), fullPage: true });
const before = await folded.page.evaluate(stats);

// 展开需求 12 的历史失败汇总，保留需求 30 折叠态对照
await folded.page.locator(".wb-fold-toggle").first().click();
await folded.page.waitForTimeout(1200);
await folded.page.screenshot({ path: join(here, "02-expanded-full.png"), fullPage: true });
const after = await folded.page.evaluate(stats);
await folded.context.close();

// 2) 多仓 + 多轮返工真实快照回归：布局与连线不受折叠改动影响
const regression = await openWorkbench(snapshot, 4200);
await regression.page.screenshot({
  path: join(here, "03-multi-repo-rework-regression.png"),
  fullPage: true,
});
const regressionStats = await regression.page.evaluate(stats);
const regressionErrors = regression.errors;
await regression.context.close();
await browser.close();

const results = {
  generatedAt: new Date().toISOString(),
  base,
  foldedErrors: folded.errors,
  before,
  after,
  regression: {
    errors: regressionErrors,
    folds: regressionStats.folds,
    cardCount: regressionStats.cards.length,
    failedCardCount: regressionStats.cards.filter((c) => c.bad).length,
  },
};
writeFileSync(join(here, "results.json"), JSON.stringify(results, null, 2));
console.log(
  JSON.stringify(
    {
      foldedErrors: folded.errors,
      beforeFolds: before.folds,
      beforeCards: before.cards.length,
      afterFolds: after.folds,
      afterFailedCards: after.cards.filter((c) => c.bad).length,
      regressionErrors,
      regressionCards: regressionStats.cards.length,
      regressionFolds: regressionStats.folds.length,
    },
    null,
    2,
  ),
);
