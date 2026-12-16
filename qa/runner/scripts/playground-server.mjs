// Midscene Playground 调试容器：一个容器里开 N 个槽位。
// 每个槽位 = 一个子进程（Playground UI，只监听 127.0.0.1）+ 一个公网网关端口。
// 网关校验每个会话专属的 token，避免同网段的人直接操作别人的调试浏览器。
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const runnerRoot = path.resolve(here, '..');
const sessionScript = path.join(here, 'playground-session.mjs');

const CONTROL_PORT = Number(process.env.PLAYGROUND_CONTROL_PORT || 5801);
const UI_PORT_BASE = Number(process.env.PLAYGROUND_UI_PORT_BASE || 19000);
const UI_INTERNAL_BASE = UI_PORT_BASE + 1000;
const SLOTS = Math.max(1, Number(process.env.PLAYGROUND_SLOTS || 10));
const CONTROL_TOKEN = process.env.PLAYGROUND_TOKEN || '';
const READY_TIMEOUT_MS = Number(
  process.env.PLAYGROUND_READY_TIMEOUT_MS || 120000,
);
const IDLE_TIMEOUT_MS = Number(
  process.env.PLAYGROUND_IDLE_TIMEOUT_MS || 10 * 60 * 1000,
);
// 重放已经跑完（或停下）后，再留一段时间给用户手动操作，然后自动回收
const COMPLETED_TIMEOUT_MS = Number(
  process.env.PLAYGROUND_COMPLETED_TIMEOUT_MS || 10 * 60 * 1000,
);
const MAX_SESSION_MS = Number(
  process.env.PLAYGROUND_MAX_SESSION_MS || 2 * 60 * 60 * 1000,
);
const STALE_DIR_AGE_MS = 60 * 60 * 1000;
// 登录用例在调试容器里跑（容器有 Node/Chromium，API 镜像没有）。
// 同一时刻最多跑几个，避免一次调试把容器的内存打满。
const LOGIN_CONCURRENCY = Math.max(
  1,
  Number(process.env.PLAYGROUND_LOGIN_CONCURRENCY || 2),
);
const loginRuns = new Set();
// backend 根目录：`python -m app.runner.session_cli` 的 cwd
const backendRoot = path.resolve(runnerRoot, '..');

const slots = Array.from({ length: SLOTS }, (_, slot) => ({
  slot,
  uiPort: UI_PORT_BASE + slot,
  internalPort: UI_INTERNAL_BASE + slot,
  id: null,
  token: null,
  owner: null,
  context: null,
  child: null,
  tmpDir: null,
  readyTimer: null,
  completedAt: null,
  stopping: null,
  lastActivityAt: 0,
  state: idleState(),
}));
const history = [];

function idleState() {
  return { status: 'idle', error: null, startedAt: null, label: null };
}

function snapshot(record) {
  return {
    slot: record.slot,
    uiPort: record.uiPort,
    id: record.id,
    token: record.token,
    owner: record.owner,
    context: record.context,
    project_id: record.projectId,
    team_id: record.teamId,
    status: record.state.status,
    label: record.state.label,
    startedAt: record.state.startedAt,
    error: record.state.error,
  };
}

function touch(record) {
  record.lastActivityAt = Date.now();
}

function clearReadyTimer(record) {
  if (record.readyTimer) clearTimeout(record.readyTimer);
  record.readyTimer = null;
}

function removeTmpDir(record) {
  if (!record.tmpDir) return;
  try {
    fs.rmSync(record.tmpDir, { recursive: true, force: true });
  } catch (error) {
    console.error('cleanup temp dir failed:', error?.message ?? error);
  }
  record.tmpDir = null;
}

function addHistory(record) {
  history.unshift({
    id: record.id,
    slot: record.slot,
    owner: record.owner,
    label: record.state.label,
    startedAt: record.state.startedAt,
    endedAt: null,
    reason: null,
  });
  if (history.length > 20) history.pop();
}

function finishHistory(id, reason) {
  if (!id) return;
  const entry = history.find((item) => item.id === id);
  if (!entry || entry.endedAt) return;
  entry.endedAt = new Date().toISOString();
  entry.reason = reason;
}

function releaseSlot(record, id, reason) {
  finishHistory(id, reason);
  record.child = null;
  record.id = null;
  record.token = null;
  record.owner = null;
  record.context = null;
  record.projectId = null;
  record.teamId = null;
  record.completedAt = null;
  record.stopping = null;
  record.state = idleState();
  record.lastActivityAt = 0;
  removeTmpDir(record);
}

