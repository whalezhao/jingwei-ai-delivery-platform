// 用法：node capture.cjs（需 /tmp/vega_tok 或 VEGA_TOKEN_FILE 提供登录 token；BASE 默认 http://127.0.0.1:8180）
const fs = require("fs");
const path = require("path");
const { chromium } = require("/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright");

const EXE =
  "/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell";
const BASE = process.env.BASE || "http://127.0.0.1:8180";
const TOKEN = fs.readFileSync(process.env.VEGA_TOKEN_FILE || "/tmp/vega_tok", "utf8").trim();
const OUT = __dirname;

(async () => {
  const browser = await chromium.launch({ executablePath: EXE, args: ["--no-proxy-server"] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
  await ctx.addInitScript((t) => localStorage.setItem("vega_token", t), TOKEN);
  const page = await ctx.newPage();
  const bad = [];
  const errors = [];
  page.on("response", (r) => {
    if (r.status() >= 400) bad.push(r.status() + " " + r.url());
  });
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));

  await page.goto(BASE + "/reqs/1", { waitUntil: "networkidle" });
  await page.waitForTimeout(1200);
  const files = await page.locator(".rc-file").allTextContents();
  console.log("files:", JSON.stringify(files));

  await page.locator(".rc-file").filter({ hasText: ".docx" }).first().click();
  await page.waitForSelector(".docx-body .docx-wrapper > section.docx", { timeout: 30000 });
  await page.waitForTimeout(1200);
  const dock = await page.evaluate(() => {
    const body = document.querySelector(".rc-preview-body");
    const host = document.querySelector(".docx-body > div");
    const wrap = document.querySelector(".docx-wrapper");
    const secs = [...document.querySelectorAll(".docx-wrapper > section.docx")];
    const imgs = [...document.querySelectorAll(".docx-body img")];
    return {
      bodyW: body.clientWidth,
      bodyH: body.clientHeight,
      bodyScrollW: body.scrollWidth,
      bodyScrollH: body.scrollHeight,
      hostW: host?.clientWidth,
      zoom: wrap?.style.zoom,
      secs: secs.length,
      pageW: secs[0]?.offsetWidth,
      secW: Math.round(secs[0].getBoundingClientRect().width),
      imgs: imgs.length,
      broken: imgs.filter((i) => !i.complete || !i.naturalWidth).length,
    };
  });
  console.log("dock:", JSON.stringify(dock));
  await page.locator(".rc-preview").screenshot({ path: path.join(OUT, "01-dock-cover.png") });

  await page.evaluate(() => {
    const b = document.querySelector(".rc-preview-body");
    if (b) b.scrollTop = 1500;
  });
  await page.waitForTimeout(300);
  await page.locator(".rc-preview").screenshot({ path: path.join(OUT, "02-dock-scrolled.png") });

  await page.evaluate(() => {
    const b = document.querySelector(".rc-preview-body");
    if (b) b.scrollTop = 0;
  });
  await page.locator(".rc-preview-full").click();
  await page.waitForTimeout(600);
  const full = await page.evaluate(() => {
    const body = document.querySelector(".rc-preview-body");
    const wrap = document.querySelector(".docx-wrapper");
    const sec = document.querySelector(".docx-wrapper > section.docx");
    const top = document.elementFromPoint(700, 30);
    return {
      bodyW: body.clientWidth,
      bodyScrollW: body.scrollWidth,
      zoom: wrap?.style.zoom,
      secW: sec && Math.round(sec.getBoundingClientRect().width),
      topEl: top && top.tagName + "." + String(top.className).slice(0, 40),
    };
  });
  console.log("fullscreen:", JSON.stringify(full));
  await page.screenshot({ path: path.join(OUT, "03-fullscreen-cover.png") });

  await page.evaluate(() => {
    const b = document.querySelector(".rc-preview-body");
    if (b) b.scrollTop = 1000;
  });
  await page.waitForTimeout(300);
  await page.screenshot({ path: path.join(OUT, "04-fullscreen-tables.png") });

  await page.locator(".rc-preview-full").click();
  await page.waitForTimeout(400);
  await page.locator(".rc-file").filter({ hasText: ".md" }).first().click();
  await page.waitForSelector(".rc-preview-body .md-body", { timeout: 15000 });
  await page.waitForTimeout(400);
  const md = await page.evaluate(() => {
    const m = document.querySelector(".rc-preview-body .md-body");
    return { hasMd: !!m, h1: m?.querySelector("h1")?.textContent?.slice(0, 40), len: m?.textContent?.length };
  });
  console.log("markdown:", JSON.stringify(md));
  await page.locator(".rc-preview").screenshot({ path: path.join(OUT, "05-md-unchanged.png") });
  console.log("badResponses:", JSON.stringify(bad));
  console.log("pageErrors:", JSON.stringify(errors));
  await browser.close();
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
