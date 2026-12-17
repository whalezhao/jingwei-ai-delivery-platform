// 截取 req 1 需求对话最新一轮：Skill/执行命令链路、PRD 变更内容、Word 批注。
const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = 'http://127.0.0.1:8180';
const OUT = '/Users/han/orca/workspaces/vega/barracuda/e2e-evidence/req-chat-docs-skills-2026-12-17';
const EXE = '/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const env = {};
for (const line of fs.readFileSync('/Users/han/orca/workspaces/vega/barracuda/.env', 'utf8').split('\n')) {
  const m = line.match(/^([A-Z0-9_]+)=(.*)$/); if (m) env[m[1]] = m[2].replace(/^['"]|['"]$/g, '');
}

let tok = fs.readFileSync('/tmp/vega_tok', 'utf8').trim();
if (tok.startsWith('{')) tok = JSON.parse(tok).token || JSON.parse(tok).access_token;
const authInit = `(() => { try { if (location.origin === '${BASE}') { localStorage.setItem('vega_token', ${JSON.stringify(tok)}); localStorage.setItem('vega_admin','1'); localStorage.setItem('vega_me','1'); localStorage.setItem('vega_user','admin'); } } catch(e) {} })();`;

(async () => {
  const browser = await chromium.launch({ executablePath: EXE, args: ['--no-proxy-server'] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN' });
  await ctx.addInitScript(authInit);
  const page = await ctx.newPage();
  await page.goto(BASE + '/reqs/1', { waitUntil: 'load' });
  await page.waitForTimeout(2500);
  if (page.url().includes('/login') || !(await page.locator('.rc-composer-input').count())) {
    await page.fill('input[autocomplete="username"]', env.VEGA_ADMIN_USERNAME || 'admin');
    await page.fill('input[autocomplete="current-password"]', env.VEGA_ADMIN_PASSWORD || '');
    await page.locator('button[type="submit"]').click();
    await page.waitForTimeout(2500);
    if (!page.url().endsWith('/reqs/1')) await page.goto(BASE + '/reqs/1', { waitUntil: 'load' });
    await page.waitForTimeout(1500);
  }
  console.log('url', page.url(), 'assistant msgs', await page.locator('.rc-msg.assistant').count());

  const msg = page.locator('.rc-msg.assistant').last();
  await msg.waitFor({ state: 'visible', timeout: 15000 });

  // 展开 Skill 与执行命令，显示 office_read 只读调用
  for (const title of ['Skill', '执行命令']) {
    const head = msg.locator('.tc-chain-head', { hasText: title }).first();
    if (await head.count()) {
      const expanded = await head.evaluate(el => el.parentElement?.className.includes('open') || el.getAttribute('aria-expanded') === 'true');
      if (!expanded) await head.click();
    }
  }
  await page.waitForTimeout(500);

  // 把消息顶部滚到可视区
  const scrollToTarget = async (pick) => {
    await page.evaluate((pickSrc) => {
      const pick = new Function('msg', `return (${pickSrc})(msg)`);
      const m = document.querySelector('.rc-msg.assistant');
      const scroller = document.querySelector('.rc-msgs');
      if (!m || !scroller) return;
      const nodes = [...document.querySelectorAll('.rc-msg.assistant')];
      const last = nodes[nodes.length - 1];
      const target = pick(last);
      if (!target) return;
      scroller.scrollTop += target.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 8;
    }, pick.toString());
    await page.waitForTimeout(400);
  };

  await scrollToTarget(function () { const nodes = [...document.querySelectorAll('.rc-msg.assistant')]; return nodes[nodes.length - 1]; });
  await page.screenshot({ path: path.join(OUT, '02-chain-office-read.png') });

  // 滚动到答案开头（需求变更）
  await scrollToTarget(function () {
    const m = [...document.querySelectorAll('.rc-msg.assistant')].pop();
    return [...m.querySelectorAll('h1, h2, h3, h4')].find(n => n.textContent.includes('需求变更'));
  });
  await page.screenshot({ path: path.join(OUT, '03-answer-prd.png') });

  // 滚动到 Word 批注
  await scrollToTarget(function () {
    const m = [...document.querySelectorAll('.rc-msg.assistant')].pop();
    return [...m.querySelectorAll('h1, h2, h3, h4')].find(n => n.textContent.includes('Word 批注') || n.textContent.includes('校验逻辑'));
  });
  await page.screenshot({ path: path.join(OUT, '04-answer-comments.png') });

  // 保存答案正文与状态摘要
  const answer = await msg.innerText();
  fs.writeFileSync(path.join(OUT, 'answer.txt'), answer);
  const status = await page.evaluate(() => {
    const t = document.body.innerText;
    const i = t.indexOf('执行器在线');
    const stop = !!document.querySelector('.rc-send.stop, .rc-stop');
    return { text: i >= 0 ? t.slice(i, i + 80) : '', stopVisible: stop, scroller: (() => { const s = document.querySelector('.rc-msgs'); return s ? { top: s.scrollTop, h: s.clientHeight, sh: s.scrollHeight } : null; })() };
  });
  fs.writeFileSync(path.join(OUT, 'page-status.txt'), JSON.stringify(status));
  await browser.close();
  console.log('captured');
})().catch(e => { console.error(e); process.exit(1); });