function stopSlot(record, reason = 'closed') {
  clearReadyTimer(record);
  const proc = record.child;
  const id = record.id;
  record.stopping = reason;
  record.id = null;
  record.token = null;
  if (!proc || proc.exitCode !== null) {
    releaseSlot(record, id, reason);
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const timer = setTimeout(() => proc.kill('SIGKILL'), 5000);
    proc.once('exit', () => {
      clearTimeout(timer);
      releaseSlot(record, id, reason);
      resolve();
    });
    proc.kill('SIGTERM');
  });
}

async function stopAll() {
  await Promise.all(slots.map((record) => stopSlot(record, 'shutdown')));
}

function cleanupStaleDirs() {
  const base = os.tmpdir();
  let names = [];
  try {
    names = fs.readdirSync(base);
  } catch {
    return;
  }
  for (const name of names) {
    if (!name.startsWith('qa-playground-') && !name.startsWith('qa-login-')) {
      continue;
    }
    const target = path.join(base, name);
    try {
      if (Date.now() - fs.statSync(target).mtimeMs < STALE_DIR_AGE_MS) continue;
      fs.rmSync(target, { recursive: true, force: true });
    } catch (error) {
      console.error('cleanup stale dir failed:', error?.message ?? error);
    }
  }
}

// ---- 会话网关：公网端口只放行带 token 的请求 ----

function cookieName(record) {
  return `qa_pg_${record.uiPort}`;
}

function cookies(req) {
  const raw = req.headers.cookie || '';
  const map = new Map();
  for (const part of raw.split(';')) {
    const [key, ...rest] = part.trim().split('=');
    if (key) map.set(key, rest.join('='));
  }
  return map;
}

function authorized(record, req) {
  if (!record.token || !record.child) return false;
  let queryToken = null;
  try {
    queryToken = new URL(req.url, 'http://localhost').searchParams.get(
      'qa_token',
    );
  } catch {
    queryToken = null;
  }
  if (queryToken !== null) return queryToken === record.token;
  return cookies(req).get(cookieName(record)) === record.token;
}

function setTokenCookie(record, req, res) {
  let queryToken = null;
  try {
    queryToken = new URL(req.url, 'http://localhost').searchParams.get(
      'qa_token',
    );
  } catch {
    return;
  }
  if (queryToken && queryToken === record.token) {
    res.setHeader(
      'Set-Cookie',
      `${cookieName(record)}=${record.token}; Path=/; HttpOnly; SameSite=Lax`,
    );
  }
}

function createGateway(record) {
  const server = http.createServer((req, res) => {
    if (!authorized(record, req)) {
      res.statusCode = 401;
      res.setHeader('Content-Type', 'text/plain; charset=utf-8');
      res.end('调试会话已失效，请回到平台重新打开调试');
      return;
    }
    setTokenCookie(record, req, res);
    const headers = { ...req.headers, host: `127.0.0.1:${record.internalPort}` };
    const upstream = http.request(
      {
        host: '127.0.0.1',
        port: record.internalPort,
        method: req.method,
        path: req.url,
        headers,
      },
      (up) => {
        res.writeHead(up.statusCode || 502, up.headers);
        up.pipe(res);
      },
    );
    upstream.on('error', () => {
      if (!res.headersSent) {
        res.statusCode = 502;
        res.end('调试台未就绪');
      } else {
        res.end();
      }
    });
    req.pipe(upstream);
  });
  server.listen(record.uiPort, '0.0.0.0');
  return server;
}

// ---- 子进程 ----

function handleLine(record, line) {
  let event;
  try {
    event = JSON.parse(line);
  } catch {
    console.log(`[slot ${record.slot}] ${line}`);
    return;
  }
  if (event.event === 'ready') {
    clearReadyTimer(record);
    record.state.status = 'ready';
    return;
  }
  if (event.event === 'failed') {
    clearReadyTimer(record);
    record.state.status = 'failed';
    record.state.error = event.message || '调试台启动失败';
  }
}

function writeFiles(record, files) {
  const staged = {};
  if (!Array.isArray(files) || files.length === 0) return staged;
  const filesDir = path.join(record.tmpDir, 'files');
  fs.mkdirSync(filesDir, { recursive: true });
  for (const file of files) {
    if (!file?.key || !/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(file.key)) {
      continue;
    }
    const name = path.basename(String(file.filename || 'file')) || 'file';
    const dir = path.join(filesDir, file.key);
    fs.mkdirSync(dir, { recursive: true });
    const target = path.join(dir, name);
    fs.writeFileSync(target, Buffer.from(file.content || '', 'base64'));
    staged[file.key] = target;
  }
  return staged;
}

