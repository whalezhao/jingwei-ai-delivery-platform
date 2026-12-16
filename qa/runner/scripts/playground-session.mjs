// 单次 Playground 会话进程：模型配置在进程启动前由控制服务写入环境变量，
// 这样每次切换系统/环境都会重新读取，不会用上一次的模型配置。
// 前序步骤的提示词由平台页面通过 postMessage 交给 Playground UI，
// 由 Playground 自己的 agent 执行（见 patch-playground.mjs）。
import { chromium } from 'playwright';
import { PlaywrightAgent } from '@midscene/web/playwright/agent';
import { playgroundForAgentFactory } from '@midscene/playground';

// 模型请求直连：宿主机/容器注入的 HTTP_PROXY 可能指向没运行的本地代理，
// openai SDK 会走它导致 ECONNREFUSED。被测页面的出口仍由 PLAYGROUND_PROXY 单独控制。
for (const key of [
  'HTTP_PROXY',
  'HTTPS_PROXY',
  'ALL_PROXY',
  'http_proxy',
  'https_proxy',
  'all_proxy',
]) {
  delete process.env[key];
}

const UI_PORT = Number(process.env.PLAYGROUND_UI_PORT || 5800);
const baseUrl = process.env.PLAYGROUND_BASE_URL || '';
const proxy = process.env.PLAYGROUND_PROXY || '';
process.env.MIDSCENE_PLAYGROUND_HOST =
  process.env.MIDSCENE_PLAYGROUND_HOST || '0.0.0.0';

let browser = null;
let launched = null;

// Playwright 的 proxy.server 不接受 URL 里的凭证，要拆成 username/password；
// 与执行器生成的 config 保持一致（socks5 带认证 Chromium 仍不支持，需用本地免认证端口）
function proxyConfig(raw) {
  if (!raw) return undefined;
  const url = new URL(raw);
  const auth = url.username
    ? {
        username: decodeURIComponent(url.username),
        password: decodeURIComponent(url.password),
      }
    : {};
  return { server: `${url.protocol}//${url.host}`, ...auth };
}

function emit(event) {
  process.stdout.write(`${JSON.stringify(event)}\n`);
}

function errorMessage(error) {
  if (!error) return '';
  if (typeof error === 'string') return error;
  return String(error.message || error.cause?.message || error);
}

async function shutdown() {
  await launched?.close().catch(() => {});
  await browser?.close().catch(() => {});
  process.exit(0);
}

process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);

try {
  browser = await chromium.launch({
    headless: process.env.HEADLESS !== 'false',
    // Playwright headless 默认 --hide-scrollbars，调试截图会和人工看到的不一致
    ignoreDefaultArgs: ['--hide-scrollbars'],
    args: ['--no-sandbox', '--disable-dev-shm-usage'],
    proxy: proxyConfig(proxy),
  });
  // 与被测系统的内网自签证书共存：调试和正式执行用同一套证书策略
  // 环境开了登录会话保持时，API 会把登录用例产出的 storageState 落在这里，
  // 调试浏览器一开始就是登录态（内容随请求传来，不依赖宿主机路径共享）。
  const storageState = process.env.PLAYGROUND_STORAGE_STATE;
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    ...(storageState ? { storageState } : {}),
  });
  const page = await context.newPage();
  if (baseUrl) {
    await page
      .goto(baseUrl, { waitUntil: 'domcontentloaded', timeout: 30000 })
      .catch(() => {});
  }

  // 复用执行器的跨 run 缓存：同一项目里验证过的步骤第二次能命中
  const cacheDir = process.env.QA_CACHE_DIR;
  const makeAgent = () =>
    new PlaywrightAgent(
      page,
      cacheDir ? { cache: { id: 'default', cacheDir } } : undefined,
    );

  // 用工厂而不是单个实例：UI 里取消/重启任务会销毁 agent，需要能重新创建
  launched = await playgroundForAgentFactory(makeAgent).launch({
    port: UI_PORT,
    openBrowser: false,
    verbose: false,
    enableCors: false,
  });
  emit({ event: 'ready' });
} catch (error) {
  console.error('session failed:', error?.message ?? error);
  emit({ event: 'failed', message: errorMessage(error) });
  process.exit(1);
}