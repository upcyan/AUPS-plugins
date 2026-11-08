# 域名代理（domainproxy）v2

浏览器级白名单反向代理：由反代插件（caddy/nginx，`depends: capability proxy`）暴露 HTTPS 域名，本地 systemd 服务（`127.0.0.1:<port>`）承担鉴权、SSRF 防护、HTML/CSS 改写与流式回源。**按域名差异化策略**规避改写异常（React 水合失配、SPA 路由、二进制误改写）。

方法论与坑位来源：`cf_proxy` 项目 `HANDOFF.md` / `PLUGIN_DEV_PROMPT.md`（Web 站点反向代理通用交接文档）。

## 架构

```
浏览器/docker ──HTTPS──▶ caddy(反代插件站点, websocket: on)
                             │ reverse_proxy → 127.0.0.1:18765
                             ▼
                aups.modules.domainproxy.server（ThreadingHTTPServer, 零第三方依赖）
   0 OPTIONS 204 → 1 Basic/会话Cookie鉴权（同源子资源 fallback）→ 2 路由（显式前缀/干净路径Cookie/usage页）
   → 2.5 SSRF 单一放行点 → 3 防自代理302解包 → 4 WebSocket 双向隧道 → 5 http.client 流式回源
   → 6 响应头白名单 + Location/WWW-Authenticate 重写 + Set-Cookie 去 Domain → 7 分支改写
```

## 按域名策略预设

| 预设 | 行为 | 预填关联域 |
|---|---|---|
| `generic` | HTML/CSS 改写 + 注入脚本，js_rewrite 默认关 | 无 |
| `github` | 水合保护区（`react-app`/`.markdown-body`/`[data-testid=readme|markdown-body]` 子树零改写）+ 干净路径（SPA 路由）+ JS 恒不改写 | api/raw/objects/codeload/avatars.githubusercontent.com |
| `registry` | 纯流式透传不改写，保留 WWW-Authenticate/Docker-Content-Digest | auth.docker.io、production.cloudflare.docker.com |

白名单 = 站点 host + 别名 + 关联域并集；`allow_public` 可放开任意公网（私网黑名单恒生效）。

## 运行时探针事实（Python stdlib，部署前无需重测；换运行时照 HANDOFF §4.1 重跑）

| 行为 | Python 3 stdlib 结论 |
|---|---|
| HTMLRewriter | ✗ 无原生流式改写 → 缓冲 + `html.parser` DOM 级改写（未修改标签原样输出 `get_starttag_text()`，保留实体编码） |
| fetch 对上游 gzip | http.client **不自动解压**（等价 Node undici）→ 请求侧固定 `Accept-Encoding: gzip`（不协商 br/zstd，HTML 分支才能解压改写），非 HTML 分支压缩字节原样透传，**绝不手动解压透传分支** |
| `redirect: 'manual'` | 不服务端跟随：3xx 的 `Location` 重写为代理前缀 URL，浏览器/docker 客户端自行跟随，凭据语义天然正确 |
| `getSetCookie` | `resp.headers.get_all('Set-Cookie')` 多 Cookie 正确分离 |
| WebSocket 服务端 | 手动 101 握手（无缓冲读上游响应防吞首帧）+ 双向 socket 泵（客户端侧经 `rfile.read1` 避免缓冲区吞帧）；caddy 站点以 `options={"websocket": True}` 声明 |
| Cookie `Secure` | 反代终止 TLS，本服务恒 http → 按 `X-Forwarded-Proto` 条件化 |

## 使用

- **浏览**：浏览器打开 `https://<域名>/<前缀>/https://github.com/`（前缀前可配私密路径门禁），Basic 登录后经 usage 页进入；干净路径站点此后直接输 `https://<域名>/<路径>` 即可回源。
- **下载**：`curl -u '用户:密码' -L -o app.zip https://<域名>/<前缀>/https://github.com/<owner>/<repo>/releases/download/v1/app.zip`
- **Docker**：`/etc/docker/daemon.json` 配 `"registry-mirrors": ["https://<域名>/<前缀>/https://registry-1.docker.io"]`，`docker login <域名>`（访问凭据）；`WWW-Authenticate` realm 自动重写经代理，受限网络可完整走通 token 流。
- **API**：`/api/domainproxy/{status,config,start,stop,auth/reset,presets,sites}`（站点 CRUD：`GET/POST /sites`、`PUT/DELETE /sites/{host}`，均需面板鉴权）。

## 安全设计（cf_proxy HANDOFF §6/§7 落地）

- 鉴权：Basic（RFC 7617 UTF-8 比较，`hmac.compare_digest`）→ 下发会话 Cookie（base64url、HttpOnly、`Secure` 按 X-Forwarded-Proto）；无凭据但带 `Sec-Fetch-Site: same-origin`（或同源 Referer 且 site 为 none/空）放行同源子资源。
- SSRF 单一放行点 `proxy.validate_target`：协议 allowlist → 域名 allowlist（`allow_public` 放开公网）→ 保留主机名（localhost/*.internal/*.local/*.home.arpa）拒绝 → DNS 全记录私网黑名单（含 IPv4-mapped IPv6）；IP 字面量直接走解析器归一后按私网判定。
- 请求头黑名单剥离 `Sec-Fetch-*`/hop-by-hop/X-Forwarded-*；代理自身 Cookie（`proxy_auth`/`proxy_host`）绝不上送上游；响应头白名单天然剥除 CSP/XFO/HSTS 等；上游 Set-Cookie 去 `Domain`、`Path=/`、`SameSite` 补 Lax。
- 配置文件（含凭据）`0600`；防自代理：目标=本域 → 302 解包；`//` 折叠归一。

## 已知限制

1. HTML/CSS 分支缓冲上限 8MB/4MB，超限按原样透传（含压缩字节）；正常站点远低于此。
2. JS 正文改写默认关闭且 GitHub 预设强制关闭——网络侧由注入脚本包装 `fetch/XHR/open/sendBeacon/EventSource/Worker/WebSocket` 覆盖；确需开启时自动剥离 `integrity`（SRI）。
3. WebSocket 子协议/扩展透传上游协商结果，未做逐帧解析（透明隧道）。
4. 多用户/限速未做（单人自用定位）。
5. `www.github.com` 等别名在改写与路由前归一（站点配置 `aliases`）。

## 开发

- 测试：`python -m unittest discover -s tests`（`test_domainproxy_{auth,rewrite,server}.py`；server 套件为真实 ThreadingHTTPServer + 本地 mock 上游的端到端冒烟，不依赖 systemd）；前端 `node tests/test_domainproxy_ui.cjs`。
- Windows 本机无法跑 systemctl 分支；`status()`/`_restart_if_running()` 以 `/run/systemd/system` 存在性守卫。
