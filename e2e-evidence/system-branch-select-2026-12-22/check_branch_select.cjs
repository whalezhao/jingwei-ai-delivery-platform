// 系统弹窗分支下拉 e2e：真实浏览器登录 → 编辑系统 → 三个分支字段的下拉/搜索/tag/手输/保存并截图
// 前置：mock GitLab（127.0.0.1:8199）+ 临时 API（127.0.0.1:8180，SQLite 种子库）+ Vite dev（5173）
const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.E2E_BASE || 'http://localhost:5173';
const OUT = __dirname;
const EXE =
  '/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const ROW_TEXT = 'team/alert-center';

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
  await page.route('**/api/systems/*/environments', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: '[]' }),
  );

  const result = { base: BASE, checks: {}, putCalls, failed, consoleErrors };

  // 1) 真实表单登录
  await page.goto(BASE + '/login', { waitUntil: 'load' });
  await page.locator('input[autocomplete="username"]').fill('admin');
  await page.locator('input[autocomplete="current-password"]').fill('vega');
  await page.locator('button[type="submit"]').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 15000 });
  const token = await page.evaluate(() => localStorage.getItem('vega_token'));

  // 2) 系统列表 → 编辑弹窗
  await page.goto(BASE + '/systems', { waitUntil: 'load' });
  const row = page.locator('tbody tr', { hasText: ROW_TEXT }).first();
  await row.waitFor({ timeout: 15000 });
  await row.locator('button', { hasText: '编辑' }).first().click();
  const dialog = page.locator('[role="dialog"][aria-modal="true"]');
  await dialog.waitFor({ state: 'visible', timeout: 10000 });

  const field = (label) =>
    dialog.locator('label', { hasText: label }).first().locator('..');
  const trigger = (label) => field(label).locator('[data-state]').first();
  const panel = () => page.locator('[data-combobox-content][aria-hidden="false"]').last();
  const openDropdown = async (label) => {
    await trigger(label).click();
    await panel().waitFor({ state: 'visible', timeout: 5000 });
    await page.waitForTimeout(600); // 等展开动画结束再截图/点击
    return panel();
  };

  // 3) 基准分支下拉：列分支 + tag（分组），等接口返回
  await page.waitForTimeout(800);
  let p = await openDropdown('AI 开发基准分支');
  const devBaseOptions = await p.locator('[role="option"]').allInnerTexts();
  const devBaseGroups = await p.locator('legend').allTextContents();
  result.checks.devBaseGroups = devBaseGroups;
  result.checks.devBaseOptions = devBaseOptions;
  await page.screenshot({ path: path.join(OUT, '01-dev-base-dropdown.png') });

  // 搜索 tag
  const search = p.locator('input[role="combobox"]');
  await search.fill('v2');
  await page.waitForTimeout(300);
  const filtered = await p.locator('[role="option"]').allInnerTexts();
  result.checks.devBaseSearchV2 = filtered;
  await page.screenshot({ path: path.join(OUT, '02-dev-base-search-tag.png') });
  await p.locator('[role="option"]', { hasText: 'v2.3.1' }).click();
  await page.waitForTimeout(400);
  result.checks.devBasePicked = await trigger('AI 开发基准分支').innerText();

  // 4) 默认分支：只列分支（无 tag 分组），并手输一个列表外的值
  p = await openDropdown('默认分支');
  const defaultOptions = await p.locator('[role="option"]').allInnerTexts();
  const defaultGroups = await p.locator('legend').allTextContents();
  result.checks.defaultGroups = defaultGroups;
  result.checks.defaultOptions = defaultOptions;
  const defaultSearch = p.locator('input[role="combobox"]');
  await defaultSearch.fill('hotfix/manual-branch');
  await page.waitForTimeout(300);
  const customOption = await p.locator('[role="option"]').allInnerTexts();
  result.checks.defaultCustomOption = customOption;
  await page.screenshot({ path: path.join(OUT, '03-default-branch-custom.png') });
  await defaultSearch.press('Enter');
  await page.waitForTimeout(400);
  result.checks.defaultPicked = await trigger('默认分支').innerText();

  // 5) MR 目标分支：下拉点选分支
  p = await openDropdown('MR 目标分支');
  const mrOptions = await p.locator('[role="option"]').allInnerTexts();
  result.checks.mrTargetOptions = mrOptions;
  await p.locator('[role="option"]', { hasText: 'release/2026' }).click();
  await page.waitForTimeout(400);
  result.checks.mrTargetPicked = await trigger('MR 目标分支').innerText();
  await page.screenshot({ path: path.join(OUT, '04-dialog-filled.png') });

  // 6) 保存 → 后端落库校验
  await dialog.locator('button', { hasText: /^保存$/ }).last().click();
  await dialog.waitFor({ state: 'hidden', timeout: 10000 });
  await page.waitForTimeout(500);
  await page.screenshot({ path: path.join(OUT, '05-saved.png') });

  const getSys = async () => {
    const rows = await page.evaluate(async (t) => {
      const r = await fetch('/api/systems', { headers: { Authorization: 'Bearer ' + t } });
      return r.json();
    }, token);
    return rows.find((r) => r.path === ROW_TEXT);
  };
  const saved = await getSys();
  result.checks.saved = {
    dev_base_branch: saved.dev_base_branch,
    default_branch: saved.default_branch,
    mr_target_branch: saved.mr_target_branch,
  };

  // 7) 再打开弹窗：值回显；清空基准分支保存 → null
  await row.locator('button', { hasText: '编辑' }).first().click();
  await dialog.waitFor({ state: 'visible', timeout: 10000 });
  await page.waitForTimeout(800);
  result.checks.reopen = {
    devBase: await trigger('AI 开发基准分支').innerText(),
    defaultBranch: await trigger('默认分支').innerText(),
    mrTarget: await trigger('MR 目标分支').innerText(),
  };
  await page.screenshot({ path: path.join(OUT, '06-reopen.png') });
  p = await openDropdown('AI 开发基准分支');
  await p.locator('[role="option"]', { hasText: /^清除$/ }).click();
  await page.waitForTimeout(400);
  result.checks.clearedPlaceholder = await trigger('AI 开发基准分支').innerText();
  await dialog.locator('button', { hasText: /^保存$/ }).last().click();
  await dialog.waitFor({ state: 'hidden', timeout: 10000 });
  await page.waitForTimeout(300);
  const cleared = await getSys();
  result.checks.cleared = {
    dev_base_branch: cleared.dev_base_branch,
    default_branch: cleared.default_branch,
    mr_target_branch: cleared.mr_target_branch,
  };

  // 8) 直连接口：分支+tag 响应 / 无 GitLab 组的可读错误
  const refs = await page.evaluate(async (t) => {
    const r = await fetch('/api/systems/gitlab-refs?group_id=1&gitlab_project_id=1001', {
      headers: { Authorization: 'Bearer ' + t },
    });
    return { status: r.status, body: await r.json() };
  }, token);
  const refsNoGl = await page.evaluate(async (t) => {
    const r = await fetch('/api/systems/gitlab-refs?group_id=2&gitlab_project_id=1001', {
      headers: { Authorization: 'Bearer ' + t },
    });
    return { status: r.status, body: await r.json() };
  }, token);
  fs.writeFileSync(
    path.join(OUT, 'api_refs.json'),
    JSON.stringify({ refs, refsNoGl, putCalls, failed, consoleErrors }, null, 2),
  );
  result.checks.apiRefs = refs.body;
  result.checks.apiRefsNoGl = refsNoGl.body;

  const developCount = devBaseOptions.filter((x) => x === 'develop').length;
  const ok =
    JSON.stringify(devBaseGroups) === JSON.stringify(['分支', '标签（tag）']) &&
    devBaseOptions.includes('master') &&
    devBaseOptions.includes('v2.3.1') &&
    developCount === 1 &&
    filtered[0] === 'v2.3.1' &&
    !filtered.includes('master') &&
    !filtered.includes('v1.0.0') &&
    result.checks.devBasePicked.trim() === 'v2.3.1' &&
    JSON.stringify(defaultGroups) === JSON.stringify(['分支']) &&
    !defaultOptions.includes('v2.3.1') &&
    defaultOptions.includes('release/2026') &&
    customOption.some((x) => x.includes('hotfix/manual-branch')) &&
    result.checks.defaultPicked.trim() === 'hotfix/manual-branch' &&
    mrOptions.includes('release/2026') &&
    result.checks.mrTargetPicked.trim() === 'release/2026' &&
    saved.dev_base_branch === 'v2.3.1' &&
    saved.default_branch === 'hotfix/manual-branch' &&
    saved.mr_target_branch === 'release/2026' &&
    result.checks.reopen.devBase.trim() === 'v2.3.1' &&
    result.checks.reopen.defaultBranch.trim() === 'hotfix/manual-branch' &&
    result.checks.reopen.mrTarget.trim() === 'release/2026' &&
    result.checks.clearedPlaceholder.trim() === saved.default_branch &&
    cleared.dev_base_branch === null &&
    cleared.default_branch === 'hotfix/manual-branch' &&
    refs.status === 200 &&
    JSON.stringify(refs.body.branches) === JSON.stringify(['master', 'develop', 'release/2026', 'feature/ai-base']) &&
    JSON.stringify(refs.body.tags) === JSON.stringify(['v1.0.0', 'v2.3.1', 'baseline-2026-12']) &&
    refs.body.error === null &&
    refsNoGl.status === 200 &&
    refsNoGl.body.branches.length === 0 &&
    refsNoGl.body.tags.length === 0 &&
    String(refsNoGl.body.error).includes('未配置 GitLab') &&
    putCalls.length >= 2 &&
    putCalls.every((c) => c.status === 200);
  result.ok = ok;
  fs.writeFileSync(path.join(OUT, 'web_result.json'), JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result, null, 2));
  await browser.close();
  process.exit(ok ? 0 : 1);
})();
