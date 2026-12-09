/* AUPS 插件：powerharness — 在面板内直接使用 DeepSeek Harness
 * 由「插件中心」按需加载并注册到 window.AUPS_PLUGINS。
 * 插件名无连字符，但为与其它插件保持一致，内联事件仍用括号访问。
 */
window.AUPS_PLUGINS = window.AUPS_PLUGINS || {};
window.AUPS_PLUGINS['powerharness'] = (function () {
  const NS = "AUPS_PLUGINS['powerharness'].";
  let section = 'console';
  let pollTimer = null;
  let lastStatus = null;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function base() {
    const m = location.pathname.match(/^\/([^/]+)\//);
    return m ? '/' + m[1] : '';
  }

  function token() {
    try { return localStorage.getItem('aup_token') || ''; } catch (e) { return ''; }
  }

  async function api(method, path, body) {
    const opt = { method: method, headers: { 'X-Auth-Token': token() } };
    if (body !== undefined) {
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body);
    }
    const r = await fetch(base() + path, opt);
    let data = null;
    try { data = await r.json(); } catch (e) { data = null; }
    if (!r.ok) {
      const msg = (data && data.detail) || ('HTTP ' + r.status);
      throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
    }
    return data;
  }

  function navHtml() {
    return `<div class="secnav">
      <button class="${section === 'console' ? 'on' : ''}" onclick="${NS}go('console')">控制台</button>
      <button class="${section === 'status' ? 'on' : ''}" onclick="${NS}go('status')">运行状态</button>
      <button class="${section === 'settings' ? 'on' : ''}" onclick="${NS}go('settings')">设置</button>
    </div>`;
  }

  function stopTimer() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

  function go(s) {
    section = s || section;
    stopTimer();
    if (section === 'status') statusTab();
    else if (section === 'settings') settingsTab();
    else consoleTab();
  }

  /* ---------- 控制台：iframe 内嵌 ---------- */

  function consoleTab() {
    const view = document.getElementById('view');
    // iframe 必须用绝对路径，不能用 base() 拼：安全入口开启后 WS 的鉴权
    // 走 query token，而 iframe 里的子页面是 DSH 自己发的请求，与我们无关。
    const src = '/api/powerharness/frame/?token=' + encodeURIComponent(token());
    view.innerHTML = navHtml() + `
      <div class="card" style="padding:0;overflow:hidden">
        <div class="row" style="padding:10px 14px;border-bottom:1px solid var(--line);align-items:center;gap:8px">
          <span id="phFrameState" class="mut" style="font-size:12px">正在加载…</span>
          <span class="spacer" style="flex:1"></span>
          <button class="ghost" onclick="${NS}reloadFrame()">刷新界面</button>
          <button class="ghost" onclick="${NS}openFull()">新窗口打开</button>
        </div>
        <iframe id="phFrame" src="${esc(src)}"
          style="width:100%;height:calc(100vh - 190px);border:0;display:block;background:var(--bg)"
          allow="clipboard-read; clipboard-write"></iframe>
      </div>`;

    const frame = document.getElementById('phFrame');
    const state = document.getElementById('phFrameState');
    if (frame && state) {
      frame.addEventListener('load', () => {
        state.textContent = '已加载';
        state.className = 'ok';
      });
      frame.addEventListener('error', () => {
        state.textContent = '加载失败，请到「运行状态」查看实例是否在运行';
        state.className = 'bad';
      });
    }

    // 实例没起来时给一句明确的话，而不是让用户对着空白 iframe 猜
    api('GET', '/api/powerharness/status').then(st => {
      lastStatus = st;
      if (!st.running && state) {
        state.textContent = st.installed
          ? '实例未运行，正在自动启动…'
          : '运行时尚未安装，请到「运行状态」安装';
        state.className = 'mut';
        if (st.installed) autoStart();
      }
    }).catch(() => {});
  }

  async function autoStart() {
    try {
      await api('POST', '/api/powerharness/start');
      reloadFrame();
    } catch (e) { /* 状态页会显示具体原因 */ }
  }

  function reloadFrame() {
    const f = document.getElementById('phFrame');
    const st = document.getElementById('phFrameState');
    if (!f) return;
    if (st) { st.textContent = '正在加载…'; st.className = 'mut'; }
    f.src = '/api/powerharness/frame/?token=' + encodeURIComponent(token()) + '&_t=' + Date.now();
  }

  function openFull() {
    window.open('/api/powerharness/frame/?token=' + encodeURIComponent(token()), '_blank');
  }

  /* ---------- 运行状态 ---------- */

  async function statusTab() {
    const view = document.getElementById('view');
    view.innerHTML = navHtml() + '<div class="card"><div class="mut">读取中…</div></div>';
    await renderStatus();
    stopTimer();
    pollTimer = setInterval(renderStatus, 3000);
  }

  async function renderStatus() {
    const view = document.getElementById('view');
    if (!view || section !== 'status') { stopTimer(); return; }
    let st, ins;
    try {
      st = await api('GET', '/api/powerharness/status');
      ins = await api('GET', '/api/powerharness/install');
      lastStatus = st;
    } catch (e) {
      view.innerHTML = navHtml() + `<div class="card"><span class="bad">读取失败：${esc(e.message)}</span></div>`;
      return;
    }

    const dot = st.running ? '<span class="ok">运行中</span>' : '<span class="bad">未运行</span>';
    const install = st.installed
      ? '<span class="ok">已安装</span>'
      : '<span class="bad">未安装</span>';

    let installBlock = '';
    if (!st.installed || ins.running) {
      const bar = ins.running ? '<div class="mut" style="font-size:12px;margin-top:6px">正在安装，约需数分钟（依赖体积较大）…</div>' : '';
      const msg = ins.message ? `<div class="mut" style="font-size:12px;margin-top:6px">${esc(ins.message)}</div>` : '';
      const tail = (ins.tail && ins.tail.length)
        ? `<pre style="max-height:180px;overflow:auto;font-size:11px;line-height:1.6;background:var(--bg-soft);padding:10px;border-radius:8px;margin-top:8px">${esc(ins.tail.slice(-15).join('\n'))}</pre>`
        : '';
      installBlock = `<div class="card"><h2>运行时</h2>
        <div class="row"><button onclick="${NS}install()" ${ins.running ? 'disabled' : ''}>${ins.running ? '安装中…' : '安装 / 更新运行时'}</button></div>
        ${bar}${msg}${tail}</div>`;
    }

    const logs = (st.logs || []).slice(-25).join('\n');
    view.innerHTML = navHtml() + `
      <div class="card"><h2>实例</h2>
        <table style="width:100%;font-size:13px;border-collapse:collapse">
          <tr><td style="width:110px" class="mut">状态</td><td>${dot}</td></tr>
          <tr><td class="mut">运行时</td><td>${install}</td></tr>
          <tr><td class="mut">端口</td><td>${st.port || '—'}</td></tr>
          <tr><td class="mut">PID</td><td>${st.pid || '—'}</td></tr>
          <tr><td class="mut">Node</td><td>${esc(st.node || '未找到')}</td></tr>
          <tr><td class="mut">数据目录</td><td style="word-break:break-all">${esc(st.data_dir || '')}</td></tr>
        </table>
        <div class="row" style="margin-top:10px">
          <button onclick="${NS}start()" ${st.running ? 'disabled' : ''}>启动</button>
          <button class="ghost" onclick="${NS}stop()" ${st.running ? '' : 'disabled'}>停止</button>
          <button class="ghost" onclick="${NS}restart()" ${st.running ? '' : 'disabled'}>重启</button>
        </div>
        ${st.error ? `<div class="bad" style="margin-top:8px;font-size:12px">${esc(st.error)}</div>` : ''}
      </div>
      ${installBlock}
      <div class="card"><h2>最近日志</h2>
        <pre style="max-height:260px;overflow:auto;font-size:11px;line-height:1.6;background:var(--bg-soft);padding:10px;border-radius:8px">${esc(logs || '（暂无）')}</pre>
      </div>`;
  }

  async function install() {
    try {
      await api('POST', '/api/powerharness/install');
      renderStatus();
    } catch (e) { alert('安装启动失败：' + e.message); }
  }

  async function start() {
    try { await api('POST', '/api/powerharness/start'); renderStatus(); }
    catch (e) { alert('启动失败：' + e.message); }
  }

  async function stop() {
    try { await api('POST', '/api/powerharness/stop'); renderStatus(); }
    catch (e) { alert('停止失败：' + e.message); }
  }

  async function restart() {
    try { await api('POST', '/api/powerharness/restart'); renderStatus(); }
    catch (e) { alert('重启失败：' + e.message); }
  }

  /* ---------- 设置 ---------- */

  async function settingsTab() {
    const view = document.getElementById('view');
    let cfg;
    try {
      cfg = await api('GET', '/api/powerharness/settings');
    } catch (e) {
      view.innerHTML = navHtml() + `<div class="card"><span class="bad">读取失败：${esc(e.message)}</span></div>`;
      return;
    }
    view.innerHTML = navHtml() + `
      <div class="card"><h2>实例设置</h2>
        <div class="set-row">
          <label class="set-label">监听端口</label>
          <div class="set-field">
            <input id="phPort" type="number" class="w-sm" value="${cfg.port || 0}" placeholder="0 = 自动">
            <div class="mut set-hint">0 表示自动挑选空闲端口；修改后需重启实例。</div>
          </div>
        </div>
        <div class="set-row">
          <label class="set-label">数据目录</label>
          <div class="set-field">
            <input id="phDataDir" value="${esc(cfg.data_dir || '')}" placeholder="留空使用插件默认目录">
            <div class="mut set-hint">DSH 的 DSH_HOME，存放会话与凭据。留空为插件 data/dsh-home。</div>
          </div>
        </div>
        <div class="set-row">
          <label class="set-label">Node 路径</label>
          <div class="set-field">
            <input id="phNode" value="${esc(cfg.node_bin || '')}" placeholder="留空自动探测">
            <div class="mut set-hint">留空时依次查找 PATH、/var/apps/nodejs_v*。</div>
          </div>
        </div>
        <div class="set-row">
          <label class="set-label">npm 源</label>
          <div class="set-field">
            <input id="phRegistry" value="${esc(cfg.npm_registry || '')}" placeholder="留空使用 npm 默认源">
            <div class="mut set-hint">国内网络可用镜像源，如 https://registry.npmmirror.com</div>
          </div>
        </div>
        <div class="set-row">
          <label class="set-label">自动启动</label>
          <div class="set-field">
            <label class="pc-chk"><input id="phAuto" type="checkbox" ${cfg.auto_start ? 'checked' : ''}> 打开页面时自动启动实例</label>
          </div>
        </div>
        <div class="row" style="margin-top:12px">
          <button onclick="${NS}saveSettings()">保存</button>
        </div>
      </div>`;
  }

  async function saveSettings() {
    const body = {
      port: parseInt(document.getElementById('phPort').value || '0', 10) || 0,
      data_dir: document.getElementById('phDataDir').value.trim(),
      node_bin: document.getElementById('phNode').value.trim(),
      npm_registry: document.getElementById('phRegistry').value.trim(),
      auto_start: document.getElementById('phAuto').checked,
    };
    try {
      await api('POST', '/api/powerharness/settings', body);
      alert('已保存');
    } catch (e) { alert('保存失败：' + e.message); }
  }

  /* ---------- 总览卡片 ---------- */

  window.AUPS_CARDS = window.AUPS_CARDS || {};
  window.AUPS_CARDS['powerharness.status'] = {
    title: 'PowerHarness',
    source: 'powerharness',
    minW: 1, maxW: 3, w: 1,
    minH: 1, maxH: 2, h: 1,
    refresh: 20,
    render: async function (body) {
      let st = null;
      try { st = await api('GET', '/api/powerharness/status'); }
      catch (e) { st = null; }
      if (!st) {
        body.innerHTML = '<span class="mut">未登录或接口不可用</span>';
        return;
      }
      const dot = st.running ? '🟢' : '⚪';
      const label = st.running ? '运行中' : (st.installed ? '未运行' : '未安装');
      body.innerHTML =
        '<div style="display:flex;gap:16px;margin-bottom:6px">' +
          '<div><div style="font-size:22px;font-weight:600">' + dot + '</div>' +
          '<div class="mut" style="font-size:11px">' + label + '</div></div>' +
          (st.port ? '<div><div style="font-size:22px;font-weight:600">' + st.port + '</div>' +
                     '<div class="mut" style="font-size:11px">端口</div></div>' : '') +
        '</div>' +
        '<div class="mut" style="font-size:12px">' +
          (st.running ? '点击进入控制台' : (st.installed ? '到「运行状态」启动' : '到「运行状态」安装运行时')) +
        '</div>';
    },
  };

  return {
    title: 'PowerHarness',
    sections: [
      { id: 'console', title: '控制台' },
      { id: 'status', title: '运行状态' },
      { id: 'settings', title: '设置' },
    ],
    go: go,
    open: function (s) { go(s || 'console'); },
    consoleTab, statusTab, settingsTab,
    reloadFrame, openFull, install, start, stop, restart, saveSettings,
  };
})();
