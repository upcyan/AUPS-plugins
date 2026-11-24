/* 远程终端插件前端：多标签 xterm.js（SSH 远程主机 + 本机 shell）。
 * 部署为 aups/web/static/plugins/terminal.js，依赖核心全局 api / esc / toast / view。
 *
 * 设计要点（沿用飞牛终端踩过的坑）：
 * - 每个标签一条 WebSocket、一个 PTY 会话；会话与连接解耦，断线重连用 session 参数 attach。
 * - fit 之后立刻上报 cols/rows：尺寸不同步会让 shell 按错误宽度排版。
 * - 附着已有会话时先 reset 再等服务端回放历史，避免新旧画面叠加。
 */
window.AUPS_PLUGINS = window.AUPS_PLUGINS || {};
window.AUPS_PLUGINS.terminal = (function () {
  const P = 'AUPS_PLUGINS.terminal.';
  /* 生成 onclick 属性：参数用 HTML 实体包住单引号，避免多层引号转义出错 */
  function oc(fn, arg) {
    const a = arg === undefined ? '' : "&#39;" + esc(String(arg)) + "&#39;";
    return 'onclick="' + P + fn + '(' + a + ')"';
  }
  const THEMES = {
    '深色 Dark': { background:'#16181d', foreground:'#d8dee9', cursor:'#4fc3f7', selectionBackground:'#3a465c' },
    '黑绿 Linux': { background:'#000000', foreground:'#cfcfcf', cursor:'#28c840', selectionBackground:'#215b2b' },
    'Solarized Dark': { background:'#002b36', foreground:'#839496', cursor:'#93a1a1', selectionBackground:'#274642' },
    'Solarized Light': { background:'#fdf6e3', foreground:'#657b83', cursor:'#586e75', selectionBackground:'#eee8d5' },
    'Dracula': { background:'#282a36', foreground:'#f8f8f2', cursor:'#ff79c6', selectionBackground:'#44475a' },
    'Nord': { background:'#2e3440', foreground:'#d8dee9', cursor:'#88c0d0', selectionBackground:'#434c5e' },
    '浅色 Light': { background:'#ffffff', foreground:'#333333', cursor:'#0064c8', selectionBackground:'#b3d7ff' }
  };
  const LS = {
    get: function (k, d) { try { const v = localStorage.getItem('aups.term.' + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set: function (k, v) { try { localStorage.setItem('aups.term.' + k, JSON.stringify(v)); } catch (e) {} }
  };

  let section = 'main';
  let hosts = [];
  let settings = {};
  let fontSize = LS.get('fontSize', 14);
  let themeName = LS.get('theme', '深色 Dark');
  let tabs = [];
  let activeTab = null;
  let seq = 1;
  let depsReady = null;

  if (!THEMES[themeName]) themeName = '深色 Dark';

  /* ---------------- 依赖加载（xterm.js 随插件安装） ---------------- */
  function loadDeps() {
    if (depsReady) return depsReady;
    depsReady = new Promise(function (resolve, reject) {
      if (window.Terminal && window.FitAddon) { resolve(); return; }
      const css = document.createElement('link');
      css.rel = 'stylesheet';
      css.href = API_BASE + '/api/terminal/assets/xterm.css';
      document.head.appendChild(css);
      const files = [
        ['/api/terminal/assets/xterm.js', function () { return !!window.Terminal; }],
        ['/api/terminal/assets/xterm-addon-fit.js', function () { return !!window.FitAddon; }]
      ];
      let i = 0;
      (function next() {
        if (i >= files.length) { resolve(); return; }
        const [src, probe] = files[i++];
        const s = document.createElement('script');
        s.src = API_BASE + src;
        s.onload = function () { probe() ? next() : reject(new Error('前端资源未就绪: ' + src)); };
        s.onerror = function () { reject(new Error('加载失败: ' + src)); };
        document.head.appendChild(s);
      })();
    });
    return depsReady;
  }

  /* ---------------- 页面骨架 ---------------- */
  function navHtml() {
    const items = [['main', '终端'], ['hosts', '主机'], ['settings', '设置']];
    return '<div class="secnav">' + items.map(function (kv) {
      return '<button class="' + (section === kv[0] ? 'on' : '') + '" onclick="' + P + 'go(\'' + kv[0] + '\')">' + esc(kv[1]) + '</button>';
    }).join('') + '</div>';
  }

  const CSS = '<style>'
    + '.tm-shell{display:flex;flex-direction:column;gap:10px}'
    + '.tm-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center}'
    + '.tm-bar select,.tm-bar input{background:var(--input);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:5px 8px;font-size:12px}'
    + '.tm-tabs{display:flex;gap:4px;overflow-x:auto;border-bottom:1px solid var(--line);padding-bottom:2px}'
    + '.tm-tab{display:flex;align-items:center;gap:6px;padding:5px 10px;border-radius:8px 8px 0 0;font-size:12px;cursor:pointer;color:var(--mut);white-space:nowrap;border:1px solid transparent;border-bottom:none}'
    + '.tm-tab.on{color:var(--fg);background:var(--card);border-color:var(--line)}'
    + '.tm-tab .x{opacity:.55;padding:0 2px}.tm-tab .x:hover{opacity:1;color:var(--bad)}'
    + '.tm-tab .dot{width:6px;height:6px;border-radius:50%;background:var(--bad)}'
    + '.tm-tab .dot.ok{background:var(--ok)}'
    + '.tm-stage{position:relative;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:#16181d;height:calc(100vh - 290px);min-height:320px}'
    + '.tm-pane{position:absolute;inset:0;padding:6px;display:none}.tm-pane.on{display:block}'
    + '.tm-pane .xterm{height:100%}'
    + '.tm-hint{font-size:11px;color:var(--mut)}'
    + '.tm-empty{display:flex;align-items:center;justify-content:center;height:100%;color:var(--mut);font-size:13px;flex-direction:column;gap:10px}'
    + '.tm-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}'
    + '.tm-fld{display:flex;flex-direction:column;gap:4px;font-size:12px}'
    + '.tm-fld input,.tm-fld select{background:var(--input);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:6px 8px}'
    + '.tm-hosts{width:100%;table-layout:fixed}'
    + '.tm-hosts th,.tm-hosts td{text-align:left;padding:8px 10px;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
    + '@media(max-width:640px){.tm-stage{height:calc(100vh - 320px);min-height:260px}}'
    + '</style>';

  /* ---------------- 终端标签 ---------------- */
  function ensureShell() {
    view.innerHTML = navHtml()
      + CSS
      + '<div class="card tm-shell">'
      + '  <div class="tm-bar">'
      + '    <select id="tmHost" title="选择目标"></select>'
      + '    <button id="tmNew">＋ 新建</button>'
      + '    <button class="ghost" id="tmCopy">复制</button>'
      + '    <button class="ghost" id="tmPaste">粘贴</button>'
      + '    <button class="ghost" id="tmFit">重排</button>'
      + '    <span style="flex:1"></span>'
      + '    <select id="tmTheme" title="配色"></select>'
      + '    <button class="ghost" id="tmFMinus" title="缩小字号">A-</button>'
      + '    <button class="ghost" id="tmFPlus" title="放大字号">A+</button>'
      + '  </div>'
      + '  <div class="tm-tabs" id="tmTabs"></div>'
      + '  <div class="tm-stage" id="tmStage"><div class="tm-empty" id="tmEmpty">'
      + '    <div>选择目标后点「＋ 新建」开始</div>'
      + '    <div class="tm-hint">会话与页面解耦：关闭面板/断网后 shell 继续存活，'
      + '    重连自动恢复画面（保留会话开启时）</div>'
      + '  </div></div>'
      + '  <div class="tm-hint" id="tmState"></div>'
      + '</div>';

    const hostSel = document.getElementById('tmHost');
    hostSel.innerHTML = (settings.allow_local === false ? '' : '<option value="local">本机 shell</option>')
      + hosts.map(function (h) {
        return '<option value="' + esc(h.id) + '">' + esc(h.name) + ' · ' + esc(h.user) + '@' + esc(h.host) + '</option>';
      }).join('');
    const themeSel = document.getElementById('tmTheme');
    themeSel.innerHTML = Object.keys(THEMES).map(function (n) {
      return '<option' + (n === themeName ? ' selected' : '') + '>' + esc(n) + '</option>';
    }).join('');

    document.getElementById('tmNew').onclick = function () { newTab(); };
    document.getElementById('tmCopy').onclick = doCopy;
    document.getElementById('tmPaste').onclick = doPaste;
    document.getElementById('tmFit').onclick = function () { if (activeTab) fitAndReport(activeTab); };
    document.getElementById('tmFPlus').onclick = function () { setFontSize(1); };
    document.getElementById('tmFMinus').onclick = function () { setFontSize(-1); };
    themeSel.onchange = function () { themeName = themeSel.value; LS.set('theme', themeName); applyTheme(); };

    window.addEventListener('resize', function () { if (activeTab) fitAndReport(activeTab); });
    if (window.visualViewport) {
      window.visualViewport.addEventListener('resize', function () { if (activeTab) fitAndReport(activeTab); });
    }
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(function () { if (activeTab) fitAndReport(activeTab); });
      ro.observe(document.getElementById('tmStage'));
    }
  }

  function applyTheme() {
    const theme = THEMES[themeName] || THEMES['深色 Dark'];
    tabs.forEach(function (t) { try { t.term.options.theme = theme; } catch (e) {} });
    const stage = document.getElementById('tmStage');
    if (stage) stage.style.background = theme.background;
  }

  function setState(msg) {
    const el = document.getElementById('tmState');
    if (el) el.textContent = msg || '';
  }

  function newTab() {
    const hostSel = document.getElementById('tmHost');
    const host = hostSel ? hostSel.value : 'local';
    if (!host) { toast('请先添加主机', 'info'); return; }
    if (host === 'local' && settings.allow_local === false) { toast('本机终端已关闭', 'info'); return; }
    loadDeps().then(function () { openTab({ host: host }); })
      .catch(function (e) { toast((e && e.message) || '终端组件加载失败', 'error'); });
  }

  function openTab(opts) {
    opts = opts || {};
    const id = seq++;
    const stage = document.getElementById('tmStage');
    const emptyEl = document.getElementById('tmEmpty');
    if (emptyEl) emptyEl.remove();

    const pane = document.createElement('div');
    pane.className = 'tm-pane';
    pane.id = 'tmPane' + id;
    stage.appendChild(pane);

    const term = new window.Terminal({
      fontSize: fontSize,
      fontFamily: '"Cascadia Mono","JetBrains Mono",Menlo,Consolas,"DejaVu Sans Mono",monospace',
      cursorBlink: true,
      scrollback: 5000,
      theme: THEMES[themeName] || THEMES['深色 Dark'],
      allowProposedApi: true
    });
    const fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);

    const tab = { id: id, host: opts.host || 'local', term: term, fit: fit, pane: pane,
                  ws: null, session: opts.session || '', connected: false, closed: false,
                  label: opts.title || (opts.host === 'local' ? '本机' : hostLabel(opts.host)) };
    tabs.push(tab);

    if (opts.session) term.reset();   // 附着：清空本地缓冲，等 service 端回放
    traceTab(tab);
    activate(tab);
    term.open(pane);
    try { fit.fit(); } catch (e) {}

    term.onData(function (d) {
      if (tab.ws && tab.ws.readyState === 1) tab.ws.send(new TextEncoder().encode(d));
    });
    term.onTitleChange(function (t) {
      if (!t) return;
      tab.label = String(t).slice(0, 40);
      paintTab(tab);
    });
    term.attachCustomKeyEventHandler(function (ev) {
      if (ev.type === 'keydown' && ev.ctrlKey && ev.shiftKey) {
        const k = ev.key.toLowerCase();
        if (k === 't') { newTab(); return false; }
        if (k === 'w') { closeTab(tab); return false; }
      }
      return true;
    });

    connect(tab);
    paintTabs();
    setState('正在连接 ' + tab.label + ' …');
  }

  function hostLabel(hid) {
    const h = hosts.filter(function (x) { return x.id === hid; })[0];
    return h ? h.name : hid;
  }

  function traceTab(tab) {
    // 移动端长按兜底复制：触屏 WebView 里 xterm 的选择常常失灵
    let timer = null, start = null;
    tab.pane.addEventListener('touchstart', function (ev) {
      if (ev.touches.length !== 1) return;
      start = { x: ev.touches[0].clientX, y: ev.touches[0].clientY };
      clearTimeout(timer);
      timer = setTimeout(function () {
        const sel = (window.getSelection() && String(window.getSelection())) || '';
        if (!sel && !tab.term.hasSelection()) openCopyWin(tab);
      }, 500);
    }, { passive: true });
    tab.pane.addEventListener('touchmove', function (ev) {
      if (!start || !ev.touches.length) return;
      if (Math.abs(ev.touches[0].clientX - start.x) > 12
       || Math.abs(ev.touches[0].clientY - start.y) > 12) clearTimeout(timer);
    }, { passive: true });
    ['touchend', 'touchcancel'].forEach(function (n) {
      tab.pane.addEventListener(n, function () { clearTimeout(timer); start = null; }, { passive: true });
    });
  }

  function connect(tab) {
    if (tab.closed) return;
    const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    const token = (typeof lsGet === 'function' ? lsGet('aup_token') : localStorage.getItem('aup_token')) || '';
    const cols = (tab.term && tab.term.cols) || 120;
    const rows = (tab.term && tab.term.rows) || 32;
    let url = proto + location.host + API_BASE + '/api/terminal/ws?token=' + encodeURIComponent(token)
      + '&cols=' + cols + '&rows=' + rows;
    if (tab.session) url += '&session=' + encodeURIComponent(tab.session);
    else if (tab.host && tab.host !== 'local') url += '&host=' + encodeURIComponent(tab.host);

    let ws;
    try { ws = new WebSocket(url); } catch (e) {
      setState('无法建立 WebSocket：' + ((e && e.message) || e));
      return;
    }
    ws.binaryType = 'arraybuffer';
    tab.ws = ws;

    ws.onopen = function () {
      tab.connected = true;
      paintTab(tab);
    };
    ws.onmessage = function (ev) {
      if (ev.data instanceof ArrayBuffer) {
        tab.term.write(new Uint8Array(ev.data));
        return;
      }
      let msg = null;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === 'ready') {
        tab.session = msg.id;
        if (msg.title) { tab.label = msg.title; paintTab(tab); }
        setState('已连接 · 会话 ' + msg.id + (msg.replay ? '（回放 ' + Math.round(msg.replay / 1024) + 'KB 历史）' : ''));
        fitAndReport(tab, true);
      } else if (msg.type === 'exit') {
        tab.term.write('\r\n\x1b[31m-- 会话已结束（退出码 ' + msg.code + '）--\x1b[0m\r\n');
        tab.session = '';
        tab.connected = false;
        paintTab(tab);
        setState('会话已结束');
      } else if (msg.type === 'error') {
        tab.term.write('\r\n\x1b[31m' + msg.message + '\x1b[0m\r\n');
        setState(msg.message);
      } else if (msg.type === 'slow') {
        setState(msg.message);
      }
    };
    ws.onclose = function (ev) {
      tab.connected = false;
      paintTab(tab);
      tab.ws = null;
      if (tab.closed) return;
      if (ev.code === 4401) { setState('登录态已失效，请刷新页面重新登录'); return; }
      if (ev.code === 4403) { tab.term.write('\r\n\x1b[33m仅管理员可使用远程终端\x1b[0m\r\n'); return; }
      tab.term.write('\r\n\x1b[33m-- 连接断开，3 秒后重连 --\x1b[0m\r\n');
      setState('连接断开，正在重连…');
      setTimeout(function () {
        if (tab.closed) return;
        // 重连：有会话 id 就 attach（保留画面），否则重新建立
        tab.term.reset();
        connect(tab);
      }, 3000);
    };
    ws.onerror = function () { try { ws.close(); } catch (e) {} };
  }

  function fitAndReport(tab, force) {
    if (!tab || !tab.pane || !tab.pane.classList.contains('on')) return;
    if (tab.pane.clientWidth < 20 || tab.pane.clientHeight < 20) return;
    const before = tab.term.cols + 'x' + tab.term.rows;
    try { tab.fit.fit(); } catch (e) { return; }
    const after = tab.term.cols + 'x' + tab.term.rows;
    if (!force && before === after) return;
    if (tab.ws && tab.ws.readyState === 1) {
      tab.ws.send(JSON.stringify({ type: 'resize', cols: tab.term.cols, rows: tab.term.rows }));
    }
  }

  function activate(tab) {
    tabs.forEach(function (t) { t.pane.classList.remove('on'); });
    activeTab = tab;
    tab.pane.classList.add('on');
    paintTabs();
    setTimeout(function () {
      if (tab.term.element) { fitAndReport(tab); tab.term.focus(); }
    }, 0);
  }

  /* keepSession=true：只断开前端连接，服务端 shell 保留（切换页签时用，
     回来时按 sessions API 重新附着并回放历史）。 */
  function closeTab(tab, keepSession) {
    tab.closed = true;
    const i = tabs.indexOf(tab);
    if (i >= 0) tabs.splice(i, 1);
    if (tab.ws) { try { tab.ws.close(); } catch (e) {} }
    if (tab.session && !keepSession) {
      api('DELETE', '/api/terminal/sessions/' + encodeURIComponent(tab.session), null, true).catch(function () {});
    }
    tab.pane.remove();
    tab.term.dispose();
    if (tabs.length === 0) {
      activeTab = null;
      const stage = document.getElementById('tmStage');
      if (stage) {
        stage.innerHTML = '<div class="tm-empty" id="tmEmpty"><div>选择目标后点「＋ 新建」开始</div></div>';
      }
      setState('');
      return;
    }
    if (activeTab === tab) activate(tabs[Math.max(0, i - 1)]);
    else paintTabs();
  }

  function paintTab(tab) {
    if (!tab.el) return;
    const dot = tab.el.querySelector('.dot');
    if (dot) dot.className = 'dot' + (tab.connected ? ' ok' : '');
  }

  function paintTabs() {
    const bar = document.getElementById('tmTabs');
    if (!bar) return;
    bar.innerHTML = '';
    tabs.forEach(function (t) {
      const el = document.createElement('div');
      el.className = 'tm-tab' + (t === activeTab ? ' on' : '');
      el.innerHTML = '<span class="dot' + (t.connected ? ' ok' : '') + '"></span>'
        + '<span class="t">' + esc(t.label) + '</span><span class="x" title="关闭">✕</span>';
      el.querySelector('.t').addEventListener('click', function () { activate(t); });
      el.querySelector('.x').addEventListener('click', function (ev) { ev.stopPropagation(); closeTab(t); });
      bar.appendChild(el);
      t.el = el;
    });
  }

  /* ---------------- 复制/粘贴 ---------------- */
  function termAllText(term) {
    const out = [];
    try {
      const buf = term.buffer.active;
      for (let i = 0; i < buf.length; i++) {
        const line = buf.getLine(i);
        if (line) out.push(line.translateToString(true));
      }
      while (out.length && out[out.length - 1] === '') out.pop();
    } catch (e) {
      return term.getSelection() || '';
    }
    return out.join('\n');
  }

  function copyText(text) {
    if (!text) { toast('没有可复制的内容', 'info'); return; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { toast('已复制', 'ok'); })
        .catch(function () { fallbackCopy(text); });
    } else { fallbackCopy(text); }
  }

  function fallbackCopy(text) {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      toast(ok ? '已复制' : '复制失败，请长按选择', ok ? 'ok' : 'error');
    } catch (e) { toast('复制失败', 'error'); }
  }

  function openCopyWin(tab) {
    const text = termAllText(tab.term);
    const modal = document.createElement('div');
    modal.className = 'ov-modal';
    modal.innerHTML = '<div class="ov-modal-box"><h3>终端内容</h3>'
      + '<p class="mut">长按下方文字可自由选择部分内容</p>'
      + '<textarea readonly style="width:100%;height:280px;background:var(--input);color:var(--fg);'
      + 'border:1px solid var(--line);border-radius:8px;font-family:monospace;font-size:12px"></textarea>'
      + '<div class="row" style="margin-top:10px"><button data-all>复制全部</button>'
      + '<button class="ghost" data-close>关闭</button></div></div>';
    const ta = modal.querySelector('textarea');
    ta.value = text;
    modal.querySelector('[data-all]').onclick = function () { copyText(text); };
    modal.querySelector('[data-close]').onclick = function () { modal.remove(); };
    modal.addEventListener('click', function (ev) { if (ev.target === modal) modal.remove(); });
    document.body.appendChild(modal);
  }

  function doCopy() {
    if (!activeTab) return;
    if (activeTab.term.hasSelection()) copyText(activeTab.term.getSelection());
    else openCopyWin(activeTab);
  }

  function doPaste() {
    if (!activeTab) return;
    if (!navigator.clipboard || !navigator.clipboard.readText) {
      toast('浏览器不支持读取剪贴板，请用 Ctrl+Shift+V', 'info');
      return;
    }
    navigator.clipboard.readText().then(function (t) {
      if (t) activeTab.term.paste(t);
    }).catch(function () { toast('无法读取剪贴板，请用 Ctrl+Shift+V', 'error'); });
  }

  function setFontSize(d) {
    fontSize = Math.min(30, Math.max(8, fontSize + d));
    LS.set('fontSize', fontSize);
    tabs.forEach(function (t) { t.term.options.fontSize = fontSize; fitAndReport(t, true); });
  }

  /* ---------------- 主机管理 ---------------- */
  async function hostsPage() {
    let d;
    try { d = await api('GET', '/api/terminal/hosts'); }
    catch (e) { view.innerHTML = navHtml() + '<div class="card bad">加载失败：' + esc((e && e.message) || e) + '</div>'; return; }
    hosts = d.hosts || [];
    settings = d.settings || settings;
    const rows = hosts.length ? hosts.map(function (h) {
      return '<tr><td>' + esc(h.name) + '</td><td class="mut">' + esc(h.user) + '@' + esc(h.host)
        + ':' + esc(h.port) + '</td><td>' + (h.auth_type === 'key' ? '密钥' : '密码')
        + '</td><td class="mut">' + esc(h.note || '') + '</td>'
        + '<td style="white-space:nowrap">'
        + '<button class="ghost" onclick="' + P + 'testHost(\'' + esc(h.id) + '\')">测试</button> '
        + '<button class="ghost" onclick="' + P + 'editHost(\'' + esc(h.id) + '\')">编辑</button> '
        + '<button class="ghost" onclick="' + P + 'removeHost(\'' + esc(h.id) + '\')">删除</button>'
        + '</td></tr>';
    }).join('') : '<tr><td colspan="5" class="mut">暂无主机</td></tr>';
    view.innerHTML = navHtml() + CSS
      + '<div class="card"><div class="ph"><div class="head"><div><h2 class="ttl">SSH 主机</h2>'
      + '<div class="sub">密码加密落盘；私钥只记录路径，不复制内容</div></div>'
      + '<div class="acts"><button onclick="' + P + 'editHost()">＋ 添加主机</button></div></div></div>'
      + '<table class="tm-hosts"><colgroup><col style="width:20%"><col style="width:26%">'
      + '<col style="width:10%"><col style="width:20%"><col style="width:24%"></colgroup>'
      + '<thead><tr><th>名称</th><th>地址</th><th>认证</th><th>备注</th><th>操作</th></tr></thead>'
      + '<tbody>' + rows + '</tbody></table>'
      + '<div id="tmTestMsg" class="mut" style="margin-top:10px"></div></div>';
  }

  function editHost(hid) {
    const h = hid ? hosts.filter(function (x) { return x.id === hid; })[0] : null;
    const keyRoots = (window.__tmKeyRoots || []);
    const modal = document.createElement('div');
    modal.className = 'ov-modal';
    modal.innerHTML = '<div class="ov-modal-box"><h3>' + (h ? '编辑主机' : '添加主机') + '</h3>'
      + '<div class="tm-row">'
      + '<label class="tm-fld">名称<input id="tmfName" value="' + esc(h ? h.name : '') + '" placeholder="生产环境"></label>'
      + '<label class="tm-fld">地址<input id="tmfHost" value="' + esc(h ? h.host : '') + '" placeholder="192.168.1.10 或 example.com"></label>'
      + '<label class="tm-fld">端口<input id="tmfPort" type="number" value="' + esc(h ? h.port : 22) + '"></label>'
      + '<label class="tm-fld">用户<input id="tmfUser" value="' + esc(h ? h.user : 'root') + '"></label>'
      + '<label class="tm-fld">认证方式<select id="tmfAuth">'
      + '<option value="key"' + (!h || h.auth_type === 'key' ? ' selected' : '') + '>密钥</option>'
      + '<option value="password"' + (h && h.auth_type === 'password' ? ' selected' : '') + '>密码</option>'
      + '</select></label>'
      + '<label class="tm-fld" id="tmfKeyWrap">私钥路径<input id="tmfKey" value="' + esc(h ? (h.key_path || '') : '') + '" placeholder="/root/.ssh/id_ed25519"></label>'
      + '<label class="tm-fld" id="tmfPwdWrap" style="display:none">密码<input id="tmfPwd" type="password" placeholder="' + (h && h.has_password ? '留空则不修改' : '登录密码') + '"></label>'
      + '<label class="tm-fld">备注<input id="tmfNote" value="' + esc(h ? (h.note || '') : '') + '"></label>'
      + '</div>'
      + '<p class="mut" style="font-size:11px;margin-top:8px">私钥必须位于：'
      + esc(keyRoots.join('、') || '插件 keys 目录或 ~/.ssh') + '</p>'
      + '<div class="bad" id="tmfErr"></div>'
      + '<div class="row" style="margin-top:10px"><button data-save>保存</button>'
      + '<button class="ghost" data-cancel>取消</button></div></div>';
    document.body.appendChild(modal);
    const authSel = modal.querySelector('#tmfAuth');
    const syncAuth = function () {
      modal.querySelector('#tmfKeyWrap').style.display = authSel.value === 'key' ? '' : 'none';
      modal.querySelector('#tmfPwdWrap').style.display = authSel.value === 'password' ? '' : 'none';
    };
    authSel.onchange = syncAuth;
    syncAuth();
    modal.querySelector('[data-cancel]').onclick = function () { modal.remove(); };
    modal.querySelector('[data-save]').onclick = async function () {
      const body = {
        name: modal.querySelector('#tmfName').value.trim(),
        host: modal.querySelector('#tmfHost').value.trim(),
        port: parseInt(modal.querySelector('#tmfPort').value, 10) || 22,
        user: modal.querySelector('#tmfUser').value.trim() || 'root',
        auth_type: authSel.value,
        note: modal.querySelector('#tmfNote').value.trim()
      };
      if (body.auth_type === 'key') body.key_path = modal.querySelector('#tmfKey').value.trim();
      else {
        const pwd = modal.querySelector('#tmfPwd').value;
        if (pwd) body.password = pwd;
      }
      try {
        if (h) await api('PUT', '/api/terminal/hosts/' + encodeURIComponent(h.id), body);
        else await api('POST', '/api/terminal/hosts', body);
        modal.remove();
        toast('已保存', 'ok');
        hostsPage();
      } catch (e) {
        modal.querySelector('#tmfErr').textContent = (e && e.message) || '保存失败';
      }
    };
  }

  async function removeHost(hid) {
    const h = hosts.filter(function (x) { return x.id === hid; })[0];
    if (!h) return;
    if (!confirm('删除主机「' + h.name + '」？该主机上存活的会话会被终止。')) return;
    try { await api('DELETE', '/api/terminal/hosts/' + encodeURIComponent(hid)); toast('已删除', 'ok'); hostsPage(); }
    catch (e) { toast((e && e.message) || '删除失败', 'error'); }
  }

  async function testHost(hid) {
    const box = document.getElementById('tmTestMsg');
    if (box) box.textContent = '正在测试…';
    try {
      const r = await api('POST', '/api/terminal/hosts/' + encodeURIComponent(hid) + '/test', {});
      if (box) box.innerHTML = r.ok ? '<span class="ok">' + esc(r.message) + '</span>'
        : '<span class="bad">' + esc(r.message) + '</span>';
    } catch (e) {
      if (box) box.innerHTML = '<span class="bad">' + esc((e && e.message) || '测试失败') + '</span>';
    }
  }

  /* ---------------- 设置 ---------------- */
  async function settingsPage() {
    let d;
    try { d = await api('GET', '/api/terminal/settings'); }
    catch (e) { view.innerHTML = navHtml() + '<div class="card bad">加载失败：' + esc((e && e.message) || e) + '</div>'; return; }
    settings = d.settings || {};
    view.innerHTML = navHtml() + CSS
      + '<div class="card"><h2>终端设置</h2>'
      + '<div class="tm-row">'
      + '<label class="tm-fld">保留会话<select id="tmsPersist">'
      + '<option value="1"' + (settings.persist ? ' selected' : '') + '>开启（关窗不清 shell）</option>'
      + '<option value="0"' + (settings.persist ? '' : ' selected') + '>关闭（断线即结束）</option>'
      + '</select></label>'
      + '<label class="tm-fld">脱离回收（秒）<input id="tmsGrace" type="number" min="60" max="86400" value="'
      + esc(settings.grace_sec) + '"></label>'
      + '<label class="tm-fld">本机终端<select id="tmsLocal">'
      + '<option value="1"' + (settings.allow_local ? ' selected' : '') + '>允许</option>'
      + '<option value="0"' + (settings.allow_local ? '' : ' selected') + '>禁止</option>'
      + '</select></label>'
      + '<label class="tm-fld">访问范围<select id="tmsAdmin">'
      + '<option value="1"' + (settings.admin_only ? ' selected' : '') + '>仅管理员</option>'
      + '<option value="0"' + (settings.admin_only ? '' : ' selected') + '>所有登录用户</option>'
      + '</select></label>'
      + '</div>'
      + '<p class="mut" style="margin-top:10px;font-size:12px">'
      + '· 保留会话开启时，页面关闭后 shell 继续存活，重连自动恢复画面；超过回收时长仍无人重连则清理。'
      + '<br>· 服务进程重启会丢失全部会话（PTY 的固有限制）。'
      + '<br>· 会话按面板用户隔离：一个用户看不到也附着不到别人的会话。</p>'
      + '<div class="row" style="margin-top:12px"><button id="tmsSave">保存</button></div></div>';
    document.getElementById('tmsSave').onclick = async function () {
      const body = {
        persist: document.getElementById('tmsPersist').value === '1',
        grace_sec: parseInt(document.getElementById('tmsGrace').value, 10) || 600,
        allow_local: document.getElementById('tmsLocal').value === '1',
        admin_only: document.getElementById('tmsAdmin').value === '1'
      };
      try { await api('POST', '/api/terminal/settings', body); toast('已保存', 'ok'); settingsPage(); }
      catch (e) { toast((e && e.message) || '保存失败', 'error'); }
    };
  }

  /* ---------------- 入口 ---------------- */
  async function main() {
    let d;
    try {
      d = await api('GET', '/api/terminal/hosts');
    } catch (e) {
      view.innerHTML = navHtml() + '<div class="card bad">加载失败：' + esc((e && e.message) || e) + '</div>';
      return;
    }
    hosts = d.hosts || [];
    settings = d.settings || {};
    window.__tmKeyRoots = d.key_roots || [];
    ensureShell();
    const missing = [];
    if (!d.has_ssh) missing.push('未安装 ssh 客户端');
    if (!d.has_sshpass) missing.push('未安装 sshpass（密码认证需要，可改用密钥）');
    setState(missing.join('；'));

    // 恢复服务端保留的会话（离开终端页/刷新页面后回来，shell 仍在）
    try {
      const r = await api('GET', '/api/terminal/sessions', null, true);
      const items = (r.sessions || []).filter(function (s) { return s.kind !== 'local' || settings.allow_local !== false; });
      if (!items.length) return;
      await loadDeps();
      items.forEach(function (s) { openTab({ host: s.host_id || 'local', session: s.id, title: s.title }); });
      setState('已恢复 ' + items.length + ' 个保留会话');
    } catch (e) { /* 恢复失败不影响新建终端 */ }
  }

  function go(s) {
    section = s || 'main';
    // 离开终端页只断开前端连接，服务端 shell 按「保留会话」继续存活
    tabs.slice().forEach(function (t) { closeTab(t, true); });
    tabs = []; activeTab = null;
    if (section === 'hosts') return hostsPage();
    if (section === 'settings') return settingsPage();
    return main();
  }

  return {
    title: '远程终端',
    sections: [{ id: 'main', title: '终端' }, { id: 'hosts', title: '主机' }, { id: 'settings', title: '设置' }],
    go: go,
    open: function (s) { go(s || 'main'); },
    main: main,
    editHost: editHost,
    removeHost: removeHost,
    testHost: testHost
  };
})();

/* 总览卡片：活动会话数（失败静默，不影响总览） */
window.AUPS_CARDS = window.AUPS_CARDS || {};
window.AUPS_CARDS.terminal = {
  title: '终端会话',
  w: 1, h: 1, minW: 1, maxW: 2, minH: 1, maxH: 2,
  render: async function (el) {
    try {
      const d = await api('GET', '/api/terminal/sessions', null, true);
      const n = (d.sessions || []).length;
      el.innerHTML = n
        ? '<span class="ok">' + n + '</span> 个活动会话<br><span class="mut">点击进入远程终端</span>'
        : '<span class="mut">暂无活动会话</span>';
    } catch (e) {
      el.innerHTML = '<span class="mut">远程终端插件未启用</span>';
    }
  }
};