function spawnSession(payload) {
  const record = slots.find((item) => !item.child);
  if (!record) return null;

  const tmpDir = fs.mkdtempSync(
    path.join(os.tmpdir(), `qa-playground-${record.slot}-`),
  );
  record.tmpDir = tmpDir;
  const staged = writeFiles(record, payload.files);
  // 登录会话内容随 payload 传来，落成文件再交给浏览器进程：API 与调试容器
  // 不保证共享同一个路径，传内容比传路径可靠。
  let storageStatePath = null;
  if (payload.storageState && typeof payload.storageState === 'object') {
    storageStatePath = path.join(tmpDir, 'storage.json');
    fs.writeFileSync(storageStatePath, JSON.stringify(payload.storageState));
  }

  const env = { ...process.env, ...(payload.env || {}) };
  for (const key of [
    'HTTP_PROXY',
    'HTTPS_PROXY',
    'ALL_PROXY',
    'http_proxy',
    'https_proxy',
    'all_proxy',
  ]) {
    delete env[key];
  }
  env.PLAYGROUND_UI_PORT = String(record.internalPort);
  env.PLAYGROUND_BASE_URL = payload.baseUrl || '';
  env.PLAYGROUND_PROXY = payload.proxy || '';
  env.MIDSCENE_PLAYGROUND_HOST = '127.0.0.1';
  env.MIDSCENE_RUN_DIR = path.join(tmpDir, 'midscene_run');
  if (storageStatePath) {
    env.PLAYGROUND_STORAGE_STATE = storageStatePath;
  } else {
    delete env.PLAYGROUND_STORAGE_STATE;
  }
  if (payload.cacheDir) {
    env.QA_CACHE_DIR = payload.cacheDir;
  } else {
    delete env.QA_CACHE_DIR;
  }

  const proc = spawn(process.execPath, [sessionScript], {
    cwd: runnerRoot,
    env,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  record.child = proc;
  record.id = randomUUID();
  record.token = randomUUID();
  record.owner = payload.owner || null;
  record.context = payload.context || null;
  record.projectId = payload.projectId || null;
  record.teamId = payload.teamId || null;
  record.completedAt = null;
  record.stopping = null;
  record.state = {
    status: 'starting',
    error: null,
    startedAt: new Date().toISOString(),
    label: payload.label || null,
  };
  touch(record);
  addHistory(record);

  record.readyTimer = setTimeout(() => {
    if (record.state.status !== 'starting') return;
    record.state.status = 'failed';
    record.state.error = '调试台准备超时（浏览器没起来）';
    proc.kill('SIGKILL');
  }, READY_TIMEOUT_MS);

  let buffer = '';
  proc.stdout.on('data', (chunk) => {
    buffer += String(chunk);
    let index;
    while ((index = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, index).trim();
      buffer = buffer.slice(index + 1);
      if (line) handleLine(record, line);
    }
  });
  proc.stderr.on('data', (chunk) => process.stderr.write(chunk));
  proc.once('exit', (code) => {
    if (record.child !== proc) return;
    clearReadyTimer(record);
    const id = record.id;
    const reason = record.stopping || 'exited';
    record.child = null;
    record.id = null;
    record.token = null;
    record.owner = null;
    record.context = null;
    record.projectId = null;
    record.teamId = null;
    if (record.state.status !== 'ready') {
      record.state.status = 'failed';
      record.state.error = record.state.error || `调试台进程退出（${code}）`;
    } else {
      record.state.status = 'failed';
      record.state.error = '调试台会话意外退出';
    }
    finishHistory(id, reason);
    removeTmpDir(record);
  });
  proc.once('error', (error) => {
    if (record.child !== proc) return;
    record.state.status = 'failed';
    record.state.error = `调试台进程启动失败：${error?.message ?? error}`;
  });

  return {
    id: record.id,
    slot: record.slot,
    uiPort: record.uiPort,
    token: record.token,
    files: staged,
  };
}

// ---- 登录会话：在容器里跑一次登录/检查用例，返回 storageState 内容 ----

function killGroup(proc, signal) {
  try {
    process.kill(-proc.pid, signal);
  } catch {
    try {
      proc.kill(signal);
    } catch {
      /* 进程已经退出 */
    }
  }
}

const LOGIN_TIMEOUT_DEFAULT_MS = 240_000;
const LOGIN_TIMEOUT_MIN_MS = 30_000;
const LOGIN_TIMEOUT_MAX_MS = 20 * 60 * 1000;

// 登录超时来自请求体，必须先夹到固定区间再交给 setTimeout：
// 这里刻意用显式分段返回常量，不用 Math.min/Math.max 透传入参 ——
// 透传会让 CodeQL 的 js/resource-exhaustion 认为定时器时长仍由调用方控制。
function loginTimeoutMs(raw) {
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0) return LOGIN_TIMEOUT_DEFAULT_MS;
  if (value < LOGIN_TIMEOUT_MIN_MS) return LOGIN_TIMEOUT_MIN_MS;
  if (value > LOGIN_TIMEOUT_MAX_MS) return LOGIN_TIMEOUT_MAX_MS;
  return value;
}

function runLoginCase(payload) {
  if (loginRuns.size >= LOGIN_CONCURRENCY) return null;
  const timeoutMs = loginTimeoutMs(payload.timeoutMs);
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'qa-login-'));
  const savePath = path.join(tmpDir, 'storage-out.json');
  let storageStatePath = null;
  if (payload.storageState) {
    storageStatePath = path.join(tmpDir, 'storage-in.json');
    fs.writeFileSync(storageStatePath, JSON.stringify(payload.storageState));
  }
  const input = {
    caseYaml: payload.caseYaml,
    caseId: payload.caseId || null,
    baseUrl: payload.baseUrl || null,
    variables: payload.variables || {},
    secretEnv: payload.secretEnv || {},
    modelEnv: payload.modelEnv || {},
    dataSources: payload.dataSources || {},
    proxy: payload.proxy || null,
    projectId: payload.projectId || null,
    storageStatePath,
    savePath: payload.wantStorage ? savePath : null,
    wantStorage: Boolean(payload.wantStorage),
    timeoutMs,
  };

  const env = { ...process.env };
  for (const key of [
    'HTTP_PROXY',
    'HTTPS_PROXY',
    'ALL_PROXY',
    'http_proxy',
    'https_proxy',
    'all_proxy',
  ]) {
    delete env[key];
  }
  env.PYTHONUNBUFFERED = '1';
  env.PYTHONPATH = backendRoot;

  const proc = spawn(
    process.env.PLAYGROUND_PYTHON || 'python',
    ['-m', 'app.runner.session_cli'],
    {
      cwd: backendRoot,
      env,
      stdio: ['pipe', 'pipe', 'pipe'],
      // 独立进程组：超时时要连 midscene/Chromium 一起杀
      detached: true,
    },
  );
  loginRuns.add(proc);
  proc.stdin.on('error', () => {});
  proc.stdin.end(JSON.stringify(input));

  return new Promise((resolve) => {
    const chunks = [];
    let stderrTail = '';
    let timedOut = false;
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      loginRuns.delete(proc);
      try {
        fs.rmSync(tmpDir, { recursive: true, force: true });
      } catch (error) {
        console.error('cleanup login dir failed:', error?.message ?? error);
      }
      resolve(result);
    };
    const timer = setTimeout(() => {
      timedOut = true;
      killGroup(proc, 'SIGKILL');
    }, timeoutMs);

    proc.stdout.on('data', (chunk) => chunks.push(chunk));
    proc.stderr.on('data', (chunk) => {
      process.stderr.write(chunk);
      stderrTail = (stderrTail + String(chunk)).slice(-2000);
    });
    proc.once('error', (error) => {
      finish({
        ok: false,
        error: `登录进程启动失败：${error?.message ?? error}`,
        storageState: null,
      });
    });
    proc.once('close', (code) => {
      if (timedOut) {
        finish({
          ok: false,
          error: `登录用例执行超时（超过 ${Math.round(timeoutMs / 1000)} 秒）`,
          storageState: null,
        });
        return;
      }
      let result = null;
      const text = Buffer.concat(chunks).toString('utf8');
      for (const line of text.split('\n').reverse()) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        try {
          const parsed = JSON.parse(trimmed);
          if (parsed && typeof parsed.ok === 'boolean') {
            result = parsed;
            break;
          }
        } catch {
          /* 不是结果行 */
        }
      }
      if (!result) {
        finish({
          ok: false,
          error:
            `登录进程异常退出（${code}）` +
            (stderrTail.trim() ? `：${stderrTail.trim()}` : ''),
          storageState: null,
        });
        return;
      }
      finish({
        ok: Boolean(result.ok),
        error: result.error || null,
        storageState: result.storageState || null,
      });
    });
  });
}

