// 执行器侧地址探测：用无头浏览器打开被测地址，回报「能不能用」而不只是「通不通」。
// 用法：node scripts/probe-url.mjs <url> [proxy]
// 输出一行 JSON：{ ok, status, title, bodyLen, finalUrl, error }
import { chromium } from 'playwright';

const [url, proxyServer] = process.argv.slice(2);

// 代理地址可带凭证（socks5://user:****@host:port），Playwright 要拆成字段
const proxy = proxyServer
  ? (() => {
      const u = new URL(proxyServer);
      const auth = u.username
        ? {
            username: decodeURIComponent(u.username),
            password: decodeURIComponent(u.password),
          }
        : {};
      return { server: `${u.protocol}//${u.host}`, ...auth };
    })()
  : undefined;

const out = { ok: false, status: null, title: '', bodyLen: 0, finalUrl: url, error: null };
let browser;
try {
  browser = await chromium.launch({
    headless: true,
    args: ['--no-sandbox', '--disable-dev-shm-usage'],
  });
  const context = await browser.newContext({
    proxy,
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 720 },
  });
  const page = await context.newPage();
  // 内网门户首屏可能要十几秒（见过 35MB 的前端包）。经 VPN 代理时浏览器等待
  // 全部子资源（图片/字体）容易偶发超时，探活只关心主文档能不能打开。
  const response = await page.goto(url, {
    waitUntil: 'domcontentloaded',
    timeout: 30000,
  });
  // 给 SPA 一点时间把首屏渲染出来，否则会把「正在加载」误判成可用。
  // 正文一出现就继续；比固定等 1 秒更稳，也不会因为慢页面直接记失败。
  await page
    .waitForFunction(
      () => (document.body?.innerText ?? '').trim().length > 0,
      { timeout: 10000 },
    )
    .catch(() => {});
  out.status = response ? response.status() : null;
  // 日志页/登录页会在探测过程中自己跳转，取值和读标题都可能被打断；
  // 这种中断不代表「打不开」，按空值处理即可。
  out.title = await page.title().then((v) => v.slice(0, 300)).catch(() => '');
  out.bodyLen = await page
    .evaluate(() => (document.body?.innerText ?? '').trim().length)
    .catch(() => 0);
  out.finalUrl = page.url();
  out.ok = true;
} catch (err) {
  out.error = String(err?.message ?? err).slice(0, 380);
} finally {
  if (browser) await browser.close();
}
console.log(JSON.stringify(out));