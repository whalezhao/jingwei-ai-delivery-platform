// 真浏览器 e2e：多元素连续批注 + 跨页面待发送持久化 + 页面切换/会话页面引用闭环。
// 用法（web/ 下，先启动 run_local_e2e.py --hold 与 web dev）：
//   VEGA_DEV_PROXY_TARGET=http://127.0.0.1:18220 pnpm dev --host 127.0.0.1 --port 5175
//   node ../e2e-evidence/fine-tune-annotation-loop-20270102/browser_check.mjs
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const here = path.dirname(fileURLToPath(import.meta.url));
const webDir = path.resolve(here, "../../web");
const require = createRequire(path.join(webDir, "package.json"));
const { chromium } = require("playwright");
const runtime = JSON.parse(fs.readFileSync("/tmp/vega-ft-annotation-runtime.json", "utf8"));
const BASE = runtime.web_base || "http://127.0.0.1:5175";
const outDir = path.join(here, "screenshots");
const logDir = path.join(here, "logs");
fs.mkdirSync(outDir, { recursive: true });
fs.mkdirSync(logDir, { recursive: true });

function findChromium() {
  const candidates = [process.env.PLAYWRIGHT_CHROMIUM_PATH];
  const cacheRoots = [
    path.join(process.env.HOME || "", "Library/Caches/ms-playwright"),
    path.join(process.env.HOME || "", ".cache/ms-playwright"),
  ];
  for (const root of cacheRoots) {
    if (!fs.existsSync(root)) continue;
    for (const name of fs.readdirSync(root).filter((x) => x.startsWith("chromium-")).sort().reverse()) {
      candidates.push(
        path.join(root, name, "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"),
        path.join(root, name, "chrome-linux/chrome"),
      );
    }
  }
  return candidates.find((p) => p && fs.existsSync(p));
}

const log = [];
function note(msg) {
  const line = `[${new Date().toISOString().slice(11, 19)}] ${msg}`;
  log.push(line);
  console.log(line);
}

