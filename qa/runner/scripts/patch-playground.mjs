// 去掉 Midscene Playground 开源 UI 里的品牌展示（只改静态产物，不动逻辑）。
// 在 npm ci 之后运行；Dockerfile.worker 构建时也会执行。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const staticDir = path.resolve(
  here,
  '../node_modules/@midscene/playground/static',
);

const INJECT_MARKER = '<!-- qa-playground-inject -->';
const INJECTED_SCRIPT = `${INJECT_MARKER}<script>(function(){
  var params = new URLSearchParams(location.search);
  var initial = params.get('qa_prompt');
  if (initial) {
    // 重放结束后把目标步骤预填回输入框，方便改措辞重跑
    var tries = 0;
    var timer = setInterval(function(){
      var el = document.querySelector('textarea[placeholder*="want to do"]') || document.querySelector('textarea');
      if (el) {
        var setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
        setter.call(el, initial);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        clearInterval(timer);
      }
      if (++tries > 60) clearInterval(timer);
    }, 200);
  }
  function post(msg){
    try { window.parent.postMessage(msg, '*'); } catch (e) {}
  }
  post({ type: 'qa-playground-ready' });
  var started = false;
  var stopped = false;
  var activeRequestId = null;
  function newRequestId(){
    return 'qa-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
  }
  // 停止当前重放：中断正在跑的那一条 /execute，后续步骤不再执行。
  // 底层 Playground 的取消接口会把 agent 重建，浏览器页面本身保留。
  async function stopReplay(){
    stopped = true;
    var requestId = activeRequestId;
    if (!requestId) return;
    try {
      await fetch('/cancel/' + encodeURIComponent(requestId), { method: 'POST' });
    } catch (e) {
      // 请求刚好结束或已取消，忽略
    }
  }
  function sleep(ms){ return new Promise(function(r){ setTimeout(r, ms); }); }
  // 前序步骤由调试台自己的 agent 依次执行：和手动调试走同一个 /execute，
  // 状态留在同一个浏览器里，用户看得见也能随时关闭会话中断。
  async function call(item){
    // 自己生成 requestId 并随 /execute 传下去，停止时才能精确定位这条请求
    var requestId = newRequestId();
    activeRequestId = requestId;
    var body = { type: item.type, prompt: item.prompt, requestId: requestId };
    if (item.params && typeof item.params === 'object') body.params = item.params;
    try {
      for (var attempt = 0; attempt < 40; attempt++) {
        var res = await fetch('/execute', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        var data = null;
        try { data = await res.json(); } catch (e) {}
        var err = (data && data.error) || '';
        // agent 还没随 UI 初始化好时返回 409，等一下再发
        if (res.status === 409 && /No active session/i.test(err)) {
          await sleep(500);
          continue;
        }
        if (!res.ok || err) throw new Error(err || ('执行失败：HTTP ' + res.status));
        return data;
      }
      throw new Error('调试台还没有就绪，无法执行前序步骤');
    } finally {
      if (activeRequestId === requestId) activeRequestId = null;
    }
  }
  // 返回 'ok' / 'skip'；真正的失败用抛异常表示
  async function execItem(item){
    if (item.type === 'sleep') {
      await sleep(Number(item.ms) || 1000);
      return 'ok';
    }
    if (item.type === 'skip' || item.type === 'unsupported') {
      return 'skip';
    }
    await call(item);
    return 'ok';
  }
  async function run(prompts, startIndex){
    var total = prompts.length;
    for (var i = Number(startIndex) || 0; i < total; i++) {
      if (stopped) {
        post({ type: 'qa-prefix-done', stopped: true, resumeFrom: i });
        return;
      }
      var item = prompts[i] || {};
      post({ type: 'qa-prefix-progress', index: i, total: total, node: item.node, status: 'start' });
      try {
        var status = await execItem(item);
        post({
          type: 'qa-prefix-progress',
          index: i,
          total: total,
          node: item.node,
          status: status,
          error: status === 'skip' ? (item.reason || '该步骤需要在执行器里执行，已跳过') : undefined,
        });
      } catch (error) {
        var message = String((error && error.message) || error);
        if (stopped) {
          post({ type: 'qa-prefix-progress', index: i, total: total, node: item.node, status: 'stopped', error: '已停止重放' });
          post({ type: 'qa-prefix-done', stopped: true, resumeFrom: i });
          return;
        }
        post({ type: 'qa-prefix-progress', index: i, total: total, node: item.node, status: 'fail', error: message });
        post({ type: 'qa-prefix-done', error: message });
        return;
      }
    }
    post({ type: 'qa-prefix-done', stopped: stopped });
  }
  async function runOne(item, index, total){
    post({ type: 'qa-prefix-progress', index: index, total: total, node: item.node, status: 'start' });
    try {
      var status = await execItem(item);
      post({
        type: 'qa-prefix-progress',
        index: index,
        total: total,
        node: item.node,
        status: status,
        error: status === 'skip' ? (item.reason || '该步骤需要在执行器里执行，已跳过') : undefined,
      });
    } catch (error) {
      var message = String((error && error.message) || error);
      if (stopped) {
        post({ type: 'qa-prefix-progress', index: index, total: total, node: item.node, status: 'stopped', error: '已停止重放' });
        post({ type: 'qa-prefix-done', stopped: true, resumeFrom: index });
        return;
      }
      post({ type: 'qa-prefix-progress', index: index, total: total, node: item.node, status: 'fail', error: message });
    }
  }
  var currentPrompts = [];
  window.addEventListener('message', function(event){
    var data = event && event.data;
    if (!data) return;
    if (data.type === 'qa-prefix' && !started) {
      started = true;
      currentPrompts = Array.isArray(data.prompts) ? data.prompts : [];
      run(currentPrompts);
      return;
    }
    if (data.type === 'qa-exec' && data.item) {
      runOne(data.item, Number(data.index) || 0, currentPrompts.length || 1);
      return;
    }
    if (data.type === 'qa-stop') {
      stopReplay();
      return;
    }
    if (data.type === 'qa-resume') {
      stopped = false;
      run(currentPrompts, Math.max(0, Number(data.from) || 0));
    }
  });
  var origFetch = window.fetch;
  window.fetch = function(input, init){
    var url = typeof input === 'string' ? input : (input && input.url) || '';
    var body = init && init.body;
    var promise = origFetch.apply(this, arguments);
    if (url.indexOf('/execute') !== -1 && body) {
      promise.then(function(res){
        return res.clone().text().then(function(text){
          var data = null;
          try { data = JSON.parse(text); } catch (e) {}
          if (!data || data.error) return;
          var req = null;
          try { req = JSON.parse(body); } catch (e) {}
          var prompt = req && req.prompt;
          if (prompt && typeof prompt === 'object') prompt = prompt.prompt;
          if (typeof prompt === 'string' && prompt.trim()) {
            post({ type: 'qa-playground-result', prompt: prompt });
          }
        });
      }).catch(function(){});
    }
    return promise;
  };
})();</script>`;

