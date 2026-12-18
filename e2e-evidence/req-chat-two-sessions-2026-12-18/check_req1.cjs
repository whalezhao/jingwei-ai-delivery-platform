// 复验定稿态 req 1：需求/方案两个只读会话可切换、无输入框、全屏按钮位置与全屏切换
const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = 'http://127.0.0.1:8180';
const OUT = __dirname;
const EXE =
  '/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';

let tok = fs.readFileSync('/tmp/vega_tok', 'utf8').trim();
if (tok.startsWith('{')) tok = JSON.parse(tok).token || JSON.parse(tok).access_token;
const authInit = `(() => { try { if (location.origin === '${BASE}') { localStorage.setItem('vega_token', ${JSON.stringify(tok)}); localStorage.setItem('vega_admin','1'); localStorage.setItem('vega_me','1'); localStorage.setItem('vega_user','admin'); } } catch(e) {} })();`;

(async () => {
  const browser = await chromium.launch({ executablePath: EXE, args: ['--no-proxy-server'] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
  await ctx.addInitScript(authInit);
  const page = await ctx.newPage();
  await page.goto(BASE + '/reqs/1', { waitUntil: 'load' });
  await page.waitForSelector('.rc-readonly-banner', { timeout: 15000 });
  await page.waitForTimeout(1200);

  const snap = async (label) => {
    const info = await page.evaluate(() => {
      const tabs = [...document.querySelectorAll('.rc-mode-seg button')].map((b) => ({
        text: b.textContent.trim(),
        on: b.classList.contains('on'),
        disabled: b.disabled,
      }));
      const msgs = [...document.querySelectorAll('.rc-msgs .rc-msg')];
      const previewHead = document.querySelector('.rc-preview-head');
      const fullBtn = document.querySelector('.rc-preview-full');
      const inHead = !!(previewHead && fullBtn && previewHead.contains(fullBtn));
      const hb = previewHead?.getBoundingClientRect();
      const fb = fullBtn?.getBoundingClientRect();
      return {
        url: location.pathname,
        tabs,
        msgCount: msgs.length,
        firstMsg: msgs[0]?.textContent.slice(0, 40) || '',
        lastMsg: msgs[msgs.length - 1]?.textContent.slice(0, 40) || '',
        composer: document.querySelectorAll('.rc-composer').length,
        textarea: document.querySelectorAll('.rc-main textarea').length,
        readonlyBanner: document.querySelector('.rc-readonly-banner')?.innerText.replace(/\n/g, ' | '),
        fullscreenBtn: fullBtn
          ? {
              inHead,
              text: fullBtn.title,
              topDelta: Math.round(fb.top - hb.top),
              rightDelta: Math.round(hb.right - fb.right),
            }
          : null,
        previewFull: !!document.querySelector('.rc-preview.full'),
        modeDivider: document.querySelectorAll('.rc-mode-divider').length,
      };
    });
    console.log(label, JSON.stringify(info));
    return info;
  };

  console.log('default(plan):');
  await snap('req1');
  await page.screenshot({ path: path.join(OUT, '8180-req1-finalized-plan-tab.png') });

  // 切到需求讨论 tab
  await page.locator('.rc-mode-seg button', { hasText: '需求讨论' }).click();
  await page.waitForTimeout(1000);
  await snap('req1-requirement');
  await page.screenshot({ path: path.join(OUT, '8180-req1-finalized-requirement-tab.png') });

  // 切回方案讨论 tab
  await page.locator('.rc-mode-seg button', { hasText: '方案讨论' }).click();
  await page.waitForTimeout(1000);
  await snap('req1-plan-again');

  // 全屏按钮：点击进入全屏，再按 Esc 退出
  await page.locator('.rc-preview-full').click();
  await page.waitForTimeout(600);
  await snap('req1-fullscreen');
  await page.screenshot({ path: path.join(OUT, '8180-req1-fullscreen.png') });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(400);
  await snap('req1-after-escape');

  await browser.close();
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