function findById(id) {
  return slots.find((record) => record.id === id) ?? null;
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}'));
      } catch (error) {
        reject(error);
      }
    });
    req.on('error', reject);
  });
}

const gateways = slots.map((record) => createGateway(record));

const server = http.createServer(async (req, res) => {
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  try {
    if (req.method === 'GET' && req.url === '/health') {
      res.end(
        JSON.stringify({
          ok: true,
          active: slots.filter((item) => item.child).length,
          slots: SLOTS,
          uiPortBase: UI_PORT_BASE,
        }),
      );
      return;
    }
    if (CONTROL_TOKEN && req.headers['x-playground-token'] !== CONTROL_TOKEN) {
      res.statusCode = 401;
      res.end(JSON.stringify({ error: 'unauthorized' }));
      return;
    }
    if (req.method === 'GET' && req.url === '/sessions') {
      res.end(JSON.stringify({ slots: slots.map(snapshot) }));
      return;
    }
    if (req.method === 'GET' && req.url === '/history') {
      res.end(JSON.stringify({ history }));
      return;
    }
    if (req.method === 'POST' && req.url === '/login-session') {
      const body = await readJson(req);
      if (!body.caseYaml) {
        res.statusCode = 400;
        res.end(JSON.stringify({ error: '缺少登录用例内容' }));
        return;
      }
      const result = await runLoginCase(body);
      if (!result) {
        res.statusCode = 429;
        res.end(JSON.stringify({ error: '登录用例正在准备中，请稍后再试' }));
        return;
      }
      res.end(JSON.stringify(result));
      return;
    }
    if (req.method === 'POST' && req.url === '/sessions') {
      const body = await readJson(req);
      const created = spawnSession(body);
      if (!created) {
        res.statusCode = 429;
        res.end(JSON.stringify({ error: '调试槽位已满' }));
        return;
      }
      res.end(JSON.stringify(created));
      return;
    }
    const completed = req.url.match(/^\/sessions\/([^/]+)\/completed$/);
    if (req.method === 'POST' && completed) {
      const record = findById(decodeURIComponent(completed[1]));
      if (record) record.completedAt = Date.now();
      res.end(JSON.stringify({ ok: true, active: Boolean(record) }));
      return;
    }
    const keepalive = req.url.match(/^\/sessions\/([^/]+)\/keepalive$/);
    if (req.method === 'POST' && keepalive) {
      const record = findById(decodeURIComponent(keepalive[1]));
      if (record) touch(record);
      res.end(JSON.stringify({ ok: true, active: Boolean(record) }));
      return;
    }
    const closeMatch = req.url.match(/^\/sessions\/([^/]+)$/);
    if (req.method === 'DELETE' && closeMatch) {
      const record = findById(decodeURIComponent(closeMatch[1]));
      if (record) await stopSlot(record, 'closed');
      res.end(JSON.stringify({ ok: true }));
      return;
    }
    res.statusCode = 404;
    res.end(JSON.stringify({ error: 'not found' }));
  } catch (error) {
    // 详情只进容器日志，不回给调用方：异常消息可能带路径/栈信息（CodeQL js/stack-trace-exposure）
    console.error('[playground] request failed:', error);
    res.statusCode = 500;
    res.end(JSON.stringify({ error: 'internal error, see playground container logs' }));
  }
});

