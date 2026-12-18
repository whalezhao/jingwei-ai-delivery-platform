// 在途（claimed）需求：需求会话与方案会话相互独立、切换无残留、按 mode 加载/连流
// 流程：新建临时需求 → 认领（未定稿：仅需求会话可写）→ 上传定稿文档（两段会话可切换，方案可写、需求只读）
const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const BASE = 'http://127.0.0.1:8180';
const OUT = __dirname;
const EXE =
  '/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';

let tok = fs.readFileSync('/tmp/vega_tok', 'utf8').trim();
if (tok.startsWith('{')) tok = JSON.parse(tok).token || JSON.parse(tok).access_token;
const authInit = `(() => { try { if (location.origin === '${BASE}') { localStorage.setItem('vega_token', ${JSON.stringify(tok)}); localStorage.setItem('vega_admin','1'); localStorage.setItem('vega_me','1'); localStorage.setItem('vega_user','admin'); } } catch(e) {} })();`;

const api = async (p, opts = {}) => {
  const headers = { Authorization: `Bearer ${tok}`, ...(opts.headers || {}) };
  if (opts.json) {
    headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(opts.json);
  }
  const r = await fetch(BASE + p, { ...opts, headers });
  const text = await r.text();
  if (!r.ok) throw new Error(`${opts.method || 'GET'} ${p} -> ${r.status} ${text}`);
  return text ? JSON.parse(text) : null;
};

const psql = (sql) =>
  execFileSync('docker', ['exec', 'vega-db-1', 'psql', '-U', 'vega', '-d', 'vega', '-v', 'ON_ERROR_STOP=1', '-c', sql], {
    encoding: 'utf8',
  });

const REQ_MARK = '【需求会话专属标记-ALPHA】';
const PLAN_MARK = '【方案会话专属标记-BETA】';

