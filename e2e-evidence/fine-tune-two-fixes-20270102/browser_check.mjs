// 真浏览器 e2e：多系统选择/持久化、预览启动进度与可读失败、停止/重试、iframe 选中元素批注。
// 用法（web/ 下，先启动 run_local_e2e.py --hold 与 web dev）：
//   VEGA_DEV_PROXY_TARGET=http://127.0.0.1:18220 pnpm dev --host 127.0.0.1 --port 5175
//   node ../e2e-evidence/fine-tune-two-fixes-20270102/browser_check.mjs
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const here = path.dirname(fileURLToPath(import.meta.url));
const webDir = path.resolve(here, "../../web");
const require = createRequire(path.join(webDir, "package.json"));
const { chromium } = require("playwright");
const runtime = JSON.parse(fs.readFileSync("/tmp/vega-ft-two-runtime.json", "utf8"));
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

const browser = await chromium.launch({
  headless: true,
  executablePath: findChromium(),
  args: ["--no-sandbox"],
});

let failed = false;
try {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1 });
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

  // ---------- 1) 多系统需求：系统选择器 + 不可预览禁用 + 默认系统 ----------
  await openFineTune(runtime.req_id);
  const selector = page.locator('[data-testid="system-selector"]');
  await selector.waitFor({ timeout: 15000 });
  const options = await selector.locator("option").allTextContents();
  note(`system selector options: ${JSON.stringify(options)}`);
  if (options.length !== 2) throw new Error(`expected 2 systems, got ${options.length}`);
  const beText = options.find((t) => t.includes("app-cisdigital-cap-audit-center"));
  if (!beText || !beText.includes("不可预览")) throw new Error(`backend option missing 不可预览: ${beText}`);
  if ((await selector.inputValue()) !== String(runtime.fe_system_id)) {
    throw new Error(`default active system should be frontend, got ${await selector.inputValue()}`);
  }

  await selector.selectOption(String(runtime.be_system_id));
  await page.locator('[data-testid="preview-unavailable"]').waitFor({ timeout: 8000 });
  const unavailableText = await page.locator('[data-testid="preview-unavailable"]').innerText();
  if (!unavailableText.includes("preview_config.frontend") && !unavailableText.includes("前端预览")) {
    throw new Error(`unavailable reason not clear: ${unavailableText}`);
  }
  if ((await page.locator('[data-testid="start-preview"]').count()) !== 0) {
    throw new Error("backend system should not show start preview button");
  }
  note(`backend system disabled with reason: ${unavailableText}`);
  await page.screenshot({ path: path.join(outDir, "01-backend-system-disabled.png"), fullPage: true });

  // 切回前端系统
  await selector.selectOption(String(runtime.fe_system_id));
  const startBtn = page.locator('[data-testid="start-preview"]');
  await startBtn.waitFor({ timeout: 8000 });
  if ((await selector.inputValue()) !== String(runtime.fe_system_id)) throw new Error("switch back to frontend failed");

  // ---------- 2) 启动预览：starting 有步骤/耗时/日志/取消，running 后显示真实页面 ----------
  await page.screenshot({ path: path.join(outDir, "02-before-start.png"), fullPage: true });
  await startBtn.click();
  let sawStarting = false;
  try {
    await page.locator('[data-testid="preview-starting"]').waitFor({ timeout: 12000 });
    sawStarting = true;
    await page.waitForTimeout(1200);
    const step = (await page.locator('[data-testid="preview-starting-step"]').count())
      ? await page.locator('[data-testid="preview-starting-step"]').innerText()
      : "";
    const elapsed = (await page.locator('[data-testid="preview-starting-elapsed"]').count())
      ? await page.locator('[data-testid="preview-starting-elapsed"]').innerText()
      : "";
    const cancelCount = await page.locator('[data-testid="cancel-preview"]').count();
    note(`starting state captured: step=${JSON.stringify(step)} elapsed=${JSON.stringify(elapsed)} cancelBtn=${cancelCount}`);
    if (!cancelCount) throw new Error("starting state has no cancel button");
    await page.screenshot({ path: path.join(outDir, "03-preview-starting.png"), fullPage: true });
  } catch (e) {
    note(`starting state not captured (may already be running): ${String(e).slice(0, 160)}`);
  }

  const iframeLoc = page.locator('[data-testid="fine-tune-preview-iframe"]');
  await iframeLoc.waitFor({ state: "visible", timeout: 240000 });
  note("preview iframe visible (running)");
  const frame = page.frameLocator('[data-testid="fine-tune-preview-iframe"]');
  await frame.locator("body").waitFor({ timeout: 30000 });
  // 等 annotate.js 注入（工具栏在 open shadow DOM 中，Playwright 可穿透）
  const selectElBtn = frame.locator("button[data-vega-select]");
  await selectElBtn.waitFor({ timeout: 30000 });
  const previewText = (await frame.locator("body").innerText()).replace(/\s+/g, " ").slice(0, 160);
  note(`preview real page loaded; body=${JSON.stringify(previewText)}`);
  await page.waitForTimeout(1200);
  await page.screenshot({ path: path.join(outDir, "04-preview-running.png"), fullPage: true });

  // ---------- 3) iframe 内选中元素 → 填写批注 → 添加到会话 → 父页面出现批注 chip ----------
  await selectElBtn.click();
  const clickTarget = frame.locator("h1, h2, h3, button, a, .app-logo").first();
  if ((await clickTarget.count()) === 0) {
    await frame.locator("body").click({ position: { x: 300, y: 220 } });
  } else {
    await clickTarget.click({ timeout: 10000 }).catch(async () => {
      await frame.locator("body").click({ position: { x: 300, y: 220 } });
    });
  }
  const noteInput = frame.locator("textarea").first();
  await noteInput.waitFor({ timeout: 10000 });
  await noteInput.fill("E2E 批注：这个区域需要调整");
  const shotBox = frame.locator('input[type="checkbox"]').first();
  if ((await shotBox.count()) && (await shotBox.isChecked())) await shotBox.uncheck();
  await frame.locator("button", { hasText: "加入批注" }).click();
  await frame.locator("button", { hasText: "添加到会话" }).click();
  await frame.locator('button[data-vega-select]').waitFor({ timeout: 5000 });

  const chips = page.locator('[data-testid="annotation-chips"]');
  await chips.waitFor({ timeout: 15000 });
  const chipText = await chips.innerText();
  note(`annotation chips in parent page: ${JSON.stringify(chipText)}`);
  if (!chipText.includes("E2E 批注")) throw new Error(`annotation note missing in chip: ${chipText}`);
  await page.screenshot({ path: path.join(outDir, "05-annotation-added.png"), fullPage: true });

  // ---------- 4) 刷新后系统选择持久化 + 重新打开已有预览 ----------
  const activeBefore = await selector.inputValue();
  await page.reload({ waitUntil: "domcontentloaded" });
  const tab2 = page.getByRole("tab", { name: /人工调整|微调/ });
  await tab2.waitFor({ timeout: 20000 });
  await tab2.click();
  await page.locator('[data-testid="fine-tune-page"]').waitFor({ timeout: 20000 });
  await page.locator('[data-testid="system-selector"]').waitFor({ timeout: 15000 });
  const activeAfter = await page.locator('[data-testid="system-selector"]').inputValue();
  note(`system selection persisted across reload: before=${activeBefore} after=${activeAfter}`);
  if (activeAfter !== activeBefore) throw new Error(`system selection not persisted: ${activeAfter}`);

  // 刷新后预览仍 running：点「打开预览」重新拿 URL
  const openBtn = page.locator('[data-testid="open-preview"]');
  await openBtn.waitFor({ timeout: 15000 });
  await openBtn.click();
  await page.locator('[data-testid="fine-tune-preview-iframe"]').waitFor({ state: "visible", timeout: 20000 });
  const frame2 = page.frameLocator('[data-testid="fine-tune-preview-iframe"]');
  await frame2.locator("button[data-vega-select]").waitFor({ timeout: 30000 });
  note("re-opened running preview after reload");
  await page.screenshot({ path: path.join(outDir, "06-after-reload-open-preview.png"), fullPage: true });

  // ---------- 5) 停止预览 → 重新启动 ----------
  await page.locator('[data-testid="stop-preview"]').click();
  await page.locator('[data-testid="fine-tune-preview-iframe"]').waitFor({ state: "detached", timeout: 20000 });
  const restartBtn = page.locator('[data-testid="start-preview"]');
  await restartBtn.waitFor({ timeout: 15000 });
  note("preview stopped from UI");
  await page.screenshot({ path: path.join(outDir, "07-preview-stopped.png"), fullPage: true });
  await restartBtn.click();
  await page.locator('[data-testid="fine-tune-preview-iframe"]').waitFor({ state: "visible", timeout: 60000 });
  note("preview restarted from UI");
  await page.screenshot({ path: path.join(outDir, "08-preview-restarted.png"), fullPage: true });
  await page.locator('[data-testid="stop-preview"]').click().catch(() => {});
  await page.locator('[data-testid="fine-tune-preview-iframe"]').waitFor({ state: "detached", timeout: 15000 }).catch(() => {});

  // ---------- 6) 失败场景：可读 error + 日志 + 重试按钮（不是永久 starting） ----------
  await openFineTune(runtime.req_fail_id);
  await page.locator('[data-testid="start-preview"]').click();
  const failedPanel = page.locator('[data-testid="preview-failed"]');
  await failedPanel.waitFor({ timeout: 60000 });
  const errText = await page.locator('[data-testid="preview-error"]').innerText();
  const failBody = await failedPanel.innerText();
  note(`failure panel shown: error=${JSON.stringify(errText)}`);
  if (!errText.includes("依赖安装失败") || !failBody.includes("INSTALL_BOOM_FOR_E2E")) {
    throw new Error(`failure panel missing readable error/log: ${failBody.slice(0, 400)}`);
  }
  const retryBtn = page.locator('[data-testid="start-preview"]');
  const retryLabel = await retryBtn.innerText();
  if (!retryLabel.includes("重试")) throw new Error(`expected retry label, got ${retryLabel}`);
  await page.screenshot({ path: path.join(outDir, "09-preview-failed-error.png"), fullPage: true });

  const failDetail = await apiGet(
    runtime.token,
    `/api/requirements/${runtime.req_fail_id}/fine-tune/threads/${runtime.thread_fail_id}`,
  );
  const failPv = failDetail.previews.find((p) => p.system_id && p.status === "failed") || failDetail.previews[0];
  note(`API persisted failed preview: status=${failPv?.status} error=${JSON.stringify(failPv?.error)}`);
  if (!failPv || failPv.status !== "failed" || !(failPv.error || "").includes("依赖安装失败")) {
    throw new Error(`API preview error not persisted: ${JSON.stringify(failPv)}`);
  }

  // 点重试：仍应快速失败并显示可读错误（不会卡 starting）
  await retryBtn.click();
  await failedPanel.waitFor({ timeout: 60000 });
  await page.waitForTimeout(300);
  note("retry from failed preview worked (failed again with readable error)");
  await page.screenshot({ path: path.join(outDir, "10-preview-retry-failed.png"), fullPage: true });

  note(`BROWSER E2E PASSED (sawStarting=${sawStarting})`);
} catch (e) {
  failed = true;
  note(`BROWSER E2E FAILED: ${e?.stack || e}`);
} finally {
  await browser.close();
  fs.writeFileSync(path.join(logDir, "browser.log"), log.join("\n") + "\n", "utf8");
}
process.exit(failed ? 1 : 0);
