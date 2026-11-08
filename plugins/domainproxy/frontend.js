window.AUPS_PLUGINS=window.AUPS_PLUGINS||{};
window.AUPS_PLUGINS.domainproxy=(function(){
const P='AUPS_PLUGINS.domainproxy.';
let st=null;      // /status 缓存
let cur='main';
const PROFILE_BADGE={github:'badge-github',registry:'badge-registry',generic:'badge-generic'};
const PROFILE_NAME={github:'GitHub 专用',registry:'Registry 透传',generic:'通用'};

function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function navHtml(){const secs=[{id:'main',t:'总览设置'},{id:'sites',t:'站点策略'},{id:'usage',t:'使用说明'}];return '<div class="secnav">'+secs.map(s=>'<button class="'+(cur===s.id?'on':'')+'" onclick="'+P+'go(\''+s.id+'\')">'+s.t+'</button>').join('')+'</div>'}
function badge(ok,onTxt,offTxt){return ok?'<span class="ok">● '+onTxt+'</span>':'<span class="bad">● '+(offTxt||onTxt)+'</span>'}
function profBadge(p){return '<span class="dp-badge '+esc(PROFILE_BADGE[p]||'badge-generic')+'">'+esc(PROFILE_NAME[p]||p)+'</span>'}

function errCard(e){const m=((e&&e.detail)||e&&e.message||e)+'';return '<div class="card"><span class="bad">✗ '+esc(m)+'</span></div>'}

async function open(section){go(section||'main')}
function go(s){
  cur=s;
  if(s==='main')return main();
  if(s==='sites')return sites();
  if(s==='usage')return usage();
  return main();
}

/* ---------- 总览设置 ---------- */
async function main(){
  cur='main';
  view.innerHTML='<div class="card">'+navHtml()+'<p class="mut">加载中…</p></div>';
  try{st=await api('GET','/api/domainproxy/status')}catch(e){view.innerHTML='<div class="card">'+navHtml()+errCard(e)+'</div>';return}
  const opts=(st.backends||[]).map(b=>'<option value="'+esc(b.name)+'" '+(b.name===st.backend?'selected':'')+'>'+esc(b.title)+'</option>').join('');
  const url=st.url||'';
  view.innerHTML='<div class="card">'+navHtml()
    +'<h2>域名代理 <small class="mut">v2.0</small></h2>'
    +'<p>'+badge(st.running,'服务运行中','服务已停止')+' '+badge(st.auth_set,'已设置访问凭据','未设置凭据（保存配置时必填）')+'</p>'
    +'<div class="blk"><label>入口地址（复制给浏览器）</label><div class="row"><pre style="flex:1;margin:0;word-break:break-all">'+esc(url||'保存域名后生成')+'</pre><button class="ghost" onclick="'+P+'copyUrl(this)">复制</button></div></div>'
    +'<div class="blk"><label>绑定域名 / 入口前缀 / 内部端口</label><div class="row">'
    +'<input id="dpDomain" placeholder="proxy.example.com（由反代插件签发证书）" value="'+esc(st.domain)+'">'
    +'<input id="dpPrefix" placeholder="入口前缀，如 p" value="'+esc(st.prefix)+'">'
    +'<input id="dpPort" type="number" placeholder="18765" value="'+esc(st.port)+'">'
    +'<select id="dpBackend">'+(opts||'<option value="">无可用反代插件</option>')+'</select></div></div>'
    +'<div class="blk"><label>私密路径门禁（可选，非空时目标地址须以 /私密路径/ 开头）</label><div class="row">'
    +'<input id="dpSecret" placeholder="留空关闭，如 my-proxy" value="'+esc(st.secret_path)+'">'
    +'<label style="display:flex;align-items:center;gap:6px"><input id="dpPublic" type="checkbox" '+(st.allow_public?'checked':'')+'> 放开任意公网站点（白名单外也可代理）</label>'
    +'</div></div>'
    +'<div class="blk"><label>访问凭据（Basic Auth，全站生效；docker login 也用它）</label><div class="row">'
    +'<input id="dpUser" placeholder="用户名" value="'+esc(st.auth_user)+'">'
    +'<input id="dpPass" placeholder="密码（保存后生效）" value="">'
    +'<button class="ghost" onclick="'+P+'resetAuth(this)">生成随机密码</button></div>'
    +'<p class="mut">密码仅写入本地配置（0600）；留空表示沿用已保存密码。</p></div>'
    +'<div class="row"><button onclick="'+P+'save(this)">保存并启动</button>'
    +(st.running?'<button class="ghost" onclick="'+P+'stopSvc(this)">停止服务</button>':'')
    +'</div>'
    +'<p class="mut" style="margin-top:8px">内部服务仅监听 127.0.0.1，由所选反代插件负责 HTTPS、域名与公网入口；站点 CRUD 保存后自动重启服务生效。</p>'
    +'</div>';
}

async function save(btn){
  if(btn)btn.disabled=true;
  try{
    await api('POST','/api/domainproxy/config',{
      domain:document.getElementById('dpDomain').value.trim(),
      prefix:document.getElementById('dpPrefix').value.trim(),
      port:parseInt(document.getElementById('dpPort').value,10)||18765,
      backend:document.getElementById('dpBackend').value,
      secret_path:document.getElementById('dpSecret').value.trim(),
      allow_public:document.getElementById('dpPublic').checked,
      auth_user:document.getElementById('dpUser').value.trim(),
      auth_pass:document.getElementById('dpPass').value
    });
    alert('已保存并启动');
    await main();
  }catch(e){if(btn)btn.disabled=false;alert(((e&&e.detail)||e)+'')}
}

async function stopSvc(btn){if(btn)btn.disabled=true;try{await api('POST','/api/domainproxy/stop');await main()}catch(e){if(btn)btn.disabled=false;alert(((e&&e.detail)||e)+'')}}

async function resetAuth(btn){
  if(!confirm('生成随机强密码并立即生效？已有登录会话需重新输入。'))return;
  if(btn)btn.disabled=true;
  try{
    const d=await api('POST','/api/domainproxy/auth/reset');
    prompt('新密码已生成（请立即复制保存）：',d.auth_pass||'');
    await main();
  }catch(e){alert(((e&&e.detail)||e)+'');if(btn)btn.disabled=false}
}

function copyUrl(btn){copyText(st&&st.url||'',btn)}

function copyText(text,btn){
  if(!text){alert('暂无可复制内容');return}
  const done=()=>{if(btn){const t=btn.textContent;btn.textContent='已复制';setTimeout(()=>{btn.textContent=t},1200)}};
  if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(text).then(done).catch(()=>{prompt('手动复制：',text)})}
  else prompt('手动复制：',text);
}

/* ---------- 站点策略 ---------- */
const PRESET_HINT={
  generic:'通用站点：HTML/CSS 属性改写 + 运行时注入脚本，无水合保护区。',
  github:'GitHub 专用：README/文件列表等 React 水合区域属性零改写，干净路径保证 SPA 路由可用，JS 正文恒不改写。',
  registry:'Docker Registry：纯流式透传不改写（manifest/blob 二进制），保留 WWW-Authenticate 与 Docker-Content-Digest，token 流自动经代理。'
};
const PRESET_FILL={
  github:'api.github.com\nraw.githubusercontent.com\nobjects.githubusercontent.com\ncodeload.github.com\navatars.githubusercontent.com',
  registry:'auth.docker.io\nproduction.cloudflare.docker.com',
  generic:''
};

async function sites(){
  cur='sites';
  view.innerHTML='<div class="card">'+navHtml()+'<p class="mut">加载中…</p></div>';
  let d;
  try{d=await api('GET','/api/domainproxy/sites')}catch(e){view.innerHTML='<div class="card">'+navHtml()+errCard(e)+'</div>';return}
  if(!st)st={};st.sites=d.sites||[];
  const list=st.sites;
  const rows=list.map(s=>'<tr>'
    +'<td><b>'+esc(s.host)+'</b></td>'
    +'<td>'+profBadge(s.profile)+'</td>'
    +'<td class="mut">'+esc((s.aliases||[]).concat(s.extra_hosts||[]).join('、')||'—')+'</td>'
    +'<td>'+(s.clean_path?'<span class="ok">干净路径</span> ':'')+(s.js_rewrite?'<span class="bad">JS改写</span>':'<span class="mut">JS透传</span>')+'</td>'
    +'<td><button class="ghost" onclick="'+P+'siteEdit(\''+esc(s.host)+'\')">编辑</button> <button class="ghost" onclick="'+P+'siteDelete(\''+esc(s.host)+'\')">删除</button></td>'
    +'</tr>').join('');
  view.innerHTML='<div class="card">'+navHtml()
    +'<h2>站点策略</h2>'
    +'<p class="mut">白名单 = 所有站点的域名 + 别名 + 关联域并集；策略预设只影响改写方式，用于按域名规避异常（React 水合失配、SPA 路由、二进制误改写等）。</p>'
    +'<div class="row"><button onclick="'+P+'siteNew()">添加站点</button><span class="mut">'+list.length+' 个站点</span></div>'
    +'<table><thead><tr><th>域名</th><th>策略</th><th>别名 / 关联域</th><th>行为</th><th>操作</th></tr></thead>'
    +'<tbody>'+(rows||'<tr><td colspan="5" class="mut">暂无站点</td></tr>')+'</tbody></table>'
    +'</div>';
}

function siteModal(html){
  closeSiteModal();
  const m=document.createElement('div');m.className='ov-modal';m.id='dpSiteModal';
  m.innerHTML='<div class="ov-modal-box card">'+html+'</div>';
  document.body.appendChild(m);
}
function closeSiteModal(){const m=document.getElementById('dpSiteModal');if(m)m.remove()}

function siteNew(){
  siteModal('<h3>添加站点</h3>'
    +'<div class="blk"><label>站点域名</label><input id="dpSiteHost" placeholder="如 github.com"></div>'
    +'<div class="blk"><label>策略预设</label><select id="dpSiteProfile" onchange="AUPS_PLUGINS.domainproxy.presetChange(true)">'
    +'<option value="generic">通用</option><option value="github">GitHub 专用</option><option value="registry">Docker Registry</option></select>'
    +'<p class="mut" id="dpPresetHint">'+esc(PRESET_HINT.generic)+'</p></div>'
    +'<div class="blk"><label>关联域（每行一个，白名单 + 同策略，如 GitHub 的 raw/codeload 域）</label><textarea id="dpSiteExtra" rows="4" placeholder="raw.githubusercontent.com"></textarea></div>'
    +'<div class="blk"><label>跳转别名（每行一个，改写与路由前归一，如 www.github.com）</label><textarea id="dpSiteAlias" rows="2" placeholder="www.github.com"></textarea></div>'
    +'<div class="blk"><label style="display:flex;align-items:center;gap:6px"><input id="dpSiteClean" type="checkbox"> 干净路径模式（SPA 站点建议开启，同站链接只写路径）</label>'
    +'<label style="display:flex;align-items:center;gap:6px"><input id="dpSiteJs" type="checkbox"> JS 正文改写（默认关闭：易破坏框架代码，网络侧由注入脚本覆盖）</label></div>'
    +'<div class="row"><button onclick="'+P+'siteSave(null)">添加</button> <button class="ghost" onclick="'+P+'closeSiteModal()">取消</button></div>');
}
function siteEdit(host){
  let s=(st&&st.sites||[]).filter(x=>x.host===host)[0];
  if(!s){alert('站点数据未加载，请刷新后重试');return}
  siteModal('<h3>编辑站点 '+esc(host)+'</h3>'
    +'<div class="blk"><label>站点域名</label><input id="dpSiteHost" value="'+esc(host)+'" disabled></div>'
    +'<div class="blk"><label>策略预设</label><select id="dpSiteProfile" onchange="AUPS_PLUGINS.domainproxy.presetChange(false)">'
    +['generic','github','registry'].map(p=>'<option value="'+p+'" '+(s.profile===p?'selected':'')+'>'+esc(PROFILE_NAME[p])+'</option>').join('')+'</select>'
    +'<p class="mut" id="dpPresetHint">'+esc(PRESET_HINT[s.profile]||'')+'</p></div>'
    +'<div class="blk"><label>关联域（每行一个）</label><textarea id="dpSiteExtra" rows="4">'+esc((s.extra_hosts||[]).join('\n'))+'</textarea></div>'
    +'<div class="blk"><label>跳转别名（每行一个）</label><textarea id="dpSiteAlias" rows="2">'+esc((s.aliases||[]).join('\n'))+'</textarea></div>'
    +'<div class="blk"><label style="display:flex;align-items:center;gap:6px"><input id="dpSiteClean" type="checkbox" '+(s.clean_path?'checked':'')+'> 干净路径模式</label>'
    +'<label style="display:flex;align-items:center;gap:6px"><input id="dpSiteJs" type="checkbox" '+(s.js_rewrite?'checked':'')+'> JS 正文改写（默认关闭）</label></div>'
    +'<div class="row"><button onclick="'+P+'siteSave(\''+esc(host)+'\')">保存</button> <button class="ghost" onclick="'+P+'closeSiteModal()">取消</button></div>');
}
function presetChange(isNew){
  const p=document.getElementById('dpSiteProfile').value;
  document.getElementById('dpPresetHint').textContent=PRESET_HINT[p]||'';
  if(isNew)document.getElementById('dpSiteExtra').value=PRESET_FILL[p]||'';
  if(p==='github'){document.getElementById('dpSiteJs').checked=false;document.getElementById('dpSiteJs').disabled=true}
  else document.getElementById('dpSiteJs').disabled=false;
  if(p==='github')document.getElementById('dpSiteClean').checked=true;
}
async function siteSave(oldHost){
  const body={
    profile:document.getElementById('dpSiteProfile').value,
    extra_hosts:document.getElementById('dpSiteExtra').value.split('\n').map(x=>x.trim()).filter(Boolean),
    aliases:document.getElementById('dpSiteAlias').value.split('\n').map(x=>x.trim()).filter(Boolean),
    clean_path:document.getElementById('dpSiteClean').checked,
    js_rewrite:document.getElementById('dpSiteJs').checked
  };
  try{
    if(oldHost){await api('PUT','/api/domainproxy/sites/'+encodeURIComponent(oldHost),body)}
    else{body.host=document.getElementById('dpSiteHost').value.trim();await api('POST','/api/domainproxy/sites',body)}
    closeSiteModal();alert('已保存，服务已自动重启生效');await sites();
  }catch(e){alert(((e&&e.detail)||e)+'')}
}
async function siteDelete(host){
  if(!confirm('删除站点 '+host+' ？其别名与关联域将一并移出白名单。'))return;
  try{await api('DELETE','/api/domainproxy/sites/'+encodeURIComponent(host));await sites()}
  catch(e){alert(((e&&e.detail)||e)+'')}
}

/* ---------- 使用说明 ---------- */
function usage(){
  cur='usage';
  const url=st&&st.url||'https://你的域名/p/https://github.com/';
  const dom=st&&st.domain||'proxy.example.com';
  const pfx=st&&st.secret_path?('/' + st.secret_path + '/'):(st&&st.prefix?('/' + st.prefix + '/'):'/');
  view.innerHTML='<div class="card">'+navHtml()
    +'<h2>使用说明</h2>'
    +'<div class="blk"><label>浏览器浏览（先在总览设置保存域名与凭据）</label>'
    +'<pre id="dpU1">'+esc(url)+'</pre>'
    +'<button class="ghost" onclick="'+P+'copyEl(\'dpU1\',this)">复制</button>'
    +'<p class="mut">首次访问弹出 Basic 认证，输入访问凭据后进入 usage 页；页面内链接自动改写，SPA 站点（GitHub）走干净路径。</p></div>'
    +'<div class="blk"><label>命令行验证凭据</label>'
    +"<pre id=\"dpU2\">curl -u '用户:密码' -i https://"+esc(dom)+pfx+"https://api.github.com/zen</pre>"
    +'<button class="ghost" onclick="'+P+'copyEl(\'dpU2\',this)">复制</button></div>'
    +'<div class="blk"><label>GitHub Release / raw 文件下载</label>'
    +"<pre id=\"dpU3\">curl -u '用户:密码' -L -o app.zip \\\n  https://"+esc(dom)+pfx+"https://github.com/owner/repo/releases/download/v1/app.zip</pre>"
    +'<button class="ghost" onclick="'+P+'copyEl(\'dpU3\',this)">复制</button></div>'
    +'<div class="blk"><label>Docker Hub 拉取（守护进程走代理）</label>'
    +'<pre id="dpU4"># /etc/docker/daemon.json（Registry 站点需已添加）\n{\n  "registry-mirrors": ["https://'+esc(dom)+pfx+'https://registry-1.docker.io"]\n}\n\n# 重启 docker 后：\ndocker login '+esc(dom)+' -u 用户\n# 密码为访问凭据；拉取：docker pull nginx:latest</pre>'
    +'<button class="ghost" onclick="'+P+'copyEl(\'dpU4\',this)">复制</button>'
    +'<p class="mut">token 服务（auth.docker.io）的 WWW-Authenticate realm 会被重写经代理，内网/受限环境可直接拉取。</p></div>'
    +'<div class="blk"><label>常见问题</label>'
    +'<ul>'
    +'<li>反复弹认证框：用上方 curl 验证凭据；检查密码是否重新生成过、浏览器旧会话需清除。</li>'
    +'<li>页面白屏/水合报错：确认该站点使用 GitHub 专用策略（水合保护区）；不要开启 JS 正文改写。</li>'
    +'<li>SPA 路由刷新丢失：开启干净路径模式。</li>'
    +'<li>目标 403「不在允许列表」：在站点策略里把目标域或其关联域加入白名单。</li>'
    +'</ul></div>'
    +'</div>';
}
function copyEl(id,btn){const el=document.getElementById(id);copyText(el?el.textContent:'',btn)}

return {title:'域名代理',sections:[{id:'main',title:'总览设置'},{id:'sites',title:'站点策略'},{id:'usage',title:'使用说明'}],go,open,main,sites,usage,save,stopSvc,resetAuth,copyUrl,copyEl,siteNew,siteEdit,siteSave,siteDelete,closeSiteModal,presetChange};
})();