(async () => {
  let reqId = null;
  const browser = await chromium.launch({ executablePath: EXE, args: ['--no-proxy-server'] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
  await ctx.addInitScript(authInit);
  const page = await ctx.newPage();
  const streamReqs = [];
  page.on('request', (r) => {
    const u = r.url();
    if (u.includes('/plan/stream')) streamReqs.push(new URL(u).searchParams.get('mode'));
  });
  const msgReqs = [];
  page.on('request', (r) => {
    const u = r.url();
    if (u.includes('/plan/messages') && r.method() === 'GET') msgReqs.push(new URL(u).searchParams.get('mode'));
  });

  try {
    // 1. 新建并认领临时需求（未定稿）
    const created = await api('/api/requirements', {
      method: 'POST',
      json: { system_id: 140, title: '临时验证-需求方案双会话切换', description: 'e2e 临时数据，验证后删除' },
    });
    reqId = created.id;
    console.log('created req', reqId, created.code);
    await api(`/api/requirements/${reqId}/claim`, { method: 'POST' });
    psql(
      `insert into plan_message (requirement_id, role, content, mode, egm, created_at) values ` +
        `(${reqId}, 'user', '${REQ_MARK} 用户需求第一句', 'requirement', false, now() - interval '3 min'), ` +
        `(${reqId}, 'assistant', '${REQ_MARK} AI 需求回答第一句', 'requirement', false, now() - interval '2 min');`,
    );

    const snap = async (label) => {
      const info = await page.evaluate(() => {
        const tabs = [...document.querySelectorAll('.rc-mode-seg button')].map((b) => ({
          text: b.textContent.trim(),
          on: b.classList.contains('on'),
          disabled: b.disabled,
        }));
        const msgs = [...document.querySelectorAll('.rc-msgs .rc-msg')].map((m) => m.textContent);
        return {
          tabs,
          msgCount: msgs.length,
          hasReqMark: msgs.some((s) => s.includes('【需求会话专属标记-ALPHA】')),
          hasPlanMark: msgs.some((s) => s.includes('【方案会话专属标记-BETA】')),
          composer: document.querySelectorAll('.rc-composer').length,
          readonlyNote: document.querySelector('.rc-readonly-banner')?.innerText.trim() || '',
          firstMsg: msgs[0]?.slice(0, 50) || '',
        };
      });
      console.log(label, JSON.stringify(info));
      return info;
    };

    // 2. 未定稿：仅需求会话可写
    await page.goto(`${BASE}/reqs/${reqId}`, { waitUntil: 'load' });
    await page.waitForSelector('.rc-msgs .rc-msg', { timeout: 15000 });
    await page.waitForTimeout(800);
    await snap('A-claimed-unfinalized');
    await page.screenshot({ path: path.join(OUT, '8180-claimed-unfinalized-requirement-session.png') });

    // 3. 上传第一版文档（自动定稿），插入方案会话历史
    const fd = new FormData();
    fd.append('file', new Blob(['# 临时需求文档\n\n用于 e2e 双会话切换验证。\n'], { type: 'text/markdown' }), 'tmp-req.md');
    await api(`/api/requirements/${reqId}/docs`, { method: 'POST', body: fd });
    psql(
      `insert into plan_message (requirement_id, role, content, mode, egm, created_at) values ` +
        `(${reqId}, 'user', '${PLAN_MARK} 用户方案第一句', 'plan', false, now() - interval '1 min'), ` +
        `(${reqId}, 'assistant', '${PLAN_MARK} AI 方案回答第一句', 'plan', false, now());`,
    );

    // 4. 定稿后：默认方案会话（可写），可切回需求会话（只读）
    await page.reload({ waitUntil: 'load' });
    await page.waitForSelector('.rc-msgs .rc-msg', { timeout: 15000 });
    await page.waitForTimeout(800);
    await snap('B-finalized-default-plan');
    await page.screenshot({ path: path.join(OUT, '8180-claimed-plan-session-default.png') });

    await page.locator('.rc-mode-seg button', { hasText: '需求讨论' }).click();
    await page.waitForSelector('.rc-msgs .rc-msg', { timeout: 15000 });
    await page.waitForTimeout(800);
    await snap('C-switch-to-requirement');
    await page.screenshot({ path: path.join(OUT, '8180-claimed-switch-requirement-readonly.png') });

    await page.locator('.rc-mode-seg button', { hasText: '方案讨论' }).click();
    await page.waitForSelector('.rc-msgs .rc-msg', { timeout: 15000 });
    await page.waitForTimeout(800);
    await snap('D-switch-back-to-plan');
    await page.screenshot({ path: path.join(OUT, '8180-claimed-switch-back-plan.png') });

    // 5. 快速来回切换，检查无残留/无串台
    for (let i = 0; i < 3; i++) {
      await page.locator('.rc-mode-seg button', { hasText: '需求讨论' }).click();
      await page.waitForTimeout(60);
      await page.locator('.rc-mode-seg button', { hasText: '方案讨论' }).click();
      await page.waitForTimeout(60);
    }
    await page.waitForTimeout(1200);
    const final = await snap('E-rapid-toggle-final-plan');

    console.log('stream requests:', JSON.stringify(streamReqs));
    console.log('history GET requests:', JSON.stringify(msgReqs));

    const problems = [];
    if (!final.tabs[1].on || final.tabs[1].disabled) problems.push('最终应停在方案会话');
    if (!final.hasPlanMark || final.hasReqMark) problems.push('方案会话残留了需求会话内容或缺少方案内容');
    if (final.composer !== 1) problems.push('方案会话应有输入框');
    if (streamReqs.filter((m) => m === 'requirement').length === 0) problems.push('未按 requirement mode 连过流');
    if (streamReqs.filter((m) => m === 'plan').length === 0) problems.push('未按 plan mode 连过流');
    if (problems.length) {
      console.error('FAIL:', problems.join('; '));
      process.exitCode = 1;
    } else {
      console.log('PASS: 两个会话独立加载/切换无残留，SSE 按 mode 重连');
    }
  } finally {
    await browser.close();
    if (reqId) {
      try {
        await api(`/api/requirements/${reqId}`, { method: 'DELETE' });
        console.log('cleaned up req', reqId);
      } catch (e) {
        console.error('cleanup failed:', e.message);
        psql(`delete from plan_message where requirement_id=${reqId}; delete from requirement_doc where requirement_id=${reqId}; delete from requirement_system where requirement_id=${reqId}; delete from plan_version where requirement_id=${reqId}; delete from requirement where id=${reqId};`);
        console.log('cleaned up req via SQL', reqId);
      }
    }
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
