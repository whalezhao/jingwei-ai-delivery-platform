// 「AI 开发基准分支」e2e：真实浏览器登录 → /systems → 编辑系统弹窗配置/保存/清空/再保存并截图
// 前置：本地临时 API（127.0.0.1:8180，SQLite 种子库）+ Vite dev（5174，代理 /api 到 8180）
const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.E2E_BASE || 'http://localhost:5174';
const OUT = __dirname;
const EXE =
  '/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const ROW_TEXT = 'team/alert-center';
const LABEL = 'AI 开发基准分支';
const VALUE = 'develop/ai-base';

(async () => {
  const browser = await chromium.launch({ executablePath: EXE, args: ['--no-proxy-server'] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
  const page = await ctx.newPage();
  const consoleErrors = [];
  const failed = [];
  const putCalls = [];
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 200));
  });
  page.on('pageerror', (e) => consoleErrors.push('PAGEERR ' + String(e).slice(0, 200)));
  page.on('response', (r) => {
    if (r.status() >= 400) failed.push(r.status() + ' ' + r.url().replace(BASE, ''));
    if (r.request().method() === 'PUT' && r.url().includes('/api/systems/')) {
      putCalls.push({ url: r.url().replace(BASE, ''), status: r.status() });
    }
  });
  // 独立 QA 服务未起：拦截无关请求
  await page.route('**/api/requirement-test-summaries**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: '[]' }),
  );
  await page.route('**/api/systems/feature-case-counts**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }),
  );

  const result = { base: BASE, checks: {}, putCalls, failed, consoleErrors };

  // 1) 真实表单登录
  await page.goto(BASE + '/login', { waitUntil: 'load' });
  await page.locator('input[autocomplete="username"]').fill('admin');
  await page.locator('input[autocomplete="current-password"]').fill('vega');
  await page.locator('button[type="submit"]').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 15000 });
  result.checks.loginRedirect = new URL(page.url()).pathname;

  // 2) 系统列表 → 编辑弹窗
  await page.goto(BASE + '/systems', { waitUntil: 'load' });
  const row = page.locator('tbody tr', { hasText: ROW_TEXT }).first();
  await row.waitFor({ timeout: 15000 });
  await row.locator('button', { hasText: '编辑' }).first().click();
  const dialog = page.locator('[role="dialog"][aria-modal="true"]');
  await dialog.waitFor({ state: 'visible', timeout: 10000 });
  const input = dialog.getByLabel(LABEL);
  await input.waitFor({ timeout: 10000 });

  const before = await input.inputValue();
  const placeholder = await input.getAttribute('placeholder');
  const hint = await dialog.getByText('AI 开发拉取代码的基准分支，留空用默认分支').first().innerText();
  result.checks.dialogField = { label: LABEL, valueBefore: before, placeholder, hint };

  // 3) 填值保存 → 截图（弹窗 + 保存后列表）
  await input.fill(VALUE);
  await page.waitForTimeout(300);
  await page.screenshot({ path: path.join(OUT, '01-dialog-filled.png') });
  await dialog.locator('button', { hasText: /^保存$/ }).last().click();
  await dialog.waitFor({ state: 'hidden', timeout: 10000 });
  await page.waitForTimeout(500);
  await page.screenshot({ path: path.join(OUT, '02-saved-list.png') });

  const token = await page.evaluate(() => localStorage.getItem('vega_token'));
  const getSys = async () => {
    const rows = await page.evaluate(async (t) => {
      const r = await fetch('/api/systems', { headers: { Authorization: 'Bearer ' + t } });
      return r.json();
    }, token);
    return rows.find((r) => r.path === ROW_TEXT);
  };
  const afterSet = await getSys();
  result.checks.afterSet = {
    dev_base_branch: afterSet.dev_base_branch,
    default_branch: afterSet.default_branch,
    mr_target_branch: afterSet.mr_target_branch,
  };

  // 4) 重开弹窗值回显 → 清空保存 → API 返回 null（回退默认分支）→ 截图
  await row.locator('button', { hasText: '编辑' }).first().click();
  await dialog.waitFor({ state: 'visible', timeout: 10000 });
  await input.waitFor();
  result.checks.reopenValue = await input.inputValue();
  await input.fill('');
  await dialog.locator('button', { hasText: /^保存$/ }).last().click();
  await dialog.waitFor({ state: 'hidden', timeout: 10000 });
  await page.waitForTimeout(400);
  const afterClear = await getSys();
  result.checks.afterClear = { dev_base_branch: afterClear.dev_base_branch };

  await row.locator('button', { hasText: '编辑' }).first().click();
  await dialog.waitFor({ state: 'visible', timeout: 10000 });
  await input.waitFor();
  result.checks.reopenAfterClear = {
    value: await input.inputValue(),
    placeholder: await input.getAttribute('placeholder'),
  };
  await page.waitForTimeout(700);
  await page.screenshot({ path: path.join(OUT, '03-cleared-placeholder.png') });

  // 5) 重新写入配置值，留给后续 AI 开发任务 payload 验证
  await input.fill(VALUE);
  await dialog.locator('button', { hasText: /^保存$/ }).last().click();
  await dialog.waitFor({ state: 'hidden', timeout: 10000 });
  await page.waitForTimeout(400);
  const finalSys = await getSys();
  result.checks.final = {
    dev_base_branch: finalSys.dev_base_branch,
    default_branch: finalSys.default_branch,
    mr_target_branch: finalSys.mr_target_branch,
  };

  result.checks.ok =
    before === '' &&
    placeholder === 'master' &&
    hint.includes('AI 开发拉取代码的基准分支') &&
    afterSet.dev_base_branch === VALUE &&
    afterSet.default_branch === 'master' &&
    result.checks.reopenValue === VALUE &&
    afterClear.dev_base_branch === null &&
    result.checks.reopenAfterClear.value === '' &&
    finalSys.dev_base_branch === VALUE;

  fs.writeFileSync(path.join(OUT, 'web_result.json'), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result, null, 2));
  await browser.close();
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
