// 真 e2e：隔离本地 compose 栈（db + api + web），真实页面 + 真实后端 + runner HTTP 回调。
// 运行：E2E_BASE=http://127.0.0.1:8380 node e2e-evidence/plan-review-blocker-consistency-2026-12-23/verify.cjs
const { chromium } = require(process.env.PLAYWRIGHT_PATH || '/tmp/pwtest/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:8380';
const OUT = process.env.E2E_OUT || __dirname;
const CHROME =
  process.env.CHROME_PATH || '/home/ai/.cache/ms-playwright/chromium-1148/chrome-linux/chrome';
const ADMIN_USER = process.env.E2E_ADMIN_USER || 'admin';
const ADMIN_PASS = process.env.E2E_ADMIN_PASS || 'admin-pass';
const SYSTEM_ID = Number(process.env.E2E_SYSTEM_ID || 1);

const result = { base: BASE, startedAt: new Date().toISOString(), api: {}, ui: {}, checks: [] };

function must(cond, msg) {
  if (!cond) throw new Error(msg);
}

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
  try {
    data = JSON.parse(text);
  } catch {
    data = text;
  }
  return { status: res.status, data };
}

const PLAN_PASS = `## 实现方案

### 改动
- 调整方案评审摘要的阻塞项判定口径。`;

const PLAN_BLOCKERS = `## 实现方案

### 改动
- 需要确认跨仓接口契约与历史数据兼容策略。`;

const PASS_REPORT = `# 轻量评审报告

## 阻塞项
无

## 建议
- 接口字段命名建议统一为 snake_case
- 建议补充边界条件测试`;

const BLOCKER_REPORT = `# 轻量评审报告

## 阻塞项
- **位置**：方案 3.2 数据迁移
  - **问题**：缺少历史数据回填方案
  - **为什么**：老数据缺字段会导致查询报错
  - **怎么改**：补充一次性回填脚本与幂等校验

## 建议
- 接口字段命名建议统一为 snake_case
- 建议补充边界条件测试`;

async function heartbeat(runner) {
  const res = await api('/api/runner/heartbeat', { method: 'POST', token: runner });
  must(res.status === 200, `runner heartbeat failed: ${JSON.stringify(res)}`);
}

async function completeLightReview(runner, reportMd) {
  await heartbeat(runner);
  const next = await api('/api/runner/next?wait=2', { token: runner });
  const task = next.data && next.data.task;
  must(task && task.type === 'egm_review', `expected egm_review, got ${JSON.stringify(next.data)}`);
  must(task.payload && task.payload.review_mode === 'light', `expected light review: ${JSON.stringify(task.payload)}`);
  // 不传 findings：让后端真实解析 report_md 的 `## 阻塞项` 一节（与历史/兜底链路一致）
  const res = await api(`/api/runner/tasks/${task.id}/result`, {
    method: 'POST',
    token: runner,
    body: { status: 'done', data: { status: 'reviewed', report_md: reportMd } },
  });
  must(res.status === 200, `review result failed: ${JSON.stringify(res)}`);
  return { task_id: task.id, payload_review_mode: task.payload.review_mode, result: res.data };
}

