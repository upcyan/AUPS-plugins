/* AUPS 插件：appupdate — 应用注册 / 部署配置 / CI 用户 / 存储与版本
 * 由「插件中心」按需加载并注册到 window.AUPS_PLUGINS。
 */
window.AUPS_PLUGINS = window.AUPS_PLUGINS || {};
window.AUPS_PLUGINS['appupdate'] = (function () {
  const P = 'AUPS_PLUGINS.appupdate.';
  let section = 'apps';
  let appsCache = [];
  let usersCache = [];
  let proxyCache = [];
  let pendingCache = [];
  let watchCache = {};
  let ciTokenCache = {};
  let appsBaseDir = '/var/www/html';

  function navHtml() {
    return `<div class="secnav">
      <button class="${section === 'apps' ? 'on' : ''}" onclick="${P}go('apps')">应用管理</button>
      <button class="${section === 'users' ? 'on' : ''}" onclick="${P}go('users')">CI 用户</button>
      <button class="${section === 'storage' ? 'on' : ''}" onclick="${P}go('storage')">存储与版本</button>
    </div>`;
  }

  function errCard(e) {
    const msg = (e && e.message) || e || '未知错误';
    return `<div class="card"><h2>加载失败</h2><pre style="white-space:pre-wrap">${esc(msg)}</pre></div>`;
  }

  function go(s) {
    section = s || 'apps';
    if (section === 'apps') appsTab();
    else if (section === 'users') usersTab();
    else if (section === 'storage') storageTab();
  }

  function fmtSize(b) {
    if (!b) return '0 B';
    const u = ['B', 'KB', 'MB', 'GB'];
    let i = 0; let s = b;
    while (s >= 1024 && i < u.length - 1) { s /= 1024; i++; }
    return s.toFixed(i ? 1 : 0) + ' ' + u[i];
  }

  function fmtTime(ts) {
    if (!ts) return '-';
    const d = new Date(ts * 1000);
    const p = n => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
      + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function modal(html) {
    document.getElementById('appModal').innerHTML =
      `<div class="ov-modal" style="position:fixed;inset:0;background:rgba(0,0,0,.5);display:flex;align-items:center;justify-content:center;z-index:50">
        <div class="card" style="min-width:520px;max-width:90vw;max-height:85vh;overflow:auto">${html}</div>
      </div>`;
  }
  function modalClose() { const m = document.getElementById('appModal'); if (m) m.innerHTML = ''; }

  /* ---------- 共享弹窗：新增/编辑应用 ---------- */
  function appModalHtml(name, data) {
    // GET /api/apps/{name} 返回应用基础信息，部署字段位于 deploy 子对象。
    // 弹窗使用扁平字段渲染，编辑时需解包，同时保留顶层 dir/name 等信息。
    const raw = data || {};
    const d = Object.assign({}, raw, raw.deploy || {});
    const ssl = d.ssl || {};
    const isNew = !name;
    // 已注册域名列表（排除当前应用）
    const domainMap = new Map();
    appsCache.filter(a => a.deploy && a.deploy.domain && a.name !== name).forEach(a => {
      const domain = String(a.deploy.domain).trim().replace(/\.$/, '');
      if (domain && !domainMap.has(domain.toLowerCase())) domainMap.set(domain.toLowerCase(), domain);
    });
    const domains = [...domainMap.values()];
    const domainListHtml = domains.length
      ? `<div class="mut" style="font-size:11px;margin-top:4px">已有域名：${domains.map(dom => `<span style="cursor:pointer;color:var(--acc);margin:0 4px" onclick="document.getElementById('${isNew?'n':'e'}Domain').value='${esc(dom)}'">${esc(dom)}</span>`).join('')}</div>`
      : '';
    const ports = [...new Set(appsCache.filter(a => a.deploy && a.deploy.port && a.name !== name)
      .map(a => Number(a.deploy.port)).filter(Boolean))].sort((a, b) => a - b);
    const portListHtml = ports.length
      ? `<div class="mut" style="font-size:11px;margin-top:4px">已注册端口：${ports.map(port => `<span style="margin:0 4px">${port}</span>`).join('')}</div>`
      : '';
    // CI 用户下拉
    const userOpts = usersCache.map(u =>
      `<option value="${esc(u.name)}" ${d.ci_user===u.name?'selected':''}>${esc(u.name)}${u.comment ? ' ('+esc(u.comment)+')' : ''}</option>`
    ).join('');
    // 反代插件下拉
    const proxyOpts = proxyCache.map(p =>
      `<option value="${esc(p)}" ${d.proxy===p?'selected':''}>${esc(p)}</option>`
    ).join('');
    // SSL 子选项
    const sslMode = ssl.mode || 'none';
    let sslSubHtml = '';
    if (sslMode === 'manual') {
      const sslType = ssl.type || 'text';
      sslSubHtml = `
        <div class="blk"><span class="mut">证书格式</span>
          <select id="${isNew?'n':'e'}SslType" onchange="${P}toggleSslType()">
            <option value="text" ${sslType==='text'?'selected':''}>粘贴证书/密钥</option>
            <option value="path" ${sslType==='path'?'selected':''}>指定证书/密钥路径</option>
          </select></div>
        <div id="sslTextInputs" style="display:${sslType==='text'?'block':'none'}">
          <div class="blk"><span class="mut">证书内容</span>
            <textarea id="${isNew?'n':'e'}SslCert" rows="3" style="width:100%;font-size:11px;font-family:monospace" placeholder="-----BEGIN CERTIFICATE-----...">${esc(ssl.cert || '')}</textarea></div>
          <div class="blk"><span class="mut">密钥内容</span>
            <textarea id="${isNew?'n':'e'}SslKey" rows="3" style="width:100%;font-size:11px;font-family:monospace" placeholder="-----BEGIN PRIVATE KEY-----...">${esc(ssl.key || '')}</textarea></div>
        </div>
        <div id="sslPathInputs" style="display:${sslType==='path'?'block':'none'}">
          <div class="blk"><span class="mut">证书路径</span>
            <input id="${isNew?'n':'e'}SslCertPath" value="${esc(ssl.cert_path || '')}" placeholder="/etc/letsencrypt/live/example.com/fullchain.pem"></div>
          <div class="blk"><span class="mut">密钥路径</span>
            <input id="${isNew?'n':'e'}SslKeyPath" value="${esc(ssl.key_path || '')}" placeholder="/etc/letsencrypt/live/example.com/privkey.pem"></div>
        </div>`;
    } else if (sslMode === 'auto') {
      sslSubHtml = `<div class="mut" style="font-size:11px;margin-top:4px">将通过所选反代插件自动申请 Let's Encrypt 证书</div>`;
    }
    const prefix = isNew ? 'n' : 'e';
    return `
      <h2>${isNew ? '新增应用' : '编辑部署配置 · ' + esc(name)}</h2>
      ${isNew ? `<div class="blk"><span class="mut">应用名称 *</span>
        <input id="nName" placeholder="myapp（字母数字._-）" oninput="${P}updateDefaultWorkdir()"></div>` : ''}
      <div class="blk"><span class="mut">域名</span>
        <input id="${prefix}Domain" value="${esc(d.domain || '')}" placeholder="example.com">
        ${domainListHtml}
        <div class="row" style="margin-top:4px">
          <button class="ghost" onclick="${P}checkDomain('${esc(name || '')}')" type="button" style="font-size:11px">校验域名</button>
          <span id="domainCheckResult" class="mut" style="font-size:11px"></span>
        </div>
      </div>
      <div class="blk"><span class="mut">反代插件</span>
        <select id="${prefix}Proxy">
          <option value="">-- 自动检测 --</option>${proxyOpts}
        </select></div>
      <div class="blk"><span class="mut">SSL</span>
        <select id="${prefix}SslMode" onchange="${P}toggleSslMode()">
          <option value="none" ${sslMode==='none'?'selected':''}>无</option>
          <option value="auto" ${sslMode==='auto'?'selected':''}>自动申请</option>
          <option value="manual" ${sslMode==='manual'?'selected':''}>手动指定</option>
        </select></div>
      <div id="sslSubOptions">${sslSubHtml}</div>
      <div class="blk"><span class="mut">服务端口</span>
        <input id="${prefix}Port" type="number" value="${d.port || ''}" placeholder="8080">
        <div class="mut" style="font-size:11px;margin-top:2px">对外服务端口（声明用）。站点将直接托管「工作目录」下的静态文件（update.json/APK）。</div>
        ${portListHtml}</div>
      <div class="blk"><span class="mut">工作目录</span>
        <input id="${prefix}Workdir" value="${esc(d.workdir || (!isNew ? d.dir || '' : ''))}"
          placeholder="${esc(isNew ? appsBaseDir.replace(/\/$/, '') + '/<应用名称>' : d.dir || '')}"
          ${isNew ? `data-auto="1" oninput="this.dataset.auto='0'"` : ''}></div>
      <div class="blk"><span class="mut">CI 用户</span>
        <select id="${prefix}CiUser">
          <option value="">-- 不指定 --</option>${userOpts}
        </select>
        <div class="mut" style="font-size:11px;margin-top:4px">选择后将自动授予该用户对工作目录的读写权限</div>
      </div>
      <div class="row" style="margin-top:12px">
        <button onclick="${P}saveApp('${esc(name || '')}')">${isNew ? '新增' : '保存并授权'}</button>
        <button class="ghost" onclick="${P}modalClose()">取消</button>
      </div>`;
  }

  /* ---------- 应用管理 ---------- */
  async function appsTab() {
    view.innerHTML = navHtml() + '<div class="card" style="text-align:center;color:var(--mut)"><span class="spinner"></span> 加载中...</div>';
    try {
      const [d, ud, pd, pg, wg, tk] = await Promise.all([
        api('GET', '/api/apps'),
        api('GET', '/api/users').catch(() => ({users:[]})),
        api('GET', '/api/apps/proxy-list').catch(() => ({proxies:[]})),
        api('GET', '/api/apps/pending').catch(() => ({candidates:[]})),
        api('GET', '/api/apps/watch').catch(() => ({available:false})),
        api('GET', '/api/apps/ci/token').catch(() => ({token:'',curl:''})),
      ]);
      appsCache = d.apps || [];
      appsBaseDir = d.base_dir || '/var/www/html';
      usersCache = ud.users || [];
      proxyCache = pd.proxies || [];
      pendingCache = pg.candidates || [];
      watchCache = wg || {};
      ciTokenCache = tk || {};
      let bk = { backend: null, backends: [] };
      try { bk = await api('GET', '/api/apps/proxy/backends'); } catch (e) {}
      const bkOpts = (bk.backends || []).map(b =>
        `<option value="${esc(b.name)}" ${b.name === bk.backend ? 'selected' : ''}>${esc(b.name)}${b.download_route ? '' : '（无下载路由）'}</option>`).join('');
      const rows = appsCache.map(a => {
        const dep = a.deploy || {};
        return `<tr>
          <td><b>${esc(a.name)}</b><div class="mut" style="font-size:11px">${esc(a.comment || '')}</div></td>
          <td class="mut" style="font-size:12px">${esc(dep.domain || '-')}</td>
          <td class="mut">${dep.port || '-'}</td>
          <td class="mut" style="font-size:12px">${esc(dep.workdir || a.dir)}</td>
          <td class="mut">${esc(dep.ci_user || '-')}</td>
          <td>
            <button class="ghost" onclick="${P}landingOpen('${esc(a.name)}')">下载页</button>
            <button class="ghost" onclick="${P}landingCopy('${esc(a.name)}')">复制链接</button>
            <button class="ghost" onclick="${P}editApp('${esc(a.name)}')">编辑</button>
            <button class="ghost danger" onclick="${P}appDelete('${esc(a.name)}')">删除</button>
          </td></tr>`;
      }).join('');
      const pendRows = pendingCache.map(c => `<tr>
        <td><input type="checkbox" class="pendChk" value="${esc(c.name)}" checked></td>
        <td><b>${esc(c.name)}</b><div class="mut" style="font-size:11px">${esc(c.dir)}</div></td>
        <td class="mut">${c.apk_count} 个包</td></tr>`).join('');
      const pendCard = pendingCache.length ? `
      <div class="card" style="border:1px solid var(--accent)">
        <h2>发现 ${pendingCache.length} 个未注册的新项目目录</h2>
        <div class="mut" style="margin-bottom:8px">CI 直传的目录不会自动注册，请确认后勾选注册（不注册不影响已注册应用的路由）。</div>
        <table><thead><tr><th style="width:32px"><input type="checkbox" id="pendAll" checked onclick="${P}pendSelAll()"></th><th>目录 / 应用名</th><th>内容</th></tr></thead>
        <tbody>${pendRows}</tbody></table>
        <div class="row" style="margin-top:10px">
          <button onclick="${P}pendRegister()">注册所选</button>
          <button class="ghost" onclick="${P}appsTab()">刷新</button>
        </div>
      </div>` : '';
      const watchOn = !!watchCache.enabled;
      const watchTxt = !watchCache.available
        ? '<span class="mut">不可用（' + esc(watchCache.reason || '无 systemd') + '）</span>'
        : watchOn ? '<span class="ok">监听中</span> <span class="mut" style="font-size:12px">' + esc(watchCache.base || '') + (watchCache.last_event ? ' · 最近事件 ' + esc(new Date((watchCache.last_event.ts||0)*1000).toLocaleString()) : '') + '</span>'
        : '<span class="mut">未启用</span>';
      const tokMasked = (ciTokenCache.token || '').slice(0, 6) + '…';
      view.innerHTML = navHtml() + `
      ${pendCard}
      <div class="card"><h2>应用列表</h2>
        <table><thead><tr><th>应用</th><th>域名</th><th>端口</th><th>目录</th><th>CI 用户</th><th></th></tr></thead>
        <tbody>${rows || '<tr><td colspan="6" class="mut">暂无应用</td></tr>'}</tbody></table>
        <div class="row" style="margin-top:10px">
          <button onclick="${P}addApp()">新增应用</button>
          <button class="ghost" onclick="${P}appsCaddy()">同步反代路由</button>
          ${bk.backends && bk.backends.length ? `<span class="mut" style="margin-left:auto;font-size:12px">反代</span>
          <select id="appBackend" style="max-width:140px">${bkOpts}</select>
          <button class="ghost" onclick="${P}switchBackend()">切换并迁移</button>` : ''}
        </div>
      </div>
      <div class="card"><h2>CI 推送通知</h2>
        <div class="mut" style="margin-bottom:8px">CI 流水线推送 APK 后回调一次，立即刷新下载路由（免等周期任务）。令牌鉴权，仅触发路由同步。</div>
        <div class="row"><span class="mut">令牌</span>
          <input id="ciTokenBox" readonly value="${esc(tokMasked)}" style="max-width:220px;font-family:monospace">
          <button class="ghost" onclick="${P}ciTokenShow()">显示</button>
          <button class="ghost" onclick="${P}ciTokenCopy()">复制 curl</button>
          <button class="ghost danger" onclick="${P}ciTokenReset()">重置令牌</button>
        </div>
        <div class="row" style="margin-top:6px"><span class="mut" style="font-size:12px">目录监听：${watchTxt}</span>
          ${watchCache.available ? `<button class="ghost" onclick="${P}watchToggle()">${watchOn ? '停用监听' : '启用监听'}</button>` : ''}
        </div>
        <details style="margin-top:8px"><summary class="mut">CI 流水线示例（推送后调用一次）</summary>
          <pre style="margin-top:6px;white-space:pre-wrap;color:var(--mut);font-size:12px" id="ciCurlBox">${esc(ciTokenCache.curl || '')}</pre>
        </details>
      </div>
      <div id="appModal"></div>`;
    } catch (e) {
      view.innerHTML = navHtml() + errCard(e);
    }
  }

  async function addApp() { modal(appModalHtml(null, {})); }

  async function saveApp(name) {
    const isNew = !name;
    const prefix = isNew ? 'n' : 'e';
    const appName = isNew ? document.getElementById('nName').value.trim() : name;
    if (isNew && !appName) { toast('请输入应用名称', 'warn'); return; }
    const domain = document.getElementById(prefix + 'Domain').value.trim();
    const port = parseInt(document.getElementById(prefix + 'Port').value) || 0;
    const workdir = document.getElementById(prefix + 'Workdir').value.trim() || undefined;
    const ciUser = document.getElementById(prefix + 'CiUser').value;
    const proxy = document.getElementById(prefix + 'Proxy').value;
    const sslMode = document.getElementById(prefix + 'SslMode').value;
    // 构建 SSL 配置
    let ssl = { mode: sslMode };
    if (sslMode === 'manual') {
      const sslType = document.getElementById(prefix + 'SslType') ? document.getElementById(prefix + 'SslType').value : 'text';
      ssl.type = sslType;
      if (sslType === 'text') {
        ssl.cert = (document.getElementById(prefix + 'SslCert') || {}).value || '';
        ssl.key = (document.getElementById(prefix + 'SslKey') || {}).value || '';
      } else {
        ssl.cert_path = (document.getElementById(prefix + 'SslCertPath') || {}).value || '';
        ssl.key_path = (document.getElementById(prefix + 'SslKeyPath') || {}).value || '';
      }
    }
    // 前端校验
    if (!domain) { toast('请填写域名', 'warn'); return; }
    if (sslMode === 'manual') {
      if (ssl.type === 'text' && (!ssl.cert || !ssl.key)) { toast('请填写证书和密钥内容', 'warn'); return; }
      if (ssl.type === 'path' && (!ssl.cert_path || !ssl.key_path)) { toast('请填写证书和密钥路径', 'warn'); return; }
    }
    try {
      if (isNew) {
        await api('POST', '/api/apps', { name: appName }, true);
      }
      const body = { domain, ssl, port, workdir, ci_user: ciUser, proxy: proxy || undefined };
      await api('POST', '/api/apps/' + encodeURIComponent(appName) + '/deploy', body, true);
      modalClose(); await appsTab();
    } catch(e) { toast((isNew ? '新增' : '保存') + '失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function editApp(name) {
    try {
      const app = await api('GET', '/api/apps/' + encodeURIComponent(name));
      modal(appModalHtml(name, app));
    } catch(e) { toast('加载失败：' + ((e&&e.detail)||e), 'error'); }
  }

  function updateDefaultWorkdir() {
    const nameEl = document.getElementById('nName');
    const dirEl = document.getElementById('nWorkdir');
    if (!nameEl || !dirEl || dirEl.dataset.auto === '0') return;
    const name = nameEl.value.trim().toLowerCase();
    dirEl.value = name ? appsBaseDir.replace(/\/$/, '') + '/' + name : '';
  }

  function toggleSslMode() {
    // SSL 子选项切换由 saveApp 统一处理，此处无需额外逻辑
  }

  function toggleSslType() {
    const type = (document.getElementById('nSslType') || document.getElementById('eSslType') || {}).value;
    const textEl = document.getElementById('sslTextInputs');
    const pathEl = document.getElementById('sslPathInputs');
    if (textEl) textEl.style.display = type === 'text' ? 'block' : 'none';
    if (pathEl) pathEl.style.display = type === 'path' ? 'block' : 'none';
  }

  async function checkDomain(name) {
    const domain = (document.getElementById('nDomain') || document.getElementById('eDomain') || {}).value || '';
    const workdir = (document.getElementById('nWorkdir') || document.getElementById('eWorkdir') || {}).value || '';
    const appName = name || ((document.getElementById('nName') || {}).value || '').trim();
    const resultEl = document.getElementById('domainCheckResult');
    if (!domain) { resultEl.innerHTML = '<span class="bad">请输入域名</span>'; return; }
    resultEl.innerHTML = '<span class="mut">校验中...</span>';
    try {
      const r = await api('POST', '/api/apps/validate-domain', { name: appName, domain, workdir });
      resultEl.innerHTML = r.ok
        ? `<span class="ok">${esc(r.message)}</span>`
        : `<span class="bad">${esc(r.message)}</span>`;
    } catch(e) {
      resultEl.innerHTML = `<span class="bad">校验失败：${esc((e&&e.message)||e)}</span>`;
    }
  }

  async function appDelete(name) {
    if (!(await askConfirm('删除应用 ' + name + '？（仅取消注册，不删除文件）', {danger:true, confirmText:'删除应用'}))) return;
    try { await api('DELETE', '/api/apps/' + encodeURIComponent(name, true), null, true); await appsTab(); }
    catch(e){ toast('删除失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function appsCaddy() {
    try { await api('POST', '/api/apps/caddy', { reload: true }, true); toast('反代路由已更新', 'ok'); }
    catch(e){ toast('更新失败：' + ((e&&e.detail)||e), 'error'); }
    // 停止所有按钮的流光动画
    try { window.stopAllFx(); } catch(e) {}
  }

  async function switchBackend() {
    const sel = document.getElementById('appBackend');
    const target = sel ? sel.value : '';
    if (!target) { toast('未检测到可用反代后端', 'warn'); return; }
    if (!(await askConfirm('切换默认反代到「' + target + '」？\n将清空旧后端的托管下载短链（应用站点保留），并在新后端重建站点与路由（含 latest）。', {danger:true, confirmText:'切换并迁移'}))) return;
    try {
      const r = await api('POST', '/api/apps/proxy/switch', { backend: target, migrate: true }, true);
      const errs = ((r.errors || []).concat((r.sync && r.sync.errors) || []));
      if (errs.length) toast('已切换到 ' + r.backend + '，但部分步骤失败：\n' + errs.join('\n'), 'warn');
      else toast('已切换到 ' + r.backend + '，路由与站点已迁移', 'ok');
    } catch(e){ toast('切换失败：' + ((e&&e.detail)||e), 'error'); }
    await appsTab();
    try { window.stopAllFx(); } catch(e) {}
  }

  function pendSelAll() {
    const all = document.getElementById('pendAll');
    document.querySelectorAll('.pendChk').forEach(c => { c.checked = !!(all && all.checked); });
  }

  async function pendRegister() {
    const names = Array.from(document.querySelectorAll('.pendChk')).filter(c => c.checked).map(c => c.value);
    if (!names.length) { toast('请先勾选要注册的项目', 'warn'); return; }
    if (!(await askConfirm('注册所选 ' + names.length + ' 个项目？注册后自动同步反代路由。', {confirmText:'注册'}))) return;
    try {
      const r = await api('POST', '/api/apps/pending/register', { names }, true);
      const errs = r.errors || [];
      toast('已注册 ' + (r.registered || []).length + ' 个' + (errs.length ? '，失败：\n' + errs.join('\n') : ''), errs.length ? 'warn' : 'ok');
      await appsTab();
    } catch(e){ toast('注册失败：' + ((e&&e.detail)||e), 'error'); }
    try { window.stopAllFx(); } catch(e) {}
  }

  function ciTokenShow() {
    const box = document.getElementById('ciTokenBox');
    if (!box) return;
    const shown = box.dataset.shown === '1';
    box.value = shown ? (ciTokenCache.token || '').slice(0, 6) + '…' : (ciTokenCache.token || '');
    box.dataset.shown = shown ? '' : '1';
  }

  function ciTokenCopy() {
    const text = ciTokenCache.curl || ('curl -sk -X POST /api/apps/ci/notify -H \'Content-Type: application/json\' -d \'{"token":"' + (ciTokenCache.token || '') + '"}\'');
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast('已复制 curl 命令', 'ok')).catch(() => toast(text, 'info', 0));
    } else { toast(text, 'info', 0); }
  }

  async function ciTokenReset() {
    if (!(await askConfirm('重置 CI 通知令牌？旧令牌立即失效（CI 配置需同步更新）。', {danger:true, confirmText:'重置令牌'}))) return;
    try { const r = await api('POST', '/api/apps/ci/token/reset', {}, true); ciTokenCache = r; await appsTab(); }
    catch(e){ toast('重置失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function watchToggle() {
    const enable = !watchCache.enabled;
    if (!(await askConfirm((enable ? '启用' : '停用') + ' BASE_DIR 新目录监听（systemd path unit）？\n监听只做提示，不会自动注册。', {confirmText: enable ? '启用监听' : '停用监听'}))) return;
    try { watchCache = await api('POST', '/api/apps/watch', { enable }, true); await appsTab(); }
    catch(e){ toast('操作失败：' + ((e&&e.detail)||e), 'error'); }
  }

  /* ---------- CI 用户 ---------- */
  async function usersTab() {
    view.innerHTML = navHtml() + '<div class="card" style="text-align:center;color:var(--mut)"><span class="spinner"></span> 加载中...</div>';
    try {
      const [d, ad] = await Promise.all([
        api('GET', '/api/users'),
        api('GET', '/api/apps').catch(() => ({apps:[]})),
      ]);
      usersCache = d.users || [];
      appsCache = ad.apps || [];
      appsBaseDir = ad.base_dir || '/var/www/html';
      const rows = usersCache.map(u => `<tr>
        <td><b>${esc(u.name)}</b></td>
        <td class="mut">${esc(u.comment || '')}</td>
        <td class="mut" style="font-size:12px">${(u.dirs||[]).map(esc).join(', ') || '-'}</td>
        <td>
          <button class="ghost" onclick="${P}userDirAuth('${esc(u.name)}')">添加目录授权</button>
          <button class="ghost" onclick="${P}userSsh('${esc(u.name)}')">SSH 密钥</button>
          <button class="ghost danger" onclick="${P}userDelete('${esc(u.name)}')">删除</button>
        </td></tr>`).join('');
      view.innerHTML = navHtml() + `
      <div class="card"><h2>CI 用户</h2>
        <table><thead><tr><th>用户</th><th>说明</th><th>目录权限</th><th></th></tr></thead>
        <tbody>${rows || '<tr><td colspan="4" class="mut">暂无用户</td></tr>'}</tbody></table>
        <div class="row" style="margin-top:10px">
          <input id="newUserName" placeholder="用户名" style="width:120px">
          <button onclick="${P}userCreate()">创建用户</button>
        </div>
      </div>
      <div id="userSshBox"></div>`;
    } catch (e) {
      view.innerHTML = navHtml() + errCard(e);
    }
  }

  async function userCreate() {
    const name = document.getElementById('newUserName').value.trim();
    if (!name) { toast('请输入用户名', 'warn'); return; }
    try { await api('POST', '/api/users', { name }, true); toast('已创建用户 ' + name, 'ok'); await usersTab(); }
    catch(e){ toast('创建失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function userDelete(name) {
    if (!(await askConfirm('删除用户 ' + name + '？', {danger:true, confirmText:'删除用户'}))) return;
    try { await api('DELETE', '/api/users/' + encodeURIComponent(name, true)); await usersTab(); }
    catch(e){ toast('删除失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function userDirAuth(name) {
    const box = document.getElementById('userSshBox');
    const user = usersCache.find(u => u.name === name) || {dirs:[]};
    const suggestions = [...new Set(appsCache.flatMap(a => {
      const workdir = (a.deploy || {}).workdir || a.dir || '';
      return [a.dir, workdir, workdir ? workdir.replace(/\/$/, '') + '/apk' : ''];
    }).filter(Boolean))];
    const rows = (user.dirs || []).map(dir => `<div class="row" style="margin:5px 0">
      <code style="font-size:12px;word-break:break-all">${esc(dir)}</code>
      <button class="ghost danger" onclick="${P}userDirRevoke('${esc(name)}','${encodeURIComponent(dir).replace(/'/g, '%27')}')" style="margin-left:auto">撤销</button>
    </div>`).join('');
    box.innerHTML = `<div class="card"><h2>目录授权 · ${esc(name)}</h2>
      ${rows || '<div class="mut">暂无已登记目录</div>'}
      <div class="row" style="margin-top:10px">
        <input id="userDirPath" list="userDirSuggestions" placeholder="${esc(appsBaseDir.replace(/\/$/, '') + '/应用名称')}" style="flex:1;min-width:260px">
        <datalist id="userDirSuggestions">${suggestions.map(dir => `<option value="${esc(dir)}"></option>`).join('')}</datalist>
        <button onclick="${P}userDirGrant('${esc(name)}')">添加授权</button>
      </div>
      <div class="mut" style="font-size:11px;margin-top:6px">仅允许授权应用默认目录下已存在的目录；授权包含现有文件和后续新建内容。</div>
    </div>`;
  }

  async function userDirGrant(name) {
    const path = (document.getElementById('userDirPath') || {}).value || '';
    if (!path.trim()) { toast('请输入目录路径', 'warn'); return; }
    try {
      await api('POST', '/api/users/' + encodeURIComponent(name) + '/dirs', {path: path.trim()}, true);
      await usersTab(); await userDirAuth(name);
    } catch(e) { toast('授权失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function userDirRevoke(name, encodedPath) {
    const path = decodeURIComponent(encodedPath);
    if (!(await askConfirm('撤销目录授权：' + path + '？', {danger:true, confirmText:'撤销授权'}))) return;
    try {
      await api('POST', '/api/users/' + encodeURIComponent(name) + '/dirs/remove', {path}, true);
      await usersTab(); await userDirAuth(name);
    } catch(e) { toast('撤销失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function userSsh(name) {
    const box = document.getElementById('userSshBox');
    box.innerHTML = '<div class="card"><span class="spinner"></span></div>';
    try {
      const d = await api('GET', '/api/ssh/' + encodeURIComponent(name));
      const keys = (d.keys || []).map((k, i) => `<div class="row" style="margin:4px 0">
        <code style="font-size:11px;word-break:break-all">${esc(k.key || k)}</code>
        <button class="ghost danger" onclick="${P}sshRemove('${esc(name)}',${i})" style="margin-left:auto">删除</button>
      </div>`).join('');
      box.innerHTML = `<div class="card"><h2>SSH 密钥 · ${esc(name)}</h2>
        ${keys || '<div class="mut">暂无密钥</div>'}
        <div class="row" style="margin-top:8px">
          <textarea id="newSshKey" rows="2" style="width:100%;font-size:11px" placeholder="粘贴公钥"></textarea>
        </div>
        <button onclick="${P}sshAdd('${esc(name)}')" style="margin-top:6px">添加密钥</button>
      </div>`;
    } catch(e) { box.innerHTML = errCard(e); }
  }

  async function sshAdd(user) {
    const key = document.getElementById('newSshKey').value.trim();
    if (!key) { toast('请粘贴公钥', 'warn'); return; }
    try { await api('POST', '/api/ssh/' + encodeURIComponent(user, true), { key }); await userSsh(user); }
    catch(e){ toast('添加失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function sshRemove(user, index) {
    try { await api('DELETE', '/api/ssh/' + encodeURIComponent(user, true) + '/' + index); await userSsh(user); }
    catch(e){ toast('删除失败：' + ((e&&e.detail)||e), 'error'); }
  }

  /* ---------- 存储与版本 ---------- */
  let _storageApps = [];
  let _selectedApp = '';

  async function storageTab() {
    view.innerHTML = navHtml() + '<div class="card" style="text-align:center;color:var(--mut)"><span class="spinner"></span> 加载中...</div>';
    try {
      const d = await api('GET', '/api/storage/quota');
      _storageApps = d.apps || [];
      const quotaRows = _storageApps.map(a => {
        const pct = a.quota_mb > 0 ? Math.min(100, Math.round(a.usage_bytes / (a.quota_mb * 1024 * 1024) * 100)) : 0;
        return `<tr>
          <td>${esc(a.name)}</td>
          <td>${fmtSize(a.usage_bytes)}</td>
          <td>${a.quota_mb > 0 ? a.quota_mb + ' MB' : '不限'}</td>
          <td>${a.quota_mb > 0 ? `<div style="background:var(--line);height:6px;border-radius:3px;width:100px"><div style="background:${pct>90?'var(--err)':'var(--ok)'};height:100%;width:${pct}%;border-radius:3px"></div></div>` : ''}</td>
          <td><input type="number" value="${a.quota_mb||''}" placeholder="0" style="width:70px" id="q_${esc(a.name)}">
            <button class="ghost" onclick="${P}setQuota('${esc(a.name)}')">设置</button></td>
        </tr>`;
      }).join('');
      const appOpts = _storageApps.map(a => `<option value="${esc(a.name)}" ${a.name===_selectedApp?'selected':''}>${esc(a.name)}</option>`).join('');
      view.innerHTML = navHtml() + `
      <div class="card"><h2>存储配额</h2>
        <div class="row"><span class="mut">总用量: ${fmtSize(d.total_usage_bytes || 0)} / 总配额: ${d.total_quota_mb > 0 ? d.total_quota_mb + ' MB' : '不限'}</span></div>
        <table><thead><tr><th>应用</th><th>用量</th><th>配额</th><th>进度</th><th>设置</th></tr></thead>
        <tbody>${quotaRows}</tbody></table>
        <div class="row" style="margin-top:8px">
          <span class="mut">总配额(MB):</span>
          <input id="totalQuota" type="number" value="${d.total_quota_mb||''}" placeholder="0=不限" style="width:100px">
          <button class="ghost" onclick="${P}setTotalQuota()">设置总配额</button>
          <button class="ghost" onclick="${P}enforceQuota()">执行清理</button>
        </div>
      </div>
      <div class="card"><h2>版本管理</h2>
        <div class="row" style="margin-bottom:8px">
          <span class="mut">选择应用:</span>
          <select id="verAppSel" onchange="${P}loadVersions(this.value)" style="width:180px">
            <option value="">-- 选择应用 --</option>
            ${appOpts}
          </select>
        </div>
        <div id="verListBox"></div>
      </div>
      <div id="appModal"></div>`;
      if (_selectedApp) loadVersions(_selectedApp);
    } catch (e) {
      view.innerHTML = navHtml() + errCard(e);
    }
  }

  async function loadVersions(name) {
    _selectedApp = name;
    const box = document.getElementById('verListBox');
    if (!name) { box.innerHTML = '<div class="mut">请选择应用查看版本</div>'; return; }
    box.innerHTML = '<div class="mut"><span class="spinner"></span> 加载版本...</div>';
    try {
      const [verData, appData] = await Promise.all([
        api('GET', '/api/apps/' + encodeURIComponent(name) + '/versions'),
        api('GET', '/api/apps/' + encodeURIComponent(name)),
      ]);
      const locked = new Set(appData.locked || []);
      const versions = verData.versions || [];
      const integrity = verData.integrity || { status: 'unavailable' };
      const integrityLabels = {
        verified: 'MD5 / SHA-256 双校验通过',
        missing: '校验字段未补齐，请同步反代路由或发送 CI 通知',
        mismatch: '校验值与本地 APK 不一致，请确认发布文件后重新同步',
        error: '无法校验：' + (integrity.error || '未知错误'),
        unavailable: '未发现 update.json',
      };
      const integrityClass = integrity.status === 'verified' ? 'ok' :
        (integrity.status === 'mismatch' || integrity.status === 'error' ? 'err' : 'mut');
      const chLabels = { release: '正式版', pr: '预览版', beta: '公测版', canary: '金丝雀版' };
      const pubCh = integrity.channel ? ` · 已发布渠道：<b>${esc(chLabels[integrity.channel] || integrity.channel)}</b>` : '';
      const integrityHtml = `<div class="${integrityClass}" style="margin-bottom:10px;word-break:break-all">
        update.json：${esc(integrityLabels[integrity.status] || integrity.status)}${pubCh}
        ${integrity.file ? `<div class="mut" style="font-size:11px">校验目标：${esc(integrity.file)}（按 apkUrl，不按 latest）</div>` : ''}
        ${integrity.apkMd5 ? `<div class="mut" style="font-size:11px">实际 MD5：${esc(integrity.apkMd5)}</div>` : ''}
        ${integrity.apkSha256 ? `<div class="mut" style="font-size:11px">实际 SHA-256：${esc(integrity.apkSha256)}</div>` : ''}
      </div>`;
      const chColor = { release: 'ok', pr: 'mut', beta: '', canary: 'err' };
      const rows = versions.map(v => {
        const isLocked = locked.has(v.version);
        const logMark = v.has_changelog ? ' <span class="ok" style="font-size:11px">📝</span>' : '';
        const ch = v.channel || 'release';
        const chBadge = ` <span class="${chColor[ch] || 'mut'}" style="font-size:11px">[${chLabels[ch] || ch}]</span>`;
        return `<tr>
          <td>${esc(v.version)}${logMark}${chBadge}</td>
          <td class="mut">${fmtSize(v.size_bytes)}</td>
          <td class="mut" style="font-size:11px">${esc(v.rel)}</td>
          <td class="mut" style="font-size:11px" title="文件落到本服务器的时刻">${esc(fmtTime(v.ctime))}</td>
          <td class="mut" style="font-size:11px" title="文件内容最后修改时刻（CI 保留时间戳时为构建时间）">${esc(fmtTime(v.mtime))}</td>
          <td><button class="ghost" onclick="${P}verChecksum('${esc(name)}','${encodeURIComponent(v.rel)}')">校验码</button>
              <button class="ghost" onclick="${P}verDownload('${esc(name)}','${encodeURIComponent(v.rel)}')">下载</button></td>
          <td>${isLocked
            ? `<button class="ghost" onclick="${P}unlockVer('${esc(name)}','${esc(v.version)}')">解锁</button>
               <span class="ok" style="font-size:11px">已锁定</span>`
            : `<button class="ghost" onclick="${P}lockVer('${esc(name)}','${esc(v.version)}')">锁定</button>`}</td>
          <td><button class="ghost" onclick="${P}changelogLog('${esc(name)}','${esc(v.version)}')">日志</button></td>
          <td><button class="ghost danger" onclick="${P}apkDelete('${esc(name)}','${esc(v.rel)}')">删除</button></td>
        </tr>`;
      }).join('');
      box.innerHTML = `
        <div class="mut" style="margin-bottom:6px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span>最新: ${verData.latest ? esc(verData.latest.version) : '-'} · 共 ${versions.length} 个版本 · 点「日志」查看/编辑该版本更新日志（📝 = 已填写）</span>
          <button class="ghost" style="padding:4px 10px;font-size:12px" onclick="${P}landingOpen('${esc(name)}')">打开下载页</button>
          <button class="ghost" style="padding:4px 10px;font-size:12px" onclick="${P}landingCopy('${esc(name)}')">复制下载页链接</button>
        </div>
        ${integrityHtml}
        <table><thead><tr><th>版本</th><th>大小</th><th>文件</th><th>上传时间</th><th>更新时间</th><th>校验码</th><th>锁定</th><th>更新日志</th><th></th></tr></thead>
        <tbody>${rows || '<tr><td colspan="9" class="mut">暂无版本</td></tr>'}</tbody></table>`;
    } catch(e) { box.innerHTML = errCard(e); }
  }

  function verDownload(name, relEncoded) {
    // 浏览器原生下载：require_auth 支持 ?token= 查询参数，直链免 blob 中转。
    // 此前 fetch+blob 在手机上大文件传输中断即抛 "Failed to fetch"（内存与
    // 移动网络稳定性），原生下载由浏览器处理断点与进度。
    // 注意 token 出现在 URL 中会进访问日志，属面板既有约定（require_auth
    // 原生支持 query token），敏感面与 CLI token 文件同级。
    const base = (typeof API_BASE !== 'undefined' && API_BASE) ||
                 ((location.pathname.match(/^\/([^/]+)\//) || [])[1] ? '/' + location.pathname.match(/^\/([^/]+)\//)[1] : '');
    const tok = (typeof token !== 'undefined' && token) || localStorage.getItem('aup_token') || '';
    if (!tok) { toast('登录已过期，请刷新页面重新登录', 'error'); return; }
    // rel 中的 / 在查询串里合法，encodeURIComponent 会编码成 %2F，
    // 可能触发 Cloudflare WAF 的路径穿越误报（真实故障），故还原斜杠。
    const relQ = relEncoded.replace(/%2F/gi, '/');
    const a = document.createElement('a');
    a.href = base + '/api/apps/' + encodeURIComponent(name) + '/download?rel=' + relQ + '&token=' + encodeURIComponent(tok);
    a.download = '';
    document.body.appendChild(a); a.click(); a.remove();
  }

  async function verChecksum(name, relEncoded) {
    const rel = decodeURIComponent(relEncoded || '');
    modal(`<h2>文件校验码 · ${esc(name)}</h2>
      <div class="mut" style="font-size:12px;word-break:break-all;margin-bottom:10px">${esc(rel)}</div>
      <div id="chkBox" class="mut"><span class="spinner"></span> 计算中（大文件可能需要几秒）...</div>
      <div class="row" style="margin-top:10px"><button class="ghost" onclick="${P}modalClose()">关闭</button></div>`);
    try {
      const r = await api('GET', '/api/apps/' + encodeURIComponent(name) + '/checksum?rel=' + relEncoded);
      const row = (label, val) => `<tr>
        <td class="mut" style="white-space:nowrap;width:70px">${label}</td>
        <td style="font-family:monospace;font-size:11px;word-break:break-all">${esc(val)}</td>
        <td style="white-space:nowrap;width:64px"><button class="ghost" onclick="${P}copyText('${esc(val)}')">复制</button></td>
      </tr>`;
      const box = document.getElementById('chkBox');
      if (box) box.innerHTML = `<table>${row('MD5', r.md5)}${row('SHA1', r.sha1)}${row('SHA256', r.sha256)}</table>`;
    } catch(e) { modalClose(); toast('计算失败：' + ((e&&e.detail)||e), 'error'); }
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast('已复制', 'ok')).catch(() => toast(text, 'info', 0));
    } else { toast(text, 'info', 0); }
  }

  async function lockVer(name, version) {
    try { await api('POST', '/api/apps/' + encodeURIComponent(name, true) + '/versions/' + encodeURIComponent(version) + '/lock'); await loadVersions(name); }
    catch(e) { toast('锁定失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function unlockVer(name, version) {
    try { await api('POST', '/api/apps/' + encodeURIComponent(name, true) + '/versions/' + encodeURIComponent(version) + '/unlock'); await loadVersions(name); }
    catch(e) { toast('解锁失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function apkDelete(name, rel) {
    if (!(await askConfirm('删除文件 ' + rel + '？', {danger:true, confirmText:'删除文件'}))) return;
    try { await api('POST', '/api/storage/delete', { paths: [rel] }, true); await loadVersions(name); }
    catch(e){ toast('删除失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function changelogLog(name, version) {
    modal(`<h2>更新日志 · ${esc(name)} ${esc(version)}</h2>
      <div id="chgLoading" class="mut" style="margin:10px 0"><span class="spinner"></span> 加载中...</div>
      <div id="chgEdit" style="display:none">
        <textarea id="chgText" rows="16" style="width:100%;min-height:45vh;font-family:inherit;resize:vertical;box-sizing:border-box" placeholder="本版本更新内容（留空保存即清除该条日志）"></textarea>
        <div class="row" style="margin-top:10px">
          <button onclick="${P}changelogSave('${esc(name)}','${esc(version)}')">保存</button>
          <button class="ghost" onclick="${P}modalClose()">取消</button>
        </div>
      </div>`);
    try {
      const r = await api('GET', '/api/apps/' + encodeURIComponent(name) + '/changelog/' + encodeURIComponent(version));
      document.getElementById('chgLoading').style.display = 'none';
      const edit = document.getElementById('chgEdit');
      edit.style.display = '';
      document.getElementById('chgText').value = r.changelog || '';
    } catch(e) { modalClose(); toast('读取失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function changelogSave(name, version) {
    const text = document.getElementById('chgText').value;
    try {
      await api('POST', '/api/apps/' + encodeURIComponent(name) + '/changelog/' + encodeURIComponent(version), { text });
      modalClose(); await loadVersions(name);
    } catch(e){ toast('保存失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function setQuota(name) {
    const mb = parseInt(document.getElementById('q_' + name).value) || 0;
    try { await api('POST', '/api/apps/' + encodeURIComponent(name, true) + '/quota', { mb }); await storageTab(); }
    catch(e){ toast('设置失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function setTotalQuota() {
    const mb = parseInt(document.getElementById('totalQuota').value) || 0;
    try { await api('POST', '/api/storage/quota', { total_mb: mb }, true); await storageTab(); }
    catch(e){ toast('设置失败：' + ((e&&e.detail)||e), 'error'); }
  }

  async function enforceQuota() {
    if (!(await askConfirm('执行配额清理？将删除最老的未锁定版本。', {danger:true, confirmText:'执行清理'}))) return;
    try {
      const r = await api('POST', '/api/storage/enforce');
      const total = Object.values(r).reduce((s, arr) => s + arr.length, 0);
      toast('已清理 ' + total + ' 个文件', 'ok');
      await storageTab();
    } catch(e){ toast('清理失败：' + ((e&&e.detail)||e), 'error'); }
  }

  /* ---------- 公开下载页 ---------- */
  function landingUrl(name) {
    const base = (typeof API_BASE !== 'undefined' && API_BASE) ||
                 ((location.pathname.match(/^\/([^/]+)\//) || [])[1] ? '/' + location.pathname.match(/^\/([^/]+)\//)[1] : '');
    return location.origin + base + '/api/d/' + encodeURIComponent(name);
  }
  function landingCopy(name) {
    const url = landingUrl(name);
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(() => toast('下载页链接已复制：' + url, 'ok')).catch(() => {});
    } else { toast(url, 'info', 0); }
  }
  function landingOpen(name) { window.open(landingUrl(name), '_blank'); }

  return {
    title: '应用更新',
    sections: [
      { id: 'apps', title: '应用管理' },
      { id: 'users', title: 'CI 用户' },
      { id: 'storage', title: '存储与版本' },
    ],
    go: go,
    open: function (s) { go(s || 'apps'); },
    appsTab, addApp, saveApp, editApp, appDelete, appsCaddy, switchBackend, modalClose,
    pendSelAll, pendRegister, ciTokenShow, ciTokenCopy, ciTokenReset, watchToggle,
    changelogLog, changelogSave,
    toggleSslMode, toggleSslType, checkDomain, updateDefaultWorkdir,
    usersTab, userCreate, userDelete, userDirAuth, userDirGrant, userDirRevoke,
    userSsh, sshAdd, sshRemove,
    storageTab, loadVersions, lockVer, unlockVer, apkDelete, verChecksum, verDownload, copyText,
    setQuota, setTotalQuota, enforceQuota, landingUrl, landingCopy, landingOpen,
  };
})();
