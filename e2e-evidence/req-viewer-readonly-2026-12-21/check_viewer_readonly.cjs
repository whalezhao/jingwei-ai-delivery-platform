// 已认领需求的只读可见性：非认领人可看详情/文档/方案/对话，但无发送框、提示「仅认领人可对话」；
// 认领人与管理员发送框照常。依赖本地 8180(api) + 5173(vite) 与 /tmp/vega_e2e_ctx.json。
const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = 'http://127.0.0.1:5173';
const OUT = __dirname;
const EXE =
  '/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';

const ctxData = JSON.parse(fs.readFileSync('/tmp/vega_e2e_ctx.json', 'utf8'));
const reqId = ctxData.req_id;

const initFor = (u) =>
  `(() => { try { if (location.origin === '${BASE}') {` +
  `localStorage.setItem('vega_token', ${JSON.stringify(u.token)});` +
  `localStorage.setItem('vega_admin', ${JSON.stringify(u.is_admin ? '1' : '0')});` +
  `localStorage.setItem('vega_me', ${JSON.stringify(String(u.person_id))});` +
  `localStorage.setItem('vega_user', ${JSON.stringify(u.username)});` +
  `} } catch(e) {} })();`;

(async () => {
  const browser = await chromium.launch({ executablePath: EXE, args: ['--no-proxy-server'] });
  const results = {};

  const openAs = async (label, user) => {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
    await ctx.addInitScript(initFor(user));
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', (e) => errors.push(String(e)));
    const postReqs = [];
    page.on('request', (r) => {
      if (r.method() === 'POST' && r.url().includes('/api/requirements/')) postReqs.push(r.url());
    });
    await page.goto(`${BASE}/reqs/${reqId}`, { waitUntil: 'load' });
    await page.waitForSelector('.rc-msgs .rc-msg, .rc-preview-empty', { timeout: 15000 });
    await page.waitForTimeout(1200);
    return { ctx, page, errors, postReqs };
  };

  const snap = (page) =>
    page.evaluate(() => {
      const txt = (sel) => [...document.querySelectorAll(sel)].map((e) => e.innerText.trim());
      const buttons = [...document.querySelectorAll('button')].map((b) => ({
        text: b.innerText.trim(),
        disabled: b.disabled,
      }));
      return {
        header: (document.querySelector('.rc-head, header, h1')?.innerText || '').slice(0, 120),
        fileNames: txt('.rc-file-name'),
        previewTitles: txt('.rc-preview-title'),
        msgs: txt('.rc-msgs .rc-msg'),
        modeTabs: [...document.querySelectorAll('.rc-mode-seg button')].map((b) => b.innerText.trim()),
        composerCount: document.querySelectorAll('.rc-composer').length,
        readonlyBanner: document.querySelector('.rc-readonly-banner')?.innerText.trim() || '',
        uploadLabels: txt('.rc-files label'),
        finalizeButtons: buttons.filter((b) => ['设为定稿版本', '撤回定稿', '删除文档', '反馈 Bug'].includes(b.text)),
        sendButtons: buttons.filter((b) => /发送/.test(b.text)).map((b) => ({ ...b })),
      };
    });

  // 1. 旁观者（非认领人、非管理员）
  {
    const { ctx, page, errors } = await openAs('viewer', { ...ctxData.viewer, username: 'viewer' });
    const planSnap = await snap(page);
    await page.screenshot({ path: path.join(OUT, 'viewer-plan-session-readonly.png') });
    await page.locator('.rc-mode-seg button', { hasText: '需求讨论' }).click();
    await page.waitForTimeout(1200);
    const reqSnap = await snap(page);
    await page.screenshot({ path: path.join(OUT, 'viewer-requirement-session-readonly.png') });
    results.viewer = { planSnap, reqSnap, errors };
    await ctx.close();
  }

  // 2. 认领人
  {
    const { ctx, page, errors } = await openAs('owner', { ...ctxData.owner, username: 'owner' });
    const s = await snap(page);
    await page.screenshot({ path: path.join(OUT, 'owner-plan-session-writable.png') });
    results.owner = { snap: s, errors };
    await ctx.close();
  }

  // 3. 管理员
  {
    const { ctx, page, errors } = await openAs('admin', { ...ctxData.admin, username: 'admin' });
    const s = await snap(page);
    await page.screenshot({ path: path.join(OUT, 'admin-plan-session-writable.png') });
    results.admin = { snap: s, errors };
    await ctx.close();
  }

  console.log(JSON.stringify(results, null, 2));
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(results, null, 2));

  const v = results.viewer;
  const assert = (cond, msg) => {
    if (!cond) throw new Error('ASSERT FAILED: ' + msg);
  };
  assert(v.planSnap.previewTitles.some((s) => s.includes('需求文档.md')), 'viewer 应看到定稿文档预览');
  assert(v.planSnap.msgs.some((s) => s.includes('【方案会话标记】')), 'viewer 应看到方案对话');
  assert(v.planSnap.composerCount === 0, 'viewer 不应有发送框');
  assert(v.planSnap.readonlyBanner.includes('仅认领人可对话'), 'viewer 应看到仅认领人可对话提示');
  assert(v.reqSnap.msgs.some((s) => s.includes('【需求会话标记】')), 'viewer 应看到需求对话');
  assert(v.reqSnap.composerCount === 0, 'viewer 需求会话也不应有发送框');
  assert(v.planSnap.finalizeButtons.length === 0, 'viewer 不应看到定稿/删除/Bug 反馈按钮');
  assert(v.planSnap.uploadLabels.length === 0, 'viewer 不应看到上传文档入口');
  assert(results.owner.snap.uploadLabels.length === 1, 'owner 应看到上传文档入口');
  assert(results.owner.snap.composerCount === 1, 'owner 应有发送框');
  assert(results.admin.snap.composerCount === 1, 'admin 应有发送框');
  console.log('ALL ASSERTIONS PASSED');
  await browser.close();
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
