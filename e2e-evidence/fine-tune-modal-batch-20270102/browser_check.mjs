// 真浏览器 e2e（item 354）：人工调整弹出框（默认最大化）+ 左右分栏拖动手柄（持久化）+
// 预览分辨率预设（响应式/电脑/平板/手机，iframe 不重载）+ 跨页多选批量批注一次发送。
// 用法（web/ 下，先启动 run_local_e2e.py --hold 与 web dev）：
//   VEGA_DEV_PROXY_TARGET=http://127.0.0.1:18220 pnpm dev --host 127.0.0.1 --port 5175
//   node ../e2e-evidence/fine-tune-modal-batch-20270102/browser_check.mjs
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

function assert(cond, msg) {
  if (!cond) throw new Error(`ASSERT FAILED: ${msg}`);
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
    await new Promise((r) => setTimeout(r, 200));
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
  const VIEW = { width: 2560, height: 1440 };
  const ctx = await browser.newContext({ viewport: VIEW, deviceScaleFactor: 1 });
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

  const frameEl = () => page.frameLocator('[data-testid="fine-tune-preview-iframe"]');
  const toolbar = () => frameEl().locator(".vega-toolbar");
  const toolbarText = () => toolbar().innerText();
  const selectBtn = () => frameEl().locator("button[data-vega-select]");

  const openPreviewIfRunning = async () => {
    const openBtn = page.locator('[data-testid="open-preview"]');
    if (await openBtn.count()) {
      await openBtn.waitFor({ timeout: 15000 });
      await openBtn.click();
    }
    const iframe = page.locator('[data-testid="fine-tune-preview-iframe"]');
    await iframe.waitFor({ state: "visible", timeout: 60000 });
    const frame = frameEl();
    await frame.locator("button[data-vega-select]").waitFor({ timeout: 30000 });
    return frame;
  };

  const iframeFrame = async () => {
    const el = await page.locator('[data-testid="fine-tune-preview-iframe"]').elementHandle({ timeout: 10000 });
    const f = await el.contentFrame();
    if (!f) throw new Error("iframe contentFrame not ready");
    return f;
  };

  const frameState = async () => {
    const f = await iframeFrame();
    return f.evaluate(() => ({
      w: window.innerWidth,
      h: window.innerHeight,
      probe: window.__presetProbe || null,
    }));
  };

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

  const paneMetrics = async () => {
    const splitBox = await page.locator('[data-testid="fine-tune-split"]').boundingBox();
    const previewBox = await page.locator('[data-testid="fine-tune-preview-pane"]').boundingBox();
    const chatBox = await page.locator('[data-testid="fine-tune-chat-pane"]').boundingBox();
    const stored = await page.evaluate(() => localStorage.getItem("vf_split_pct"));
    return { splitBox, previewBox, chatBox, stored, ratio: previewBox.width / splitBox.width };
  };

  const checkCanvasFits = async (label) => {
    const stageBox = await page.locator('[data-testid="preview-stage"]').boundingBox();
    const canvasBox = await page.locator('[data-testid="preview-canvas"]').boundingBox();
    assert(canvasBox, `${label}: canvas missing`);
    assert(stageBox, `${label}: stage missing`);
    const eps = 1.5;
    assert(canvasBox.x >= stageBox.x - eps, `${label}: canvas overflows stage left`);
    assert(canvasBox.y >= stageBox.y - eps, `${label}: canvas overflows stage top`);
    assert(canvasBox.x + canvasBox.width <= stageBox.x + stageBox.width + eps, `${label}: canvas overflows stage right`);
    assert(canvasBox.y + canvasBox.height <= stageBox.y + stageBox.height + eps, `${label}: canvas overflows stage bottom`);
    const dx = canvasBox.x + canvasBox.width / 2 - (stageBox.x + stageBox.width / 2);
    const dy = canvasBox.y + canvasBox.height / 2 - (stageBox.y + stageBox.height / 2);
    assert(Math.abs(dx) <= 3 && Math.abs(dy) <= 3, `${label}: canvas not centered (dx=${dx.toFixed(1)}, dy=${dy.toFixed(1)})`);
    return { stageBox, canvasBox };
  };

  // ---------- 1) 打开人工调整：默认最大化弹框 ----------
  await openFineTune(runtime.req_id);
  const modal = page.locator('[data-testid="fine-tune-modal"]');
  await modal.waitFor({ state: "visible", timeout: 20000 });
  const mbox = await modal.boundingBox();
  assert(mbox.x <= 12 && mbox.y <= 12, `modal not maximized at origin: ${JSON.stringify(mbox)}`);
  assert(mbox.width >= VIEW.width - 24 && mbox.height >= VIEW.height - 24, `modal not filling viewport: ${JSON.stringify(mbox)}`);
  const dialogVisible = await page.locator('[role="dialog"][aria-modal="true"]').isVisible();
  assert(dialogVisible, "modal dialog role/aria-modal missing");
  note(`modal default maximized: box=${JSON.stringify(mbox)} viewport=${VIEW.width}x${VIEW.height}`);
  await page.screenshot({ path: path.join(outDir, "01-modal-default-maximized.png"), fullPage: false });

  // 左预览 / 右对话 + 中间手柄
  const pane0 = await paneMetrics();
  assert(pane0.previewBox.x + pane0.previewBox.width <= pane0.chatBox.x + 2, "preview pane is not left of chat pane");
  const handleBox = await page.locator('[data-testid="split-handle"]').boundingBox();
  assert(handleBox && handleBox.x >= pane0.previewBox.x + pane0.previewBox.width - 2, "split handle not between panes");
  note(
    `layout: preview x=${pane0.previewBox.x.toFixed(0)} w=${pane0.previewBox.width.toFixed(0)}; handle x=${handleBox.x.toFixed(0)}; chat x=${pane0.chatBox.x.toFixed(0)} w=${pane0.chatBox.width.toFixed(0)}; split=${pane0.stored}%`,
  );
  assert(pane0.stored && Number(pane0.stored) >= 25 && Number(pane0.stored) <= 75, `unexpected initial split pct: ${pane0.stored}`);

  // ---------- 2) 启动真实前端预览，响应式铺满 ----------
  await page.locator('[data-testid="start-preview"]').click();
  await page.locator('[data-testid="fine-tune-preview-iframe"]').waitFor({ state: "visible", timeout: 240000 });
  const frame = frameEl();
  await frame.locator("button[data-vega-select]").waitFor({ timeout: 30000 });
  await waitRoute("#/operation-log");
  await page.waitForTimeout(1200);
  const responsiveState = await frameState();
  const responsiveLabel = await page.locator('[data-testid="preview-viewport-label"]').innerText();
  assert(responsiveLabel.includes("铺满容器"), `responsive label: ${responsiveLabel}`);
  const respCanvas = await checkCanvasFits("responsive");
  note(
    `preview loaded: iframe=${responsiveState.w}x${responsiveState.h}, canvas=${respCanvas.canvasBox.width.toFixed(0)}x${respCanvas.canvasBox.height.toFixed(0)}, label=${JSON.stringify(responsiveLabel)}`,
  );
  await page.screenshot({ path: path.join(outDir, "02-preview-loaded-responsive.png"), fullPage: false });

  // ---------- 3) 拖动分隔手柄改变百分比 + 持久化 ----------
  const handle = page.locator('[data-testid="split-handle"]');
  const hbox = await handle.boundingBox();
  const targetPct = 68;
  const targetX = pane0.splitBox.x + pane0.splitBox.width * (targetPct / 100);
  await page.mouse.move(hbox.x + hbox.width / 2, hbox.y + hbox.height / 2);
  await page.mouse.down();
  await page.mouse.move(targetX, hbox.y + hbox.height / 2, { steps: 12 });
  await page.mouse.up();
  await page.waitForTimeout(400);
  const pane1 = await paneMetrics();
  const stored1 = Number(pane1.stored);
  assert(stored1 !== Number(pane0.stored), `split pct did not change: ${pane1.stored}`);
  assert(stored1 >= 64 && stored1 <= 72, `dragged split pct out of expected range: ${stored1}`);
  assert(Math.abs(pane1.ratio - stored1 / 100) <= 0.02, `pane ratio ${pane1.ratio} != stored ${stored1}%`);
  assert(pane1.previewBox.width > pane0.previewBox.width + 80, "preview pane did not widen after drag");
  await checkCanvasFits("after-split-drag");
  note(`split drag: ${pane0.stored}% -> ${stored1}%, preview width ${pane0.previewBox.width.toFixed(0)} -> ${pane1.previewBox.width.toFixed(0)}`);
  await page.screenshot({ path: path.join(outDir, "03-split-dragged.png"), fullPage: false });

  // ---------- 4) 刷新后弹框仍默认最大化、比例保留、重新打开运行中的预览 ----------
  await page.reload({ waitUntil: "domcontentloaded" });
  const tab2 = page.getByRole("tab", { name: /人工调整|微调/ });
  await tab2.waitFor({ timeout: 20000 });
  await tab2.click();
  await page.locator('[data-testid="fine-tune-page"]').waitFor({ timeout: 20000 });
  await page.locator('[data-testid="system-selector"]').waitFor({ timeout: 15000 });
  await page.locator('[data-testid="fine-tune-modal"]').waitFor({ state: "visible", timeout: 15000 });
  const pane2 = await paneMetrics();
  assert(Number(pane2.stored) === stored1, `split pct not persisted: ${pane2.stored} vs ${stored1}`);
  assert(Math.abs(pane2.ratio - stored1 / 100) <= 0.02, `pane ratio after reload ${pane2.ratio} != ${stored1}%`);
  const frame2 = await openPreviewIfRunning();
  await waitRoute("#/operation-log");
  await page.waitForTimeout(800);
  note(`after reload: split=${pane2.stored}% ratio=${pane2.ratio.toFixed(3)} persisted; preview reopened`);
  await page.screenshot({ path: path.join(outDir, "04-split-persisted-after-reload.png"), fullPage: false });

  // ---------- 5) 跨页连续多选 3 条（含清空/单条删除验证） ----------
  await selectBtn().click();
  await waitFor(async () => (await selectBtn().innerText()).includes("取消选择"), 5000, "selecting mode on");

  // 5a. 清空按钮：先选 1 条再清空
  await pick(frame2, 0, "临时清空批注");
  await waitFor(async () => (await toolbarText()).includes("待发送 1 条"), 5000, "temp annotation added");
  await frame2.locator(".vega-toolbar button[data-vega-clear]").click();
  await waitFor(async () => !(await toolbarText()).includes("待发送 1 条"), 5000, "clear pending");
  assert((await frame2.locator(".vega-pending-item").count()) === 0, "pending list not empty after clear");
  assert(await frame2.locator("button[data-vega-send]").isDisabled(), "send button should be disabled after clear");
  note("toolbar clear works (1 -> 0, send disabled)");

  // 5b. 页面 1 连续选 2 个，选择模式保持
  await pick(frame2, 0, "页面1批注A");
  assert((await selectBtn().innerText()).includes("取消选择"), "selection turned off after first annotation");
  if (!(await toolbarText()).includes("待发送 1 条")) throw new Error(`expected 待发送 1 条, got: ${await toolbarText()}`);
  await pick(frame2, 1, "页面1批注B");
  assert((await selectBtn().innerText()).includes("取消选择"), "selection turned off after second annotation");
  await waitFor(async () => (await toolbarText()).includes("待发送 2 条"), 5000, "two pending on page 1");
  await page.screenshot({ path: path.join(outDir, "05-pending-two-page1.png"), fullPage: false });

  // 5c. 路由栏切到第二页继续选
  await page.locator('[data-testid="preview-route-input"]').fill("#/report");
  await page.locator('[data-testid="preview-go"]').click();
  await waitRoute("#/report");
  await frame2.locator(".e2e-report-page h1").waitFor({ timeout: 15000 });
  assert((await selectBtn().innerText()).includes("取消选择"), "selection mode lost after route switch");
  await pick(frame2, 0, "页面2批注C");
  await waitFor(async () => (await toolbarText()).includes("待发送 3 条"), 5000, "three pending across pages");
  const listText = await frame2.locator(".vega-pending-list").innerText();
  assert((await frame2.locator(".vega-pending-item").count()) === 3, `pending items != 3: ${listText}`);
  assert(listText.includes("#/operation-log") && listText.includes("#/report"), `pending list missing routes: ${listText}`);
  assert(listText.includes("页面1批注A") && listText.includes("页面2批注C"), `pending list missing summaries: ${listText}`);
  const sendLabel = await frame2.locator("button[data-vega-send]").innerText();
  assert(sendLabel.includes("批量添加到会话 (3)"), `send button label: ${sendLabel}`);
  note(`cross-page pending list: ${JSON.stringify(listText.replace(/\s+/g, " ").slice(0, 160))}; send="${sendLabel}"`);
  await page.screenshot({ path: path.join(outDir, "06-pending-three-cross-page.png"), fullPage: false });

  // 5d. 单条删除：再加一条临时批注再删掉，仍 3 条
  await pick(frame2, 1, "临时删除批注");
  await waitFor(async () => (await toolbarText()).includes("待发送 4 条"), 5000, "fourth pending added");
  await frame2.locator(".vega-pending-item .vega-pending-del").last().click();
  await waitFor(async () => (await toolbarText()).includes("待发送 3 条"), 5000, "delete pending -> 3");
  const listAfterDel = await frame2.locator(".vega-pending-list").innerText();
  assert(!listAfterDel.includes("临时删除批注"), "deleted pending still listed");
  note("single pending delete works (4 -> 3)");

  // 5e. 后退回第一页，待发送仍保留
  await page.locator('[data-testid="preview-back"]').click();
  await waitRoute("#/operation-log");
  await waitFor(async () => (await toolbarText()).includes("待发送 3 条"), 5000, "pending survives back nav");
  note("back button returned to #/operation-log, pending still 3");

  // ---------- 6) 分辨率切换：真实改变 iframe 视口、居中缩放不溢出、不重载、待发送保留 ----------
  const f0 = await iframeFrame();
  const responsiveBase = await frameState();
  await f0.evaluate(() => {
    window.__presetProbe = "alive";
  });
  const setPreset = async (group, sizeId, expectW, expectH, shotName) => {
    if (sizeId) {
      if ((await page.locator('[data-testid="preview-preset-size"]').count()) === 0) {
        await page.locator(`[data-testid="preview-preset-${group}"]`).click();
      }
      const current = await page.locator('[data-testid="preview-preset-size"]').inputValue();
      const groupOf = current.split("-")[0];
      if (groupOf !== group) await page.locator(`[data-testid="preview-preset-${group}"]`).click();
      await page.locator('[data-testid="preview-preset-size"]').selectOption(sizeId);
    } else {
      await page.locator('[data-testid="preview-preset-responsive"]').click();
    }
    await waitFor(async () => {
      const s = await frameState();
      return s.w === expectW && s.h === expectH ? s : null;
    }, 8000, `${sizeId || "responsive"} iframe viewport ${expectW}x${expectH}`);
    const s = await frameState();
    assert(s.probe === "alive", `${sizeId || "responsive"}: iframe reloaded during preset switch`);
    const label = await page.locator('[data-testid="preview-viewport-label"]').innerText();
    if (sizeId) assert(label.includes(`${expectW}×${expectH}`), `${sizeId}: label=${label}`);
    else assert(label.includes("铺满容器"), `responsive: label=${label}`);
    const { canvasBox } = await checkCanvasFits(sizeId || "responsive");
    const txt = await toolbarText();
    assert(txt.includes("待发送 3 条"), `${sizeId || "responsive"}: pending lost -> ${txt.slice(0, 120)}`);
    note(
      `${sizeId || "responsive"}: iframe=${s.w}x${s.h}, canvas=${canvasBox.width.toFixed(0)}x${canvasBox.height.toFixed(0)}, label=${JSON.stringify(label)}, pending kept`,
    );
    if (shotName) await page.screenshot({ path: path.join(outDir, shotName), fullPage: false });
    return s;
  };

  await setPreset("desktop", "desktop-1440", 1440, 900, "07-desktop-1440.png");
  await setPreset("desktop", "desktop-1280", 1280, 800, "08-desktop-1280.png");
  await setPreset("tablet", "tablet-820", 820, 1180, "09-tablet-820.png");
  await setPreset("tablet", "tablet-768", 768, 1024, "10-tablet-768.png");

  // 手机预设：窄视口默认自动收起工具条，仍可在不遮挡状态下看到计数；展开后可操作待发送列表
  await page.locator('[data-testid="preview-preset-mobile"]').click();
  await waitFor(async () => {
    const s = await frameState();
    return s.w === 390 && s.h === 844 ? s : null;
  }, 8000, "mobile-390 iframe viewport");
  await waitFor(async () => (await toolbar().getAttribute("class")).includes("collapsed"), 5000, "mobile toolbar auto-collapsed");
  const collapsedText = await toolbarText();
  assert(collapsedText.includes("待发送 3 条"), `collapsed toolbar missing count: ${collapsedText}`);
  assert(!(await frame2.locator(".vega-tb-body").isVisible()), "toolbar body should be hidden when collapsed");
  assert((await frameState()).probe === "alive", "mobile-390 reloaded iframe");
  await checkCanvasFits("mobile-390");
  const label390 = await page.locator('[data-testid="preview-viewport-label"]').innerText();
  assert(label390.includes("390×844"), `mobile-390 label: ${label390}`);
  note(`mobile-390: iframe=390x844, toolbar auto-collapsed, header=${JSON.stringify(collapsedText.replace(/\s+/g, " "))}`);
  await page.screenshot({ path: path.join(outDir, "11-mobile-390-collapsed.png"), fullPage: false });

  // 小尺寸下展开工具条并查看待发送列表
  await frame2.locator(".vega-toolbar [data-vega-toggle]").click();
  await waitFor(async () => !(await toolbar().getAttribute("class")).includes("collapsed"), 5000, "mobile toolbar expanded");
  await frame2.locator(".vega-tb-body").waitFor({ state: "visible", timeout: 5000 });
  assert((await frame2.locator(".vega-pending-item").count()) === 3, "mobile expanded pending items != 3");
  const tbBox = await frame2.locator(".vega-toolbar").evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height, iw: window.innerWidth, ih: window.innerHeight };
  });
  assert(
    tbBox.x >= 0 && tbBox.x + tbBox.width <= tbBox.iw + 1 && tbBox.y >= 0 && tbBox.y + tbBox.height <= tbBox.ih + 1,
    `mobile toolbar overflows iframe viewport: ${JSON.stringify(tbBox)}`,
  );
  note(`mobile-390 expanded toolbar: box=${JSON.stringify(tbBox)} pending=3`);
  await page.screenshot({ path: path.join(outDir, "12-mobile-390-expanded.png"), fullPage: false });

  await setPreset("mobile", "mobile-375", 375, 812, "13-mobile-375.png");
  // 回到响应式：等待 iframe 视口恢复，仍不重载、待发送保留
  await page.locator('[data-testid="preview-preset-responsive"]').click();
  await waitFor(async () => {
    const s = await frameState();
    return Math.abs(s.w - responsiveBase.w) <= 2 && Math.abs(s.h - responsiveBase.h) <= 2 ? s : null;
  }, 8000, "responsive iframe viewport restored");
  const backState = await frameState();
  assert(backState.probe === "alive", "responsive restore reloaded iframe");
  const labelResp = await page.locator('[data-testid="preview-viewport-label"]').innerText();
  assert(labelResp.includes("铺满容器"), `responsive restore label: ${labelResp}`);
  await checkCanvasFits("responsive-restore");
  assert((await toolbarText()).includes("待发送 3 条"), "pending lost restoring responsive");
  note(`responsive restored: iframe=${backState.w}x${backState.h}, pending still 3`);
  await page.screenshot({ path: path.join(outDir, "14-responsive-restored.png"), fullPage: false });

  // ---------- 7) 批量添加到会话：父页面按页面分组草稿 ----------
  await frame2.locator("button[data-vega-send]").click();
  await waitFor(async () => {
    const txt = await page.locator('[data-testid="annotation-chips"]').innerText();
    return txt.includes("页面1批注A") && txt.includes("页面1批注B") && txt.includes("页面2批注C");
  }, 15000, "batch annotations in parent draft");
  const countText = await page.locator('[data-testid="pending-annotations-count"]').innerText();
  assert(countText.includes("3"), `pending count text: ${countText}`);
  const groups = page.locator('[data-testid="annotation-route-group"]');
  assert((await groups.count()) === 2, `expected 2 route groups, got ${await groups.count()}`);
  const g1 = page.locator('[data-testid="annotation-route-group"][data-route="#/operation-log"]');
  const g2 = page.locator('[data-testid="annotation-route-group"][data-route="#/report"]');
  assert((await g1.locator('[data-testid="draft-annotation-chip"]').count()) === 2, "group1 chip count != 2");
  assert((await g2.locator('[data-testid="draft-annotation-chip"]').count()) === 1, "group2 chip count != 1");
  const chipsText = await page.locator('[data-testid="annotation-chips"]').innerText();
  note(`parent draft grouped: count=${JSON.stringify(countText)} chips=${JSON.stringify(chipsText.replace(/\s+/g, " ").slice(0, 180))}`);
  await page.screenshot({ path: path.join(outDir, "15-parent-draft-grouped.png"), fullPage: false });

  // iframe 待发送已清空
  assert((await frame2.locator(".vega-pending-item").count()) === 0, "iframe pending not cleared after send to session");
  assert(await frame2.locator("button[data-vega-send]").isDisabled(), "iframe send should be disabled after batch add");

  // 7b. 再添加 1 条 -> 父页 4 条，再在父页草稿里单条删除 -> 3 条
  await pick(frame2, 0, "临时父草稿批注");
  await frame2.locator("button[data-vega-send]").click();
  await waitFor(async () => (await page.locator('[data-testid="draft-annotation-chip"]').count()) === 4, 10000, "parent draft 4 chips");
  await page.screenshot({ path: path.join(outDir, "16-parent-draft-four.png"), fullPage: false });
  const tempChip = page.locator('[data-testid="draft-annotation-chip"]', { hasText: "临时父草稿批注" });
  await tempChip.waitFor({ timeout: 5000 });
  await tempChip.locator("..").locator('[data-testid="draft-annotation-remove"]').click();
  await waitFor(async () => (await page.locator('[data-testid="draft-annotation-chip"]').count()) === 3, 5000, "parent draft remove -> 3");
  const afterRemove = await page.locator('[data-testid="annotation-chips"]').innerText();
  assert(!afterRemove.includes("临时父草稿批注"), "removed draft annotation still shown");
  note("parent draft single remove works (4 -> 3)");

  // ---------- 8) 一键一次发送全部草稿批注 ----------
  await page.locator('[data-testid="send-all-annotations"]').click();
  await waitFor(async () => (await page.locator('[data-testid="annotation-chips"]').count()) === 0, 15000, "draft cleared after send all");
  await waitFor(async () => (await page.locator('[data-testid="turn-annotation-chip"]').count()) >= 3, 20000, "turn annotation chips");
  const turnChips = await page.locator('[data-testid="turn-annotation-chip"]').allInnerTexts();
  const joined = turnChips.join(" | ");
  assert(joined.includes("#/operation-log") && joined.includes("#/report"), `turn chips missing routes: ${joined}`);
  note(`send all annotations: turn chips=${JSON.stringify(turnChips)}`);
  await page.screenshot({ path: path.join(outDir, "17-sent-all-turn-chips.png"), fullPage: false });

  // API 校验：最近一次 user turn 带 3 条批注，覆盖两个页面、URL 完整
  const detail = await apiGet(
    runtime.token,
    `/api/requirements/${runtime.req_id}/fine-tune/threads/${runtime.thread_id}`,
  );
  const userTurn = (detail.turns || [])
    .slice()
    .reverse()
    .find((t) => Array.isArray(t.annotations) && t.annotations.length === 3);
  if (!userTurn) {
    throw new Error(`user turn with 3 annotations not found: ${JSON.stringify((detail.turns || []).map((t) => t.annotations?.length))}`);
  }
  const anns = userTurn.annotations;
  const routes = anns.map((a) => a.route);
  const notes = anns.map((a) => a.note || a.text || "");
  note(`API turn annotations: count=${anns.length} routes=${JSON.stringify(routes)} kinds=${JSON.stringify(anns.map((a) => a.kind))} notes=${JSON.stringify(notes)}`);
  assert(routes.includes("#/operation-log") && routes.includes("#/report"), `turn annotations missing routes: ${JSON.stringify(routes)}`);
  assert(anns.every((a) => typeof a.url === "string" && a.url.includes("#/")), `turn annotations missing url: ${JSON.stringify(anns.map((a) => a.url))}`);
  assert(anns.every((a) => a.kind === "element"), `turn annotations kinds: ${JSON.stringify(anns.map((a) => a.kind))}`);

  // ---------- 9) 恢复普通视图 / 重新最大化 / ESC / 关闭按钮 ----------
  await page.locator('[data-testid="fine-tune-restore"]').click();
  await page.locator('[data-testid="fine-tune-inline"]').waitFor({ state: "visible", timeout: 10000 });
  assert((await page.locator('[data-testid="fine-tune-modal"]').count()) === 0, "modal still mounted after restore");
  assert(await page.locator('[data-testid="fine-tune-preview-iframe"]').isVisible(), "iframe lost after restore normal view");
  note("restore normal view works, preview iframe preserved");
  await page.screenshot({ path: path.join(outDir, "18-restored-inline.png"), fullPage: false });

  await page.locator('[data-testid="fine-tune-modal-open"]').click();
  await page.locator('[data-testid="fine-tune-modal"]').waitFor({ state: "visible", timeout: 10000 });
  await page.keyboard.press("Escape");
  await page.locator('[data-testid="fine-tune-inline"]').waitFor({ state: "visible", timeout: 10000 });
  assert((await page.locator('[data-testid="fine-tune-modal"]').count()) === 0, "ESC did not close modal");
  note("ESC restored normal view");

  await page.locator('[data-testid="fine-tune-modal-open"]').click();
  await page.locator('[data-testid="fine-tune-modal"]').waitFor({ state: "visible", timeout: 10000 });
  await page.screenshot({ path: path.join(outDir, "19-modal-reopened.png"), fullPage: false });
  await page.locator('[data-testid="fine-tune-modal-close"]').click();
  await page.locator('[data-testid="fine-tune-inline"]').waitFor({ state: "visible", timeout: 10000 });
  note("close button restored normal view");

  // 预览预设选择持久化（此前最后停在 responsive）
  const presetStored = await page.evaluate(() => localStorage.getItem("vf_preview_preset"));
  assert(presetStored === "responsive", `preview preset not persisted: ${presetStored}`);
  note(`persisted localStorage: vf_split_pct=${await page.evaluate(() => localStorage.getItem("vf_split_pct"))}, vf_preview_preset=${presetStored}`);

  note("BROWSER E2E PASSED");
} catch (e) {
  failed = true;
  note(`BROWSER E2E FAILED: ${e?.stack || e}`);
} finally {
  await browser.close();
  fs.writeFileSync(path.join(logDir, "browser.log"), log.join("\n") + "\n", "utf8");
}
process.exit(failed ? 1 : 0);
