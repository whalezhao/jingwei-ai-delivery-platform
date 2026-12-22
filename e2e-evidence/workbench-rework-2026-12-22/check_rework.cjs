// 工作台返工展示 e2e：登录后打开 /workbench，保存 /api/workbench 返工字段与整页/裁剪截图
// 前置：本地只读快照 API (127.0.0.1:8010) + 构建后的 web dist 代理 (127.0.0.1:5180)
// 用法：E2E_BASE=http://127.0.0.1:5180 E2E_TAG=01-round2-reviewing node check_rework.cjs
const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5180';
const TAG = process.env.E2E_TAG || 'rework';
const OUT = __dirname;
const EXE =
  '/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';

(async () => {
  const browser = await chromium.launch({ executablePath: EXE, args: ['--no-proxy-server'] });
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 }, locale: 'zh-CN' });
  const page = await ctx.newPage();
  const consoleErrors = [];
  const failed = [];
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 200));
  });
  page.on('pageerror', (e) => consoleErrors.push('PAGEERR ' + String(e).slice(0, 200)));
  page.on('response', (r) => {
    if (r.status() >= 400) failed.push(r.status() + ' ' + r.url().replace(BASE, ''));
  });

  await page.goto(BASE + '/login', { waitUntil: 'load' });
  await page.locator('input[autocomplete="username"]').fill('admin');
  await page.locator('input[autocomplete="current-password"]').fill('vega');
  await page.locator('button[type="submit"]').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 15000 });
  const token = await page.evaluate(() => localStorage.getItem('vega_token'));

  const wbResp = page.waitForResponse((r) => r.url().includes('/api/workbench?') || r.url().endsWith('/api/workbench'));
  await page.goto(BASE + '/workbench', { waitUntil: 'load' });
  const wb = await (await wbResp).json();
  await page.waitForTimeout(2500);

  const req = (wb.requirements || []).find((r) => r.id === 20);
  const summary = {
    tag: TAG,
    requirement: req && {
      id: req.id,
      code: req.code,
      title: req.title,
      rework: req.rework,
      tasks: req.tasks.map((t) => ({
        id: t.id,
        rework_round: t.rework_round,
        status: t.status,
        system_id: t.system_id,
        mr_iid: t.mr_iid,
        outcome: t.outcome,
      })),
    },
    failed,
    consoleErrors,
  };
  fs.writeFileSync(path.join(OUT, `${TAG}-api.json`), JSON.stringify(summary, null, 2) + '\n');
  await page.screenshot({ path: path.join(OUT, `${TAG}-full.png`), fullPage: true });
  await page.screenshot({
    path: path.join(OUT, `${TAG}-clip.png`),
    fullPage: true,
    clip: { x: 140, y: 760, width: 1400, height: 1900 },
  });
  console.log(JSON.stringify({ tag: TAG, token: !!token, rework: summary.requirement?.rework, failed, consoleErrors }, null, 1));
  await browser.close();
})();
