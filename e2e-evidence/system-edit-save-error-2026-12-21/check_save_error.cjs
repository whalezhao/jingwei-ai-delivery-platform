// 系统管理「编辑系统」保存失败：真实浏览器在本地 compose（http://127.0.0.1:8180）
// 复现 PUT /api/systems/:id 返回 400，检查错误信息是否在弹窗内清晰可见。
// 用法：VEGA_TOKEN=... node check_save_error.cjs before|after
const { chromium } = require('/tmp/pwtest/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.VEGA_BASE || 'http://127.0.0.1:8180';
const OUT = __dirname;
const label = process.argv[2] || 'result';
const token =
  process.env.VEGA_TOKEN ||
  (fs.existsSync('/tmp/vega_admin_token')
    ? fs.readFileSync('/tmp/vega_admin_token', 'utf8').trim()
    : '');
if (!token) throw new Error('missing VEGA_TOKEN');
const EXE = '/home/ai/.cache/ms-playwright/chromium-1148/chrome-linux/chrome';
const ERROR_TEXT = '保存失败：仓库路径已存在，请修改后重试';

(async () => {
  const browser = await chromium.launch({
    executablePath: EXE,
    args: ['--no-proxy-server', '--no-sandbox'],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
  await ctx.addInitScript(
    `(() => { try { localStorage.setItem('vega_token', ${JSON.stringify(token)});` +
      `localStorage.setItem('vega_admin', '1'); localStorage.setItem('vega_me', '1');` +
      `localStorage.setItem('vega_user', 'admin'); } catch (e) {} })();`,
  );
  const page = await ctx.newPage();
  const errors = [];
  const requests = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  page.on('response', (r) => { if (r.request().method() === 'PUT') requests.push({ url: r.url(), status: r.status() }); });

  // 让保存请求确定性失败（避免改动共享库里真实系统数据）
  await page.route('**/api/systems/*', async (route) => {
    if (route.request().method() === 'PUT') {
      await route.fulfill({
        status: 400,
        contentType: 'application/json',
        body: JSON.stringify({ detail: ERROR_TEXT }),
      });
    } else {
      await route.continue();
    }
  });

  await page.goto(`${BASE}/systems`, { waitUntil: 'load' });
  await page.waitForSelector('table tbody tr, [role="row"]', { timeout: 20000 });
  await page.waitForTimeout(800);

  const editBtn = page.locator('button', { hasText: /^编辑$/ }).first();
  await editBtn.waitFor({ timeout: 10000 });
  await editBtn.click();
  const dialog = page.locator('[role="dialog"][aria-modal="true"]');
  await dialog.waitFor({ state: 'visible', timeout: 10000 });
  await page.waitForTimeout(700);

  const saveBtn = dialog.locator('button', { hasText: /^保存$/ }).last();
  await saveBtn.click();
  await page.waitForTimeout(200);
  try {
    await page.waitForFunction(() => {
      const ol = document.querySelector('ol[aria-live="polite"]');
      return ol && [...ol.querySelectorAll('li')].some((li) => li.innerText.trim());
    }, null, { timeout: 3000 });
  } catch {}
  await page.waitForTimeout(500);

  const shot = path.join(OUT, `${label}.png`);
  await page.screenshot({ path: shot });

  const diag = await page.evaluate((errorText) => {
    const dialog = document.querySelector('[role="dialog"][aria-modal="true"]');
    const toastStack = document.querySelector('ol[aria-live="polite"]');
    const toastItems = toastStack ? [...toastStack.querySelectorAll('li')] : [];
    const toastText = toastItems.map((li) => li.innerText.trim()).join('\n');
    const toastRect = toastStack ? toastStack.getBoundingClientRect().toJSON() : null;
    const topAtToastCenter = toastRect
      ? (() => {
          const el = document.elementFromPoint(
            toastRect.left + toastRect.width / 2,
            toastRect.top + toastRect.height / 2,
          );
          return el
            ? {
                tag: el.tagName,
                text: (el.innerText || '').trim().slice(0, 80),
                inToast: !!(toastStack && toastStack.contains(el)),
                inDialog: !!(dialog && dialog.contains(el)),
              }
            : null;
        })()
      : null;
    const alertEls = dialog ? [...dialog.querySelectorAll('[role="alert"]')] : [];
    const dialogText = dialog ? dialog.innerText : '';
    return {
      dialogOpen: !!dialog,
      dialogTextHasError: dialogText.includes(errorText),
      dialogAlerts: alertEls.map((el) => ({
        text: el.innerText.trim(),
        visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length),
        rect: el.getBoundingClientRect().toJSON(),
      })),
      toastText,
      toastStackZ: toastStack ? getComputedStyle(toastStack).zIndex : null,
      toastRect,
      topAtToastCenter,
      modalZ: dialog?.parentElement ? getComputedStyle(dialog.parentElement.parentElement).zIndex : null,
    };
  }, ERROR_TEXT);

  // 同时记录保存请求的响应状态，确认确实走的是失败分支
  const result = { label, base: BASE, shot, errorText: ERROR_TEXT, diag, putRequests: requests, pageErrors: errors };
  fs.writeFileSync(path.join(OUT, `${label}.json`), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result, null, 2));
  await browser.close();
})().catch((e) => {
  console.error(e);
  process.exit(1);
});