// 真 e2e：隔离本地 compose 栈（db + api + web），API 走真实后端，runner 协议用
// HTTP 假节点完成 plan_turn / egm_review 回调（与真 runner 走同一组 /api/runner/* 接口）。
// 运行：E2E_BASE=http://127.0.0.1:8280 node e2e-evidence/bug-plan-review-2026-12-23/verify.cjs
const { chromium } = require(process.env.PLAYWRIGHT_PATH || '/tmp/pwtest/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:8280';
const OUT = process.env.E2E_OUT || __dirname;
const CHROME = process.env.CHROME_PATH || '/home/ai/.cache/ms-playwright/chromium-1148/chrome-linux/chrome';
const ADMIN_USER = process.env.E2E_ADMIN_USER || 'admin';
const ADMIN_PASS = process.env.E2E_ADMIN_PASS || 'admin-pass';

const result = { base: BASE, startedAt: new Date().toISOString(), api: {}, ui: {}, screenshots: [] };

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

const PLAN_BUG = `## 修复方案

### 问题定位
Bug 类型需求没有需求文档定稿阶段，但方案评审接口错误复用「必须存在定稿需求文档」门禁。

### 改动
- 方案评审门禁对 bug 类型跳过需求文档定稿校验。
- 普通需求仍要求需求文档定稿后才能评审。

### 改动点（按仓库）
- e2e/demo：仅修改方案评审权限判断。`;

const PLAN_FEAT = `## 实现方案

### 目标
为普通需求实现可配置项。

### 改动点（按仓库）
- e2e/demo：新增配置项与测试。`;

async function planTurnResult(runner, planMd) {
  await api('/api/runner/heartbeat', { method: 'POST', token: runner });
  const next = await api('/api/runner/next?wait=2', { token: runner });
  const task = next.data && next.data.task;
  must(task && task.type === 'plan_turn', `expected plan_turn, got ${JSON.stringify(next.data)}`);
  const text = `已生成方案：\n\n<!-- vega:plan:begin -->\n${planMd}\n<!-- vega:plan:end -->`;
  const res = await api(`/api/runner/tasks/${task.id}/result`, {
    method: 'POST', token: runner,
    body: { status: 'done', data: { text } },
  });
  must(res.status === 200, `plan_turn result failed: ${JSON.stringify(res)}`);
  return { task_id: task.id, result: res.data };
}

async function completeReviewPass(runner) {
  await api('/api/runner/heartbeat', { method: 'POST', token: runner });
  const next = await api('/api/runner/next?wait=2', { token: runner });
  const task = next.data && next.data.task;
  must(task && task.type === 'egm_review', `expected egm_review, got ${JSON.stringify(next.data)}`);
  const res = await api(`/api/runner/tasks/${task.id}/result`, {
    method: 'POST', token: runner,
    body: {
      status: 'done',
      data: {
        status: 'reviewed',
        report_md: '# Goldfish 轻量评审报告\n\n评审通过：未发现阻塞项。\n',
        findings: [],
      },
    },
  });
  must(res.status === 200, `review result failed: ${JSON.stringify(res)}`);
  return { task_id: task.id, result: res.data };
}

async function openReq(page, reqId, token, personId) {
  // 独立 compose 栈未起 qa-api；页面会自动查 QA 执行记录（独立 origin，401 会踢回登录）。
  // 这里只对无关的 QA 旁路请求返回空列表，vega 自身请求全部真实打到后端。
  if (!page.__qaRouted) {
    page.__qaRouted = true;
    await page.route(/http:\/\/(192\.168\.254\.246|localhost):8100\/.*/, (route) =>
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

async function clickAdoptAndContinue(page) {
  const adopt = page.getByRole('button', { name: '采用此方案' }).first();
  await adopt.waitFor({ timeout: 15000 });
  await adopt.click();
  await page.getByRole('button', { name: /继续聊聊/ }).waitFor({ timeout: 10000 });
  await page.getByRole('button', { name: /继续聊聊/ }).click();
  await page.waitForTimeout(800);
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
  result.screenshots.push(name);
  return file;
}

(async () => {
  const browser = await chromium.launch({
    executablePath: CHROME,
    headless: true,
    args: ['--no-sandbox'],
  });
  try {
    // ---------- 后端准备：登录、建组/系统、注册假 runner 节点 ----------
    const login = await api('/api/auth/login', { method: 'POST', body: { username: ADMIN_USER, password: ADMIN_PASS } });
    must(login.status === 200, `login failed: ${JSON.stringify(login)}`);
    const token = login.data.token;
    const me = login.data.person_id;

    // 系统创建接口会真实调 GitLab 校验分支；隔离 e2e 库用 E2E_SYSTEM_ID 预置（见 README 的 seed SQL）
    let systemId = Number(process.env.E2E_SYSTEM_ID || 0);
    if (!systemId) {
      const group = await api('/api/groups', { method: 'POST', token, body: { name: `E2E-Bug评审组-${Date.now()}` } });
      must(group.status === 200, `create group failed: ${JSON.stringify(group)}`);
      const system = await api('/api/systems', {
        method: 'POST', token,
        body: { group_id: group.data.id, gitlab_project_id: 990001, path: 'e2e/demo', name: 'E2E演示系统', code_prefix: 'E2E' },
      });
      must(system.status === 200, `create system failed: ${JSON.stringify(system)}`);
      systemId = system.data.id;
    }
    const runner = await api('/api/runner-nodes', { method: 'POST', token, body: { name: `e2e-runner-${Date.now()}` } });
    must(runner.status === 200, `create runner node failed: ${JSON.stringify(runner)}`);
    const runnerToken = runner.data.token;
    must((await api('/api/runner/heartbeat', { method: 'POST', token: runnerToken })).status === 200,
      'runner heartbeat failed');
    result.api.setup = {
      system_id: systemId,
      runner_node_id: runner.data.id,
    };

    // ---------- Bug 需求：创建 → 认领 → 生成/采用方案 → 轻量评审 → 定稿入任务池 ----------
    const bugCreate = await api('/api/requirements', {
      method: 'POST', token,
      body: {
        system_id: systemId,
        title: '[E2E] Bug 方案评审跳过需求文档定稿',
        description: '复现：bug 类型需求采用方案 v1 后点轻量评审/定稿报错需求文档未定稿',
        req_type: 'bug',
      },
    });
    must(bugCreate.status === 200, `create bug failed: ${JSON.stringify(bugCreate)}`);
    const bugId = bugCreate.data.id;
    result.api.bugCreate = { status: bugCreate.status, id: bugId, req_type: bugCreate.data.req_type, code: bugCreate.data.code };

    const bugClaim = await api(`/api/requirements/${bugId}/claim`, { method: 'POST', token });
    must(bugClaim.status === 200 && bugClaim.data.status === 'claimed', `bug claim failed: ${JSON.stringify(bugClaim)}`);

    const bugMsg = await api(`/api/requirements/${bugId}/plan/messages`, {
      method: 'POST', token, body: { content: '请给出这个 Bug 的修复方案', mode: 'plan' },
    });
    must(bugMsg.status === 200, `bug plan message failed: ${JSON.stringify(bugMsg)}`);
    result.api.bugPlanTurn = await planTurnResult(runnerToken, PLAN_BUG);

    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const consoleErrors = [];
    page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
    const reviewResponses = [];
    page.on('response', async (r) => {
      if (r.url().includes('/plan/review') && r.request().method() === 'POST') {
        let body = '';
        try { body = await r.text(); } catch {}
        reviewResponses.push({ url: r.url(), status: r.status(), body, at: r.request().postData() });
      }
    });

    await openReq(page, bugId, token, me);
    // 采用方案 v1（真实按钮 → POST /plan-versions）
    await clickAdoptAndContinue(page);
    const bugVersions = await api(`/api/requirements/${bugId}/plan-versions`, { token });
    result.api.bugVersions = bugVersions.data;
    must(bugVersions.data.length === 1 && bugVersions.data[0].version === 1, `bug plan v1 missing: ${JSON.stringify(bugVersions)}`);
    await page.getByText('方案快照').first().waitFor({ timeout: 10000 });
    await page.getByRole('button', { name: '定稿此版并入任务池' }).waitFor({ timeout: 10000 });
    await page.waitForTimeout(500);
    await shot(page, 'bug-01-plan-snapshot.png');

    // 点「发起轻量评审」：修复前会 400「需求文档未定稿，先定稿再评审方案」
    await openEgmMenuAndClick(page, '发起轻量评审');
    await page.waitForTimeout(1200);
    await shot(page, 'bug-02-light-review-submitted.png');
    const bugReviewResp = reviewResponses.at(-1);
    result.api.bugReview = bugReviewResp;
    must(bugReviewResp && bugReviewResp.status === 200, `bug light review should be 200, got ${JSON.stringify(bugReviewResp)}`);

    const reviewsMid = await api(`/api/requirements/${bugId}/plan/reviews`, { token });
    result.api.bugReviewsRunning = reviewsMid.data;
    must(reviewsMid.data.some((r) => r.status === 'running' && r.mode === 'light'), 'bug review running row missing');

    // 假 runner 完成评审（0 阻塞）
    result.api.bugReviewDone = await completeReviewPass(runnerToken);
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1500);
    await page.getByText('评审通过').first().waitFor({ timeout: 10000 }).catch(() => {});

    // 点「定稿此版并入任务池」→ confirmed + 建开发任务
    await page.getByRole('button', { name: '定稿此版并入任务池' }).click();
    await page.waitForTimeout(1500);
    await shot(page, 'bug-03-finalized-task-pool.png');

    const bugDetail = await api(`/api/requirements/${bugId}`, { token });
    const bugTasks = await api(`/api/dev-tasks?requirement_id=${bugId}`, { token });
    const bugReviews = await api(`/api/requirements/${bugId}/plan/reviews`, { token });
    result.api.bugFinalize = {
      requirement: { status: bugDetail.data.status, plan_md: bugDetail.data.plan_md },
      reviews: bugReviews.data.map((r) => ({ id: r.id, status: r.status, blockers: r.blockers, mode: r.mode })),
      tasks: bugTasks.data.map((t) => ({ id: t.id, code: t.code, status: t.status, title: t.title })),
    };
    must(bugDetail.data.status === 'confirmed', `bug should be confirmed, got ${bugDetail.data.status}`);
    must(bugTasks.data.length >= 1, 'bug finalize should create a dev task');
    result.ui.bug = {
      reviewResponses,
      consoleErrors: [...consoleErrors],
      toastText: '已提交轻量评审 / 方案 v1 已定稿，任务已入任务池',
    };

    // ---------- 普通需求回归：未定稿仍被拦；定稿后恢复可评审并定稿 ----------
    const featCreate = await api('/api/requirements', {
      method: 'POST', token,
      body: { system_id: systemId, title: '[E2E] 普通需求方案评审仍需需求定稿', description: '回归普通需求门禁' },
    });
    must(featCreate.status === 200, `create feat failed: ${JSON.stringify(featCreate)}`);
    const featId = featCreate.data.id;
    must(featCreate.data.req_type === 'requirement', `expected requirement type, got ${featCreate.data.req_type}`);
    must((await api(`/api/requirements/${featId}/claim`, { method: 'POST', token })).status === 200,
      'feat claim failed');

    // 未定稿时采用方案：允许成版；手动评审必须 400
    const featAdoptApi = await api(`/api/requirements/${featId}/plan-versions`, {
      method: 'POST', token, body: { content: PLAN_FEAT },
    });
    must(featAdoptApi.status === 200, `feat plan version failed: ${JSON.stringify(featAdoptApi)}`);
    const featBlocked = await api(`/api/requirements/${featId}/plan/review`, {
      method: 'POST', token, body: { plan_version_id: featAdoptApi.data.id, mode: 'light' },
    });
    result.api.featReviewBeforeDoc = {
      status: featBlocked.status,
      detail: featBlocked.data && featBlocked.data.detail,
    };
    must(featBlocked.status === 400, `feat review before doc should be 400, got ${JSON.stringify(featBlocked)}`);
    must(String(featBlocked.data.detail).includes('需求文档未定稿，先定稿再评审方案'),
      `unexpected feat detail: ${featBlocked.data.detail}`);

    // 浏览器：未定稿普通需求方案快照不出现「定稿此版并入任务池」/评审入口；文档定稿后再放开
    await openReq(page, featId, token, me);
    await page.getByText('方案快照').first().waitFor({ timeout: 10000 });
    await shot(page, 'feat-01-unfinalized-doc-plan.png');
    const finalizeBtnBefore = await page.getByRole('button', { name: '定稿此版并入任务池' }).count();
    must(finalizeBtnBefore === 0, 'normal requirement should not expose plan finalize before doc finalize');

    // 定稿需求文档（正常需求流程）
    const docAdd = await api(`/api/requirements/${featId}/docs/from-ai`, {
      method: 'POST', token, body: { content: '# 普通需求文档\n\n## 需求描述\n实现可配置项。\n' },
    });
    must(docAdd.status === 200, `feat doc create failed: ${JSON.stringify(docAdd)}`);
    const docFin = await api(`/api/requirements/${featId}/docs/${docAdd.data.id}/finalize`, {
      method: 'POST', token,
    });
    must(docFin.status === 200, `feat doc finalize failed: ${JSON.stringify(docFin)}`);
    result.api.featDocFinalize = { doc: docAdd.data, finalize: docFin.data };

    // 文档定稿后走完方案评审 + 定稿（生成方案 → 采用 → 评审 → 定稿）
    const featMsg = await api(`/api/requirements/${featId}/plan/messages`, {
      method: 'POST', token, body: { content: '请给出实现方案', mode: 'plan' },
    });
    must(featMsg.status === 200, `feat plan message failed: ${JSON.stringify(featMsg)}`);
    result.api.featPlanTurn = await planTurnResult(runnerToken, PLAN_FEAT);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1500);
    // 此时 plan v1 内容与实现方案不同，采用新方案生成 v2
    await clickAdoptAndContinue(page);
    const featVersions = await api(`/api/requirements/${featId}/plan-versions`, { token });
    result.api.featVersions = featVersions.data;
    const featVid = featVersions.data[featVersions.data.length - 1].id;

    await openEgmMenuAndClick(page, '发起轻量评审');
    await page.waitForTimeout(1200);
    await shot(page, 'feat-02-review-submitted-after-doc.png');
    const featReviewResp = reviewResponses.at(-1);
    result.api.featReviewAfterDoc = featReviewResp;
    must(featReviewResp && featReviewResp.status === 200,
      `feat review after doc should be 200, got ${JSON.stringify(featReviewResp)}`);
    result.api.featReviewDone = await completeReviewPass(runnerToken);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1500);
    // 普通需求同时有需求文档与方案快照：刷新后默认预览可能落在文档上，先点回方案快照
    const planEntry = page.locator('.rc-file', { hasText: '方案快照' }).last();
    await planEntry.waitFor({ timeout: 20000 });
    await planEntry.click();
    await page.waitForTimeout(600);
    await page.getByRole('button', { name: '定稿此版并入任务池' }).click();
    await page.waitForTimeout(1500);
    await shot(page, 'feat-03-finalized-task-pool.png');
    const featDetail = await api(`/api/requirements/${featId}`, { token });
    const featTasks = await api(`/api/dev-tasks?requirement_id=${featId}`, { token });
    result.api.featFinalize = {
      requirement: { status: featDetail.data.status, plan_md: featDetail.data.plan_md },
      tasks: featTasks.data.map((t) => ({ id: t.id, code: t.code, status: t.status, title: t.title })),
    };
    must(featDetail.data.status === 'confirmed', `feat should be confirmed, got ${featDetail.data.status}`);
    must(featTasks.data.length >= 1, 'feat finalize should create a dev task');

    result.done = true;
    result.finishedAt = new Date().toISOString();
    fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result, null, 2));
  } catch (e) {
    result.error = String(e && e.stack || e);
    result.finishedAt = new Date().toISOString();
    fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(result, null, 2));
    console.error(result.error);
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
