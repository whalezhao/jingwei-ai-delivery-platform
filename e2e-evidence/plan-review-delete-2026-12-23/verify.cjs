// 真页面 e2e：方案评审报告抽屉「删除评审」（item 295）。
// 隔离 compose 栈 vega-e2e-295：真实 vega api（挂载本分支源码）+ 真实 web 构建产物（挂载 web/dist）。
// 运行：E2E_BASE=http://127.0.0.1:8291 \
//       PLAYWRIGHT_PATH=/home/ai/orca/workspaces/qa-manage/jellyfish/backend/runner/node_modules/playwright-core \
//       CHROME_PATH=/home/ai/.cache/ms-playwright/chromium_headless_shell-1148/chrome-linux/headless_shell \
//       node e2e-evidence/plan-review-delete-2026-12-23/verify.cjs
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright-core');
const fs = require('fs');
const path = require('path');

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:8291';
const OUT = process.env.E2E_OUT || __dirname;
const REQ_ID = Number(process.env.E2E_REQ_ID || 35);
const ADMIN_USER = process.env.E2E_ADMIN_USER || 'admin';
const ADMIN_PASS = process.env.E2E_ADMIN_PASS || 'admin-pass';

const result = { base: BASE, req_id: REQ_ID, startedAt: new Date().toISOString(), api: {}, ui: {}, checks: [], screenshots: [] };