const JS_REPLACEMENTS = [
  [
    'alt:"Midscene_logo",src:o?n:r',
    'alt:"",src:o?n:r,style:{display:"none"}',
  ],
  ['Welcome to Midscene.js Playground!', '开始调试'],
  [
    'This is a panel for experimenting and testing Midscene.js features.',
    '在这里用自然语言操作当前页面。',
  ],
  [
    'You can use natural language instructions to operate the ${e}, such as clicking buttons, filling in forms, querying information, etc.',
    '执行器会按指令操作当前页面，例如点击按钮、填写表单、查询信息。',
  ],
  [
    'Please enter your instructions in the input box below to start experiencing.',
    '请在下方输入框输入指令开始调试。',
  ],
  [
    'githubUrl:o="https://github.com/web-infra-dev/midscene",helpUrl:i="https://www.midscenejs.com/platforms/web#chrome-extension"',
    'githubUrl:o="",helpUrl:i=""',
  ],
  // 离线页（会话未启动时 iframe 会看到）也去掉品牌
  ['offlineTitle:A="Midscene Playground"', 'offlineTitle:A="调试台"'],
  ['offlineStatusText:d="Server offline..."', 'offlineStatusText:d="服务未启动"'],
];

function patchFile(file, replacements) {
  const original = fs.readFileSync(file, 'utf8');
  let next = original;
  for (const [from, to] of replacements) {
    next = next.split(from).join(to);
  }
  if (next !== original) {
    fs.writeFileSync(file, next);
    return true;
  }
  return false;
}

if (!fs.existsSync(staticDir)) {
  console.log('playground static not found, skip');
  process.exit(0);
}

