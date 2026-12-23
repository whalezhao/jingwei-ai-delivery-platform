// 真页面 e2e：隔离本地 compose 栈（db + api + web，挂载当前分支源码与 web/dist）。
// 评审进度/停止/重试走真实 /api/requirements/*；runner 协议用假节点走同一组 /api/runner/* 接口。
// 运行：E2E_BASE=http://127.0.0.1:8290 E2E_SYSTEM_ID=1 E2E_DB_CONTAINER=vega-e2e-288-db-1 \
//       E2E_ADMIN_PASS=... node e2e-evidence/review-drawer-2026-12-23/verify.cjs
const { chromium } = require(process.env.PLAYWRIGHT_PATH || '/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:8290';
const OUT = process.env.E2E_OUT || __dirname;
const ADMIN_USER = process.env.E2E_ADMIN_USER || 'admin';
const ADMIN_PASS = process.env.E2E_ADMIN_PASS || 'admin-pass';
const SYSTEM_ID = Number(process.env.E2E_SYSTEM_ID || 1);
const DB_CONTAINER = process.env.E2E_DB_CONTAINER || 'vega-e2e-288-db-1';

const result = { base: BASE, startedAt: new Date().toISOString(), api: {}, ui: {}, checks: [], screenshots: [] };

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
function psql(sql) {
  return execFileSync('docker', ['exec', DB_CONTAINER, 'psql', '-U', 'vega', '-d', 'vega', '-qAtc', sql], { encoding: 'utf8' }).trim();
}
async function shot(page, name) {
  await page.screenshot({ path: path.join(OUT, name), fullPage: false });
  result.screenshots.push(name);
}
async function waitText(locator, text, timeout = 15000) {
  await locator.filter({ hasText: text }).first().waitFor({ timeout });
}
async function openReq(page, reqId, token, personId) {
  if (!page.__qaRouted) {
    page.__qaRouted = true;
    await page.route(/http:\/\/(192\.168\.254\.246|localhost|127\.0\.0\.1):8100\/.*/, (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }),
    );
  }
  await page.addInitScript(({ token, personId }) => {
    localStorage.setItem('vega_token', token);
    localStorage.setItem('vega_me', String(personId));
    localStorage.setItem('vega_admin', '1');
    localStorage.setItem('vega_user', 'admin');
  }, { token, personId });
  await page.goto(`${BASE}/reqs/${reqId}`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.rc-shell', { timeout: 20000 });
  await page.waitForTimeout(1200);
}
async function runnerHeartbeat(runner) {
  const r = await api('/api/runner/heartbeat', { method: 'POST', token: runner });
  must(r.status === 200, `heartbeat failed: ${JSON.stringify(r)}`);
}
async function runnerNext(runner) {
  await runnerHeartbeat(runner);
  const next = await api('/api/runner/next?wait=2', { token: runner });
  const task = next.data && next.data.task;
  must(task, `no task from /next: ${JSON.stringify(next.data)}`);
  return task;
}
async function postReviewEvents(runner, taskId, events) {
  const r = await api(`/api/runner/tasks/${taskId}/events`, { method: 'POST', token: runner, body: { events } });
  must(r.status === 200, `post events failed: ${JSON.stringify(r)}`);
}

const PLAN_MD = `## 实现方案

### 目标
为方案评审抽屉增加主动停止、折叠、失败重试与真实进度展示。

### 改动点（按仓库）
- e2e/demo：前端评审抽屉与后端评审进度/停止接口。`;

const EVENTS = [
  { kind: 'thinking', text: '先读取方案快照，确认改动范围与验收点。' },
  {
    kind: 'tool_use', id: 'toolu_e2e_1', name: 'Read', parent: null,
    input: JSON.stringify({ file_path: 'e2e/demo/web/RequirementChat.tsx' }),
  },
  {
    kind: 'tool_result', tool_use_id: 'toolu_e2e_1', parent: null, is_error: false,
    content: '读取完成，发现评审抽屉缺少停止与重试入口。',
  },
  { kind: 'thinking', text: '对照后端 stop 接口检查幂等性与取消后的终态处理。' },
];

(async () => {
  const browser = await chromium.launch({
    ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {}),
    headless: true,
    args: ['--no-sandbox'],
  });
  let pageRef;
  try {
    // ---------- 准备：登录、假 runner、bug 方案版本 ----------
    const login = await api('/api/auth/login', { method: 'POST', body: { username: ADMIN_USER, password: ADMIN_PASS } });
    must(login.status === 200, `login failed: ${JSON.stringify(login)}`);
    const token = login.data.token;
    const me = login.data.person_id;

    const runner = await api('/api/runner-nodes', { method: 'POST', token, body: { name: `e2e-review-drawer-${Date.now()}` } });
    must(runner.status === 200, `create runner failed: ${JSON.stringify(runner)}`);
    const runnerToken = runner.data.token;
    await runnerHeartbeat(runnerToken);
    // 隔离 e2e 库：清掉上一次运行遗留的排队/运行中任务，保证 /next 领到本轮评审。
    psql("UPDATE runner_task SET status='cancelled', finished_at=now() WHERE status IN ('queued','claimed','running'); UPDATE plan_review SET status='cancelled' WHERE status='running';");

    const reqCreate = await api('/api/requirements', {
      method: 'POST', token,
      body: {
        system_id: SYSTEM_ID,
        title: '[E2E] 方案评审抽屉停止/折叠/重试与进度',
        description: '验证运行中进度、长时间无响应提示、主动停止、失败重试、报告与问题折叠',
        req_type: 'bug',
      },
    });
    must(reqCreate.status === 200, `create req failed: ${JSON.stringify(reqCreate)}`);
    const reqId = reqCreate.data.id;
    must((await api(`/api/requirements/${reqId}/claim`, { method: 'POST', token })).status === 200, 'claim failed');
    const version = await api(`/api/requirements/${reqId}/plan-versions`, { method: 'POST', token, body: { content: PLAN_MD } });
    must(version.status === 200, `plan version failed: ${JSON.stringify(version)}`);
    result.api.setup = { req_id: reqId, version_id: version.data.id, system_id: SYSTEM_ID, runner_node_id: runner.data.id };

    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
    pageRef = page;
    let reviewGetCount = 0;
    page.on('response', (r) => {
      if (r.url().endsWith('/plan/reviews') && r.request().method() === 'GET') reviewGetCount += 1;
    });
    result.ui.reviewGetCount = () => reviewGetCount;
    const consoleErrors = [];
    const httpErrors = [];
    page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
    page.on('response', (r) => { if (r.status() >= 400) httpErrors.push(`${r.status()} ${new URL(r.url()).pathname}`); });
    const postResponses = [];
    page.on('response', async (r) => {
      if ((r.url().includes('/plan/review') || r.url().includes('/cancel')) && r.request().method() === 'POST') {
        let body = '';
        try { body = await r.text(); } catch {}
        postResponses.push({ url: r.url(), status: r.status(), body });
      }
    });

    await openReq(page, reqId, token, me);
    await page.getByText('方案快照').first().waitFor({ timeout: 10000 });
    await shot(page, '00-plan-snapshot.png');

    // ---------- 1. 发起轻量评审 → runner 认领并回传事件 → 运行中进度 ----------
    await page.locator('button.rc-tool-btn', { hasText: 'EGM' }).last().hover();
    await page.getByRole('button', { name: '发起轻量评审' }).last().click();
    await page.waitForTimeout(1200);
    const createResp = postResponses.filter((r) => r.url.endsWith('/plan/review')).at(-1);
    check('发起评审返回 200', createResp && createResp.status === 200, createResp);

    let reviews = (await api(`/api/requirements/${reqId}/plan/reviews`, { token })).data;
    const r1 = reviews.find((r) => r.status === 'running' && r.mode === 'light');
    must(r1 && r1.runner_task_id, `running review missing: ${JSON.stringify(reviews)}`);
    result.api.review1Created = { id: r1.id, status: r1.status, progress: r1.progress };

    const task1 = await runnerNext(runnerToken);
    must(task1.type === 'egm_review' && task1.id === r1.runner_task_id, `unexpected task: ${JSON.stringify(task1)}`);
    await postReviewEvents(runnerToken, task1.id, EVENTS);
    await page.waitForTimeout(300);

    // 打开评审抽屉（预览卡「查看完整报告」）
    await page.getByRole('button', { name: /查看完整报告/ }).first().click();
    const item1 = page.locator(`.rc-review[data-review-id="${r1.id}"]`).first();
    await item1.waitFor({ timeout: 10000 });
    await waitText(item1, '评审进行中');
    await item1.locator('.rc-review-events li').first().waitFor({ timeout: 12000 });
    await waitText(item1.locator('.rc-review-progress'), '共 4 条事件');
    const progressText = (await item1.locator('.rc-review-progress').innerText()).replace(/\s+/g, ' ');
    const eventTexts = await item1.locator('.rc-review-events li').allInnerTexts();
    check('运行中显示阶段/已运行/最后活动/事件计数', /共 4 条事件/.test(progressText) && /1 次工具调用/.test(progressText) && /最后活动/.test(progressText), progressText);
    const r1Live = (await api(`/api/requirements/${reqId}/plan/reviews`, { token })).data.find((r) => r.id === r1.id);
    result.api.review1Live = { status: r1Live.status, progress: r1Live.progress };
    check('后端进度字段：events_count=4 tool_calls=1 phase=running', r1Live.progress.events_count === 4 && r1Live.progress.tool_calls === 1 && r1Live.progress.phase === 'running', r1Live.progress);
    const eventsApi = await api(`/api/requirements/${reqId}/plan/reviews/${r1.id}/events?limit=50`, { token });
    result.api.review1Events = eventsApi.data;
    check('事件接口返回 4 条摘要', eventsApi.status === 200 && eventsApi.data.events.length === 4, eventsApi.data && eventsApi.data.events && eventsApi.data.events.length);
    await shot(page, '01-running-progress.png');

    // ---------- 2. 折叠：整条评审详情收起/展开 + 实时进展区块折叠 ----------
    await item1.locator('.rc-review-toggle').click();
    await page.waitForTimeout(300);
    check('折叠后进度区隐藏', !(await item1.locator('.rc-review-progress').isVisible().catch(() => false)), null);
    await shot(page, '02-review-collapsed.png');
    await item1.locator('.rc-review-toggle').click();
    await item1.locator('.rc-review-progress').waitFor({ timeout: 5000 });
    const eventsToggle = item1.locator('.rc-review-section-toggle', { hasText: '实时进展' });
    await eventsToggle.click();
    await page.waitForTimeout(250);
    check('实时进展折叠后事件列表隐藏', !(await item1.locator('.rc-review-events').isVisible().catch(() => false)), null);
    await eventsToggle.click();
    await page.waitForTimeout(250);
    check('实时进展展开后事件列表可见', await item1.locator('.rc-review-events').isVisible(), null);

    // ---------- 3. 长时间无新事件 → stalled 提示 ----------
    psql(`UPDATE plan_event SET created_at = now() - interval '10 minutes' WHERE runner_task_id = ${task1.id}`);
    await runnerHeartbeat(runnerToken);
    await waitText(item1.locator('.rc-review-phase'), '长时间无响应', 15000);
    await item1.locator('.rc-review-stalled').waitFor({ timeout: 5000 });
    const stalledText = (await item1.locator('.rc-review-stalled').innerText()).replace(/\s+/g, ' ');
    const r1Stalled = (await api(`/api/requirements/${reqId}/plan/reviews`, { token })).data.find((r) => r.id === r1.id);
    result.api.review1Stalled = r1Stalled.progress;
    check('后端标记 stalled 且超时秒数 >= 590', r1Stalled.progress.stalled === true && r1Stalled.progress.stalled_for_seconds >= 590, r1Stalled.progress);
    check('stalled 提示含可停止/重试引导', /停止/.test(stalledText) && /重试/.test(stalledText), stalledText);
    await shot(page, '03-stalled-warning.png');

    // ---------- 4. 主动停止 → cancelled，任务 cancelled，幂等 ----------
    const stopBtn = item1.getByRole('button', { name: '停止评审' });
    await stopBtn.waitFor({ timeout: 5000 });
    await stopBtn.click();
    await page.waitForTimeout(1200);
    const stopResp = postResponses.filter((r) => r.url.includes(`/plan/reviews/${r1.id}/cancel`)).at(-1);
    check('停止接口返回 200', stopResp && stopResp.status === 200, stopResp);
    await waitText(item1, '已取消');
    await item1.getByRole('button', { name: '重试评审' }).waitFor({ timeout: 5000 });
    const r1Stopped = (await api(`/api/requirements/${reqId}/plan/reviews`, { token })).data.find((r) => r.id === r1.id);
    const task1State = await api(`/api/runner/tasks/${task1.id}/state`, { token: runnerToken });
    const stopAgain = await api(`/api/requirements/${reqId}/plan/reviews/${r1.id}/cancel`, { method: 'POST', token });
    result.api.review1Stopped = { review: r1Stopped, task_state: task1State.data, stop_again: stopAgain.data };
    check('停止后评审为 cancelled', r1Stopped.status === 'cancelled' && r1Stopped.progress.phase === 'cancelled', r1Stopped);
    check('runner 任务状态为 cancelled', task1State.data.status === 'cancelled', task1State.data);
    check('重复停止幂等返回 cancelled', stopAgain.status === 200 && stopAgain.data.status === 'cancelled', stopAgain);
    await shot(page, '04-stopped-cancelled.png');

    // ---------- 5. 重试评审 → 新评审 running ----------
    await item1.getByRole('button', { name: '重试评审' }).click();
    await page.waitForTimeout(1200);
    reviews = (await api(`/api/requirements/${reqId}/plan/reviews`, { token })).data;
    const r2 = reviews.find((r) => r.id !== r1.id && r.status === 'running');
    must(r2, `retry review missing: ${JSON.stringify(reviews)}`);
    check('重试为同一 plan_version 同一 mode 新评审', r2.plan_version_id === r1.plan_version_id && r2.mode === r1.mode && r2.id > r1.id, { old: r1.id, new: r2.id });
    const item2 = page.locator(`.rc-review[data-review-id="${r2.id}"]`).first();
    await item2.waitFor({ timeout: 8000 });
    await waitText(item2, '评审进行中');
    await shot(page, '05-retry-running.png');

    // ---------- 6. runner 返回 failed → 失败可重试 ----------
    const task2 = await runnerNext(runnerToken);
    must(task2.type === 'egm_review' && task2.id === r2.runner_task_id, `unexpected retry task: ${JSON.stringify(task2)}`);
    const failRes = await api(`/api/runner/tasks/${task2.id}/result`, {
      method: 'POST', token: runnerToken,
      body: { status: 'failed', error: '模型上游不可用（e2e）' },
    });
    must(failRes.status === 200, `fail result failed: ${JSON.stringify(failRes)}`);
    await waitText(item2, '失败', 15000);
    const r2Failed = (await api(`/api/requirements/${reqId}/plan/reviews`, { token })).data.find((r) => r.id === r2.id);
    result.api.review2Failed = { id: r2.id, status: r2Failed.status, progress: r2Failed.progress };
    check('runner 失败后评审 failed 且非 stalled', r2Failed.status === 'failed' && r2Failed.progress.stalled === false, r2Failed.progress);
    await item2.getByRole('button', { name: '重试评审' }).waitFor({ timeout: 5000 });
    await shot(page, '06-failed-retryable.png');

    // ---------- 7. 对失败评审点重试 → 新评审 running；同时旧失败评审的重试按钮禁用 ----------
    await item2.getByRole('button', { name: '重试评审' }).click();
    await page.waitForTimeout(1200);
    reviews = (await api(`/api/requirements/${reqId}/plan/reviews`, { token })).data;
    const r3 = reviews.find((r) => r.id !== r1.id && r.id !== r2.id && r.status === 'running');
    must(r3, `second retry review missing: ${JSON.stringify(reviews)}`);
    const item3 = page.locator(`.rc-review[data-review-id="${r3.id}"]`).first();
    await item3.waitFor({ timeout: 8000 });
    await waitText(item3, '评审进行中');
    const retryBtnOnFailed = item2.getByRole('button', { name: '重试评审' });
    await page.waitForTimeout(300);
    const disabled = await retryBtnOnFailed.isDisabled();
    check('同版本已有 running 时旧评审重试按钮禁用', disabled === true && /评审/.test(await retryBtnOnFailed.getAttribute('title') || ''), { disabled, title: await retryBtnOnFailed.getAttribute('title') });
    await shot(page, '07-retry-while-running-disabled.png');

    // ---------- 8. 完成评审（带问题列表与报告）→ 折叠报告/问题列表 ----------
    const task3 = await runnerNext(runnerToken);
    must(task3.type === 'egm_review' && task3.id === r3.runner_task_id, `unexpected task3: ${JSON.stringify(task3)}`);
    await postReviewEvents(runnerToken, task3.id, [
      { kind: 'thinking', text: '汇总评审结论与问题列表。' },
      { kind: 'tool_use', id: 'toolu_e2e_2', name: 'Read', parent: null, input: JSON.stringify({ file_path: 'e2e/demo/README.md' }) },
    ]);
    const REPORT_MD = `# 方案评审报告\n\n## 结论\n\n方案可实施，无阻塞项。\n\n### 补充停止后的状态刷新测试 - Severity: Major\n\n* **Affected Scope:** e2e/demo web 评审抽屉\n* **Discrepancy Description:** 停止后应立刻刷新抽屉与预览卡，并可再次发起评审。\n* **Rationale & Recommendation:** 增加停止后的状态刷新测试。\n\n### 事件列表限制条数 - Severity: Nit\n\n* **Affected Scope:** e2e/demo 评审事件接口\n* **Discrepancy Description:** 轮询只拉最近 50 条，避免长评审页面卡顿。\n* **Rationale & Recommendation:** 保持 limit=50 并允许调整。\n`;
    const doneRes = await api(`/api/runner/tasks/${task3.id}/result`, {
      method: 'POST', token: runnerToken,
      body: {
        status: 'done',
        data: {
          status: 'reviewed',
          report_md: REPORT_MD,
        },
      },
    });
    must(doneRes.status === 200, `done result failed: ${JSON.stringify(doneRes)}`);
    await waitText(item3, '已完成', 15000);
    const r3Done = (await api(`/api/requirements/${reqId}/plan/reviews`, { token })).data.find((r) => r.id === r3.id);
    result.api.review3Done = { id: r3.id, status: r3Done.status, blockers: r3Done.blockers, progress: r3Done.progress };
    check('完成评审 status=done，progress.phase=done', r3Done.status === 'done' && r3Done.progress.phase === 'done' && r3Done.blockers === 0, r3Done.progress);

    // 报告默认展开
    await item3.locator('.md-body').first().waitFor({ timeout: 8000 });
    check('完成评审默认展示报告正文', (await item3.locator('.md-body').first().innerText()).includes('方案可实施'), null);
    // 问题列表折叠 → 展开
    const findingsToggle = item3.locator('.rc-review-section-toggle', { hasText: '问题列表' });
    await findingsToggle.waitFor({ timeout: 5000 });
    check('问题列表默认折叠', !(await item3.locator('.rc-review-findings').isVisible().catch(() => false)), null);
    await findingsToggle.click();
    await item3.locator('.rc-review-findings').waitFor({ timeout: 5000 });
    check('问题列表展开显示条目', (await item3.locator('.rc-review-findings').innerText()).includes('补充停止后的状态刷新测试'), null);
    await shot(page, '08-done-findings-expanded.png');
    // 报告折叠 → 展开
    const reportToggle = item3.locator('.rc-review-section-toggle', { hasText: '评审报告' });
    await reportToggle.click();
    await page.waitForTimeout(250);
    check('评审报告折叠后正文隐藏', !(await item3.locator('.md-body').isVisible().catch(() => false)), null);
    await shot(page, '09-done-report-collapsed.png');
    await reportToggle.click();
    await item3.locator('.md-body').first().waitFor({ timeout: 5000 });
    check('评审报告展开后正文可见', await item3.locator('.md-body').first().isVisible(), null);

    const finalReviews = (await api(`/api/requirements/${reqId}/plan/reviews`, { token })).data;
    result.api.finalReviews = finalReviews.map((r) => ({ id: r.id, status: r.status, mode: r.mode, plan_version_id: r.plan_version_id, progress: r.progress && { phase: r.progress.phase, elapsed_seconds: r.progress.elapsed_seconds } }));
    result.ui = {
      reviewGetCount: reviewGetCount,
      progressText,
      eventTexts,
      stalledText,
      postResponses: postResponses.map((r) => ({ url: r.url.replace(BASE, ''), status: r.status })),
      consoleErrors: [...consoleErrors],
      httpErrors: [...httpErrors],
    };
    // 需求页会探测 /api/requirements/{id}/tests（QA 测试记录），独立栈未起 qa 时本就 404，属既有噪声。
    const unexpectedHttp = httpErrors.filter((x) => !x.endsWith('/tests'));
    check('无意外失败请求（除既有 /tests 探测）', unexpectedHttp.length === 0, httpErrors);
    const unexpectedConsole = consoleErrors.filter((t) => !t.includes('Failed to load resource'));
    check('无其他浏览器 console error', unexpectedConsole.length === 0, unexpectedConsole);
    check('评审列表共 3 条：cancelled/failed/done', [r1, r2, r3].every((r) => finalReviews.some((x) => x.id === r.id)), result.api.finalReviews);

    fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify({ ok: true, checks: result.checks.length, screenshots: result.screenshots, reqId, reviews: result.api.finalReviews.map((r) => ({ id: r.id, status: r.status })) }, null, 2));
  } catch (e) {
    try { if (pageRef) await shot(pageRef, '99-failure.png'); } catch {}
    throw e;
  } finally {
    await browser.close();
  }
})().catch((e) => {
  result.error = String(e && e.stack || e);
  try { fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(result, null, 2)); } catch {}
  console.error(result.error);
  process.exit(1);
});
