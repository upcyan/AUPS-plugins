"""powerharness 插件清单：在 AUPS 面板内直接使用 DeepSeek Harness。

DeepSeek Harness（DSH）的 Web 前端不支持 basePath，但它的 index 用
``<base href="./">`` 且资源全为相对路径，因此网关只需把 ``<base>`` 改写成
面板前缀，浏览器就会把相对路径解析到前缀下 —— 这是三个同类应用里改动最小的。

鉴权方面 DSH 用「Host 派生 cookie」：cookie 名是 ``dsh-auth-<sha256(authority)>``，
所以浏览器直连时权限绑定在面板域名上，代理必须自己拿 launch token 换一份
cookie 再注入，不能指望浏览器自带的那个。
"""

MANIFEST = {
    "name": "powerharness",
    "title": "PowerHarness",
    "version": "0.1.0",
    "description": "在面板内直接运行 DeepSeek Harness：内置实例管理、状态总览、"
                   "开箱即用的对话界面（iframe 内嵌，支持 WebSocket 实时通信）",
    "type": "external",
    "attr": ["功能"],
    "config_dir": "powerharness",
    "data_dir": "powerharness",
    "api_module": "aups.modules.powerharness.api",
    "api_paths": [
        "/api/powerharness/status",
        "/api/powerharness/start",
        "/api/powerharness/stop",
        "/api/powerharness/restart",
        "/api/powerharness/settings",
        "/api/powerharness/install",
        "/api/powerharness/logs",
        "/api/powerharness/frame",
    ],
    # 网关透传：HTTP 走 <prefix>/{path}，WS 走同一前缀下的 /api/remote.mux。
    # 两处都要声明，核心会在挂载期比对「声明 == 实际挂上的路由」。
    "ws_paths": ["/api/powerharness/ws"],
    "frontend_tabs": [],
    "entry": [
        {"id": "console", "title": "打开 PowerHarness"},
    ],
    "plugins": [
        {"id": "console", "title": "控制台",
         "description": "内嵌 DeepSeek Harness 界面，直接在面板里对话与使用"},
        {"id": "status", "title": "运行状态",
         "description": "实例进程、端口、版本、依赖安装进度与日志"},
        {"id": "settings", "title": "设置",
         "description": "端口、数据目录、Node 路径、自动启动"},
    ],
    "cards": [
        {"id": "powerharness.status", "title": "PowerHarness",
         "min_w": 1, "max_w": 3, "default_w": 1,
         "min_h": 1, "max_h": 2, "default_h": 1},
    ],
}