let changed = 0;

// Playground 的 /execute 只把 params 交给结构化动作，aiAct 这类提示词接口拿不到
// params，平台 upload 节点依赖的 fileChooserAccept 会被丢掉。这里给 /execute
// 的 executeAction 调用补一个选项，调试台重放上传步骤时才能真的选中文件。
const EXECUTE_ANCHOR =
  /(await (?:\(0, [\w$.]+\)|[\w$.]+)\(agent, type, actionSpace, value, \{\n)(\s+requestId,\n)/;
for (const file of [
  path.resolve(staticDir, '../dist/lib/server.js'),
  path.resolve(staticDir, '../dist/es/server.mjs'),
]) {
  if (!fs.existsSync(file)) continue;
  const original = fs.readFileSync(file, 'utf8');
  const accepted = 'fileChooserAccept: params && params.fileChooserAccept,';
  const allowed = 'fileChooserAllowedDir: params && params.fileChooserAllowedDir,';
  // 已经打过补丁的镜像只补缺的那一行：0.6.25 只注入了 fileChooserAccept，
  // 模型改走 registerFileChooserAccept 时需要文件白名单目录，否则上传必失败。
  if (original.includes(accepted) && original.includes(allowed)) continue;
  if (original.includes(accepted)) {
    const existingIndent = original.match(/^[ \t]*(?=fileChooserAccept: params)/m)?.[0] ?? '';
    fs.writeFileSync(file, original.replace(accepted, `${accepted}\n${existingIndent}${allowed}`));
    changed += 1;
    continue;
  }
  if (!EXECUTE_ANCHOR.test(original)) {
    throw new Error(`playground /execute 补丁锚点丢失，升级 midscene 后需更新补丁：${file}`);
  }
  fs.writeFileSync(
    file,
    original.replace(EXECUTE_ANCHOR, (_match, head, requestIdLine) => {
      const indent = requestIdLine.match(/^\s*/)[0];
      return (
        head +
        requestIdLine +
        `${indent}${accepted}\n` +
        `${indent}${allowed}\n`
      );
    }),
  );
  changed += 1;
}

const html = path.join(staticDir, 'index.html');
if (fs.existsSync(html)) {
  const original = fs.readFileSync(html, 'utf8');
  let next = original.replace(/<title>[^<]*<\/title>/, '<title>调试台</title>');
  // 隐藏开源品牌入口；顶部只剩被隐藏的图标时整条 header 也去掉，避免留白
  const style =
    '<style>' +
    '.anticon-github,.anticon-question-circle,.anticon-setting{display:none!important}' +
    'button:has(>.anticon-github),button:has(>.anticon-question-circle),' +
    'button:has(>.anticon-setting),a:has(.anticon-github)' +
    '{display:none!important}' +
    '.playground-panel-header{display:none!important}' +
    '</style>';
  const existing = /<style>[^<]*anticon-github[^<]*<\/style>/;
  next = existing.test(next)
    ? next.replace(existing, style)
    : next.replace('</head>', style + '</head>');
  // 先移除旧版本注入（含早期没有 marker 的版本），保证重复运行也能更新脚本
  if (next.includes(INJECT_MARKER)) {
    next = next.replace(
      new RegExp(`${INJECT_MARKER}[\\s\\S]*?</script>`),
      '',
    );
  }
  next = next.replace(
    /<script>\(function\(\)\{[\s\S]*?qa_prompt[\s\S]*?\}\)\(\);?<\/script>/,
    '',
  );
  next = next.replace('</head>', INJECTED_SCRIPT + '</head>');
  if (next !== original) {
    fs.writeFileSync(html, next);
    changed += 1;
  }
}

// 静态 UI 的入口在 static/index.html，资源在 static/static/{js,css}
const jsDir = path.join(staticDir, 'static', 'js');
if (fs.existsSync(jsDir)) {
  for (const name of fs.readdirSync(jsDir)) {
    if (!name.endsWith('.js')) continue;
    if (patchFile(path.join(jsDir, name), JS_REPLACEMENTS)) changed += 1;
  }
}
const nestedHtml = path.join(staticDir, 'static', 'index.html');
if (fs.existsSync(nestedHtml)) {
  patchFile(nestedHtml, [['<title>Midscene Playground</title>', '<title>调试台</title>']]);
}

console.log(`playground patched: ${changed} file(s)`);