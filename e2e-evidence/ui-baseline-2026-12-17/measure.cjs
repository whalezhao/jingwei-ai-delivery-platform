const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');
const tok = fs.readFileSync('/tmp/vega_tok', 'utf8').trim();
const BASE = 'http://127.0.0.1:8180';
const OUT = process.argv[2] || '/Users/han/github/vega/e2e-evidence/ui-baseline-2026-12-17';
const MODE = process.argv[3] || 'desktop';
const routes = JSON.parse(process.argv[4]);
const initScript = `(() => { try { if (location.origin === '${BASE}') { localStorage.setItem('vega_token', ${JSON.stringify(tok)}); localStorage.setItem('vega_admin','1'); localStorage.setItem('vega_me','1'); localStorage.setItem('vega_user','admin'); } } catch(e) {}
  window.__lcp = 0; window.__cls = 0;
  try { new PerformanceObserver(l => { for (const e of l.getEntries()) window.__lcp = Math.max(window.__lcp, e.startTime); }).observe({type:'largest-contentful-paint', buffered:true}); } catch(e) {}
  try { new PerformanceObserver(l => { for (const e of l.getEntries()) if (!e.hadRecentInput) window.__cls += e.value; }).observe({type:'layout-shift', buffered:true}); } catch(e) {}
})();`;
(async () => {
  const browser = await chromium.launch({ executablePath: '/Users/han/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell' });
  const results = [];
  for (const item of routes) {
    const { route, name } = item;
    const ctx = await browser.newContext({ viewport: MODE === 'mobile' ? {width:390,height:844} : {width:1440,height:900}, locale: 'zh-CN' });
    await ctx.addInitScript(initScript);
    const page = await ctx.newPage();
    const consoleErrors = [], pageErrors = [], failed = [], apis = [];
    page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text().slice(0,200)); });
    page.on('pageerror', e => pageErrors.push(String(e).slice(0,200)));
    page.on('response', async r => {
      const u = r.url();
      if (r.status() >= 400) failed.push({status: r.status(), url: u.replace(BASE,'').slice(0,120)});
      if (u.includes('/api/')) {
        let size = 0; try { const b = await r.body(); size = b.length; } catch(e) {}
        apis.push({url: u.replace(BASE,'').slice(0,100), status: r.status(), bytes: size, t: Math.round(r.request().timing().responseEnd || 0)});
      }
    });
    let t0 = Date.now();
    try { await page.goto(BASE + route, { waitUntil: 'load', timeout: 30000 }); } catch(e) { pageErrors.push('goto:' + String(e).slice(0,100)); }
    await page.waitForTimeout(2200);
    const m = await page.evaluate(() => {
      const nav = performance.getEntriesByType('navigation')[0] || {};
      const res = performance.getEntriesByType('resource');
      const byType = {}; let total = 0;
      for (const r of res) { const k = (r.initiatorType||'other'); const s = r.transferSize||0; byType[k]=(byType[k]||0)+s; total += s; }
      const top = res.slice().sort((a,b)=>(b.transferSize||0)-(a.transferSize||0)).slice(0,5).map(r=>({u:(r.name||'').replace(location.origin,'').slice(0,70), kb:Math.round((r.transferSize||0)/1024), ms:Math.round(r.duration)}));
      const txt = document.body.innerText || '';
      const t = document.querySelector('table');
      let tbl = null;
      if (t) { let p=t.parentElement; while(p && p!==document.body){ const cs=getComputedStyle(p); if(cs.overflowX==='auto'||cs.overflowX==='scroll'){ tbl={tableW:Math.round(t.getBoundingClientRect().width), boxW:p.clientWidth}; break;} p=p.parentElement; } }
      return { route: location.pathname, ttfb: Math.round(nav.responseStart||0), dcl: Math.round(nav.domContentLoadedEventEnd||0), load: Math.round(nav.loadEventEnd||0),
        lcp: Math.round(window.__lcp||0), cls: +(window.__cls||0).toFixed(3), resCount: res.length, transferKB: Math.round(total/1024),
        byType: Object.fromEntries(Object.entries(byType).map(([k,v])=>[k,Math.round(v/1024)])), top, domNodes: document.getElementsByTagName('*').length,
        textLen: txt.length, hasError: /加载失败|出错了|Something went wrong|请求失败/.test(txt),
        scrollW: document.documentElement.scrollWidth, innerW: window.innerWidth, tbl,
        head: txt.replace(/\s+/g,' ').slice(0,100) };
    });
    const file = path.join(OUT, (MODE === 'mobile' ? 'm2-' : '') + name + '.png');
    await page.screenshot({ path: file, fullPage: false });
    results.push({ name, route, wallMs: Date.now() - t0, metrics: m, consoleErrors, pageErrors, failed, apiCount: apis.length, apiKB: Math.round(apis.reduce((a,x)=>a+x.bytes,0)/1024), apiUrls: apis.map(a=>a.status+' '+a.url.replace(/\?.*/,'')), slowestApis: apis.slice().sort((a,b)=>b.bytes-a.bytes).slice(0,3).map(a=>a.url.slice(0,50)+' '+Math.round(a.bytes/1024)+'KB') });
    console.log('done', name, m.dcl, m.load, m.lcp, m.transferKB, 'err' , failed.length, consoleErrors.length, pageErrors.length);
    await ctx.close();
  }
  await browser.close();
  fs.writeFileSync('/tmp/e2e_baseline_' + MODE + '.json', JSON.stringify(results, null, 1));
})();
