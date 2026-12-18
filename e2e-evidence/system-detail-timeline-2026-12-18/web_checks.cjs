// 系统详情页时间线 e2e：真实浏览器登录 → /systems → 定稿时间线 → 打开需求/方案文档 → 截图
// 运行前本地起临时 API（127.0.0.1:18000, sqlite 种子库）与 Vite dev（5174 代理 /api）
const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.E2E_BASE || 'http://localhost:5174';
const OUT = __dirname;
const EXE = '/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';

(async () => {
  const browser = await chromium.launch({ executablePath: EXE, args: ['--no-proxy-server'] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
  const page = await ctx.newPage();
  const errs = [], failed = [], apiCalls = [];
  page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text().slice(0, 200)); });
  page.on('pageerror', (e) => errs.push('PAGEERR ' + String(e).slice(0, 200)));
  page.on('response', (r) => {
    if (r.url().includes('/api/')) apiCalls.push(r.request().method() + ' ' + r.url().replace(BASE, '') + ' -> ' + r.status());
    if (r.status() >= 400) failed.push(r.status() + ' ' + r.url().replace(BASE, ''));
  });

  const result = { base: BASE, checks: {}, apiCalls, failed, consoleErrors: errs };
  // 需求列表页会请求独立 QA 服务的测试摘要；本次临时环境未起 QA，返回空数组避免无关 401/404
  await page.route('**/api/requirement-test-summaries**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }));
  await page.route('**/api/systems/feature-case-counts**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));

  // 1) 真实表单登录
  await page.goto(BASE + '/login', { waitUntil: 'load' });
  await page.locator('input[autocomplete="username"]').fill('admin');
  await page.locator('input[autocomplete="current-password"]').fill('vega');
  await page.locator('button[type="submit"]').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 15000 });
  result.checks.loginRedirect = new URL(page.url()).pathname;

  // 2) 系统列表出现「定稿时间线」入口
  await page.goto(BASE + '/systems', { waitUntil: 'load' });
  const row = page.locator('tbody tr', { hasText: 'ops/alert-center' }).first();
  await row.waitFor({ timeout: 15000 });
  const entry = row.getByRole('button', { name: '定稿时间线' });
  result.checks.systemsEntryVisible = await entry.isVisible();
  await page.screenshot({ path: path.join(OUT, '01-systems-entry.png') });

  // 3) 进入系统详情时间线：5 个定稿节点、倒序、节点名与版本
  await entry.click();
  await page.waitForURL(/\/systems\/\d+$/, { timeout: 15000 });
  await page.getByRole('heading', { name: '定稿时间线' }).waitFor({ timeout: 15000 });
  const cards = page.locator('ol li button');
  await cards.first().waitFor();
  const count = await cards.count();
  const nodes = [];
  for (let i = 0; i < count; i++) {
    nodes.push((await cards.nth(i).innerText()).replace(/\s+/g, ' ').trim());
  }
  result.checks.nodeCount = count;
  result.checks.nodes = nodes;
  result.checks.hasReqNode = nodes.some((n) => n.includes('需求定稿') && n.includes('告警收敛与静默策略升级') && n.includes('V2'));
  result.checks.hasPlanNode = nodes.some((n) => n.includes('方案定稿') && n.includes('REQ-ALERT-2612-001《告警收敛与静默策略升级》技术方案') && n.includes('V3'));
  result.checks.hasRelatedRepoNode = nodes.some((n) => n.includes('需求定稿') && n.includes('网关限流规则下发'));
  result.checks.hasPlanFallbackName = nodes.some((n) => n.includes('值班排班表导出 技术方案'));
  result.checks.draftHidden = !nodes.some((n) => n.includes('V1.md') || n.includes('初稿'));
  result.checks.title = await page.title();
  await page.screenshot({ path: path.join(OUT, '02-timeline.png') });

  // 4) 点需求节点 → 抽屉打开定稿需求文档
  await cards.filter({ hasText: '需求定稿' }).filter({ hasText: '告警收敛与静默策略升级' }).first().click();
  const dialog = page.getByRole('dialog');
  await dialog.waitFor({ timeout: 10000 });
  await dialog.getByText('聚合后通知量下降不低于 60%').waitFor({ timeout: 10000 });
  result.checks.reqDrawer = {
    hasBadge: await dialog.getByText('需求定稿').first().isVisible(),
    hasVersion: await dialog.getByText('V2').first().isVisible(),
    hasFilename: await dialog.getByText('需求说明书 V2.md').first().isVisible(),
    hasBody: true,
  };
  await page.waitForTimeout(700);
  await page.screenshot({ path: path.join(OUT, '03-requirement-doc.png') });
  await dialog.getByRole('button', { name: '关闭' }).click();
  await dialog.waitFor({ state: 'detached', timeout: 10000 });

  // 5) 点方案节点 → 抽屉打开定稿方案文档
  await cards.filter({ hasText: '方案定稿' }).filter({ hasText: 'REQ-ALERT-2612-001《告警收敛与静默策略升级》技术方案' }).first().click();
  await dialog.waitFor({ timeout: 10000 });
  await dialog.getByText('总体设计').waitFor({ timeout: 10000 });
  result.checks.planDrawer = {
    hasBadge: await dialog.getByText('方案定稿').first().isVisible(),
    hasVersion: await dialog.getByText('V3').first().isVisible(),
    hasBody: true,
    noPlanMarker: !(await dialog.innerText()).includes('vega:plan:begin'),
  };
  await page.waitForTimeout(700);
  await page.screenshot({ path: path.join(OUT, '04-plan-doc.png') });
  await dialog.getByRole('button', { name: '关闭' }).click();
  await dialog.waitFor({ state: 'detached', timeout: 10000 });

  // 6) 跨仓关联需求的定稿文档也能打开
  await cards.filter({ hasText: '需求定稿' }).filter({ hasText: '网关限流规则下发' }).first().click();
  await dialog.waitFor({ timeout: 10000 });
  await dialog.getByText('下发限流规则到网关节点并支持按服务维度启停').waitFor({ timeout: 10000 });
  result.checks.relatedReqDrawer = true;
  await page.waitForTimeout(700);
  await page.screenshot({ path: path.join(OUT, '05-related-req-doc.png') });
  await dialog.getByRole('button', { name: '关闭' }).click();
  await ctx.close();

  // 7) 窄屏 390x844 时间线与抽屉无横向溢出
  const mctx = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: 'zh-CN', storageState: await (async () => {
    const c2 = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
    const p2 = await c2.newPage();
    await p2.goto(BASE + '/login', { waitUntil: 'load' });
    await p2.locator('input[autocomplete="username"]').fill('admin');
    await p2.locator('input[autocomplete="current-password"]').fill('vega');
    await p2.locator('button[type="submit"]').click();
    await p2.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 15000 });
    const st = await c2.storageState();
    await c2.close();
    return st;
  })() });
  const mp = await mctx.newPage();
  await mp.goto(BASE + '/systems/1', { waitUntil: 'load' });
  await mp.locator('ol li button').first().waitFor({ timeout: 15000 });
  result.checks.mobileOverflow = await mp.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  await mp.screenshot({ path: path.join(OUT, '06-timeline-mobile.png'), fullPage: true });
  await mctx.close();

  await browser.close();
  result.pass = result.checks.systemsEntryVisible && count === 6 && result.checks.hasReqNode && result.checks.hasPlanNode &&
    result.checks.hasRelatedRepoNode && result.checks.draftHidden && result.checks.reqDrawer.hasBody &&
    result.checks.planDrawer.hasBody && result.checks.planDrawer.noPlanMarker && result.checks.relatedReqDrawer && result.checks.mobileOverflow <= 0 &&
    errs.length === 0 && failed.length === 0;
  fs.writeFileSync(path.join(OUT, 'result.json'), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result, null, 2));
  process.exit(result.pass ? 0 : 1);
})();
