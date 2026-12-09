# powerharness — 面板内直接使用 DeepSeek Harness

把 DeepSeek Harness（DSH）嵌进 AUPS 面板：装好插件后在面板里点开就能对话，
不需要另开端口、另记地址，也不用把 token 塞进 URL。

## 它做了什么

插件会在本机起一个**独立的** DSH 实例（自己的 `DSH_HOME`、自己的端口），
然后由面板把 `/api/powerharness/frame/**` 的请求代理过去。

为什么必须独立实例：面板上可能同时装着 dsh-fnos 这类 fnOS 原生应用，那个实例有
自己的会话存储。共用会让两边的会话与凭据互相覆盖，也会让任一方升级/卸载直接
打断另一方。

## 三个技术要点（都是实测结论）

### 1. 只改一行 `<base>` 就够

DSH 的 index 用 `<base href="./">`，资源全为相对路径。网关把它改写成
`<base href="/api/powerharness/frame/">`，浏览器就把所有相对路径解析到前缀下。

**注意**：根绝对路径（以 `/` 开头）**不受 `<base>` 影响** —— 这是 HTML 规范规定的。
所以这条路线只对「上游自己就写相对路径」的应用有效。ZCode / KimiCode 通篇根绝对
路径，用不了这招，只能在运行时重写 URL。DSH 恰好是前者，因此改动最小。

### 2. cookie 得由网关自己换

DSH 的会话 cookie 名是 `dsh-auth-<base64url(sha256(authority))>`，authority 来自
`Host` 头。浏览器手里没有这个 cookie（它没走过 token 交换），所以：

1. 网关用 launch token 去 `GET /?token=...` 换一份；
2. 每个请求剥掉浏览器带来的 `dsh-auth-*`（否则会拼成 `A; B`，服务端取第一个 → 永远用旧值）；
3. 注入网关这份；`Host` 原样透传（改了 cookie 就对不上）。

### 3. `accept-encoding` 必须强制为 `identity`

否则上游回压缩内容，网关做 `<base>` 改写时读到的是 gzip 字节，解出来是乱码。

## WebSocket

DSH 的唯一升级端点是 `/api/remote.mux`。插件声明了 `/api/powerharness/ws`
（见 `module/manifest.py` 的 `ws_paths`），前端连它，插件隧道到上游。

三条硬规则：
- 必须带会话 cookie，否则 401；
- `Origin` 必须与 `Host` 同源，否则 403 —— 所以如实透传，不伪造；
- WS 握手不能带自定义 Header，所以面板侧的鉴权走 `?token=` 查询串
  （与核心容器终端一致）。

## 使用

1. 插件中心安装并启用本插件；
2. 打开「PowerHarness → 运行状态」，点「安装 / 更新运行时」
   （首次需要下载 DSH 依赖，体积约 700MB+，国内网络建议在「设置」里填镜像源）；
3. 装好后回「控制台」，实例会自动启动，直接在面板里用。

## 设置项

| 项 | 说明 |
|---|---|
| 监听端口 | 0 = 自动挑空闲端口 |
| 数据目录 | DSH 的 `DSH_HOME`，存会话与凭据。留空为插件 `data/dsh-home` |
| Node 路径 | 留空时依次查 PATH、`/var/apps/nodejs_v*` |
| npm 源 | 国内可用 `https://registry.npmmirror.com` |
| 自动启动 | 打开控制台时自动拉起实例 |

## API

管理面（需面板登录态）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/powerharness/status | 实例状态 + 最近日志 |
| POST | /api/powerharness/start | 启动 |
| POST | /api/powerharness/stop | 停止 |
| POST | /api/powerharness/restart | 重启 |
| GET/POST | /api/powerharness/settings | 读/写设置 |
| POST | /api/powerharness/install | 安装运行时（后台线程） |
| GET | /api/powerharness/install | 安装进度 |
| GET | /api/powerharness/logs | 日志 |

网关（需面板登录态）：

| 方法 | 路径 | 说明 |
|---|---|---|
| any | /api/powerharness/frame/** | HTTP 代理到 DSH，HTML 会改写 `<base>` |
| WS | /api/powerharness/ws | 隧道到上游 `/api/remote.mux` |

## 已知限制

- **需要 root**：面板的 `require_auth` 在非 root 下直接 403，本插件依赖它。
- **首次安装体积大**：DSH 完整依赖实测 700MB+，弱网环境会失败，失败原因会显示在
  「运行状态」页，不会静默。
- **上游改版可能失效**：`<base>` 依赖 DSH 继续使用相对路径。若上游某天改成根绝对
  路径，控制台会白屏 —— 届时需要改成运行时 URL 重写（工作量与 ZCode 插件相当）。
- **DSH 自身版本不受控**：安装的是 npm 上的最新版；需要固定版本时改
  `module/installer.py` 的 `PACKAGE` 常量。