async function openReq(page, reqId, token, personId) {
  if (!page.__qaRouted) {
    page.__qaRouted = true;
    await page.route(/http:\/\/(192\.168\.254\.246|localhost):8100\/.*/, (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }),
    );
  }
  await page.addInitScript(
    ({ token, personId }) => {
      localStorage.setItem('vega_token', token);
      localStorage.setItem('vega_me', String(personId));
      localStorage.setItem('vega_admin', '1');
      localStorage.setItem('vega_user', 'admin');
    },
    { token, personId },
  );
  await page.goto(`${BASE}/reqs/${reqId}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.rc-shell', { timeout: 20000 });
  await page.waitForTimeout(1000);
  const file = page.locator('.rc-file', { hasText: '方案快照' }).first();
  await file.waitFor({ timeout: 15000 });
  await file.click();
  await page.getByText('方案评审结论').waitFor({ timeout: 10000 });
  await page.waitForTimeout(400);
}

async function openEgmMenuAndClick(page, label) {
  const trigger = page.locator('button.rc-tool-btn', { hasText: 'EGM' }).last();
  await trigger.waitFor({ timeout: 10000 });
  await trigger.hover();
  const item = page.getByRole('button', { name: label }).last();
  await item.waitFor({ timeout: 5000 });
  await item.click();
}

async function shot(page, name) {
  const file = path.join(OUT, name);
  await page.screenshot({ path: file, fullPage: false });
  return name;
}

async function runScenario({ browser, token, personId, runnerToken, title, planContent, reportMd, expectBlockers }) {
  const created = await api('/api/requirements', {
    method: 'POST',
    token,
    body: { system_id: SYSTEM_ID, title, description: `e2e 方案评审摘要一致性：${title}`, req_type: 'bug' },
  });
  must(created.status === 200, `create requirement failed: ${JSON.stringify(created)}`);
  const reqId = created.data.id;
  must((await api(`/api/requirements/${reqId}/claim`, { method: 'POST', token })).status === 200, 'claim failed');
  const ver = await api(`/api/requirements/${reqId}/plan-versions`, {
    method: 'POST',
    token,
    body: { content: planContent },
  });
  must(ver.status === 200, `create plan version failed: ${JSON.stringify(ver)}`);

  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const consoleErrors = [];
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push(m.text());
  });
  await openReq(page, reqId, token, personId);
  await heartbeat(runnerToken);
  await openEgmMenuAndClick(page, '发起轻量评审');
  await page.waitForTimeout(1000);

  const reviewsRunning = await api(`/api/requirements/${reqId}/plan/reviews`, { token });
  must(
    reviewsRunning.data.some((r) => r.status === 'running' && r.mode === 'light'),
    `light review running row missing: ${JSON.stringify(reviewsRunning.data)}`,
  );
  const runnerDone = await completeLightReview(runnerToken, reportMd);

  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.rc-shell', { timeout: 20000 });
  await page.waitForTimeout(1000);
  const file = page.locator('.rc-file', { hasText: '方案快照' }).first();
  await file.waitFor({ timeout: 15000 });
  await file.click();
  await page.getByText('方案评审结论').waitFor({ timeout: 10000 });
  await page.waitForTimeout(500);

  const card = page.locator('.rc-plan-review').first();
  const cardText = (await card.innerText()).trim();
  const blockerTitleCount = await card.locator('.rc-plan-review-blockers-title').count();
  const passedHintCount = await card.getByText('评审通过，可定稿并进入任务池').count();
  const reportHintCount = await card.getByText('报告包含阻塞项，请查看完整报告').count();

  const summaryShot = await shot(page, `${expectBlockers ? 'blockers' : 'pass'}-summary.png`);

  await card.getByRole('button', { name: '查看完整报告' }).click();
  const drawer = page.locator('.rc-review').first();
  await drawer.waitFor({ timeout: 10000 });
  await page.waitForTimeout(400);
  const drawerText = (await drawer.innerText()).trim();
  const reportBodyText = (await drawer.locator('.md-body').innerText()).trim();
  const reportShot = await shot(page, `${expectBlockers ? 'blockers' : 'pass'}-report.png`);

  const reviews = await api(`/api/requirements/${reqId}/plan/reviews`, { token });
  const review = reviews.data.find((r) => r.status === 'done');
  must(review, `done review missing: ${JSON.stringify(reviews.data)}`);

  const expectations = {
    api_blockers: review.blockers,
    api_findings: review.findings,
    api_report_md: review.report_md,
    card_text: cardText,
    drawer_text: drawerText,
    report_body_text: reportBodyText,
    blocker_title_count: blockerTitleCount,
    passed_hint_count: passedHintCount,
    report_hint_count: reportHintCount,
    console_errors: [...consoleErrors],
    summary_screenshot: summaryShot,
    report_screenshot: reportShot,
  };

  if (expectBlockers) {
    must(review.blockers === 1, `expected 1 blocker, got ${review.blockers}`);
    must(review.findings.length === 1, `expected 1 finding, got ${JSON.stringify(review.findings)}`);
    must(blockerTitleCount === 1, 'summary should render blocker title block');
    must(cardText.includes('阻塞项'), 'summary should show blockers title');
    must(cardText.includes('缺少历史数据回填方案'), 'summary should list blocker title');
    must(!cardText.includes('接口字段命名建议统一'), 'summary must not list suggestions as blockers');
    must(passedHintCount === 0, 'summary must not show passed hint when blockers exist');
    must(reportHintCount === 0, 'summary should list concrete titles instead of generic report hint');
    must(drawerText.includes('缺少历史数据回填方案'), 'full report should show same blocker');
    must(drawerText.includes('接口字段命名建议统一'), 'full report keeps suggestions separate');
  } else {
    must(review.blockers === 0, `expected 0 blockers, got ${review.blockers}`);
    must((review.findings || []).length === 0, `expected no findings, got ${JSON.stringify(review.findings)}`);
    must(blockerTitleCount === 0, 'summary must not render red blockers title');
    must(passedHintCount === 1, 'summary should show passed hint');
    must(reportHintCount === 0, 'summary must not claim report contains blockers');
    must(!cardText.includes('报告包含阻塞项'), 'summary must not show blocker hint');
    must(drawerText.includes('无'), 'full report should show 阻塞项：无');
    must(drawerText.includes('接口字段命名建议统一'), 'full report keeps suggestions');
  }
  await page.close();
  return { req_id: reqId, title, expectation: expectBlockers ? 'blockers' : 'pass', ...expectations, runnerDone };
}

(async () => {
  const browser = await chromium.launch({
    executablePath: CHROME,
    headless: true,
    args: ['--no-sandbox'],
  });
  try {
    const login = await api('/api/auth/login', {
      method: 'POST',
      body: { username: ADMIN_USER, password: ADMIN_PASS },
    });
    must(login.status === 200, `login failed: ${JSON.stringify(login)}`);
    const token = login.data.token;
    const personId = login.data.person_id;

    const node = await api('/api/runner-nodes', {
      method: 'POST',
      token,
      body: { name: `e2e-planfix-runner-${Date.now()}` },
    });
    must(node.status === 200, `create runner node failed: ${JSON.stringify(node)}`);
    const runnerToken = node.data.token;
    await heartbeat(runnerToken);
    result.api.setup = { runner_node_id: node.data.id, system_id: SYSTEM_ID };

    result.api.pass = await runScenario({
      browser,
      token,
      personId,
      runnerToken,
      title: '[E2E] 轻量评审报告无阻塞项（摘要不应报红）',
      planContent: PLAN_PASS,
      reportMd: PASS_REPORT,
      expectBlockers: false,
    });
    result.api.blockers = await runScenario({
      browser,
      token,
      personId,
      runnerToken,
      title: '[E2E] 轻量评审报告有阻塞项（摘要与报告一致）',
      planContent: PLAN_BLOCKERS,
      reportMd: BLOCKER_REPORT,
      expectBlockers: true,
    });

    result.ok = true;
    result.finishedAt = new Date().toISOString();
    fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result, null, 2));
  } catch (e) {
    result.ok = false;
    result.error = String(e && e.stack ? e.stack : e);
    result.finishedAt = new Date().toISOString();
    fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(result, null, 2));
    console.error(result.error);
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
