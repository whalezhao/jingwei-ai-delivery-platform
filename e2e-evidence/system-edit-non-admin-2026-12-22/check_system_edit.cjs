// 系统编辑权限放开：管理员 / 系统负责人 / 技术负责人 / 测试负责人可改，
// 无关用户 403；真实浏览器验证非管理员负责人的编辑入口与保存、无关用户只读。
// 用法：VEGA_API=http://127.0.0.1:8180 VEGA_WEB=http://127.0.0.1:5173 node check_system_edit.cjs
const { chromium } = require('/Users/han/.npm/_npx/31e32ef8478fbf80/node_modules/playwright');
const fs = require('fs');
const path = require('path');

const API = (process.env.VEGA_API || 'http://127.0.0.1:8180').replace(/\/+$/, '');
const WEB = (process.env.VEGA_WEB || 'http://127.0.0.1:5173').replace(/\/+$/, '');
const ADMIN_USER = process.env.VEGA_ADMIN_USERNAME || 'admin';
const ADMIN_PW = process.env.VEGA_ADMIN_PASSWORD;
if (!ADMIN_PW) throw new Error('missing VEGA_ADMIN_PASSWORD');
const EXE =
  process.env.CHROMIUM_EXE ||
  '/Users/han/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing';
const OUT = __dirname;
const suffix = Date.now().toString(36);
const PW = process.env.E2E_USER_PASSWORD || require('crypto').randomBytes(8).toString('hex');

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

async function api(method, url, token, body) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(API + url, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try {
    data = await res.json();
  } catch {}
  return { status: res.status, data };
}

async function login(username, password) {
  const r = await api('POST', '/api/auth/login', null, { username, password });
  assert(r.status === 200, `login ${username} -> ${r.status} ${JSON.stringify(r.data)}`);
  return r.data;
}