async function shutdown() {
  await stopAll();
  for (const gateway of gateways) gateway.close();
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 3000).unref();
}

process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);

cleanupStaleDirs();
// 页面的心跳负责续命；同时兜底空闲超时和单会话最长时长
const sweepMs = Math.min(
  60000,
  Math.max(
    5000,
    Math.min(IDLE_TIMEOUT_MS, MAX_SESSION_MS, COMPLETED_TIMEOUT_MS) / 4,
  ),
);
setInterval(() => {
  const now = Date.now();
  for (const record of slots) {
    if (!record.child || record.state.status !== 'ready') continue;
    if (record.completedAt && now - record.completedAt > COMPLETED_TIMEOUT_MS) {
      console.log(`slot ${record.slot} completed timeout, closing`);
      void stopSlot(record, 'completed-timeout');
      continue;
    }
    if (now - record.lastActivityAt > IDLE_TIMEOUT_MS) {
      console.log(`slot ${record.slot} idle timeout, closing`);
      void stopSlot(record, 'idle-timeout');
      continue;
    }
    const started = Date.parse(record.state.startedAt || '');
    if (started && now - started > MAX_SESSION_MS) {
      console.log(`slot ${record.slot} max duration, closing`);
      void stopSlot(record, 'max-duration');
    }
  }
}, sweepMs).unref();

server.listen(CONTROL_PORT, '0.0.0.0', () => {
  console.log(
    `playground control listening on ${CONTROL_PORT}, slots ${SLOTS} on ui ${UI_PORT_BASE}+`,
  );
});