"""terminal 插件清单：远程终端（SSH 远程主机 + 本机 shell）。

对外提供 terminal 能力（Web 终端/SSH 会话），供其它插件以
{"capability": "terminal"} 依赖。
"""

MANIFEST = {
    "name": "terminal",
    "title": "远程终端",
    "description": "Web 终端：多标签、SSH 远程主机与本机 shell、保留会话、主题与字号；"
                   "密码加密落盘、私钥路径白名单、按用户隔离会话",
    "type": "external",
    "attr": ["功能", "网络"],
    "version": "1.0.1",
    "config_dir": "terminal",
    "data_dir": "terminal",
    "deploy": {"host": True},
    # 对外能力：Web 终端 / SSH 会话
    "provides": {"terminal": "terminal"},
    "capabilities": ["terminal", "sessions", "ssh"],
    "cli_groups": ["terminal"],
    "api_module": "aups.modules.terminal.webapi",
    "api_paths": ["/api/terminal/hosts", "/api/terminal/sessions", "/api/terminal/settings"],
    "frontend_tabs": [],
    # 总览卡片：活动会话数（前端 AUPS_CARDS.terminal 实现渲染）
    "cards": [
        {"id": "terminal", "title": "终端会话",
         "min_w": 1, "max_w": 2, "default_w": 1,
         "min_h": 1, "max_h": 2, "default_h": 1},
    ],
    "entry": [{"id": "main", "title": "远程终端"}],
    "plugins": [
        {"id": "main", "title": "终端",
         "description": "多标签 Web 终端：SSH 远程主机与本机 shell"},
        {"id": "hosts", "title": "主机",
         "description": "SSH 主机清单：地址、认证方式与连通性测试"},
        {"id": "settings", "title": "设置",
         "description": "保留会话、脱离回收时长与访问控制"},
    ],
}