async function apiGet(token, apiPath) {
  const r = await fetch(`${runtime.api_base}${apiPath}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!r.ok) throw new Error(`GET ${apiPath} -> ${r.status}`);
  return r.json();
}

async function waitFor(fn, timeoutMs, label) {
  const start = Date.now();
  let last;
  while (Date.now() - start < timeoutMs) {
    try {
      const v = await fn();
      if (v) return v;
    } catch (e) {
      last = e;
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`timeout waiting for ${label}${last ? `: ${last.message}` : ""}`);
}

const browser = await chromium.launch({
  headless: true,
  executablePath: findChromium(),
  args: ["--no-sandbox"],
});

let failed = false;
try {
  const ctx = await browser.newContext({ viewport: { width: 2560, height: 1440 }, deviceScaleFactor: 1 });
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
  page.on("pageerror", (e) => note(`pageerror: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error") note(`console.error: ${m.text()}`);
  });

  const openFineTune = async (reqId) => {
    await page.goto(`${BASE}/reqs/${reqId}`, { waitUntil: "domcontentloaded", timeout: 30000 });
    const tab = page.getByRole("tab", { name: /人工调整|微调/ });
    await tab.waitFor({ timeout: 20000 });
    await tab.click();
    await page.locator('[data-testid="fine-tune-page"]').waitFor({ timeout: 20000 });
    await page.locator('[data-testid="fine-tune-messages"]').waitFor({ timeout: 20000 });
    await page.waitForTimeout(500);
  };

  const waitRoute = async (route) =>
    waitFor(
      async () => {
        const t = await page.locator('[data-testid="current-preview-route"]').innerText();
        return t.trim() === route ? t : null;
      },
      20000,
      `preview route ${route}`,
    );

  const openPreviewIfRunning = async () => {
    const openBtn = page.locator('[data-testid="open-preview"]');
    if (await openBtn.count()) {
      await openBtn.waitFor({ timeout: 15000 });
      await openBtn.click();
    }
    const iframe = page.locator('[data-testid="fine-tune-preview-iframe"]');
    await iframe.waitFor({ state: "visible", timeout: 60000 });
    const frame = page.frameLocator('[data-testid="fine-tune-preview-iframe"]');
    await frame.locator("button[data-vega-select]").waitFor({ timeout: 30000 });
    return frame;
  };

  const frameEl = () => page.frameLocator('[data-testid="fine-tune-preview-iframe"]');
  const toolbarText = () => frameEl().locator(".vega-toolbar").innerText();
  const selectBtn = () => frameEl().locator("button[data-vega-select]");

  const pick = async (frame, index, noteText) => {
    const sel = "h1, h2, h3, button, a, th, label, .el-button";
    const infos = await frame.locator(sel).evaluateAll((els) =>
      els
        .map((el, i) => {
          if (el.getRootNode() instanceof ShadowRoot || el.closest(".vega-toolbar, .vega-panel")) return null;
          const r = el.getBoundingClientRect();
          return {
            i,
            x: r.x,
            y: r.y,
            w: r.width,
            h: r.height,
            text: (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 40),
          };
        })
        .filter(
          (o) =>
            o &&
            o.w > 5 &&
            o.h > 5 &&
            o.x >= 0 &&
            o.x + o.w <= window.innerWidth + 1 &&
            o.y >= 0 &&
            o.y < window.innerHeight * 0.42,
        )
        .sort((a, b) => a.y - b.y || a.x - b.x),
    );
    if (!infos.length) throw new Error("no visible element candidates in upper preview area");
    const chosen = infos[Math.min(index, infos.length - 1)];
    const target = frame.locator(sel).nth(chosen.i);
    const text = chosen.text;
    await target.click({ timeout: 10000 });
    const noteInput = frame.locator(".vega-panel textarea").first();
    await noteInput.waitFor({ timeout: 10000 });
    await noteInput.fill(noteText);
    const shotBox = frame.locator('.vega-panel input[type="checkbox"]').first();
    if ((await shotBox.count()) && (await shotBox.isChecked())) await shotBox.uncheck();
    await frame.locator(".vega-panel button", { hasText: "加入批注" }).click();
    await noteInput.waitFor({ state: "hidden", timeout: 5000 });
    note(`picked element idx=${chosen.i} text=${JSON.stringify(text)} note=${JSON.stringify(noteText)}`);
  };

  // ---------- 1) 打开人工调整，启动真实前端预览 ----------
  await openFineTune(runtime.req_id);
  await page.locator('[data-testid="start-preview"]').click();
  const iframeLoc = page.locator('[data-testid="fine-tune-preview-iframe"]');
  await iframeLoc.waitFor({ state: "visible", timeout: 240000 });
  const frame = frameEl();
  await frame.locator("button[data-vega-select]").waitFor({ timeout: 30000 });
  await waitRoute("#/operation-log");
  note(`preview loaded, current route=${await page.locator('[data-testid="current-preview-route"]').innerText()}`);
  await page.waitForTimeout(1200);
  await page.screenshot({ path: path.join(outDir, "01-preview-initial.png"), fullPage: true });

  // ---------- 2) 同一页面连续选 2 个元素，无需重复点选择元素 ----------
  await selectBtn().click();
  await waitFor(async () => (await selectBtn().innerText()).includes("取消选择"), 5000, "selecting mode on");
  await pick(frame, 0, "页面1批注A");
  if (!(await selectBtn().innerText()).includes("取消选择")) throw new Error("selection turned off after first annotation");
  if (!(await toolbarText()).includes("待发送 1 条")) throw new Error(`expected 待发送 1 条, got: ${await toolbarText()}`);
  await pick(frame, 1, "页面1批注B");
  if (!(await selectBtn().innerText()).includes("取消选择")) throw new Error("selection turned off after second annotation");
  const afterTwo = await toolbarText();
  if (!afterTwo.includes("待发送 2 条")) throw new Error(`expected 待发送 2 条, got: ${afterTwo}`);
  note(`same-page batch selection kept active; toolbar=${JSON.stringify(afterTwo.slice(0, 120))}`);
  await page.screenshot({ path: path.join(outDir, "02-page1-two-pending.png"), fullPage: true });

  // ---------- 3) 父页面按路径切到第二页；继续选 1 个元素 ----------
  await page.locator('[data-testid="preview-route-input"]').fill("#/report");
  await page.locator('[data-testid="preview-go"]').click();
  await waitRoute("#/report");
  await frame.locator(".e2e-report-page h1").waitFor({ timeout: 15000 });
  const page2Text = (await frame.locator(".e2e-report-page").innerText()).replace(/\s+/g, " ").slice(0, 80);
  note(`navigated to second page: ${JSON.stringify(page2Text)}`);
  if (!(await selectBtn().innerText()).includes("取消选择")) throw new Error("selection mode lost after route switch");
  await pick(frame, 0, "页面2批注C");
  const afterThree = await toolbarText();
  if (!afterThree.includes("待发送 3 条")) throw new Error(`expected 待发送 3 条 across pages, got: ${afterThree}`);
  if (!afterThree.includes("#/operation-log") || !afterThree.includes("#/report")) {
    throw new Error(`pending list missing route prefixes: ${afterThree}`);
  }
  await page.screenshot({ path: path.join(outDir, "03-page2-pending.png"), fullPage: true });

  // ---------- 4) 后退回第一页，待发送批注仍保留 ----------
  await page.locator('[data-testid="preview-back"]').click();
  await waitRoute("#/operation-log");
  if (!(await toolbarText()).includes("待发送 3 条")) throw new Error("pending lost after back navigation");
  note("back button switched preview to #/operation-log, pending still 3");
  await page.screenshot({ path: path.join(outDir, "04-back-page1.png"), fullPage: true });

  // ---------- 5) 刷新父页面后重新打开运行中的预览，iframe sessionStorage 待发送不丢 ----------
  await page.reload({ waitUntil: "domcontentloaded" });
  const tab2 = page.getByRole("tab", { name: /人工调整|微调/ });
  await tab2.waitFor({ timeout: 20000 });
  await tab2.click();
  await page.locator('[data-testid="fine-tune-page"]').waitFor({ timeout: 20000 });
  await page.locator('[data-testid="system-selector"]').waitFor({ timeout: 15000 });
  const frame2 = await openPreviewIfRunning();
  await waitRoute("#/operation-log");
  const afterReload = await toolbarText();
  if (!afterReload.includes("待发送 3 条")) throw new Error(`pending lost after reload: ${afterReload}`);
  note("pending annotations survived parent reload via iframe sessionStorage");
  await page.screenshot({ path: path.join(outDir, "05-after-reload-pending.png"), fullPage: true });

  // 顺带验证待发送列表可删除：新增一条再删掉，仍保持 3 条
  await selectBtn().click();
  await pick(frame2, 0, "临时批注");
  if (!(await toolbarText()).includes("待发送 4 条")) throw new Error("temp annotation not added");
  await frame2.locator(".vega-toolbar button", { hasText: "删除" }).last().click();
  await waitFor(async () => (await toolbarText()).includes("待发送 3 条"), 5000, "pending delete -> 3");
  note("pending list delete works (4 -> 3)");

  // ---------- 6) 引用当前页面 + 批量添加到会话 ----------
  await page.locator('[data-testid="reference-current-page"]').click();
  await waitFor(async () => (await page.locator('[data-testid="annotation-chips"]').innerText()).includes("页面 #/operation-log"), 5000, "page reference chip");
  await frame2.locator(".vega-toolbar button", { hasText: "添加到会话" }).click();
  try {
    await waitFor(async () => {
      const txt = await page.locator('[data-testid="annotation-chips"]').innerText();
      return txt.includes("页面1批注A") && txt.includes("页面1批注B") && txt.includes("页面2批注C");
    }, 15000, "batch annotations in parent draft");
  } catch (e) {
    note(`DEBUG chips=${JSON.stringify(await page.locator('[data-testid="annotation-chips"]').innerText().catch(() => "<none>"))} toolbar=${JSON.stringify(await toolbarText().catch(() => "<none>"))} toasts=${JSON.stringify(await page.locator("[data-sonner-toast]").allInnerTexts().catch(() => []))}`);
    throw e;
  }
  const chipText = await page.locator('[data-testid="annotation-chips"]').innerText();
  note(`draft chips: ${JSON.stringify(chipText)}`);
  if (!chipText.includes("#/operation-log") || !chipText.includes("#/report")) {
    throw new Error(`draft chips missing route labels: ${chipText}`);
  }
  if (!chipText.includes("页面 #/operation-log")) throw new Error(`page reference chip missing: ${chipText}`);
  await page.screenshot({ path: path.join(outDir, "06-draft-chips-routes.png"), fullPage: true });

  // ---------- 7) 刷新后待发送草稿仍在，再发送 ----------
  await page.reload({ waitUntil: "domcontentloaded" });
  const tab3 = page.getByRole("tab", { name: /人工调整|微调/ });
  await tab3.waitFor({ timeout: 20000 });
  await tab3.click();
  await page.locator('[data-testid="fine-tune-page"]').waitFor({ timeout: 20000 });
  await page.locator('[data-testid="annotation-chips"]').waitFor({ timeout: 15000 });
  const chipsAfterReload = await page.locator('[data-testid="annotation-chips"]').innerText();
  if (!chipsAfterReload.includes("页面2批注C") || !chipsAfterReload.includes("页面 #/operation-log")) {
    throw new Error(`draft annotations lost after parent reload: ${chipsAfterReload}`);
  }
  note("parent draft annotations survived reload via sessionStorage");
  const frame3 = await openPreviewIfRunning();
  await waitRoute("#/operation-log");
  const composerText = await page.locator('[data-testid="composer-current-page"]').innerText();
  note(`composer current page: ${JSON.stringify(composerText)}`);
  if (!composerText.includes("#/operation-log")) throw new Error(`composer missing current page: ${composerText}`);

  await page.locator('[data-testid="fine-tune-page"] textarea').first().fill("请按批注调整多个页面");
  await page.locator('[data-testid="fine-tune-send"]').click();
  await waitFor(async () => (await page.locator('[data-testid="turn-annotation-chip"]').count()) >= 4, 20000, "turn annotation chips");
  const turnChips = await page.locator('[data-testid="turn-annotation-chip"]').allInnerTexts();
  note(`sent turn chips: ${JSON.stringify(turnChips)}`);
  const joined = turnChips.join(" | ");
  if (!joined.includes("#/operation-log") || !joined.includes("#/report") || !joined.includes("页面 #/operation-log")) {
    throw new Error(`turn chips missing page refs: ${joined}`);
  }
  await page.screenshot({ path: path.join(outDir, "07-sent-turn-chips.png"), fullPage: true });

  // ---------- 8) 点击会话里的页面引用/批注切回对应页面 ----------
  await page.locator('[data-testid="turn-annotation-chip"]', { hasText: "#/report" }).first().click();
  await waitRoute("#/report");
  await frame3.locator(".e2e-report-page h1").waitFor({ timeout: 15000 });
  note("clicking #/report turn chip navigated preview to second page");
  await page.screenshot({ path: path.join(outDir, "08-click-ref-report.png"), fullPage: true });

  await page.locator('[data-testid="turn-annotation-chip"]', { hasText: "页面 #/operation-log" }).first().click();
  await waitRoute("#/operation-log");
  note("clicking page reference chip navigated preview back to #/operation-log");
  await page.screenshot({ path: path.join(outDir, "09-click-page-ref.png"), fullPage: true });

  // ---------- 9) API 回合记录与 AI prompt 含 route/url/页面引用 ----------
  const detail = await apiGet(
    runtime.token,
    `/api/requirements/${runtime.req_id}/fine-tune/threads/${runtime.thread_id}`,
  );
  const userTurn = (detail.turns || []).find((t) => Array.isArray(t.annotations) && t.annotations.length >= 4);
  if (!userTurn) throw new Error(`user turn with 4 annotations not found: ${JSON.stringify((detail.turns || []).map((t) => t.annotations?.length))}`);
  const anns = userTurn.annotations;
  const routes = anns.map((a) => a.route);
  note(`API turn annotations routes=${JSON.stringify(routes)} kinds=${JSON.stringify(anns.map((a) => a.kind))}`);
  if (!routes.includes("#/operation-log") || !routes.includes("#/report")) throw new Error(`turn annotations missing routes: ${JSON.stringify(routes)}`);
  if (!anns.some((a) => a.kind === "page" && a.route === "#/operation-log")) throw new Error("turn missing page reference annotation");
  if (!anns.every((a) => typeof a.url === "string" && a.url.includes("#/"))) throw new Error(`turn annotations missing url: ${JSON.stringify(anns.map((a) => a.url))}`);

  const promptPath = path.join(logDir, "fine-tune-prompt.txt");
  await waitFor(() => fs.existsSync(promptPath) && fs.statSync(promptPath).size > 100, 30000, "captured prompt file");
  const prompt = fs.readFileSync(promptPath, "utf8");
  if (!prompt.includes("#/operation-log") || !prompt.includes("#/report")) throw new Error("prompt missing route context");
  if (!prompt.includes("类型: 页面引用")) throw new Error("prompt missing page reference section");
  if (!prompt.includes("http://127.0.0.1:") || !prompt.includes("#/report")) throw new Error("prompt missing page url context");
  note(`captured prompt has routes/url/page-reference (${prompt.length} chars)`);

  note("BROWSER E2E PASSED");
} catch (e) {
  failed = true;
  note(`BROWSER E2E FAILED: ${e?.stack || e}`);
} finally {
  await browser.close();
  fs.writeFileSync(path.join(logDir, "browser.log"), log.join("\n") + "\n", "utf8");
}
process.exit(failed ? 1 : 0);