async function main() {
  const results = {
    generatedAt: new Date().toISOString(),
    api: API,
    web: WEB,
    seeded: {},
    apiChecks: {},
    uiChecks: {},
  };

  const admin = await login(ADMIN_USER, ADMIN_PW);

  async function createPerson(prefix, name) {
    const username = `${prefix}_${suffix}`;
    const r = await api('POST', '/api/people', admin.token, {
      name,
      username,
      password: PW,
    });
    assert(r.status === 200 || r.status === 201, `create person ${username} -> ${r.status} ${JSON.stringify(r.data)}`);
    return { ...r.data, username };
  }
  const owner = await createPerson('owner', 'E2E系统负责人');
  const tech = await createPerson('tech', 'E2E技术负责人');
  const qa = await createPerson('qa', 'E2E测试负责人');
  const outsider = await createPerson('outsider', 'E2E无关用户');
  const ownerLogin = await login(owner.username, PW);
  const techLogin = await login(tech.username, PW);
  const qaLogin = await login(qa.username, PW);
  const outsiderLogin = await login(outsider.username, PW);
  for (const [label, l] of [['owner', ownerLogin], ['tech', techLogin], ['qa', qaLogin], ['outsider', outsiderLogin]]) {
    assert(l.is_admin === false, `${label} should be non-admin`);
  }

  const gr = await api('POST', '/api/groups', admin.token, { name: `E2E权限组_${suffix}` });
  assert(gr.status === 200 || gr.status === 201, `create group -> ${gr.status} ${JSON.stringify(gr.data)}`);
  const group = gr.data;

  const baseName = `E2E权限系统_${suffix}`;
  const sysBody = {
    group_id: group.id,
    gitlab_project_id: 900000 + Math.floor(Math.random() * 90000),
    path: `e2e/perm-${suffix}`,
    name: baseName,
    code_prefix: 'E2E',
    default_branch: 'main',
    mr_target_branch: 'nightly',
    tech_lead_person_ids: [tech.id],
    owner_person_ids: [owner.id],
    qa_owner_person_ids: [qa.id],
  };
  const sr = await api('POST', '/api/systems', admin.token, sysBody);
  assert(sr.status === 200 || sr.status === 201, `create system -> ${sr.status} ${JSON.stringify(sr.data)}`);
  const system = sr.data;
  assert(system.can_edit === true, `create system response can_edit=${system.can_edit}`);
  results.seeded = {
    group_id: group.id,
    system_id: system.id,
    system_name: baseName,
    admin_id: admin.person_id,
    owner: { id: owner.id, username: owner.username },
    tech_lead: { id: tech.id, username: tech.username },
    qa_owner: { id: qa.id, username: qa.username },
    outsider: { id: outsider.id, username: outsider.username },
  };

  async function getSystem(token) {
    const r = await api('GET', `/api/systems?group_id=${group.id}`, token);
    assert(r.status === 200, `GET systems -> ${r.status}`);
    const row = (Array.isArray(r.data) ? r.data : []).find((s) => s.id === system.id);
    assert(row, `system ${system.id} not found in GET /api/systems`);
    return row;
  }

  // 1) 列表 can_edit 标记：管理员/三类负责人 true，无关用户 false
  for (const [label, token, expected] of [
    ['admin', admin.token, true],
    ['owner', ownerLogin.token, true],
    ['tech_lead', techLogin.token, true],
    ['qa_owner', qaLogin.token, true],
    ['outsider', outsiderLogin.token, false],
  ]) {
    const row = await getSystem(token);
    results.apiChecks[`list_can_edit_${label}`] = { expected, can_edit: row.can_edit };
    assert(row.can_edit === expected, `${label} list can_edit expected ${expected}, got ${row.can_edit}`);
  }

  // 2) 无关用户 PUT 403
  const outsiderPut = await api('PUT', `/api/systems/${system.id}`, outsiderLogin.token, { name: 'hacked' });
  results.apiChecks.outsider_put = { status: outsiderPut.status, detail: outsiderPut.data && outsiderPut.data.detail };
  assert(outsiderPut.status === 403, `outsider PUT expected 403, got ${outsiderPut.status}`);
  assert((await getSystem(admin.token)).name === baseName, 'outsider PUT must not modify name');

  // 3) 管理员可改
  const adminName = `${baseName}-admin改`;
  const adminPut = await api('PUT', `/api/systems/${system.id}`, admin.token, { name: adminName });
  results.apiChecks.admin_put = { status: adminPut.status, name: adminPut.data && adminPut.data.name, can_edit: adminPut.data && adminPut.data.can_edit };
  assert(adminPut.status === 200 && adminPut.data.name === adminName, `admin PUT failed: ${adminPut.status}`);
  assert(adminPut.data.can_edit === true, 'admin PUT response can_edit should be true');

  // 4) 技术负责人改分支/前缀/放行/人员集合
  const techPut = await api('PUT', `/api/systems/${system.id}`, techLogin.token, {
    dev_base_branch: 'e2e-dev-base',
    mr_target_branch: 'e2e-mr-target',
    audit_prefixes: ['api/'],
    auto_approve_prefixes: ['api/'],
    tech_lead_person_ids: [tech.id, owner.id],
  });
  results.apiChecks.tech_lead_put = { status: techPut.status, can_edit: techPut.data && techPut.data.can_edit };
  assert(techPut.status === 200, `tech lead PUT -> ${techPut.status} ${JSON.stringify(techPut.data)}`);
  let row = await getSystem(ownerLogin.token);
  assert(row.dev_base_branch === 'e2e-dev-base', `dev_base_branch persisted=${row.dev_base_branch}`);
  assert(row.mr_target_branch === 'e2e-mr-target', `mr_target_branch persisted=${row.mr_target_branch}`);
  assert(JSON.stringify(row.audit_prefixes) === JSON.stringify(['api/']), `audit_prefixes persisted=${JSON.stringify(row.audit_prefixes)}`);
  assert(JSON.stringify(row.auto_approve_prefixes) === JSON.stringify(['api/']), `auto_approve_prefixes persisted=${JSON.stringify(row.auto_approve_prefixes)}`);
  assert(row.tech_lead_person_ids.includes(tech.id) && row.tech_lead_person_ids.includes(owner.id), `tech_lead_person_ids persisted=${JSON.stringify(row.tech_lead_person_ids)}`);
  results.apiChecks.tech_lead_persisted = {
    dev_base_branch: row.dev_base_branch,
    mr_target_branch: row.mr_target_branch,
    audit_prefixes: row.audit_prefixes,
    auto_approve_prefixes: row.auto_approve_prefixes,
    tech_lead_person_ids: row.tech_lead_person_ids,
  };

  // 5) 测试负责人改配置/人员集合；把 owner 加进测试负责人验证人员集合变更生效
  const qaPut = await api('PUT', `/api/systems/${system.id}`, qaLogin.token, {
    am_agent_id: 'e2e-qa-agent',
    qa_owner_person_ids: [qa.id, owner.id],
  });
  results.apiChecks.qa_owner_put = { status: qaPut.status, can_edit: qaPut.data && qaPut.data.can_edit };
  assert(qaPut.status === 200, `qa owner PUT -> ${qaPut.status} ${JSON.stringify(qaPut.data)}`);
  row = await getSystem(qaLogin.token);
  assert(row.am_agent_id === 'e2e-qa-agent', `am_agent_id persisted=${row.am_agent_id}`);
  assert(row.qa_owner_person_ids.includes(qa.id) && row.qa_owner_person_ids.includes(owner.id), `qa_owner_person_ids persisted=${JSON.stringify(row.qa_owner_person_ids)}`);
  results.apiChecks.qa_owner_persisted = {
    am_agent_id: row.am_agent_id,
    qa_owner_person_ids: row.qa_owner_person_ids,
  };

  // 6) 系统负责人改部署触发配置/AM 配置
  const ownerPut = await api('PUT', `/api/systems/${system.id}`, ownerLogin.token, {
    deploy_refs: ['nightly', 'release'],
    deploy_env_map: [{ gitlab_env: 'staging', qa_env: 'qa-staging' }],
    am_team_id: 'e2e-team',
  });
  results.apiChecks.owner_put = { status: ownerPut.status, can_edit: ownerPut.data && ownerPut.data.can_edit };
  assert(ownerPut.status === 200, `owner PUT -> ${ownerPut.status} ${JSON.stringify(ownerPut.data)}`);
  row = await getSystem(ownerLogin.token);
  assert(JSON.stringify(row.deploy_refs) === JSON.stringify(['nightly', 'release']), `deploy_refs persisted=${JSON.stringify(row.deploy_refs)}`);
  assert(JSON.stringify(row.deploy_env_map) === JSON.stringify([{ gitlab_env: 'staging', qa_env: 'qa-staging' }]), `deploy_env_map persisted=${JSON.stringify(row.deploy_env_map)}`);
  assert(row.am_team_id === 'e2e-team', `am_team_id persisted=${row.am_team_id}`);
  results.apiChecks.owner_persisted = {
    deploy_refs: row.deploy_refs,
    deploy_env_map: row.deploy_env_map,
    am_team_id: row.am_team_id,
  };

  // 7) 真实浏览器：非管理员系统负责人可编辑并保存；无关用户只读
  const browser = await chromium.launch({
    executablePath: EXE,
    args: ['--no-proxy-server', '--no-sandbox'],
  });

  const finalName = `${baseName}-owner改`;
  const ownerCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
  await ownerCtx.addInitScript(
    `(() => { try { localStorage.setItem('vega_token', ${JSON.stringify(ownerLogin.token)});` +
      `localStorage.setItem('vega_admin', '0'); localStorage.setItem('vega_me', ${JSON.stringify(String(owner.id))});` +
      `localStorage.setItem('vega_user', ${JSON.stringify(owner.username)}); } catch (e) {} })();`,
  );
  const ownerPage = await ownerCtx.newPage();
  const pageErrors = [];
  ownerPage.on('pageerror', (e) => pageErrors.push(String(e)));

  await ownerPage.goto(`${WEB}/systems`, { waitUntil: 'load' });
  // 列表「系统」列展示仓库路径，按 path 定位本用例的行
  const ownerRow = ownerPage.locator('table tbody tr', { hasText: sysBody.path }).first();
  await ownerRow.waitFor({ timeout: 20000 });
  const ownerEditBtn = ownerRow.locator('button', { hasText: /^编辑$/ });
  const ownerEditVisible = await ownerEditBtn.isVisible();
  assert(ownerEditVisible, 'owner should see 编辑 button');
  await ownerEditBtn.click();
  const dialog = ownerPage.locator('[role="dialog"][aria-modal="true"]');
  await dialog.waitFor({ state: 'visible', timeout: 10000 });
  const nameInput = dialog.getByLabel('系统名', { exact: true });
  await nameInput.waitFor({ timeout: 5000 });
  await nameInput.fill(finalName);
  const putPromise = ownerPage.waitForResponse(
    (r) => r.request().method() === 'PUT' && r.url().includes(`/api/systems/${system.id}`),
  );
  await dialog.locator('button', { hasText: /^保存$/ }).last().click();
  const putResp = await putPromise;
  const putBody = await putResp.json();
  await dialog.waitFor({ state: 'hidden', timeout: 15000 });
  const nameAfterUi = (await getSystem(ownerLogin.token)).name;
  assert(nameAfterUi === finalName, `UI save persisted name=${nameAfterUi}, expected ${finalName}`);
  // 重新打开编辑弹窗，确认表单回显已保存的新系统名
  await ownerEditBtn.click();
  await dialog.waitFor({ state: 'visible', timeout: 10000 });
  const savedNameInModal = await dialog.getByLabel('系统名', { exact: true }).inputValue();
  assert(savedNameInModal === finalName, `modal shows ${savedNameInModal}, expected ${finalName}`);
  await ownerPage.waitForTimeout(700);
  await ownerPage.screenshot({ path: path.join(OUT, 'owner-edit.png') });
  results.uiChecks.owner = {
    edit_button_visible: ownerEditVisible,
    put_status: putResp.status(),
    put_response_can_edit: putBody.can_edit,
    saved_name: nameAfterUi,
    modal_reopened_value: savedNameInModal,
    page_errors: pageErrors,
  };
  await ownerCtx.close();

  const outsiderCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
  await outsiderCtx.addInitScript(
    `(() => { try { localStorage.setItem('vega_token', ${JSON.stringify(outsiderLogin.token)});` +
      `localStorage.setItem('vega_admin', '0'); localStorage.setItem('vega_me', ${JSON.stringify(String(outsider.id))});` +
      `localStorage.setItem('vega_user', ${JSON.stringify(outsider.username)}); } catch (e) {} })();`,
  );
  const outsiderPage = await outsiderCtx.newPage();
  await outsiderPage.goto(`${WEB}/systems`, { waitUntil: 'load' });
  const outsiderRow = outsiderPage.locator('table tbody tr', { hasText: sysBody.path }).first();
  await outsiderRow.waitFor({ timeout: 20000 });
  const outsiderEditCount = await outsiderRow.locator('button', { hasText: /^编辑$/ }).count();
  assert(outsiderEditCount === 0, `outsider should not see 编辑 button, found ${outsiderEditCount}`);
  await outsiderPage.mouse.move(10, 10);
  await outsiderPage.waitForTimeout(600);
  await outsiderPage.screenshot({ path: path.join(OUT, 'outsider-readonly.png') });
  results.uiChecks.outsider = { edit_button_count: outsiderEditCount, row_text: (await outsiderRow.innerText()).slice(0, 200) };
  await outsiderCtx.close();

  await browser.close();
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(results, null, 2) + '\n');
  console.log(JSON.stringify(results, null, 2));
}

main().catch((e) => {
  console.error(e.stack || String(e));
  process.exit(1);
});
