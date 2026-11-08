MANIFEST = {
    "name": "domainproxy", "title": "域名代理", "version": "2.0.0", "type": "external",
    "attr": ["功能", "网络"], "config_dir": "domainproxy", "data_dir": "domainproxy",
    "description": "浏览器级白名单代理：经反代插件安全浏览 GitHub/Docker 等白名单站点，按域名差异化策略防止改写异常",
    "api_module": "aups.modules.domainproxy.webapi",
    "api_paths": [
        "/api/domainproxy/status", "/api/domainproxy/config", "/api/domainproxy/start", "/api/domainproxy/stop",
        "/api/domainproxy/auth/reset", "/api/domainproxy/presets",
        "/api/domainproxy/sites", "/api/domainproxy/sites/{host}",
    ],
    "depends": [{"capability": "proxy"}],
    "entry": [{"id": "main", "title": "域名代理"}],
    "plugins": [{"id": "main", "title": "域名代理", "description": "浏览器级白名单代理与按域名策略"}],
}
