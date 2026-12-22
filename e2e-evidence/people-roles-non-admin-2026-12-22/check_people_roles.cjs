// item 137：非管理员在人员编辑弹窗修改角色，保存后重新打开应显示新角色。
// 真实浏览器 + 真实 API 验证；同时覆盖 API 层：非管理员改 roles 200 并持久化、
// 改 is_admin/username 仍 403、管理员仍可改 roles。
// 用法：VEGA_API=http://127.0.0.1:8180 VEGA_WEB=http://127.0.0.1:5173 VEGA_ADMIN_PASSWORD=... node check_people_roles.cjs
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

  async function createPerson(prefix, name, roles) {
    const username = `${prefix}_${suffix}`;
    const r = await api('POST', '/api/people', admin.token, {
      name,
      username,
      gitlab_username: username,
      password: PW,
      roles,
    });
    assert(r.status === 200 || r.status === 201, `create person ${username} -> ${r.status} ${JSON.stringify(r.data)}`);
    return { ...r.data, username };
  }

  // 1) API：非管理员改 roles 200 且持久化
  const apiUser = await createPerson('apiroles', 'E2E接口改角色', ['dev']);
  const apiLogin = await login(apiUser.username, PW);
  assert(apiLogin.is_admin === false, 'apiUser should be non-admin');
  assert(JSON.stringify(apiLogin.roles) === JSON.stringify(['dev']), `initial roles=${JSON.stringify(apiLogin.roles)}`);

  const rolesPut = await api('PUT', `/api/people/${apiUser.id}`, apiLogin.token, { roles: ['product', 'dev'] });
  results.apiChecks.non_admin_roles_put = { status: rolesPut.status, roles: rolesPut.data && rolesPut.data.roles };
  assert(rolesPut.status === 200, `non-admin roles PUT -> ${rolesPut.status} ${JSON.stringify(rolesPut.data)}`);
  assert(JSON.stringify(rolesPut.data.roles) === JSON.stringify(['product', 'dev']), `PUT response roles=${JSON.stringify(rolesPut.data.roles)}`);
  const people = await api('GET', '/api/people', apiLogin.token);
  const persisted = people.data.find((p) => p.id === apiUser.id);
  assert(persisted && JSON.stringify(persisted.roles) === JSON.stringify(['product', 'dev']), `persisted roles=${JSON.stringify(persisted && persisted.roles)}`);
  const relogin = await login(apiUser.username, PW);
  assert(JSON.stringify(relogin.roles) === JSON.stringify(['product', 'dev']), `relogin roles=${JSON.stringify(relogin.roles)}`);
  results.apiChecks.non_admin_roles_persisted = { list_roles: persisted.roles, relogin_roles: relogin.roles };

  // 2) API：非管理员改管理员字段仍 403
  const isAdminPut = await api('PUT', `/api/people/${apiUser.id}`, apiLogin.token, { is_admin: true });
  results.apiChecks.non_admin_is_admin_put = { status: isAdminPut.status, detail: isAdminPut.data && isAdminPut.data.detail };
  assert(isAdminPut.status === 403, `non-admin is_admin PUT expected 403, got ${isAdminPut.status}`);
  const usernamePut = await api('PUT', `/api/people/${apiUser.id}`, apiLogin.token, { username: `hacked_${suffix}` });
  results.apiChecks.non_admin_username_put = { status: usernamePut.status, detail: usernamePut.data && usernamePut.data.detail };
  assert(usernamePut.status === 403, `non-admin username PUT expected 403, got ${usernamePut.status}`);

  // 3) API：管理员仍可改 roles
  const adminPut = await api('PUT', `/api/people/${apiUser.id}`, admin.token, { roles: ['qa', 'product'] });
  results.apiChecks.admin_roles_put = { status: adminPut.status, roles: adminPut.data && adminPut.data.roles };
  assert(adminPut.status === 200, `admin roles PUT -> ${adminPut.status} ${JSON.stringify(adminPut.data)}`);
  assert(JSON.stringify(adminPut.data.roles) === JSON.stringify(['qa', 'product']), `admin PUT roles=${JSON.stringify(adminPut.data.roles)}`);

  // 4) 真实浏览器：非管理员打开人员页，编辑自己，把角色从「开发」改成「产品」
  const uiUser = await createPerson('uiroles', 'E2E界面改角色', ['dev']);
  const uiLogin = await login(uiUser.username, PW);
  assert(uiLogin.is_admin === false, 'uiUser should be non-admin');
  assert(JSON.stringify(uiLogin.roles) === JSON.stringify(['dev']), `uiUser initial roles=${JSON.stringify(uiLogin.roles)}`);

  const browser = await chromium.launch({
    executablePath: EXE,
    args: ['--no-proxy-server', '--no-sandbox'],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
  await ctx.addInitScript(
    `(() => { try { localStorage.setItem('vega_token', ${JSON.stringify(uiLogin.token)});` +
      `localStorage.setItem('vega_admin', '0'); localStorage.setItem('vega_me', ${JSON.stringify(String(uiUser.id))});` +
      `localStorage.setItem('vega_user', ${JSON.stringify(uiUser.username)}); } catch (e) {} })();`,
  );
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', (e) => pageErrors.push(String(e)));

  await page.goto(`${WEB}/people`, { waitUntil: 'load' });
  const row = page.locator('table tbody tr', { hasText: uiUser.username }).first();
  await row.waitFor({ timeout: 20000 });
  const rowBefore = await row.innerText();
  assert(rowBefore.includes('开发'), `row before edit should show 开发, got: ${rowBefore}`);
  results.uiChecks.row_before = rowBefore;

  const editBtn = row.locator('button[aria-label="编辑"]');
  assert((await editBtn.count()) === 1, 'non-admin should see edit button on own row');
  await editBtn.click();
  const dialog = page.locator('[role="dialog"][aria-modal="true"]');
  await dialog.waitFor({ state: 'visible', timeout: 10000 });
  const chipsBefore = await dialog.locator('[data-multi-select-remove]').evaluateAll((els) =>
    els.map((e) => e.getAttribute('aria-label')),
  );
  results.uiChecks.chips_before_edit = chipsBefore;
  assert(JSON.stringify(chipsBefore) === JSON.stringify(['Remove 开发']), `chips before edit=${JSON.stringify(chipsBefore)}`);
  const combobox = dialog.getByRole('combobox', { name: '搜索' });
  await combobox.scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  await page.screenshot({ path: path.join(OUT, 'before-edit.png') });

  // 打开角色下拉，选「产品」，再移除「开发」
  await combobox.click();
  const productOption = page.getByRole('option', { name: '产品', exact: true });
  await productOption.waitFor({ state: 'visible', timeout: 5000 });
  await productOption.click();
  await page.keyboard.press('Escape');
  await dialog.getByRole('button', { name: 'Remove 开发' }).click();
  await dialog.getByRole('button', { name: 'Remove 开发' }).waitFor({ state: 'detached', timeout: 5000 });
  await dialog.getByRole('button', { name: 'Remove 产品' }).waitFor({ timeout: 5000 });
  const chipsAfterEdit = await dialog.locator('[data-multi-select-remove]').evaluateAll((els) =>
    els.map((e) => e.getAttribute('aria-label')),
  );
  results.uiChecks.chips_after_edit = chipsAfterEdit;
  assert(JSON.stringify(chipsAfterEdit) === JSON.stringify(['Remove 产品']), `chips after edit=${JSON.stringify(chipsAfterEdit)}`);

  const putPromise = page.waitForResponse(
    (r) => r.request().method() === 'PUT' && r.url().includes(`/api/people/${uiUser.id}`),
  );
  await dialog.locator('button', { hasText: /^保存$/ }).last().click();
  const putResp = await putPromise;
  const putBody = await putResp.json();
  results.uiChecks.put_status = putResp.status();
  results.uiChecks.put_roles = putBody.roles;
  assert(putResp.status() === 200, `UI PUT -> ${putResp.status()} ${JSON.stringify(putBody)}`);
  assert(JSON.stringify(putBody.roles) === JSON.stringify(['product']), `UI PUT roles=${JSON.stringify(putBody.roles)}`);
  await dialog.waitFor({ state: 'hidden', timeout: 15000 });

  // 关闭弹窗后的列表行应显示新角色
  await page.waitForTimeout(500);
  const rowAfter = await row.innerText();
  results.uiChecks.row_after_save = rowAfter;
  assert(rowAfter.includes('产品') && !rowAfter.includes('开发'), `row after save should show 产品 only, got: ${rowAfter}`);
  await page.screenshot({ path: path.join(OUT, 'after-save-list.png') });

  // 重新打开编辑弹窗，应回显新角色「产品」
  await editBtn.click();
  await dialog.waitFor({ state: 'visible', timeout: 10000 });
  const chipsReopened = await dialog.locator('[data-multi-select-remove]').evaluateAll((els) =>
    els.map((e) => e.getAttribute('aria-label')),
  );
  results.uiChecks.chips_reopened = chipsReopened;
  assert(JSON.stringify(chipsReopened) === JSON.stringify(['Remove 产品']), `chips reopened=${JSON.stringify(chipsReopened)}`);
  await dialog.getByRole('combobox', { name: '搜索' }).scrollIntoViewIfNeeded();
  await page.waitForTimeout(600);
  await page.screenshot({ path: path.join(OUT, 'after-reopen.png') });

  // 后端持久化以 API 再确认一次
  const finalPeople = await api('GET', '/api/people', admin.token);
  const finalRow = finalPeople.data.find((p) => p.id === uiUser.id);
  results.uiChecks.persisted_roles = finalRow && finalRow.roles;
  assert(finalRow && JSON.stringify(finalRow.roles) === JSON.stringify(['product']), `final persisted roles=${JSON.stringify(finalRow && finalRow.roles)}`);
  results.uiChecks.page_errors = pageErrors;
  assert(pageErrors.length === 0, `page errors: ${JSON.stringify(pageErrors)}`);

  await ctx.close();
  await browser.close();

  results.seeded = {
    api_user: { id: apiUser.id, username: apiUser.username },
    ui_user: { id: uiUser.id, username: uiUser.username },
  };
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(results, null, 2) + '\n');
  console.log(JSON.stringify(results, null, 2));
}

main().catch((e) => {
  console.error(e.stack || String(e));
  process.exit(1);
});