async function api(p, { method = 'GET', token, body } = {}) {
  const res = await fetch(BASE + p, {
    method,
    headers: {
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { data = text; }
  return { status: res.status, data };
}

function must(cond, msg) {
  if (!cond) throw new Error(msg);
}
function check(name, cond, detail) {
  result.checks.push({ name, ok: !!cond, detail });
  if (!cond) throw new Error(`check failed: ${name} ${detail === undefined ? '' : JSON.stringify(detail)}`);
}
async function shot(page, name) {
  await page.screenshot({ path: path.join(OUT, name), fullPage: false });
  result.screenshots.push(name);
}
async function openReq(page, token, personId) {
  await page.route(/http:\/\/(192\.168\.254\.246|localhost|127\.0\.0\.1):8100\/.*/, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }),
  );
  await page.addInitScript(({ token, personId }) => {
    localStorage.setItem('vega_token', token);
    localStorage.setItem('vega_me', String(personId));
    localStorage.setItem('vega_admin', '1');
    localStorage.setItem('vega_user', 'admin');
  }, { token, personId });
  await page.goto(`${BASE}/reqs/${REQ_ID}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.rc-shell', { timeout: 20000 });
  await page.getByText('方案快照').first().waitFor({ timeout: 15000 });
  await page.waitForTimeout(1000);
}
async function openDrawer(page) {
  // 默认预览停在需求文档；点方案快照 v2 切到方案预览，评审结论卡片与「查看完整报告」才出现
  if ((await page.locator('.rc-plan-review').count()) === 0) {
    await page.locator('.rc-file', { hasText: 'v2' }).first().click();
    await page.locator('.rc-plan-review').waitFor({ timeout: 8000 });
  }
  await page.getByRole('button', { name: /查看完整报告/ }).first().click();
  await page.locator('.rc-review').first().waitFor({ timeout: 10000 });
}

(async () => {
  const browser = await chromium.launch({
    ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {}),
    headless: true,
    args: ['--no-sandbox'],
  });
  let pageRef;
  try {
    const login = await api('/api/auth/login', { method: 'POST', body: { username: ADMIN_USER, password: ADMIN_PASS } });
    must(login.status === 200, `login failed: ${JSON.stringify(login)}`);
    const token = login.data.token;
    const me = login.data.person_id;

    const before = (await api(`/api/requirements/${REQ_ID}/plan/reviews`, { token })).data;
    const byStatus = (s) => before.filter((r) => r.status === s);
    const cancelled = byStatus('cancelled')[0];
    const running = byStatus('running')[0];
    const donePreview = before.find((r) => r.status === 'done' && r.plan_version_id === 43) || byStatus('done')[0];
    must(cancelled && running && donePreview, `unexpected reviews: ${JSON.stringify(before.map((r) => ({ id: r.id, status: r.status })))}`);
    result.api.before = before.map((r) => ({ id: r.id, status: r.status, plan_version_id: r.plan_version_id }));

    // 运行中评审调删除接口：400，评审仍在
    const delRunning = await api(`/api/requirements/${REQ_ID}/plan/reviews/${running.id}`, { method: 'DELETE', token });
    check('运行中评审删除接口返回 400 且提示先停止', delRunning.status === 400 && /评审进行中/.test(delRunning.data.detail || ''), delRunning);
    const afterReject = (await api(`/api/requirements/${REQ_ID}/plan/reviews`, { token })).data;
    check('运行中评审仍存在', afterReject.some((r) => r.id === running.id), afterReject.map((r) => r.id));

    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
    pageRef = page;
    const consoleErrors = [];
    const httpErrors = [];
    const deleteResponses = [];
    page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
    page.on('response', (r) => { if (r.status() >= 400) httpErrors.push(`${r.status()} ${new URL(r.url()).pathname}`); });
    page.on('response', async (r) => {
      if (r.request().method() === 'DELETE') {
        let body = '';
        try { body = await r.text(); } catch {}
        deleteResponses.push({ url: r.url().replace(BASE, ''), status: r.status(), body });
      }
    });

    await openReq(page, token, me);
    await shot(page, '00-req35-page.png');
    await openDrawer(page);
    await page.waitForTimeout(500);

    const item = (id) => page.locator(`.rc-review[data-review-id="${id}"]`).first();
    const itemCancelled = item(cancelled.id);
    const itemRunning = item(running.id);
    const itemDonePreview = item(donePreview.id);
    await itemCancelled.waitFor({ timeout: 8000 });
    await itemRunning.waitFor({ timeout: 8000 });
    await itemDonePreview.waitFor({ timeout: 8000 });

    // 运行中：有停止按钮、没有删除按钮；其它非运行中：有删除按钮（并保留重试/折叠等 #138 功能）
    check('运行中评审有停止按钮', await itemRunning.getByRole('button', { name: '停止评审' }).isVisible(), null);
    check('运行中评审没有删除按钮', (await itemRunning.getByRole('button', { name: '删除评审' }).count()) === 0, null);
    check('已取消评审有删除按钮与重试按钮', await itemCancelled.getByRole('button', { name: '删除评审' }).isVisible() && await itemCancelled.getByRole('button', { name: '重试评审' }).isVisible(), null);
    check('已完成评审有删除按钮', await itemDonePreview.getByRole('button', { name: '删除评审' }).isVisible(), null);
    // 折叠按钮仍可用（#138 功能不回归）
    check('折叠前已取消评审显示无报告占位', await itemCancelled.locator('.muted.text-xs').first().isVisible(), null);
    await itemCancelled.locator('.rc-review-toggle').click();
    await page.waitForTimeout(200);
    check('折叠后报告/详情隐藏', !(await itemCancelled.locator('.muted.text-xs').first().isVisible().catch(() => false)), null);
    await itemCancelled.locator('.rc-review-toggle').click();
    await itemCancelled.locator('.muted.text-xs').first().waitFor({ timeout: 5000 });
    await shot(page, '01-drawer-before-delete.png');

    // 第二个标签页：验证删除后 SSE 同步移除
    const page2 = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
    await openReq(page2, token, me);
    await openDrawer(page2);
    await page2.locator(`.rc-review[data-review-id="${cancelled.id}"]`).waitFor({ timeout: 8000 });

    // 删除已取消评审：二次确认
    await itemCancelled.getByRole('button', { name: '删除评审' }).click();
    await page.getByText('删除这条评审记录？').waitFor({ timeout: 5000 });
    await shot(page, '02-confirm-delete.png');
    await page.getByRole('button', { name: '删除', exact: true }).click();
    await itemCancelled.waitFor({ state: 'detached', timeout: 8000 });
    await page.waitForTimeout(400);
    const delResp1 = deleteResponses.find((r) => r.url.endsWith(`/plan/reviews/${cancelled.id}`));
    check('删除已取消评审接口返回 200', delResp1 && delResp1.status === 200 && /"ok":true/.test(delResp1.body.replace(/\s/g, '')), delResp1);
    check('抽屉中已取消评审行消失', (await page.locator(`.rc-review[data-review-id="${cancelled.id}"]`).count()) === 0, null);
    const afterDelete1 = (await api(`/api/requirements/${REQ_ID}/plan/reviews`, { token })).data;
    check('接口列表中已取消评审消失', !afterDelete1.some((r) => r.id === cancelled.id), afterDelete1.map((r) => r.id));
    check('其它评审仍在（运行中/已完成）', afterDelete1.some((r) => r.id === running.id) && afterDelete1.some((r) => r.id === donePreview.id), afterDelete1.map((r) => r.id));
    await shot(page, '03-after-delete-cancelled.png');

    // SSE 同步：第二个标签页无需刷新即移除
    await page2.locator(`.rc-review[data-review-id="${cancelled.id}"]`).waitFor({ state: 'detached', timeout: 8000 });
    check('另一标签页通过 SSE 同步移除已删评审', (await page2.locator(`.rc-review[data-review-id="${cancelled.id}"]`).count()) === 0, null);
    await page2.close();

    // 删除方案版本预览卡片对应的评审结论（donePreview）：预览卡片应回退刷新，不再显示已删评审结论
    const previewBefore = await page.locator('.rc-plan-review').innerText();
    await itemDonePreview.getByRole('button', { name: '删除评审' }).click();
    await page.getByText('删除这条评审记录？').waitFor({ timeout: 5000 });
    await page.getByRole('button', { name: '删除', exact: true }).click();
    await itemDonePreview.waitFor({ state: 'detached', timeout: 8000 });
    await page.waitForTimeout(600);
    const afterDelete2 = (await api(`/api/requirements/${REQ_ID}/plan/reviews`, { token })).data;
    check('预览评审删除后接口列表已移除', !afterDelete2.some((r) => r.id === donePreview.id), afterDelete2.map((r) => r.id));
    const previewAfter = await page.locator('.rc-plan-review').innerText();
    result.ui.previewBefore = previewBefore.replace(/\s+/g, ' ');
    result.ui.previewAfter = previewAfter.replace(/\s+/g, ' ');
    check('预览卡片不再显示已删除评审的通过结论', !/评审通过，可定稿/.test(previewAfter), result.ui.previewAfter);
    check('预览卡片已回退到其余最新评审', /运行中|排队中|评审进行中|评审中|无评审/.test(previewAfter), result.ui.previewAfter);
    await shot(page, '04-after-delete-preview-review.png');

    // 抽屉里运行中评审仍无删除按钮
    check('删除后运行中评审仍在且无删除按钮', await itemRunning.isVisible() && (await itemRunning.getByRole('button', { name: '删除评审' }).count()) === 0, null);

    // 重复删除同一评审 → 404（前端捕获并 toast，不崩）
    const again = await api(`/api/requirements/${REQ_ID}/plan/reviews/${cancelled.id}`, { method: 'DELETE', token });
    check('重复删除返回 404', again.status === 404, again);

    result.ui = {
      ...result.ui,
      deleteResponses,
      consoleErrors: [...consoleErrors],
      httpErrors: [...httpErrors],
    };
    const unexpectedHttp = httpErrors.filter((x) => !x.endsWith('/tests'));
    check('无意外失败请求（除既有 /tests 探测）', unexpectedHttp.length === 0, httpErrors);
    const unexpectedConsole = consoleErrors.filter((t) => !t.includes('Failed to load resource'));
    check('无其他浏览器 console error', unexpectedConsole.length === 0, unexpectedConsole);

    fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify({ ok: true, checks: result.checks.length, screenshots: result.screenshots, reqId: REQ_ID, finalReviews: afterDelete2.map((r) => ({ id: r.id, status: r.status })) }, null, 2));
  } catch (e) {
    try { if (pageRef) await shot(pageRef, '99-failure.png'); } catch {}
    throw e;
  } finally {
    await browser.close();
  }
})().catch((e) => {
  result.error = String(e && e.stack || e);
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(result, null, 2));
  console.error(result.error);
  process.exit(1);
});
