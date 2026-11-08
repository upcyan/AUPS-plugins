// 运行真实 domainproxy 前端插件，验证三分区渲染、交互与调用契约。
// 关键语义与 test_remotedebug_ui.cjs 一致：核心把 `view` 暴露为 DOM 元素。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(
  path.join(__dirname, '../plugins/domainproxy/frontend.js'), 'utf8');

const escape = value => String(value ?? '').replace(/[&<>"']/g,
  c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/** 极简 DOM 替身：只实现插件真正用到的那部分 API。 */
function makeElement(id) {
  return {
    id, innerHTML: '', textContent: '', value: '', checked: false, disabled: false,
    style: {}, dataset: {},
    focus() {}, closest() { return null; },
  };
}

function makeContext({ status, sites, presets, apiError } = {}) {
  const view = makeElement('view');
  const elements = { view };
  for (const id of ['dpDomain', 'dpPrefix', 'dpPort', 'dpBackend', 'dpSecret', 'dpPublic',
                    'dpUser', 'dpPass', 'dpSiteHost', 'dpSiteProfile', 'dpSiteExtra',
                    'dpSiteAlias', 'dpSiteClean', 'dpSiteJs', 'dpPresetHint',
                    'dpU1', 'dpU2', 'dpU3', 'dpU4']) {
    elements[id] = makeElement(id);
  }
  const calls = [];
  const context = vm.createContext({
    window: {},
    console,
    view,
    document: {
      getElementById: id => elements[id] || null,
      querySelectorAll: () => [],
      createElement: () => { const el = makeElement('modal'); el.remove = () => {}; return el; },
      body: { appendChild() {} },
      head: { appendChild() {} },
    },
    esc: escape,
    alert: msg => calls.push(['alert', String(msg)]),
    confirm: () => true,
    prompt: (msg, val) => { calls.push(['prompt', String(msg)]); return val; },
    navigator: {},
    setTimeout, clearTimeout,
    encodeURIComponent,
    api: async (method, url, body) => {
      calls.push([method, url, body]);
      if (apiError) throw new Error(apiError);
      if (url === '/api/domainproxy/status') return status;
      if (url === '/api/domainproxy/sites') return { sites: sites || [] };
      if (url === '/api/domainproxy/presets') return presets || {};
      return {};
    },
  });
  vm.runInContext(source, context);
  return { plugin: context.window.AUPS_PLUGINS.domainproxy, view, elements, calls, context };
}

const STATUS = {
  domain: 'proxy.test', prefix: 'p', port: 18765, backend: 'caddy',
  auth_user: 'admin', auth_pass: '', secret_path: '', allow_public: false,
  running: true, auth_set: true,
  backends: [{ name: 'caddy', title: 'Caddy' }, { name: 'nginx', title: 'Nginx' }],
  url: 'https://proxy.test/p/https://github.com/',
  sites: [],
};

const SITES = [
  { host: 'github.com', profile: 'github', clean_path: true, js_rewrite: false,
    extra_hosts: ['api.github.com', 'raw.githubusercontent.com'], aliases: ['www.github.com'] },
  { host: 'registry-1.docker.io', profile: 'registry', clean_path: false, js_rewrite: false,
    extra_hosts: ['auth.docker.io'], aliases: [] },
];

test('open() 总览首屏渲染运行状态与凭据区，不停在加载态', async () => {
  const { plugin, view, calls } = makeContext({ status: STATUS });
  await plugin.open();
  assert.match(view.innerHTML, /域名代理/);
  assert.match(view.innerHTML, /服务运行中/);
  assert.match(view.innerHTML, /站点策略/);
  assert.match(view.innerHTML, /proxy\.test/);
  assert.match(view.innerHTML, /生成随机密码/);
  assert.doesNotMatch(view.innerHTML, /加载中/);
  // 首屏必须拉 /status
  assert.ok(calls.some(([m, u]) => m === 'GET' && u === '/api/domainproxy/status'));
});

test('接口失败时展示错误而不是无声卡住', async () => {
  const { plugin, view } = makeContext({ status: STATUS, apiError: 'boom-503' });
  await plugin.open();
  assert.match(view.innerHTML, /✗/);
  assert.match(view.innerHTML, /boom-503/);
});

test('站点策略分区渲染表格与策略徽章，转义站点数据', async () => {
  const s = JSON.parse(JSON.stringify(SITES));
  s[0].host = '<img src=x onerror=alert(1)>';
  const { plugin, view } = makeContext({ status: STATUS, sites: s });
  await plugin.open('sites');
  assert.match(view.innerHTML, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.doesNotMatch(view.innerHTML, /<img src=x/);
  assert.match(view.innerHTML, /GitHub 专用/);
  assert.match(view.innerHTML, /Registry 透传/);
  assert.match(view.innerHTML, /api\.github\.com/);
  assert.match(view.innerHTML, /添加站点/);
});

test('添加站点弹窗：选 GitHub 预设自动预填关联域并锁定 JS 改写', async () => {
  const { plugin, elements } = makeContext({ status: STATUS, sites: SITES });
  await plugin.open('sites');
  plugin.siteNew();
  // mock DOM 不解析 innerHTML，弹窗初始文案无法断言；直接切预设验证行为
  elements.dpSiteProfile.value = 'github';
  plugin.presetChange(true);
  assert.match(elements.dpPresetHint.textContent, /水合/);
  assert.match(elements.dpSiteExtra.value, /api\.github\.com/);
  assert.equal(elements.dpSiteJs.checked, false);
  assert.equal(elements.dpSiteJs.disabled, true, 'GitHub 预设必须锁定 JS 正文改写');
  assert.equal(elements.dpSiteClean.checked, true, 'GitHub 预设自动开干净路径');
});

test('siteSave 新增走 POST /sites 并携带表单数据', async () => {
  const { plugin, elements, calls } = makeContext({ status: STATUS, sites: SITES });
  await plugin.open('sites');
  plugin.siteNew();
  elements.dpSiteHost.value = 'example.test';
  elements.dpSiteProfile.value = 'generic';
  elements.dpSiteExtra.value = 'a.example.test\n\nb.example.test';
  elements.dpSiteClean.checked = true;
  await plugin.siteSave(null);
  const post = calls.find(([m, u]) => m === 'POST' && u === '/api/domainproxy/sites');
  assert.ok(post, '必须 POST /api/domainproxy/sites');
  assert.equal(post[2].host, 'example.test');
  // vm Realm 数组 → Array.from 转本地数组再比较
  assert.deepEqual(Array.from(post[2].extra_hosts), ['a.example.test', 'b.example.test']);
  assert.equal(post[2].clean_path, true);
});

test('siteSave 编辑走 PUT /sites/{host}，host 编码进 URL', async () => {
  const { plugin, calls } = makeContext({ status: STATUS, sites: SITES });
  await plugin.open('sites');
  plugin.siteEdit('github.com');
  await plugin.siteSave('github.com');
  const put = calls.find(([m, u]) => m === 'PUT' && u === '/api/domainproxy/sites/github.com');
  assert.ok(put, '必须 PUT /api/domainproxy/sites/github.com');
  assert.equal(typeof put[2].profile, 'string');
});

test('siteDelete 先 confirm 再 DELETE', async () => {
  const { plugin, calls } = makeContext({ status: STATUS, sites: SITES });
  await plugin.open('sites');
  await plugin.siteDelete('github.com');
  const del = calls.find(([m, u]) => m === 'DELETE' && u === '/api/domainproxy/sites/github.com');
  assert.ok(del, '必须 DELETE /api/domainproxy/sites/github.com');
});

test('使用说明分区渲染 docker mirror 与 curl 示例', async () => {
  const { plugin, view } = makeContext({ status: STATUS, sites: SITES });
  await plugin.open('main');   // 先加载 status（usage 示例使用真实域名/前缀）
  await plugin.open('usage');
  assert.match(view.innerHTML, /registry-mirrors/);
  assert.match(view.innerHTML, /docker login/);
  assert.match(view.innerHTML, /curl -u/);
  assert.match(view.innerHTML, /proxy\.test/);
});

test('分区导航 go() 正常分发', async () => {
  const { plugin, view } = makeContext({ status: STATUS, sites: SITES });
  await plugin.open('main');
  await plugin.go('usage');
  assert.match(view.innerHTML, /使用说明/);
  await plugin.go('sites');
  assert.match(view.innerHTML, /站点策略/);
});

test('导出契约保持核心所需形状', () => {
  const { plugin } = makeContext({ status: STATUS });
  assert.equal(plugin.title, '域名代理');
  assert.ok(Array.isArray(plugin.sections));
  // vm Realm 数组原型不同 → Array.from 转本地数组
  assert.deepEqual(Array.from(plugin.sections).map(s => s.id), ['main', 'sites', 'usage']);
  for (const fn of ['open', 'go', 'main', 'sites', 'usage', 'save', 'stopSvc', 'resetAuth',
                    'copyUrl', 'copyEl', 'siteNew', 'siteEdit', 'siteSave', 'siteDelete',
                    'closeSiteModal', 'presetChange']) {
    assert.equal(typeof plugin[fn], 'function', `缺少导出：${fn}`);
  }
});

test('保存配置 POST /config 携带全部表单字段', async () => {
  const { plugin, elements, calls } = makeContext({ status: STATUS });
  await plugin.open('main');
  elements.dpDomain.value = 'p.example.com';
  elements.dpPrefix.value = 'x';
  elements.dpPort.value = '28765';
  elements.dpSecret.value = '';
  elements.dpPass.value = 'newpass';
  await plugin.save(null);
  const post = calls.find(([m, u]) => m === 'POST' && u === '/api/domainproxy/config');
  assert.ok(post);
  assert.equal(post[2].domain, 'p.example.com');
  assert.equal(post[2].prefix, 'x');
  assert.equal(post[2].port, 28765);
  assert.equal(post[2].auth_pass, 'newpass');
});
